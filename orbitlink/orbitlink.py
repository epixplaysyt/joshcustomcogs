import discord
from redbot.core import commands, Config
import aiohttp
from discord.ext import tasks
import logging
import re
import json
import asyncio
from yarl import URL
from datetime import datetime, timezone, timedelta

from .notices import NoticeReview, OrbitError, workspace_base

log = logging.getLogger("red.orbitlink")


class OrbitKeyModal(discord.ui.Modal, title="OrbitLink API key"):
    api_key = discord.ui.TextInput(label="Orbit API key", placeholder="Paste your API key here")

    def __init__(self, setup):
        super().__init__(timeout=300)
        self.setup = setup

    async def on_submit(self, interaction):
        if not await self.setup.interaction_check(interaction):
            return
        key = self.api_key.value.strip()
        if not key or any(char.isspace() for char in key):
            return await interaction.response.send_message("Enter just the API key.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        group = self.setup.cog.config.guild(interaction.guild)
        async with group.message_id.get_lock():
            if self.setup.is_finished() or await group.approved_origin() != self.setup.origin:
                return await interaction.followup.send("Setup expired or the endpoint changed. Run orbitlink key again.", ephemeral=True)
            # Keep the existing config field so previously saved keys still work.
            await group.api_token.set(key)
            self.setup.stop()
        await interaction.followup.send("Orbit API key saved.", ephemeral=True)


class OrbitKeyView(discord.ui.View):
    def __init__(self, cog, ctx, origin):
        super().__init__(timeout=300)
        self.cog = cog
        self.owner_id = ctx.author.id
        self.guild_id = ctx.guild.id
        self.origin = origin

    async def interaction_check(self, interaction):
        if (interaction.guild_id == self.guild_id and interaction.user.id == self.owner_id
                and await self.cog.bot.is_owner(interaction.user)):
            return True
        await interaction.response.send_message("Only the owner who started setup can enter the key.", ephemeral=True)
        return False

    @discord.ui.button(label="Enter API key", style=discord.ButtonStyle.primary)
    async def enter_key(self, interaction, button):
        await interaction.response.send_modal(OrbitKeyModal(self))


class OrbitLink(NoticeReview, commands.Cog):
    """Publish Orbit events and route inactivity notices to line managers."""

    def __init__(self, bot):
        self.bot = bot
        # Red keys Config by both cog name and ID. Preserve the installed EventBoard data.
        self.config = Config.get_conf(None, identifier=8374629104, cog_name="EventBoard", force_registration=True)
        
        default_guild = {
            "api_url": "https://instance.planetaryapp.cloud/api/public/v1/workspace/YOUR_ID/sessions/upcoming?limit=50&page=1",
            "api_token": "",
            "approved_origin": "",
            "channel_id": None,
            "message_id": None,
            "embed_color": 0x2596be,
            "notice_workspace": "",
            "notice_deliveries": {},
        }
        self.config.register_guild(**default_guild)
        self.notice_setup_lock = asyncio.Lock()
        self.notice_views = {}
        self.notice_status = {}
        self.update_board_loop.start()

    async def cog_load(self):
        await self.restore_notice_views()
        self.notice_loop.start()

    def cog_unload(self):
        self.update_board_loop.cancel()
        self.notice_loop.cancel()
        for view in self.notice_views.values():
            view.stop()
        self.notice_views.clear()

    @tasks.loop(minutes=5)
    async def update_board_loop(self):
        try:
            await self.bot.wait_until_ready()
            for guild_id in await self.config.all_guilds():
                try:
                    guild = self.bot.get_guild(guild_id)
                    if guild and not await self.bot.cog_disabled_in_guild(self, guild):
                        await self._run_board_update(guild)
                except Exception as e:
                    log.error(f"OrbitLink error updating guild {guild_id}: {e}")
        except Exception as e:
            log.error(f"OrbitLink fatal loop error: {e}")

    @update_board_loop.error
    async def update_board_loop_error(self, error):
        log.error(f"Unhandled exception in OrbitLink task loop: {error}")

    async def _run_board_update(self, guild: discord.Guild) -> tuple[bool, str]:
        """Internal helper to process the API request. Returns (success_bool, status_message)"""
        async with self.config.guild(guild).message_id.get_lock():
            return await self._refresh(guild)

    @staticmethod
    def _origin(url):
        parsed = URL(url)
        if parsed.scheme != "https" or not parsed.host or parsed.user is not None or parsed.fragment:
            raise ValueError("Choose an HTTPS endpoint without credentials or fragments.")
        return str(parsed.origin())

    def _request(self, data):
        url = data["api_url"]
        try:
            origin = self._origin(url)
        except ValueError:
            raise OrbitError("Invalid Orbit URL. Set the HTTPS endpoint with orbitlink url.") from None
        if origin != data["approved_origin"]:
            raise OrbitError("The bot owner must approve the endpoint using orbitlink url.")
        if "YOUR_ID" in url:
            raise OrbitError("Replace YOUR_ID in orbitlink url with the numeric workspace ID.")

        key = data["api_token"].strip()
        if not key:
            return url, {}, "no key"
        if not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
            raise OrbitError("Use orbitlink key to enter the key alone, without a header or spaces.")

        # Orbit's board integration issues 16 random bytes encoded as hex.
        # Its withKey middleware permits only the category filter on this route.
        endpoint = URL(url)
        if (re.fullmatch(r"[0-9a-fA-F]{32}", key)
                and re.fullmatch(r"/api/public/v1/workspace/[0-9]+/sessions/upcoming/?", endpoint.path)):
            endpoint = endpoint.with_path(endpoint.path.rstrip("/")).with_query(
                [(k, v) for k, v in endpoint.query.items() if k == "category"]
            )
            return str(endpoint), {"Authorization": key}, "board key"
        return url, {"Authorization": "Bearer " + key}, "workspace API key"

    async def _fetch(self, data):
        url, headers, mode = self._request(data)
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, headers=headers, timeout=10, allow_redirects=False) as response:
                    status = response.status
                    if status != 200:
                        if status in (401, 403):
                            hint = "Check the workspace ID and use orbitlink key to save the matching key."
                        elif 300 <= status < 400:
                            hint = "Redirect refused. Approve the final HTTPS sessions URL with orbitlink url."
                        elif status in (400, 404, 405):
                            hint = "Check the numeric workspace ID and upcoming sessions URL."
                        elif status == 429:
                            hint = "Rate limited. Wait before retrying."
                        else:
                            hint = "Check the Orbit service."
                        raise OrbitError(f"Orbit HTTP {status} ({mode}). {hint}")
                    body = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        body.extend(chunk)
                        if len(body) > 2 * 1024 * 1024:
                            raise OrbitError("Orbit response exceeded 2 MiB.")
        except TimeoutError:
            raise OrbitError("Orbit timed out after 10 seconds.") from None
        except aiohttp.ClientSSLError:
            raise OrbitError("Orbit TLS verification failed. Check the server certificate.") from None
        except OrbitError:
            raise
        except (aiohttp.ClientError, ValueError):
            raise OrbitError("Could not reach Orbit. Check the hostname and the bot's network connection.") from None
        try:
            result = json.loads(body)
        except (ValueError, RecursionError):
            raise OrbitError("Orbit returned invalid JSON. Use the API endpoint rather than the dashboard URL.") from None
        if not isinstance(result, dict) or not isinstance(result.get("sessions"), list):
            raise OrbitError("Orbit response has no sessions list. Check the upcoming sessions endpoint.")
        return result

    @staticmethod
    def _is_event(item):
        session_type = item.get("type") if isinstance(item, dict) else None
        return (isinstance(session_type, dict)
                and str(session_type.get("category", "")).lower() in ("event", "events"))

    async def _refresh(self, guild):
        data = await self.config.guild(guild).all()
        channel_id = data["channel_id"]
        api_url = data["api_url"]

        
        if not channel_id:
            return False, "Configuration Error: Destination channel has not been set yet via `!orbitlink channel`."
        if not api_url or "YOUR_ID" in api_url:
            return False, "Configuration Error: Please configure your active workspace URL endpoint via `!orbitlink url`."
            
        channel = guild.get_channel(channel_id)
        if not channel:
            return False, f"Discord Error: Cannot find configured channel ID ({channel_id}) in this server."
        
        perms = channel.permissions_for(guild.me)
        if not perms.send_messages or not perms.embed_links:
            return False, f"Permission Error: Bot is missing 'Send Messages' or 'Embed Links' in {channel.mention}."

        if not perms.read_message_history:
            return False, "Read Message History is required to update the event board."
        try:
            sessions_data = await self._fetch(data)
        except OrbitError as exc:
            return False, str(exc)

        upcoming_events = []
        sessions_list = sessions_data.get("sessions", [])
        
        now = datetime.now(timezone.utc)

        if isinstance(sessions_list, list):
            for item in sessions_list:
                if self._is_event(item):
                    ref_time_str = item.get("ended") or item.get("date")
                    if ref_time_str:
                        try:
                            ref_dt = datetime.fromisoformat(str(ref_time_str).replace("Z", "+00:00"))
                            if (now - ref_dt) > timedelta(hours=12):
                                continue  
                        except Exception:
                            pass
                            
                    upcoming_events.append(item)

        entries = []
        if upcoming_events:
            for event in upcoming_events[:8]:
                name = event.get("name") or "Unnamed Event"
                time_val = event.get("date")
                
                status_str = str(event.get("status", "")).lower()
                is_cancelled = event.get("cancelled") is True or status_str == "cancelled"
                
                is_completed = (event.get("ended") is not None or status_str == "ended") and not is_cancelled
                is_ongoing = not is_completed and not is_cancelled and (
                    status_str in ["ongoing", "live", "active"] or event.get("startedAt") is not None
                )

                if is_cancelled:
                    title_display = f"~~**{name}**~~ ❌ *(Cancelled)*"
                elif is_completed:
                    title_display = f"**{name}** ✅ *(Completed)*"
                elif is_ongoing:
                    title_display = f"**{name}** 🟢 *(Ongoing)*"
                else:
                    title_display = f"**{name}** ⏳ *(Upcoming)*"

                if time_val:
                    try:
                        if "T" in str(time_val):
                            clean_time = str(time_val).replace("Z", "+00:00")
                            dt = datetime.fromisoformat(clean_time)
                            time_str = f"<t:{int(dt.timestamp())}:F> (<t:{int(dt.timestamp())}:R>)"
                        else:
                            time_str = str(time_val)
                    except Exception:
                        time_str = str(time_val)
                else:
                    time_str = "TBD"
                
                host_info = event.get("host") or {}
                host = host_info.get("username") or "Staff"
                
                session_type = event.get("type") or {}
                raw_desc = session_type.get("description") or event.get("description") or ""
                raw_desc = raw_desc.strip().replace("\n", " ")
                
                if is_completed or is_cancelled:
                    if len(raw_desc) > 60:
                        desc_snippet = f"\n*\"{raw_desc[:57]}...\"*"
                    elif raw_desc:
                        desc_snippet = f"\n*\"{raw_desc}\"*"
                    else:
                        desc_snippet = ""
                else:
                    if len(raw_desc) > 110:
                        desc_snippet = f"\n*\"{raw_desc[:107]}...\"*"
                    elif raw_desc:
                        desc_snippet = f"\n*\"{raw_desc}\"*"
                    else:
                        desc_snippet = ""
                
                entries.append(f"• {title_display[:400]}\n📅 {time_str[:150]}\n👤 Host: {str(host)[:120]}{desc_snippet}")
        else:
            entries.append("*No upcoming community events scheduled.*")
        entries.append(f"*Last updated: <t:{int(now.timestamp())}:R>*")

        embed = discord.Embed(
            title="📅 Events",
            color=discord.Color(data["embed_color"])
        )
        
        embed.description = (
            "Welcome to the channel for all official MM Tech Studios events! This is where we "
            "announce everything happening across the community to keep things active and fun."
        )
        
        info_field_value = (
            "• Game Nights & Showcases. Join the community to play games together or check out "
            "what our developers and members are building.\n"
            "• Community Q&As. Get live updates on our projects and ask the team your questions.\n"
            "• Schedules & Details. Find exact dates, times, and instructions on how to "
            "participate in upcoming activities."
        )
        embed.add_field(name="What will you find here?", value=info_field_value, inline=False)
        schedule = ""
        for entry in entries:
            if len(schedule) + len(entry) + 2 > 1024:
                embed.add_field(name="Upcoming schedule" if len(embed.fields) == 1 else "Continued", value=schedule, inline=False)
                schedule = ""
            if len(embed) + len(schedule) + len(entry) > 5500:
                break
            schedule = (schedule + "\n\n" + entry).strip()
        if schedule:
            embed.add_field(name="Upcoming schedule" if len(embed.fields) == 1 else "Continued", value=schedule, inline=False)

        avatar_url = guild.icon.url if guild.icon else None
        embed.set_footer(
            text="Copyright © MM Tech Studios:\nhttps://discord.com/invite/DVaRQRQRcB",
            icon_url=avatar_url
        )
        
        message_id = data["message_id"]
        msg = None
        if message_id:
            try:
                msg = await channel.fetch_message(message_id)
            except discord.Forbidden:
                return False, "Cannot read the existing board. Check channel permissions."
            except discord.NotFound:
                msg = None
        
        if msg:
            try:
                await msg.edit(embed=embed)
                return True, f"Board updated smoothly (Found {len(upcoming_events)} events)."
            except Exception as e:
                return False, f"Discord Write Error: Failed to edit message: {str(e)}"
        else:
            try:
                new_msg = await channel.send(embed=embed)
                await self.config.guild(guild).message_id.set(new_msg.id)
                return True, f"Board spawned fresh (Found {len(upcoming_events)} events)."
            except Exception as e:
                return False, f"Discord Write Error: Failed to send embed: {str(e)}"
                
    @commands.group(name="orbitlink", aliases=["eventset"])
    @commands.guild_only()
    @commands.admin_or_permissions(manage_guild=True)
    async def eventset(self, ctx):
        """Manage Orbit schedules and line manager notifications."""
        pass

    @eventset.command(name="notices")
    @commands.is_owner()
    async def notices_command(self, ctx, action: str = "status"):
        """Enable or disable manager DMs, check status, or sync now (on/off/status/sync)."""
        await self.configure_notices(ctx, action.lower())

    @eventset.command(name="channel")
    async def eventset_channel(self, ctx, channel: discord.TextChannel):
        """Configure the destination target text channel."""
        group = self.config.guild(ctx.guild)
        async with group.message_id.get_lock():
            await group.channel_id.set(channel.id)
            await group.message_id.set(None)
        await ctx.send(f"✅ Event board channel set to {channel.mention}.")

    @eventset.command(name="url")
    @commands.is_owner()
    async def eventset_url(self, ctx, url: str):
        """Approve the exact HTTPS endpoint. Changing origin removes the old token."""
        try:
            origin = self._origin(url)
            match = re.fullmatch(r"(/api/public/v1/workspace/[1-9][0-9]*)/notices/?", URL(url).path)
            if match:
                url = origin + match[1] + "/sessions/upcoming"
        except ValueError:
            return await ctx.send("Provide an HTTPS URL without credentials or fragments.")
        group = self.config.guild(ctx.guild)
        async with group.message_id.get_lock(), group.all() as data:
            if data["approved_origin"] != origin:
                data["api_token"] = ""
            previous = workspace_base(data)
            data.update(api_url=url, approved_origin=origin)
            changed = (data["notice_workspace"] or data["notice_deliveries"]) and previous != workspace_base(data)
            if changed:
                data.update(notice_workspace="", notice_deliveries={})
                self.stop_notice_views(ctx.guild.id)
                self.notice_status.pop(ctx.guild.id, None)
        if changed:
            return await ctx.send("Orbit workspace changed. Notice delivery is off. Run orbitlink notices on to enable it.")
        await ctx.send(f"Approved Orbit endpoint on {origin}.")

    @eventset.command(name="key", aliases=["apikey", "token"])
    @commands.guild_only()
    @commands.is_owner()
    async def eventset_token(self, ctx):
        """Open a private form for your Orbit API key. Run without arguments."""
        group = self.config.guild(ctx.guild)
        async with group.message_id.get_lock():
            origin = await group.approved_origin()
            if not origin:
                return await ctx.send("Approve the URL first.")
            # Preserve the previous two-step import for owners with a staged key.
            if ctx.invoked_with == "token":
                service = f"orbit_{ctx.guild.id}"
                tokens = await self.bot.get_shared_api_tokens(service)
                field = next((name for name in ("api_key", "token") if tokens.get(name)), None)
                if field:
                    await group.api_token.set(tokens[field])
                    await self.bot.remove_shared_api_tokens(service, field)
                    return await ctx.send("Orbit API key imported.")
        await ctx.send(
            f"Enter the API key for `{origin}` in the private form. The button expires in five minutes.",
            view=OrbitKeyView(self, ctx, origin), delete_after=300,
        )

    @eventset.command(name="color")
    async def eventset_color(self, ctx, color: discord.Color):
        """Change the left border highlight color of the embed board."""
        await self.config.guild(ctx.guild).embed_color.set(color.value)
        await ctx.send(f"✅ Embed sidebar accent color updated to: `{color.value}`.")

    @eventset.command(name="refresh")
    async def eventset_refresh(self, ctx):
        """Force run an explicit pull against the web targets to sync content state instantly."""
        await ctx.typing()
        success, status_msg = await self._run_board_update(ctx.guild)
        if success:
            await ctx.send(f"🔄 **Sync Complete:** {status_msg}")
        else:
            await ctx.send(f"❌ **Sync Failed!**\n> {status_msg}")

    @eventset.command(name="debug")
    async def eventset_debug(self, ctx):
        """Report endpoint health without exposing response data."""
        group = self.config.guild(ctx.guild)
        async with group.message_id.get_lock():
            settings = await group.all()
            try:
                data = await self._fetch(settings)
            except OrbitError as exc:
                return await ctx.send(str(exc))
        sessions = data["sessions"]
        events = sum(self._is_event(item) for item in sessions)
        await ctx.send(f"Orbit returned {len(sessions)} sessions, including {events} in the event category.")


async def setup(bot):
    await bot.add_cog(OrbitLink(bot))
