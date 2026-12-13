import discord


class PunishmentChanged(Exception):
    pass


class PunishmentConfirmView(discord.ui.View):
    def __init__(self, moderator_id, apply, *, label, changed_message):
        super().__init__(timeout=60)
        self.moderator_id = moderator_id
        self.apply = apply
        self.confirmed = False
        self.confirm.label = label
        self.changed_message = changed_message

    async def interaction_check(self, interaction):
        if interaction.user.id == self.moderator_id:
            return True
        await interaction.response.send_message("This confirmation belongs to another moderator.", ephemeral=True)
        return False

    @discord.ui.button(label="Confirm override", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        if self.confirmed:
            return await interaction.response.send_message("This confirmation has already been used.", ephemeral=True)
        self.confirmed = True
        self.stop()
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await self.apply(interaction)
        except PunishmentChanged:
            await interaction.followup.send(self.changed_message, ephemeral=True)
        except discord.HTTPException:
            await interaction.followup.send("Discord could not complete the action. Check the moderation log and bot permissions.", ephemeral=True)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        self.confirmed = True
        self.stop()
        await interaction.response.edit_message(view=None)
