from .webroles import RoleService
import csv
import uuid
import io
import asyncio
import discord
from redbot.core import Config, commands
from redbot.core.utils.predicates import MessagePredicate
from redbot.core.utils.chat_formatting import pagify

def round_score(val):
    if not val:
        return val
    val_str = str(val).strip()
    if "/" in val_str:
        parts = val_str.split("/")
        try:
            num = round(float(parts[0].strip()))
            return f"{num} / {parts[1].strip()}"
        except ValueError:
            return val_str
    else:
        try:
            return str(round(float(val_str)))
        except ValueError:
            return val_str


class SearchModal(discord.ui.Modal, title='Search Candidate'):
    search_input = discord.ui.TextInput(
        label='Discord Username',
        placeholder='Enter username to search...',
        style=discord.TextStyle.short
    )

    def __init__(self, view: 'AppReaderView'):
        super().__init__()
        self.view = view

    async def on_submit(self, interaction: discord.Interaction):
        if self.view.is_finished() or not await self.view.interaction_check(interaction):
            return
        query = self.search_input.value.lower()
        for idx, app in enumerate(self.view.applications):
            if query in (app.get("discord_username") or "").lower():
                self.view.current_index = idx
                self.view.current_app_page = 0
                self.view.update_buttons_and_components()
                await interaction.response.edit_message(embed=self.view.get_embed(), view=self.view)
                return
        await interaction.response.send_message(f"Could not find a candidate matching `{query}`.", ephemeral=True)


class AppReaderView(discord.ui.View):
    def __init__(self, department: str, applications, ctx, cog):
        super().__init__(timeout=900)
        self.department = department
        self.applications = applications
        self.ctx = ctx
        self.cog = cog
        self.current_index = 0
        self.current_app_page = 0
        self.message = None
        self.update_buttons_and_components()

    async def interaction_check(self, interaction):
        if interaction.user.id == self.ctx.author.id:
            try:
                return await self.cog._verify_dept_role(self.ctx, self.department)
            except commands.UserFeedbackCheckFailure:
                pass
        await interaction.response.send_message("Reader access required.", ephemeral=True)
        return False

    async def on_timeout(self):
        if self.message:
            for item in self.children:
                item.disabled = True
            try:
                await self.message.edit(content="**⏳ Viewing session ended. Run the command again to continue.**", view=self)
            except discord.HTTPException:
                pass

    def get_app_pages(self):
        app = self.applications[self.current_index]
        pages = []
        current_description = ""
        
        for item in app["q_and_a"]:
            q = item["question"]
            a = item["answer"]
            s = round_score(item.get("score"))
            f = item.get("feedback")
            
            if not a and not s and not f:
                continue
                
            chunk = f"**{q}**\n"
            if a:
                chunk += f"{a}\n"
            if s:
                chunk += f"**Score:** {s}\n"
            if f:
                chunk += f"**Feedback:** {f}\n"
                
            chunk += "\n"
            
            while chunk:
                available = 3900 - len(current_description)
                current_description += chunk[:available]
                chunk = chunk[available:]
                if len(current_description) == 3900:
                    pages.append(current_description.strip())
                    current_description = ""

        if current_description:
            pages.append(current_description.strip())
            
        if not pages:
            pages.append("No answers provided.")
            
        return pages

    def update_buttons_and_components(self):
        self.clear_items()
        
        btn_prev_app = discord.ui.Button(style=discord.ButtonStyle.primary, emoji="⬅️", custom_id="prev_app", disabled=(self.current_index == 0))
        btn_prev_app.callback = self.prev_app
        self.add_item(btn_prev_app)
        
        btn_next_app = discord.ui.Button(style=discord.ButtonStyle.primary, emoji="➡️", custom_id="next_app", disabled=(self.current_index == len(self.applications) - 1))
        btn_next_app.callback = self.next_app
        self.add_item(btn_next_app)

        btn_search = discord.ui.Button(style=discord.ButtonStyle.secondary, emoji="🔍", custom_id="search_app")
        btn_search.callback = self.search_app
        self.add_item(btn_search)
        
        app = self.applications[self.current_index]
        if self.ctx.author.id in app["votes"]:
            btn_vote = discord.ui.Button(style=discord.ButtonStyle.success, label="Voted to Proceed ✅", custom_id="vote_app")
        else:
            btn_vote = discord.ui.Button(style=discord.ButtonStyle.secondary, label="Vote to Proceed 🗳️", custom_id="vote_app")
        btn_vote.callback = self.vote_button
        self.add_item(btn_vote)
        
        if app.get("total_score"):
            btn_release = discord.ui.Button(style=discord.ButtonStyle.success, label="Release Score", emoji="✉️", custom_id="release_score")
            btn_release.callback = self.release_button
            self.add_item(btn_release)

        pages = self.get_app_pages()
        if len(pages) > 1:
            btn_prev_page = discord.ui.Button(style=discord.ButtonStyle.secondary, emoji="⬆", label="Prev Page", custom_id="prev_page", disabled=(self.current_app_page == 0), row=1)
            btn_prev_page.callback = self.prev_page
            self.add_item(btn_prev_page)
            
            btn_next_page = discord.ui.Button(style=discord.ButtonStyle.secondary, emoji="⬇", label="Next Page", custom_id="next_page", disabled=(self.current_app_page == len(pages) - 1), row=1)
            btn_next_page.callback = self.next_page
            self.add_item(btn_next_page)

    async def prev_app(self, interaction: discord.Interaction):
        if interaction.user != self.ctx.author:
            return await interaction.response.send_message("You cannot use these buttons.", ephemeral=True)
        self.current_index -= 1
        self.current_app_page = 0
        self.update_buttons_and_components()
        await interaction.response.edit_message(embed=self.get_embed(), view=self)

    async def next_app(self, interaction: discord.Interaction):
        if interaction.user != self.ctx.author:
            return await interaction.response.send_message("You cannot use these buttons.", ephemeral=True)
        self.current_index += 1
        self.current_app_page = 0
        self.update_buttons_and_components()
        await interaction.response.edit_message(embed=self.get_embed(), view=self)
        
    async def prev_page(self, interaction: discord.Interaction):
        if interaction.user != self.ctx.author:
            return await interaction.response.send_message("You cannot use these buttons.", ephemeral=True)
        self.current_app_page -= 1
        self.update_buttons_and_components()
        await interaction.response.edit_message(embed=self.get_embed(), view=self)

    async def next_page(self, interaction: discord.Interaction):
        if interaction.user != self.ctx.author:
            return await interaction.response.send_message("You cannot use these buttons.", ephemeral=True)
        self.current_app_page += 1
        self.update_buttons_and_components()
        await interaction.response.edit_message(embed=self.get_embed(), view=self)

    async def search_app(self, interaction: discord.Interaction):
        if interaction.user != self.ctx.author:
            return await interaction.response.send_message("You cannot use these buttons.", ephemeral=True)
        await interaction.response.send_modal(SearchModal(self))

    async def vote_button(self, interaction: discord.Interaction):
        if interaction.user != self.ctx.author:
            return await interaction.response.send_message("You cannot use these buttons.", ephemeral=True)
            
        user_id = interaction.user.id
        
        async with self.cog.config.guild(self.ctx.guild).departments() as depts:
            dept_data = depts.get(self.department)
            if not dept_data:
                return await interaction.response.send_message("Department data is missing.", ephemeral=True)
                
            saved_apps = dept_data.get("apps", [])
            max_votes = dept_data.get("max_candidates", 0)
            
            if not saved_apps or self.current_index >= len(saved_apps):
                return await interaction.response.send_message("Application data is out of sync. Please restart the viewer.", ephemeral=True)
            
            selected = self.applications[self.current_index]
            application_id = selected.get("application_id")
            matches = [a for a in saved_apps if (
                a.get("application_id") == application_id if application_id else
                (a.get("discord_username") or "").casefold() == (selected.get("discord_username") or "").casefold()
            )]
            if len(matches) != 1:
                return await interaction.response.send_message("Application data changed. Please restart the viewer.", ephemeral=True)
            target_app = matches[0]
            
            if user_id in target_app["votes"]:
                target_app["votes"].remove(user_id)
            else:
                current_votes = sum(1 for a in saved_apps if user_id in a["votes"])
                if current_votes >= max_votes:
                    return await interaction.response.send_message(f"You have already reached your maximum of {max_votes} votes for this department.", ephemeral=True)
                target_app["votes"].append(user_id)
            
            selected["votes"] = list(target_app["votes"])

        self.update_buttons_and_components()
        await interaction.response.edit_message(embed=self.get_embed(), view=self)

    async def release_button(self, interaction: discord.Interaction):
        if interaction.user != self.ctx.author:
            return await interaction.response.send_message("You cannot use these buttons.", ephemeral=True)
            
        app = self.applications[self.current_index]
        username = app.get("discord_username")
        score = round_score(app.get("total_score"))
        
        if not username or not score:
            return await interaction.response.send_message("This application is missing a valid Discord Username or Total Score.", ephemeral=True)
            
        member = self.ctx.guild.get_member_named(username)
        if not member:
            return await interaction.response.send_message(f"Could not find a user named `{username}` in the `{self.ctx.guild.name}` server.", ephemeral=True)
            
        try:
            custom_msg = await self.cog.config.guild(self.ctx.guild).custom_dm_message()
            embed = discord.Embed(
                title="🎉 Assessment Score Release",
                description=f"Congratulations **{member.display_name}**!\n\n{custom_msg}\n\n**Your Score:** `{score}`",
                color=discord.Color.green()
            )
            await member.send(embed=embed)
            await interaction.response.send_message(f"✅ Successfully sent the score embed to **{member.display_name}**.", ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message(f"❌ Failed to send DM to **{member.display_name}**. They likely have DMs disabled.", ephemeral=True)
        except Exception as e:
            await interaction.response.send_message(f"❌ An error occurred: `{e}`", ephemeral=True)

    def get_embed(self):
        app = self.applications[self.current_index]
        pages = self.get_app_pages()
        
        embed = discord.Embed(
            title=f"Application {self.current_index + 1} of {len(self.applications)} ({self.department.title()})",
            color=discord.Color.blue()
        )
        
        if len(pages) > 1:
            embed.title += f" (Page {self.current_app_page + 1} of {len(pages)})"
        
        if app.get("discord_username"):
            embed.set_author(name=f"User: {app['discord_username']}")
        if app.get("total_score"):
            embed.title += f" | Total Score: {round_score(app['total_score'])}"
        
        embed.description = pages[self.current_app_page]
        return embed


class RankPicker(discord.ui.View):
    def __init__(self, cog, ctx, department, data):
        super().__init__(timeout=180)
        self.cog = cog
        self.ctx = ctx
        self.department = department
        for rank, label in (("chairperson", "Chairperson"), ("deputy", "Deputy manager")):
            role_id = data.get("web_ranks", {}).get(rank)
            current = ctx.guild.get_role(role_id) if role_id else None
            picker = discord.ui.RoleSelect(
                default_values=[current] if current else [],
                placeholder=f"{label}: {current.name if current else 'Unassigned'}",
                min_values=0,
                max_values=1,
            )

            async def select(interaction, field=rank, title=label, menu=picker):
                # Use this interaction's selection, never mutable state on a shared view.
                values = interaction.data.get("values")
                if not isinstance(values, list) or len(values) > 1:
                    return await interaction.response.send_message("Invalid selection.", ephemeral=True)
                role = None
                if values:
                    raw = values[0]
                    if isinstance(raw, str) and raw.isascii() and raw.isdecimal() and len(raw) <= 20:
                        role = self.ctx.guild.get_role(int(raw))
                    if role is None:
                        return await interaction.response.send_message("Role unavailable.", ephemeral=True)
                result = await self.cog.save_rank(self.ctx.guild, self.department, field, role)
                if result is None:
                    menu.placeholder = f"{title}: {role.name if role else 'Unassigned'}"
                    menu.default_values = [role] if role else []
                    await interaction.response.edit_message(view=self)
                else:
                    await interaction.response.send_message(result, ephemeral=True)

            picker.callback = select
            self.add_item(picker)

    async def interaction_check(self, interaction):
        if interaction.guild_id == self.ctx.guild.id and interaction.user.id == self.ctx.author.id:
            try:
                await self.cog.require_rank_admin(self.ctx)
                if await self.ctx.command.can_run(self.ctx, check_all_parents=True):
                    return True
            except commands.CommandError:
                pass
        await interaction.response.send_message("Run the command as an admin to change roles.", ephemeral=True)
        return False


class ScoreMailer(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.web_roles = RoleService(self)
        self.config = Config.get_conf(self, identifier=823479234823, force_registration=True)
        self.config.register_guild(
            departments={}, 
            custom_dm_message="Congratulations for completing the tester application! This score is only part of your application.",
            custom_success_message="Congratulations! Your application has been successful and you will proceed to the next stage.",
            custom_fail_message="Unfortunately, your application was not successful this time. Thank you for your interest."
        )

    async def cog_load(self):
        await self.web_roles.start()

    async def cog_unload(self):
        await self.web_roles.stop()

    async def current_member(self, ctx):
        try:
            member = await ctx.guild.fetch_member(ctx.author.id)
        except discord.HTTPException as exc:
            raise commands.UserFeedbackCheckFailure("Cannot verify server membership.") from exc
        if member.bot or member.pending:
            raise commands.UserFeedbackCheckFailure("Server membership required.")
        return member

    async def require_rank_admin(self, ctx):
        # A command allowlist alone must not grant control of website ranks.
        member = await self.current_member(ctx)
        if not (member.guild_permissions.administrator or await self.bot.is_admin(member)
                or await self.bot.is_owner(member)):
            raise commands.UserFeedbackCheckFailure("Administrator access required.")

    @commands.command()
    @commands.guild_only()
    @commands.admin_or_permissions(administrator=True)
    async def setapprank(self, ctx, department: str, rank: str, role: discord.Role = None):
        """Map chairperson or deputy to a Discord role. Omit role to disable."""
        await self.require_rank_admin(ctx)
        rank = rank.lower()
        if rank not in ("chairperson", "deputy"):
            return await ctx.send("Choose chairperson or deputy. Use setapprole for manager.")
        error = await self.save_rank(ctx.guild, department, rank, role)
        await ctx.send(error or "Website rank updated.")

    async def save_rank(self, guild, department, rank, role):
        if role and (role.is_default() or role.guild.id != guild.id):
            return "Choose a staff role from this server."
        async with self.config.guild(guild).departments() as depts:
            dept = depts.get(department.lower())
            if dept is None:
                return "Set up this department with setapprole first."
            dept.setdefault("web_ranks", {})[rank] = role.id if role else None

    @commands.command()
    @commands.guild_only()
    @commands.admin_or_permissions(administrator=True)
    async def appranks(self, ctx, department: str):
        """Select chairperson and deputy manager roles for this department."""
        await self.require_rank_admin(ctx)
        data = (await self.config.guild(ctx.guild).departments()).get(department.lower())
        if not data:
            return await ctx.send("Set up this department with setapprole first.")
        manager = ctx.guild.get_role(data["role_id"])
        await ctx.send(
            f"**{department}**\nManager: {manager.mention if manager else 'Unassigned'} (setapprole)\n"
            "Choose a role to save it. Clear a selection to remove it.",
            view=RankPicker(self, ctx, department, data),
            allowed_mentions=discord.AllowedMentions.none(),
        )

    async def _verify_dept_role(self, ctx, department: str):
        member = await self.current_member(ctx)
        if await self.bot.is_owner(member) or member.guild_permissions.administrator:
            return True
            
        depts = await self.config.guild(ctx.guild).departments()
        dept_data = depts.get(department.lower())
        
        if not dept_data:
            raise commands.UserFeedbackCheckFailure(f"Department `{department}` has not been set up yet. An admin must run `setapprole` first.")
            
        role_id = dept_data.get("role_id")
        if role_id and role_id != ctx.guild.id and member.get_role(role_id):
            return True
            
        raise commands.UserFeedbackCheckFailure(f"You do not have the required role to access the `{department}` department.")

    @commands.command()
    @commands.guild_only()
    @commands.admin_or_permissions(administrator=True)
    async def setapprole(self, ctx, department: str, role: discord.Role):
        await self.require_rank_admin(ctx)
        if role.is_default() or role.guild.id != ctx.guild.id:
            return await ctx.send("Choose a staff role from this server.")
        dept_key = department.lower()
        async with self.config.guild(ctx.guild).departments() as depts:
            if dept_key not in depts:
                depts[dept_key] = {
                    "role_id": role.id,
                    "apps": [],
                    "csv_text": "",
                    "max_candidates": 0,
                    "manual_success": []
                }
            else:
                depts[dept_key]["role_id"] = role.id
                
        await ctx.send(f"✅ The application reader role for **{department}** has been set to **{role.name}**.")

    @commands.command()
    @commands.guild_only()
    @commands.admin_or_permissions(administrator=True)
    async def setdmmsg(self, ctx, *, message: str):
        await self.config.guild(ctx.guild).custom_dm_message.set(message)
        await ctx.send(f"✅ The custom score DM message has been updated to:\n> {message}")

    @commands.command()
    @commands.guild_only()
    @commands.admin_or_permissions(administrator=True)
    async def setsuccessmsg(self, ctx, *, message: str):
        await self.config.guild(ctx.guild).custom_success_message.set(message)
        await ctx.send(f"✅ The custom successful candidate DM message has been updated to:\n> {message}")

    @commands.command()
    @commands.guild_only()
    @commands.admin_or_permissions(administrator=True)
    async def setfailmsg(self, ctx, *, message: str):
        await self.config.guild(ctx.guild).custom_fail_message.set(message)
        await ctx.send(f"✅ The custom failed candidate DM message has been updated to:\n> {message}")

    @commands.command()
    @commands.guild_only()
    async def uploadapps(self, ctx, department: str, max_candidates: int):
        await self._verify_dept_role(ctx, department)
        
        if max_candidates <= 0:
            return await ctx.send("The maximum number of candidates must be at least 1.")
            
        if not ctx.message.attachments:
            return await ctx.send("Please attach a `.csv` file to your message.")

        attachment = ctx.message.attachments[0]
        if not attachment.filename.endswith('.csv'):
            return await ctx.send("The attached file must be a CSV.")

        try:
            file_bytes = await attachment.read()
            text = file_bytes.decode('utf-8-sig') 
        except Exception as e:
            return await ctx.send(f"Failed to read the file. Error: `{e}`")
        
        reader = csv.reader(io.StringIO(text))
        
        try:
            headers = next(reader)
        except StopIteration:
            return await ctx.send("The CSV file is empty.")
            
        discord_col = 0
        score_col = -1
        
        for idx, header in enumerate(headers):
            h_lower = header.lower()
            if "discord username" in h_lower and not header.endswith("[Score]") and not header.endswith("[Feedback]"):
                discord_col = idx
            elif "total score" in h_lower:
                score_col = idx

        applications = []
        for row in reader:
            discord_username = row[discord_col].strip() if len(row) > discord_col else ""
            total_score = row[score_col].strip() if score_col != -1 and len(row) > score_col else None
            
            col_map = {}
            for idx, header in enumerate(headers):
                if header.lower() in ["username", "email", "email address"]:
                    continue 
                    
                val = row[idx].strip() if idx < len(row) else ""
                
                is_score = header.endswith("[Score]")
                is_feedback = header.endswith("[Feedback]")
                
                if is_score:
                    base_q = header[:header.rfind("[Score]")].strip()
                elif is_feedback:
                    base_q = header[:header.rfind("[Feedback]")].strip()
                else:
                    base_q = header.strip()
                    
                if base_q not in col_map:
                    col_map[base_q] = {"question": base_q, "answer": None, "score": None, "feedback": None}
                    
                if is_score:
                    if val and val not in ["-- / 0", "-"]:
                        col_map[base_q]["score"] = val
                elif is_feedback:
                    if val:
                        col_map[base_q]["feedback"] = val
                else:
                    if val:
                        col_map[base_q]["answer"] = val
                        
            app_data = list(col_map.values())
            if any(item["answer"] for item in app_data):
                applications.append({
                    "application_id": uuid.uuid4().hex,
                    "discord_username": discord_username,
                    "total_score": total_score,
                    "q_and_a": app_data,
                    "votes": [] 
                })
                
        if not applications:
            return await ctx.send("No valid applications found in the CSV.")

        dept_key = department.lower()
        await self._verify_dept_role(ctx, department)
        async with self.config.guild(ctx.guild).departments() as depts:
            if dept_key not in depts:
                return await ctx.send(f"Department `{department}` is not set up.")
            depts[dept_key]["apps"] = applications
            depts[dept_key]["csv_text"] = text
            depts[dept_key]["max_candidates"] = max_candidates
            depts[dept_key]["manual_success"] = []
        
        await ctx.send(f"Successfully loaded {len(applications)} applications for **{department}**. Readers can vote for up to {max_candidates} candidates to proceed.")

    @commands.command()
    @commands.guild_only()
    async def replaceapps(self, ctx, department: str):
        await self._verify_dept_role(ctx, department)
        dept_key = department.lower()
        
        depts = await self.config.guild(ctx.guild).departments()
        if dept_key not in depts or not depts[dept_key].get("apps"):
            return await ctx.send(f"No applications currently exist for `{department}` to replace. Please use `uploadapps` first.")
            
        old_apps = depts[dept_key]["apps"]
            
        if not ctx.message.attachments:
            return await ctx.send("Please attach your updated `.csv` file to your message.")

        attachment = ctx.message.attachments[0]
        if not attachment.filename.endswith('.csv'):
            return await ctx.send("The attached file must be a CSV.")

        try:
            file_bytes = await attachment.read()
            text = file_bytes.decode('utf-8-sig') 
        except Exception as e:
            return await ctx.send(f"Failed to read the file. Error: `{e}`")
        
        reader = csv.reader(io.StringIO(text))
        
        try:
            headers = next(reader)
        except StopIteration:
            return await ctx.send("The CSV file is empty.")
            
        discord_col = 0
        score_col = -1
        
        for idx, header in enumerate(headers):
            h_lower = header.lower()
            if "discord username" in h_lower and not header.endswith("[Score]") and not header.endswith("[Feedback]"):
                discord_col = idx
            elif "total score" in h_lower:
                score_col = idx

        applications = []
        preserved_votes = 0
        valid_app_index = 0
        
        for row in reader:
            discord_username = row[discord_col].strip() if len(row) > discord_col else ""
            total_score = row[score_col].strip() if score_col != -1 and len(row) > score_col else None
            
            col_map = {}
            for idx, header in enumerate(headers):
                if header.lower() in ["username", "email", "email address"]:
                    continue 
                    
                val = row[idx].strip() if idx < len(row) else ""
                
                is_score = header.endswith("[Score]")
                is_feedback = header.endswith("[Feedback]")
                
                if is_score:
                    base_q = header[:header.rfind("[Score]")].strip()
                elif is_feedback:
                    base_q = header[:header.rfind("[Feedback]")].strip()
                else:
                    base_q = header.strip()
                    
                if base_q not in col_map:
                    col_map[base_q] = {"question": base_q, "answer": None, "score": None, "feedback": None}
                    
                if is_score:
                    if val and val not in ["-- / 0", "-"]:
                        col_map[base_q]["score"] = val
                elif is_feedback:
                    if val:
                        col_map[base_q]["feedback"] = val
                else:
                    if val:
                        col_map[base_q]["answer"] = val
                        
            app_data = list(col_map.values())
            if any(item["answer"] for item in app_data):
                transferred_votes = []
                matching_apps = [a for a in old_apps if (a.get("discord_username") or "").casefold() == discord_username.casefold()]
                previous = matching_apps[0] if len(matching_apps) == 1 and discord_username else {}
                transferred_votes = list(previous.get("votes", []))
                preserved_votes += len(transferred_votes)
                    
                applications.append({
                    "discord_username": discord_username,
                    "total_score": total_score,
                    "q_and_a": app_data,
                    "application_id": previous.get("application_id") or uuid.uuid4().hex,
                    "votes": transferred_votes 
                })
                valid_app_index += 1
                
        if not applications:
            return await ctx.send("No valid applications found in the CSV.")

        await self._verify_dept_role(ctx, department)
        async with self.config.guild(ctx.guild).departments() as dept_config:
            dept_config[dept_key]["apps"] = applications
            dept_config[dept_key]["csv_text"] = text
        
        msg = f"✅ Successfully replaced **{len(applications)}** applications for **{department}** while preserving **{preserved_votes}** votes matched by candidate username."
        new_apps_count = max(0, len(applications) - len(old_apps))
        if new_apps_count > 0:
            msg += f"\n➕ Added **{new_apps_count}** new applications from the bottom rows."
            
        await ctx.send(msg)

    @commands.command()
    @commands.guild_only()
    async def readapps(self, ctx, department: str, sort: str = None):
        await self._verify_dept_role(ctx, department)
        dept_key = department.lower()
        depts = await self.config.guild(ctx.guild).departments()
        
        apps = depts.get(dept_key, {}).get("apps", [])
        if not apps:
            return await ctx.send(f"No applications have been uploaded for `{department}` yet.")

        apps_to_read = list(apps)

        if sort and sort.lower() in ["score", "highest", "best"]:
            def get_sort_score(app):
                val = app.get("total_score")
                if not val:
                    return -9999.0
                try:
                    if "/" in str(val):
                        return float(str(val).split("/")[0].strip())
                    return float(str(val).strip())
                except ValueError:
                    return -9999.0

            apps_to_read.sort(key=get_sort_score, reverse=True)

        view = AppReaderView(dept_key, apps_to_read, ctx, self)
        try:
            msg = await ctx.author.send(embed=view.get_embed(), view=view)
            view.message = msg
            await ctx.message.add_reaction("✅")
        except discord.Forbidden:
            await ctx.send("I cannot DM you. Please make sure your server DMs are turned on.")

    @commands.command()
    @commands.guild_only()
    async def rankcandidates(self, ctx, department: str):
        await self._verify_dept_role(ctx, department)
        dept_key = department.lower()
        depts = await self.config.guild(ctx.guild).departments()
        
        apps = depts.get(dept_key, {}).get("apps", [])
        if not apps:
            return await ctx.send(f"No applications have been uploaded for `{department}` yet.")

        ranked_apps = [app for app in apps if len(app["votes"]) > 0]
        
        if not ranked_apps:
            return await ctx.send("No votes have been cast yet.")
            
        ranked_apps.sort(key=lambda x: len(x["votes"]), reverse=True)
        
        lines = [f"### 🏆 **{department.title()} Candidate Rankings (Voted to Proceed)**"]
        for i, app in enumerate(ranked_apps, 1):
            username = app.get("discord_username") or "Unknown User"
            votes = len(app["votes"])
            
            member = ctx.guild.get_member_named(username)
            if member:
                status = f"✅ `ID: {member.id}`"
            else:
                status = "❌ `Not found in server`"
                
            lines.append(f"**{i}.** {username} · **{votes}** vote(s) | {status}")
            
        text = "\n".join(lines)
        for page in pagify(text):
            await ctx.send(page)

    @commands.command()
    @commands.guild_only()
    async def addsuccess(self, ctx, department: str, user: discord.Member):
        await self._verify_dept_role(ctx, department)
        dept_key = department.lower()
        
        async with self.config.guild(ctx.guild).departments() as depts:
            if dept_key not in depts or not depts[dept_key].get("apps"):
                return await ctx.send(f"No applications have been uploaded for `{department}` yet.")
                
            manual = depts[dept_key].setdefault("manual_success", [])
            if user.id not in manual:
                manual.append(user.id)
                
        await ctx.send(f"✅ **{user.display_name}** (`{user.id}`) has been manually added to the successful candidates list for **{department}**.")

    @commands.command()
    @commands.guild_only()
    async def removesuccess(self, ctx, department: str, user: discord.Member):
        await self._verify_dept_role(ctx, department)
        dept_key = department.lower()
        
        async with self.config.guild(ctx.guild).departments() as depts:
            if dept_key not in depts or not depts[dept_key].get("apps"):
                return await ctx.send(f"No applications have been uploaded for `{department}` yet.")
                
            manual = depts[dept_key].setdefault("manual_success", [])
            if user.id in manual:
                manual.remove(user.id)
                await ctx.send(f"✅ **{user.display_name}** (`{user.id}`) has been removed from the manual successful candidates list for **{department}**.")
            else:
                await ctx.send(f"❌ **{user.display_name}** is not in the manual successful candidates list for **{department}**.")

    @commands.command()
    @commands.guild_only()
    async def mailresults(self, ctx, department: str):
        await self._verify_dept_role(ctx, department)
        dept_key = department.lower()
        depts = await self.config.guild(ctx.guild).departments()
        
        dept_data = depts.get(dept_key, {})
        apps = dept_data.get("apps", [])
        
        if not apps:
            return await ctx.send(f"No applications have been uploaded for `{department}` yet.")

        role_id = dept_data.get("role_id")
        if not role_id:
            return await ctx.send("The application reader role hasn't been set up for this department yet. Use `setapprole`.")
            
        role = ctx.guild.get_role(role_id)
        if not role:
            return await ctx.send("The configured reader role no longer exists in this server.")

        readers = [m for m in role.members if not m.bot]
        reader_count = len(readers)
        
        if reader_count == 0:
            await ctx.send("⚠ Warning: Nobody currently has the application reader role. Only manually added users will pass.")

        manual_success = dept_data.get("manual_success", [])
        
        successful_dms = []
        failed_dms = []
        not_found = []

        for app in apps:
            username = (app.get("discord_username") or "").strip()
            if not username or username.lower() in ["username", "user", "name"]:
                continue
                
            member = ctx.guild.get_member_named(username)
            if not member:
                not_found.append(username)
                continue
                
            is_successful = False
            
            if reader_count > 0 and len(app["votes"]) >= reader_count:
                is_successful = True
                
            if member.id in manual_success or str(member.id) in manual_success or username.lower() in manual_success:
                is_successful = True
                
            if is_successful and member not in successful_dms:
                successful_dms.append(member)
            elif not is_successful and member not in failed_dms:
                failed_dms.append(member)
                
        failed_dms = [m for m in failed_dms if m not in successful_dms]

        if not successful_dms and not failed_dms:
            return await ctx.send("Could not find any matching users in this server to send results to.")

        preview_lines = [f"## **{department.title()} Results Preview**"]
        if successful_dms:
            preview_lines.append("### 🟢 **Successful Candidates (Accepted):**")
            for m in successful_dms:
                preview_lines.append(f"• **{m.display_name}** (`{m.name}`)")
                
        if failed_dms:
            preview_lines.append("\n### 🔴 **Unsuccessful Candidates (Rejected):**")
            for m in failed_dms:
                preview_lines.append(f"• **{m.display_name}** (`{m.name}`)")
                
        if not_found:
            preview_lines.append("\n### ⚠️ **Users NOT found (Skipping):**")
            for un in not_found:
                preview_lines.append(f"• `{un}`")

        preview_text = "\n".join(preview_lines)
        for page in pagify(preview_text):
            await ctx.send(page)

        await ctx.send(f"\n**Do you want to proceed with sending these result DMs?** (Type `yes` to send, `no` to cancel)\n*Success message count:* **{len(successful_dms)}** | *Fail message count:* **{len(failed_dms)}**")

        pred = MessagePredicate.yes_or_no(ctx)
        try:
            await self.bot.wait_for("message", check=pred, timeout=60.0)
        except asyncio.TimeoutError:
            return await ctx.send("You took too long to respond. Action cancelled.")
            
        if not pred.result:
            return await ctx.send("Action cancelled. No DMs were sent.")

        await self._verify_dept_role(ctx, department)
        msg = await ctx.send("Sending Result DMs... Please wait. ⏳")
        successful_sent = 0
        failed_sent = 0
        dm_errors = 0
        
        success_msg_text = await self.config.guild(ctx.guild).custom_success_message()
        fail_msg_text = await self.config.guild(ctx.guild).custom_fail_message()

        for member in successful_dms:
            try:
                embed = discord.Embed(
                    title="🎉 Application Successful",
                    description=f"Hello **{member.display_name}**,\n\n{success_msg_text}",
                    color=discord.Color.green()
                )
                await member.send(embed=embed)
                successful_sent += 1
                await asyncio.sleep(1.5)
            except discord.HTTPException:
                dm_errors += 1

        for member in failed_dms:
            try:
                embed = discord.Embed(
                    title="📝 Application Status",
                    description=f"Hello **{member.display_name}**,\n\n{fail_msg_text}",
                    color=discord.Color.red()
                )
                await member.send(embed=embed)
                failed_sent += 1
                await asyncio.sleep(1.5)
            except discord.HTTPException:
                dm_errors += 1

        await msg.edit(content=f"✅ **Done!**\nSuccessfully sent **{successful_sent}** acceptance DMs and **{failed_sent}** rejection DMs.\nFailed to send **{dm_errors}** DMs (users likely have DMs disabled).")

    @commands.command()
    @commands.guild_only()
    async def mailscores(self, ctx, department: str):
        await self._verify_dept_role(ctx, department)
        dept_key = department.lower()
        depts = await self.config.guild(ctx.guild).departments()
        
        csv_text = depts.get(dept_key, {}).get("csv_text")
        if not csv_text:
            return await ctx.send(f"No applications have been uploaded for `{department}` yet.")

        reader = csv.reader(io.StringIO(csv_text))
        
        try:
            headers = next(reader)
        except StopIteration:
            return await ctx.send("The CSV file is empty.")
            
        discord_col = 0
        score_col = -1
        
        for idx, header in enumerate(headers):
            h_lower = header.lower()
            if "discord username" in h_lower and not header.endswith("[Score]") and not header.endswith("[Feedback]"):
                discord_col = idx
            elif "total score" in h_lower:
                score_col = idx
                
        if score_col == -1:
            return await ctx.send(f"The applications for `{department}` do not contain a Total Score column.")
                
        pending_dms = []
        not_found = []
        
        for row in reader:
            if len(row) <= max(discord_col, score_col):
                continue
                
            username = row[discord_col].strip()
            raw_score = row[score_col].strip()
            
            if not username or not raw_score or username.lower() in ["username", "user", "name"] or raw_score.lower() in ["score", "result"]:
                continue
                
            score = round_score(raw_score)
            member = ctx.guild.get_member_named(username)
            if not member:
                not_found.append((username, score))
            else:
                pending_dms.append((member, score))
                
        if not pending_dms:
            return await ctx.send("Could not find any matching users in this server with valid scores.")
            
        preview_lines = [f"### 📨 **Users to DM ({department.title()}):**"]
        for member, score in pending_dms:
            preview_lines.append(f"• **{member.display_name}** (`{member.name}`) - Score: {score}")
            
        if not_found:
            preview_lines.append("\n### ⚠️ **Users NOT found (Will be skipped):**")
            for un, sc in not_found:
                preview_lines.append(f"• `{un}` - Score: {sc}")
                
        preview_text = "\n".join(preview_lines)
        
        for page in pagify(preview_text):
            await ctx.send(page)
            
        await ctx.send("\n**Do you want to proceed with sending these DMs?** (Type `yes` to send, `no` to cancel)")
        
        pred = MessagePredicate.yes_or_no(ctx)
        try:
            await self.bot.wait_for("message", check=pred, timeout=60.0)
        except asyncio.TimeoutError:
            return await ctx.send("You took too long to respond. Action cancelled.")
            
        if not pred.result:
            return await ctx.send("Action cancelled. No DMs were sent.")
            
        await self._verify_dept_role(ctx, department)
        msg = await ctx.send("Sending DMs... Please wait. ⏳")
        successful = 0
        failed = 0
        
        custom_msg = await self.config.guild(ctx.guild).custom_dm_message()
        
        for member, score in pending_dms:
            try:
                embed = discord.Embed(
                    title="🎉 Assessment Score Release",
                    description=f"Congratulations **{member.display_name}**!\n\n{custom_msg}\n\n**Your Score:** `{score}`",
                    color=discord.Color.green()
                )
                await member.send(embed=embed)
                successful += 1
                await asyncio.sleep(1)
            except discord.Forbidden:
                failed += 1
            except discord.HTTPException:
                failed += 1
                
        await msg.edit(content=f"✅ **Done!**\nSuccessfully sent **{successful}** DMs.\nFailed to send **{failed}** DMs (users likely have DMs disabled).")
