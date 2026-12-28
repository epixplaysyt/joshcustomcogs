from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from test_regressions import guild, interaction, make_cog as make_cog
from test_ticket_relay import relay_ticket, payload

pytestmark = pytest.mark.asyncio
UID = 123456789012345678


async def test_blacklist_registration_and_management(make_cog):
    cog, g, _ = await relay_ticket(make_cog)
    group = cog.ticket_group.get_command("blacklist")
    assert {c.name for c in group.commands} == {"add", "remove", "check", "list"}
    assert all(c.binding is cog for c in group.commands)
    i = interaction(g, True)
    settings = cog.config.guild(g)
    await cog.blacklist_add.callback(cog, i, f"<@!{UID}>", "Spam")
    await cog.blacklist_add.callback(cog, i, str(UID), "duplicate")
    assert await settings.blocked_users() == [UID]
    await cog.blacklist_check.callback(cog, i, str(UID))
    reply = i.followup.send.await_args
    assert "Spam" in reply.args[0] and reply.kwargs["ephemeral"]
    await cog.blacklist_list.callback(cog, i)
    assert str(UID) in i.response.send_message.await_args.args[0]
    assert i.response.send_message.await_args.kwargs["ephemeral"]
    await cog.blacklist_remove.callback(cog, i, str(UID))
    assert not await settings.blocked_users()
    assert not await settings.blacklist_details()


@pytest.mark.parametrize(
    "server,allowed,target",
    [
        (2, True, str(UID)),
        (1, False, str(UID)),
        (1, True, "invalid"),
        (1, True, "99999999999999999999"),
    ],
)
async def test_reject_invalid_blacklist_requests(make_cog, server, allowed, target):
    cog, g, _ = await relay_ticket(make_cog)
    i = interaction(guild(server), allowed)
    await cog.blacklist_add.callback(cog, i, target)
    i.response.send_message.assert_awaited_once()
    assert not await cog.config.guild(g).blocked_users()
    assert not await cog.config.guild(i.guild).blocked_users()


async def test_blocked_open_and_stale_department_prompt(make_cog):
    cog, g, _ = await relay_ticket(make_cog)
    user = Obj(id=UID, bot=False)
    cog._create_ticket = AsyncMock()
    cog._create_group_ticket = AsyncMock()
    await cog.config.guild(g).blocked_users.set([UID])
    await cog.on_message(Obj(guild=None, author=user, content="hello"))
    assert not await cog._open_ticket(g, [user], "support")
    assert not await cog._open_ticket(g, [Obj(id=55), user], "general", group=True)
    cog._create_ticket.assert_not_awaited()
    cog._create_group_ticket.assert_not_awaited()
    await cog.blacklist_remove.callback(cog, interaction(g, True), str(UID))
    await cog._open_ticket(g, [user], "support")
    cog._create_ticket.assert_awaited_once()


async def test_blacklist_preserves_active_ticket_and_other_participants(make_cog):
    cog, g, channel = await relay_ticket(make_cog)
    user = Obj(id=UID, bot=False)
    other = Obj(id=43, bot=False)
    for member in (user, other):
        await cog.config.user(member).active_channel_id.set(channel.id)
    await cog.config.channel(channel).owner_ids.set([UID, other.id])
    scheduled = cog.config.guild(g).scheduled_closes
    await scheduled.set({str(channel.id): {"time": 123}})
    msg = Obj(author=user, guild=None, content="help", mentions=[], reference=None)
    await cog.blacklist_add.callback(cog, interaction(g, True), str(UID))
    cog._closing.add(channel.id)
    await cog.on_message(msg)
    assert channel.id not in cog._changed
    assert await scheduled()
    assert not await cog._relay_user_message(
        channel, msg, "Member", discord.utils.utcnow()
    )
    assert not await cog._user_initiated_close(user, channel)
    assert await cog._ticket_users(channel) == [UID, other.id]
    cog._closing.clear()
    channel.typing = AsyncMock()
    await cog.on_typing(Mock(spec=discord.DMChannel), user, None)
    channel.typing.assert_not_awaited()
    await cog._save_relay(channel.id, 101, {str(UID): [30, 100]})
    cog._relay_message = Mock()
    await cog.on_raw_reaction_add(payload(30, 100, user_id=UID))
    cog._relay_message.assert_not_called()
    cog._relay_user_message = AsyncMock()
    msg.author = other
    await cog.on_message(msg)
    cog._relay_user_message.assert_awaited_once()
    await cog.blacklist_remove.callback(cog, interaction(g, True), str(UID))
    msg.author = user
    await cog.on_message(msg)
    assert cog._relay_user_message.await_count == 2
