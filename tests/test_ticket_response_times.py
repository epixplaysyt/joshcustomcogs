import datetime
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

import discord
import pytest

from test_regressions import interaction, make_cog
from test_ticket_relay import relay_ticket


def utc(hour, minute=0, *, day=9):
    return datetime.datetime(2026, 12, day, hour, minute, tzinfo=datetime.timezone.utc)


@pytest.mark.asyncio
async def test_only_delivered_staff_replies_complete_each_participants_wait(make_cog):
    cog, g, channel = await relay_ticket(make_cog)
    settings = cog.config.guild(g)
    await settings.support_hours.set({"start": "09:00", "end": "17:00"})
    await settings.set_raw("response_stats", value={"help": {"in_avg": 2.0, "in_count": 20}})
    await cog.config.channel(channel).department.set("help")
    staff = Obj(id=56, display_name="Staff", display_avatar=Obj(url="https://example.com/avatar.png"), top_role=Obj(name="Staff"))
    g.get_member.return_value = staff
    cog.can_reply_to_ticket = AsyncMock(return_value=True)
    first_channel = Obj(id=30)
    first = Obj(
        id=42, name="First", display_avatar=Obj(url="https://example.com/avatar.png"),
        send=AsyncMock(return_value=Obj(id=discord.utils.time_snowflake(utc(18)), channel=first_channel)),
    )
    second_channel = Obj(id=31)
    second = Obj(
        id=43, name="Second", display_avatar=Obj(url="https://example.com/avatar.png"),
        send=AsyncMock(side_effect=discord.Forbidden(Obj(status=403, reason="Forbidden"), "DM closed")),
    )
    cog.bot.get_user.side_effect = {42: first, 43: second}.get
    channel.send.side_effect = (Obj(id=i) for i in range(100, 120))

    for uid, dm_channel, author, received in (
        (501, first_channel, first, utc(16, 30)),
        (502, first_channel, first, utc(17, 15)),
        (503, second_channel, second, utc(17, 45)),
    ):
        message = Obj(id=uid, channel=dm_channel, author=author, created_at=received, content="Help", attachments=[])
        await cog._relay_user_message(channel, message, "Member", utc(18))

    assert await cog._execute_staff_reply_action(channel, staff, "Hello", False, [])
    data = await settings.response_metrics()
    assert data["departments"] == {"help": {"in": {"seconds": 5400, "count": 1}}}
    assert "since" not in data["tickets"]["10"]["42"]
    assert data["tickets"]["10"]["43"]["since"] == utc(17, 45).timestamp()
    assert (await settings.get_raw("response_stats"))["help"]["in_count"] == 20

    second.send.side_effect = None
    second.send.return_value = Obj(id=discord.utils.time_snowflake(utc(19, 45)), channel=second_channel)
    assert await cog._execute_staff_reply_action(channel, staff, "Follow-up", False, [], specific_target_id=43)
    assert (await settings.response_metrics())["departments"]["help"]["out"] == {"seconds": 7200, "count": 1}


@pytest.mark.asyncio
async def test_out_of_order_dm_does_not_restart_answered_wait(make_cog):
    cog, g, channel = await relay_ticket(make_cog)
    await cog.config.guild(g).support_hours.set({"start": "22:00", "end": "06:00"})
    await cog._start_response_wait(channel, 42, utc(23, 30))
    await cog._record_response_deliveries(channel, {"42": Obj(id=discord.utils.time_snowflake(utc(1, day=10)))})
    await cog._start_response_wait(channel, 42, utc(23, 45))
    await cog._record_response_deliveries(channel, {"42": Obj(id=discord.utils.time_snowflake(utc(2, day=10)))})
    data = await cog.config.guild(g).response_metrics()
    assert data["departments"]["general"] == {"in": {"seconds": 5400, "count": 1}}
    assert "since" not in data["tickets"]["10"]["42"]


@pytest.mark.asyncio
async def test_department_response_command_shows_real_hours_and_weighted_counts(make_cog):
    cog, g, _ = await relay_ticket(make_cog)
    settings = cog.config.guild(g)
    await settings.departments.set({"general": {"role_id": 100}, "accounts": {"role_id": 200}})
    await settings.response_metrics.set({
        "tickets": {},
        "departments": {
            "general": {"in": {"seconds": 16200, "count": 3}, "out": {"seconds": 9000, "count": 1}},
        },
    })
    i = interaction(g)
    i.user.guild_permissions = discord.Permissions.none()
    i.user.roles = [Obj(id=100)]
    await cog.ticket_response_times.callback(cog, i)
    fields = {f.name: f.value for f in i.response.send_message.call_args.kwargs["embed"].fields}
    assert "No responses measured yet" in fields["Accounts"]
    assert "**Overall:** 1 hour, 45 minutes (4 measured)" in fields["General"]
    assert "**In hours:** 1 hour, 30 minutes (3 measured)" in fields["General"]
    assert "**Out of hours:** 2 hours, 30 minutes (1 measured)" in fields["General"]
    assert i.response.send_message.call_args.kwargs["ephemeral"] is True

    await cog.ticket_response_times.callback(cog, i, department="Accounts")
    assert [f.name for f in i.response.send_message.call_args.kwargs["embed"].fields] == ["Accounts"]

    i.user.roles = [Obj(id=g.id)]
    await cog.ticket_response_times.callback(cog, i)
    assert "department staff role" in i.response.send_message.call_args.args[0]
