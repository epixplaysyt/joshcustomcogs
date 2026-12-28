from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from test_regressions import guild, interaction, make_cog as make_cog

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("change", ["none", "origin", "owner", "expired"])
async def test_single_key_setup(make_cog, change):
    cog = make_cog("eventboard.eventboard")
    server = guild()
    group = cog.config.guild(server)
    await group.approved_origin.set("https://events.example")
    cog.bot.is_owner.return_value = True
    i = interaction(server)
    i.response.send_modal = AsyncMock()
    ctx = SimpleNamespace(guild=server, author=i.user, invoked_with="key", send=AsyncMock())
    await cog.eventset_token.callback(cog, ctx)
    view = ctx.send.await_args.kwargs["view"]
    other = interaction(server)
    other.user.id = 123
    assert not await view.interaction_check(other)
    assert await view.interaction_check(i)
    await view.enter_key.callback(i)
    modal = i.response.send_modal.await_args.args[0]
    assert len(modal.children) == 1
    modal.api_key._value = "  sample-key  "
    if change == "origin":
        await group.approved_origin.set("https://other.example")
    elif change == "owner":
        cog.bot.is_owner.return_value = False
    elif change == "expired":
        view.stop()
    submit = interaction(server)
    await modal.on_submit(submit)
    assert await group.api_token() == ("sample-key" if change == "none" else "")
    assert "sample-key" not in str(submit.followup.send.await_args_list)
    assert "sample-key" not in str(ctx.send.await_args_list)
    view.stop()
    modal.stop()


async def test_legacy_token_import(make_cog):
    cog = make_cog("eventboard.eventboard")
    server = guild()
    group = cog.config.guild(server)
    await group.approved_origin.set("https://events.example")
    cog.bot.get_shared_api_tokens = AsyncMock(return_value={"token": "old-key"})
    cog.bot.remove_shared_api_tokens = AsyncMock()
    ctx = SimpleNamespace(guild=server, invoked_with="token", send=AsyncMock())
    await cog.eventset_token.callback(cog, ctx)
    assert await group.api_token() == "old-key"
    cog.bot.remove_shared_api_tokens.assert_awaited_once_with(f"orbit_{server.id}", "token")


@pytest.mark.parametrize("board", [True, False])
async def test_orbit_request_format(make_cog, board):
    cog = make_cog("eventboard.eventboard")
    origin = "https://instance.planetaryapp.cloud"
    route = origin + "/api/public/v1/workspace/123/sessions/upcoming"
    url = route + "?limit=50&page=1&category=event"
    key = "ab" * 16 if board else "orbit_example"
    endpoint, headers, _ = cog._request(dict(api_url=url, approved_origin=origin, api_token=key))
    assert endpoint == (route + "?category=event" if board else url)
    assert headers == {"Authorization": key if board else "Bearer " + key}


@pytest.mark.parametrize("status", [301, 401, 403, 404, 429, 500, 200])
async def test_orbit_debug_safe_errors(make_cog, monkeypatch, status):
    from unittest.mock import MagicMock

    cog = make_cog("eventboard.eventboard")
    ctx = SimpleNamespace(guild=guild(), send=AsyncMock())
    origin = "https://instance.planetaryapp.cloud"
    route = origin + "/api/public/v1/workspace/123/sessions/upcoming"
    key = "ab" * 16
    await cog.config.guild(ctx.guild).set(dict(
        api_url=route + "?limit=50&page=1", approved_origin=origin, api_token=key
    ))

    async def chunks(size):
        yield b"<html>private dashboard</html>"

    response = SimpleNamespace(status=status, content=SimpleNamespace(iter_chunked=chunks))
    session = MagicMock()
    session.get.return_value.__aenter__.return_value = response
    client = MagicMock()
    client.return_value.__aenter__.return_value = session
    monkeypatch.setattr("eventboard.eventboard.aiohttp.ClientSession", client)
    await cog.eventset_debug.callback(cog, ctx)
    session.get.assert_called_once_with(route, headers={"Authorization": key}, timeout=10, allow_redirects=False)
    message = ctx.send.await_args.args[0]
    assert (str(status) if status != 200 else "invalid JSON") in message
    assert key not in message and origin not in message and "private dashboard" not in message
