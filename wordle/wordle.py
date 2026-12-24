import datetime
import re
import logging
from redbot.core.utils.chat_formatting import pagify
import aiohttp
import discord
from discord.ext import tasks
from redbot.core import commands, Config

RESULT_RETENTION_DAYS = 7
log = logging.getLogger(__name__)

class SetWordOverrideView(discord.ui.View):
    def __init__(self, cog, ctx, word, validate):
        super().__init__(timeout=60)
        self.cog = cog
        self.ctx = ctx
        self.word = word
        self.validate = validate

    @discord.ui.button(label="Set Anyway", style=discord.ButtonStyle.danger)
    async def confirm_override(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message("You cannot use this button.", ephemeral=True)
            return
        await self.cog.apply_set_word(self.ctx, self.word, self.validate, interaction=interaction)
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message("You cannot use this button.", ephemeral=True)
            return
        await interaction.response.edit_message(content="Action cancelled.", view=None)
        self.stop()

class WordleGuessModal(discord.ui.Modal, title="Submit Your Wordle Guess"):
    guess_input = discord.ui.TextInput(
        label="5-Letter Guess",
        style=discord.TextStyle.short,
        placeholder="e.g. TRAIN",
        min_length=5,
        max_length=5,
        required=True
    )

    def __init__(self, cog, user_id, puzzle):
        super().__init__()
        self.cog = cog
        self.user_id = user_id
        self.puzzle = puzzle

    async def on_submit(self, interaction: discord.Interaction):
        guess = self.guess_input.value.strip().upper()
        if not re.match(r"^[A-Z]{5}$", guess):
            await interaction.response.send_message(
                "Guess must contain only 5 letters (A-Z).", ephemeral=True
            )
            return
        
        await interaction.response.defer()
        await self.cog.process_guess(interaction, self.user_id, guess, self.puzzle)

class WordleDMView(discord.ui.View):
    def __init__(self, cog, user_id, puzzle, completed=False):
        super().__init__(timeout=None)
        self.cog = cog
        self.user_id = user_id
        self.puzzle = puzzle

        guess_button = discord.ui.Button(
            label="Make a Guess" if not completed else "Completed for Today!",
            style=discord.ButtonStyle.primary if not completed else discord.ButtonStyle.secondary,
            emoji="✍️" if not completed else "✅",
            disabled=completed,
            custom_id=f"wordle:{user_id}:{puzzle[0]}:{puzzle[1]}:{puzzle[2]}"
        )
        guess_button.callback = self.on_guess_click
        self.add_item(guess_button)

    async def on_guess_click(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("This is not your game session.", ephemeral=True)
            return

        modal = WordleGuessModal(self.cog, self.user_id, self.puzzle)
        await interaction.response.send_modal(modal)

class TransportWordle(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.config = Config.get_conf(self, identifier=84920491823, force_registration=True)
        
        default_guild = {
            "results_channel_id": None,
            "secret_word": "METRO",
            "word_date": "",
            "validate_word": True,
            "games": {},
            "result_pages": {},
            "revision": 0
        }
        default_user = {
            "date": "",
            "guesses": [],
            "results": [],
            "completed": False,
            "won": False,
            "start_time": None,
            "finish_time": None
        }
        
        self.config.register_guild(**default_guild)
        self.config.register_user(**default_user)
        self.daily_check.start()

    async def cog_load(self):
        today = self.get_today_string()
        for gid, data in (await self.config.all_guilds()).items():
            puzzle = (gid, today, data["revision"])
            for uid, game in data["games"].get(today, {}).items():
                if not game["completed"]:
                    self.bot.add_view(WordleDMView(self, int(uid), puzzle))

    async def red_delete_data_for_the_user(self, *, user_id, **kwargs):
        await self.config.user_from_id(user_id).clear()
        for gid in await self.config.all_guilds():
            async with self.config.guild_from_id(gid).games() as games:
                for day in games.values():
                    day.pop(str(user_id), None)

    def cog_unload(self):
        self.daily_check.cancel()

    def get_today_string(self):
        return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")

    async def check_word_exists(self, word):
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session:
                async with session.get(f"https://api.dictionaryapi.dev/api/v2/entries/en/{word.lower()}") as resp:
                    if resp.status in (200, 404):
                        return resp.status == 200
        except (aiohttp.ClientError, TimeoutError):
            pass
        return None

    @tasks.loop(minutes=30)
    async def daily_check(self):
        today = self.get_today_string()
        oldest = (datetime.date.fromisoformat(today) - datetime.timedelta(days=RESULT_RETENTION_DAYS)).isoformat()
        for guild in self.bot.guilds:
            if await self.bot.cog_disabled_in_guild(self, guild):
                continue
            group = self.config.guild(guild)
            channel_id = await group.results_channel_id()
            channel = guild.get_channel(channel_id) if channel_id else None
            for date, games in sorted((await group.games()).items()):
                if date >= today:
                    continue
                if date < oldest:
                    log.warning("Expired unpublished Wordle results for guild %s on %s", guild.id, date)
                else:
                    if channel is None:
                        continue
                    try:
                        await self._publish_day(guild, channel, date, games)
                    except (discord.HTTPException, aiohttp.ClientError, TimeoutError):
                        log.exception("Wordle results failed for guild %s on %s", guild.id, date)
                        continue
                async with group.games() as saved:
                    saved.pop(date, None)
                await group.result_pages.clear_raw(date)

    async def _publish_day(self, guild, channel, date, games):
        winners = []
        unfinished = []
        for uid, game in games.items():
            member = guild.get_member(int(uid))
            if not member or not game["guesses"]:
                continue
            if game["won"]:
                elapsed = int(game["finish_time"] - game["start_time"])
                winners.append((len(game["guesses"]), elapsed, member.display_name))
            elif not game["completed"]:
                unfinished.append(member.display_name + "\n" + "\n".join(game["results"]))
        lines = [
            f"{rank}. **{name}** — {count}/6 ({elapsed // 60}m {elapsed % 60}s)"
            for rank, (count, elapsed, name) in enumerate(sorted(winners), 1)
        ]
        # A failure on a later page must not repost earlier pages every 30 minutes.
        progress = self.config.guild(guild).result_pages
        sent = await progress.get_raw(date, default={})
        for label, rows in (("Leaderboard", lines), ("Unfinished", unfinished)):
            for index, page in enumerate(pagify("\n".join(rows), page_length=4000)):
                if not page or index < sent.get(label, 0):
                    continue
                await channel.send(embed=discord.Embed(title=f"Transport Wordle {label} — {date}", description=page))
                await progress.set_raw(date, label, value=index + 1)

    @daily_check.before_loop
    async def before_daily_check(self):
        await self.bot.wait_until_ready()

    def evaluate_guess(self, guess: str, secret: str) -> str:
        guess_chars = list(guess)
        secret_chars = list(secret)
        result = [""] * 5

        for i in range(5):
            if guess_chars[i] == secret_chars[i]:
                result[i] = "🟩"
                secret_chars[i] = None
                guess_chars[i] = None

        for i in range(5):
            if guess_chars[i] is None:
                continue
            if guess_chars[i] in secret_chars:
                result[i] = "🟨"
                secret_chars[secret_chars.index(guess_chars[i])] = None
            else:
                result[i] = "⬛"

        return "".join(result)

    def build_embed(self, user_data):
        description = ""
        guesses = user_data.get("guesses", [])
        results = user_data.get("results", [])
        completed = user_data.get("completed", False)
        won = user_data.get("won", False)

        for i in range(6):
            if i < len(guesses):
                description += f"{results[i]}  `{guesses[i]}`\n"
            elif i == len(guesses) and not completed:
                description += "⬜⬜⬜⬜⬜  *(Current Turn)*\n"
            else:
                description += "⬛⬛⬛⬛⬛\n"

        color = discord.Color.blue()
        if completed:
            color = discord.Color.green() if won else discord.Color.red()

        embed = discord.Embed(
            title="Transport Wordle",
            description=description,
            color=color
        )
        embed.set_footer(text=f"Attempt {len(guesses)}/6 - Resets Daily at Midnight UTC")
        return embed

    async def apply_set_word(self, ctx, word, validate, interaction=None):
        today = self.get_today_string()
        group = self.config.guild(ctx.guild)
        async with group.games.get_lock(), group.all() as data:
            if data["secret_word"] != word:
                data["games"].pop(today, None)
                data["revision"] += 1
            data.update(secret_word=word, word_date=today, validate_word=validate)

        msg = f"Today's transport Wordle word has been set to **{word}** (Dictionary Validation: {'Enabled' if validate else 'Disabled'})."
        if interaction:
            await interaction.response.edit_message(content=msg, view=None)
        else:
            await ctx.send(msg, ephemeral=True)

        results_channel_id = await self.config.guild(ctx.guild).results_channel_id()
        if results_channel_id:
            results_channel = ctx.guild.get_channel(results_channel_id)
            if results_channel:
                await results_channel.send("A new transport Wordle has been set by staff for today! Use `/wordle` to play.")

    @commands.hybrid_command(name="setwordle")
    @commands.admin_or_permissions(manage_guild=True)
    async def setwordle(self, ctx: commands.Context, word: str, validate: bool = True):
        if not ctx.interaction:
            try:
                await ctx.message.delete()
            except discord.HTTPException:
                pass
            return await ctx.send("Use /setwordle privately to set the answer.", delete_after=10)
        word = word.strip().upper()
        if not re.fullmatch("[A-Z]{5}", word):
            msg = "Word must be exactly 5 alphabetic letters (e.g. `RAILS`, `DEPOT`)."
            if ctx.interaction:
                await ctx.interaction.response.send_message(msg, ephemeral=True)
            else:
                await ctx.send(msg, ephemeral=True)
            return

        await ctx.defer(ephemeral=True)
        if validate:
            exists = await self.check_word_exists(word)
            if exists is None:
                return await ctx.send("Dictionary unavailable. Try again later.", ephemeral=True)
            if not exists:
                return await ctx.send("Unknown word. Disable validation for a custom answer.", ephemeral=True)
        if await self.config.guild(ctx.guild).word_date() == self.get_today_string():
            view = SetWordOverrideView(self, ctx, word, validate)
            return await ctx.send("Replacing today's answer resets current attempts. Continue?", view=view, ephemeral=True)

        await self.apply_set_word(ctx, word, validate)

    @commands.hybrid_command(name="setwordlechannel")
    @commands.admin_or_permissions(manage_guild=True)
    async def setwordlechannel(self, ctx: commands.Context, channel: discord.TextChannel):
        await self.config.guild(ctx.guild).results_channel_id.set(channel.id)
        await ctx.send(f"Wordle results channel set to {channel.mention}.", ephemeral=True)

    def _new_game(self, today):
        return dict(date=today, guesses=[], results=[], completed=False, won=False,
                    start_time=discord.utils.utcnow().timestamp(), finish_time=None)

    @commands.hybrid_command(name="wordle")
    @commands.guild_only()
    async def wordle(self, ctx: commands.Context):
        today = self.get_today_string()
        group = self.config.guild(ctx.guild)
        uid = str(ctx.author.id)
        async with group.games() as games:
            puzzle = (ctx.guild.id, today, await group.revision())
            day = games.setdefault(today, {})
            if uid not in day:
                legacy = await self.config.user(ctx.author).all()
                mutual = [g.id for g in self.bot.guilds if g.get_member(ctx.author.id)]
                if legacy["date"] == today and mutual == [ctx.guild.id] and not puzzle[2]:
                    day[uid] = legacy
                else:
                    day[uid] = self._new_game(today)
            user_data = day[uid]
        await self.config.user(ctx.author).clear()
        embed = self.build_embed(user_data)
        view = WordleDMView(self, ctx.author.id, puzzle, completed=user_data["completed"])

        try:
            dm_channel = await ctx.author.create_dm()
            await dm_channel.send(
                content=f"Wordle for {ctx.guild.name} • {today} UTC",
                embeds=[embed],
                view=view
            )
            if ctx.interaction:
                await ctx.interaction.response.send_message("I have sent your Wordle game to your DMs!", ephemeral=True)
            else:
                await ctx.send("I have sent your Wordle game to your DMs!")
        except discord.Forbidden:
            error_msg = "Could not send you a DM. Please check your privacy settings to allow DMs from server members."
            if ctx.interaction:
                await ctx.interaction.response.send_message(error_msg, ephemeral=True)
            else:
                await ctx.send(error_msg)

    async def process_guess(self, interaction, user_id, guess, puzzle):
        guild_id, today, revision = puzzle
        guild = self.bot.get_guild(guild_id)
        user = guild and guild.get_member(user_id)
        if not user or interaction.user.id != user_id or await self.bot.cog_disabled_in_guild(self, guild):
            return await interaction.followup.send("Game unavailable.", ephemeral=True)
        group = self.config.guild(guild)
        if await group.validate_word():
            exists = await self.check_word_exists(guess)
            if exists is None:
                return await interaction.followup.send("Dictionary unavailable. Try again later.", ephemeral=True)
            if not exists:
                return await interaction.followup.send("Unknown word.", ephemeral=True)
        async with group.games() as games:
            user_data = games.get(today, {}).get(str(user_id))
            if today != self.get_today_string() or revision != await group.revision() or not user_data:
                return await interaction.followup.send("Puzzle changed. Use /wordle to open the current game.", ephemeral=True)
            if user_data["completed"]:
                return await interaction.followup.send("Already completed.", ephemeral=True)
            secret_word = await group.secret_word()
            if not user_data.get("start_time"):
                user_data["start_time"] = datetime.datetime.now(datetime.timezone.utc).timestamp()
            feedback = self.evaluate_guess(guess, secret_word)
            user_data["guesses"].append(guess)
            user_data["results"].append(feedback)

            current_time = datetime.datetime.now(datetime.timezone.utc).timestamp()

            if guess == secret_word:
                user_data["completed"] = True
                user_data["won"] = True
                user_data["finish_time"] = current_time
            elif len(user_data["guesses"]) >= 6:
                user_data["completed"] = True
                user_data["won"] = False
                user_data["finish_time"] = current_time

        embed = self.build_embed(user_data)
        view = WordleDMView(self, user_id, puzzle, completed=user_data["completed"])

        await interaction.message.edit(embeds=[embed], view=view)
        await interaction.followup.send(f"Guess registered: **{guess}**", ephemeral=True)

        if user_data["completed"] and guild:
            results_channel_id = await self.config.guild(guild).results_channel_id()
            if results_channel_id:
                results_channel = guild.get_channel(results_channel_id)
                if results_channel:
                    member = guild.get_member(user_id)
                    display_name = member.display_name if member else user.name
                    score_str = f"{len(user_data['guesses'])}/6" if user_data["won"] else "X/6"
                    results_text = "\n".join(user_data["results"])
                    
                    public_embed = discord.Embed(
                        title=f"Transport Wordle Result - {display_name}",
                        description=f"Score: {score_str}\n\n{results_text}",
                        color=discord.Color.green() if user_data["won"] else discord.Color.red()
                    )
                    public_embed.set_footer(text=f"Date: {today}")
                    await results_channel.send(embed=public_embed)
