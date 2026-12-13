import discord
from discord.ext.commands.view import StringView
from redbot.core import commands

from .durations import parse_duration
from .evidence import snapshot_message


ACTION_LEVELS = {"warn": 1, "timeout": 1, "kick": 1, "ban": 2}
DURATIONS = {
    "timeout": (
        ("10 minutes", "10m"), ("1 hour", "1h"), ("12 hours", "12h"),
        ("1 day", "1d"), ("1 week", "7d"), ("4 weeks", "28d"),
    ),
    "ban": (
        ("1 hour", "1h"), ("1 day", "1d"), ("1 week", "7d"),
        ("2 weeks", "14d"), ("30 days", "30d"), ("Permanent", "permanent"),
    ),
}


def can_delete_message(interaction):
    return interaction.permissions.manage_messages and interaction.app_permissions.manage_messages


async def delete_evidence_message(interaction, message, evidence_saved):
    if not evidence_saved:
        await interaction.followup.send("The selected message was kept because its evidence could not be posted.", ephemeral=True)
        return
    if not can_delete_message(interaction):
        await interaction.followup.send("The selected message was kept because Manage Messages permission is required.", ephemeral=True)
        return
    try:
        await message.delete()
    except discord.NotFound:
        return
    except discord.HTTPException:
        await interaction.followup.send("Evidence was saved, but Discord could not delete the selected message.", ephemeral=True)
    else:
        await interaction.followup.send("The selected message was deleted. Its text is saved with the moderation evidence.", ephemeral=True)


class PunishmentContext(commands.Context):
    def __init__(self, bot, interaction, evidence, command, *, delete_selected=False):
        super().__init__(
            bot=bot, interaction=interaction, message=evidence, command=command,
            view=StringView(""), prefix="/", invoked_with=command.name,
        )
        interaction._baton = self
        self.delete_selected = delete_selected

    @property
    def author(self):
        return self.interaction.user

    async def defer(self, *, ephemeral=True):
        if not self.interaction.response.is_done():
            await self.interaction.response.defer(ephemeral=True, thinking=True)

    async def send(self, content=None, **kwargs):
        if self.interaction.is_expired():
            return None
        kwargs["ephemeral"] = True
        kwargs["allowed_mentions"] = discord.AllowedMentions.none()
        return await super().send(content, **kwargs)


class PunishmentForm(discord.ui.Modal):
    def __init__(self, menu, action):
        super().__init__(title=f"Apply punishment · {action.title()}", timeout=300)
        self.menu = menu
        self.action = action
        self.reason = discord.ui.TextInput(style=discord.TextStyle.paragraph, max_length=400)
        self.add_item(discord.ui.Label(text="Reason", component=self.reason))

        if action in DURATIONS:
            options = [discord.SelectOption(label=label, value=value) for label, value in DURATIONS[action]]
            options.append(discord.SelectOption(label="Custom duration", value="custom"))
            self.duration = discord.ui.Select(options=options)
            self.add_item(discord.ui.Label(text="Duration", component=self.duration))
            self.custom = discord.ui.TextInput(required=False, max_length=80, placeholder="For example, 30m or 2 days")
            self.add_item(discord.ui.Label(text="Custom duration", component=self.custom))

        self.appeals = None
        if action == "kick" or (action == "ban" and menu.can_disable_ban_appeals):
            self.appeals = discord.ui.Select(
                min_values=0, max_values=1, required=False,
                options=[
                    discord.SelectOption(label="Allow appeals", value="allow", default=True),
                    discord.SelectOption(label="Disable appeals", value="disable"),
                ],
            )
            self.add_item(discord.ui.Label(text="Appeals", component=self.appeals))

        self.delete_message = None
        if menu.can_delete_message:
            self.delete_message = discord.ui.Checkbox()
            self.add_item(discord.ui.Label(text="Delete the selected message", component=self.delete_message))

    def punishment_options(self):
        reason = self.reason.value.strip()
        if not reason:
            raise ValueError("Enter a reason.")
        options = {"reason": reason}
        if self.action in DURATIONS:
            if not self.duration.values:
                raise ValueError("Choose a duration.")
            selected = self.duration.values[0]
            custom = self.custom.value.strip()
            if selected == "custom" and not custom:
                raise ValueError("Enter a custom duration.")
            if selected != "custom" and custom:
                raise ValueError("Choose Custom duration to use the duration you entered.")
            duration = custom if selected == "custom" else selected
            if self.action == "timeout":
                if duration.isascii() and duration.isdigit():
                    duration += " minutes"
                seconds = parse_duration(duration)
                if seconds is None or not 60 <= seconds <= 28 * 86400 or seconds % 60:
                    raise ValueError("Timeouts must be whole minutes between 1 minute and 28 days.")
                options["minutes"] = seconds // 60
            else:
                parse_duration(duration)
                options["duration"] = duration
        if self.action in {"kick", "ban"}:
            options["allow_appeals"] = self.appeals is None or self.appeals.values != ["disable"]
        return options

    async def on_submit(self, interaction):
        if not await self.menu.interaction_check(interaction):
            return
        try:
            options = self.punishment_options()
        except ValueError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        if self.menu.submitted:
            return await interaction.response.send_message("This punishment menu has already been used.", ephemeral=True)
        self.menu.submitted = True
        self.menu.stop()
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.menu.cog.apply_message_punishment(
            interaction, self.menu.evidence, self.action, options,
            proof=self.menu.proof, delete_selected=bool(self.delete_message and self.delete_message.value),
        )

    async def on_error(self, interaction, error):
        await super().on_error(interaction, error)
        content = "An error occurred while processing the punishment. Check the current punishment and moderation log before retrying."
        if interaction.response.is_done():
            await interaction.followup.send(content, ephemeral=True)
        else:
            await interaction.response.send_message(content, ephemeral=True)


class PunishmentMenu(discord.ui.View):
    def __init__(self, cog, moderator_id, evidence, actions, can_disable_ban_appeals, can_delete):
        super().__init__(timeout=300)
        self.cog = cog
        self.moderator_id = moderator_id
        self.evidence = evidence
        self.proof = snapshot_message(evidence)
        self.can_delete_message = can_delete
        self.can_disable_ban_appeals = can_disable_ban_appeals
        self.submitted = False
        self.action = discord.ui.Select(
            placeholder="Choose a punishment",
            options=[discord.SelectOption(label=action.title(), value=action) for action in actions],
        )
        self.action.callback = self.choose
        self.add_item(self.action)

    async def interaction_check(self, interaction):
        if (
            interaction.user.id == self.moderator_id
            and interaction.guild_id == self.evidence.guild.id
            and interaction.channel_id == self.evidence.channel.id
        ):
            return True
        await interaction.response.send_message("This punishment menu belongs to another moderator.", ephemeral=True)
        return False

    async def choose(self, interaction):
        if self.submitted:
            return await interaction.response.send_message("This punishment menu has already been used.", ephemeral=True)
        await interaction.response.send_modal(PunishmentForm(self, self.action.values[0]))
