import logging
from typing import Optional
import discord
from redbot.core import commands, Config

class RoleAutomation(commands.Cog):
    """Automate role replacements and condition audits."""

    def __init__(self, bot):
        self.bot = bot
        self.config = Config.get_conf(self, identifier=8675309123, force_registration=True)
        
        default_guild = {
            "configured_by": {},
            "trigger_role": None,
            "replacement_role": None,
            "audit_trigger_role": None,
            "audit_required_role": None
        }
        self.config.register_guild(**default_guild)

    @staticmethod
    def _allowed(actor, role):
        return bool(actor and role and role.is_assignable() and (
            actor.id == role.guild.owner_id or
            (actor.guild_permissions.manage_roles and actor.top_role > role)
        ))

    async def _configure(self, ctx, key, role):
        if not self._allowed(ctx.author, role):
            return await ctx.send("Choose a role both you and the bot can manage.")
        async with self.config.guild(ctx.guild).all() as data:
            if key in ("trigger_role", "replacement_role"):
                other = "trigger_role" if key == "replacement_role" else "replacement_role"
                if data[other] == role.id:
                    return await ctx.send("Trigger and replacement must be different.")
            data[key] = role.id
            data["configured_by"][key] = ctx.author.id
        await ctx.send(f"Saved {key.replace('_', ' ')} as {role.name}.")

    async def _swap(self, member, trigger, replacement):
        data = await self.config.guild(member.guild).all()
        if trigger == replacement:
            return False
        for key, role in (("trigger_role", trigger), ("replacement_role", replacement)):
            actor_id = data["configured_by"].get(key)
            actor = member.guild.get_member(actor_id) if actor_id else None
            if (not self._allowed(actor, trigger) or not self._allowed(actor, replacement)
                    or role.id != data[key]):
                return False
        added = replacement not in member.roles
        if added:
            await member.add_roles(replacement, reason="Role automation")
        try:
            await member.remove_roles(trigger, reason="Role automation")
        except discord.HTTPException:
            if added:
                await member.remove_roles(replacement, reason="Rollback failed role swap")
            raise
        return True

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        if before.roles == after.roles or await self.bot.cog_disabled_in_guild(self, after.guild):
            return
        data = await self.config.guild(after.guild).all()
        trigger = next((r for r in after.roles if r.id == data["trigger_role"] and r not in before.roles), None)
        if trigger and data["replacement_role"]:
            try:
                await self._swap(after, trigger, after.guild.get_role(data["replacement_role"]))
            except discord.HTTPException:
                logging.getLogger(__name__).exception("Failed to swap roles for member %s", after.id)

    @commands.hybrid_command(name="updateroles")
    @commands.guild_only()
    async def update_roles(self, ctx: commands.Context, member: Optional[discord.Member] = None):
        """Manually trigger the role replacement setup for yourself or another player."""
        guild = ctx.guild
        author = ctx.author
        
        if member is None:
            member = author
            
        if member != author:
            is_admin = author.guild_permissions.administrator or await self.bot.is_admin(author)
            if not is_admin:
                await ctx.send("❌ You can only run this command on yourself. Administrators can run it on other players.", ephemeral=True)
                return

        trigger_id = await self.config.guild(guild).trigger_role()
        replacement_id = await self.config.guild(guild).replacement_role()

        if not trigger_id or not replacement_id:
            await ctx.send("❌ Role automation is not fully configured on this server yet.", ephemeral=True)
            return

        trigger_role = guild.get_role(trigger_id)
        replacement_role = guild.get_role(replacement_id)

        if not trigger_role or not replacement_role:
            await ctx.send("❌ Configured automation roles could not be found in the server.", ephemeral=True)
            return

        if trigger_role not in member.roles:
            if member == author:
                await ctx.send(f"ℹ️ You do not currently have the required trigger role (**{trigger_role.name}**). No changes were made.", ephemeral=True)
            else:
                await ctx.send(f"ℹ️ **{member.display_name}** does not have the trigger role (**{trigger_role.name}**). No changes were made.", ephemeral=True)
            return

        try:
            if not await self._swap(member, trigger_role, replacement_role):
                return await ctx.send("An authorized role manager must reconfigure both roles.", ephemeral=True)

            if member == author:
                await ctx.send(f"✅ Successfully updated your roles! Removed **{trigger_role.name}** and added **{replacement_role.name}**.", ephemeral=True)
            else:
                await ctx.send(f"✅ Successfully updated roles for **{member.display_name}**! Removed **{trigger_role.name}** and added **{replacement_role.name}**.", ephemeral=True)
        except discord.Forbidden:
            await ctx.send("❌ I do not have permission to modify these roles. Please check my role hierarchy position.", ephemeral=True)
        except discord.HTTPException:
            await ctx.send("❌ An error occurred while communicating with Discord to update roles.", ephemeral=True)

    @commands.group()
    @commands.guild_only()
    @commands.admin_or_permissions(manage_roles=True)
    async def roleauto(self, ctx: commands.Context):
        """Manage role automation configurations."""
        pass

    @roleauto.command(name="trigger")
    async def set_trigger(self, ctx: commands.Context, role: discord.Role):
        """Set the role that triggers the swap-out behavior."""
        await self._configure(ctx, "trigger_role", role)

    @roleauto.command(name="replacement")
    async def set_replacement(self, ctx: commands.Context, role: discord.Role):
        """Set the role that replaces the trigger role."""
        await self._configure(ctx, "replacement_role", role)

    @roleauto.command(name="audittrigger")
    async def set_audit_trigger(self, ctx: commands.Context, role: discord.Role):
        """Set the role checked during an audit (Role A)."""
        await self._configure(ctx, "audit_trigger_role", role)

    @roleauto.command(name="auditrequired")
    async def set_audit_required(self, ctx: commands.Context, role: discord.Role):
        """Set the role required to keep the audit trigger role (Role B)."""
        await self._configure(ctx, "audit_required_role", role)

    @roleauto.command(name="runaudit")
    async def run_audit(self, ctx: commands.Context):
        """Audit all members. Removes Role A if they lack Role B."""
        guild = ctx.guild
        trigger_id = await self.config.guild(guild).audit_trigger_role()
        required_id = await self.config.guild(guild).audit_required_role()

        if not trigger_id or not required_id:
            return await ctx.send("❌ Error: Please configure both audit roles first using `[p]roleauto audittrigger` and `[p]roleauto auditrequired`.")

        trigger_role = guild.get_role(trigger_id)
        required_role = guild.get_role(required_id)

        if not trigger_role or not required_role:
            return await ctx.send("❌ Error: One or both configured audit roles no longer exist in this server.")

        if not self._allowed(ctx.author, trigger_role) or not self._allowed(ctx.author, required_role):
            return await ctx.send("You and the bot must be able to manage both audit roles.")
        if not guild.chunked:
            await guild.chunk()
        if not guild.chunked:
            return await ctx.send("Member list incomplete. Audit cancelled.")
        status_msg = await ctx.send("🔄 Scanning server members and adjusting roles. This may take a moment...")
        
        removed_count = 0
        failed_count = 0

        for member in guild.members:
            if trigger_role in member.roles and required_role not in member.roles:
                try:
                    await member.remove_roles(trigger_role, reason="Role Automation Audit: Missing required role relationship.")
                    removed_count += 1
                except (discord.Forbidden, discord.HTTPException):
                    failed_count += 1

        await status_msg.edit(
            content=f"📊 **Audit Complete!**\n"
                    f"- Members updated (Role removed): `{removed_count}`\n"
                    f"- Failed updates (Hierarchy/Permissions issue): `{failed_count}`"
        )
