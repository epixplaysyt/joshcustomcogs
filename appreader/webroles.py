"""Optional local department role lookup for AppReader."""
import hmac
import asyncio
import time
import uuid
import logging
import os

import discord
from aiohttp import web

log = logging.getLogger(__name__)


def resolve_ranks(departments, role_ids):
    result = []
    for name, department in departments.items():
        ranks = department.get("web_ranks", {})
        for rank in ("chairperson", "manager", "deputy"):
            role = department.get("role_id") if rank == "manager" else ranks.get(rank)
            if role and role in role_ids:
                result.append({"department": name, "rank": rank})
                break
    return result


class RoleService:
    def __init__(self, cog):
        self.cog = cog
        self.sent = {}
        self.delivery_lock = asyncio.Lock()
        self.runner = None

    async def start(self):
        self.secret = os.getenv("APPREADER_SECRET", "")
        if not self.secret:
            return
        if len(self.secret) < 32 or not self.secret.isascii():
            raise ValueError("Use at least 32 ASCII characters for APPREADER_SECRET")
        self.guild_id = int(os.environ["DISCORD_GUILD_ID"])
        app = web.Application(client_max_size=1024)
        app.router.add_post("/roles", self.lookup)
        app.router.add_post("/interviews", self.interview)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        try:
            await web.TCPSite(self.runner, "127.0.0.1", int(os.getenv("APPREADER_PORT", "7463"))).start()
        except Exception:
            await self.stop()
            raise
        log.info("Application role lookup listening on loopback")

    async def stop(self):
        if self.runner:
            await self.runner.cleanup()
            self.runner = None

    async def authenticated_request(self, request):
        if not hmac.compare_digest(request.headers.get("Authorization", "").encode(),
                                   ("Bearer " + self.secret).encode()):
            raise web.HTTPUnauthorized()
        try:
            data = await request.json()
        except (ValueError, UnicodeError) as exc:
            raise web.HTTPBadRequest() from exc
        if not isinstance(data, dict):
            raise web.HTTPBadRequest()
        if data.get("guild") != str(self.guild_id):
            raise web.HTTPForbidden()
        uid = data.get("user", "")
        if not isinstance(uid, str) or not uid.isascii() or not uid.isdecimal() or not 15 <= len(uid) <= 20:
            raise web.HTTPBadRequest()
        guild = self.cog.bot.get_guild(self.guild_id)
        if not guild or await self.cog.bot.cog_disabled_in_guild(self.cog, guild):
            raise web.HTTPServiceUnavailable()
        return data, guild, int(uid)

    async def interview(self, request):
        data, guild, uid = await self.authenticated_request(request)
        kind, start, duration = data.get("kind"), data.get("start"), data.get("duration")
        try:
            delivery_id = uuid.UUID(str(data.get("id")))
        except ValueError as exc:
            raise web.HTTPBadRequest() from exc
        if (kind not in ("booked", "reminder") or type(start) is not int
                or start <= 0 or duration not in (15, 30, 45, 60, 90)):
            raise web.HTTPBadRequest()
        async with self.delivery_lock:
            now = int(time.time() * 1000)
            self.sent = {k: v for k, v in self.sent.items() if v > now}
            if delivery_id in self.sent:
                return web.json_response({"status": "sent"})
            if start <= now:
                return web.json_response({"status": "unavailable"})
            heading = "Interview confirmed" if kind == "booked" else "Interview reminder"
            stamp = start // 1000
            try:
                member = await guild.fetch_member(uid)
                if member.bot or member.pending or member.id != uid:
                    return web.json_response({"status": "unavailable"})
                await member.send(
                    f"**{heading}**\n{guild.name} · <t:{stamp}:F> (<t:{stamp}:R>) · {duration} minutes",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except (discord.NotFound, discord.Forbidden):
                return web.json_response({"status": "unavailable"})
            except discord.HTTPException as exc:
                raise web.HTTPServiceUnavailable() from exc
            self.sent[delivery_id] = start
            return web.json_response({"status": "sent"})

    async def lookup(self, request):
        data, guild, uid = await self.authenticated_request(request)
        try:
            member = await guild.fetch_member(uid)
        except discord.NotFound:
            return web.json_response([])
        except discord.HTTPException as exc:
            raise web.HTTPServiceUnavailable() from exc
        if member.id != int(uid) or member.bot or member.pending:
            return web.json_response([])
        departments = await self.cog.config.guild(guild).departments()
        ids = {r.id for r in member.roles if not r.is_default()}
        return web.json_response(resolve_ranks(departments, ids))
