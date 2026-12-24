import logging
import time
import json
import hashlib
import aiohttp
import discord
from redbot.core import commands, Config
from discord.ext import tasks
from datetime import datetime

INITIAL_AUDIT_LIMIT = 100

def parse_isodate(date_string):
    if not date_string:
        return None
    date_string = date_string.replace('Z', '+00:00')
    try:
        return datetime.fromisoformat(date_string)
    except ValueError:
        return None

class AuditLogger(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.config = Config.get_conf(self, identifier=83475923485739, force_registration=True)
        default_guild = {
            "api_key": None,
            "group_id": None,
            "log_channel_id": None,
            "max_safe_rank": 250,
            "last_log_keys": [],
            "last_log_time": None
        }
        self.config.register_guild(**default_guild)
        
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        self.role_refresh = {}
        self.group_roles = {} 
        self.log_loop.start()

    def cog_unload(self):
        self.log_loop.cancel()
        self.bot.loop.create_task(self.session.close())

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry):
        guild = entry.guild
        if await self.bot.cog_disabled_in_guild(self, guild):
            return
        config = self.config.guild(guild)
        channel_id = await config.log_channel_id()
        
        if not channel_id:
            return
            
        channel = guild.get_channel(channel_id)
        if not channel:
            return

        if entry.user and entry.user.id == self.bot.user.id:
            return

        is_dangerous = False
        danger_reason = ""
        action = entry.action

        if action == discord.AuditLogAction.bot_add:
            is_dangerous = True
            danger_reason = f"Added a bot to the server: **{getattr(entry.target, 'name', 'Unknown')}**"

        elif action == discord.AuditLogAction.webhook_create:
            is_dangerous = True
            danger_reason = f"Created a webhook: **{getattr(entry.target, 'name', 'Unknown')}**"

        elif action == discord.AuditLogAction.channel_delete:
            is_dangerous = True
            danger_reason = f"Deleted channel: **{getattr(entry.target, 'name', 'Unknown')}**"
            
        elif action == discord.AuditLogAction.ban:
            is_dangerous = True
            danger_reason = f"Banned server member: **{getattr(entry.target, 'name', 'Unknown')}**"

        elif action == discord.AuditLogAction.member_role_update:
            added_roles = getattr(entry.changes.after, 'roles', [])
            dangerous_roles = []
            
            for role_obj in added_roles:
                role = guild.get_role(role_obj.id)
                if role and (role.permissions.administrator or role.permissions.ban_members or role.permissions.manage_guild):
                    dangerous_roles.append(role.name)
            
            if dangerous_roles:
                is_dangerous = True
                roles_str = ", ".join(dangerous_roles)
                target_name = getattr(entry.target, 'name', 'Unknown User')
                danger_reason = f"Granted highly dangerous role(s) to **{target_name}**: `{roles_str}`"

        elif action == discord.AuditLogAction.role_update:
            old_perms = getattr(entry.changes.before, 'permissions', None)
            new_perms = getattr(entry.changes.after, 'permissions', None)
            
            if old_perms and new_perms:
                if not old_perms.administrator and new_perms.administrator:
                    is_dangerous = True
                    role_name = getattr(entry.target, 'name', 'Unknown Role')
                    danger_reason = f"Granted `Administrator` permission directly to role: **{role_name}**"

        if is_dangerous:
            embed = discord.Embed(
                title="⚠️ Dangerous Discord Action Detected",
                color=discord.Color.red(),
                timestamp=entry.created_at
            )
            actor = entry.user
            actor_name = actor.name if actor else "Unknown User"
            actor_id = actor.id if actor else "Unknown ID"
            
            embed.set_author(name=f"{actor_name} ({actor_id})", icon_url=actor.display_avatar.url if actor else None)
            embed.add_field(name="Action Type", value=f"`{action.name}`", inline=True)
            if entry.reason:
                embed.add_field(name="Reason", value=entry.reason, inline=False)
            embed.add_field(name="Details", value=danger_reason, inline=False)
            
            try:
                await channel.send(embed=embed)
            except discord.Forbidden:
                pass

    @tasks.loop(seconds=30.0)
    async def log_loop(self):
        await self.bot.wait_until_ready()
        
        for guild in self.bot.guilds:
            if await self.bot.cog_disabled_in_guild(self, guild):
                continue
            channel = None
            try:
                config = self.config.guild(guild)
                api_key = await config.api_key()
                group_id = await config.group_id()
                channel_id = await config.log_channel_id()
                max_safe_rank = await config.max_safe_rank()
                last_log_time_str = await config.last_log_time()
                
                if not (api_key and group_id and channel_id):
                    continue
                    
                channel = guild.get_channel(channel_id)
                if not channel:
                    continue

                if group_id not in self.group_roles or time.monotonic() >= self.role_refresh.get(group_id, 0):
                    roles_url = f"https://groups.roblox.com/v1/groups/{group_id}/roles"
                    async with self.session.get(roles_url) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            roles = {}
                            for role in data.get("roles", []):
                                roles[role["id"]] = role.get("rank", 0)
                            self.group_roles[group_id] = roles
                            self.role_refresh[group_id] = time.monotonic() + 300
                        else:
                            continue

                url = f"https://apis.roblox.com/legacy-groups/v1/groups/{group_id}/audit-log"
                headers = {"x-api-key": api_key}
                
                last_log_time = parse_isodate(last_log_time_str) if last_log_time_str else None
                delivered = set(await config.last_log_keys())
                new_logs = []
                cursor = None
                # Bound startup alerts by entry count even if Roblox returns short pages.
                # Once we have a checkpoint, fetch every page back to that timestamp.
                remaining = INITIAL_AUDIT_LIMIT if last_log_time is None else None
                seen_cursors = set()
                while True:
                    params = {"limit": 100, "sortOrder": "Desc"}
                    if cursor:
                        params["cursor"] = cursor
                    async with self.session.get(url, headers=headers, params=params, allow_redirects=False) as resp:
                        resp.raise_for_status()
                        data = await resp.json()
                    reached_previous = False
                    entries = data.get("data", [])
                    if remaining is not None:
                        entries = entries[:remaining]
                        remaining -= len(entries)
                    for item in entries:
                        created_at = parse_isodate(item.get("created"))
                        if not created_at:
                            continue
                        if last_log_time and created_at < last_log_time:
                            reached_previous = True
                            break
                        key = hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()
                        if created_at != last_log_time or key not in delivered:
                            new_logs.append((created_at, key, item))
                    next_cursor = data.get("nextPageCursor")
                    if remaining == 0 or reached_previous or not next_cursor:
                        break
                    if next_cursor in seen_cursors:
                        raise ValueError("Roblox returned a repeated cursor. Keeping the previous audit checkpoint.")
                    seen_cursors.add(next_cursor)
                    cursor = next_cursor

                if not new_logs:
                    continue
                    
                for created_at, key, item in reversed(new_logs):
                    if created_at != last_log_time:
                        delivered.clear()
                    if key in delivered:
                        continue
                    if await config.group_id() != group_id:
                        break
                    await self.process_roblox_log(channel, item, group_id, max_safe_rank)
                    delivered.add(key)
                    last_log_time = created_at
                    async with config.all() as state:
                        if state["group_id"] != group_id:
                            break
                        state.update(last_log_time=item["created"], last_log_keys=list(delivered))

            except Exception:
                logging.getLogger(__name__).exception("Audit sync failed for server %s", guild.id)

    async def process_roblox_log(self, channel, log, group_id, max_safe_rank):
        action_type = log.get("actionType", "")
        actor_data = log.get("actor", {})
        actor_user = actor_data.get("user", {})
        actor_username = actor_user.get("username", "Unknown")
        actor_display = actor_user.get("displayName", "Unknown")
        actor_id = actor_user.get("userId", 0)
        actor_name_str = f"{actor_display} (@{actor_username})"

        desc = log.get("description", {})
        created_at = parse_isodate(log.get("created"))

        is_dangerous = False
        danger_reason = ""
        action_lower = action_type.lower()

        if action_lower in ["changerank", "assign role", "unassign role"]:
            role_set_id = desc.get("NewRoleSetId") or desc.get("RoleSetId") or desc.get("RoleNameId")
            if role_set_id is not None:
                try:
                    role_set_id = int(role_set_id)
                except ValueError:
                    pass

            rank = self.group_roles.get(group_id, {}).get(role_set_id, 0)

            target_username = desc.get("TargetName", "Unknown")
            target_display = desc.get("TargetDisplayName", "Unknown")
            target_name_str = f"{target_display} (@{target_username})"

            role_name = desc.get("NewRoleSetName") or desc.get("RoleSetName") or desc.get("RoleName") or "Unknown Role"

            if rank >= max_safe_rank:
                is_dangerous = True
                danger_reason = f"{action_type}: **{target_name_str}** -> **{role_name}** (Rank {rank}, threshold: {max_safe_rank})."
            elif rank == 0:
                is_dangerous = True
                danger_reason = f"{action_type}: **{target_name_str}** -> **{role_name}** (rank unknown)."

        elif action_lower in ["spendgroupfunds"]:
            is_dangerous = True
            amount = desc.get("Amount", "Unknown")
            danger_reason = f"Spent **{amount}** Group Funds."

        elif action_lower in ["deletegroupasset", "update group asset"]:
            is_dangerous = True
            asset_name = desc.get("AssetName", "Unknown Asset")
            asset_type = desc.get("AssetType", "Asset")
            danger_reason = f"{action_type} ({asset_type}): **{asset_name}**."

        if is_dangerous:
            embed = discord.Embed(
                title="⚠️ Dangerous Roblox Action Detected",
                color=discord.Color.orange(),
                timestamp=created_at or datetime.utcnow()
            )
            embed.set_author(name=f"{actor_name_str} ({actor_id})", url=f"https://www.roblox.com/users/{actor_id}/profile")
            embed.add_field(name="Action Type", value=f"`{action_type}`", inline=True)
            embed.add_field(name="Details", value=danger_reason, inline=False)

            await channel.send(embed=embed)


    @commands.group(name="rblxaudit", aliases=["robloxaudit"])
    @commands.admin_or_permissions(manage_guild=True)
    async def rblxaudit(self, ctx):
        pass

    @rblxaudit.command(name="setup")
    async def rblxaudit_setup(self, ctx, group_id: int, channel: discord.TextChannel):
        await self.config.guild(ctx.guild).group_id.set(group_id)
        await self.config.guild(ctx.guild).log_channel_id.set(channel.id)
        
        await self.config.guild(ctx.guild).last_log_time.set(None)
        await self.config.guild(ctx.guild).last_log_keys.clear()
        self.group_roles.pop(group_id, None)
        
        await ctx.send(
            f"✅ Group ID set to `{group_id}` and logging to {channel.mention}. "
            f"Initial sync checks the latest {INITIAL_AUDIT_LIMIT} entries. Later polls check all new entries."
        )

    @rblxaudit.command(name="setkey")
    @commands.is_owner()
    async def rblxaudit_setkey(self, ctx):
        """Import a guild-specific key saved privately via Red."""
        service = f"roblox_{ctx.guild.id}"
        tokens = await self.bot.get_shared_api_tokens(service)
        if not tokens.get("api_key"):
            return await ctx.send(f"In DM use [p]set api {service} api_key YOUR_KEY then rerun this command.")
        await self.config.guild(ctx.guild).api_key.set(tokens["api_key"])
        await self.bot.remove_shared_api_tokens(service, "api_key")
        await ctx.send("API key imported.")

    @rblxaudit.command(name="saferank")
    async def rblxaudit_saferank(self, ctx, rank: int):
        if not 1 <= rank <= 255:
            return await ctx.send("⚠️ Rank must be between 1 and 255.")
        await self.config.guild(ctx.guild).max_safe_rank.set(rank)
        await ctx.send(f"✅ Max safe rank threshold set to `{rank}`.")

    @rblxaudit.command(name="test")
    async def rblxaudit_test(self, ctx):
        if not ctx.author.guild_permissions.administrator:
            return await ctx.send("❌ You must have Administrator permissions to run this test.")
            
        config = self.config.guild(ctx.guild)
        api_key = await config.api_key()
        group_id = await config.group_id()
        
        if not api_key or not group_id:
            return await ctx.send("⚠️ Please set both the group ID and API key first (`[p]rblxaudit setup` and `[p]rblxaudit setkey`).")
            
        url = f"https://apis.roblox.com/legacy-groups/v1/groups/{group_id}/audit-log"
        headers = {"x-api-key": api_key}
        
        try:
            async with self.session.get(url, headers=headers, allow_redirects=False) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    logs = data.get("data", [])
                    
                    limited_logs = logs[:5]
                    log_text = f"✅ **Connection successful! Last {len(limited_logs)} collected logs:**\n```json\n"
                    for log in limited_logs:
                        log_text += str(log) + "\n\n"
                    log_text += "```"
                    
                    try:
                        await ctx.author.send(log_text[:2000])
                        await ctx.send("✅ Test successful! I have DMs of the last 5 logs sent to you.")
                    except discord.Forbidden:
                        await ctx.send("❌ Connection successful, but I could not DM you. Please enable your DMs.")
                        
                elif resp.status == 400:
                    await ctx.send("❌ Connection failed: **Bad Request (400)**. Check that your Group ID is correct.")
                elif resp.status == 401:
                    await ctx.send("❌ Connection failed: **Unauthorized**. Please check your API key.")
                elif resp.status == 403:
                    await ctx.send("❌ Connection failed: **Forbidden**. Ensure your API key has audit log permissions for this group.")
                else:
                    await ctx.send(f"❌ Connection failed with HTTP Code `{resp.status}`.")
        except (aiohttp.ClientError, TimeoutError, ValueError):
            await ctx.send("Roblox audit request failed. Check the service and group configuration.")
