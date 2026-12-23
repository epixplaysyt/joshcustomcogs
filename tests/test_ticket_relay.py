from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from test_regressions import guild, interaction, make_cog


async def relay_ticket(make_cog):
    cog = make_cog("ticketmail.ticketmail")
    g = guild()
    await cog.config.default_guild_id.set(g.id)
    channel = Obj(
        id=10, guild=g, name="ticket", created_at=discord.utils.utcnow(),
        permissions_for=lambda member: discord.Permissions.all(),
        send=AsyncMock(return_value=Obj(id=101)),
    )
    cog.bot.get_channel.side_effect = lambda channel_id: channel if channel_id == channel.id else None
    cog.bot.get_context = AsyncMock(return_value=Obj(valid=False))
    await cog.config.channel(channel).owner_ids.set([42, 43])
    return cog, g, channel


def payload(channel_id, message_id, user_id=42, guild_id=None):
    return Obj(
        guild_id=guild_id, channel_id=channel_id, message_id=message_id,
        user_id=user_id, member=None, emoji=discord.PartialEmoji(name="👍"),
    )


@pytest.mark.asyncio
async def test_deleted_user_dm_marks_staff_copy_without_erasing_content(make_cog):
    cog, _, channel = await relay_ticket(make_cog)
    user = Obj(id=42, name="Member", display_avatar=Obj(url="https://example.com/avatar.png"))
    dm = Obj(id=30)
    message = Obj(id=100, channel=dm, author=user, content="Text before deletion", attachments=[], reference=None)
    await cog._relay_user_message(channel, message, "User", discord.utils.utcnow())
    original = channel.send.call_args.kwargs["embed"]
    relay = Obj(author=cog.bot.user, embeds=[original], edit=AsyncMock())
    channel.get_partial_message = Mock(return_value=Obj(fetch=AsyncMock(return_value=relay)))
    await cog.on_raw_message_delete(payload(30, 100))
    marked = relay.edit.call_args.kwargs["embeds"][0]
    assert marked.title == "Message deleted by sender"
    assert marked.description == "Text before deletion"
    assert "attachments" not in relay.edit.call_args.kwargs


@pytest.mark.asyncio
async def test_staff_deletion_removes_only_delivered_bot_dms(make_cog):
    cog, g, channel = await relay_ticket(make_cog)
    await cog._save_relay(channel.id, 101, {"42": [30, 100], "43": [31, 102]})
    await cog._save_relay(channel.id, 103, {"42": [30, 104]}, sender_id=42)
    messages = {key: Obj(delete=AsyncMock()) for key in [(30, 100), (31, 102), (30, 104)]}
    cog._relay_message = Mock(side_effect=lambda *key: messages[key])
    await cog.on_raw_bulk_message_delete(Obj(guild_id=g.id, channel_id=channel.id, message_ids={101, 103}))
    messages[30, 100].delete.assert_awaited_once()
    messages[31, 102].delete.assert_awaited_once()
    messages[30, 104].delete.assert_not_awaited()
    assert await cog._dm_link(30, 100).all() == {}


@pytest.mark.asyncio
async def test_reaction_add_and_remove_use_paired_message_and_count_staff(make_cog):
    cog, g, channel = await relay_ticket(make_cog)
    await cog._save_relay(channel.id, 101, {"42": [30, 100]})
    g.get_member.side_effect = lambda uid: Obj(id=uid, bot=False)
    cog.can_reply_to_ticket = AsyncMock(return_value=True)
    staff_msg = Obj(add_reaction=AsyncMock(), remove_reaction=AsyncMock())
    dm_msg = Obj(add_reaction=AsyncMock(), remove_reaction=AsyncMock())
    cog._relay_message = Mock(side_effect=lambda cid, mid: {(10, 101): staff_msg, (30, 100): dm_msg}[cid, mid])
    p = payload(30, 100)
    await cog.on_raw_reaction_add(p)
    await cog.on_raw_reaction_remove(p)
    staff_msg.add_reaction.assert_awaited_once_with(p.emoji)
    staff_msg.remove_reaction.assert_awaited_once_with(p.emoji, cog.bot.user)
    first = payload(10, 101, 56, g.id)
    second = payload(10, 101, 57, g.id)
    await cog.on_raw_reaction_add(first)
    await cog.on_raw_reaction_add(second)
    dm_msg.add_reaction.assert_awaited_once_with(first.emoji)
    await cog.on_raw_reaction_remove(first)
    dm_msg.remove_reaction.assert_not_awaited()
    await cog.on_raw_reaction_remove(second)
    dm_msg.remove_reaction.assert_awaited_once_with(second.emoji, cog.bot.user)
    channel.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_native_staff_reply_uses_correct_dm_reference_and_recipient(make_cog):
    cog, g, channel = await relay_ticket(make_cog)
    await cog._save_relay(channel.id, 505, {"42": [30, 500]}, sender_id=42)
    member = Obj(id=56, bot=False, display_name="Staff", display_avatar=Obj(url="https://example.com/avatar.png"), top_role=Obj(name="Staff"))
    g.get_member.return_value = member
    cog.can_reply_to_ticket = AsyncMock(return_value=True)
    original = Obj(content="Private question", embeds=[], author=Obj(display_name="Member"))
    channel.fetch_message = AsyncMock(return_value=original)
    cog._relay_message = Mock(return_value=Obj(fetch=AsyncMock(return_value=original)))
    first = Obj(name="Member", send=AsyncMock(return_value=Obj(id=501, channel=Obj(id=30))))
    second = Obj(name="Other", send=AsyncMock())
    cog.bot.get_user.side_effect = {42: first, 43: second}.get
    message = Obj(
        channel=channel, guild=g, author=member, content="Here's an answer", attachments=[],
        reference=discord.MessageReference(channel_id=10, message_id=505), delete=AsyncMock(),
    )
    await cog.on_message(message)
    assert first.send.call_args.kwargs["reference"].message_id == 500
    assert first.send.call_args.kwargs["embed"].fields[0].value == "Private question"
    assert channel.send.call_args.kwargs["reference"].message_id == 505
    second.send.assert_not_awaited()
    assert (await cog._staff_link(10, 101).all())["dms"] == {"42": [30, 501]}


@pytest.mark.asyncio
async def test_native_dm_reply_references_staff_copy(make_cog):
    cog, _, channel = await relay_ticket(make_cog)
    await cog._save_relay(channel.id, 505, {"42": [30, 500]})
    user = Obj(id=42, name="Member", display_avatar=Obj(url="https://example.com/avatar.png"))
    original = Obj(content="", embeds=[discord.Embed(description="Previous answer")], author=Obj(display_name="Bot"))
    dm = Obj(id=30, fetch_message=AsyncMock(return_value=original))
    message = Obj(
        id=501, channel=dm, author=user, content="Thanks", attachments=[],
        reference=discord.MessageReference(channel_id=30, message_id=500),
    )
    await cog._relay_user_message(channel, message, "User", discord.utils.utcnow())
    kwargs = channel.send.call_args.kwargs
    assert kwargs["reference"].message_id == 505
    assert kwargs["embed"].fields[0].value == "Previous answer"


@pytest.mark.asyncio
async def test_text_only_archive_keeps_deleted_message_and_skips_file_download(make_cog, monkeypatch):
    cog, g, channel = await relay_ticket(make_cog)
    archive = Obj(send=AsyncMock())
    g.get_channel.return_value = archive
    await cog.config.guild(g).log_channel_id.set(50)
    channel.delete = AsyncMock()
    content = discord.Embed(title="Message deleted by sender", description="Original message remains")
    attachment = Obj(filename="large-image.png", read=AsyncMock())
    author = Obj(id=cog.bot.user.id, name="Bot", bot=True)
    async def history(**kwargs):
        yield Obj(
            id=99, channel=channel, author=author, embeds=[content], attachments=[attachment],
            created_at=discord.utils.utcnow(), clean_content="",
        )
        yield Obj(
            id=100, channel=channel, author=author, embeds=[], attachments=[],
            created_at=discord.utils.utcnow(), clean_content="Staff answer",
            reference=discord.MessageReference(channel_id=channel.id, message_id=99),
        )
    channel.history = history
    await cog._save_relay(channel.id, 99, {"42": [30, 500]}, sender_id=42)
    avatars = AsyncMock()
    monkeypatch.setattr("ticketmail.transcripts.fetch_avatars", avatars)
    i = interaction(g, allowed=True)
    i.channel = channel
    i.edit_original_response = AsyncMock()
    await cog.ticket_close.callback(cog, i, text_only=True, silent=True)
    html = archive.send.call_args.kwargs["file"].fp.getvalue().decode()
    assert "Message deleted by sender" in html and "Original message remains" in html
    assert 'href="#message-99"' in html
    assert "Attachment omitted: large-image.png" in html
    attachment.read.assert_not_awaited()
    avatars.assert_not_awaited()
    channel.delete.assert_awaited_once()
    assert await cog._dm_link(30, 500).all() == {}


@pytest.mark.asyncio
async def test_clearing_a_staff_reaction_removes_only_that_emoji_from_dm(make_cog):
    cog, g, channel = await relay_ticket(make_cog)
    await cog._save_relay(channel.id, 101, {"42": [30, 100]})
    g.get_member.return_value = Obj(id=56, bot=False)
    cog.can_reply_to_ticket = AsyncMock(return_value=True)
    dm_msg = Obj(add_reaction=AsyncMock(), remove_reaction=AsyncMock())
    cog._relay_message = Mock(return_value=dm_msg)
    first = payload(10, 101, 56, g.id)
    second = payload(10, 101, 56, g.id)
    second.emoji = discord.PartialEmoji(name="🎉")
    await cog.on_raw_reaction_add(first)
    await cog.on_raw_reaction_add(second)
    await cog.on_raw_reaction_clear_emoji(first)
    dm_msg.remove_reaction.assert_awaited_once_with(first.emoji, cog.bot.user)
    await cog.on_raw_reaction_clear(second)
    assert dm_msg.remove_reaction.call_args.args == (second.emoji, cog.bot.user)


@pytest.mark.asyncio
async def test_relay_links_follow_ticket_to_new_staff_channel(make_cog):
    cog, _, channel = await relay_ticket(make_cog)
    await cog._save_relay(channel.id, 101, {"42": [30, 100]}, sender_id=42)
    await cog._move_ticket_relays(10, 11, {101: 201})
    await cog._clear_ticket_relays(10)
    assert await cog._staff_link(10, 101).all() == {}
    assert await cog._dm_link(30, 100).all() == {"channel_id": 11, "message_id": 201}
    assert (await cog._staff_link(11, 201).all())["sender_id"] == 42
