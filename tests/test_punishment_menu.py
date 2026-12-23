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
    i.user.mention = "<@42>"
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
async def test_punishment_form_runs_native_hybrid_command_checks(make_cog):
    from redbot.core import commands

    cog, server, member, message, i = context_menu_fixture(make_cog)
    commands.Cog.__init__(cog)
    cog.requires.ready_event.set()
    cog.warn.cog = cog
    cog.warn.requires.ready_event.set()
    cog._has_level_member = AsyncMock(return_value=True)
    cog._dm_user = AsyncMock()
    cog.offer_appeal = AsyncMock()
    cog.log_immediate_action = AsyncMock()
    cog._process_warning_escalation = AsyncMock()
    i.client = cog.bot
    i.user.voice = None
    i.user.roles = []
    i.user.guild_permissions = discord.Permissions.none()
    i._baton = discord.utils.MISSING
    message.channel.type = discord.ChannelType.text
    message.channel.guild = server
    message.channel.category = None
    cog.bot.verify_permissions_hooks = AsyncMock(return_value=None)

    async def check_context(ctx, *, call_once=False):
        assert ctx.author is i.user
        assert ctx.command is cog.warn
        return True

    cog.bot.can_run = check_context
    await cog.open_punishment_menu(i, message)
    form = PunishmentForm(i.response.send_message.call_args.kwargs["view"], "warn")
    form.reason._value = "Repeated spam"
    await form.on_submit(i)

    i.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    i.followup.send.assert_awaited_once()
    assert "warning #1" in i.followup.send.call_args.kwargs["content"]
    assert i.followup.send.call_args.kwargs["ephemeral"] is True
    warnings = await cog.config.member_from_ids(server.id, member.id).warnings()
    assert warnings[0]["mod"] == i.user.id
    assert warnings[0]["proof"] == snapshot_message(message)


@pytest.mark.asyncio
async def test_punishment_form_reports_unexpected_failure_after_deferring(make_cog, caplog):
    cog, _, _, message, i = context_menu_fixture(make_cog)
    cog._has_level_member = AsyncMock(return_value=True)
    cog.apply_message_punishment = AsyncMock(side_effect=RuntimeError("Processing failed"))
    await cog.open_punishment_menu(i, message)
    form = PunishmentForm(i.response.send_message.call_args.kwargs["view"], "warn")
    form.reason._value = "Repeated spam"

    await form._scheduled_task(i, [], {})

    i.response.defer.assert_awaited_once()
    i.followup.send.assert_awaited_once()
    assert i.followup.send.call_args.kwargs["ephemeral"] is True
    assert "Check the current punishment" in i.followup.send.call_args.args[0]
    assert "Processing failed" in caplog.text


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
async def test_cog_registers_and_removes_message_menu(make_cog, monkeypatch):
    monkeypatch.setattr("AdvancedMod.advmod.modlog.register_casetypes", AsyncMock())
    cog = make_cog("AdvancedMod.advmod")
    cog.bot.tree = Mock()
    await cog.cog_load()
    cog.bot.tree.add_command.assert_called_once_with(cog._punishment_menu)
    cog.cog_unload()
    cog.bot.tree.remove_command.assert_called_once_with("Apply Punishment", type=discord.AppCommandType.message)


@pytest.mark.asyncio
@pytest.mark.parametrize("long_message", [False, True])
async def test_text_evidence_retains_full_message_and_metadata(make_cog, long_message):
    from AdvancedMod.evidence import add_proof_field, prepare_proof_delivery
    _, _, _, message, _ = context_menu_fixture(make_cog)
    message.content = "Private text\n```\n@everyone\n```\n" + ("More text " * 180 if long_message else "")
    message.attachments = [Obj(filename="example.png")]
    proof = snapshot_message(message)
    display, file = await prepare_proof_delivery(proof)
    embed = discord.Embed()
    add_proof_field(embed, display, file)
    value = embed.fields[0].value
    assert value.startswith("```\nPrivate text\n")
    assert value.count("```") == 2
    assert value.index("@everyone") < value.index("\n```\nAuthor: Member")
    assert "Channel: #chat" in value
    assert "Sent:" in value
    assert "Attachments: example.png" in value
    assert len(value) <= 1024
    if long_message:
        assert value.endswith("Full text attached.")
        assert file.filename == "message-evidence.txt"
        assert file.fp.read().decode() == proof
        file.close()
    else:
        assert file is None
    assert message.jump_url not in proof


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
    server.me.guild_permissions = discord.Permissions(view_audit_log=True)

    async def audit_logs(**kwargs):
        yield Obj(id=991, target=member, reason=active_ban.reason, user=cog.bot.user)

    server.audit_logs = audit_logs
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
    assert cog._execute_ban_action.call_args.kwargs["expected_ban_id"] == 991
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


@pytest.mark.asyncio
@pytest.mark.parametrize("delete_selected,review_posted", [(False, True), (True, False), (True, True)])
async def test_message_ban_preserves_history_and_counts_director_review_evidence(make_cog, delete_selected, review_posted):
    cog, server, member, message, i = context_menu_fixture(make_cog)
    cog._has_level_member = AsyncMock(return_value=True)
    cog.ban.can_run = AsyncMock(return_value=True)
    cog.ban.cog = cog
    server.fetch_ban = AsyncMock(return_value=None)
    server.ban = AsyncMock()
    cog._dm_user = AsyncMock()
    cog.offer_appeal = AsyncMock()
    cog.log_immediate_action = AsyncMock(return_value=None)
    cog.create_request = AsyncMock(return_value=Obj(id=120) if review_posted else None)

    await cog.apply_message_punishment(
        i, message, "ban", {"reason": "Spam", "duration": "7d", "allow_appeals": False},
        proof=snapshot_message(message), delete_selected=delete_selected,
    )

    assert server.ban.call_args.args == (member,)
    assert server.ban.call_args.kwargs["delete_message_seconds"] == 0
    assert cog.create_request.call_args.args[1] == "director review (strict ban)"
    assert message.delete.await_count == int(delete_selected and review_posted)


@pytest.mark.asyncio
async def test_queued_message_ban_approval_does_not_purge_history(make_cog):
    from AdvancedMod.advmod import DynamicRequestView

    cog, server, member, message, i = context_menu_fixture(make_cog)
    cog._has_level_member = AsyncMock(return_value=True)
    server.fetch_ban = AsyncMock(return_value=None)
    server.ban = AsyncMock()
    cog._dm_user = AsyncMock()
    cog.offer_appeal = AsyncMock()
    cog.log_immediate_action = AsyncMock()
    i.user.mention = "<@42>"
    i.message.attachments = []
    await cog.config.guild(server).active_requests.set({
        "queued": dict(message_id=i.message.id, type="tempban", target=member.id, author=56,
                       reason="Spam", proof=snapshot_message(message), duration=86400),
    })

    await DynamicRequestView(cog).approve_button.callback(i)

    assert server.ban.call_args.kwargs["delete_message_seconds"] == 0
    assert await cog.config.guild(server).active_requests() == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("request_type", ["tempban", "kick"])
async def test_failed_approval_message_edit_cannot_repeat_punishment(make_cog, request_type):
    from AdvancedMod.advmod import DynamicRequestView

    cog, server, member, message, i = context_menu_fixture(make_cog)
    cog._has_level_member = AsyncMock(return_value=True)
    cog._dm_user = AsyncMock()
    cog.offer_appeal = AsyncMock()
    cog.log_immediate_action = AsyncMock()
    server.fetch_ban = AsyncMock(return_value=None)
    server.ban = AsyncMock()
    member.kick = AsyncMock()
    i.message.attachments = []
    requests = cog.config.guild(server).active_requests
    await requests.set({
        "queued": dict(message_id=i.message.id, type=request_type, target=member.id, author=56,
                       reason="Spam", proof=snapshot_message(message)),
    })

    async def fail_message_edit(**kwargs):
        assert await requests() == {}
        raise discord.Forbidden(Obj(status=403, reason="Forbidden"), "Missing permissions")

    i.message.edit.side_effect = fail_message_edit
    view = DynamicRequestView(cog)
    await view.approve_button.callback(i)

    i.followup.send.assert_awaited_once_with(
        "Request approved, but Discord could not update the request message.", ephemeral=True,
    )
    await view.approve_button.callback(i)

    punishment = server.ban if request_type == "tempban" else member.kick
    punishment.assert_awaited_once()
    i.message.edit.assert_awaited_once()
    assert "already been processed" in i.response.send_message.call_args.args[0]


@pytest.mark.asyncio
async def test_warning_history_only_links_log_for_readers_and_hides_capture(make_cog):
    cog, server, member, message, i = context_menu_fixture(make_cog)
    cog._has_level_member = AsyncMock(return_value=True)
    cog._dm_user = AsyncMock()
    cog.offer_appeal = AsyncMock()
    cog._process_warning_escalation = AsyncMock()
    staff_log = Obj(id=701, permissions_for=Mock(return_value=discord.Permissions.none()))
    cog.log_immediate_action = AsyncMock(return_value=Obj(guild=server, id=702, channel=staff_log))
    server.get_channel_or_thread = Mock(return_value=staff_log)
    ctx = Obj(guild=server, author=i.user, send=AsyncMock())

    await cog.warn.callback(cog, ctx, member, "Spam", proof_link=snapshot_message(message))
    ctx.interaction = i
    stored = await cog.config.member_from_ids(server.id, member.id).warnings()
    assert stored[0]["evidence_log"] == {"channel": 701, "message": 702}
    assert message.content in stored[0]["proof"]

    for allowed in (False, True):
        staff_log.permissions_for.return_value = discord.Permissions(view_channel=allowed, read_message_history=allowed)
        await cog.warnings.callback(cog, ctx, member)
        history = ctx.send.call_args.kwargs["embed"].fields[0].value
        assert message.content not in history and "Channel: #chat" not in history
        assert ("https://discord.com/channels/1/701/702" in history) is allowed


@pytest.mark.asyncio
async def test_denial_defers_while_review_lock_is_held(make_cog):
    import asyncio
    from AdvancedMod.advmod import DynamicRequestView

    cog, server, _, _, i = context_menu_fixture(make_cog)
    cog._has_level_member = AsyncMock(return_value=True)
    deferred = asyncio.Event()
    i.response.defer.side_effect = lambda **kwargs: deferred.set()
    await cog.config.guild(server).active_requests.set({
        "queued": dict(message_id=i.message.id, type="tempban", target=700, author=56),
    })
    view = DynamicRequestView(cog)

    async with cog._request_review_lock:
        task = asyncio.create_task(view.deny_button.callback(i))
        await asyncio.wait_for(deferred.wait(), timeout=1)
        i.message.edit.assert_not_awaited()
    await task
    i.message.edit.assert_awaited_once()
    assert await cog.config.guild(server).active_requests() == {}
    assert i.followup.send.call_args.args[0] == "Request denied."


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", [None, "Same reason"])
async def test_ban_override_rejects_replaced_ban_even_with_same_reason(make_cog, reason):
    cog, server, member, _, i = context_menu_fixture(make_cog)
    cog._has_level_member = AsyncMock(return_value=True)
    server.me.guild_permissions = discord.Permissions(view_audit_log=True)
    server.fetch_ban = AsyncMock(return_value=Obj(reason=reason))
    server.ban = AsyncMock()
    event = Obj(id=1, target=member, reason=reason, user=Obj(id=456))

    async def audit_logs(**kwargs):
        yield event

    server.audit_logs = audit_logs
    ctx = Obj(guild=server, author=i.user, interaction=i, send=AsyncMock())
    await cog._process_ban(server, member, i.user, "Override", "Proof", True, temp_duration=86400, ctx=ctx)
    prompt = ctx.send.call_args.kwargs["view"]
    event = Obj(id=2, target=member, reason=reason, user=Obj(id=789))
    await prompt.confirm.callback(i)
    server.ban.assert_not_awaited()
    assert "changed" in i.followup.send.call_args.args[0]


@pytest.mark.asyncio
async def test_ban_without_audit_identity_does_not_offer_confirmation(make_cog):
    cog, server, member, _, i = context_menu_fixture(make_cog)
    server.me.guild_permissions = discord.Permissions.none()
    server.fetch_ban = AsyncMock(return_value=Obj(reason=None))
    server.ban = AsyncMock()
    ctx = Obj(guild=server, author=i.user, interaction=i, send=AsyncMock())
    await cog._process_ban(server, member, i.user, "Override", "Proof", True, temp_duration=86400, ctx=ctx)
    assert "could not be verified" in ctx.send.call_args.args[0]
    assert "view" not in ctx.send.call_args.kwargs
    server.ban.assert_not_awaited()


@pytest.mark.asyncio
async def test_ban_identity_rejects_earlier_ban_when_a_newer_unban_exists(make_cog):
    cog, server, member, _, _ = context_menu_fixture(make_cog)
    server.me.guild_permissions = discord.Permissions(view_audit_log=True)

    async def audit_logs(*, action, **kwargs):
        if action == discord.AuditLogAction.ban:
            yield Obj(id=1, target=member, reason="Spam")
        else:
            yield Obj(id=2, target=member)

    server.audit_logs = audit_logs
    assert await cog._current_ban_event(server, member, Obj(reason="Spam")) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failed_lookup", ["fetch_ban", "fetch_user"])
async def test_approval_lookup_error_replies_privately_and_leaves_request_pending(make_cog, failed_lookup):
    from AdvancedMod.advmod import DynamicRequestView

    cog, server, member, message, i = context_menu_fixture(make_cog)
    cog._has_level_member = AsyncMock(return_value=True)
    cog._execute_ban_action = AsyncMock()
    i.message.attachments = []
    failure = discord.HTTPException(Obj(status=503, reason="Unavailable"), "Discord is unavailable")
    if failed_lookup == "fetch_ban":
        server.fetch_ban = AsyncMock(side_effect=failure)
    else:
        server.get_member.return_value = None
        cog.bot.fetch_user.side_effect = failure

    pending = {
        "queued": dict(message_id=i.message.id, type="tempban", target=member.id, author=56,
                       reason="Spam", proof=snapshot_message(message), duration=86400),
    }
    await cog.config.guild(server).active_requests.set(pending)

    await DynamicRequestView(cog).approve_button.callback(i)

    i.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    response = i.followup.send.call_args
    assert "still pending" in response.args[0]
    assert response.kwargs["ephemeral"] is True
    assert await cog.config.guild(server).active_requests() == pending
    i.message.edit.assert_not_awaited()
    cog._execute_ban_action.assert_not_awaited()
