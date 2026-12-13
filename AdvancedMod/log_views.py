import re

import discord


DETAILS_PER_PAGE = 1000
PAGE_SUFFIX = re.compile(r"(?:^| · )Page (\d+)/\d+$")


def render_log(record, page=0, *, forwarded=False):
    template = record["embed"]
    fields = [
        field.copy() for field in template.get("fields", ())
        if field["name"] not in {"Reason", "Edited by", "Source server"}
    ]
    embed = discord.Embed.from_dict({**template, "fields": fields})
    details = record["details"] or "No reason provided."
    revision = record.get("revision", 0)
    label = f"Reason (Edit #{revision})" if revision else "Reason"
    if forwarded:
        description = f"**{label}**\n{details}"
        if len(description) > 4096:
            source = record.get("jump_url")
            suffix = f"\n… [Read all pages in the source log]({source})" if source else "\n… Additional details were shortened."
            description = description[:4096 - len(suffix)] + suffix
        embed.description = description
    else:
        total = (len(details) + DETAILS_PER_PAGE - 1) // DETAILS_PER_PAGE
        page = max(0, min(page, total - 1))
        start = page * DETAILS_PER_PAGE
        embed.insert_field_at(2, name=label, value=details[start:start + DETAILS_PER_PAGE], inline=False)
        if total > 1:
            footer = embed.footer.text
            embed.set_footer(text=f"{footer} · Page {page + 1}/{total}" if footer else f"Page {page + 1}/{total}")
    if record.get("editor"):
        embed.add_field(name="Edited by", value=record["editor"], inline=False)
    return embed


class LogDetailsModal(discord.ui.Modal, title="Edit log details"):
    details = discord.ui.TextInput(label="Reason", style=discord.TextStyle.paragraph, max_length=4000)

    def __init__(self, view, message, record):
        super().__init__(timeout=600)
        self.log_view = view
        self.log_message = message
        self.revision = record.get("revision", 0)
        if len(record["details"]) <= 4000:
            self.details.default = record["details"]

    async def on_submit(self, interaction):
        record = await self.log_view.get_record(interaction, self.log_message)
        if record is None:
            return
        details = self.details.value.strip()
        if not details:
            return await interaction.response.send_message("Enter a reason for the log.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.log_view.cog.edit_log_details(interaction, self.log_message, self.revision, details)


class LogEvidenceModal(discord.ui.Modal, title="Add evidence"):
    def __init__(self, view, message):
        super().__init__(timeout=600)
        self.log_view = view
        self.log_message = message
        self.link = discord.ui.TextInput(required=False, max_length=1000)
        self.add_item(discord.ui.Label(text="Evidence link", component=self.link))
        self.upload = discord.ui.FileUpload(required=False, max_values=1)
        self.add_item(discord.ui.Label(text="Evidence attachment", component=self.upload))

    async def on_submit(self, interaction):
        if await self.log_view.get_record(interaction, self.log_message) is None:
            return
        link = self.link.value.strip()
        attachment = self.upload.values[0] if self.upload.values else None
        if not link and attachment is None:
            return await interaction.response.send_message("Enter a link or upload a file.", ephemeral=True)
        if link and attachment is not None:
            return await interaction.response.send_message("Choose a link or a file. Add the other in a separate entry.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.log_view.cog.add_log_evidence(interaction, self.log_message, link, attachment)


class LogView(discord.ui.View):
    def __init__(self, cog, *, paginated=True):
        super().__init__(timeout=None)
        self.cog = cog
        self.previous.disabled = not paginated
        self.next.disabled = not paginated

    async def get_record(self, interaction, message):
        if (
            interaction.guild is not None
            and message.channel.id == interaction.channel_id
            and message.author.id == self.cog.bot.user.id
            and interaction.permissions.view_channel
            and await self.cog._has_level_member(interaction.guild, interaction.user, 1)
        ):
            record = await self.cog.log_record(interaction.guild.id, message.id).all()
            if record.get("channel_id") == message.channel.id:
                return record
        await interaction.response.send_message("You need Class I and access to this moderation log.", ephemeral=True)
        return None

    @discord.ui.button(label="Add evidence", style=discord.ButtonStyle.primary, custom_id="advmod:log:evidence")
    async def evidence(self, interaction, button):
        if await self.get_record(interaction, interaction.message) is not None:
            await interaction.response.send_modal(LogEvidenceModal(self, interaction.message))

    @discord.ui.button(label="Edit details", custom_id="advmod:log:details")
    async def edit_details(self, interaction, button):
        record = await self.get_record(interaction, interaction.message)
        if record is not None:
            await interaction.response.send_modal(LogDetailsModal(self, interaction.message, record))

    async def turn_page(self, interaction, step):
        async with self.cog._log_lock:
            record = await self.get_record(interaction, interaction.message)
            if record is not None:
                match = PAGE_SUFFIX.search(interaction.message.embeds[0].footer.text or "")
                page = int(match[1]) - 1 if match else 0
                await interaction.response.edit_message(embed=render_log(record, page + step))

    @discord.ui.button(label="Previous", custom_id="advmod:log:previous")
    async def previous(self, interaction, button):
        await self.turn_page(interaction, -1)

    @discord.ui.button(label="Next", custom_id="advmod:log:next")
    async def next(self, interaction, button):
        await self.turn_page(interaction, 1)
