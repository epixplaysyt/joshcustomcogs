"""Orbit inactivity notices. Discord handles delivery, Orbit owns review state."""

import hashlib
import json
import logging
import re
import time
from datetime import datetime, timezone

import aiohttp
import discord
from discord.ext import tasks
from yarl import URL


log = logging.getLogger("red.orbitlink.notices")
NO_MENTIONS = discord.AllowedMentions.none()


class OrbitError(ValueError):
    """A diagnostic safe to show in Discord."""


def workspace_base(settings):
    try:
        url = URL(settings["api_url"])
        match = re.fullmatch(r"/api/public/v1/workspace/([1-9][0-9]*)/sessions/upcoming/?", url.path)
        if (
            match
            and url.scheme == "https"
            and url.user is None
            and not url.fragment
            and str(url.origin()) == settings["approved_origin"]
        ):
            return f"{url.origin()}/api/public/v1/workspace/{match[1]}"
    except ValueError:
        pass
    return ""


def parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def pending_notices(rows):
    if not isinstance(rows, list):
        raise OrbitError("Unexpected Orbit notices response.")
    result = {}
    now = discord.utils.utcnow()
    for row in rows:
        if not isinstance(row, dict):
            raise OrbitError("Invalid notice record.")
        if row.get("reviewed") is not False or row.get("revoked") is not False or row.get("approved"):
            continue
        end = parse_time(row.get("endTime"))
        if end and end <= now:
            continue
        if not end or not parse_time(row.get("startTime")):
            continue
        notice_id = row.get("id")
        if (
            not isinstance(notice_id, str)
            or not notice_id
            or not re.fullmatch(r"[1-9][0-9]{0,19}", str(row.get("userId")))
            or not isinstance(row.get("reason"), str)
        ):
            continue
        result[notice_id] = row
    return result


def revision(row):
    # Do not retain the employee's reason in Red Config.
    snapshot = [str(row["userId"]), row["startTime"], row["endTime"], row["reason"]]
    return hashlib.sha256(json.dumps(snapshot).encode()).hexdigest()


class RateLimited(OrbitError):
    pass


class NoticeAPI:
    def __init__(self, session, settings):
        self.session = session
        self.members = {}
        self.base = workspace_base(settings)
        if not self.base or self.base != settings["notice_workspace"]:
            raise OrbitError("Set an approved Orbit workspace URL and enable notices first.")
        key = settings["api_token"].strip()
        if not key or re.fullmatch(r"[0-9a-fA-F]{32}", key):
            raise OrbitError("Notices require a workspace API key. Use orbitlink key, not a board key.")
        self.headers = {"Authorization": "Bearer " + key}

    async def request(self, path, payload=None):
        method = "GET" if payload is None else "PATCH"
        options = {} if payload is None else {"json": payload}
        try:
            async with self.session.request(
                method,
                self.base + path,
                headers=self.headers,
                timeout=12,
                allow_redirects=False,
                **options,
            ) as response:
                if response.status == 429:
                    raise RateLimited("Orbit rate limit reached. Sync will retry later.")
                if response.status != 200:
                    raise OrbitError(f"Orbit {method} returned HTTP {response.status}.")
                body = bytearray()
                async for part in response.content.iter_chunked(65536):
                    body.extend(part)
                    if len(body) > 8 * 1024 * 1024:
                        raise OrbitError("Orbit response exceeded 8 MiB.")
            result = json.loads(body)
        except OrbitError:
            raise
        except (aiohttp.ClientError, TimeoutError, ValueError, RecursionError) as exc:
            raise OrbitError("Could not verify Orbit's response. Try again later.") from exc
        if not isinstance(result, dict) or result.get("success") is not True or "data" not in result:
            raise OrbitError("Orbit did not confirm the operation.")
        return result["data"]

    async def pending(self):
        return pending_notices(await self.request("/notices"))

    async def member(self, uid):
        uid = str(uid)
        if not re.fullmatch(r"[1-9][0-9]{0,19}", uid):
            raise OrbitError("Missing Orbit line manager.")
        if uid in self.members:
            return self.members[uid]
        member = await self.request(f"/member/{uid}")
        if not isinstance(member, dict) or str(member.get("userId")) != uid:
            raise OrbitError("Could not verify the Orbit workspace member.")
        self.members[uid] = member
        return member

    async def manager(self, row):
        employee = await self.member(row["userId"])
        manager_id = employee.get("lineManagerId")
        if not manager_id and isinstance(employee.get("lineManager"), dict):
            manager_id = employee["lineManager"].get("userid")
        if not manager_id or str(manager_id) == str(row["userId"]):
            raise OrbitError("Missing or invalid line manager in Orbit.")
        manager = await self.member(manager_id)
        discord_id = str(manager.get("discordId"))
        if (
            not re.fullmatch(r"[1-9][0-9]{14,19}", discord_id)
            or int(discord_id) >= 2**64
            or discord_id == str(employee.get("discordId"))
        ):
            raise OrbitError("Missing or invalid manager Discord link in Orbit.")
        return int(discord_id)

    async def review(self, notice_id, approved, comment):
        body = {"noticeId": notice_id, "approved": approved}
        if comment:
            body["reviewComment"] = comment
        saved = await self.request("/notices", body)
        if (
            not isinstance(saved, dict)
            or saved.get("id") != notice_id
            or saved.get("reviewed") is not True
            or saved.get("approved") is not approved
        ):
            raise OrbitError("Decision not confirmed. Check the notice in Orbit before retrying.")


def notice_embed(guild, row):
    name = discord.utils.escape_markdown(str(row.get("username") or "Roblox user"))
    reason = discord.utils.escape_mentions(discord.utils.escape_markdown(row["reason"]))
    if len(reason) > 4000:
        reason = reason[:3950] + "…\nSee Orbit for the full reason."
    embed = discord.Embed(
        title="Inactivity notice",
        description=reason or "No reason supplied.",
        color=discord.Color.gold(),
    )
    embed.set_author(name=f"{name[:100]} · Roblox {row['userId']}")
    for label, key in (("Starts", "startTime"), ("Ends", "endTime")):
        embed.add_field(name=label, value=discord.utils.format_dt(parse_time(row[key]), "F"))
    embed.set_footer(text=f"{guild.name} · Awaiting your review")
    return embed


class ReviewModal(discord.ui.Modal):
    comment = discord.ui.TextInput(
        label="Comment for the staff member",
        required=False,
        style=discord.TextStyle.paragraph,
        max_length=1000,
    )

    def __init__(self, view, message, approved):
        super().__init__(title="Approve notice" if approved else "Deny notice", timeout=300)
        self.review_view = view
        self.message = message
        self.approved = approved

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        view = self.review_view
        try:
            await view.cog.review_notice(
                view, self.message.id, interaction.user.id, self.approved, self.comment.value.strip()
            )
        except OrbitError as exc:
            return await interaction.followup.send(str(exc), ephemeral=True)

        decision = "Approved" if self.approved else "Denied"
        embed = self.message.embeds[0].copy()
        embed.color = discord.Color.green() if self.approved else discord.Color.red()
        embed.set_footer(text=f"{decision} in Orbit")
        try:
            await self.message.edit(embed=embed, view=None)
        except discord.HTTPException:
            pass
        await interaction.followup.send(f"{decision} in Orbit.", ephemeral=True)


class NoticeView(discord.ui.View):
    def __init__(self, cog, guild_id, notice_id, manager_id):
        super().__init__(timeout=None)
        self.cog = cog
        self.guild_id = guild_id
        self.notice_id = notice_id
        self.manager_id = manager_id
        self.checked_at = time.monotonic()

    async def interaction_check(self, interaction):
        if interaction.guild is None and interaction.user.id == self.manager_id:
            return True
        await interaction.response.send_message(
            "This review is assigned to another manager.", ephemeral=True
        )
        return False

    @discord.ui.button(label="Approve", style=discord.ButtonStyle.success, custom_id="orbitlink:approve")
    async def approve(self, interaction, button):
        await interaction.response.send_modal(ReviewModal(self, interaction.message, True))

    @discord.ui.button(label="Deny", style=discord.ButtonStyle.danger, custom_id="orbitlink:deny")
    async def deny(self, interaction, button):
        await interaction.response.send_modal(ReviewModal(self, interaction.message, False))


class NoticeReview:
    def stop_notice_views(self, guild_id):
        for message_id, view in list(self.notice_views.items()):
            if view.guild_id == guild_id:
                self.notice_views.pop(message_id).stop()

    def forget_notice(self, entry):
        view = self.notice_views.pop(entry.get("message"), None)
        if view:
            view.stop()

    async def restore_notice_views(self):
        for gid, settings in (await self.config.all_guilds()).items():
            if settings["notice_workspace"]:
                for nid, entry in settings["notice_deliveries"].items():
                    if not entry.get("done"):
                        self.restore_notice_view(gid, nid, entry)

    def restore_notice_view(self, gid, nid, entry):
        if entry["message"] not in self.notice_views:
            view = NoticeView(self, gid, nid, entry["manager"])
            self.bot.add_view(view, message_id=entry["message"])
            self.notice_views[entry["message"]] = view

    async def configure_notices(self, ctx, action):
        guild = ctx.guild
        group = self.config.guild(guild)
        if action == "status":
            if not await group.notice_workspace():
                return await ctx.send("Notice reviews are off.")
            return await ctx.send(
                self.notice_status.get(guild.id, "Enabled. Waiting for the next sync.")
            )
        if action == "off":
            async with group.message_id.get_lock():
                await group.notice_workspace.clear()
                self.stop_notice_views(guild.id)
                self.notice_status.pop(guild.id, None)
            return await ctx.send("Notice delivery and reviews paused.")
        if action not in ("on", "sync"):
            return await ctx.send("Use orbitlink notices on, off, status or sync.")
        if action == "on":
            async with self.notice_setup_lock, group.message_id.get_lock():
                settings = await group.all()
                base = workspace_base(settings)
                if not base:
                    return await ctx.send(
                        "Use orbitlink url with the numeric workspace's upcoming sessions or notices URL."
                    )
                if any(
                    other != guild.id and data["notice_workspace"] == base
                    for other, data in (await self.config.all_guilds()).items()
                ):
                    return await ctx.send(
                        "Another server already handles this workspace. Turn notices off there first."
                    )
                settings["notice_workspace"] = base
                try:
                    NoticeAPI(None, settings)
                except OrbitError as exc:
                    return await ctx.send(str(exc))
                await group.notice_workspace.set(base)
        await ctx.send(await self.sync_notices(guild))

    @tasks.loop(minutes=1)
    async def notice_loop(self):
        await self.bot.wait_until_red_ready()
        for gid, settings in (await self.config.all_guilds()).items():
            guild = self.bot.get_guild(gid)
            if not guild or not settings["notice_workspace"]:
                continue
            try:
                await self.sync_notices(guild, scheduled=True)
            except Exception as exc:
                log.error("Notice sync failed for guild %s (%s)", gid, type(exc).__name__)
                self.notice_status[gid] = "Sync failed. Check the bot logs."

    async def sync_notices(self, guild, *, scheduled=False):
        group = self.config.guild(guild)
        async with group.message_id.get_lock():
            if await self.bot.cog_disabled_in_guild(self, guild) or not await group.notice_workspace():
                return "Notice reviews are off."
            try:
                async with aiohttp.ClientSession() as session:
                    api = NoticeAPI(session, await group.all())
                    status = await self.deliver_notices(guild, api, scheduled=scheduled)
            except OrbitError as exc:
                status = str(exc)
            self.notice_status[guild.id] = status
            return status

    async def manager_member(self, guild, manager_id):
        member = guild.get_member(manager_id)
        if member is None:
            try:
                member = await guild.fetch_member(manager_id)
            except discord.HTTPException as exc:
                raise OrbitError("Manager is unavailable in this Discord server.") from exc
        if member.bot:
            raise OrbitError("The manager's Discord account is a bot.")
        return member

    async def deliver_notices(self, guild, api, *, scheduled):
        pending = await api.pending()
        deliveries = self.config.guild(guild).notice_deliveries
        saved = await deliveries()
        for nid in saved.keys() - pending.keys():
            self.forget_notice(saved[nid])
            await deliveries.clear_raw(nid)
        sent = waiting = 0
        last_error = ""
        # Send new notices first. A manager lookup for an older notice may be rate limited.
        for nid in sorted(pending, key=lambda key: key in saved):
            row = pending[nid]
            entry = saved.get(nid, {})
            if entry.get("done"):
                continue
            digest = revision(row)
            previous = self.notice_views.get(entry.get("message"))
            unchanged = entry.get("revision") == digest
            # Refresh assignments periodically. Manual sync and reviews always check live.
            if scheduled and unchanged and previous and time.monotonic() - previous.checked_at < 300:
                continue
            try:
                manager_id = await api.manager(row)
                if unchanged and entry.get("manager") == manager_id:
                    self.restore_notice_view(guild.id, nid, entry)
                    self.notice_views[entry["message"]].checked_at = time.monotonic()
                    continue
                member = await self.manager_member(guild, manager_id)
                view = NoticeView(self, guild.id, nid, manager_id)
                message = await member.send(
                    embed=notice_embed(guild, row), view=view, allowed_mentions=NO_MENTIONS
                )
            except RateLimited:
                raise
            except (OrbitError, discord.HTTPException, TimeoutError) as exc:
                waiting += 1
                last_error = (
                    str(exc)
                    if isinstance(exc, OrbitError)
                    else "Discord could not deliver a manager DM."
                )
                continue
            await deliveries.set_raw(
                nid, value=dict(manager=manager_id, message=message.id, revision=digest)
            )
            self.forget_notice(entry)
            self.notice_views[message.id] = view
            sent += 1
        return f"Orbit notices · {len(pending)} pending · {sent} sent · {waiting} awaiting retry. {last_error}".strip()

    async def review_notice(self, view, message_id, actor_id, approved, comment):
        guild = self.bot.get_guild(view.guild_id)
        if not guild or actor_id != view.manager_id or view.is_finished():
            raise OrbitError("This review is no longer available.")
        group = self.config.guild(guild)
        nid = view.notice_id
        async with group.message_id.get_lock():
            settings = await group.all()
            entry = settings["notice_deliveries"].get(nid, {})
            if (
                await self.bot.cog_disabled_in_guild(self, guild)
                or not settings["notice_workspace"]
                or entry.get("message") != message_id
                or entry.get("manager") != actor_id
                or self.notice_views.get(message_id) is not view
            ):
                raise OrbitError("This review is no longer available.")
            await self.manager_member(guild, actor_id)
            async with aiohttp.ClientSession() as session:
                api = NoticeAPI(session, settings)
                row = (await api.pending()).get(nid)
                if not row or revision(row) != entry["revision"]:
                    raise OrbitError("This notice changed or is no longer pending. Check Orbit.")
                if await api.manager(row) != actor_id:
                    raise OrbitError("You are no longer assigned to this notice.")
                await api.review(nid, approved, comment)
            # Guard against stale GET responses until Orbit stops returning this notice.
            await group.notice_deliveries.set_raw(nid, value={"done": True})
            self.forget_notice(entry)

    async def red_delete_data_for_the_user(self, *, user_id, **kwargs):
        for gid in await self.config.all_guilds():
            group = self.config.guild_from_id(gid)
            async with group.message_id.get_lock(), group.notice_deliveries() as deliveries:
                for nid, entry in list(deliveries.items()):
                    if entry.get("manager") == user_id:
                        self.forget_notice(deliveries.pop(nid))
