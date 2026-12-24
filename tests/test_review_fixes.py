import asyncio
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock
import pytest
import discord
from test_regressions import make_cog as make_cog, guild, interaction

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(("minutes", "expiry"), [(30, 1800), (None, None)])
async def test_escalation_duration(make_cog, minutes, expiry):
    cog = make_cog("AdvancedMod.advmod")
    ctx = Obj(guild=guild(), send=AsyncMock())
    await cog.set_punishment.callback(cog, ctx, 1, "ban", minutes)
    await cog.config.member_from_ids(1, 42).warnings.set([{"proof": "x"}])
    cog._process_ban = AsyncMock()
    await cog._process_warning_escalation(ctx, Obj(id=42))
    assert cog._process_ban.await_args.kwargs["temp_duration"] == expiry


@pytest.mark.parametrize(
    ("count", "action", "duration"),
    [(0, "ban", 1), (1, "ban", -1), (1, "timeout", 40321), (1, "kick", 30)],
)
async def test_invalid_threshold(make_cog, count, action, duration):
    cog = make_cog("AdvancedMod.advmod")
    ctx = Obj(guild=guild(), send=AsyncMock())
    await cog.set_punishment.callback(cog, ctx, count, action, duration)
    assert str(count) not in await cog.config.guild(ctx.guild).punishments()


async def test_legacy_ban_needs_review(make_cog):
    cog = make_cog("AdvancedMod.advmod")
    g = guild()
    g.unban = AsyncMock()
    cog.bot.get_guild.return_value = g
    cog.bot.get_user.return_value = Obj(id=42)
    g.get_channel.return_value = Obj(send=AsyncMock())
    pending = cog.config.guild(g).pending_appeals
    await pending.set([dict(timestamp=0, hold_seconds=10, user_id=42)])
    for _ in range(2):
        await cog.appeal_notifier()
    g.unban.assert_not_awaited()
    assert (await pending())[0]["manual_review"]
    g.get_channel.return_value.send.assert_awaited_once()


async def test_director_review_cannot_be_dismissed_by_class_two(make_cog):
    from AdvancedMod.advmod import DynamicRequestView

    cog = make_cog("AdvancedMod.advmod")
    g = guild()
    cog._has_level_member = AsyncMock(side_effect=lambda g, m, tier: tier <= 2)
    requests = cog.config.guild(g).active_requests
    await requests.set({"request": dict(type="ban_review", message_id=123)})
    await DynamicRequestView(cog).deny_button.callback(interaction(g))
    assert "request" in await requests()
    assert cog._has_level_member.await_args.args[-1] == 5


async def test_sessions(make_cog):
    cog = make_cog("guesses.guesses")
    first, second = guild(1), guild(2)
    channel = Mock(set_permissions=AsyncMock(), send=AsyncMock())
    await cog._open_guessing_channel(first, channel, "a", True, 1, 2)
    await cog._open_guessing_channel(second, channel, "b", True, 1, 2)
    await cog._close_guessing_channel(second, channel, "b")
    assert await cog.config.guild(first).session_state()
    assert set(cog.sessions) == {first.id}


async def test_rollover(make_cog):
    cog = make_cog("quotatracker.quotatracker")
    g = guild()
    author = Obj(id=42, guild=g, bot=False)
    data = cog.config.member(author)
    await cog.config.main_guild_id.set(g.id)
    await cog.config.guild(g).departments.set({"test": {"quota": 100}})
    await data.department.set("test")
    cog._get_current_month_str = lambda: "2021-01"
    await data.month_year.set("2020-12")
    await data.monthly_quota.set(10)
    await data.message_count.set(12)
    await asyncio.gather(
        *(cog.on_message(Obj(guild=g, author=author)) for _ in range(5))
    )
    assert await data.history() == [
        dict(month="2020-12", count=12, quota=10, department="test", met=True)
    ]
    assert await data.message_count() == 5


async def test_unmatched_image_invite(make_cog):
    cog = make_cog("serverguard.serverguard")
    msg = Obj(
        guild=guild(),
        author=Obj(bot=False, guild_permissions=discord.Permissions.none()),
        attachments=[Obj(filename="photo.jpg", read=AsyncMock(return_value=b""))],
        content="discord.gg/example",
    )
    cog._hash_image = Mock(return_value=0)
    cog.handle_scam_attempt = AsyncMock()
    await cog.on_message(msg)
    cog.handle_scam_attempt.assert_awaited_once_with(msg, None, True)
    msg.attachments[0].read.assert_not_awaited()


async def test_wordle_dm(make_cog):
    cog = make_cog("wordle.wordle")
    first, second = guild(1), guild(2)
    user = Obj(
        id=42,
        name="Test",
        display_name="Test",
        create_dm=AsyncMock(return_value=Obj(send=AsyncMock())),
    )
    cog.bot.get_user.return_value = user
    cog.bot.guilds = [first, second]
    for g, word in [(first, "METRO"), (second, "TRAIN")]:
        g.get_member.return_value = user
        await cog.config.guild(g).secret_word.set(word)
        await cog.config.guild(g).validate_word.set(False)
    await cog.wordle.callback(
        cog, Obj(guild=second, author=user, interaction=None, send=AsyncMock())
    )
    puzzle = user.create_dm.return_value.send.await_args.kwargs["view"].puzzle
    assert puzzle[0] == second.id
    cog.bot.get_guild.side_effect = {1: first, 2: second}.get
    await cog.process_guess(interaction(None), 42, "TRAIN", puzzle)
    assert (await cog.config.guild(second).games())[puzzle[1]]["42"]["won"]
    assert not await cog.config.guild(first).games()


async def test_board_rename(make_cog):
    from dynaboard.dynaboard import BuilderActionView

    cog = make_cog("dynaboard.dynaboard")
    g = guild()
    boards = {
        "A": {
            "name": "A",
            "title": "one",
            "fields": [],
            "color": 0,
            "embed_description": "",
        },
        "B": {"title": "other"},
    }
    await cog.config.guild(g).boards.set(boards)
    view = BuilderActionView(cog, Obj(guild=g), dict(boards["A"]))
    view.board_data["name"] = "B"
    i = interaction(g)
    await view.save_board.callback(i)
    assert "already in use" in i.response.send_message.await_args.args[0]
    assert await cog.config.guild(g).boards() == boards


async def test_ticket_history_is_scoped(make_cog):
    cog = make_cog("ticketmail.ticketmail")
    g = guild()
    i = interaction(g, allowed=True)
    assert not await cog._check_staff_interaction(i)
    await cog.config.default_guild_id.set(g.id)
    g.get_role.return_value = g.default_role
    assert cog._ticket_overwrites(g, g.id)[g.default_role].view_channel is False
    i.channel = Obj(id=17, send=AsyncMock())
    await cog.config.channel(i.channel).owner_ids.set([42])
    cog.is_department_staff = AsyncMock(return_value=True)
    for channel_id in (17, 18):
        await cog.config.custom("TICKET_MESSAGE", str(channel_id), "1").set(
            {"dms": {"42": [100, channel_id], "43": [101, channel_id]}}
        )
    msg = Obj(
        content="ticket",
        created_at=discord.utils.utcnow(),
        author=Obj(name="User"),
        attachments=[],
    )
    cog._relay_message = Mock(return_value=Obj(fetch=AsyncMock(return_value=msg)))
    await cog.ticket_loadmessages.callback(cog, i)
    cog._relay_message.assert_called_once_with(100, 17)
    i.channel.send.assert_awaited_once()


async def test_concurrent_ticket_open(make_cog):
    cog = make_cog("ticketmail.ticketmail")
    g = guild()
    await cog.config.default_guild_id.set(g.id)
    user = Obj(id=42)
    channel = Obj(id=7, guild=g)

    async def create(*args, **kwargs):
        await asyncio.sleep(0)
        await cog.config.channel(channel).owner_ids.set([42])
        await cog.config.user(user).active_channel_id.set(channel.id)
        cog.bot.get_channel.return_value = channel
        return channel

    cog._create_ticket = AsyncMock(side_effect=create)
    result = await asyncio.gather(
        *(cog._open_ticket(g, [user], "general") for _ in range(3))
    )
    assert result == [channel] * 3
    cog._create_ticket.assert_awaited_once()


async def test_staff_session_checks_server_and_revoked_access(make_cog):
    cog = make_cog("dmutils.dmutils")
    cog.active_conversations[42] = dict(
        guild_id=1, channel_id=10, staff_id=15, message_ids={99}
    )
    user = Obj(id=42, display_name="user", send=AsyncMock())
    await cog.staff_reply.callback(
        cog, Obj(guild=guild(2), send=AsyncMock()), user, message="hello"
    )
    user.send.assert_not_awaited()
    g = guild()
    g.get_channel_or_thread = Mock(return_value=None)
    cog.bot.get_guild.return_value = g
    cog.bot.get_context = AsyncMock(return_value=Obj(valid=False))
    msg = Obj(
        author=user, reference=None, content="private", channel=Obj(send=AsyncMock())
    )
    assert await cog.route_dm(msg)
    assert 42 not in cog.active_conversations
    msg.channel.send.assert_awaited_once()


async def test_swap_rechecks_authority_and_rolls_back(make_cog):
    cog = make_cog("autorole.roleautomation")
    g = guild()
    g.owner_id = 1
    actor = Obj(
        id=2, guild_permissions=discord.Permissions(manage_roles=True), top_role=10
    )
    g.get_member.return_value = actor
    trigger, replacement = [
        Mock(id=i, guild=g, is_assignable=Mock(return_value=True)) for i in [3, 4]
    ]
    for role in (trigger, replacement):
        role.__lt__ = Mock(return_value=True)
    ctx = Obj(author=actor, guild=g, send=AsyncMock())
    await cog._configure(ctx, "trigger_role", trigger)
    await cog._configure(ctx, "replacement_role", replacement)
    denied = discord.Forbidden(Obj(status=403, reason="forbidden"), "denied")
    member = Obj(
        guild=g,
        roles=[trigger],
        add_roles=AsyncMock(),
        remove_roles=AsyncMock(side_effect=[denied, None]),
    )
    replacement.__lt__.return_value = False
    assert not await cog._swap(member, trigger, replacement)
    member.add_roles.assert_not_awaited()
    replacement.__lt__.return_value = True
    with pytest.raises(discord.Forbidden):
        await cog._swap(member, trigger, replacement)
    member.add_roles.assert_awaited_once()
    assert [call.args[0] for call in member.remove_roles.await_args_list] == [
        trigger,
        replacement,
    ]


async def test_eventboard_refuses_changed_origin(make_cog):
    cog = make_cog("eventboard.eventboard")
    with pytest.raises(ValueError, match="approve"):
        await cog._fetch(
            dict(
                api_url="https://other.invalid/api",
                approved_origin="https://events.invalid",
                api_token="secret",
            )
        )


async def test_no_username_fallback_for_payout(make_cog):
    cog = make_cog("prizelogger.prizelogger")
    cog.bot.users = [Obj(name="reused", id=45)]
    cog.update_user_embed = AsyncMock()
    await cog._sync_task(
        dict(id="new", name="reused", status=dict(status="Logged")),
        await cog.config.all(),
    )
    cog.update_user_embed.assert_not_awaited()


@pytest.mark.parametrize(
    "csv", ["Name,Total Score\nfoo,1", "Discord Username\nFoo\nfoo"]
)
async def test_invalid_replacement_keeps_votes(make_cog, csv):
    cog = make_cog("appreader.appreader")
    cog._verify_dept_role = AsyncMock()
    g = guild()
    original = {"team": {"apps": [dict(discord_username="foo", votes=[42])]}}
    await cog.config.guild(g).departments.set(original)
    file = Obj(
        filename="apps.csv", size=len(csv), read=AsyncMock(return_value=csv.encode())
    )
    ctx = Obj(guild=g, message=Obj(attachments=[file]), send=AsyncMock())
    await cog._import(ctx, "team", None)
    assert await cog.config.guild(g).departments() == original


async def test_archive_deletion_purges_only_affected_rows(make_cog):
    cog = make_cog("modmailerviewer.viewer")
    await cog.config.archive_channel.set(20)
    for mid in range(4):
        await cog.store.put(
            20, mid, "archive.zip", "ticket", discord.utils.utcnow().timestamp(), b"zip"
        )
    await cog.on_raw_message_delete(Obj(channel_id=20, message_id=0))
    await cog.on_raw_bulk_message_delete(Obj(channel_id=20, message_ids={1, 2}))
    assert await cog.store.ids(20) == {3}


async def test_event_cleanup_preserves_existing_roles(make_cog):
    cog = make_cog("ltl.ltl")
    g = guild()
    players = [
        Obj(id=i, name=str(i), mention=str(i), remove_roles=AsyncMock()) for i in (1, 2)
    ]
    g.get_member.side_effect = lambda uid: players[uid - 1]
    g.get_role.return_value = Mock()
    vc, log = Obj(members=players[:1]), Obj(send=AsyncMock())
    g.get_channel.return_value = log
    async with cog.config.guild(g).all() as data:
        data.update(
            participant_role_id=5, is_active=True, participants=[1, 2], granted=[2]
        )
    await asyncio.gather(*(cog._reconcile(g, players[1], vc) for _ in range(2)))
    players[0].remove_roles.assert_not_awaited()
    players[1].remove_roles.assert_awaited_once()
    assert (
        sum(c.kwargs["embed"].title == "Winner!" for c in log.send.await_args_list) == 1
    )


async def test_report_resolution_is_single_use(make_cog):
    from reporter.reporter import ResolveView

    cog = make_cog("reporter.reporter")
    g = guild()
    i = interaction(g, allowed=True)
    i.channel_id = 13
    i.message.embeds = [discord.Embed(title="Reported")]
    i.user.display_name, i.user.mention = "Staff", "<@42>"
    i.edit_original_response = AsyncMock()
    user = Obj(send=AsyncMock())
    i.client = Obj(fetch_user=AsyncMock(return_value=user))
    await cog.config.guild(g).report_channel.set(13)
    await cog.config.guild(g).reports.set(
        {"123": dict(source=90, reporter=50, resolved=False)}
    )
    await asyncio.gather(
        *(ResolveView(cog).resolve_button.callback(i) for _ in range(2))
    )
    i.edit_original_response.assert_awaited_once()
    i.client.fetch_user.assert_awaited_once_with(50)
    user.send.assert_awaited_once()


async def test_disabled_guild_bypasses_serverguard(make_cog):
    cog = make_cog("serverguard.serverguard")
    cog.bot.cog_disabled_in_guild.return_value = True
    cog.handle_scam_attempt = AsyncMock()
    await cog.on_message(
        Obj(
            guild=guild(),
            author=Obj(bot=False, guild_permissions=discord.Permissions.none()),
        )
    )
    cog.handle_scam_attempt.assert_not_awaited()


async def test_retry_after_delete_failure_reuses_archive(make_cog):
    cog = make_cog("ticketmail.ticketmail")
    g = guild()
    archive = Obj(send=AsyncMock())
    g.get_channel.return_value = archive
    user = Obj(id=42, name="Participant", send=AsyncMock())
    cog.bot.get_user.side_effect = lambda uid: user if uid == user.id else None

    async def history(**kwargs):
        yield Obj(author=Obj(bot=False), clean_content="test")

    err = discord.Forbidden(Obj(status=403, reason="no permission"), "denied")
    channel = Obj(
        id=11,
        guild=g,
        created_at=discord.utils.utcnow(),
        last_message_id=7,
        history=history,
        delete=AsyncMock(side_effect=[err, None]),
        send=AsyncMock(),
    )
    await cog.config.guild(g).log_channel_id.set(8)
    await cog.config.channel(channel).owner_ids.set([42])
    await cog.config.user(user).active_channel_id.set(11)
    cog._generate_html_transcript = AsyncMock()
    with pytest.raises(discord.Forbidden):
        await cog._execute_close(channel, "done", True, 9)
    assert await cog.config.user(user).active_channel_id() == 11
    user.send.assert_not_awaited()
    assert await cog._execute_close(channel, "done", True, 9)
    archive.send.assert_awaited_once()
    user.send.assert_awaited_once()
    assert await cog.config.user(user).active_channel_id() is None


async def test_private_close_rechecks_staff(make_cog):
    cog = make_cog("ticketmail.ticketmail")
    g = guild()
    channel = Obj(id=11, guild=g, delete=AsyncMock())
    await cog.config.channel(channel).owner_ids.set([43])
    former_staff = Obj(id=42, name="former", display_name="former", send=AsyncMock())
    cog.bot.get_user.return_value = former_staff
    schedule = {"closer_id": 42}
    await cog.config.guild(g).scheduled_closes.set({"11": schedule})
    assert not await cog._execute_close(
        channel, "done", True, 42, private=True, schedule=schedule
    )
    channel.delete.assert_not_awaited()
    former_staff.send.assert_not_awaited()


async def test_ticket_warning_reply_cancels_schedule_but_unrelated_reply_does_not(
    make_cog,
):
    from test_ticket_relay import relay_ticket

    cog, g, channel = await relay_ticket(make_cog)
    user = Obj(id=42, bot=False, send=AsyncMock(return_value=Obj(id=70)))
    await cog._send_ticket_notice(channel, user, discord.Embed(title="Scheduled close"))
    await cog.config.user(user).active_channel_id.set(channel.id)
    scheduled = cog.config.guild(g).scheduled_closes
    await scheduled.set({str(channel.id): dict(time=100)})
    cog._relay_user_message = AsyncMock()
    msg = Obj(
        author=user,
        reference=Obj(message_id=69, channel_id=8),
        guild=None,
        content="help",
        mentions=[],
        channel=Obj(id=8, send=AsyncMock()),
    )
    await cog.on_message(msg)
    assert await scheduled()
    cog._relay_user_message.assert_not_awaited()
    msg.reference.message_id = 70
    await cog.on_message(msg)
    assert not await scheduled()
    cog._relay_user_message.assert_awaited_once()


async def test_eventboard_forbidden_does_not_repost(make_cog):
    cog = make_cog("eventboard.eventboard")
    g = guild()
    forbidden = discord.Forbidden(Obj(status=403, reason="forbidden"), "denied")
    channel = Obj(
        permissions_for=lambda m: discord.Permissions.all(),
        send=AsyncMock(),
        fetch_message=AsyncMock(side_effect=forbidden),
    )
    g.get_channel.return_value = channel
    cog._fetch = AsyncMock(return_value={"sessions": []})
    await cog.config.guild(g).set(
        dict(channel_id=5, message_id=15, api_url="https://events.invalid")
    )
    success, _ = await cog._run_board_update(g)
    assert not success
    channel.fetch_message.assert_awaited_once_with(15)
    channel.send.assert_not_awaited()


async def test_audit_alerts_only_high_or_unknown_ranks(make_cog):
    cog = make_cog("rblxaudit.audit_logger")
    try:
        cog.group_roles[1] = {4: 5, 5: 100}
        channel = Obj(send=AsyncMock())
        for role in (4, 5, 6):
            log = dict(actionType="ChangeRank", description=dict(NewRoleSetId=role))
            await cog.process_roblox_log(channel, log, 1, 100)
        assert channel.send.await_count == 2
        assert (
            "Rank 100"
            in channel.send.await_args_list[0].kwargs["embed"].fields[1].value
        )
    finally:
        await cog.session.close()


@pytest.mark.parametrize("session", ["absent", "expired", "active"])
async def test_stop_routes_once_with_both_cogs(make_cog, session):
    from test_ticket_relay import relay_ticket

    ticket, g, channel = await relay_ticket(make_cog)
    staff = make_cog("dmutils.dmutils")
    staff.bot = ticket.bot
    ticket.bot.get_cog.side_effect = {"DMUtils": staff, "Modmail": ticket}.get
    user = Obj(id=42, bot=False)
    ctx = Obj(valid=False, author=user, send=AsyncMock())
    ticket.bot.get_context.return_value = ctx
    await ticket.config.user(user).active_channel_id.set(channel.id)
    ticket._relay_user_message = AsyncMock()
    if session != "absent":
        staff.active_conversations[42] = dict(
            staff_id=56,
            conversation_id="M1",
            expires=0 if session == "expired" else float("inf"),
        )
    msg = Obj(
        author=user,
        guild=None,
        content=" Stop ",
        mentions=[],
        channel=Obj(id=8, send=AsyncMock()),
    )
    await staff.on_message(msg)
    await ticket.on_message(msg)
    assert 42 not in staff.active_conversations
    if session == "active":
        ticket._relay_user_message.assert_not_awaited()
        ctx.send.assert_awaited_once()
    else:
        ticket._relay_user_message.assert_awaited_once()
        assert ticket._relay_user_message.await_args.args[:2] == (channel, msg)
        ctx.send.assert_not_awaited()


@pytest.mark.parametrize("unavailable", ["unset", "missing", "forbidden"])
async def test_wordle_queues_until_results_can_be_published(make_cog, unavailable):
    cog = make_cog("wordle.wordle")
    g = guild()
    cog.bot.guilds = [g]
    cog.get_today_string = lambda: "2026-01-03"
    group = cog.config.guild(g)
    day = {"42": dict(guesses=["TRAIN"], won=True, start_time=20, finish_time=40)}
    await group.games.set({"2026-01-02": day, "2026-01-03": {}})
    g.get_member.return_value = Obj(display_name="Player")
    channel = Obj(id=7, send=AsyncMock())
    if unavailable != "unset":
        await group.results_channel_id.set(channel.id)
    if unavailable == "forbidden":
        g.get_channel.return_value = channel
        channel.send.side_effect = discord.Forbidden(
            Obj(status=403, reason="forbidden"), "denied"
        )
    await cog.daily_check()
    assert (await group.games())["2026-01-02"] == day
    channel.send.reset_mock(side_effect=True)
    g.get_channel.return_value = channel
    await group.results_channel_id.set(channel.id)
    await cog.daily_check()
    await cog.daily_check()
    channel.send.assert_awaited_once()
    assert "Player" in channel.send.await_args.kwargs["embed"].description
    assert await group.games() == {"2026-01-03": {}}


async def test_wordle_retry_skips_already_posted_pages(make_cog):
    cog = make_cog("wordle.wordle")
    g = guild()
    cog.bot.guilds = [g]
    cog.get_today_string = lambda: "2026-01-03"
    group = cog.config.guild(g)
    day = {
        "42": dict(guesses=["TRAIN"], won=True, start_time=20, finish_time=40),
        "43": dict(guesses=["CRANE"], won=False, completed=False, results=["⬜" * 5]),
    }
    await group.games.set({"2026-01-02": day})
    await group.results_channel_id.set(7)
    g.get_member.side_effect = lambda uid: Obj(display_name=str(uid))
    channel = Obj(id=7, send=AsyncMock(side_effect=[None, TimeoutError(), None]))
    g.get_channel.return_value = channel
    await cog.daily_check()
    assert await group.games()
    await cog.daily_check()
    assert not await group.games()
    assert not await group.result_pages()
    assert [
        call.kwargs["embed"].title.split()[2] for call in channel.send.await_args_list
    ] == ["Leaderboard", "Unfinished", "Unfinished"]


async def test_wordle_retention_boundary(make_cog, caplog):
    cog = make_cog("wordle.wordle")
    g = guild()
    cog.bot.guilds = [g]
    cog.get_today_string = lambda: "2026-01-08"
    games = cog.config.guild(g).games
    await games.set({"2025-12-31": {}, "2026-01-01": {}, "2026-01-08": {}})
    await cog.daily_check()
    assert set(await games()) == {"2026-01-01", "2026-01-08"}
    assert "2025-12-31" in caplog.text


async def test_audit_initial_limit_counts_entries_then_polls_all_new_pages(make_cog):
    from unittest.mock import MagicMock

    cog = make_cog("rblxaudit.audit_logger")
    await cog.session.close()
    g = guild()
    cog.bot.guilds = [g]
    cog.bot.wait_until_ready = AsyncMock()
    g.get_channel.return_value = Obj(id=19)
    group = cog.config.guild(g)
    await group.set(dict(group_id=9, log_channel_id=19, api_key="mock"))
    cog.group_roles[9] = {}
    cog.role_refresh[9] = float("inf")
    cog.process_roblox_log = AsyncMock()

    def page(newest, oldest, cursor):
        items = [
            dict(created=f"2026-01-01T00:{i // 60:02}:{i % 60:02}Z", number=i)
            for i in range(newest, oldest - 1, -1)
        ]
        response = Obj(
            raise_for_status=Mock(),
            json=AsyncMock(return_value=dict(data=items, nextPageCursor=cursor)),
        )
        request = MagicMock()
        request.__aenter__.return_value = response
        return request

    cog.session = Mock()
    cog.session.get.side_effect = [
        page(120, 71, "a"),
        page(70, 1, "b"),
        page(231, 132, "c"),
        page(131, 111, "d"),
    ]
    await cog.log_loop()
    assert [
        call.args[1]["number"] for call in cog.process_roblox_log.await_args_list
    ] == list(range(21, 121))
    cog.process_roblox_log.reset_mock()
    await cog.log_loop()
    assert [
        call.args[1]["number"] for call in cog.process_roblox_log.await_args_list
    ] == list(range(121, 232))
    assert [
        call.kwargs["params"].get("cursor") for call in cog.session.get.call_args_list
    ] == [None, "a", None, "c"]
