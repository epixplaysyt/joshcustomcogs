import asyncio
import json
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock, MagicMock

import discord
import pytest

from test_regressions import guild, interaction, make_cog as make_cog

pytestmark = pytest.mark.asyncio
BASE = "https://orbit.example/api/public/v1/workspace/123"
MANAGER = 123456789012345678
NOTICE = dict(
    id="abc",
    userId="45",
    username="Sam",
    reason="Family vacation",
    startTime="2099-08-01T00:00:00Z",
    endTime="2099-08-10T00:00:00Z",
    approved=False,
    reviewed=False,
    revoked=False,
)


@pytest.fixture
def orbit(make_cog, monkeypatch):
    # Red unloads and reimports extension modules in the integration suite.
    from orbitlink import notices

    cog = make_cog("orbitlink.orbitlink")
    g = guild()
    cog.bot.get_guild.return_value = g
    msg = Obj(id=400, edit=AsyncMock())
    manager = Obj(id=MANAGER, bot=False, send=AsyncMock(return_value=msg))
    g.get_member.side_effect = lambda uid: manager if uid == manager.id else None
    state = Obj(
        module=notices,
        cog=cog,
        guild=g,
        manager=manager,
        msg=msg,
        group=cog.config.guild(g),
        rows=[dict(NOTICE)],
        employee=dict(userId=45, lineManagerId="77"),
        supervisor=dict(userId="77", discordId=str(MANAGER)),
        patch=Mock(),
    )

    def request(method, url, **kwargs):
        assert kwargs["headers"] == {"Authorization": "Bearer orbit_sample"}
        assert kwargs["allow_redirects"] is False
        if method == "PATCH":
            assert url == BASE + "/notices"
            body = kwargs["json"]
            data = dict(id=body["noticeId"], reviewed=True, approved=body["approved"])
            state.patch(body)
        else:
            assert method == "GET"
            data = {
                BASE + "/notices": state.rows,
                BASE + "/member/45": state.employee,
                BASE + "/member/77": state.supervisor,
            }[url]

        async def chunks(size):
            yield json.dumps(dict(success=True, data=data)).encode()

        response = MagicMock()
        response.__aenter__.return_value = Obj(status=200, content=Obj(iter_chunked=chunks))
        return response

    client = MagicMock()
    client.return_value.__aenter__.return_value = Obj(request=Mock(side_effect=request))
    monkeypatch.setattr("orbitlink.notices.aiohttp.ClientSession", client)
    state.ctx = Obj(guild=g, send=AsyncMock())
    return state


async def enable(state):
    await state.cog.eventset_url.callback(state.cog, state.ctx, BASE + "/notices")
    await state.group.api_token.set("orbit_sample")
    await state.cog.configure_notices(state.ctx, "on")
    state.manager.send.assert_awaited_once()
    state.msg.embeds = [state.manager.send.await_args.kwargs["embed"]]
    return state.cog.notice_views[state.msg.id]


@pytest.mark.parametrize(
    "approved,comment", [(True, "Enjoy your vacation!"), (False, ""), (False, "Dates conflict")]
)
async def test_notice_dm_and_review(orbit, approved, comment):
    s = orbit
    assert s.cog.qualified_name == "OrbitLink" and s.cog.config.cog_name == "EventBoard"
    assert "eventset" in s.cog.eventset.aliases
    view = await enable(s)
    assert view.is_persistent()
    assert s.msg.embeds[0].description == NOTICE["reason"]
    assert "Sam" in s.msg.embeds[0].author.name
    assert len(s.msg.embeds[0].fields) == 2
    assert NOTICE["reason"] not in str(await s.group.notice_deliveries())
    await s.cog.sync_notices(s.guild)
    s.manager.send.assert_awaited_once()
    i = interaction()
    i.message = s.msg
    assert not await view.interaction_check(i)
    i.user.id = MANAGER
    assert await view.interaction_check(i)
    i.response.send_modal = AsyncMock()
    await (view.approve if approved else view.deny).callback(i)
    modal = i.response.send_modal.await_args.args[0]
    modal.comment._value = comment
    await modal.on_submit(i)
    body = dict(noticeId="abc", approved=approved)
    if comment:
        body["reviewComment"] = comment
    s.patch.assert_called_once_with(body)
    assert s.msg.edit.await_args.kwargs["view"] is None
    await s.cog.sync_notices(s.guild)
    s.manager.send.assert_awaited_once()
    s.rows[0]["reviewed"] = True
    await s.cog.sync_notices(s.guild)
    assert not await s.group.notice_deliveries()


@pytest.mark.parametrize(
    "problem",
    [
        "wrong user",
        "other message",
        "reviewed",
        "revoked",
        "changed",
        "reassigned",
        "disabled",
        "paused",
        "workspace",
    ],
)
async def test_stale_notice_cannot_be_decided(orbit, problem):
    s = orbit
    view = await enable(s)
    if problem in ("reviewed", "revoked"):
        s.rows[0][problem] = True
    elif problem == "changed":
        s.rows[0]["reason"] = "different"
    elif problem == "reassigned":
        s.supervisor["discordId"] = str(MANAGER + 1)
    elif problem == "disabled":
        s.cog.bot.cog_disabled_in_guild.return_value = True
    elif problem == "paused":
        await s.cog.configure_notices(s.ctx, "off")
    elif problem == "workspace":
        await s.cog.eventset_url.callback(s.cog, s.ctx, BASE.replace("123", "321") + "/notices")
        assert not await s.group.notice_workspace()
    with pytest.raises(orbit.module.OrbitError):
        await s.cog.review_notice(
            view,
            401 if problem == "other message" else 400,
            42 if problem == "wrong user" else MANAGER,
            True,
            "",
        )
    s.patch.assert_not_called()


async def test_restored_buttons_and_concurrent_decisions(orbit):
    s = orbit
    await enable(s)
    s.cog.stop_notice_views(s.guild.id)
    await s.cog.restore_notice_views()
    view = s.cog.notice_views[400]
    s.cog.bot.add_view.assert_called_once_with(view, message_id=400)
    results = await asyncio.gather(
        *(s.cog.review_notice(view, 400, MANAGER, choice, "") for choice in [True, False]),
        return_exceptions=True,
    )
    assert sum(isinstance(result, orbit.module.OrbitError) for result in results) == 1
    s.patch.assert_called_once()


async def test_missing_discord_link_and_closed_dms_retry(orbit):
    s = orbit
    await s.group.set(
        dict(
            api_url=BASE + "/sessions/upcoming?limit=50",
            approved_origin="https://orbit.example",
            api_token="orbit_sample",
            notice_workspace=BASE,
        )
    )
    s.supervisor["discordId"] = None
    assert "awaiting retry" in await s.cog.sync_notices(s.guild)
    s.manager.send.assert_not_awaited()
    s.supervisor["discordId"] = str(MANAGER)
    s.manager.send.side_effect = discord.Forbidden(Obj(status=403, reason="Forbidden"), "closed")
    await s.cog.sync_notices(s.guild)
    assert not await s.group.notice_deliveries()
    s.manager.send.side_effect = None
    await s.cog.sync_notices(s.guild)
    assert "abc" in await s.group.notice_deliveries()


async def test_only_pending_and_unexpired(orbit):
    for change in [
        dict(reviewed=True),
        dict(approved=True),
        dict(revoked=True),
        dict(endTime="2020-01-01T00:00:00Z"),
    ]:
        assert not orbit.module.pending_notices([{**NOTICE, **change}])


async def test_board_only_key_and_unapproved_origin(orbit):
    s = orbit
    await s.cog.eventset_url.callback(s.cog, s.ctx, BASE + "/notices")
    await s.group.api_token.set("ab" * 16)
    await s.cog.configure_notices(s.ctx, "on")
    assert not await s.group.notice_workspace()
    await s.group.api_token.set("orbit_sample")
    await s.group.notice_workspace.set(BASE)
    await s.group.api_url.set("https://other.example/api/public/v1/workspace/123/sessions/upcoming")
    with pytest.raises(orbit.module.OrbitError):
        orbit.module.NoticeAPI(None, await s.group.all())


async def test_manager_change_reroutes_and_stale_dm_stops(orbit):
    s = orbit
    old = await enable(s)
    s.manager.id += 1
    s.supervisor["discordId"] = str(s.manager.id)
    s.manager.send.return_value = Obj(id=401)
    await s.cog.sync_notices(s.guild)
    assert s.manager.send.await_count == 2
    assert old.is_finished()
    assert set(s.cog.notice_views) == {401}
    assert s.cog.notice_views[401].manager_id == s.manager.id


async def test_one_server_per_workspace(orbit):
    s = orbit
    await enable(s)
    second = guild(2)
    other = s.cog.config.guild(second)
    await other.set(
        dict(
            api_url=BASE + "/sessions/upcoming",
            approved_origin="https://orbit.example",
            api_token="orbit_sample",
        )
    )
    await s.cog.configure_notices(Obj(guild=second, send=AsyncMock()), "on")
    assert not await other.notice_workspace()
    s.manager.send.assert_awaited_once()


async def test_failed_patch_does_not_mark_reviewed(orbit, monkeypatch):
    s = orbit
    view = await enable(s)
    original = orbit.module.NoticeAPI.request

    async def reject_patch(api, path, payload=None):
        if payload:
            return {"id": "abc", "approved": False, "reviewed": True}
        return await original(api, path)

    monkeypatch.setattr(orbit.module.NoticeAPI, "request", reject_patch)
    with pytest.raises(orbit.module.OrbitError, match="not confirmed"):
        await s.cog.review_notice(view, 400, MANAGER, True, "")
    assert not view.is_finished()
    assert (await s.group.notice_deliveries())["abc"]["message"] == 400


async def test_pausing_and_resuming_preserves_message(orbit):
    s = orbit
    old = await enable(s)
    await s.cog.configure_notices(s.ctx, "off")
    assert old.is_finished()
    await s.cog.configure_notices(s.ctx, "on")
    s.manager.send.assert_awaited_once()
    assert 400 in s.cog.notice_views
    assert not s.cog.notice_views[400].is_finished()


async def test_preserve_existing_board_configuration(orbit):
    from redbot.core import Config

    s = orbit
    legacy = Config.get_conf(None, identifier=8374629104, cog_name="EventBoard")
    await legacy.guild(s.guild).set(
        dict(
            api_token="orbit_old",
            channel_id=5,
            message_id=7,
            api_url=BASE + "/sessions/upcoming",
            approved_origin="https://orbit.example",
        )
    )
    assert await s.group.message_id() == 7
    assert await s.group.api_token() == "orbit_old"
    await s.cog.sync_notices(s.guild)
    s.manager.send.assert_not_awaited()


async def test_scheduled_sync_and_disabled_server(orbit):
    s = orbit
    await enable(s)
    s.rows.append(dict(NOTICE, id="second"))
    s.manager.send.return_value = Obj(id=401)
    s.cog.bot.cog_disabled_in_guild.return_value = True
    await s.cog.notice_loop()
    s.manager.send.assert_awaited_once()
    s.cog.bot.cog_disabled_in_guild.return_value = False
    await s.cog.notice_loop()
    assert s.manager.send.await_count == 2
    assert set(s.cog.notice_views) == {400, 401}
    await s.cog.notice_loop()
    assert s.manager.send.await_count == 2
