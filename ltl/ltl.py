import discord
import asyncio
import logging
from redbot.core import commands, Config

class LastToLeave(commands.Cog):
    """Host 'Last to Leave VC' events with host protection and logging."""

    def __init__(self, bot):
        self.bot = bot
        self.config = Config.get_conf(self, identifier=9483726153, force_registration=True)
        self.config.register_guild(
            vc_id=None,
            participant_role_id=None,
            host_role_id=None,
            announce_channel_id=None,
            configured_by=None,
            participants=[],
            granted=[],
            is_active=False
        )

    @staticmethod
    def _allowed(member, role):
        return member and role and role.is_assignable() and (
            member.id == role.guild.owner_id or
            (member.guild_permissions.manage_roles and member.top_role > role)
        )

    async def _cleanup(self, guild, data, ids):
        role = guild.get_role(data["participant_role_id"])
        for uid in list(ids):
            if uid not in data["granted"]:
                continue
            member = guild.get_member(uid)
            if member and role:
                try:
                    await member.remove_roles(role, reason="Last to Leave cleanup")
                except discord.HTTPException:
                    logging.getLogger(__name__).exception("Event role cleanup failed for %s", uid)
                    continue
            data["granted"].remove(uid)

    async def cog_load(self):
        self.recovery = asyncio.create_task(self._recover())

    def cog_unload(self):
        self.recovery.cancel()

    async def _recover(self):
        await self.bot.wait_until_red_ready()
        for guild_id in await self.config.all_guilds():
            guild = self.bot.get_guild(guild_id)
            if guild and not await self.bot.cog_disabled_in_guild(self, guild):
                await self._reconcile(guild)

    @commands.group(name="ltl")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_events=True)
    async def ltl(self, ctx):
        """Commands for managing the Last to Leave VC event."""
        pass

    @ltl.command(name="setup")
    async def ltl_setup(self, ctx, vc: discord.VoiceChannel, participant_role: discord.Role, host_role: discord.Role, announce_channel: discord.TextChannel = None):
        """Setup the VC, Participant Role, Host Role, and Logging channel."""
        if participant_role == host_role or not self._allowed(ctx.author, participant_role):
            return await ctx.send("Choose a distinct participant role you and the bot can manage.")
        async with self.config.guild(ctx.guild).all() as data:
            if data["is_active"] or data["granted"]:
                return await ctx.send("Finish the current event and role cleanup first.")
            data.update(vc_id=vc.id, participant_role_id=participant_role.id, host_role_id=host_role.id,
                        announce_channel_id=(announce_channel or ctx.channel).id, configured_by=ctx.author.id)
        await ctx.send("Event settings saved.")

    @ltl.command(name="start")
    async def ltl_start(self, ctx):
        guild = ctx.guild
        async with self.config.guild(guild).all() as data:
            if data["is_active"]:
                return await ctx.send("An event is already active.")
            role = guild.get_role(data["participant_role_id"])
            host = guild.get_role(data["host_role_id"])
            vc = guild.get_channel(data["vc_id"])
            manager = guild.get_member(data["configured_by"]) if data["configured_by"] else None
            if not vc or not host or not self._allowed(manager, role):
                return await ctx.send("Run ltl setup with a role manager to validate event roles.")
            await self._cleanup(guild, data, data["granted"])
            if data["granted"]:
                return await ctx.send("Resolve the previous event’s role permissions before starting.")
            players = [m for m in vc.members if not m.bot and host not in m.roles]
            if len(players) < 2:
                return await ctx.send("At least two participants must be in the voice channel.")
            try:
                for member in players:
                    if role not in member.roles:
                        await member.add_roles(role, reason="Last to Leave")
                        data["granted"].append(member.id)
            except discord.HTTPException:
                await self._cleanup(guild, data, data["granted"])
                return await ctx.send("Start failed. Check role permissions before retrying.")
            data.update(is_active=True, participants=[m.id for m in players])
        await ctx.send("Event started!")
        await self._reconcile(guild)

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        if before.channel == after.channel or not before.channel:
            return
        if await self.bot.cog_disabled_in_guild(self, member.guild):
            return
        if before.channel.id == await self.config.guild(member.guild).vc_id():
            await self._reconcile(member.guild, member, before.channel)

    async def _reconcile(self, guild, departed=None, vc=None):
        notices = []
        async with self.config.guild(guild).all() as data:
            if not data["is_active"]:
                await self._cleanup(guild, data, data["granted"])
                return
            vc = vc or guild.get_channel(data["vc_id"])
            roster = data["participants"]
            if not roster:
                # Pre-upgrade events have no record of which roles the bot granted.
                role = guild.get_role(data["participant_role_id"])
                host = guild.get_role(data["host_role_id"])
                players = [m for m in vc.members if not m.bot and host not in m.roles and role in m.roles] if vc else []
            else:
                players = [m for m in vc.members if m.id in roster and m != departed] if vc else []
            if departed and (departed.id in roster if roster else role in departed.roles):
                notices.append(discord.Embed(title="Player eliminated", description=f"{departed.name} has left!"))
            data["is_active"] = len(players) > 1
            remaining = [m.id for m in players] if data["is_active"] else []
            data["participants"] = remaining
            await self._cleanup(guild, data, set(data["granted"]) - set(remaining))
            if len(players) == 1:
                notices.append(discord.Embed(title="Winner!", description=f"{players[0].mention} is the last to leave!"))
            channel = guild.get_channel(data["announce_channel_id"])
        if channel:
            for embed in notices:
                await channel.send(embed=embed)


async def setup(bot):
    await bot.add_cog(LastToLeave(bot))
