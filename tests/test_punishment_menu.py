from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from AdvancedMod.evidence import snapshot_message
from AdvancedMod.punishment_menu import PunishmentForm
from test_regressions import guild, interaction, make_cog


def context_menu_fixture(make_cog):
    cog = make_cog("AdvancedMod.advmod")
    server = guild()
    member = Mock(spec=discord.Member)
    member.id = 700
    member.mention = "<@700>"
    member.display_name = "Member"
    member.name = "member"
    member.bot = False
    server.get_member.return_value = member
    server.fetch_member = AsyncMock(return_value=member)
    message = Obj(
        id=33, author=member, guild=server, channel=Obj(id=20, name="chat"), webhook_id=None,
        is_system=Mock(return_value=False), jump_url="https://discord.com/channels/1/20/33",
        content="Repeated spam", created_at=discord.utils.snowflake_time(1450000000000000000),
        attachments=[], delete=AsyncMock(), _state=Obj(),
    )
    i = interaction(server)
    i.channel_id = 20
    i.app_permissions = discord.Permissions(manage_messages=True)
    i.permissions = discord.Permissions(manage_messages=True)
    i.response.is_done = Mock(return_value=True)
    i.is_expired = Mock(return_value=False)
    cog.bot.cog_disabled_in_guild = AsyncMock(return_value=False)
    cog.bot.get_cog = Mock(return_value=cog)
    cog._is_allowed_to_moderate = AsyncMock(return_value=(True, ""))
    return cog, server, member, message, i


@pytest.mark.asyncio
async def test_message_menu_is_guild_only_and_checks_staff_level(make_cog):
    cog, _, _, message, i = context_menu_fixture(make_cog)
    assert cog._punishment_menu.type == discord.AppCommandType.message
    assert cog._punishment_menu.guild_only
    cog._has_level_member = AsyncMock(return_value=False)
    await cog.open_punishment_menu(i, message)
    assert "permission" in i.response.send_message.call_args.args[0]
    assert "view" not in i.response.send_message.call_args.kwargs

    cog._has_level_member.side_effect = lambda guild, moderator, level: level == 1
    await cog.open_punishment_menu(i, message)
    payload = i.response.send_message.call_args
    assert payload.kwargs["ephemeral"]
    assert [option.value for option in payload.kwargs["view"].action.options] == ["warn", "timeout", "kick"]
    assert message.jump_url not in payload.args[0]
    assert "Repeated spam" in payload.kwargs["view"].proof


@pytest.mark.asyncio
async def test_timeout_form_applies_custom_duration_once_for_menu_owner(make_cog):
    cog, _, _, message, i = context_menu_fixture(make_cog)
    cog._has_level_member = AsyncMock(return_value=True)
    cog.apply_message_punishment = AsyncMock()
    await cog.open_punishment_menu(i, message)
    menu = i.response.send_message.call_args.kwargs["view"]
    form = PunishmentForm(menu, "timeout")
    form.reason._value = "Repeated spam"
    form.duration._values = ["custom"]
    form.custom._value = "29 days"
    await form.on_submit(i)
    assert "28 days" in i.response.send_message.call_args.args[0]
    cog.apply_message_punishment.assert_not_awaited()

    form.custom._value = "1h30m"
    original_user = i.user
    i.user = Obj(id=991)
    await form.on_submit(i)
    cog.apply_message_punishment.assert_not_awaited()
    i.user = original_user
    await form.on_submit(i)
    await form.on_submit(i)
    cog.apply_message_punishment.assert_awaited_once_with(
        i, message, "timeout", {"reason": "Repeated spam", "minutes": 90},
        proof=snapshot_message(message), delete_selected=False,
    )


@pytest.mark.asyncio
async def test_message_ban_keeps_class_three_approval_and_evidence_link(make_cog):
    cog, _, member, message, i = context_menu_fixture(make_cog)
    cog._has_level_member = AsyncMock(side_effect=lambda guild, moderator, level: level <= 2)
    cog.ban.can_run = AsyncMock(return_value=True)
    cog.ban.cog = cog
    cog.create_request = AsyncMock(return_value=Obj(id=12))
    cog._process_ban = AsyncMock()

    await cog.apply_message_punishment(
        i, message, "ban", {"reason": "Spam", "duration": "7d", "allow_appeals": True},
        proof=snapshot_message(message), delete_selected=True,
    )

    call = cog.create_request.call_args
    ctx, action, target, reason, evidence = call.args
    assert ctx.author is i.user
    assert (action, target, reason, evidence) == ("tempban", member, "Spam", snapshot_message(message))
    message.delete.assert_awaited_once()
    assert message.jump_url not in evidence
    assert call.kwargs["extra_data"] == {"duration": 604800}
    assert call.kwargs["ping_level"] == 3
    assert i.followup.send.call_args.kwargs["ephemeral"] is True
    cog._process_ban.assert_not_awaited()

    cog.ban.can_run.return_value = False
    await cog.apply_message_punishment(
        i, message, "ban", {"reason": "Spam", "duration": "permanent", "allow_appeals": True},
        proof=snapshot_message(message), delete_selected=True,
    )
    cog.create_request.assert_awaited_once()



@pytest.mark.asyncio
async def test_cog_registers_and_removes_message_menu(make_cog):
    cog = make_cog("AdvancedMod.advmod")
    cog.bot.tree = Mock()
    await cog.cog_load()
    cog.bot.tree.add_command.assert_called_once_with(cog._punishment_menu)
    cog.cog_unload()
    cog.bot.tree.remove_command.assert_called_once_with("Apply Punishment", type=discord.AppCommandType.message)


@pytest.mark.asyncio
async def test_text_evidence_retains_full_message_and_metadata(make_cog):
    from AdvancedMod.evidence import add_proof_field, prepare_proof_delivery
    _, _, _, message, _ = context_menu_fixture(make_cog)
    message.content = "Private text " * 180
    proof = snapshot_message(message)
    display, file = await prepare_proof_delivery(proof)
    embed = discord.Embed()
    add_proof_field(embed, display, file)
    assert "Author: Member" in embed.fields[0].value
    assert "Channel: #chat" in embed.fields[0].value
    assert "Sent:" in embed.fields[0].value
    assert file.filename == "message-evidence.txt"
    assert file.fp.read().decode().endswith(message.content)
    assert message.jump_url not in proof
    file.close()


@pytest.mark.asyncio
async def test_message_is_kept_when_evidence_could_not_be_posted(make_cog):
    cog, _, _, message, i = context_menu_fixture(make_cog)
    cog._has_level_member = AsyncMock(return_value=True)
    cog.warn.can_run = AsyncMock(return_value=True)
    cog.warn.cog = cog
    cog._dm_user = AsyncMock()
    cog.offer_appeal = AsyncMock()
    cog.log_immediate_action = AsyncMock(return_value=False)
    cog._process_warning_escalation = AsyncMock()
    await cog.apply_message_punishment(
        i, message, "warn", {"reason": "Spam"}, proof=snapshot_message(message), delete_selected=True
    )
    message.delete.assert_not_awaited()
    assert "kept" in i.followup.send.call_args.args[0]


@pytest.mark.asyncio
async def test_timeout_override_displays_attribution_and_rejects_stale_confirmation(make_cog):
    import datetime
    cog, server, member, _, i = context_menu_fixture(make_cog)
    member.timed_out_until = discord.utils.utcnow() + datetime.timedelta(hours=1)
    member.timeout = AsyncMock()
    cog._has_level_member = AsyncMock(return_value=True)
    cog._dm_user = AsyncMock()
    record = await cog.record_punishment(
        server, member, "timeout", Obj(id=55), "Original timeout reason", until=member.timed_out_until.timestamp()
    )
    ctx = Obj(guild=server, author=i.user, interaction=i, send=AsyncMock(), defer=AsyncMock())

    await cog.timeout.callback(cog, ctx, member, 120, "New reason", proof_link="proof")

    prompt = ctx.send.call_args.kwargs
    fields = {field.name: field.value for field in prompt["embed"].fields}
    assert fields["Original moderator"] == "<@55> (`55`)"
    assert fields["Original reason"] == "Original timeout reason"
    assert fields["New duration"] == "2 hours"
    member.timeout.assert_not_awaited()
    member.timed_out_until += datetime.timedelta(minutes=10)
    await prompt["view"].confirm.callback(i)
    member.timeout.assert_not_awaited()
    assert "changed" in i.followup.send.call_args.args[0]
    assert (await cog.config.guild(server).punishment_records())[record]["status"] == "active"


@pytest.mark.asyncio
async def test_ban_approval_requires_override_confirmation_for_existing_ban(make_cog):
    from AdvancedMod.advmod import DynamicRequestView
    cog, server, member, message, i = context_menu_fixture(make_cog)
    i.user.mention = "<@42>"
    i.message.id = message.id
    i.message.attachments = []
    cog._has_level_member = AsyncMock(return_value=True)
    active_ban = Obj(reason="First ban [case:1]")
    server.fetch_ban = AsyncMock(return_value=active_ban)
    await cog.record_punishment(server, member, "ban", Obj(id=55), "Original ban", ban_reason=active_ban.reason)
    await cog.config.guild(server).active_requests.set({
        "new": dict(message_id=message.id, type="tempban", target=member.id, author=99,
                    reason="Set a week", proof=snapshot_message(message), duration=604800, appealable=True)
    })
    cog._execute_ban_action = AsyncMock(return_value=True)
    review = DynamicRequestView(cog)
    await review.approve_button.callback(i)
    cog._execute_ban_action.assert_not_awaited()
    assert "new" in await cog.config.guild(server).active_requests()
    prompt = i.followup.send.call_args.kwargs
    assert "Original ban" in [field.value for field in prompt["embed"].fields]
    assert "1 week" in [field.value for field in prompt["embed"].fields]
    await prompt["view"].confirm.callback(i)
    assert cog._execute_ban_action.call_args.kwargs["expected_ban"] is active_ban
    assert await cog.config.guild(server).active_requests() == {}


@pytest.mark.asyncio
async def test_concurrent_warns_prompt_for_optional_confirmation(make_cog):
    import asyncio
    cog, server, member, _, i = context_menu_fixture(make_cog)
    cog._has_level_member = AsyncMock(return_value=True)
    cog._dm_user = AsyncMock()
    cog.offer_appeal = AsyncMock()
    cog.log_immediate_action = AsyncMock(return_value=True)
    cog._process_warning_escalation = AsyncMock()
    first = Obj(guild=server, author=Obj(id=56), interaction=i, send=AsyncMock())
    second = Obj(guild=server, author=i.user, interaction=i, send=AsyncMock())
    await asyncio.gather(
        cog.warn.callback(cog, first, member, "Original reason", "proof"),
        cog.warn.callback(cog, second, member, "Another reason", "proof"),
    )
    warnings = cog.config.member_from_ids(server.id, member.id).warnings
    assert len(await warnings()) == 1
    prompt = second.send.call_args.kwargs
    view = prompt["view"]
    assert view.confirm.label == "Warn anyway"
    assert "Original reason" in [field.value for field in prompt["embed"].fields]
    await view.confirm.callback(i)
    assert len(await warnings()) == 2
