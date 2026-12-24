"""Run with the RedBot environment from the folder containing appreader."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from appreader.appreader import ScoreMailer, RankPicker
from appreader.webroles import RoleService, resolve_ranks


class Departments:
    def __init__(self, data):
        self.data = data

    def __await__(self):
        return self.__aenter__().__await__()

    async def __aenter__(self):
        return self.data

    async def __aexit__(self, *args):
        pass


class TestRanks(unittest.IsolatedAsyncioTestCase):
    async def test_optional_service(self):
        from unittest.mock import patch
        with patch.dict("os.environ", {"APPREADER_SECRET": ""}):
            service = RoleService(self.cog)
            await service.start()
            self.assertIsNone(service.runner)
            await service.stop()

    async def asyncSetUp(self):
        self.data = {
            "art": {"role_id": 1, "web_ranks": {"chairperson": 2, "deputy": 3}},
            "design": {"role_id": 4, "web_ranks": {"chairperson": 2}},
        }
        self.guild = NS(id=123, get_role=Mock(return_value=None))
        self.cog = object.__new__(ScoreMailer)
        self.cog.bot = NS(get_guild=lambda gid: self.guild)
        self.cog.config = NS(guild=lambda g: NS(departments=lambda: Departments(self.data)))

    async def test_roles(self):
        self.assertEqual(resolve_ranks(self.data, {1, 3}), [{"department":"art","rank":"manager"}])
        self.assertEqual(resolve_ranks(self.data, {3})[0]["rank"], "deputy")
        self.assertEqual([g["rank"] for g in resolve_ranks(self.data, {1,2,3,4})], ["chairperson"]*2)
        self.assertEqual(resolve_ranks(self.data, set()), [])

    async def test_picker(self):
        ctx = NS(guild=self.guild, send=AsyncMock(),author=NS(id=12),command=NS(can_run=AsyncMock(return_value=True)))
        await ScoreMailer.appranks.callback(self.cog,ctx,"Art")
        view = ctx.send.call_args.kwargs["view"]
        self.assertIsInstance(view, RankPicker)
        self.assertEqual(len(view.children),2)
        response=NS(edit_message=AsyncMock(),send_message=AsyncMock())
        interaction=NS(user=NS(id=22),response=response)
        self.assertFalse(await view.interaction_check(interaction))
        interaction.user.id=12
        self.assertTrue(await view.interaction_check(interaction))
        await view.children[0].callback(interaction)
        self.assertIsNone(self.data["art"]["web_ranks"]["chairperson"])
        self.assertEqual(self.data["art"]["web_ranks"]["deputy"],3)
        role=NS(guild=self.guild,id=5,is_default=lambda: False)
        await ScoreMailer.setapprank.callback(self.cog,ctx,"Art","deputy",role)
        self.assertEqual(resolve_ranks(self.data,{5})[0]["rank"],"deputy")
        self.assertEqual(self.data["art"]["role_id"],1)

    async def test_service(self):
        service=RoleService(self.cog)
        service.secret="test"
        service.guild_id=123
        self.guild.fetch_member=AsyncMock(return_value=NS(bot=False,pending=False,roles=[NS(id=1,is_default=lambda:False)]))
        app=web.Application()
        app.router.add_post("/roles",service.lookup)
        async with TestClient(TestServer(app)) as client:
            body={"user":"123456789012345678","guild":"123"}
            headers={"Authorization":"Bearer test"}
            self.assertEqual((await client.post("/roles",json=body)).status,401)
            self.assertEqual((await client.post("/roles",json={**body,"guild":"999"},headers=headers)).status,403)
            result=await client.post("/roles",json=body,headers=headers)
            self.assertEqual(await result.json(),[{"department":"art","rank":"manager"}])
            self.guild.fetch_member.assert_awaited_once_with(int(body["user"]))


if __name__ == "__main__":
    unittest.main()
