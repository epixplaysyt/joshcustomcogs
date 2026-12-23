import discord
import asyncio
import io
import datetime
import re
from collections import defaultdict, deque
from PIL import Image
import imagehash
from discord.ext import tasks
from redbot.core import commands, Config
from redbot.core.bot import Red

class ServerGuard(commands.Cog):
    def __init__(self, bot: Red):
        self.bot = bot
        self.config = Config.get_conf(self, identifier=9876543213, force_registration=True)
        default_guild = {
            "log_channel": None,
            "mod_role": None,
            "blacklisted_hashes": [],
            "threshold": 5
        }
        self.config.register_guild(**default_guild)
        self.image_workers = asyncio.Semaphore(2)
        self.expire_history.start()
        self.user_channel_history = defaultdict(deque)
        self.user_timestamps = defaultdict(deque)
        self.invite_pattern = re.compile(r"(?:https?://)?(?:www\.)?(?:discord\.(?:gg|io|me|li|com/invite)|discord(?:app)?\.com/invite)/\w+")

    def cog_unload(self):
        self.expire_history.cancel()

    def forget(self, key):
        self.user_channel_history.pop(key, None)
        self.user_timestamps.pop(key, None)

    @tasks.loop(minutes=1)
    async def expire_history(self):
        cutoff = discord.utils.utcnow() - datetime.timedelta(seconds=30)
        for key, times in list(self.user_timestamps.items()):
            if not times or times[-1] < cutoff:
                self.forget(key)

    async def red_delete_data_for_the_user(self, *, user_id, **kwargs):
        for key in list(self.user_timestamps):
            if key[1] == user_id:
                self.forget(key)

    async def _read_image(self, attachment):
        if attachment.size > 10 * 1024 * 1024:
            raise ValueError("Image exceeds 10 MiB.")
        async with self.image_workers:
            data = await asyncio.wait_for(attachment.read(), timeout=15)
            return await asyncio.to_thread(self._hash_image, data)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not message.guild or message.author.bot:
            return
        if message.author.guild_permissions.manage_messages or await self.bot.cog_disabled_in_guild(self, message.guild):
            return

        has_image = any(a.filename.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp")) for a in message.attachments)
        has_invite = bool(self.invite_pattern.search(message.content))

        if not has_image and not has_invite:
            return

        guild = message.guild
        blacklisted_hexes = await self.config.guild(guild).blacklisted_hashes()
        threshold = await self.config.guild(guild).threshold()
        matched = False
        best_diff = 999

        if has_image and blacklisted_hexes:
            for attachment in message.attachments:
                if not attachment.filename.lower().endswith(('.png', '.jpg', '.jpeg', '.webp', '.bmp')):
                    continue
                try:
                    incoming_hash = await self._read_image(attachment)

                    for bad_hex in blacklisted_hexes:
                        bad_hash = imagehash.hex_to_hash(bad_hex)
                        diff = incoming_hash - bad_hash
                        if diff <= threshold:
                            matched = True
                            best_diff = min(best_diff, diff)
                except Exception:
                    continue

        if matched or (has_image and has_invite):
            await self.handle_scam_attempt(message, best_diff if matched else None, has_invite)

    @staticmethod
    def _hash_image(data):
        with Image.open(io.BytesIO(data)) as image:
            if image.width * image.height > 16000000:
                raise ValueError("Image exceeds 16 megapixels.")
            return imagehash.phash(image)

    async def handle_scam_attempt(self, message: discord.Message, diff_score: int | None, has_invite: bool):
        guild = message.guild
        member = message.author
        channel = message.channel

        outcome = "Logged for review. No blacklist match."
        if diff_score is not None:
            try:
                await message.delete()
                outcome = "Message deleted."
            except discord.HTTPException:
                outcome = "Deletion failed. Check permissions and the original message."

        accessible_channels = [
            c for c in guild.text_channels 
            if c.permissions_for(member).send_messages and c.permissions_for(member).read_messages
        ]
        total_accessible = len(accessible_channels)

        user_id = (guild.id, member.id)
        now = datetime.datetime.now(datetime.timezone.utc)
        history = self.user_channel_history[user_id]
        history.append((now, channel.id))
        while history and (now - history[0][0]).total_seconds() > 30:
            history.popleft()
        channels_ratio = len({cid for _, cid in history}) / max(total_accessible, 1)
        channel_score = min(channels_ratio * 30.0, 30.0)

        now = datetime.datetime.now(datetime.timezone.utc)
        timestamps = self.user_timestamps[user_id]
        timestamps.append(now)
        while timestamps and (now - timestamps[0]).total_seconds() > 30:
            timestamps.popleft()

        frequency_count = len(timestamps)
        frequency_score = min((frequency_count / 5.0) * 30.0, 30.0)

        similarity_score = 0 if diff_score is None else max(0, 1 - diff_score / 15) * 20

        invite_score = 20.0 if has_invite else 0.0

        total_risk = round(min(channel_score + frequency_score + similarity_score + invite_score, 100.0), 2)

        log_channel_id = await self.config.guild(guild).log_channel()
        mod_role_id = await self.config.guild(guild).mod_role()
        if not log_channel_id:
            return

        log_channel = guild.get_channel(log_channel_id)
        if not log_channel:
            return

        embed = discord.Embed(
            title="Image blacklist match" if diff_score is not None else "Image with invite • Review required",
            description=(
                f"**User:** {member.mention} (`{member.id}`)\n"
                f"**Channel:** {channel.mention}\n"
                f"**Risk Factor:** `{total_risk}%`\n"
                f"**Discord Invite Detected:** `{'Yes' if has_invite else 'No'}`\n"
                f"**Match Distance:** `{diff_score if diff_score is not None else 'No match'}`"
            ),
            color=discord.Color.red(),
            timestamp=message.created_at
        )
        if message.attachments:
            embed.set_thumbnail(url=message.attachments[0].url)
        embed.add_field(name="Action Taken", value=outcome)

        if diff_score is None:
            await log_channel.send(embed=embed)
            return
        role_ping = f"<@&{mod_role_id}>" if mod_role_id else "⚠️ Staff Alert:"
        await log_channel.send(content=f"{role_ping} Potential compromised account detected.", embed=embed)

    @commands.group(name="serverguard", aliases=["sguard"])
    @commands.admin_or_permissions(manage_guild=True)
    async def serverguard(self, ctx: commands.Context):
        pass

    @serverguard.command(name="setlog")
    async def setlog(self, ctx: commands.Context, channel: discord.TextChannel):
        await self.config.guild(ctx.guild).log_channel.set(channel.id)
        await ctx.send(f"✅ Log channel set to {channel.mention}.")

    @serverguard.command(name="setmodrole")
    async def setmodrole(self, ctx: commands.Context, role: discord.Role):
        await self.config.guild(ctx.guild).mod_role.set(role.id)
        await ctx.send(f"✅ Moderator role set to {role.mention}.")

    @serverguard.command(name="addhash")
    async def addhash(self, ctx: commands.Context, image_url: str = None):
        if image_url or not ctx.message.attachments:
            return await ctx.send("Attach a Discord image up to 10 MiB to add its hash.")
        try:
            new_hash = str(await self._read_image(ctx.message.attachments[0]))

            async with self.config.guild(ctx.guild).blacklisted_hashes() as hashes:
                if new_hash in hashes:
                    await ctx.send("⚠️ This exact image hash is already in the blacklist.")
                    return
                hashes.append(new_hash)

            await ctx.send(f"✅ Successfully added image hash to blacklist: `{new_hash}`")
        except Exception as e:
            await ctx.send(f"❌ Error processing image: {e}")

    @serverguard.command(name="removehash")
    async def removehash(self, ctx, value: str):
        async with self.config.guild(ctx.guild).blacklisted_hashes() as hashes:
            if value not in hashes:
                return await ctx.send("Unknown hash.")
            hashes.remove(value)
        await ctx.send("Hash removed.")

    @serverguard.command(name="listhashes")
    async def listhashes(self, ctx: commands.Context):
        hashes = await self.config.guild(ctx.guild).blacklisted_hashes()
        if not hashes:
            await ctx.send("ℹ️ No blacklisted image hashes configured for this server.")
            return
        
        hash_list = "\n".join([f"`{h}`" for h in hashes])
        embed = discord.Embed(title="🛡️ Blacklisted Image Hashes", description=hash_list, color=discord.Color.blue())
        await ctx.send(embed=embed)

async def setup(bot: Red):
    await bot.add_cog(ServerGuard(bot))
