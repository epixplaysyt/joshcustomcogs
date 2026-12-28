import asyncio
import re
from contextlib import suppress
import discord
from redbot.core import commands, Config
from redbot.core.utils.chat_formatting import humanize_timedelta
from discord import app_commands
from discord.ext import tasks
import io
import datetime

from .claims import ClaimsMixin
from .relay import RelayMixin, NO_MENTIONS, add_reply_context, reply_message_id, reply_reference
from .transcripts import render_transcript, TranscriptAttachmentError

from .views import EmbedBuilderView, TicketConfirmationView, ReplyConfirmationView, UserCloseConfirmationView

def format_response_average(total_seconds, count):
    if not count:
        return "No responses measured yet"
    seconds = total_seconds / count
    if seconds < 1:
        return "<1 second"
    return humanize_timedelta(seconds=round(seconds))


class Modmail(ClaimsMixin, RelayMixin, commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.config = Config.get_conf(self, identifier=8472938475, force_registration=True)
        
        self.config.register_global(default_guild_id=None)
        
        self.config.register_guild(
            log_channel_id=None,
            ticket_category_id=None,
            escalation_role_id=None,
            main_guild_id=None,
            immune_roles=[],
            blocked_users=[],
            blacklist_details={},
            ticket_counter=1000,
            departments={"general": {"role_id": None, "emoji": None, "embed": {}}},
            support_hours={"start": None, "end": None},
            response_metrics={"departments": {}, "tickets": {}},
            busy_mode=False,
            auto_responders={},
            snippets={},
            scheduled_closes={}
        )
        
        self.config.register_user(
            active_channel_id=None,
            history_count=0,
            last_ticket_time=None
        )
        
        self.config.register_channel(
            owner_id=None, 
            owner_ids=[],
            claimed_by=None, 
            ticket_id=None,
            archive_receipt={},
            notice_ids={},
            escalation_id=None,
            department=None
        )
        
        self.custom_statuses = [
            "🙋 Waiting for support tickets...",
            "🛠️ Moderating the server...",
            "🎫 Need help? DM me to talk to staff!"
        ]
        self.status_index = 0
        self._open_lock = asyncio.Lock()
        self._closing = set()
        self._changed = set()
        self.init_claims()
        self.init_relay()
        
        self.presence_loop.start()
        self.scheduled_close_loop.start()

    async def cog_load(self):
        await self.restore_claim_views()
        self._access_task = asyncio.create_task(self._restore_access())

    def cog_unload(self):
        self._access_task.cancel()
        self.presence_loop.cancel()
        self.scheduled_close_loop.cancel()
        try:
            self.bot.tree.remove_command(self.ticket_group.name)
        except Exception:
            pass

    async def _check_staff_interaction(self, interaction: discord.Interaction, allow_assigned=False) -> bool:
        staff_guild_id = await self.config.default_guild_id()
        if not interaction.guild or interaction.guild.id != staff_guild_id:
            await interaction.response.send_message("Use this command in the staff server.", ephemeral=True)
            return False
        if await self.bot.cog_disabled_in_guild(self, interaction.guild):
            await interaction.response.send_message("Ticketmail is disabled here.", ephemeral=True)
            return False
        if allow_assigned:
            if not await self.is_department_staff(interaction.channel, interaction.user):
                await interaction.response.send_message("The ticket department role or Administrator permission is required.", ephemeral=True)
                return False
            return True
        if not interaction.permissions.manage_messages and not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message("Manage Messages permission is required.", ephemeral=True)
            return False
        return True

    def _ticket_overwrites(self, guild, role_id):
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
        }
        role = guild.get_role(role_id) if role_id else None
        if role and role != guild.default_role and role.id != guild.id:
            overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
        return overwrites

    async def red_delete_data_for_the_user(self, *, user_id, **kwargs):
        # Keep only the live routing pointer until the ticket closes.
        user = self.config.user_from_id(user_id)
        async with user.all() as data:
            data.update(history_count=0, last_ticket_time=None)

    async def _restore_access(self):
        await self.bot.wait_until_red_ready()
        guild = self.bot.get_guild(await self.config.default_guild_id())
        if not guild or await self.bot.cog_disabled_in_guild(self, guild):
            return
        for channel_id, data in (await self.config.all_channels()).items():
            channel = guild.get_channel(channel_id)
            if not channel or not (data.get("owner_id") or data.get("owner_ids")):
                continue
            with suppress(discord.HTTPException):
                if channel.overwrites_for(guild.default_role).view_channel is not False:
                    await channel.set_permissions(guild.default_role, view_channel=False)
                for uid in data.get("assignee_access_grants", {}):
                    member = guild.get_member(int(uid))
                    if member:
                        await self._revoke_stale(channel, member)

    async def _revoke_stale(self, channel, member, *, departed=False):
        async with self._claim_lock:
            data = await self.config.channel(channel).all()
            if not departed and await self.is_department_staff(channel, member, data):
                return
            if str(member.id) in data["assignee_access_grants"]:
                await self.restore_overwrite(channel, member, data)
            async with self.config.channel(channel).all() as stored:
                stored["assignee_access_grants"].pop(str(member.id), None)
                stored["assignee_invites"].pop(str(member.id), None)
                stored["co_assignees"] = [uid for uid in stored["co_assignees"] if uid != member.id]
                if stored["claimed_by"] == member.id:
                    stored.update(claimed_by=None, restricted_reply=False, assignee_invites={})

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        if before.roles == after.roles or after.guild.id != await self.config.default_guild_id():
            return
        for cid, data in (await self.config.all_channels()).items():
            if (after.id == data.get("claimed_by") or after.id in data.get("co_assignees", [])
                    or str(after.id) in data.get("assignee_invites", {})):
                channel = after.guild.get_channel(cid)
                if channel:
                    await self._revoke_stale(channel, after)

    async def _route_to_role(self, interaction, role, department=None):
        if not role or role == interaction.guild.default_role:
            await interaction.response.send_message("Configure a private staff role first.", ephemeral=True)
            return False
        channel = interaction.channel
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.config.channel(channel).ticket_id.get_lock(), self._claim_lock, self._relay_lock:
            if not await self._ticket_users(channel):
                await interaction.followup.send("This ticket is closed.", ephemeral=True)
                return False
            # Replace all ticket grants together so a failed Discord edit leaves the original ACL intact.
            await channel.edit(overwrites=self._ticket_overwrites(channel.guild, role.id), topic=None)
            async with self.config.channel(channel).all() as data:
                if department:
                    data["department"] = department
                data.update(escalation_id=None if department else role.id, claimed_by=None,
                            co_assignees=[], restricted_reply=False, assignee_invites={}, assignee_access_grants={})
            async with self.config.guild(channel.guild).scheduled_closes() as scheduled:
                scheduled.pop(str(channel.id), None)
        return True

    async def _get_main_guild(self, guild: discord.Guild) -> discord.Guild:
        main_guild_id = await self.config.guild(guild).main_guild_id()
        if main_guild_id:
            mg = self.bot.get_guild(main_guild_id)
            if mg:
                return mg
        return guild

    async def _migrate_tickets_to_new_guild(self, old_guild, new_guild):
        if old_guild == new_guild:
            return
        for channel in old_guild.text_channels:
            data = await self.config.channel(channel).all()
            target_ids = data.get("owner_ids") or ([data["owner_id"]] if data.get("owner_id") else [])
            if not target_ids:
                continue
            department = data.get("department") or "general"
            departments = await self.config.guild(new_guild).departments()
            role_id = departments.get(department, {}).get("role_id")
            category_id = await self.config.guild(new_guild).ticket_category_id()
            category = new_guild.get_channel(category_id) if category_id else None
            ticket_id = data.get("ticket_id") or "UNKNOWN"
            new_channel = await new_guild.create_text_channel(
                name=channel.name, category=category,
                overwrites=self._ticket_overwrites(new_guild, role_id),
            )
            copied_messages = {}
            try:
                async for message in channel.history(limit=None, oldest_first=True):
                    files = [await attachment.to_file() for attachment in message.attachments]
                    if message.author == self.bot.user:
                        embeds = message.embeds
                        content = message.content
                    else:
                        embed = discord.Embed(description=message.content or "[Attachment]", timestamp=message.created_at)
                        embed.set_author(name=message.author.display_name)
                        embeds = [embed]
                        content = None
                    if content or embeds or files:
                        reply_id = copied_messages.get(reply_message_id(message))
                        reference = reply_reference(new_channel.id, reply_id) if reply_id else None
                        copied = await new_channel.send(
                            content=content, embeds=embeds, files=files, reference=reference, allowed_mentions=NO_MENTIONS
                        )
                        copied_messages[message.id] = copied.id
                transcript = await self._generate_html_transcript(channel, ", ".join(map(str, target_ids)), "Server transfer", "Server transfer", ticket_id)
                await new_channel.send(content="Original ticket transcript", file=transcript)
            except Exception:
                await new_channel.delete(reason="Ticket migration failed; original preserved")
                raise
            data.update(claimed_by=None, restricted_reply=False, co_assignees=[], assignee_invites={},
                        assignee_access_grants={}, escalation_id=None, archive_receipt={})
            await self.config.channel(new_channel).set(data)
            for uid in target_ids:
                await self.config.user_from_id(uid).active_channel_id.set(new_channel.id)
            await self._move_ticket_relays(channel.id, new_channel.id, copied_messages)
            await self._move_response_waits(old_guild, channel.id, new_guild, new_channel.id)
            await channel.delete(reason="Ticket transferred to new staff server")
            await self.config.channel(channel).clear()

    def is_in_hours(self, start_str, end_str, *, at=None):
        if not start_str or not end_str:
            return True
        now = at or discord.utils.utcnow()
        try:
            start_time = datetime.datetime.strptime(start_str, "%H:%M").time()
            end_time = datetime.datetime.strptime(end_str, "%H:%M").time()
        except ValueError:
            return True
            
        current_time = now.astimezone(datetime.timezone.utc).time()
        if start_time == end_time:
            return True
        if start_time < end_time:
            return start_time <= current_time < end_time
        return current_time >= start_time or current_time < end_time

    def get_next_open_timestamp(self, start_str):
        if not start_str:
            return None
        now = datetime.datetime.now(datetime.timezone.utc)
        try:
            start_time = datetime.datetime.strptime(start_str, "%H:%M").time()
        except ValueError:
            return None
            
        next_open = now.replace(hour=start_time.hour, minute=start_time.minute, second=0, microsecond=0)
        if now.time() > start_time:
            next_open += datetime.timedelta(days=1)
        return int(next_open.timestamp())

    async def _start_response_wait(self, channel, user_id, received_at):
        settings = self.config.guild(channel.guild)
        hours = await settings.support_hours()
        since = received_at.timestamp()
        bucket = "in" if self.is_in_hours(hours.get("start"), hours.get("end"), at=received_at) else "out"
        async with settings.response_metrics() as metrics:
            participants = metrics["tickets"].setdefault(str(channel.id), {})
            participant = participants.setdefault(str(user_id), {})
            if since <= participant.get("answered_at", -1):
                return
            previous = participant.get("since")
            if previous is None or since < previous:
                participant.update(since=since, bucket=bucket)

    async def _record_response_deliveries(self, channel, deliveries):
        settings = self.config.guild(channel.guild)
        department = await self.config.channel(channel).department() or "general"
        async with settings.response_metrics() as metrics:
            participants = metrics["tickets"].setdefault(str(channel.id), {})
            for uid, message in deliveries.items():
                participant = participants.setdefault(uid, {})
                delivered_at = discord.utils.snowflake_time(message.id).timestamp()
                participant["answered_at"] = max(delivered_at, participant.get("answered_at", -1))
                since = participant.get("since")
                if since is None or delivered_at < since:
                    continue
                totals = metrics["departments"].setdefault(department, {})
                bucket = totals.setdefault(participant.pop("bucket"), {"seconds": 0.0, "count": 0})
                bucket["seconds"] += delivered_at - since
                bucket["count"] += 1
                del participant["since"]

    async def _clear_response_waits(self, guild, channel_id, *, user_id=None):
        async with self.config.guild(guild).response_metrics() as metrics:
            key = str(channel_id)
            if user_id is None:
                metrics["tickets"].pop(key, None)
            else:
                participants = metrics["tickets"].get(key, {})
                participants.pop(str(user_id), None)
                if not participants:
                    metrics["tickets"].pop(key, None)

    async def _move_response_waits(self, old_guild, old_channel, new_guild, new_channel):
        previous = await self.config.guild(old_guild).response_metrics()
        participants = previous["tickets"].get(str(old_channel))
        if participants:
            async with self.config.guild(new_guild).response_metrics() as metrics:
                metrics["tickets"][str(new_channel)] = participants
            await self._clear_response_waits(old_guild, old_channel)

    @tasks.loop(seconds=30)
    async def presence_loop(self):
        default_guild_id = await self.config.default_guild_id()
        if not default_guild_id: 
            return
        guild = self.bot.get_guild(default_guild_id)
        if not guild or await self.bot.cog_disabled_in_guild(self, guild):
            return
            
        busy_mode = await self.config.guild(guild).busy_mode()
        
        if busy_mode:
            target_status = discord.Status.dnd
        else:
            hours = await self.config.guild(guild).support_hours()
            in_hours = self.is_in_hours(hours.get('start'), hours.get('end'))
            target_status = discord.Status.online if in_hours else discord.Status.idle
        
        status_text = self.custom_statuses[self.status_index]
        self.status_index = (self.status_index + 1) % len(self.custom_statuses)
        
        await self.bot.change_presence(status=target_status, activity=discord.CustomActivity(name=status_text))

    @presence_loop.before_loop
    async def before_presence_loop(self):
        await self.bot.wait_until_ready()

    @tasks.loop(minutes=1)
    async def scheduled_close_loop(self):
        for guild in self.bot.guilds:
            if await self.bot.cog_disabled_in_guild(self, guild):
                continue
            sc = await self.config.guild(guild).scheduled_closes()
            if not sc:
                continue
                
            now = datetime.datetime.now(datetime.timezone.utc).timestamp()
            to_remove = []
            
            for channel_id_str, data in sc.items():
                if now >= data["time"]:
                    channel_id = int(channel_id_str)
                    channel = guild.get_channel(channel_id)
                    if channel:
                        try:
                            closed = await self._execute_close(
                                channel, data["reason"], data["anon"], data["closer_id"],
                                data.get("private", False), data.get("silent", False),
                                text_only=data.get("text_only", False), schedule=data,
                            )
                            if not closed:
                                continue
                        except discord.HTTPException:
                            continue
                    to_remove.append(channel_id_str)
                    
            if to_remove:
                async with self.config.guild(guild).scheduled_closes() as sc_write:
                    for cid in to_remove:
                        if sc_write.get(cid) == sc[cid]:
                            del sc_write[cid]

    @scheduled_close_loop.before_loop
    async def before_sc_loop(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_typing(self, channel, user, when):
        if user.bot:
            return
        if isinstance(channel, discord.DMChannel):
            active_channel_id = await self.config.user(user).active_channel_id()
            if active_channel_id:
                ticket_channel = self.bot.get_channel(active_channel_id)
                if (ticket_channel and not await self.bot.cog_disabled_in_guild(self, ticket_channel.guild)
                        and not await self._blocked(ticket_channel.guild, user.id)):
                    await ticket_channel.typing()

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        if member.guild.id == await self.config.default_guild_id():
            for channel_id, data in (await self.config.all_channels()).items():
                channel = member.guild.get_channel(channel_id)
                if channel and (str(member.id) in data.get("assignee_access_grants", {})
                                or member.id == data.get("claimed_by")
                                or str(member.id) in data.get("assignee_invites", {})):
                    await self._revoke_stale(channel, member, departed=True)
        for guild in self.bot.guilds:
            if await self.bot.cog_disabled_in_guild(self, guild):
                continue
            main_guild = await self._get_main_guild(guild)
            if member.guild.id != main_guild.id:
                continue
            for channel in guild.text_channels:
                owner_ids = await self.config.channel(channel).owner_ids()
                legacy_id = await self.config.channel(channel).owner_id()
                target_ids = owner_ids if owner_ids else ([legacy_id] if legacy_id else [])
                if member.id in target_ids:
                    if len(target_ids) > 1:
                        target_ids.remove(member.id)
                        await self.config.channel(channel).owner_ids.set(target_ids)
                        await self._clear_response_waits(guild, channel.id, user_id=member.id)
                        await self.config.user(member).active_channel_id.set(None)
                        
                        embed = discord.Embed(
                            title="⚠️ User Left Server",
                            description=f"**{member.name}** (`{member.id}`) has left the server and was removed from this group ticket.",
                            color=discord.Color.orange(),
                            timestamp=datetime.datetime.now(datetime.timezone.utc)
                        )
                        await channel.send(embed=embed)
                        
                        if not target_ids:
                            await self._execute_close(channel, reason="All participants left the server", anonymous=True, closer_id=self.bot.user.id)
                    else:
                        await self._execute_close(channel, reason="Ticket opener left the server", anonymous=True, closer_id=self.bot.user.id)


    async def _send_ticket_notice(self, channel, user, embed):
        # Replies to greetings and scheduled close warnings belong to this ticket.
        sent = await user.send(embed=embed)
        async with self.config.channel(channel).notice_ids() as notices:
            ids = notices.setdefault(str(user.id), [])
            ids.append(sent.id)
            del ids[:-20]

    async def _open_ticket(self, guild, users, department, *, group=False, content="", received=None):
        async with self._open_lock:
            if guild.id != await self.config.default_guild_id() or await self.bot.cog_disabled_in_guild(self, guild):
                return None
            blocked = await self.config.guild(guild).blocked_users()
            if any(user.id in blocked for user in users):
                return None
            for user in users:
                active = await self.config.user(user).active_channel_id()
                existing = self.bot.get_channel(active) if active else None
                if existing:
                    if group or existing.guild != guild or user.id not in await self._ticket_users(existing):
                        return None
                    previous = await self.config.channel(existing).department()
                    return existing if previous in (None, department) else None
            if group:
                return await self._create_group_ticket(guild, users, department)
            return await self._create_ticket(guild, users[0], department, content, initial_message_created_at=received)

    async def _create_group_ticket(self, guild: discord.Guild, users: list, department: str = "general"):
        departments = await self.config.guild(guild).departments()
        if not isinstance(departments, dict) or department not in departments:
            department = "general"
            
        dept_data = departments.get(department)
        role_id = dept_data.get("role_id") if isinstance(dept_data, dict) else None
        
        master_category_id = await self.config.guild(guild).ticket_category_id()
        category = guild.get_channel(master_category_id) if master_category_id else None

        counter = await self.config.guild(guild).ticket_counter() + 1
        await self.config.guild(guild).ticket_counter.set(counter)
        prefix = department[0].upper() if department else "G"
        ticket_id = f"{prefix}{counter}"

        channel_name = f"{ticket_id.lower()}-group"
        channel = await guild.create_text_channel(name=channel_name, category=category, overwrites=self._ticket_overwrites(guild, role_id))

        role_mention = None
        if role_id:
            dept_role = guild.get_role(role_id)
            if dept_role and dept_role != guild.default_role:
                role_mention = dept_role.mention

        now = datetime.datetime.now(datetime.timezone.utc)
        
        owner_ids = []
        users_desc = ""
        for user in users:
            owner_ids.append(user.id)
            await self.config.user(user).active_channel_id.set(channel.id)
            users_desc += f"{user.mention} (`{user.id}`)\n"

        await self.config.channel(channel).owner_ids.set(owner_ids)
        await self.config.channel(channel).ticket_id.set(ticket_id)
        await self.config.channel(channel).department.set(department)

        embed = discord.Embed(
            title=f"🎫 Group Ticket Created - {ticket_id}",
            color=discord.Color.green(),
            timestamp=now
        )
        embed.description = f"Support group channel created for:\n{users_desc}\n**Ticket ID:** `{ticket_id}`\n\nUse `!reply <message>` to reply to all, `!replyto <user_id> <message>` to reply to a specific user, or send a message directly for an internal note."
        await channel.send(content=role_mention, embed=embed)
        
        for user in users:
            try:
                user_embed = discord.Embed(
                    title=f"✅ Ticket Opened ({ticket_id})",
                    description=f"You are connected to the **{department.title()}** department.\n\n*Type `close` or `!close` here to close your ticket at any time.*",
                    color=discord.Color.green(),
                    timestamp=now
                )
                await self._send_ticket_notice(channel, user, user_embed)

                dept_embed_dict = dept_data.get("embed") if isinstance(dept_data, dict) else None
                if dept_embed_dict:
                    custom_greeting_embed = discord.Embed.from_dict(dept_embed_dict)
                    await self._send_ticket_notice(channel, user, custom_greeting_embed)
            except discord.Forbidden:
                await channel.send(f"⚠️ **Warning:** Could not DM {user.name}.")

        return channel

    async def _create_ticket(
        self, guild: discord.Guild, user: discord.User, department: str = "general",
        initial_message_content: str = "", *, initial_message_created_at=None,
    ):
        departments = await self.config.guild(guild).departments()
        if not isinstance(departments, dict) or department not in departments:
            department = "general"
            
        dept_data = departments.get(department)
        role_id = dept_data.get("role_id") if isinstance(dept_data, dict) else None
        
        master_category_id = await self.config.guild(guild).ticket_category_id()
        category = guild.get_channel(master_category_id) if master_category_id else None

        counter = await self.config.guild(guild).ticket_counter() + 1
        await self.config.guild(guild).ticket_counter.set(counter)
        prefix = department[0].upper() if department else "G"
        ticket_id = f"{prefix}{counter}"

        channel_name = f"{ticket_id.lower()}-{user.name}".lower().replace(" ", "-")
        channel = await guild.create_text_channel(name=channel_name, category=category, overwrites=self._ticket_overwrites(guild, role_id))

        role_mention = None
        if role_id:
            dept_role = guild.get_role(role_id)
            if dept_role and dept_role != guild.default_role:
                role_mention = dept_role.mention

        now = datetime.datetime.now(datetime.timezone.utc)
        
        history_count = await self.config.user(user).history_count()
        last_ticket_time = await self.config.user(user).last_ticket_time()
        
        await self.config.user(user).history_count.set(history_count + 1)
        await self.config.user(user).last_ticket_time.set(now.timestamp())
        
        await self.config.user(user).active_channel_id.set(channel.id)
        await self.config.channel(channel).owner_id.set(user.id)
        await self.config.channel(channel).owner_ids.set([user.id])
        await self.config.channel(channel).ticket_id.set(ticket_id)
        await self.config.channel(channel).department.set(department)

        if initial_message_created_at is not None:
            await self._start_response_wait(channel, user.id, initial_message_created_at)

        hours = await self.config.guild(guild).support_hours()
        in_hours = self.is_in_hours(hours.get('start'), hours.get('end'), at=initial_message_created_at or now)
        metrics = await self.config.guild(guild).response_metrics()
        busy_mode = await self.config.guild(guild).busy_mode()
        auto_responders = await self.config.guild(guild).auto_responders()
        
        dept_stats = metrics["departments"].get(department, {})
        estimate = dept_stats.get("in" if in_hours else "out", {})
        avg_str = format_response_average(estimate.get("seconds", 0), estimate.get("count", 0))

        created_at = f"<t:{int(user.created_at.timestamp())}:R>"
        
        if history_count == 0:
            history_str = "First ticket! (0 previous)"
        else:
            last_time_str = f"<t:{int(last_ticket_time)}:R>" if last_ticket_time else "Unknown"
            history_str = f"{history_count} previous ticket(s)\n**Last Ticket:** {last_time_str}"

        embed = discord.Embed(
            title=f"🎫 Ticket Created - {ticket_id}",
            color=discord.Color.green(),
            timestamp=now
        )
        desc = (f"Support channel created for {user.mention} (`{user.id}`).\n\n"
                f"**Ticket ID:** `{ticket_id}`\n"
                f"**Account Created:** {created_at}\n"
                f"**Past Tickets:** {history_str}\n\n"
                f"**Avg Response Time ({'In-Hours' if in_hours else 'Out-of-Hours'}):** `{avg_str}`\n\n"
                f"Type normally to send **Internal Notes**. Use `!reply <text>` or `!anon <text>` to respond to the user.")
        
        if busy_mode:
            desc += "\n\n⚠️ **Notice:** This ticket was opened during high volume congestion parameters."

        next_open = None
        if not in_hours and hours.get('start'):
            next_open = self.get_next_open_timestamp(hours.get('start'))
            if next_open:
                desc += f"\n\n🌙 **Notice:** Operations are currently closed. Staff will return <t:{next_open}:R>."

        embed.description = desc
        embed.set_thumbnail(url=user.display_avatar.url)
        await channel.send(content=role_mention, embed=embed)
        
        try:
            user_embed = discord.Embed(
                title=f"✅ Ticket Opened ({ticket_id})",
                description=f"You are connected to the **{department.title()}** department.\n\n*Type `close` or `!close` here to close your ticket at any time.*",
                color=discord.Color.green(),
                timestamp=now
            )
            
            user_embed.add_field(
                name=f"Expected Response Time ({'In-Hours' if in_hours else 'Out-of-Hours'})",
                value=f"`{avg_str}`",
                inline=False
            )
            
            if busy_mode:
                user_embed.add_field(
                    name="⚠️ High Ticket Volume Warning",
                    value="We are currently experiencing a large influx of support tickets. There may be a longer delay than usual before staff are able to answer. Thank you for your understanding and patience!",
                    inline=False
                )
                
            if not in_hours and next_open:
                user_embed.add_field(
                    name="🌙 Operations Closed",
                    value=f"We are currently closed. The team will review your request when online <t:{next_open}:R>.",
                    inline=False
                )
            
            await self._send_ticket_notice(channel, user, user_embed)

            dept_embed_dict = dept_data.get("embed") if isinstance(dept_data, dict) else None
            if dept_embed_dict:
                custom_greeting_embed = discord.Embed.from_dict(dept_embed_dict)
                await self._send_ticket_notice(channel, user, custom_greeting_embed)
            
            if initial_message_content:
                matched_response = None
                for kw, resp in auto_responders.items():
                    if kw.lower() in initial_message_content.lower():
                        matched_response = resp
                        break
                        
                if matched_response:
                    ar_embed = discord.Embed(
                        title="🤖 Automated Response",
                        description=matched_response,
                        color=discord.Color.blue(),
                        timestamp=now
                    )
                    await self._send_ticket_notice(channel, user, ar_embed)
                    
                    chan_ar_embed = discord.Embed(
                        title="🤖 Auto-Responder Triggered",
                        description=f"**Trigger:** User's first message matched a keyword.\n**Response Sent:**\n{matched_response}",
                        color=discord.Color.blue(),
                        timestamp=now
                    )
                    await channel.send(embed=chan_ar_embed)
                    
        except discord.Forbidden:
            pass

        return channel

    async def _user_initiated_close(self, user: discord.User, channel: discord.TextChannel):
        if await self._blocked(channel.guild, user.id):
            return False
        owner_ids = await self.config.channel(channel).owner_ids()
        legacy_id = await self.config.channel(channel).owner_id()
        target_ids = owner_ids if owner_ids else ([legacy_id] if legacy_id else [])
        
        if user.id in target_ids:
            if len(target_ids) > 1:
                target_ids.remove(user.id)
                await self.config.channel(channel).owner_ids.set(target_ids)
                await self._clear_response_waits(channel.guild, channel.id, user_id=user.id)
                await self.config.user(user).active_channel_id.set(None)
                
                embed = discord.Embed(
                    title="⚠️ User Closed Portion of Ticket",
                    description=f"**{user.name}** (`{user.id}`) has closed their portion and left this group ticket.",
                    color=discord.Color.orange(),
                    timestamp=datetime.datetime.now(datetime.timezone.utc)
                )
                await channel.send(embed=embed)
                
                try:
                    await user.send(embed=discord.Embed(title="🔒 Ticket Closed", description="Your portion of the group ticket has been closed.", color=discord.Color.red()))
                except discord.Forbidden:
                    pass
            else:
                return await self._execute_close(channel, reason="Closed by user request", anonymous=False, closer_id=user.id)

            return True
        return False

    async def _generate_html_transcript(self, channel, owners_text, closer_display, reason, ticket_id, *, text_only=False):
        return await render_transcript(self, channel, owners_text, closer_display, reason, ticket_id, text_only=text_only)

    async def _execute_close(self, channel, reason, anonymous, closer_id, private=False, silent=False,
                             *, text_only=False, schedule=None):
        if channel.id in self._closing:
            return False
        self._closing.add(channel.id)
        try:
            async with self.config.channel(channel).ticket_id.get_lock():
                return await self._archive_and_close(channel, reason, anonymous, closer_id, private,
                                                     silent, text_only=text_only, schedule=schedule)
        finally:
            self._closing.discard(channel.id)
            self._changed.discard(channel.id)

    async def _archive_and_close(
        self, channel: discord.TextChannel, reason: str, anonymous: bool, closer_id: int,
        private: bool = False, silent: bool = False, *, text_only: bool = False, schedule=None,
    ):
        owner_ids = await self.config.channel(channel).owner_ids()
        legacy_id = await self.config.channel(channel).owner_id()
        target_ids = owner_ids if owner_ids else ([legacy_id] if legacy_id else [])
        
        if not target_ids:
            return 
            
        ticket_id = await self.config.channel(channel).ticket_id() or "UNKNOWN"
        closer = self.bot.get_user(closer_id)
        
        owner_texts = []
        for uid in target_ids:
            u = self.bot.get_user(uid)
            if u:
                owner_texts.append(f"{u.name} ({u.id})")
            else:
                owner_texts.append(f"Offline User ({uid})")
        owners_str = ", ".join(owner_texts)

        closer_display = "Support Team" if anonymous else (f"{closer.name} ({closer.id})" if closer else f"System/Unknown ({closer_id})")
        closer_user_dm_str = "the **Support Team**" if anonymous else (f"**{closer.display_name}**" if closer else "**Staff**")

        settings = self.config.guild(channel.guild)
        latest = getattr(channel, "last_message_id", None)
        async def current():
            if channel.id in self._changed or latest != getattr(channel, "last_message_id", None):
                return False
            if schedule is not None and (await settings.scheduled_closes()).get(str(channel.id)) != schedule:
                return False
            if private or schedule is not None:
                member = channel.guild.get_member(closer_id)
                if not member:
                    return False
                permissions = channel.permissions_for(member)
                if not (permissions.view_channel and permissions.read_message_history and
                        (permissions.manage_messages or await self.bot.is_owner(member))):
                    return False
            return True

        if not await current():
            return False
        receipt = dict(last=latest, private=private, closer=closer_id, reason=reason, anonymous=anonymous,
                       text_only=text_only, destination=await settings.log_channel_id())
        stored = self.config.channel(channel).archive_receipt
        if latest and await stored() == receipt:
            return await self._finish_close(channel, target_ids, closer_display, closer_user_dm_str,
                                            ticket_id, reason, silent)

        first_user_msg = None
        async for m in channel.history(limit=None, oldest_first=True):
            if not m.author.bot and m.clean_content:
                first_user_msg = m.clean_content
                break
            elif m.embeds:
                for emb in m.embeds:
                    if emb.footer and "User ID:" in (emb.footer.text or "") and emb.description:
                        first_user_msg = emb.description
                        break
                if first_user_msg:
                    break
                    
        if not first_user_msg:
            first_user_msg = "*No initial text message recorded.*"

        created_at = channel.created_at
        closed_at = datetime.datetime.now(datetime.timezone.utc)
        duration_delta = closed_at - created_at
        
        days, remainder = divmod(int(duration_delta.total_seconds()), 86400)
        hours, remainder = divmod(remainder, 3600)
        minutes, seconds = divmod(remainder, 60)
        
        duration_parts = []
        if days > 0: duration_parts.append(f"{days}d")
        if hours > 0: duration_parts.append(f"{hours}h")
        if minutes > 0: duration_parts.append(f"{minutes}m")
        if not duration_parts: duration_parts.append(f"{seconds}s")
        duration_str = " ".join(duration_parts)

        closed_ts = int(closed_at.timestamp())

        try:
            transcript_file = await self._generate_html_transcript(
                channel, owners_str, closer_display, reason, ticket_id, text_only=text_only
            )
        except TranscriptAttachmentError as exc:
            hint = "" if text_only else " To close with a text-only transcript, use `/modmail close text_only:True`."
            await channel.send(f"{exc}{hint}", allowed_mentions=NO_MENTIONS)
            return False

        if not await current():
            await channel.send("Closure cancelled. Ticket activity, schedule or access changed.")
            return False
        if private:
            if closer:
                try:
                    priv_embed = discord.Embed(
                        title=f"🔒 Private Transcript - {ticket_id}",
                        description=f"**First User Message:**\n> {first_user_msg[:1000]}\n\nThis transcript was flagged as **private/confidential** and sent directly to you.",
                        color=discord.Color.gold(),
                        timestamp=closed_at
                    )
                    priv_embed.add_field(name="Users", value=owners_str, inline=True)
                    priv_embed.add_field(name="Duration Open", value=f"`{duration_str}`", inline=True)
                    priv_embed.add_field(name="Reason", value=reason, inline=False)
                    priv_embed.set_footer(text=f"Closed Date: {closed_at.strftime('%Y-%m-%d %I:%M %p UTC')}")
                    if text_only:
                        priv_embed.add_field(name="Archive", value="Text only. Attachments omitted.")
                    await closer.send(embed=priv_embed, file=transcript_file)
                except discord.HTTPException:
                    await channel.send("Transcript delivery failed. The ticket has been preserved.")
                    return False
            else:
                await channel.send("Transcript recipient could not be found. The ticket has been preserved.")
                return False
        else:
            log_channel_id = await self.config.guild(channel.guild).log_channel_id()
            log_channel = channel.guild.get_channel(log_channel_id) if log_channel_id else None
            
            if not log_channel:
                await channel.send("Configure an archive channel before closing this ticket.")
                return False
            if log_channel:
                date_str = closed_at.strftime('%Y-%m-%d %I:%M %p UTC')
                embed = discord.Embed(
                    title=f"🔒 Archived Ticket Record - {ticket_id}", 
                    color=discord.Color.red(),
                    timestamp=closed_at
                )
                embed.description = f"**First Message:**\n> {first_user_msg[:1000]}"
                embed.add_field(name="Users", value=owners_str, inline=True)
                embed.add_field(name="Closed By", value="Support Team" if anonymous else (closer.mention if closer else "System"), inline=True)
                embed.add_field(name="Duration Open", value=f"`{duration_str}`", inline=True)
                embed.add_field(name="Closed", value=f"<t:{closed_ts}:R>", inline=True)
                embed.add_field(name="Reason", value=reason, inline=False)
                embed.set_footer(text=f"Archive Date: {date_str}")
                if text_only:
                    embed.add_field(name="Archive", value="Text only. Attachments omitted.")
                try:
                    await log_channel.send(embed=embed, file=transcript_file)
                except discord.HTTPException as exc:
                    hint = ""
                    if not text_only and exc.code == 40005:
                        hint = " Try `/modmail close text_only:True`."
                    await channel.send(f"Transcript delivery failed. The ticket has been preserved.{hint}")
                    return False

        await stored.set(receipt)
        if not await current():
            await channel.send("Activity or access changed during archival. The ticket is still open.")
            return False
        return await self._finish_close(channel, target_ids, closer_display, closer_user_dm_str,
                                        ticket_id, reason, silent)

    async def _finish_close(self, channel, target_ids, closer_display, closer_user_dm_str,
                            ticket_id, reason, silent):
        await channel.delete(reason=f"Modmail closure by {closer_display}")
        closed_at = discord.utils.utcnow()
        await self._clear_ticket_relays(channel.id)
        await self._clear_response_waits(channel.guild, channel.id)
        for uid in target_ids:
            user = self.bot.get_user(uid)
            if user and not silent:
                try:
                    date_str = closed_at.strftime('%Y-%m-%d %I:%M %p UTC')
                    user_embed = discord.Embed(
                        title=f"🔒 Ticket Closed - {ticket_id}",
                        description=f"Your ticket has been closed by {closer_user_dm_str}.",
                        color=discord.Color.red(),
                        timestamp=closed_at
                    )
                    user_embed.add_field(name="Reason", value=reason, inline=False)
                    user_embed.set_footer(text=f"Date: {date_str}")
                    await user.send(embed=user_embed)
                except discord.HTTPException:
                    pass
            active = self.config.user_from_id(uid).active_channel_id
            if await active() == channel.id:
                await active.set(None)
        
        await self.config.channel(channel).clear()
        return True

    async def _execute_staff_reply_action(
        self, channel, author, content, anonymous, attachments, specific_target_id=None,
        *, reply_to=None, recipients=None,
    ):
        if await self.bot.cog_disabled_in_guild(self, channel.guild):
            return False
        if channel.id in self._closing:
            self._changed.add(channel.id)
        async with self.config.channel(channel).ticket_id.get_lock(), self._claim_lock, self._relay_lock:
            return await self._send_staff_reply(
                channel, author, content, anonymous, attachments, specific_target_id,
                reply_to=reply_to, recipients=recipients,
            )

    async def _send_staff_reply(
        self, channel, author, content, anonymous, attachments, specific_target_id=None,
        *, reply_to=None, recipients=None,
    ):
        target_ids = await self._ticket_users(channel)
        if not target_ids:
            return False
        if not await self.can_reply_to_ticket(channel, author):
            return False

        now = datetime.datetime.now(datetime.timezone.utc)
        main_guild = await self._get_main_guild(channel.guild)
        member = main_guild.get_member(author.id) or channel.guild.get_member(author.id)
        staff_name = member.display_name if member else author.display_name
        
        embed_desc = content if content else None

        ticket_id = await self.config.channel(channel).ticket_id() or "UNKNOWN"
        role_name = member.top_role.name if member else "Staff"
        date_time_str = now.strftime('%Y-%m-%d %I:%M %p UTC')

        def get_files():
            return [discord.File(io.BytesIO(b), filename=fn) for b, fn in attachments]

        if specific_target_id is not None and specific_target_id not in target_ids:
            return False
        actual_targets = [uid for uid in target_ids if recipients is None or uid in recipients]
        if specific_target_id is not None:
            actual_targets = [uid for uid in actual_targets if uid == specific_target_id]
        if not actual_targets:
            return False

        previous = await self._staff_link(channel.id, reply_to).all() if reply_to else {}
        chan_embed = discord.Embed(description=embed_desc, color=discord.Color.dark_grey() if anonymous else discord.Color.light_embed(), timestamp=now)

        if len(target_ids) > 1:
            if len(actual_targets) == 1:
                target = self.bot.get_user(actual_targets[0])
                name = target.name if target else str(actual_targets[0])
                chan_embed.title = f"🔒 Sent ONLY to {name}"
            elif len(actual_targets) == len(target_ids):
                chan_embed.title = "📢 Broadcasted to ALL users"
            else:
                chan_embed.title = "Reply to selected ticket participants"

        if anonymous:
            chan_embed.set_author(name=f"[Anonymous] {staff_name}", icon_url=author.display_avatar.url, url=f"https://discord.com/users/{author.id}")
        else:
            chan_embed.set_author(name=staff_name, icon_url=author.display_avatar.url, url=f"https://discord.com/users/{author.id}")

        chan_embed.set_footer(text=f"Ticket ID: {ticket_id} | Role: {role_name} | {date_time_str}")

        original = await self._fetch_referenced(channel, reply_to)
        add_reply_context(chan_embed, original)
        reference = reply_reference(channel.id, reply_to) if original else None
        staff_message = await channel.send(embed=chan_embed, files=get_files(), reference=reference, allowed_mentions=NO_MENTIONS)
        deliveries = {}
        failed = []
        for uid in actual_targets:
            try:
                user = self.bot.get_user(uid) or await self.bot.fetch_user(uid)
                user_embed = discord.Embed(description=embed_desc, color=discord.Color.green(), timestamp=now)
                if anonymous:
                    guild_icon = channel.guild.icon.url if channel.guild.icon else self.bot.user.display_avatar.url
                    user_embed.set_author(name="Support Team", icon_url=guild_icon)
                    user_embed.set_footer(text=f"Ticket ID: {ticket_id} | {date_time_str}")
                else:
                    user_embed.set_author(name=staff_name, icon_url=author.display_avatar.url, url=f"https://discord.com/users/{author.id}")
                    user_embed.set_footer(text=f"Ticket ID: {ticket_id} | Role: {role_name} | {date_time_str}")

                reference = None
                endpoint = previous.get("dms", {}).get(str(uid))
                if endpoint:
                    previous_dm = None
                    try:
                        previous_dm = await self._relay_message(*endpoint).fetch()
                    except discord.HTTPException:
                        pass
                    if previous_dm is not None:
                        reference = reply_reference(*endpoint)
                        add_reply_context(user_embed, previous_dm)
                delivered = await user.send(embed=user_embed, files=get_files(), reference=reference, allowed_mentions=NO_MENTIONS)
                deliveries[str(uid)] = delivered
            except discord.HTTPException:
                failed.append(uid)
        if deliveries:
            endpoints = {uid: [message.channel.id, message.id] for uid, message in deliveries.items()}
            await self._save_relay(channel.id, staff_message.id, endpoints)
            await self._record_response_deliveries(channel, deliveries)
        if failed:
            recipients_text = ", ".join(f"<@{uid}>" for uid in failed)
            await channel.send(f"Could not deliver this reply to {recipients_text}.", allowed_mentions=NO_MENTIONS)
        return bool(deliveries)

    async def _handle_staff_reply(self, message: discord.Message, native_recipients=None):
        owner_ids = await self.config.channel(message.channel).owner_ids()
        legacy_id = await self.config.channel(message.channel).owner_id()
        target_ids = owner_ids if owner_ids else ([legacy_id] if legacy_id else [])
        
        if not target_ids:
            return
        if not await self.can_reply_to_ticket(message.channel, message.author):
            await message.channel.send("You do not have permission to reply to this ticket.", delete_after=10)
            return

        clean_content = message.content
        lower_content = clean_content.lower()
        snippets = await self.config.guild(message.guild).snippets()
        first_word = clean_content.split()[0][1:].lower() if clean_content.startswith("!") else ""

        is_anon = False
        specific_target_id = None

        if native_recipients is not None:
            target_ids = [uid for uid in target_ids if uid in native_recipients]
            if not target_ids:
                return
        elif lower_content.startswith(("!replyto ", "!rt ")):
            parts = clean_content.split(maxsplit=2)
            if len(parts) >= 2:
                target_str = parts[1].strip("<@!>")
                try:
                    parsed_id = int(target_str)
                    if parsed_id not in target_ids:
                        return
                    specific_target_id = parsed_id
                    clean_content = parts[2] if len(parts) > 2 else ""
                except ValueError:
                    return
            else:
                return
        elif lower_content == "!reply" or lower_content.startswith("!reply "):
            clean_content = clean_content[6:].strip() if len(clean_content) > 6 else ""
        elif lower_content == "!anon" or lower_content.startswith("!anon "):
            is_anon = True
            clean_content = clean_content[5:].strip() if len(clean_content) > 5 else ""
        elif lower_content == "!r" or lower_content.startswith("!r "):
            clean_content = clean_content[2:].strip() if len(clean_content) > 2 else ""
        elif lower_content == "!a" or lower_content.startswith("!a "):
            is_anon = True
            clean_content = clean_content[2:].strip() if len(clean_content) > 2 else ""
        elif first_word in snippets:
            snippet = snippets[first_word]
            is_anon = snippet.get("anon", False)
            clean_content = snippet["text"]
        else:
            return

        try:
            attachments_data = [(await a.read(), a.filename) for a in message.attachments]
        except discord.HTTPException:
            return await message.channel.send("Attachment unavailable. Reply kept for retry.")

        if len(target_ids) == 1 or specific_target_id:
            sent = await self._execute_staff_reply_action(
                channel=message.channel,
                author=message.author,
                content=clean_content,
                anonymous=is_anon,
                attachments=attachments_data,
                specific_target_id=specific_target_id,
                reply_to=reply_message_id(message),
                recipients=native_recipients,
            )
            if sent:
                with suppress(discord.HTTPException):
                    await message.delete()
            return

        view = ReplyConfirmationView(
            self, message.author, clean_content, is_anon, attachments=attachments_data,
            reply_to=reply_message_id(message), recipients=native_recipients,
        )
        embed = discord.Embed(
            title="⚠️ Confirm Broadcast Reply",
            description=f"This ticket has **{len(target_ids)} recipients**. Are you sure you want to send this message?\n\n**Message:**\n> {clean_content or '*[Attachment Only]*'}",
            color=discord.Color.orange()
        )
        conf_msg = await message.channel.send(embed=embed, view=view)
        view.message = conf_msg
        view.source_message = message

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return

        now = datetime.datetime.now(datetime.timezone.utc)

        if message.guild is None:
            ctx = await self.bot.get_context(message)
            if ctx.valid:
                return

            active_channel_id = await self.config.user(message.author).active_channel_id()
            channel = self.bot.get_channel(active_channel_id) if active_channel_id else None
            staff_dm = self.bot.get_cog("DMUtils")
            if staff_dm and await staff_dm.route_dm(message, ticket_active=bool(channel)):
                return
            staff_id = await self.config.default_guild_id()
            if staff_id and message.author.id in await self.config.guild_from_id(staff_id).blocked_users():
                return
            reference = reply_message_id(message)
            if reference:
                link = await self._dm_link(message.channel.id, reference).all()
                notices = await self.config.channel(channel).notice_ids() if channel else {}
                if not channel or (link.get("channel_id") != channel.id
                                   and reference not in notices.get(str(message.author.id), [])):
                    await message.channel.send("That reply is outside your current ticket. Send a new message to contact support.")
                    return

            if channel:
                guild = channel.guild
                if guild.id != await self.config.default_guild_id() or await self.bot.cog_disabled_in_guild(self, guild):
                    return
                if channel.id in self._closing:
                    self._changed.add(channel.id)

                lower_msg = message.content.lower().strip()
                if lower_msg in ("close", "!close", "end", "!end"):
                    view = UserCloseConfirmationView(self, message.author, channel)
                    embed = discord.Embed(
                        title="🔒 Close Ticket Confirmation",
                        description="Are you sure you want to close your active support ticket?",
                        color=discord.Color.red()
                    )
                    msg = await message.author.send(embed=embed, view=view)
                    view.message = msg
                    return

                async with self.config.guild(guild).scheduled_closes() as sc:
                    if str(channel.id) in sc:
                        del sc[str(channel.id)]
                        cancel_embed = discord.Embed(
                            description="🛑 **Scheduled closure cancelled due to user response.**",
                            color=discord.Color.red()
                        )
                        await channel.send(embed=cancel_embed)

                main_guild = await self._get_main_guild(guild)
                member = main_guild.get_member(message.author.id) or guild.get_member(message.author.id)
                role_name = member.top_role.name if member else "User"
                if not await self._relay_user_message(channel, message, role_name, now):
                    return

                pings = [m.mention for m in message.mentions]
                if pings:
                    try:
                        ghost = await channel.send(" ".join(pings))
                        await ghost.delete()
                    except Exception:
                        pass
            else:
                if active_channel_id:
                    await self.config.user(message.author).active_channel_id.set(None)

                default_guild_id = await self.config.default_guild_id()
                guild = self.bot.get_guild(default_guild_id) if default_guild_id else None
                
                if not guild or await self.bot.cog_disabled_in_guild(self, guild):
                    return

                main_guild = await self._get_main_guild(guild)

                member = (main_guild.get_member(message.author.id) if main_guild else None) or guild.get_member(message.author.id)
                if member:
                    immune_roles = await self.config.guild(guild).immune_roles()
                    if any(r.id in immune_roles for r in member.roles):
                        return

                departments = await self.config.guild(guild).departments()
                if not isinstance(departments, dict) or not departments:
                    departments = {"general": {"role_id": None, "emoji": None, "embed": {}}}
                
                if len(departments) == 1:
                    dept_name = list(departments.keys())[0]
                    try:
                        channel = await self._open_ticket(
                            guild, [message.author], dept_name, content=message.content,
                            received=message.created_at,
                        )
                        if channel:
                            role_name = member.top_role.name if member else "User"
                            if not await self._relay_user_message(channel, message, role_name, now):
                                return

                            pings = [m.mention for m in message.mentions]
                            if pings:
                                try:
                                    ghost = await channel.send(" ".join(pings))
                                    await ghost.delete()
                                except Exception:
                                    pass
                    except discord.HTTPException:
                        await message.channel.send("Delivery failed. Keep the original and retry or contact staff.")
                    return

                embed = discord.Embed(
                    title="🎟️ Open a Support Ticket?",
                    description="Please choose a department below to start your ticket.",
                    color=discord.Color.gold(),
                    timestamp=now
                )
                
                view = TicketConfirmationView(self, message.author, guild, message, departments)
                try:
                    msg = await message.author.send(embed=embed, view=view)
                    view.message = msg
                except discord.Forbidden:
                    pass

        else:
            if await self.bot.cog_disabled_in_guild(self, message.guild):
                return
            if message.channel.id in self._closing:
                self._changed.add(message.channel.id)
            owner_ids = await self.config.channel(message.channel).owner_ids()
            legacy_id = await self.config.channel(message.channel).owner_id()
            target_ids = owner_ids if owner_ids else ([legacy_id] if legacy_id else [])
            
            if target_ids:
                ctx = await self.bot.get_context(message)
                snippets = await self.config.guild(message.guild).snippets()
                first_word = message.content.split()[0][1:].lower() if message.content.startswith("!") else ""
                lower_msg = message.content.lower()
                
                if lower_msg.startswith(("!reply ", "!replyto ", "!rt ", "!anon ", "!r ", "!a ")) or lower_msg in ("!reply", "!anon", "!r", "!a") or first_word in snippets:
                    await self._handle_staff_reply(message)
                    return
                elif message.content.startswith("!"):
                    if ctx.valid:
                        return
                elif ctx.valid:
                    return

                reply_id = reply_message_id(message)
                if reply_id:
                    linked = await self._staff_link(message.channel.id, reply_id).all()
                    if linked.get("dms"):
                        await self._handle_staff_reply(message, native_recipients={int(uid) for uid in linked["dms"]})
                        return
                original = await self._fetch_referenced(message.channel, reply_id)

                main_guild = await self._get_main_guild(message.guild)
                member = main_guild.get_member(message.author.id) or message.guild.get_member(message.author.id)
                staff_name = member.display_name if member else message.author.display_name
                
                try:
                    attachments_data = [(await a.read(), a.filename) for a in message.attachments]
                except discord.HTTPException:
                    return await message.channel.send("Could not copy an attachment. Original note kept.")

                def get_files():
                    return [discord.File(io.BytesIO(b), filename=fn) for b, fn in attachments_data]

                note_embed = discord.Embed(
                    title="📝 Internal Note", 
                    description=message.content if message.content else None, 
                    color=discord.Color.gold(),
                    timestamp=now
                )
                note_embed.set_author(name=staff_name, icon_url=message.author.display_avatar.url, url=f"https://discord.com/users/{message.author.id}")
                add_reply_context(note_embed, original)
                reference = reply_reference(message.channel.id, reply_id) if original else None
                await message.channel.send(embed=note_embed, files=get_files(), reference=reference, allowed_mentions=NO_MENTIONS)

                with suppress(discord.HTTPException):
                    await message.delete()
                pings = [m.mention for m in message.mentions] + [r.mention for r in message.role_mentions]
                if pings:
                    try:
                        ghost = await message.channel.send(" ".join(pings))
                        await ghost.delete()
                    except Exception:
                        pass

    ticket_group = app_commands.Group(name="modmail", description="Commands for managing modmail tickets", guild_only=True, default_permissions=discord.Permissions(view_channel=True))

    blacklist_group = app_commands.Group(
        name="blacklist", description="Manage who can contact Ticketmail", parent=ticket_group
    )

    async def _blocked(self, guild, user_id):
        return user_id in await self.config.guild(guild).blocked_users()

    async def _blacklist_entry(self, interaction, target, action, reason=None):
        if not await self._check_staff_interaction(interaction):
            return
        match = re.fullmatch(r"(?:<@!?([0-9]{15,20})>|([0-9]{15,20}))", target.strip())
        uid = int(match[1] or match[2]) if match else 0
        if not 0 < uid < 2**64:
            return await interaction.response.send_message("Provide a Discord user ID or mention.", ephemeral=True)

        await interaction.response.defer(ephemeral=True, thinking=True)
        group = self.config.guild(interaction.guild)
        async with self._open_lock, self._relay_lock:
            if interaction.guild.id != await self.config.default_guild_id():
                return await interaction.followup.send("The staff server changed.", ephemeral=True)
            blocked = await group.blocked_users()
            if action == "add" and uid not in blocked:
                async with group.blacklist_details() as details:
                    details[str(uid)] = dict(staff=interaction.user.id, time=int(discord.utils.utcnow().timestamp()),
                                              reason=(reason or "").strip())
                await group.blocked_users.set([*blocked, uid])
                result = f"Blacklisted <@{uid}>. Existing tickets stay open for staff."
            elif action == "remove" and uid in blocked:
                await group.blocked_users.set([item for item in blocked if item != uid])
                async with group.blacklist_details() as details:
                    details.pop(str(uid), None)
                result = f"Removed <@{uid}> from the ticket blacklist."
            elif uid in blocked:
                result = f"<@{uid}> is already blacklisted."
                entry = (await group.blacklist_details()).get(str(uid))
                if entry:
                    result += f" Added by <@{entry['staff']}> <t:{entry['time']}:R>."
                    if entry["reason"]:
                        result += "\n" + discord.utils.escape_markdown(entry["reason"])
            else:
                result = f"<@{uid}> is not blacklisted."
        await interaction.followup.send(result, ephemeral=True, allowed_mentions=NO_MENTIONS)

    @blacklist_group.command(name="add", description="Block incoming tickets and replies from a user.")
    @app_commands.describe(user="Discord user ID or mention", reason="Optional staff-only reason")
    async def blacklist_add(self, interaction: discord.Interaction, user: str,
                            reason: app_commands.Range[str, 1, 500] = None):
        await self._blacklist_entry(interaction, user, "add", reason)

    @blacklist_group.command(name="remove", description="Restore a user's access to Ticketmail.")
    @app_commands.describe(user="Discord user ID or mention")
    async def blacklist_remove(self, interaction: discord.Interaction, user: str):
        await self._blacklist_entry(interaction, user, "remove")

    @blacklist_group.command(name="check", description="Check whether a user is blocked and see the staff reason.")
    @app_commands.describe(user="Discord user ID or mention")
    async def blacklist_check(self, interaction: discord.Interaction, user: str):
        await self._blacklist_entry(interaction, user, "check")

    @blacklist_group.command(name="list", description="List blacklisted Ticketmail users, 20 per page.")
    async def blacklist_list(self, interaction: discord.Interaction, page: app_commands.Range[int, 1] = 1):
        if not await self._check_staff_interaction(interaction):
            return
        blocked = await self.config.guild(interaction.guild).blocked_users()
        pages = (len(blocked) + 19) // 20
        if not blocked:
            result = "The ticket blacklist is empty."
        elif page > pages:
            result = f"Choose a page between 1 and {pages}."
        else:
            rows = [f"<@{uid}> (`{uid}`)" for uid in blocked[(page - 1) * 20:page * 20]]
            result = f"**Ticket blacklist · {len(blocked)} users · Page {page}/{pages}**\n" + "\n".join(rows)
        await interaction.response.send_message(result, ephemeral=True, allowed_mentions=NO_MENTIONS)

    @ticket_group.command(name="open", description="Open a ticket for a specific user.")
    @app_commands.default_permissions(manage_messages=True)
    async def ticket_open(self, interaction: discord.Interaction, user: discord.User):
        if not await self._check_staff_interaction(interaction):
            return
        await interaction.response.defer(ephemeral=True)

        default_guild_id = await self.config.default_guild_id()
        guild = self.bot.get_guild(default_guild_id) if default_guild_id else interaction.guild
        if not guild:
            guild = interaction.guild

        if await self._blocked(guild, user.id):
            return await interaction.followup.send("This user is blacklisted.", ephemeral=True)
        active_channel_id = await self.config.user(user).active_channel_id()
        if active_channel_id and guild.get_channel(active_channel_id):
            return await interaction.followup.send(f"❌ This user already has an open ticket: <#{active_channel_id}>", ephemeral=True)

        channel = await self._open_ticket(guild, [user], "general")
        if not channel:
            return await interaction.followup.send("Ticket routing changed. Try again.", ephemeral=True)
        await interaction.followup.send(f"✅ Ticket channel created in {channel.mention}", ephemeral=True)

    @ticket_group.command(name="group", description="Create a group ticket with multiple users.")
    @app_commands.describe(user_ids="Space-separated list of user IDs")
    @app_commands.default_permissions(manage_messages=True)
    async def ticket_group_cmd(self, interaction: discord.Interaction, user_ids: str):
        if not await self._check_staff_interaction(interaction):
            return
        await interaction.response.defer(ephemeral=True)

        default_guild_id = await self.config.default_guild_id()
        guild = self.bot.get_guild(default_guild_id) if default_guild_id else interaction.guild
        if not guild:
            guild = interaction.guild

        ids = user_ids.split()
        blocked = await self.config.guild(guild).blocked_users()
        if any(uid.isascii() and uid.isdigit() and int(uid) in blocked for uid in ids):
            return await interaction.followup.send("A blacklisted user cannot join a new group ticket.", ephemeral=True)
        users = []
        for i in ids:
            try:
                u = await self.bot.fetch_user(int(i))
                users.append(u)
            except Exception:
                pass
                
        if not users:
            return await interaction.followup.send("❌ No valid users found.")
            
        for u in users:
            active_id = await self.config.user(u).active_channel_id()
            if active_id and guild.get_channel(active_id):
                return await interaction.followup.send(f"❌ User {u.name} already has an open ticket.")
                
        channel = await self._open_ticket(guild, list({u.id: u for u in users}.values()), "general", group=True)
        if not channel:
            return await interaction.followup.send("One or more users already have a ticket or routing changed.", ephemeral=True)
        await interaction.followup.send(f"✅ Group ticket created: {channel.mention}")

    @ticket_group.command(name="loadmessages", description="Load messages linked to this ticket only.")
    @app_commands.describe(limit="Number of recent messages to load (default 50, max 200).")
    @app_commands.default_permissions(manage_messages=True)
    async def ticket_loadmessages(self, interaction: discord.Interaction, limit: int = 50):
        if not await self._check_staff_interaction(interaction):
            return
        owner_ids = await self.config.channel(interaction.channel).owner_ids()
        legacy_id = await self.config.channel(interaction.channel).owner_id()
        target_ids = owner_ids if owner_ids else ([legacy_id] if legacy_id else [])
        
        if not target_ids:
            return await interaction.response.send_message("❌ This channel is not an active ticket.", ephemeral=True)

        if not await self.is_department_staff(interaction.channel, interaction.user):
            return await interaction.response.send_message("Department access required.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        records = await self.config.custom("TICKET_MESSAGE", str(interaction.channel.id)).all()
        loaded = failed = 0
        for uid in target_ids:
            endpoints = [r["dms"][str(uid)] for r in records.values() if str(uid) in r["dms"]]
            for endpoint in sorted(endpoints, key=lambda pair: pair[1])[-max(1, min(limit, 200)):]:
                try:
                    m = await self._relay_message(*endpoint).fetch()
                    embed = discord.Embed(description=m.content or (m.embeds[0].description if m.embeds else "[Attachment]"),
                                          timestamp=m.created_at, color=discord.Color.blue())
                    embed.set_author(name=m.author.name)
                    files = [await a.to_file() for a in m.attachments]
                    await interaction.channel.send(embed=embed, files=files, allowed_mentions=NO_MENTIONS)
                    loaded += 1
                except discord.HTTPException:
                    failed += 1
        await interaction.followup.send(f"Loaded {loaded} linked ticket messages. {failed} unavailable.", ephemeral=True)

    @ticket_group.command(name="reply", description="Send a reply message to the ticket user(s).")
    @app_commands.describe(message="The message to send to the user(s).", anonymous="Send anonymously as Support Team?")
    async def ticket_reply_cmd(self, interaction: discord.Interaction, message: str, anonymous: bool = False):
        if not await self._check_staff_interaction(interaction, allow_assigned=True):
            return
        if not await self.can_reply_to_ticket(interaction.channel, interaction.user):
            return await interaction.response.send_message("This ticket is restricted to its claimant and co-assignees.", ephemeral=True)
        owner_ids = await self.config.channel(interaction.channel).owner_ids()
        legacy_id = await self.config.channel(interaction.channel).owner_id()
        target_ids = owner_ids if owner_ids else ([legacy_id] if legacy_id else [])
        
        if not target_ids:
            return await interaction.response.send_message("❌ This channel is not an active ticket.", ephemeral=True)

        if len(target_ids) == 1:
            await interaction.response.defer(ephemeral=True)
            sent = await self._execute_staff_reply_action(interaction.channel, interaction.user, message, anonymous, [])
            return await interaction.followup.send("Reply sent." if sent else "No reply was delivered. Check ticket access and whether the recipients can receive DMs.", ephemeral=True)

        view = ReplyConfirmationView(self, interaction.user, message, anonymous, attachments=[])
        embed = discord.Embed(
            title="⚠️ Confirm Broadcast Reply",
            description=f"This ticket has **{len(target_ids)} users**. Are you sure you want to send this message to all users in the group?\n\n**Message:**\n> {message}",
            color=discord.Color.orange()
        )
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        view.message = await interaction.original_response()

    @ticket_group.command(name="replyto", description="Send a message to only one specific user in a group ticket.")
    @app_commands.describe(user_id="The User ID or mention of the user to send the message to.", message="The message content.")
    async def ticket_replyto_cmd(self, interaction: discord.Interaction, user_id: str, message: str):
        if not await self._check_staff_interaction(interaction, allow_assigned=True):
            return
        if not await self.can_reply_to_ticket(interaction.channel, interaction.user):
            return await interaction.response.send_message("This ticket is restricted to its claimant and co-assignees.", ephemeral=True)
        owner_ids = await self.config.channel(interaction.channel).owner_ids() or []
        try:
            clean_id = int(user_id.strip("<@!>"))
        except ValueError:
            return await interaction.response.send_message("❌ Invalid user ID or mention provided.", ephemeral=True)
            
        if clean_id not in owner_ids:
            return await interaction.response.send_message("❌ That user is not part of this group ticket.", ephemeral=True)

        await interaction.response.defer(ephemeral=True)
        sent = await self._execute_staff_reply_action(interaction.channel, interaction.user, message, False, [], specific_target_id=clean_id)
        if not sent:
            return await interaction.followup.send("No reply was delivered. Check ticket access and whether the recipients can receive DMs.", ephemeral=True)
        
        target_user = self.bot.get_user(clean_id)
        name = target_user.name if target_user else str(clean_id)
        await interaction.followup.send(f"✅ Reply sent specifically to {name}.", ephemeral=True)

    @ticket_replyto_cmd.autocomplete('user_id')
    async def replyto_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        if not await self.can_reply_to_ticket(interaction.channel, interaction.user):
            return []
        owner_ids = await self.config.channel(interaction.channel).owner_ids() or []
        choices = []
        for uid in owner_ids:
            user = self.bot.get_user(uid) or await self.bot.fetch_user(uid)
            if user:
                name = f"{user.name} ({uid})"
                if current.lower() in name.lower() or current in str(uid):
                    choices.append(app_commands.Choice(name=name, value=str(uid)))
        return choices[:25]

    @ticket_group.command(name="claim", description="Claim this ticket and optionally restrict replies to assigned staff.")
    @app_commands.describe(restrict="Only the claimant and co-assignees may reply to the ticket users.")
    async def ticket_claim(self, interaction: discord.Interaction, restrict: bool = False):
        if not await self._check_staff_interaction(interaction, allow_assigned=True):
            return
        await interaction.response.defer()
        try:
            await self.claim_ticket(interaction.channel, interaction.user, restrict)
        except ValueError as exc:
            return await interaction.followup.send(str(exc), ephemeral=True)
        await interaction.channel.edit(topic=f"Claimed by {interaction.user.display_name} | {'Assigned staff only' if restrict else 'Staff replies open'}")
        await interaction.followup.send(f"{interaction.user.mention} claimed this ticket. Replies are {'restricted to assigned staff' if restrict else 'open to staff'}.")

    @ticket_group.command(name="invite", description="Invite a staff member to join your ticket as a co-assignee.")
    async def ticket_invite(self, interaction: discord.Interaction, member: discord.Member):
        if not await self._check_staff_interaction(interaction, allow_assigned=True):
            return
        await interaction.response.defer(ephemeral=True)
        try:
            await self.invite_assignee(interaction.channel, interaction.user, member)
        except (ValueError, discord.HTTPException) as exc:
            return await interaction.followup.send(f"Invitation not sent: {exc}", ephemeral=True)
        await interaction.followup.send(f"An invitation has been sent to {member.mention}.", ephemeral=True)

    @ticket_group.command(name="unassign", description="Remove a co-assignee or revoke an invitation from your ticket.")
    async def ticket_unassign(self, interaction: discord.Interaction, member: discord.Member):
        if not await self._check_staff_interaction(interaction, allow_assigned=True):
            return
        await interaction.response.defer(ephemeral=True)
        try:
            await self.remove_assignee(interaction.channel, interaction.user, member)
        except (ValueError, discord.HTTPException) as exc:
            return await interaction.followup.send(str(exc), ephemeral=True)
        await interaction.followup.send(f"{member.mention} is no longer assigned or invited.", ephemeral=True)

    @ticket_group.command(name="bypass", description="Administrators: add yourself as a co-assignee to a claimed ticket.")
    async def ticket_bypass(self, interaction: discord.Interaction):
        if not await self._check_staff_interaction(interaction):
            return
        try:
            await self.bypass_claim(interaction.channel, interaction.user)
        except ValueError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        await interaction.response.send_message(f"{interaction.user.mention} joined as a co-assignee using administrator bypass.")

    @ticket_group.command(name="escalate", description="Escalate this ticket to the higher-tier staff role.")
    @app_commands.describe(silent="Perform escalation silently without channel announcements?")
    @app_commands.default_permissions(manage_messages=True)
    async def ticket_escalate(self, interaction: discord.Interaction, silent: bool = False):
        if not await self._check_staff_interaction(interaction):
            return
        owner_ids = await self.config.channel(interaction.channel).owner_ids()
        legacy_id = await self.config.channel(interaction.channel).owner_id()
        target_ids = owner_ids if owner_ids else ([legacy_id] if legacy_id else [])
        
        if not target_ids:
            return await interaction.response.send_message("❌ This channel is not an active ticket.", ephemeral=True)

        esc_role_id = await self.config.guild(interaction.guild).escalation_role_id()
        if not esc_role_id:
            return await interaction.response.send_message("❌ No escalation role configured. Set one with `!modmailset escalationrole <role>`.", ephemeral=True)

        esc_role = interaction.guild.get_role(esc_role_id)
        if not esc_role:
            return await interaction.response.send_message("❌ The configured escalation role no longer exists.", ephemeral=True)

        if not await self._route_to_role(interaction, esc_role):
            return

        embed = discord.Embed(
            description=f"🚨 **Ticket Escalated!** Normal department role removed and ticket transferred to {esc_role.mention}.",
            color=discord.Color.red(),
            timestamp=datetime.datetime.now(datetime.timezone.utc)
        )
        await interaction.followup.send(embed=embed, ephemeral=True)
        if not silent:
            await interaction.channel.send(embed=embed, allowed_mentions=NO_MENTIONS)

    @ticket_group.command(name="transfer", description="Move this ticket to another department.")
    @app_commands.describe(department="The name of the department to move this ticket to.", silent="Move silently without notifying user?")
    @app_commands.default_permissions(manage_messages=True)
    async def ticket_transfer(self, interaction: discord.Interaction, department: str, silent: bool = False):
        if not await self._check_staff_interaction(interaction):
            return
        owner_ids = await self.config.channel(interaction.channel).owner_ids()
        legacy_id = await self.config.channel(interaction.channel).owner_id()
        target_ids = owner_ids if owner_ids else ([legacy_id] if legacy_id else [])
        
        if not target_ids:
            return await interaction.response.send_message("❌ This channel is not an active ticket.", ephemeral=True)

        departments = await self.config.guild(interaction.guild).departments()
        department = department.lower()

        if not isinstance(departments, dict) or department not in departments:
            options = ", ".join([d.title() for d in departments.keys()]) if isinstance(departments, dict) else "None"
            return await interaction.response.send_message(f"❌ Department not found. Options: `{options}`", ephemeral=True)

        dept_data = departments[department]
        role = interaction.guild.get_role(dept_data.get("role_id"))
        if not await self._route_to_role(interaction, role, department):
            return
        ticket_id = await self.config.channel(interaction.channel).ticket_id() or "UNKNOWN"

        success_embed = discord.Embed(
            description=f"✅ Ticket moved to the **{department.title()}** department.",
            color=discord.Color.orange()
        )
        await interaction.followup.send(embed=success_embed, ephemeral=True)
        if not silent:
            await interaction.channel.send(embed=success_embed, allowed_mentions=NO_MENTIONS)

        if not silent:
            for uid in target_ids:
                user = self.bot.get_user(uid)
                if user:
                    try:
                        embed = discord.Embed(
                            title="🔄 Department Transferred",
                            description=f"Your open ticket (**{ticket_id}**) has been successfully moved to the **{department.title()}** department.",
                            color=discord.Color.orange(),
                            timestamp=datetime.datetime.now(datetime.timezone.utc)
                        )
                        embed.set_footer(text="A specialized support member will be with you shortly.")
                        await self._send_ticket_notice(interaction.channel, user, embed)

                        dept_embed_dict = dept_data.get("embed") if isinstance(dept_data, dict) else None
                        if dept_embed_dict:
                            custom_greeting_embed = discord.Embed.from_dict(dept_embed_dict)
                            await self._send_ticket_notice(interaction.channel, user, custom_greeting_embed)

                    except discord.Forbidden:
                        pass

    @ticket_group.command(name="responsetimes", description="Show average staff response times by department.")
    @app_commands.describe(department="Show one department, or leave blank for all departments.")
    async def ticket_response_times(self, interaction: discord.Interaction, department: str = None):
        guild = interaction.guild
        staff_guild_id = await self.config.default_guild_id()
        if guild is None or guild.id != staff_guild_id:
            return await interaction.response.send_message("Use this command in the staff server.", ephemeral=True)

        settings = self.config.guild(guild)
        departments = await settings.departments()
        staff_roles = {data.get("role_id") for data in departments.values() if isinstance(data, dict)}
        if not interaction.user.guild_permissions.administrator and not any(
            role.id != guild.id and role.id in staff_roles for role in interaction.user.roles
        ):
            return await interaction.response.send_message("A department staff role or Administrator is required.", ephemeral=True)

        names = sorted(departments, key=str.casefold)
        if department is not None:
            selected = department.strip().lower()
            if selected not in departments:
                return await interaction.response.send_message("That department is not configured.", ephemeral=True)
            names = [selected]
        if not names:
            return await interaction.response.send_message("There are no configured departments.", ephemeral=True)

        metrics = (await settings.response_metrics())["departments"]
        for offset in range(0, len(names), 10):
            embed = discord.Embed(
                title="Department response times",
                description="Elapsed time from an unanswered DM to a delivered staff reply. Support hours are based on when the DM arrived (UTC).",
                color=discord.Color.blurple(),
            )
            for name in names[offset:offset + 10]:
                data = metrics.get(name, {})
                buckets = [data.get(key, {}) for key in ("in", "out")]
                in_hours, out_of_hours = [
                    (bucket.get("seconds", 0), bucket.get("count", 0)) for bucket in buckets
                ]
                total_seconds = in_hours[0] + out_of_hours[0]
                total_count = in_hours[1] + out_of_hours[1]
                embed.add_field(
                    name=name.title()[:256],
                    value=(
                        f"**Overall:** {format_response_average(total_seconds, total_count)} ({total_count} measured)\n"
                        f"**In hours:** {format_response_average(*in_hours)} ({in_hours[1]} measured)\n"
                        f"**Out of hours:** {format_response_average(*out_of_hours)} ({out_of_hours[1]} measured)"
                    ),
                    inline=False,
                )
            send = interaction.response.send_message if offset == 0 else interaction.followup.send
            await send(embed=embed, ephemeral=True, allowed_mentions=NO_MENTIONS)

    @ticket_group.command(name="close", description="Close this ticket and save the transcript logs.")
    @app_commands.describe(
        reason="The reason for closing the ticket.",
        anonymous="Close ticket anonymously as Support Team?",
        delay_hours="Number of hours to wait before closing (cancelled if user replies).",
        private="Keep transcript private (sent ONLY to you, omitting the public staff log)?",
        silent="Close silently without notifying the user?",
        text_only="Archive text only and skip file attachments and images?"
    )
    @app_commands.default_permissions(manage_messages=True)
    async def ticket_close(
        self, 
        interaction: discord.Interaction, 
        reason: str = "No reason provided", 
        anonymous: bool = False, 
        delay_hours: float = 0.0,
        private: bool = False,
        silent: bool = False,
        text_only: bool = False,
    ):
        if not await self._check_staff_interaction(interaction):
            return
        owner_ids = await self.config.channel(interaction.channel).owner_ids()
        legacy_id = await self.config.channel(interaction.channel).owner_id()
        target_ids = owner_ids if owner_ids else ([legacy_id] if legacy_id else [])
        
        if not target_ids:
            return await interaction.response.send_message("❌ This channel is not an active ticket.", ephemeral=True)

        if len(reason) > 1024:
            return await interaction.response.send_message("Use a reason of up to 1,024 characters.", ephemeral=True)
        if delay_hours and delay_hours > 0:
            close_time = datetime.datetime.now(datetime.timezone.utc).timestamp() + (delay_hours * 3600)
            
            async with self.config.guild(interaction.guild).scheduled_closes() as sc:
                sc[str(interaction.channel.id)] = {
                    "time": close_time,
                    "reason": reason,
                    "anon": anonymous,
                    "closer_id": interaction.user.id,
                    "private": private,
                    "silent": silent,
                    "text_only": text_only,
                }

            for uid in target_ids:
                user = self.bot.get_user(uid)
                if user and not silent:
                    try:
                        warning_embed = discord.Embed(
                            title="⏳ Ticket Auto-Close Warning",
                            description=f"This ticket is scheduled to close in **{delay_hours} hours**.\n\n**Reason:** {reason}\n\n*If you need further assistance, please reply to this message to cancel the automatic closure.*",
                            color=discord.Color.orange(),
                            timestamp=datetime.datetime.now(datetime.timezone.utc)
                        )
                        await self._send_ticket_notice(interaction.channel, user, warning_embed)
                    except discord.Forbidden:
                        pass
                        
            priv_note = " (Private Transcript)" if private else ""
            await interaction.response.send_message(f"✅ Ticket scheduled to close in **{delay_hours} hours** if no user response.{priv_note}", ephemeral=False)
            return

        await interaction.response.send_message(
            embed=discord.Embed(description="🔒 Closing ticket and archiving transcript...", color=discord.Color.red()), 
            ephemeral=True
        )
        closed = await self._execute_close(
            interaction.channel, reason, anonymous, interaction.user.id, private, silent, text_only=text_only
        )
        await interaction.edit_original_response(content="Ticket closed." if closed else "Ticket kept. Check activity, permissions and archive delivery.", embed=None)

    @commands.group(name="modmailset")
    @commands.admin_or_permissions(manage_guild=True)
    async def modmailset(self, ctx):
        pass

    @modmailset.command(name="mainguild")
    async def modmailset_mainguild(self, ctx, guild_id: int = None):
        if not guild_id:
            await self.config.guild(ctx.guild).main_guild_id.set(None)
            return await ctx.send("✅ Main guild association cleared.")
        await self.config.guild(ctx.guild).main_guild_id.set(guild_id)
        await ctx.send(f"✅ External staff server compatibility mapped to main guild ID `{guild_id}`.")

    @modmailset.command(name="escalationrole")
    async def modmailset_escalationrole(self, ctx, role: discord.Role = None):
        if role == ctx.guild.default_role:
            return await ctx.send("Choose a private staff role.")
        if not role:
            await self.config.guild(ctx.guild).escalation_role_id.set(None)
            return await ctx.send("✅ Escalation role cleared.")
            
        await self.config.guild(ctx.guild).escalation_role_id.set(role.id)
        await ctx.send(f"✅ Escalation role set to **{role.name}**. Using `/modmail escalate` will now reassign tickets to this role.")

    @modmailset.command(name="busy")
    async def modmailset_busy(self, ctx):
        current_state = await self.config.guild(ctx.guild).busy_mode()
        new_state = not current_state
        await self.config.guild(ctx.guild).busy_mode.set(new_state)
        
        if new_state:
            await ctx.send("🚨 **Busy mode has been ENABLED.**\n"
                           "* The bot status is now overridden to **Do Not Disturb**.\n"
                           "* New ticket owners will receive a dynamic high-volume warning embed field.")
        else:
            await ctx.send("✅ **Busy mode has been DISABLED.** Normal scheduling operations resumed.")

    @modmailset.command(name="hours")
    async def modmailset_hours(self, ctx, start_time: str = None, end_time: str = None):
        if not start_time or not end_time:
            await self.config.guild(ctx.guild).support_hours.set({"start": None, "end": None})
            return await ctx.send("✅ Support hours cleared. Modmail will operate 24/7.")
            
        try:
            datetime.datetime.strptime(start_time, "%H:%M")
            datetime.datetime.strptime(end_time, "%H:%M")
        except ValueError:
            return await ctx.send("❌ Invalid format. Please use 24h format `HH:MM` (e.g. `09:00 17:00`).")

        await self.config.guild(ctx.guild).support_hours.set({"start": start_time, "end": end_time})
        await ctx.send(f"✅ Operational support hours mapped from **{start_time} to {end_time} UTC**.")

    @modmailset.command(name="setdefault")
    async def modmailset_setdefault(self, ctx):
        async with self._open_lock:
            old_default_id = await self.config.default_guild_id()
            old_guild = self.bot.get_guild(old_default_id) if old_default_id else None
        
            if old_guild and old_guild != ctx.guild:
                await self._migrate_tickets_to_new_guild(old_guild, ctx.guild)
                await self.config.default_guild_id.set(ctx.guild.id)
                await ctx.send(f"✅ **{ctx.guild.name}** has been established as the staff server destination, and open tickets have been automatically transferred here.")
            else:
                await self.config.default_guild_id.set(ctx.guild.id)
                await ctx.send(f"✅ **{ctx.guild.name}** has been established as the destination server.")

    @modmailset.command(name="logchannel")
    async def modmailset_logchannel(self, ctx, channel: discord.TextChannel):
        await self.config.guild(ctx.guild).log_channel_id.set(channel.id)
        await ctx.send(f"✅ Logs will now be saved in {channel.mention}.")

    @modmailset.command(name="category")
    async def modmailset_category(self, ctx, category: discord.CategoryChannel):
        await self.config.guild(ctx.guild).ticket_category_id.set(category.id)
        await ctx.send(f"✅ All new tickets will now be created in the **{category.name}** category.")

    @modmailset.group(name="department")
    async def modmailset_department(self, ctx):
        pass

    async def _department_in_use(self, guild, name):
        return any(
            data.get("department") == name and (data.get("owner_id") or data.get("owner_ids"))
            and guild.get_channel(cid)
            for cid, data in (await self.config.all_channels()).items()
        )

    @modmailset_department.command(name="set")
    async def m_dep_set(self, ctx, name: str, role: discord.Role):
        if role == ctx.guild.default_role:
            return await ctx.send("Choose a private staff role.")
        name = name.lower()
        async with self._open_lock, self.config.guild(ctx.guild).departments() as deps:
            if (deps.get(name) or {}).get("role_id") != role.id and await self._department_in_use(ctx.guild, name):
                return await ctx.send("Transfer or close the department's open tickets before changing its role.")
            if name not in deps or not isinstance(deps[name], dict):
                deps[name] = {"role_id": role.id, "emoji": None, "embed": {}}
            else:
                deps[name]["role_id"] = role.id
        await ctx.send(f"✅ Department **{name.title()}** is now securely handled by the **{role.name}** role.")

    @modmailset_department.command(name="emoji")
    async def m_dep_emoji(self, ctx, name: str, emoji: str = None):
        name = name.lower()
        async with self.config.guild(ctx.guild).departments() as deps:
            if name not in deps:
                return await ctx.send(f"❌ Department `{name.title()}` does not exist. Please configure it first.")
            deps[name]["emoji"] = emoji
        if emoji:
            await ctx.send(f"✅ Department **{name.title()}** now uses emoji: {emoji}")
        else:
            await ctx.send(f"✅ Department **{name.title()}** emoji stripped.")

    @modmailset_department.command(name="message")
    async def m_dep_message(self, ctx, name: str):
        name = name.lower()
        departments = await self.config.guild(ctx.guild).departments()
        if not isinstance(departments, dict) or name not in departments:
            return await ctx.send(f"❌ Department `{name.title()}` does not exist.")
            
        existing_embed = departments[name].get("embed")
        view = EmbedBuilderView(self, ctx, name, existing_embed)
        
        await ctx.send(
            "**Interactive Greeting Embed Builder**\n"
            "This will create the greeting that is automatically sent to users when they open a ticket in this department.\n\n"
            "Click a button below to begin:",
            embed=view.current_embed,
            view=view
        )

    @modmailset_department.command(name="remove")
    async def m_dep_remove(self, ctx, name: str):
        name = name.lower()
        async with self._open_lock, self.config.guild(ctx.guild).departments() as deps:
            if await self._department_in_use(ctx.guild, name):
                return await ctx.send("Transfer or close open tickets before removing a department.")
            if isinstance(deps, dict) and name in deps:
                del deps[name]
                await ctx.send(f"✅ Department **{name.title()}** has been removed.")
            else:
                await ctx.send(f"❌ Department `{name.title()}` does not exist.")

    @modmailset.command(name="snippet")
    async def modmailset_snippet(self, ctx, name: str, is_anonymous: bool, *, text: str):
        name = name.lower()
        async with self.config.guild(ctx.guild).snippets() as snips:
            snips[name] = {"anon": is_anonymous, "text": text}
        await ctx.send(f"✅ Saved macro snippet `{name}`. Staff can now use `!{name}` to deploy.")

    @modmailset.command(name="autoresponder")
    async def modmailset_autoresponder(self, ctx, keyword: str, *, response: str):
        keyword = keyword.lower()
        async with self.config.guild(ctx.guild).auto_responders() as ar:
            ar[keyword] = response
        await ctx.send(f"✅ Automated trigger keyword `{keyword}` initialized and mapped.")

async def setup(bot):
    await bot.add_cog(Modmail(bot))
