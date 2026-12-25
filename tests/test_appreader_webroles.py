"""Run with the RedBot environment from the folder containing appreader."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from appreader.appreader import ScoreMailer, RankPicker, AppReaderView
from redbot.core import commands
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
        self.member = NS(id=12,bot=False,pending=False,guild_permissions=NS(administrator=True),get_role=Mock(return_value=None))
        self.guild.fetch_member = AsyncMock(return_value=self.member)
        self.cog.bot = NS(get_guild=lambda gid: self.guild, cog_disabled_in_guild=AsyncMock(return_value=False), is_admin=AsyncMock(return_value=False),is_owner=AsyncMock(return_value=False))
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
        interaction=NS(user=NS(id=22),guild_id=123,data={'values':[]},response=response)
        self.assertFalse(await view.interaction_check(interaction))
        interaction.user.id=12
        self.assertTrue(await view.interaction_check(interaction))
        interaction.guild_id=456
        self.assertFalse(await view.interaction_check(interaction))
        interaction.guild_id=123
        self.member.guild_permissions.administrator=False
        self.assertFalse(await view.interaction_check(interaction))
        self.member.guild_permissions.administrator=True
        self.assertTrue(await view.interaction_check(interaction))
        await view.children[0].callback(interaction)
        self.assertIsNone(self.data["art"]["web_ranks"]["chairperson"])
        self.assertEqual(self.data["art"]["web_ranks"]["deputy"],3)
        role=NS(guild=self.guild,id=5,is_default=lambda: False)
        await ScoreMailer.setapprank.callback(self.cog,ctx,"Art","deputy",role)
        self.assertEqual(resolve_ranks(self.data,{5})[0]["rank"],"deputy")
        self.assertEqual(self.data["art"]["role_id"],1)

    async def test_mapping_permissions(self):
        ctx = NS(guild=self.guild,send=AsyncMock(),author=NS(id=12))
        self.member.guild_permissions.administrator=False
        role=NS(guild=self.guild,id=5,is_default=lambda:False)
        for command, args in [(ScoreMailer.setapprank,("chairperson",role)),(ScoreMailer.setapprole,(role,)),(ScoreMailer.appranks,())]:
            with self.assertRaises(commands.UserFeedbackCheckFailure):
                await command.callback(self.cog,ctx,"art",*args)
        self.assertEqual(self.data["art"]["web_ranks"]["chairperson"],2)
        self.cog.bot.is_admin.return_value=True
        for invalid in (NS(id=123,guild=self.guild,is_default=lambda:True),NS(id=77,guild=NS(id=456),is_default=lambda:False)):
            await ScoreMailer.setapprole.callback(self.cog,ctx,"art",invalid)
            await ScoreMailer.setapprank.callback(self.cog,ctx,"art","chairperson",invalid)
        self.assertEqual(self.data["art"]["role_id"],1)
        self.assertEqual(self.data["art"]["web_ranks"]["chairperson"],2)

    async def test_reader_session(self):
        self.member.guild_permissions.administrator=False
        self.member.get_role.return_value=True
        ctx=NS(guild=self.guild,author=NS(id=12))
        interaction=NS(user=ctx.author,response=NS(send_message=AsyncMock()))
        view=AppReaderView("art",[{"votes":[],"q_and_a":[]}],ctx,self.cog)
        self.assertTrue(await view.interaction_check(interaction))
        self.member.get_role.return_value=None
        self.assertFalse(await view.interaction_check(interaction))
        self.member.pending=True
        self.member.guild_permissions.administrator=True
        self.assertFalse(await view.interaction_check(interaction))

    async def test_interview_messages(self):
        import time
        import uuid
        service = RoleService(self.cog)
        service.guild_id = 123
        service.secret = "test"
        self.guild.name = "Studio"
        self.member.send = AsyncMock()
        self.member.id = 123456789012345678
        data = dict(user=str(self.member.id), guild="123", id=str(uuid.uuid4()),
                    start=int(time.time()*1000)+3600000, duration=30, kind="booked")
        headers = {"Authorization": "Bearer test"}
        app = web.Application()
        app.router.add_post("/interviews", service.interview)
        async with TestClient(TestServer(app)) as client:
            self.assertEqual((await client.post("/interviews", json=data)).status, 401)
            for _ in range(2):
                result = await client.post("/interviews", json=data, headers=headers)
                self.assertEqual(await result.json(), {"status":"sent"})
            self.member.send.assert_awaited_once()
            self.assertIn("confirmed", self.member.send.await_args.args[0])
            data.update(id=str(uuid.uuid4()), kind="reminder")
            await client.post("/interviews", json=data, headers=headers)
            self.assertEqual(self.member.send.await_count, 2)
            self.assertIn("reminder", self.member.send.await_args.args[0])
            data.update(id=str(uuid.uuid4()), start=1)
            result = await client.post("/interviews", json=data, headers=headers)
            self.assertEqual(await result.json(), {"status":"unavailable"})
            self.assertEqual(self.member.send.await_count, 2)

    async def test_service(self):
        service=RoleService(self.cog)
        service.secret="test"
        service.guild_id=123
        self.guild.fetch_member=AsyncMock(return_value=NS(id=123456789012345678,bot=False,pending=False,roles=[NS(id=1,is_default=lambda:False)]))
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
            self.cog.bot.cog_disabled_in_guild.return_value=True
            self.assertEqual((await client.post("/roles",json=body,headers=headers)).status,503)
            self.cog.bot.cog_disabled_in_guild.return_value=False
            self.guild.fetch_member.return_value.pending=True
            self.assertEqual(await (await client.post("/roles",json=body,headers=headers)).json(),[])
            self.assertEqual((await client.post("/roles",json=[],headers=headers)).status,400)


if __name__ == "__main__":
    unittest.main()
