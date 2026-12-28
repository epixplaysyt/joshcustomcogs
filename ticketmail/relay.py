import asyncio
import logging

import discord
from redbot.core import commands


log = logging.getLogger("red.joshcustomcogs.Modmail")
NO_MENTIONS = discord.AllowedMentions.none()


def reply_message_id(message):
    reference = getattr(message, "reference", None)
    if reference and reference.channel_id == message.channel.id:
        if getattr(reference, "type", discord.MessageReferenceType.default) == discord.MessageReferenceType.default:
            return reference.message_id
    return None


def reply_reference(channel_id, message_id):
    return discord.MessageReference(channel_id=channel_id, message_id=message_id, fail_if_not_exists=False)


def add_reply_context(embed, message):
    if message is None:
        return
    original = message.embeds[0] if message.embeds else None
    name = (original.author.name if original else None) or message.author.display_name
    content = message.content or (original.description if original else None) or "[Attachment or embed]"
    embed.add_field(name=f"Replying to {name}"[:256], value=content[:250], inline=False)


def reaction_key(reactions, emoji):
    key = str(emoji)
    if emoji.id and key not in reactions:
        suffix = f":{emoji.id}>"
        return next((stored for stored in reactions if stored.endswith(suffix)), key)
    return key


class RelayMixin:
    def init_relay(self):
        self.config.init_custom("TICKET_MESSAGE", 2)
        self.config.init_custom("TICKET_DM_MESSAGE", 2)
        self._relay_lock = asyncio.Lock()

    def _staff_link(self, channel_id, message_id):
        return self.config.custom("TICKET_MESSAGE", str(channel_id), str(message_id))

    def _dm_link(self, channel_id, message_id):
        return self.config.custom("TICKET_DM_MESSAGE", str(channel_id), str(message_id))

    async def _save_relay(self, staff_channel_id, staff_message_id, dms, *, sender_id=None):
        await self._staff_link(staff_channel_id, staff_message_id).set({"sender_id": sender_id, "dms": dms})
        for dm_channel_id, dm_message_id in dms.values():
            await self._dm_link(dm_channel_id, dm_message_id).set(
                {"channel_id": staff_channel_id, "message_id": staff_message_id}
            )

    async def _clear_relay(self, storage, record):
        for dm_channel_id, dm_message_id in record["dms"].values():
            await self._dm_link(dm_channel_id, dm_message_id).clear()
        await storage.clear()

    async def _clear_ticket_relays(self, channel_id):
        async with self._relay_lock:
            records = self.config.custom("TICKET_MESSAGE", str(channel_id))
            for message_id, record in (await records.all()).items():
                await self._clear_relay(self._staff_link(channel_id, message_id), record)

    async def _move_ticket_relays(self, old_channel_id, new_channel_id, copied_messages):
        async with self._relay_lock:
            records = await self.config.custom("TICKET_MESSAGE", str(old_channel_id)).all()
            for message_id, record in records.items():
                old = self._staff_link(old_channel_id, message_id)
                copied_id = copied_messages.get(int(message_id))
                if copied_id is None:
                    await self._clear_relay(old, record)
                    continue
                if record.get("reactions"):
                    record["reactions"].pop("staff", None)
                await self._staff_link(new_channel_id, copied_id).set(record)
                for dm_channel_id, dm_message_id in record["dms"].values():
                    await self._dm_link(dm_channel_id, dm_message_id).set(
                        {"channel_id": new_channel_id, "message_id": copied_id}
                    )
                await old.clear()

    async def _ticket_users(self, channel):
        data = self.config.channel(channel)
        return await data.owner_ids() or ([owner] if (owner := await data.owner_id()) else [])

    def _relay_message(self, channel_id, message_id):
        channel = self.bot.get_channel(channel_id) or self.bot.get_partial_messageable(channel_id)
        return channel.get_partial_message(message_id)

    async def _fetch_referenced(self, channel, message_id):
        if not message_id:
            return None
        try:
            return await channel.fetch_message(message_id)
        except discord.HTTPException:
            return None

    async def _relay_user_message(self, channel, message, role_name, now):
        if await self._blocked(channel.guild, message.author.id):
            return False
        if channel.id in self._closing:
            self._changed.add(channel.id)
        async with self.config.channel(channel).ticket_id.get_lock(), self._relay_lock:
            if await self._blocked(channel.guild, message.author.id):
                return False
            if message.author.id not in await self._ticket_users(channel):
                await message.channel.send("This ticket closed during delivery. Send your message again to open a ticket.")
                return
            ticket_id = await self.config.channel(channel).ticket_id() or "UNKNOWN"
            embed = discord.Embed(description=message.content or None, color=discord.Color.blue(), timestamp=now)
            embed.set_author(name=message.author.name, icon_url=message.author.display_avatar.url, url=f"https://discord.com/users/{message.author.id}")
            embed.set_footer(text=f"User ID: {message.author.id} | Ticket ID: {ticket_id} | Role: {role_name} | {now:%Y-%m-%d %I:%M %p UTC}")
            reply_id = reply_message_id(message)
            add_reply_context(embed, await self._fetch_referenced(message.channel, reply_id))
            files = [await attachment.to_file() for attachment in message.attachments]

            mapped = await self._dm_link(message.channel.id, reply_id).all() if reply_id else {}
            reference = reply_reference(channel.id, mapped["message_id"]) if mapped.get("channel_id") == channel.id else None
            staff_message = await channel.send(embed=embed, files=files, reference=reference, allowed_mentions=NO_MENTIONS)
            await self._save_relay(
                channel.id, staff_message.id, {str(message.author.id): [message.channel.id, message.id]},
                sender_id=message.author.id,
            )
            await self._start_response_wait(channel, message.author.id, getattr(message, "created_at", now))
            return True

    async def _relay_deleted_message(self, guild_id, channel_id, message_id):
        async with self._relay_lock:
            if guild_id is None:
                pointer = await self._dm_link(channel_id, message_id).all()
                if not pointer:
                    return
                channel = self.bot.get_channel(pointer["channel_id"])
                if not channel or await self.bot.cog_disabled_in_guild(self, channel.guild):
                    return
                storage = self._staff_link(pointer["channel_id"], pointer["message_id"])
                record = await storage.all()
                sender = record.get("sender_id")
                if not sender or record["dms"].get(str(sender)) != [channel_id, message_id]:
                    return
                try:
                    message = await self._relay_message(pointer["channel_id"], pointer["message_id"]).fetch()
                    if message.author.id != self.bot.user.id or not message.embeds:
                        return
                    embeds = list(message.embeds)
                    embeds[0] = embeds[0].copy()
                    embeds[0].title = "Message deleted by sender"
                    await message.edit(embeds=embeds)
                except discord.NotFound:
                    pass
                except discord.HTTPException:
                    log.warning("Could not mark a deleted DM in ticket %s.", pointer["channel_id"], exc_info=True)
                return

            storage = self._staff_link(channel_id, message_id)
            record = await storage.all()
            if not record:
                return
            guild = self.bot.get_guild(guild_id)
            if not guild or await self.bot.cog_disabled_in_guild(self, guild):
                return
            if record["sender_id"] is None:
                for dm_channel_id, dm_message_id in record["dms"].values():
                    try:
                        await self._relay_message(dm_channel_id, dm_message_id).delete()
                    except discord.NotFound:
                        pass
                    except discord.HTTPException:
                        log.warning("Could not delete a withdrawn ticket reply in DM channel %s.", dm_channel_id, exc_info=True)
            await self._clear_relay(storage, record)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload):
        await self._relay_deleted_message(payload.guild_id, payload.channel_id, payload.message_id)

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload):
        for message_id in payload.message_ids:
            await self._relay_deleted_message(payload.guild_id, payload.channel_id, message_id)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        await self._clear_ticket_relays(channel.id)
        await self._clear_response_waits(channel.guild, channel.id)

    async def _relay_reaction(self, payload, *, added):
        if payload.user_id == self.bot.user.id:
            return
        async with self._relay_lock:
            if payload.guild_id is None:
                pointer = await self._dm_link(payload.channel_id, payload.message_id).all()
                if not pointer:
                    return
                channel_id, message_id = pointer["channel_id"], pointer["message_id"]
            else:
                channel_id, message_id = payload.channel_id, payload.message_id
            storage = self._staff_link(channel_id, message_id)
            record = await storage.all()
            if not record:
                return
            channel = self.bot.get_channel(channel_id)
            if not channel or await self.bot.cog_disabled_in_guild(self, channel.guild):
                return
            members = await self._ticket_users(channel)
            if payload.guild_id is None:
                if added and await self._blocked(channel.guild, payload.user_id):
                    return
                if record["dms"].get(str(payload.user_id)) != [payload.channel_id, payload.message_id]:
                    return
                if added and payload.user_id not in members:
                    return
                destinations = {"staff": [channel_id, message_id]}
            else:
                if added:
                    member = payload.member or channel.guild.get_member(payload.user_id)
                    if not member or member.bot or not await self.can_reply_to_ticket(channel, member):
                        return
                destinations = {uid: endpoint for uid, endpoint in record["dms"].items() if not added or int(uid) in members}
            changed = False
            reactions = record.setdefault("reactions", {})
            for key, endpoint in destinations.items():
                by_emoji = reactions.setdefault(key, {})
                emoji = reaction_key(by_emoji, payload.emoji)
                users = by_emoji.get(emoji, [])
                if added == (payload.user_id in users):
                    continue
                try:
                    if added:
                        if not users:
                            await self._relay_message(*endpoint).add_reaction(payload.emoji)
                        by_emoji[emoji] = [*users, payload.user_id]
                    else:
                        if len(users) == 1:
                            await self._relay_message(*endpoint).remove_reaction(payload.emoji, self.bot.user)
                            by_emoji.pop(emoji, None)
                        else:
                            by_emoji[emoji] = [uid for uid in users if uid != payload.user_id]
                except discord.HTTPException:
                    continue
                changed = True
                if not by_emoji:
                    reactions.pop(key, None)
            if changed:
                await storage.set(record)

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload):
        await self._relay_reaction(payload, added=True)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload):
        await self._relay_reaction(payload, added=False)


    async def _clear_staff_reaction_mirrors(self, payload, emoji=None):
        if payload.guild_id is None:
            return
        async with self._relay_lock:
            storage = self._staff_link(payload.channel_id, payload.message_id)
            record = await storage.all()
            reactions = record.get("reactions")
            if not reactions:
                return
            guild = self.bot.get_guild(payload.guild_id)
            if not guild or await self.bot.cog_disabled_in_guild(self, guild):
                return
            for destination, by_emoji in list(reactions.items()):
                keys = tuple(by_emoji) if emoji is None else (reaction_key(by_emoji, emoji),)
                for key in keys:
                    if key not in by_emoji:
                        continue
                    if destination != "staff":
                        endpoint = record["dms"][destination]
                        try:
                            await self._relay_message(*endpoint).remove_reaction(
                                discord.PartialEmoji.from_str(key), self.bot.user
                            )
                        except discord.NotFound:
                            pass
                        except discord.HTTPException:
                            continue
                    del by_emoji[key]
                if not by_emoji:
                    del reactions[destination]
            await storage.set(record)

    @commands.Cog.listener()
    async def on_raw_reaction_clear(self, payload):
        await self._clear_staff_reaction_mirrors(payload)

    @commands.Cog.listener()
    async def on_raw_reaction_clear_emoji(self, payload):
        await self._clear_staff_reaction_mirrors(payload, payload.emoji)
