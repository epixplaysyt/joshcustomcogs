import io
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest
from PIL import Image

from test_regressions import make_cog, guild
from AdvancedMod.evidence import prepare_proof_delivery, add_proof_field, MAX_IMAGE


@pytest.mark.asyncio
@pytest.mark.parametrize('path,label', [('1/2/3', 'Message'), ('1/2', 'Channel')])
async def test_discord_links_have_channel_and_server_context(path, label):
    url = f'https://discord.com/channels/{path}'
    display, file = await prepare_proof_delivery(url)
    assert f'[{label}]({url})' in display and '<#2>' in display and 'server `1`' in display
    assert file is None


@pytest.mark.asyncio
async def test_external_image_link_is_not_embedded_or_fetched(monkeypatch):
    session = Mock(side_effect=AssertionError('Unexpected network access'))
    monkeypatch.setattr('AdvancedMod.evidence.aiohttp.ClientSession', session)
    url = 'https://example.com/image.PNG?signature=abc'
    display, file = await prepare_proof_delivery(url)
    embed = discord.Embed()
    add_proof_field(embed, display, file)
    assert embed.image.url is None
    assert embed.fields[0].value == f"<{url}>"
    session.assert_not_called()
    display, file = await prepare_proof_delivery('https://discord.com.attacker.example/channels/1/2/3')
    assert '<#2>' not in display


@pytest.mark.asyncio
async def test_discord_image_is_uploaded_outside_embed_with_signed_url(monkeypatch):
    data = io.BytesIO()
    Image.new('RGB', (2, 2), 'red').save(data, format='PNG')
    class Content:
        async def iter_chunked(self, size):
            yield data.getvalue()
    class Response:
        status = 200
        content_length = len(data.getvalue())
        content = Content()
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
    class Session:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        def get(self, url, **kwargs):
            assert kwargs['allow_redirects'] is False
            return Response()
    monkeypatch.setattr('AdvancedMod.evidence.aiohttp.ClientSession', Session)
    for name in ['photo.png?ex=abc&hm=def', 'no-extension?ex=abc']:
        proof = 'https://cdn.discordapp.com/attachments/1/2/' + name
        display, file = await prepare_proof_delivery(proof)
        assert file.filename == 'evidence.png'
        embed = discord.Embed()
        add_proof_field(embed, display, file)
        assert embed.image.url is None
        assert not embed.fields
        file.close()
    Response.content_length = MAX_IMAGE + 1
    _, file = await prepare_proof_delivery(proof)
    assert file is None


def evidence_context(g):
    return SimpleNamespace(guild=g, author=SimpleNamespace(id=42, mention='<@42>'), message=SimpleNamespace(attachments=[]), send=AsyncMock(), defer=AsyncMock())


@pytest.mark.asyncio
async def test_add_evidence_denies_non_staff_before_fetching(make_cog, monkeypatch):
    cog = make_cog('AdvancedMod.advmod')
    cog._has_level = AsyncMock(return_value=False)
    get_case = AsyncMock()
    monkeypatch.setattr('AdvancedMod.advmod.modlog.get_case', get_case)
    ctx = evidence_context(guild())
    await cog.add_evidence.callback(cog, ctx, '1', 'https://example.com/proof')
    get_case.assert_not_awaited()
    assert 'Only Class I' in ctx.send.call_args.args[0]


@pytest.mark.asyncio
async def test_evidence_appends_to_case_and_replies_without_editing_original(make_cog, monkeypatch):
    cog = make_cog('AdvancedMod.advmod')
    cog._has_level = AsyncMock(return_value=True)
    g = guild()
    ctx = evidence_context(g)
    channel = SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(jump_url='https://discord.com/channels/1/10/2')), permissions_for=lambda user: discord.Permissions(view_channel=True))
    message = SimpleNamespace(id=1, channel=channel, jump_url='https://discord.com/channels/1/10/1', edit=AsyncMock())
    case = SimpleNamespace(case_number=1, reason='Original reason', message=message, edit=AsyncMock())
    monkeypatch.setattr('AdvancedMod.advmod.modlog.get_case', AsyncMock(return_value=case))
    await cog.add_evidence.callback(cog, ctx, '1', 'https://example.com/proof')
    message.edit.assert_not_awaited()
    assert channel.send.call_args.kwargs['reference'] is message
    assert channel.send.call_args.kwargs['allowed_mentions'].everyone is False
    edit = case.edit.call_args.args[0]
    assert edit['reason'].startswith('Original reason\nAdditional evidence')
    assert 'https://example.com/proof' in edit['reason']
    assert edit['amended_by'] is ctx.author


@pytest.mark.asyncio
async def test_evidence_rejects_log_link_from_another_server(make_cog):
    cog = make_cog('AdvancedMod.advmod')
    cog._has_level = AsyncMock(return_value=True)
    g = guild()
    await cog.config.guild(g).mod_channel.set(10)
    ctx = evidence_context(g)
    await cog.add_evidence.callback(cog, ctx, 'https://discord.com/channels/99/10/123456789012345678', 'https://example.com/proof')
    g.get_channel.assert_not_called()
    assert 'not found' in ctx.send.call_args.args[0]


@pytest.mark.asyncio
async def test_nonimage_attachment_is_preserved_as_file(make_cog, monkeypatch):
    cog = make_cog('AdvancedMod.advmod')
    cog._has_level = AsyncMock(return_value=True)
    g = guild()
    g.filesize_limit = 10 * 1024 * 1024
    ctx = evidence_context(g)
    channel = SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(jump_url='evidence')), permissions_for=lambda user: discord.Permissions(view_channel=True))
    case = SimpleNamespace(case_number=1, reason='Original', message=SimpleNamespace(channel=channel, jump_url='original'), edit=AsyncMock())
    monkeypatch.setattr('AdvancedMod.advmod.modlog.get_case', AsyncMock(return_value=case))
    monkeypatch.setattr('AdvancedMod.advmod.prepare_proof_delivery', AsyncMock(return_value=('<https://example.com/report.pdf>', None)))
    file = discord.File(io.BytesIO(b'report'), filename='report.pdf')
    attachment = SimpleNamespace(url='https://example.com/report.pdf', size=6, to_file=AsyncMock(return_value=file))
    ctx.message.attachments = [attachment]
    await cog.add_evidence.callback(cog, ctx, '1')
    assert channel.send.call_args.kwargs['file'] is file
    assert not channel.send.call_args.kwargs['embed'].image.url
    file.close()


@pytest.mark.asyncio
async def test_new_case_number_maps_to_log_and_sets_footer(make_cog, monkeypatch):
    cog = make_cog('AdvancedMod.advmod')
    g = guild()
    log = SimpleNamespace(id=987, jump_url='https://discord.com/channels/1/10/987', edit=AsyncMock())
    channel = SimpleNamespace(send=AsyncMock(return_value=log))
    g.get_channel.return_value = channel
    await cog.config.guild(g).mod_channel.set(10)
    monkeypatch.setattr('AdvancedMod.advmod.modlog.create_case', AsyncMock(return_value=SimpleNamespace(case_number=12)))
    user = SimpleNamespace(id=42, mention='<@42>')
    await cog.log_immediate_action(g, 'Warn', user, user, 'Reason', 'None Provided')
    assert await cog.config.guild(g).case_logs() == {'12': {'channel': 10, 'message': 987}}
    assert log.edit.call_args.kwargs['embed'].footer.text == 'Case #12'


@pytest.mark.parametrize('scheme', ['javascript', 'data', 'file', 'ftp'])
def test_non_web_schemes_are_not_formatted_as_trusted_discord_links(scheme):
    from AdvancedMod.evidence import format_proof_link
    result = format_proof_link(f'{scheme}://discord.com/channels/1/2/3')
    assert '[Message]' not in result and '<#2>' not in result


def test_discord_links_are_normalized():
    from AdvancedMod.evidence import format_proof_link
    result = format_proof_link('http://ptb.discord.com/channels/1/2/3?tracking=abc')
    assert '[Message](https://discord.com/channels/1/2/3)' in result
    assert 'tracking' not in result


@pytest.mark.asyncio
@pytest.mark.parametrize('case', [None, SimpleNamespace(message=None)])
async def test_missing_case_or_log_has_a_friendly_error(make_cog, monkeypatch, case):
    cog = make_cog('AdvancedMod.advmod')
    cog._has_level = AsyncMock(return_value=True)
    ctx = evidence_context(guild())
    monkeypatch.setattr('AdvancedMod.advmod.modlog.get_case', AsyncMock(return_value=case))
    await cog.add_evidence.callback(cog, ctx, '999', 'https://example.com/proof')
    assert any(text in ctx.send.call_args.args[0] for text in ['not found', 'no available log'])


@pytest.mark.asyncio
@pytest.mark.parametrize('origin', ['ftp://discord.com', 'javascript://discord.com', 'https://discord.com:8443', 'https://discord.com:notaport', 'http://discord.com:443', 'https://user:pass@discord.com'])
async def test_log_references_reject_untrusted_schemes_ports_and_credentials(make_cog, origin):
    cog = make_cog('AdvancedMod.advmod')
    cog._has_level = AsyncMock(return_value=True)
    g = guild()
    await cog.config.guild(g).mod_channel.set(10)
    ctx = evidence_context(g)
    await cog.add_evidence.callback(cog, ctx, origin + '/channels/1/10/123456789012345678', 'https://example.com/proof')
    g.get_channel.assert_not_called()
    assert 'not found' in ctx.send.call_args.args[0]


@pytest.mark.parametrize('origin', ['https://discord.com:80', 'http://discord.com:443', 'https://discord.com:8080', 'https://discord.com:0', 'https://discord.com:65536', 'https://discord.com:invalid'])
@pytest.mark.parametrize('path', ['1/2', '1/2/3'])
def test_unexpected_ports_never_get_trusted_discord_formatting(origin, path):
    from AdvancedMod.evidence import format_proof_link, discord_link_path
    proof = f'{origin}/channels/{path}'
    assert discord_link_path(proof) is None
    formatted = format_proof_link(proof)
    assert '[Message]' not in formatted and '[Channel]' not in formatted and '<#2>' not in formatted
    assert origin in formatted


@pytest.mark.parametrize('origin', ['http://discord.com', 'http://discord.com:80', 'https://discord.com', 'https://discord.com:443'])
def test_expected_ports_are_trusted_consistently(origin):
    from AdvancedMod.evidence import format_proof_link, discord_link_path
    proof = origin + '/channels/1/2/3'
    assert discord_link_path(proof) == ['channels', '1', '2', '3']
    assert '[Message](https://discord.com/channels/1/2/3)' in format_proof_link(proof)


@pytest.mark.asyncio
@pytest.mark.parametrize("local_available", [True, False])
async def test_action_log_forwards_image_and_short_duration(make_cog, monkeypatch, local_available):
    cog = make_cog("AdvancedMod.advmod")
    source = guild()
    uploaded = b"image data"

    async def send(**kwargs):
        assert kwargs["file"].fp.read() == uploaded
        kwargs["file"].close()
        return SimpleNamespace(
            id=987, jump_url="https://discord.com/channels/1/10/987", edit=AsyncMock()
        )

    local = SimpleNamespace(send=AsyncMock(side_effect=send))
    source.get_channel.return_value = local if local_available else None
    destination = Mock(spec=discord.TextChannel)
    destination.id = 20
    destination.guild = guild(2)
    destination.send = AsyncMock(side_effect=send)
    cog.bot.get_channel.return_value = destination
    await cog.config.guild(source).mod_channel.set(10)
    await cog.config.guild(source).forward_log_channel.set(20)
    monkeypatch.setattr(
        "AdvancedMod.advmod.prepare_proof_delivery",
        AsyncMock(return_value=("image link", discord.File(io.BytesIO(uploaded), filename="proof.png"))),
    )
    create_case = AsyncMock(return_value=SimpleNamespace(case_number=7))
    monkeypatch.setattr("AdvancedMod.advmod.modlog.create_case", create_case)
    member = SimpleNamespace(id=42, mention="<@42>")

    await cog.log_immediate_action(
        source, "Tempban", member, member, "Reason", "image link", duration_seconds=604800
    )

    assert local.send.await_count == int(local_available)
    destination.send.assert_awaited_once()
    sent = destination.send.call_args.kwargs
    assert sent["embed"].image.url is None
    fields = {field.name: field.value for field in sent["embed"].fields}
    assert fields["Duration"] == "1 week"
    assert fields["Source server"] == "Test (`1`)"
    assert "Proof / Evidence" not in fields
    assert sent["embed"].footer.text == "Case #7"
    assert sent["allowed_mentions"].everyone is False
    assert create_case.call_args.kwargs["guild"] is source
    assert sent["embed"].description == "**Reason**\nReason"
    assert "Reason" not in fields
    if local_available:
        stored = await cog.log_record(source.id, 987).all()
        local_embed = local.send.call_args.kwargs["embed"]
        assert [field.value for field in local_embed.fields if field.name == "Reason"] == ["Reason"]
        assert all(field["name"] not in {"Reason", "Source server"} for field in stored["embed"]["fields"])


@pytest.mark.asyncio
async def test_forward_failure_preserves_local_log_and_case(make_cog, monkeypatch):
    cog = make_cog("AdvancedMod.advmod")
    source = guild()
    local_message = SimpleNamespace(id=987, jump_url='https://discord.com/channels/1/10/987', edit=AsyncMock())
    local = SimpleNamespace(send=AsyncMock(return_value=local_message))
    source.get_channel.return_value = local
    destination = Mock(spec=discord.TextChannel)
    destination.id = 20
    destination.guild = guild(2)
    destination.send = AsyncMock(side_effect=discord.Forbidden(Mock(status=403), "Forbidden"))
    cog.bot.get_channel.return_value = destination
    await cog.config.guild(source).mod_channel.set(10)
    await cog.config.guild(source).forward_log_channel.set(20)
    monkeypatch.setattr("AdvancedMod.advmod.modlog.create_case", AsyncMock(return_value=SimpleNamespace(case_number=7)))
    member = SimpleNamespace(id=42, mention="<@42>")

    await cog.log_immediate_action(source, "Timeout", member, member, "Reason", "None Provided", duration_minutes=90)

    local.send.assert_awaited_once()
    embed = local_message.edit.call_args.kwargs["embed"]
    assert next(field.value for field in embed.fields if field.name == "Duration") == "1 hour, 30 minutes"
    assert (await cog.config.guild(source).case_logs())["7"]["message"] == 987


@pytest.mark.asyncio
async def test_forward_configuration_requires_cross_server_channel_and_bot_permissions(make_cog):
    cog = make_cog("AdvancedMod.advmod")
    source = guild()
    ctx = evidence_context(source)
    destination = Mock(spec=discord.TextChannel)
    destination.id = 20
    destination.name = "mod-logs"
    destination.guild = source
    destination.permissions_for.return_value = discord.Permissions.none()
    cog.bot.get_channel.return_value = destination

    await cog.set_log_forwarding.callback(cog, ctx, "20")
    assert await cog.config.guild(source).forward_log_channel() is None
    destination.guild = guild(2)
    await cog.set_log_forwarding.callback(cog, ctx, "20")
    assert await cog.config.guild(source).forward_log_channel() is None
    destination.permissions_for.return_value = discord.Permissions(
        view_channel=True, send_messages=True, embed_links=True, attach_files=True
    )
    await cog.set_log_forwarding.callback(cog, ctx, "20")
    assert await cog.config.guild(source).forward_log_channel() == 20
    await cog.set_log_forwarding.callback(cog, ctx, "0")
    assert await cog.config.guild(source).forward_log_channel() is None


@pytest.mark.asyncio
async def test_log_buttons_check_staff_and_page_saved_details(make_cog):
    from AdvancedMod.log_views import LogView, render_log
    cog = make_cog("AdvancedMod.advmod")
    source = guild()
    template = discord.Embed(title="Mod Action")
    template.add_field(name="Reason", value="Stale reason")
    template.add_field(name="Reason", value="Duplicate reason")
    template.add_field(name="Edited by", value="Previous moderator")
    template.add_field(name="Proof / Evidence", value="Saved evidence")
    record = {
        "channel_id": 10,
        "embed": template.to_dict(),
        "details": "a" * 1000 + "next page",
        "revision": 2,
        "editor": "Current moderator",
    }
    await cog.log_record(source.id, 987).set(record)
    message = SimpleNamespace(
        id=987, channel=SimpleNamespace(id=10), author=cog.bot.user, embeds=[render_log(record)]
    )
    user = SimpleNamespace(id=4, display_name="Moderator")
    interaction = SimpleNamespace(
        guild=source, channel_id=10, permissions=discord.Permissions(view_channel=True),
        user=user, message=message,
        response=SimpleNamespace(send_message=AsyncMock(), edit_message=AsyncMock()),
    )
    cog._has_level_member = AsyncMock(return_value=False)
    view = LogView(cog)
    await view.next.callback(interaction)
    interaction.response.edit_message.assert_not_awaited()
    cog._has_level_member.return_value = True
    await view.next.callback(interaction)
    paged = interaction.response.edit_message.call_args.kwargs["embed"]
    assert [(field.name, field.value) for field in paged.fields] == [
        ("Proof / Evidence", "Saved evidence"),
        ("Reason (Edit #2)", "next page"),
        ("Edited by", "Current moderator"),
    ]
    assert paged.footer.text == "Page 2/2"
    assert view.is_persistent()


@pytest.mark.asyncio
async def test_log_edits_are_attributed_and_mirrored_without_replacing_attachments(make_cog):
    cog = make_cog("AdvancedMod.advmod")
    source = guild()
    record = {
        "channel_id": 10,
        "embed": discord.Embed(title="Mod Action").to_dict(),
        "details": "Original details",
        "forward_channel": 20,
        "forward_message": 999,
    }
    await cog.log_record(source.id, 987).set(record)
    message = SimpleNamespace(id=987, edit=AsyncMock())
    forwarded = SimpleNamespace(edit=AsyncMock())
    destination = Mock(spec=discord.TextChannel)
    destination.id = 20
    destination.guild = guild(2)
    destination.get_partial_message.return_value = forwarded
    cog.bot.get_channel.return_value = destination
    await cog.config.guild(source).forward_log_channel.set(20)
    interaction = SimpleNamespace(
        guild=source, user=SimpleNamespace(display_name="Moderator", id=4),
        followup=SimpleNamespace(send=AsyncMock()),
    )
    await cog.edit_log_details(interaction, message, 0, "Original details")
    interaction.followup.send.assert_awaited_once_with("No changes were made.", ephemeral=True)
    assert await cog.log_record(source.id, 987).all() == record
    message.edit.assert_not_awaited()
    forwarded.edit.assert_not_awaited()

    await cog.edit_log_details(interaction, message, 0, "Updated " * 200)
    await cog.edit_log_details(interaction, message, 0, "Stale edit")
    await cog.edit_log_details(interaction, message, 1, ("Updated " * 200).strip())
    saved = await cog.log_record(source.id, 987).all()
    assert saved["revision"] == 1 and saved["details"].startswith("Updated ")
    message.edit.assert_awaited_once()
    forwarded.edit.assert_awaited_once()
    for edited in (message, forwarded):
        kwargs = edited.edit.call_args.kwargs
        assert "attachments" not in kwargs
        assert any(f.name == "Edited by" and "Moderator (`4`)" in f.value for f in kwargs["embed"].fields)
    local_embed = message.edit.call_args.kwargs["embed"]
    assert local_embed.footer.text == "Page 1/2"
    assert [field.name for field in local_embed.fields] == ["Reason (Edit #1)", "Edited by"]
    assert forwarded.edit.call_args.kwargs["embed"].description.startswith("**Reason (Edit #1)**\nUpdated")

    await cog.edit_log_details(interaction, message, 1, "New reason")
    assert [field.name for field in message.edit.call_args.kwargs["embed"].fields] == ["Reason (Edit #2)", "Edited by"]
    assert forwarded.edit.call_args.kwargs["embed"].description == "**Reason (Edit #2)**\nNew reason"


@pytest.mark.asyncio
async def test_upload_from_evidence_button_is_posted_and_forwarded(make_cog, monkeypatch):
    from AdvancedMod.log_views import LogEvidenceModal, LogView
    cog = make_cog("AdvancedMod.advmod")
    source = guild()
    source.filesize_limit = 10 * 1024 * 1024
    channel = SimpleNamespace(id=10, send=AsyncMock(return_value=SimpleNamespace(jump_url="https://discord.com/channels/1/10/321")))
    message = SimpleNamespace(id=123, channel=channel, author=cog.bot.user, jump_url="https://discord.com/channels/1/10/123")
    await cog.log_record(source.id, 123).set({"channel_id": 10})
    member = SimpleNamespace(id=42, mention="<@42>")
    interaction = SimpleNamespace(
        guild=source, channel_id=10, user=member, permissions=discord.Permissions(view_channel=True),
        response=SimpleNamespace(defer=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()),
    )
    cog._has_level_member = AsyncMock(return_value=True)
    destination = Mock(spec=discord.TextChannel)
    destination.id = 20
    destination.guild = guild(2)
    destination.send = AsyncMock()
    cog.bot.get_channel.return_value = destination
    await cog.config.guild(source).forward_log_channel.set(destination.id)
    url = "https://cdn.discordapp.com/attachments/1/2/source.png"
    monkeypatch.setattr("AdvancedMod.advmod.prepare_proof_delivery", AsyncMock(return_value=(url, None)))
    modal = LogEvidenceModal(LogView(cog), message)
    assert len(modal.to_dict()["components"]) == 2
    file = discord.File(io.BytesIO(b"proof"), filename="source.png")
    modal.upload.values.append(SimpleNamespace(url=url, size=5, to_file=AsyncMock(return_value=file)))

    await modal.on_submit(interaction)

    local = channel.send.call_args.kwargs
    mirrored = destination.send.call_args.kwargs
    assert local["reference"] is message and local["file"] is file
    assert mirrored["file"].filename == "source.png"
    assert mirrored["file"] is not file
    assert local["embed"].image.url is None
    assert url not in str(local["embed"].to_dict())
