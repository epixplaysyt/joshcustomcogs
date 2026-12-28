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
