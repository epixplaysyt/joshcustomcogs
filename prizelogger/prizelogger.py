import aiohttp
import asyncio
import logging
import discord
from redbot.core import commands, Config
from discord.ext import tasks

log = logging.getLogger("red.prizelogger")

class PayoutTracker(commands.Cog):

    def __init__(self, bot):
        self.bot = bot
        self.config = Config.get_conf(self, identifier=9384759283, force_registration=True)
        
        default_global = {
            "api_key": None,
            "list_id": None,
            "cf_discord": None,
            "cf_roblox": None,
            "cf_prize": None,
            "cf_category": None,
            "cf_authoriser": None,
            "tracked_tasks": {}
        }
        default_guild = {
            "payout_role": None
        }
        self.config.register_global(**default_global)
        self.config.register_guild(**default_guild)
        self._sync_lock = asyncio.Lock()
        self.check_tasks_loop.start()

    def cog_unload(self):
        self.check_tasks_loop.cancel()

    @commands.group()
    @commands.is_owner()
    async def clickupset(self, ctx):
        pass

    @clickupset.command(name="key")
    @commands.dm_only()
    async def set_api_key(self, ctx, key: str):
        await self.config.api_key.set(key)
        await ctx.send("ClickUp API Key has been saved.")

    @clickupset.command(name="discordfield")
    async def discord_field(self, ctx, field_id: str):
        """Choose a ClickUp text field containing the recipient's Discord ID."""
        await self.config.cf_discord.set(field_id)
        await ctx.send("Discord ID field saved. Unlinked tasks are skipped.")

    @clickupset.command(name="list")
    async def set_list_id(self, ctx, list_id: str):
        await self.config.list_id.set(list_id)
        await ctx.send("ClickUp List ID has been saved.")

    @clickupset.command(name="fields")
    async def set_fields(self, ctx, roblox_id: str, prize_id: str, category_id: str, authoriser_id: str):
        await self.config.cf_roblox.set(roblox_id)
        await self.config.cf_prize.set(prize_id)
        await self.config.cf_category.set(category_id)
        await self.config.cf_authoriser.set(authoriser_id)
        await ctx.send("Custom field IDs saved successfully.")

    @clickupset.command(name="role")
    async def set_role(self, ctx, role: discord.Role):
        await self.config.guild(ctx.guild).payout_role.set(role.id)
        await ctx.send(f"Payout role has been set to `{role.name}`.")

    @commands.command()
    @commands.guild_only()
    async def logpayout(self, ctx, user: discord.Member, roblox_username: str, prize: str, *, prize_category: str):
        role_id = await self.config.guild(ctx.guild).payout_role()
        if not role_id:
            return await ctx.send("The payout role has not been configured. Use `[p]clickupset role` first.")
            
        has_role = any(role.id == role_id for role in ctx.author.roles)
        if not has_role and ctx.author.id not in self.bot.owner_ids:
            return await ctx.send("You do not have the required role to log payouts.")

        config = await self.config.all()
        
        if not all([config["api_key"], config["list_id"], config["cf_roblox"], config["cf_prize"], config["cf_category"], config["cf_authoriser"]]):
            return await ctx.send("ClickUp configuration is incomplete. Use `[p]clickupset` first.")

        url = f"https://api.clickup.com/api/v2/list/{config['list_id']}/task"
        headers = {
            "Authorization": config["api_key"],
            "Content-Type": "application/json"
        }

        payload = {
            "name": user.name,
            "status": "LOGGED",
            "custom_fields": [
                {"id": config["cf_roblox"], "value": roblox_username},
                {"id": config["cf_prize"], "value": prize},
                {"id": config["cf_category"], "value": prize_category},
                {"id": config["cf_authoriser"], "value": ctx.author.name}
            ]
        }

        if config["cf_discord"]:
            payload["custom_fields"].append({"id": config["cf_discord"], "value": str(user.id)})
        async with self._sync_lock:
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
                    async with session.post(url, json=payload, headers=headers, allow_redirects=False) as response:
                        if response.status not in (200, 201):
                            return await ctx.send(f"ClickUp returned HTTP {response.status}. Check the task list before retrying.")
                        task = await response.json()
            except (aiohttp.ClientError, TimeoutError, ValueError):
                return await ctx.send("Creation could not be verified. Check ClickUp before retrying.")
            if not task.get("id"):
                return await ctx.send("ClickUp omitted the task ID. Check the list before retrying.")
            task_id = str(task["id"])
            record = dict(user_id=user.id, guild_id=ctx.guild.id, status="LOGGED",
                          due_date=task.get("due_date"), roblox_username=roblox_username,
                          prize=prize, category=prize_category, message_id=None)
            await self.config.tracked_tasks.set_raw(task_id, value=record)
            display = self.determine_display_status("LOGGED", record["due_date"])
            embed = self.build_embed(display, roblox_username, prize, prize_category, record["due_date"])
            try:
                msg = await user.send(content="🎉 **Congratulations!** You have a payout logged!", embed=embed)
            except discord.HTTPException:
                return await ctx.send(f"Task {task_id} created. DM queued for retry.")
            record.update(message_id=msg.id, channel_id=msg.channel.id)
            await self.config.tracked_tasks.set_raw(task_id, value=record)
        await ctx.send(f"Payout logged for {user.name} (task {task_id}).")

    def build_embed(self, display_status, roblox_username, prize, category, due_date=None):
        color_map = {
            "Logged": discord.Color.orange(),
            "Scheduled": discord.Color.gold(),
            "Paid out": discord.Color.green()
        }
        emoji_map = {
            "Logged": "📝",
            "Scheduled": "⏳",
            "Paid out": "✅"
        }
        
        status_emoji = emoji_map.get(display_status, "🔍")
        
        embed = discord.Embed(
            title="💸 Payout Status",
            color=color_map.get(display_status, discord.Color.blue())
        )
        embed.add_field(name="📊 Current Status", value=f"`{status_emoji} {display_status}`", inline=False)
        
        if display_status == "Scheduled" and due_date:
            try:
                timestamp = int(int(due_date) / 1000)
                embed.add_field(name="🕒 Scheduled Date", value=f"<t:{timestamp}:F> (<t:{timestamp}:R>)", inline=False)
            except (ValueError, TypeError):
                pass
                
        embed.add_field(name="🎮 Roblox Username:", value=f"`{roblox_username}`", inline=True)
        embed.add_field(name="🎁 Payout:", value=f"`{prize}`", inline=True)
        embed.add_field(name="📁 Category:", value=f"`{category}`", inline=True)
        
        return embed

    def determine_display_status(self, raw_status, due_date):
        if raw_status.upper() in ["PAID OUT", "PAID"]:
            return "Paid out"
        if due_date:
            return "Scheduled"
        return "Logged"

    def extract_custom_field(self, task_data, field_id):
        if not field_id or "custom_fields" not in task_data:
            return "N/A"
        for cf in task_data["custom_fields"]:
            if cf.get("id") == field_id:
                val = cf.get("value")
                if val is not None:
                    return str(val)
        return "N/A"

    @tasks.loop(minutes=5)
    async def check_tasks_loop(self):
        async with self._sync_lock:
            await self._poll()

    async def _poll(self):
        config = await self.config.all()
        if not config["api_key"] or not config["list_id"]:
            return
        url = f"https://api.clickup.com/api/v2/list/{config['list_id']}/task"
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
                page = 0
                while True:
                    async with session.get(url, headers={"Authorization": config["api_key"]}, params={"include_closed": "true", "page": page}, allow_redirects=False) as response:
                        if 300 <= response.status < 400:
                            log.warning("Unexpected ClickUp redirect. Poll skipped.")
                            return
                        response.raise_for_status()
                        data = await response.json()
                    api_tasks = data.get("tasks", [])
                    for task in api_tasks:
                        try:
                            await self._sync_task(task, config)
                        except (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError):
                            log.warning("Payout notification failed for task %s; retrying on the next poll", task.get("id"))
                    if data.get("last_page") is True or not api_tasks:
                        break
                    page += 1
        except (aiohttp.ClientError, asyncio.TimeoutError):
            log.warning("Could not fetch payout tasks; retrying on the next poll")

    async def _sync_task(self, task, config):
        raw_status = task.get("status", {}).get("status", "").upper()
        task_id = task.get("id")
        if raw_status == "UNLOGGED" or not task_id:
            return
        due_date = task.get("due_date")
        record = {
            "status": raw_status,
            "due_date": due_date,
            "roblox_username": self.extract_custom_field(task, config["cf_roblox"]),
            "prize": self.extract_custom_field(task, config["cf_prize"]),
            "category": self.extract_custom_field(task, config["cf_category"]),
        }
        tracked = config["tracked_tasks"]
        previous = tracked.get(task_id)
        if previous:
            if all(previous.get(key) == value for key, value in record.items()) and previous.get("message_id"):
                return
            record = {**previous, **record}
        else:
            uid = self.extract_custom_field(task, config.get("cf_discord"))
            if not uid.isascii() or not uid.isdecimal() or not 15 <= len(uid) <= 20:
                return
            record["user_id"] = int(uid)
        if record.get("guild_id"):
            guild = self.bot.get_guild(record["guild_id"])
            if not guild or await self.bot.cog_disabled_in_guild(self, guild):
                return
        display_status = self.determine_display_status(raw_status, due_date)
        updated = await self.update_user_embed(record, display_status, due_date)
        if updated:
            await self.config.tracked_tasks.set_raw(task_id, value=updated)
            tracked[task_id] = updated

    async def update_user_embed(self, task_record, display_status, due_date):
        user = self.bot.get_user(task_record["user_id"]) or await self.bot.fetch_user(task_record["user_id"])
        channel = await user.create_dm()
        embed = self.build_embed(display_status, task_record.get("roblox_username", "N/A"), task_record.get("prize", "N/A"), task_record.get("category", "N/A"), due_date)
        content = "🎉 **Congratulations!** Your payout status has been updated!"
        if task_record.get("message_id"):
            try:
                message = await channel.fetch_message(task_record["message_id"])
                await message.edit(content=content, embed=embed)
                return dict(task_record)
            except discord.NotFound:
                pass
        message = await user.send(content=content, embed=embed)
        return {**task_record, "message_id": message.id, "channel_id": message.channel.id}

    @check_tasks_loop.before_loop
    async def before_check_tasks(self):
        await self.bot.wait_until_ready()

async def setup(bot):
    await bot.add_cog(PayoutTracker(bot))
