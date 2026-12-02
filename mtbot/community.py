# SPDX-License-Identifier: Apache-2.0
"""Community manager: welcomes and interest roles, the weekly rhythm, standups, contributor roles, follow-ups on
unanswered help posts, issues from conversations, and answer votes."""
import asyncio
import datetime as dt
import logging
import re
import secrets
import time

import discord
from discord import app_commands
from discord.ext import tasks

from . import config as C
from .knowledge import DOWN, UP
from .moderation import moderation_live
from .prompts import BUILDING_THREAD, ISSUE_PROMPT, ROLE_PICKER, WELCOME
from .text import (BudgetRefused, clean_question, first_json, fit_issue_url, is_mod, is_unanswered, mentions_bot,
                   quote, safe_answer, utc_now, week_key)

log = logging.getLogger("mtbot")
esc = discord.utils.escape_markdown


class InterestView(discord.ui.View):
    """Role buttons. Persistent: fixed custom ids and no timeout, so old welcome messages keep working."""

    def __init__(self):
        super().__init__(timeout=None)
        for name, role_id in C.INTEREST_ROLES.items():
            button = discord.ui.Button(label=name, style=discord.ButtonStyle.secondary,
                                       custom_id=f"interest:{role_id}")
            button.callback = self.toggle(role_id)
            self.add_item(button)

    @staticmethod
    def toggle(role_id: int):
        async def callback(interaction: discord.Interaction):
            member, guild = interaction.user, interaction.guild
            role = guild.get_role(role_id) if guild else None
            if role is None or not isinstance(member, discord.Member):
                await interaction.response.send_message("That role isn't available right now.", ephemeral=True)
                return
            if not moderation_live(utc_now()):  # logging-only phase: the bot changes no one's roles yet
                log.info("would toggle role %s for %s", role_id, member.id)
                await interaction.response.send_message("Thanks! Role picking opens in a couple of days; I'll have "
                                                        "it ready then. Meanwhile, every channel is open to you.",
                                                        ephemeral=True)
                return
            try:
                if role in member.roles:
                    await member.remove_roles(role, reason="interest picker")
                    text = f"Removed **{role.name}**."
                else:
                    await member.add_roles(role, reason="interest picker")
                    text = f"Added **{role.name}**. {C.INTEREST_TIPS.get(role_id, '')}"
            except discord.HTTPException:
                text = "I couldn't change that role just now. Try again in a minute."
            await interaction.response.send_message(text, ephemeral=True)
        return callback


class CommunityMixin:
    def init_community(self):
        self.joiners: list[discord.Member] = []
        self.heartbeat_hook: discord.Webhook | None = None
        self.verify_times: dict[int, list[float]] = {}
        self.verify_all: list[float] = []

    # ---- welcomes --------------------------------------------------------------------------------------------------

    async def welcome(self, member: discord.Member):
        if len(self.joiners) < 500:  # a raid can't grow this without bound; the rest still see the rules
            self.joiners.append(member)

    @tasks.loop(minutes=2)
    async def welcome_batch(self):
        """One welcome for everyone who joined in the last two minutes: a raid gets a few messages, not hundreds."""
        await self.wait_until_ready()
        guild = self.get_guild(C.GUILD_ID)
        batch, self.joiners = self.joiners[:10], self.joiners[10:]
        batch = [m for m in batch if guild and guild.get_member(m.id)]  # skip people who already left
        if not batch:
            return
        try:
            await self.get_channel(C.INTRO_CHANNEL).send(
                WELCOME.format(mention=", ".join(m.mention for m in batch), general=C.GENERAL_CHANNEL)
                + "\n\n" + ROLE_PICKER, view=InterestView(), allowed_mentions=discord.AllowedMentions(users=batch))
        except Exception:
            log.exception("welcome failed")

    # ---- slash commands --------------------------------------------------------------------------------------------

    def register_commands(self):
        guild = discord.Object(C.GUILD_ID)

        @self.tree.command(name="roles", description="Pick what you're into", guild=guild)
        async def roles(interaction: discord.Interaction):
            await interaction.response.send_message(ROLE_PICKER, view=InterestView(), ephemeral=True)

        @self.tree.command(name="link", description="Link your GitHub account: merged pull requests earn "
                                                    "Trusted Contributor", guild=guild)
        @app_commands.describe(github="Your GitHub username")
        async def link(interaction: discord.Interaction, github: str):
            await self.cmd_link(interaction, github)

        @self.tree.command(name="verify", description="Finish linking your GitHub account", guild=guild)
        async def verify(interaction: discord.Interaction):
            await self.cmd_verify(interaction)

        @self.tree.command(name="issue", description="Turn this conversation into a GitHub issue you can file",
                           guild=guild)
        @app_commands.describe(repo="Which repository")
        async def issue(interaction: discord.Interaction, repo: str):
            await self.cmd_issue(interaction, repo)

        @issue.autocomplete("repo")
        async def repo_choices(interaction: discord.Interaction, current: str):
            return [app_commands.Choice(name=r, value=r) for r in self.repo_names if current.lower() in r.lower()][:25]

    async def cmd_link(self, interaction: discord.Interaction, github: str):
        login = github.strip().removeprefix("@")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", login):
            await interaction.response.send_message("That doesn't look like a GitHub username.", ephemeral=True)
            return
        if self.store.login_taken(login, interaction.user.id):
            await interaction.response.send_message(
                f"That GitHub account is already linked to another member. If it's yours, say so in "
                f"<#{C.APPEALS_CHANNEL}>.", ephemeral=True)
            return
        code = "mtribe-" + secrets.token_hex(4)
        self.store.start_link(interaction.user.id, login, code)
        await interaction.response.send_message(
            f"Add `{code}` anywhere in your GitHub profile bio (github.com/settings/profile), then run `/verify`. "
            f"You can remove it again afterwards.", ephemeral=True)

    async def cmd_verify(self, interaction: discord.Interaction):
        uid = interaction.user.id
        row = self.store.link(uid)
        if not row:
            await interaction.response.send_message("Run `/link` with your GitHub username first.", ephemeral=True)
            return
        login, code, verified = row
        # Each /verify costs unauthenticated GitHub calls shared by the whole bot (60 an hour, searches 10 a minute).
        now = time.monotonic()
        mine = [t for t in self.verify_times.get(uid, []) if now - t < 86400]
        self.verify_all = [t for t in self.verify_all if now - t < 3600]
        if (mine and now - mine[-1] < 60) or len(mine) >= 5 or len(self.verify_all) >= 20:
            await interaction.response.send_message("Give it a minute and try again: `/verify` works once a "
                                                    "minute, a few times a day.", ephemeral=True)
            return
        self.verify_times[uid] = mine + [now]
        self.verify_all.append(now)
        await interaction.response.defer(ephemeral=True)
        try:
            if verified is None:
                user = await self.gh_json(f"/users/{login}")
                if code not in (user.get("bio") or ""):
                    await interaction.followup.send(f"I can't see `{code}` in the bio of github.com/{login} yet. "
                                                    f"Save your profile and try again in a minute.", ephemeral=True)
                    return
                if self.store.login_taken(login, uid):
                    await interaction.followup.send("That GitHub account was just linked by someone else.",
                                                    ephemeral=True)
                    return
                self.store.verify_link(uid)
            granted = await self.grant_if_contributor(uid, login)
        except Exception:
            log.exception("verify failed")
            await interaction.followup.send("I couldn't reach GitHub just now. Try again in a few minutes.",
                                            ephemeral=True)
            return
        await interaction.followup.send(
            f"Linked to github.com/{login}. " + ("You're a **Trusted Contributor**. Thank you! 🎉" if granted else
            f"When one of your pull requests to {C.GH_ORG} is merged, you'll get the Trusted Contributor role."),
            ephemeral=True)

    async def grant_if_contributor(self, uid: int, login: str) -> bool:
        guild = self.get_guild(C.GUILD_ID)
        member = guild.get_member(uid) if guild else None
        role = discord.utils.get(guild.roles, name=C.TRUSTED_ROLE_NAME) if guild else None
        if member is None or role is None:
            return False
        if role in member.roles:
            return True
        if self.store.get(f"granted:{uid}"):
            return False  # granted before and since taken away by a person: never given back automatically
        found = await self.gh_json(f"/search/issues?q=org:{C.GH_ORG}+is:pr+is:merged+author:{login}&per_page=1")
        if not found.get("total_count"):
            return False
        if not moderation_live(utc_now()):  # logging-only phase: no role changes
            log.info("would grant %s to %s (GitHub %s)", C.TRUSTED_ROLE_NAME, uid, login)
            return False
        await member.add_roles(role, reason=f"merged pull request by GitHub user {login}")
        self.store.put(f"granted:{uid}", "1")
        self.store.bump(week_key(utc_now().date()), "trusted")
        pr = found["items"][0]
        try:
            await self.get_channel(C.SHOWCASE_CHANNEL).send(
                f"🎉 {member.mention} is now a **Trusted Contributor**: their pull request "
                f"[{esc(pr['title'][:100])}](<{pr['html_url']}>) was merged. Thank you for building this with us!",
                allowed_mentions=discord.AllowedMentions(users=[member]))
        except Exception:
            log.exception("contributor shout-out failed")
        return True

    @tasks.loop(hours=6)
    async def contributors(self):
        await self.wait_until_ready()
        # shortcut: one unauthenticated search per linked member every 6 h (search allows 10 a minute);
        # past a few hundred linked members, use a GitHub token or an org webhook instead.
        for uid, login in self.store.verified_links():
            try:
                await self.grant_if_contributor(uid, login)
            except Exception:
                log.exception("contributor check failed for %s", login)
            await asyncio.sleep(7)

    async def cmd_issue(self, interaction: discord.Interaction, repo: str):
        if repo not in self.repo_names:
            await interaction.response.send_message("Pick a repository from the list.", ephemeral=True)
            return
        channel = interaction.channel
        if channel is None or getattr(channel, "type", None) is discord.ChannelType.private_thread or \
                not channel.permissions_for(interaction.guild.default_role).view_channel:
            await interaction.response.send_message("I only work with public channels.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        msgs = [m async for m in channel.history(limit=30) if not m.author.bot and m.content]
        convo = "\n".join(f"[{i}] {clean_question(m.content, 0, 0)}" for i, m in enumerate(reversed(msgs), 1))
        try:
            out = await self.llm("assist", interaction.user.id, C.ANSWER_MODEL, ISSUE_PROMPT.format(repo=repo),
                                 convo[-6000:], 700)
        except BudgetRefused:
            await interaction.followup.send("You've used today's AI help. Try again tomorrow.", ephemeral=True)
            return
        except Exception:
            log.exception("issue draft failed")
            await interaction.followup.send("The AI didn't answer. Try again in a minute.", ephemeral=True)
            return
        d = first_json(out)
        title, body = safe_answer(str(d.get("title", ""))).strip(), safe_answer(str(d.get("body", ""))).strip()
        if not title:
            await interaction.followup.send("I couldn't make an issue out of this conversation.", ephemeral=True)
            return
        body += f"\n\n_Drafted from a Music Tribe Discord conversation: {channel.jump_url}_"
        url = fit_issue_url(repo, title, body)  # the link must fit in one Discord message
        await interaction.followup.send(f"Here's a draft issue for **{repo}**. Check it, edit anything, then submit "
                                        f"it from your own GitHub account:\n<{url}>", ephemeral=True)

    # ---- weekly rhythm ---------------------------------------------------------------------------------------------

    async def post_once(self, key: str, channel_id: int, text: str) -> discord.Message | None:
        """Post at most once per key; marked done only after it was delivered."""
        if self.store.get(key):
            return None
        try:
            msg = await self.get_channel(channel_id).send(text, suppress_embeds=True)
        except Exception:
            log.exception("post %s failed", key)
            return None
        self.store.put(key, "1")
        return msg

    @tasks.loop(minutes=30)
    async def rhythm(self):
        """Mondays from 09:00 UTC: the "what are you building" thread and this week's good first issues."""
        await self.wait_until_ready()
        now = utc_now()
        if now.weekday() != 0 or now.hour < 9:
            return
        week = week_key(now.date())
        msg = await self.post_once(f"building:{week}", C.SHOWCASE_CHANNEL, BUILDING_THREAD)
        if msg:
            try:
                await msg.create_thread(name=f"What are you building? {now:%Y-%m-%d}", auto_archive_duration=10080)
            except Exception:
                log.exception("building thread failed")
        if self.good_first:
            lines = "\n".join(f"- **{esc(repo)}**: [{esc(title[:100])}](<{url}>)"
                              for repo, title, url in self.good_first[:5])
            await self.post_once(f"good-first:{week}", C.CONTRIB_CHANNEL,
                                 f"**Good first issues this week**: small, well defined, a great way in.\n{lines}\n"
                                 f"Stuck? Ask here. Once your pull request is merged, `/link` your GitHub account and "
                                 f"you'll get the Trusted Contributor role.")

    @tasks.loop(minutes=30)
    async def standup(self):
        """Keeps the next Saturday 18:00 UTC standup scheduled and reminds #general an hour before."""
        await self.wait_until_ready()
        guild, now = self.get_guild(C.GUILD_ID), utc_now()
        if guild is None:
            return
        try:
            events = [e for e in await guild.fetch_scheduled_events()
                      if e.name.lower().startswith("community standup") and e.start_time > now]
            if not events:
                start = (now + dt.timedelta(days=(5 - now.weekday()) % 7)).replace(hour=18, minute=0, second=0,
                                                                                    microsecond=0)
                if start <= now:
                    start += dt.timedelta(days=7)
                voice = discord.utils.get(guild.voice_channels, name=C.STANDUP_VOICE_NAME)
                events = [await guild.create_scheduled_event(
                    name=f"Community standup {start:%Y-%m-%d}", start_time=start, channel=voice,
                    entity_type=discord.EntityType.voice, privacy_level=discord.PrivacyLevel.guild_only,
                    description="Weekly open standup: what you built, what's blocking you, what's next. Everyone is "
                                "welcome; just listening is fine too.")]
            event = min(events, key=lambda e: e.start_time)
            if (event.start_time - now).total_seconds() <= 3600:
                await self.post_once(f"standup-reminder:{event.id}", C.GENERAL_CHANNEL,
                                     f"⏰ **Community standup in under an hour.** Bring what you're building, or just "
                                     f"listen.\n{event.url}{await self.standup_agenda()}")
        except Exception:
            log.exception("standup upkeep failed")

    async def standup_agenda(self) -> str:
        """Open issues labelled `standup` across the org. Anyone can suggest one in #meeting-plans."""
        try:
            found = await self.gh_json(f"/search/issues?q=org:{C.GH_ORG}+label:standup+state:open&per_page=5")
        except Exception:
            return ""
        items = [f"- [{esc(i['title'][:100])}](<{i['html_url']}>)" for i in found.get("items", [])]
        return "\n**Agenda:**\n" + "\n".join(items) if items else ""

    # ---- follow-ups on unanswered help posts -------------------------------------------------------------------------

    @tasks.loop(hours=1)
    async def followups(self):
        """A help post nobody answered within a day goes to the team, and the bot offers its own take."""
        await self.wait_until_ready()
        now, done = utc_now(), 0
        for cid in C.HELP_CHANNELS:
            channel = self.get_channel(cid)
            if channel is None:
                continue
            try:
                msgs = [m async for m in channel.history(limit=200, after=now - dt.timedelta(days=8),
                                                         oldest_first=True)]
            except Exception:
                log.exception("follow-up read failed for %s", cid)
                continue
            for i, m in enumerate(msgs):
                if done >= C.FOLLOWUPS_PER_RUN:
                    return
                if m.author.bot or is_mod(m.author) or not m.content.strip():
                    continue
                later = [(x.author.id, x.created_at, getattr(x.reference, "message_id", None))
                         for x in msgs[i + 1:] if not x.author.bot]  # only people count as an answer
                if not is_unanswered(m.created_at, later, m.author.id, m.id, now) or self.store.get(f"followup:{m.id}"):
                    continue
                if not await self.mod_send(C.DIGEST_CHANNEL, f"**Unanswered for a day** in {channel.mention} from "
                                           f"{m.author.mention}: {m.jump_url}\n{quote(m.content, 300, 5)}"):
                    return
                self.store.put(f"followup:{m.id}", "1")
                done += 1
                if not mentions_bot(m, self.user):  # it already had the bot's answer otherwise
                    await self.answer(m, prefix="Nobody has picked this up yet, so here's my take while I flag it "
                                                "to the team:\n")

    # ---- answer votes ------------------------------------------------------------------------------------------------

    async def on_vote(self, payload: discord.RawReactionActionEvent, delta: int):
        if payload.guild_id != C.GUILD_ID or payload.user_id == self.user.id:
            return
        emoji = str(payload.emoji)
        if emoji not in (UP, DOWN):
            return
        up = emoji == UP
        if not self.store.vote(payload.message_id, delta if up else 0, 0 if up else delta):
            return  # not one of the bot's answers
        if not up and delta > 0 and not self.store.get(f"downvote:{payload.message_id}") and await self.mod_send(
                C.DIGEST_CHANNEL, f"👎 on an AI answer: https://discord.com/channels/{C.GUILD_ID}/{payload.channel_id}/"
                                  f"{payload.message_id}\n-# If it was wrong, reply in that thread; good corrections "
                                  f"can go into #faq."):
            self.store.put(f"downvote:{payload.message_id}", "1")
