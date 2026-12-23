import discord
from redbot.core import commands, Config
from discord import app_commands
import datetime

def get_edit_distance(s1: str, s2: str) -> int:
    if len(s1) > len(s2):
        s1, s2 = s2, s1
    distances = range(len(s1) + 1)
    for index2, char2 in enumerate(s2):
        new_distances = [index2 + 1]
        for index1, char1 in enumerate(s1):
            if char1 == char2:
                new_distances.append(distances[index1])
            else:
                new_distances.append(1 + min((distances[index1], distances[index1+1], new_distances[-1])))
        distances = new_distances
    return distances[-1]

class ManagerApprovalView(discord.ui.View):
    def __init__(self, cog, interaction: discord.Interaction, channel: discord.TextChannel, answer: str, auto_mark: bool, reg_cd: int, win_cd: int):
        super().__init__(timeout=600)
        self.cog = cog
        self.interaction = interaction
        self.channel = channel
        self.answer = answer
        self.auto_mark = auto_mark
        self.reg_cd = reg_cd
        self.win_cd = win_cd
        self.messages = []

    async def interaction_check(self, interaction):
        member = self.interaction.guild.get_member(interaction.user.id)
        role_id = await self.cog.config.guild(self.interaction.guild).role_manager()
        return member is not None and (member.guild_permissions.administrator or any(r.id == role_id for r in member.roles))

    async def on_timeout(self):
        self.cog.pending_requests.discard(self.interaction.guild.id)
        await self.disable_all()

    async def disable_all(self):
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        for msg in self.messages:
            try:
                await msg.edit(view=self)
            except Exception:
                pass

    @discord.ui.button(label="Allow", style=discord.ButtonStyle.success)
    async def allow(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message("You have approved the guessing session.")
        await self.disable_all()
        await self.cog._open_guessing_channel(self.interaction.guild, self.channel, self.answer, self.auto_mark, self.reg_cd, self.win_cd)
        self.cog.pending_requests.discard(self.interaction.guild.id)
        self.stop()

    @discord.ui.button(label="Deny", style=discord.ButtonStyle.danger)
    async def deny(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message("You have denied the guessing session.")
        await self.disable_all()
        try:
            await self.interaction.user.send("Your request to open the guessing channel was **denied** by a manager.")
        except discord.Forbidden:
            pass
        self.cog.pending_requests.discard(self.interaction.guild.id)
        self.stop()

class Guesses(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        
        self.config = Config.get_conf(self, identifier=9283746150, force_registration=True)
        default_guild = {
            "guess_channel_id": None,
            "session_state": {},
            "role_host": None,
            "role_manager": None,
            "role_probation": None,
            "role_winner": None,
            "role_booster": None,
            "msg_open": "🎯 **A new guessing session has started!**\nCheck out the question posted in <#1331301801927905423> and submit your guesses here!",
            "msg_close": "🛑 **Guessing Closed!**\nThe correct answer was: **{answer}**\nGuessed by: {winner}",
            "msg_duplicate": "{user}, you have already made that guess for this question!",
            "msg_cooldown": "{user}, you are on cooldown! You can guess again in {time}."
        }
        self.config.register_guild(**default_guild)

        self.sessions = {}
        self.pending_requests = set()

    async def red_delete_data_for_the_user(self, *, user_id, **kwargs):
        for session in self.sessions.values():
            session["guesses"].pop(user_id, None)
            session["times"].pop(user_id, None)

    async def cog_load(self):
        self.sessions.clear()
        for guild_id, settings in (await self.config.all_guilds()).items():
            group = self.config.guild_from_id(guild_id)
            session = await group.get_raw("session_state", default=None)
            if session is None:
                legacy = settings.get("active_session")
                session = legacy if isinstance(legacy, dict) else {}
                await group.session_state.set(session)
            await group.clear_raw("active_session")
            if session:
                self.sessions[guild_id] = dict(session, guesses={}, times={})

    async def _open_guessing_channel(self, guild, channel, answer: str, auto_mark: bool, reg_cd: int, win_cd: int):
        async with self.config.guild(guild).session_state.get_lock():
            if guild.id in self.sessions or await self.bot.cog_disabled_in_guild(self, guild):
                return False
            await self._start(guild, channel, answer, auto_mark, reg_cd, win_cd)
            return True

    async def _start(self, guild, channel, answer, auto_mark, reg_cd, win_cd):
        overwrite = channel.overwrites_for(guild.default_role)
        overwrite.send_messages = True
        await channel.set_permissions(guild.default_role, overwrite=overwrite)
        session = dict(answer=answer, auto_mark=auto_mark, regular_cd=reg_cd, winner_cd=win_cd)
        await self.config.guild(guild).session_state.set(session)
        self.sessions[guild.id] = dict(session, guesses={}, times={})

        msg_text = await self.config.guild(guild).msg_open()
        
        embed = discord.Embed(
            description=msg_text,
            color=discord.Color.green()
        )
        footer_text = f"Cooldowns | Regular: {reg_cd}m | Winners: {win_cd}m\nAuto-Marking: {'✅ Enabled' if auto_mark else '❌ Disabled'}"
        embed.set_footer(text=footer_text)
        
        await channel.send(embed=embed)

    async def _close_guessing_channel(self, guild, channel, answer: str, winner: discord.Member = None):

        overwrite = channel.overwrites_for(guild.default_role)
        overwrite.send_messages = False
        await channel.set_permissions(guild.default_role, overwrite=overwrite)
        await self.config.guild(guild).session_state.clear()
        self.sessions.pop(guild.id, None)

        config_data = await self.config.guild(guild).all()
        msg_template = config_data["msg_close"]
        
        winner_text = winner.mention if winner else "No one (or manually closed)"
        msg_text = msg_template.replace("{answer}", answer).replace("{winner}", winner_text)

        embed = discord.Embed(
            description=msg_text,
            color=discord.Color.red()
        )
        await channel.send(embed=embed)

    @app_commands.command(name="guessopen", description="Unlocks the configured guesses channel and links to the question channel.")
    @app_commands.describe(
        answer="The correct answer to the question (required for auto-marking)",
        auto_mark="Automatically react ✅/❌ and close when the answer is guessed?",
        regular_cooldown="Cooldown for regular users (Defaults to 2 Hours)",
        winner_cooldown="Cooldown for previous winners (Defaults to 30 Mins)"
    )
    @app_commands.choices(
        regular_cooldown=[
            app_commands.Choice(name="30 Minutes", value=30),
            app_commands.Choice(name="1 Hour", value=60),
            app_commands.Choice(name="2 Hours", value=120),
            app_commands.Choice(name="4 Hours", value=240),
            app_commands.Choice(name="12 Hours", value=720)
        ],
        winner_cooldown=[
            app_commands.Choice(name="No Cooldown", value=0),
            app_commands.Choice(name="15 Minutes", value=15),
            app_commands.Choice(name="30 Minutes", value=30),
            app_commands.Choice(name="1 Hour", value=60),
            app_commands.Choice(name="2 Hours", value=120)
        ]
    )
    async def guessopen(self, interaction: discord.Interaction, answer: str, auto_mark: bool = True, regular_cooldown: int = 120, winner_cooldown: int = 30):
        if not interaction.guild:
            return await interaction.response.send_message("Use this command in a server.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        config_data = await self.config.guild(guild).all()
        
        if not 1 <= len(answer.strip()) <= 200:
            return await interaction.followup.send("Enter an answer of 1–200 characters.", ephemeral=True)
        if guild.id in self.sessions:
            return await interaction.followup.send("Close the current session first.", ephemeral=True)
        channel_id = config_data["guess_channel_id"]
        if not channel_id:
            return await interaction.followup.send("The guess channel hasn't been configured yet.", ephemeral=True)
        
        channel = guild.get_channel(channel_id)
        if not channel:
            return await interaction.followup.send("The configured guess channel no longer exists.", ephemeral=True)

        user_role_ids = [r.id for r in interaction.user.roles]
        host_role_id = config_data["role_host"]
        probation_role_id = config_data["role_probation"]
        manager_role_id = config_data["role_manager"]

        is_host = host_role_id and host_role_id in user_role_ids
        is_manager = manager_role_id and manager_role_id in user_role_ids
        is_admin = interaction.user.guild_permissions.administrator

        if not (is_host or is_manager or is_admin):
            return await interaction.followup.send("You do not have permission to host a guessing session.", ephemeral=True)

        if probation_role_id in user_role_ids:
            if guild.id in self.pending_requests:
                return await interaction.followup.send("A request is already pending approval from a manager.", ephemeral=True)

            manager_role = guild.get_role(manager_role_id)
            managers = manager_role.members if manager_role else []
            
            if not managers:
                return await interaction.followup.send("You are on probation, but no Managers could be found to approve this.", ephemeral=True)
            
            self.pending_requests.add(guild.id)
            view = ManagerApprovalView(self, interaction, channel, answer, auto_mark, regular_cooldown, winner_cooldown)
            
            for manager in managers:
                try:
                    msg = await manager.send(
                        f"**Approval Required:** {interaction.user.mention} (on probation) wants to open the guesses channel.\n"
                        f"**Answer:** {answer}\n"
                        f"**Auto-Marking:** {'Enabled' if auto_mark else 'Disabled'}\n"
                        f"**Cooldowns:** Regular: {regular_cooldown}m | Winners: {winner_cooldown}m",
                        view=view
                    )
                    view.messages.append(msg)
                except discord.Forbidden:
                    continue

            if not view.messages:
                self.pending_requests.discard(guild.id)
                return await interaction.followup.send("Could not DM any managers. Please ask them to enable DMs.", ephemeral=True)

            return await interaction.followup.send(f"You are on probation. An approval request has been sent to {len(view.messages)} manager(s).", ephemeral=True)

        await self._open_guessing_channel(guild, channel, answer, auto_mark, regular_cooldown, winner_cooldown)
        await interaction.followup.send("Guessing channel unlocked!", ephemeral=True)

    @app_commands.command(name="guessclose", description="Manually locks the guesses channel.")
    @app_commands.describe(answer="Optional: Override the correct answer if you made a typo when opening.")
    async def guessclose(self, interaction: discord.Interaction, answer: str = None):
        if not interaction.guild:
            return await interaction.response.send_message("Use this command in a server.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        config_data = await self.config.guild(guild).all()
        
        user_role_ids = [r.id for r in interaction.user.roles]
        is_host = config_data["role_host"] and config_data["role_host"] in user_role_ids
        is_manager = config_data["role_manager"] and config_data["role_manager"] in user_role_ids
        is_admin = interaction.user.guild_permissions.administrator

        if not (is_host or is_manager or is_admin):
            return await interaction.followup.send("You do not have permission to close the guessing channel.", ephemeral=True)

        channel_id = config_data["guess_channel_id"]
        channel = guild.get_channel(channel_id) if channel_id else None
        
        if not channel:
            return await interaction.followup.send("Could not find the configured guess channel.", ephemeral=True)

        async with self.config.guild(guild).session_state.get_lock():
            session = self.sessions.get(guild.id)
            if not session:
                return await interaction.followup.send("The guessing channel is already closed.", ephemeral=True)
            await self._close_guessing_channel(guild, channel, answer or session["answer"])
        await interaction.followup.send("Guessing channel locked successfully.", ephemeral=True)

    @commands.group(name="guessset")
    @commands.admin_or_permissions(manage_guild=True)
    async def guessset(self, ctx):
        pass

    @guessset.command(name="channel")
    async def guessset_channel(self, ctx, channel: discord.TextChannel):
        await self.config.guild(ctx.guild).guess_channel_id.set(channel.id)
        await ctx.send(f"Guesses channel set to {channel.mention}.")

    @guessset.group(name="role")
    async def guessset_role(self, ctx):
        pass

    @guessset_role.command(name="host")
    async def guessset_role_host(self, ctx, role: discord.Role):
        await self.config.guild(ctx.guild).role_host.set(role.id)
        await ctx.send(f"Host role set to **{role.name}**.")

    @guessset_role.command(name="manager")
    async def guessset_role_manager(self, ctx, role: discord.Role):
        await self.config.guild(ctx.guild).role_manager.set(role.id)
        await ctx.send(f"Manager role set to **{role.name}**.")

    @guessset_role.command(name="probation")
    async def guessset_role_probation(self, ctx, role: discord.Role):
        await self.config.guild(ctx.guild).role_probation.set(role.id)
        await ctx.send(f"Probation role set to **{role.name}**.")

    @guessset_role.command(name="winner")
    async def guessset_role_winner(self, ctx, role: discord.Role):
        await self.config.guild(ctx.guild).role_winner.set(role.id)
        await ctx.send(f"Previous Winner role set to **{role.name}**.")

    @guessset_role.command(name="booster")
    async def guessset_role_booster(self, ctx, role: discord.Role = None):
        val = role.id if role else None
        await self.config.guild(ctx.guild).role_booster.set(val)
        status = f"**{role.name}**" if role else "Discord Native Boosting Status"
        await ctx.send(f"Booster verification set to {status}.")

    @guessset.group(name="msg")
    async def guessset_msg(self, ctx):
        pass

    @guessset_msg.command(name="open")
    async def guessset_msg_open(self, ctx, *, text: str):
        await self.config.guild(ctx.guild).msg_open.set(text)
        await ctx.send("Opening message updated.")
        
    @guessset_msg.command(name="close")
    async def guessset_msg_close(self, ctx, *, text: str):
        await self.config.guild(ctx.guild).msg_close.set(text)
        await ctx.send("Closing message updated. (Hint: Use `{winner}` to show who guessed correctly!)")

    @guessset_msg.command(name="duplicate")
    async def guessset_msg_duplicate(self, ctx, *, text: str):
        await self.config.guild(ctx.guild).msg_duplicate.set(text)
        await ctx.send("Duplicate guess message updated.")

    @guessset_msg.command(name="cooldown")
    async def guessset_msg_cooldown(self, ctx, *, text: str):
        await self.config.guild(ctx.guild).msg_cooldown.set(text)
        await ctx.send("Cooldown message updated.")

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or message.guild is None or message.guild.id not in self.sessions:
            return

        if await self.bot.cog_disabled_in_guild(self, message.guild):
            return
        config_data = await self.config.guild(message.guild).all()
        
        if message.channel.id != config_data["guess_channel_id"]:
            return

        ctx = await self.bot.get_context(message)
        if ctx.valid:
            return

        async with self.config.guild(message.guild).session_state.get_lock():
            session = self.sessions.get(message.guild.id)
            if session:
                await self._guess(message, config_data, session)

    async def _guess(self, message, config_data, session):
        author = message.author
        now = datetime.datetime.now(datetime.timezone.utc)
        guess_text = message.content.lower().strip()

        if not guess_text or len(guess_text) > 201:
            return
        if author.id not in session["guesses"]:
            session["guesses"][author.id] = set()

        if guess_text in session["guesses"][author.id]:
            await message.delete()
            msg_text = config_data["msg_duplicate"].replace("{user}", author.mention)
            await message.channel.send(msg_text, delete_after=10)
            return

        user_role_ids = [r.id for r in author.roles]
        
        is_native_booster = author.premium_since is not None
        custom_booster_id = config_data["role_booster"]
        is_custom_booster = custom_booster_id in user_role_ids if custom_booster_id else False
        is_booster = is_native_booster or is_custom_booster

        is_prev_winner = config_data["role_winner"] in user_role_ids

        cd_minutes = session["winner_cd"] if (is_booster or is_prev_winner) else session["regular_cd"]
        
        if cd_minutes > 0:
            cooldown_time = datetime.timedelta(minutes=cd_minutes)
            last_guess = session["times"].get(author.id)

            if last_guess and (now - last_guess) < cooldown_time:
                remaining = cooldown_time - (now - last_guess)
                minutes, seconds = divmod(int(remaining.total_seconds()), 60)
                hours, minutes = divmod(minutes, 60)
                time_str = f"{hours}h {minutes}m {seconds}s" if hours else f"{minutes}m {seconds}s"
                
                await message.delete()
                msg_text = config_data["msg_cooldown"].replace("{user}", author.mention).replace("{time}", time_str)
                await message.channel.send(msg_text, delete_after=10)
                return

        session["guesses"][author.id].add(guess_text)
        session["times"][author.id] = now
        
        if session["auto_mark"]:
            target_answer = session["answer"].lower().strip()
            
            guess_digits = [c for c in guess_text if c.isdigit()]
            target_digits = [c for c in target_answer if c.isdigit()]
            
            if guess_digits != target_digits:
                is_correct = False
            else:
                guess_masked = "".join('#' if c.isdigit() else c for c in guess_text)
                target_masked = "".join('#' if c.isdigit() else c for c in target_answer)
                
                is_correct = guess_text == target_answer
                if 4 <= len(target_answer) <= 200 and abs(len(guess_text) - len(target_answer)) <= 1:
                    is_correct = get_edit_distance(guess_masked, target_masked) <= 1
            
            if is_correct:
                await self._close_guessing_channel(message.guild, message.channel, session["answer"], winner=author)
                await message.add_reaction("✅")
            else:
                await message.add_reaction("❌")
