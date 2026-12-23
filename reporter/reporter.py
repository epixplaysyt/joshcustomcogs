import time
import discord
from discord import app_commands
from redbot.core import commands, Config
from redbot.core.bot import Red

class ResolveView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Mark Resolved", style=discord.ButtonStyle.success, custom_id="resolve_report_button")
    async def resolve_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.permissions.manage_messages:
            return await interaction.response.send_message("Manage Messages permission is required.", ephemeral=True)
        await interaction.response.defer()
        if await self.cog.bot.cog_disabled_in_guild(self.cog, interaction.guild):
            return
        group = self.cog.config.guild(interaction.guild)
        if interaction.channel_id != await group.report_channel():
            return await interaction.followup.send("This is no longer the report channel.", ephemeral=True)
        mid = str(interaction.message.id)
        async with group.reports() as reports:
            record = reports.get(mid)
            if record and record["resolved"]:
                return await interaction.followup.send("Already resolved.", ephemeral=True)
            embed = interaction.message.embeds[0].copy()
            if record is None:
                # Migrate reports posted before the persistent registry was introduced.
                try:
                    reporter_id = int(embed.fields[1].value.split("ID: `")[1].split("`")[0])
                except (ValueError, IndexError):
                    return await interaction.followup.send("Unknown report.", ephemeral=True)
                record = dict(reporter=reporter_id, source=None)
            reporter_id = record.get("reporter")
            embed.color = discord.Color.green()
            embed.title = "✅ Message Reported (Resolved)"
            embed.set_footer(text=f"Resolved by {interaction.user.display_name}")
            await interaction.edit_original_response(content=f"Resolved by {interaction.user.mention}", embed=embed, view=None)
            reports[mid] = dict(record, resolved=True, reporter=None, updated=time.time())
        if not reporter_id:
            return

        try:
            user = await interaction.client.fetch_user(reporter_id)
            dm_embed = discord.Embed(
                title="✅ Report Resolved",
                description="Your recent report has been dealt with.\n\nThe result cannot be revealed for confidentiality reasons. Thank you for helping keep the server safe.",
                color=discord.Color.green(),
                timestamp=discord.utils.utcnow()
            )
            await user.send(embed=dm_embed)
        except discord.HTTPException:
            pass


class ReportModal(discord.ui.Modal):
    def __init__(self, message: discord.Message, cog):
        super().__init__(title="Report Message")
        self.message = message
        self.cog = cog
        self.config = cog.config

        self.extra_info = discord.ui.TextInput(
            label="Additional Information (Optional)",
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=1024
        )
        self.add_item(self.extra_info)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        guild_data = await self.config.guild(interaction.guild).all()
        channel_id = guild_data["report_channel"]
        mod_role_id = guild_data["mod_role"]

        report_channel = interaction.guild.get_channel(channel_id)
        if not report_channel:
            await interaction.followup.send("The configured report channel could not be found.", ephemeral=True)
            return

        embed = discord.Embed(
            title="🚨 Message Reported",
            description=self.message.content or "*No text content*",
            color=discord.Color.red(),
            timestamp=discord.utils.utcnow()
        )
        embed.add_field(name="Reported User", value=f"{self.message.author.mention}\nID: `{self.message.author.id}`", inline=True)
        embed.add_field(name="Reporter", value=f"{interaction.user.mention}\nID: `{interaction.user.id}`", inline=True)
        embed.add_field(name="Location", value=f"{self.message.channel.mention}", inline=False)
        
        if self.extra_info.value.strip():
            embed.add_field(name="Additional Info", value=self.extra_info.value.strip(), inline=False)

        embed.add_field(name="Message Link", value=f"[Click here to jump to message]({self.message.jump_url})", inline=False)

        if self.message.attachments:
            embed.add_field(name="Attachments", value=f"{len(self.message.attachments)} attachment(s) included.", inline=False)
            first_attachment = self.message.attachments[0]
            if first_attachment.filename.lower().endswith(('.png', '.jpg', '.jpeg', '.gif', '.webp')):
                embed.set_image(url=first_attachment.url)

        content = ""
        if mod_role_id:
            mod_role = interaction.guild.get_role(mod_role_id)
            if mod_role:
                content = mod_role.mention

        if await self.cog.bot.cog_disabled_in_guild(self.cog, interaction.guild):
            return
        async with self.config.guild(interaction.guild).reports() as reports:
            now = time.time()
            for key, record in list(reports.items()):
                if record["resolved"] and now - record["updated"] > 86400:
                    del reports[key]
            if any(r["source"] == self.message.id for r in reports.values()):
                return await interaction.followup.send("Staff already received a report for this message.", ephemeral=True)
            if any(r["reporter"] == interaction.user.id and now - r["updated"] < 30 for r in reports.values()):
                return await interaction.followup.send("Wait 30 seconds between reports.", ephemeral=True)
            try:
                sent = await report_channel.send(content=content, embed=embed, view=ResolveView(self.cog))
            except discord.HTTPException:
                return await interaction.followup.send("Unable to deliver this report. Contact staff.", ephemeral=True)
            reports[str(sent.id)] = dict(source=self.message.id, reporter=interaction.user.id, updated=now, resolved=False)
        await interaction.followup.send("Thank you. Staff received your report.", ephemeral=True)


class MessageReporter(commands.Cog):
    def __init__(self, bot: Red):
        self.bot = bot
        self.config = Config.get_conf(self, identifier=9483726154, force_registration=True)
        self.config.register_guild(report_channel=None, mod_role=None, reports={})
        
        self.ctx_menu = app_commands.ContextMenu(
            name="Report Message",
            callback=self._report_message,
        )

    async def red_delete_data_for_the_user(self, *, user_id, **kwargs):
        for gid in await self.config.all_guilds():
            async with self.config.guild_from_id(gid).reports() as reports:
                for record in reports.values():
                    if record.get("reporter") == user_id:
                        record["reporter"] = None

    async def cog_load(self):
        self.bot.tree.add_command(self.ctx_menu)
        self.bot.add_view(ResolveView(self))

    async def cog_unload(self):
        self.bot.tree.remove_command(self.ctx_menu.name, type=self.ctx_menu.type)

    @commands.guild_only()
    @commands.admin_or_permissions(manage_guild=True)
    @commands.command()
    async def setreportchannel(self, ctx: commands.Context, channel: discord.TextChannel):
        await self.config.guild(ctx.guild).report_channel.set(channel.id)
        await ctx.send(f"✅ Reports will now be sent to {channel.mention}.")

    @commands.guild_only()
    @commands.admin_or_permissions(manage_guild=True)
    @commands.command()
    async def setreportrole(self, ctx: commands.Context, role: discord.Role):
        await self.config.guild(ctx.guild).mod_role.set(role.id)
        await ctx.send(f"✅ The {role.name} role will now be pinged for new reports.")

    async def _report_message(self, interaction: discord.Interaction, message: discord.Message):
        if not interaction.guild:
            await interaction.response.send_message("This can only be used in a server.", ephemeral=True)
            return

        channel_id = await self.config.guild(interaction.guild).report_channel()
        
        if not channel_id:
            await interaction.response.send_message("The report channel has not been set up.", ephemeral=True)
            return

        await interaction.response.send_modal(ReportModal(message, self))
