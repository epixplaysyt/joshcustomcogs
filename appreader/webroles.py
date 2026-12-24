"""Optional local department role lookup for AppReader."""
import hmac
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

    async def lookup(self, request):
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
        try:
            member = await guild.fetch_member(int(uid))
        except discord.NotFound:
            return web.json_response([])
        except discord.HTTPException as exc:
            raise web.HTTPServiceUnavailable() from exc
        if member.id != int(uid) or member.bot or member.pending:
            return web.json_response([])
        departments = await self.cog.config.guild(guild).departments()
        ids = {r.id for r in member.roles if not r.is_default()}
        return web.json_response(resolve_ranks(departments, ids))
