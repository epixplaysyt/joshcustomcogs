import io
from urllib.parse import urlsplit

import aiohttp
from PIL import Image

import discord


IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp")
MAX_IMAGE = 10 * 1024 * 1024
MESSAGE_EVIDENCE = "Captured message\n"
MESSAGE_EVIDENCE_FILENAME = "message-evidence.txt"
CDN_HOSTS = {"cdn.discordapp.com", "media.discordapp.net"}


def snapshot_message(message):
    author = message.author
    content = message.content or "(No text content)"
    evidence = (
        f"{MESSAGE_EVIDENCE}Author: {author.display_name} (@{author.name}, ID {author.id})\n"
        f"Sent: {message.created_at:%Y-%m-%d %H:%M:%S UTC}\n"
        f"Channel: #{getattr(message.channel, 'name', 'unknown')} (ID {message.channel.id})\n"
        f"Message ID: {message.id}"
    )
    if message.attachments:
        evidence += "\nAttachments: " + ", ".join(item.filename for item in message.attachments)
    return f"{evidence}\n\n{content}"


def is_message_evidence(proof):
    return bool(proof and proof.startswith(MESSAGE_EVIDENCE))


def format_message_evidence(proof, limit=None, *, full_text_attached=False):
    metadata, _, content = proof.removeprefix(MESSAGE_EVIDENCE).partition("\n\n")
    metadata = discord.utils.escape_mentions(discord.utils.escape_markdown(metadata))
    content = content.replace("``", "`\u200b`")
    opening, closing = "```\n", "\n```\n"
    fence_length = len(opening) + len(closing)
    note = ""
    if limit is not None and len(content) + len(metadata) + fence_length > limit:
        if full_text_attached:
            note = "\nFull text attached."
        available = limit - fence_length - len(note)
        metadata_limit = available // 2
        if len(metadata) > metadata_limit:
            metadata = metadata[:metadata_limit - 1] + "…"
        content_limit = available - len(metadata)
        if len(content) > content_limit:
            content = content[:content_limit - 1] + "…"
    return f"{opening}{content}{closing}{metadata}{note}"


def image_url(proof):
    parts = urlsplit(proof)
    parts.port
    return parts.scheme in {"http", "https"} and bool(parts.hostname) and not parts.username and not parts.password and parts.path.lower().endswith(IMAGE_EXTENSIONS)


def discord_link_path(value):
    try:
        parts = urlsplit(value)
        expected_port = {"http": 80, "https": 443}.get(parts.scheme)
        if expected_port is None or parts.port not in {None, expected_port} or parts.username or parts.password:
            return None
        if parts.hostname not in {"discord.com", "ptb.discord.com", "canary.discord.com", "discordapp.com"}:
            return None
        path = parts.path.strip("/").split("/")
        if len(path) in {3, 4} and path[0] == "channels" and all(p.isascii() and p.isdigit() for p in path[1:]):
            return path
    except ValueError:
        pass
    return None


def format_proof_link(proof):
    if not proof or proof == "None Provided":
        return "None Provided"
    if is_message_evidence(proof):
        return format_message_evidence(proof)
    try:
        parts = urlsplit(proof)
        parts.port
    except ValueError:
        return proof
    path = discord_link_path(proof)
    if path:
        label = "Message" if len(path) == 4 else "Channel"
        return f"[{label}](https://discord.com/{'/'.join(path)}) in <#{path[2]}> (server `{path[1]}`)"
    display = f"<{proof}>" if parts.scheme in {"http", "https"} else proof
    return display


async def prepare_proof_delivery(proof):
    display = format_proof_link(proof)
    if is_message_evidence(proof):
        if len(display) <= 1024:
            return display, None
        file = discord.File(io.BytesIO(proof.encode("utf-8")), filename=MESSAGE_EVIDENCE_FILENAME)
        excerpt = format_message_evidence(proof, 1024, full_text_attached=True)
        return excerpt, file
    try:
        parts = urlsplit(proof)
        port = parts.port
    except ValueError:
        return display, None
    if parts.scheme == "https" and parts.hostname in CDN_HOSTS and port in {None, 443} and not parts.username and not parts.password and (image_url(proof) or parts.path.startswith("/attachments/")):
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
                async with session.get(proof, allow_redirects=False) as response:
                    if response.status != 200 or (response.content_length and response.content_length > MAX_IMAGE):
                        return display, None
                    data = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        data.extend(chunk)
                        if len(data) > MAX_IMAGE:
                            return display, None
                    with Image.open(io.BytesIO(data)) as picture:
                        extension = {"PNG": ".png", "JPEG": ".jpg", "GIF": ".gif", "WEBP": ".webp"}.get(picture.format)
                        picture.verify()
                    if not extension:
                        return display, None
                    filename = "evidence" + extension
                    return display, discord.File(io.BytesIO(data), filename=filename)
        except (aiohttp.ClientError, TimeoutError, OSError, ValueError, Image.DecompressionBombError):
            pass
    return display, None


def add_proof_field(embed, display, attachment):
    if display and display != "None Provided" and (not attachment or attachment.filename == MESSAGE_EVIDENCE_FILENAME):
        embed.add_field(name="Proof / Evidence", value=display[:1024], inline=False)


def copy_proof_file(file):
    if file is None:
        return None
    file.reset()
    data = file.fp.read()
    file.reset()
    return discord.File(io.BytesIO(data), filename=file.filename, description=file.description)
