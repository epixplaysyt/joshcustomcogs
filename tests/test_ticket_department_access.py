from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from test_moderation_features import claimed_ticket
from test_regressions import make_cog, interaction


@pytest.mark.asyncio
@pytest.mark.parametrize('permission', ['department', 'administrator', 'manage_messages', 'other_department', 'bot_owner', 'none'])
async def test_unclaimed_ticket_requires_its_department_or_administrator(make_cog, permission):
    cog, channel, members = await claimed_ticket(make_cog)
    await cog.config.channel(channel).claimed_by.set(None)
    member = members[2]
    member.roles = [SimpleNamespace(id=100)] if permission == 'department' else [SimpleNamespace(id=200)]
    member.guild_permissions = discord.Permissions(administrator=permission == 'administrator', manage_messages=permission == 'manage_messages')
    cog.bot.is_owner = AsyncMock(return_value=permission == 'bot_owner')
    allowed = permission in {'department', 'administrator'}
    assert await cog.can_reply_to_ticket(channel, member) is allowed
    i = interaction(channel.guild)
    i.channel = channel
    i.user = member
    i.permissions = member.guild_permissions
    assert await cog._check_staff_interaction(i, allow_assigned=True) is allowed


@pytest.mark.asyncio
async def test_slash_reply_sends_for_department_staff_without_manage_messages(make_cog):
    cog, channel, members = await claimed_ticket(make_cog)
    await cog.config.channel(channel).claimed_by.set(None)
    i = interaction(channel.guild)
    i.channel = channel
    i.user = members[2]
    cog._execute_staff_reply_action = AsyncMock(return_value=True)
    await cog.ticket_reply_cmd.callback(cog, i, 'Hello')
    cog._execute_staff_reply_action.assert_awaited_once_with(channel, members[2], 'Hello', False, [])
    assert i.followup.send.call_args.args[0] == 'Reply sent.'


@pytest.mark.asyncio
async def test_role_removal_revokes_assigned_reply_access(make_cog):
    cog, channel, members = await claimed_ticket(make_cog)
    assert await cog.can_reply_to_ticket(channel, members[1])
    members[1].roles = []
    assert not await cog.can_reply_to_ticket(channel, members[1])
    cog.bot.get_user.return_value = SimpleNamespace(send=AsyncMock())
    assert not await cog._execute_staff_reply_action(channel, members[1], 'No longer staff', False, [])
    cog.bot.get_user.return_value.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_channel_access_still_required(make_cog):
    cog, channel, members = await claimed_ticket(make_cog)
    channel.permissions_for = lambda member: discord.Permissions.none()
    assert not await cog.can_reply_to_ticket(channel, members[1])


@pytest.mark.asyncio
async def test_department_role_can_claim_through_slash_command(make_cog):
    cog, channel, members = await claimed_ticket(make_cog)
    await cog.config.channel(channel).claimed_by.set(None)
    channel.edit = AsyncMock()
    i = interaction(channel.guild)
    i.channel = channel
    i.user = members[2]
    await cog.ticket_claim.callback(cog, i, True)
    assert await cog.config.channel(channel).claimed_by() == 2
    assert await cog.config.channel(channel).restricted_reply()
    channel.edit.assert_awaited_once()
