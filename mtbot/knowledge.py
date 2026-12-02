# SPDX-License-Identifier: Apache-2.0
"""Answers: project facts from public material, general music and tech knowledge from the model, and a learning
loop: what it can't answer goes to the team, the team's answer goes to #faq, and the bot knows it from then on."""
import collections
import logging
import time

import aiohttp
import discord

from . import config as C
from .text import (BudgetRefused, clean_question, parse_flag, quote, safe_answer, split_ask_team, utc_today,
                   week_key)

log = logging.getLogger("mtbot")

UP, DOWN = "👍", "👎"


class KnowledgeMixin:
    def init_knowledge(self):
        self.last_answer: dict[int, float] = {}
        self.answering: set[int] = set()
        self.draft_times: collections.deque[float] = collections.deque()

    # ---- live GitHub facts ---------------------------------------------------------------------------------------

    async def gh_json(self, path: str):
        async with self.http_session.get(f"https://api.github.com{path}",
                                         headers={"Accept": "application/vnd.github+json"}) as r:
            if r.status != 200:
                raise RuntimeError(f"GitHub {path} -> HTTP {r.status}")
            return await r.json()

    async def refresh_github(self):
        """Public, unauthenticated: repositories, licences, latest releases and good first issues (about 10 calls)."""
        try:
            repos = [r for r in await self.gh_json(f"/orgs/{C.GH_ORG}/repos?per_page=100&type=public")
                     if not r.get("archived")]
            lines = []
            for r in repos:
                release = ""
                try:
                    rel = await self.gh_json(f"/repos/{C.GH_ORG}/{r['name']}/releases/latest")
                    release = f"; latest release {rel.get('tag_name')} ({(rel.get('published_at') or '')[:10]})"
                except RuntimeError:
                    pass  # no releases yet
                lic = (r.get("license") or {}).get("spdx_id") or "no licence file"
                lines.append(f"- {r['name']}: {r.get('description') or 'no description'}. Licence {lic}; "
                             f"{r.get('open_issues_count', 0)} open issues and pull requests; last push "
                             f"{(r.get('pushed_at') or '')[:10]}{release}. {r['html_url']}")
            search = await self.gh_json(f'/search/issues?q=org:{C.GH_ORG}+label:"good+first+issue"+state:open'
                                        f'+is:issue&per_page=10')
            self.good_first = [(i["repository_url"].rsplit("/", 1)[-1], i["title"], i["html_url"])
                               for i in search.get("items", [])]
            self.repo_names = sorted(r["name"] for r in repos)
            self.github_text = "\n".join(lines)
        except Exception:
            log.exception("GitHub refresh failed; keeping the previous snapshot")

    # ---- answering -------------------------------------------------------------------------------------------------

    async def answer(self, msg: discord.Message, prefix: str = ""):
        uid, now = msg.author.id, time.monotonic()
        own_role = getattr(msg.guild.self_role, "id", 0)
        question = clean_question(msg.content, self.user.id, own_role)[:C.MAX_INPUT_CHARS]
        if not question:  # a bare mention: nothing to answer, spend nothing, start no cooldown
            return
        if now - self.last_answer.get(uid, 0) < C.ANSWER_COOLDOWN_S or uid in self.answering \
                or len(self.answering) >= C.MAX_ANSWERS_IN_FLIGHT:
            self.stats["unanswered"] += 1
            try:
                await msg.add_reaction("⏳")  # seen, not ignored: ask again in a moment
            except Exception:
                pass
            return
        self.last_answer[uid] = now
        self.answering.add(uid)
        try:
            raw = await self.llm("answer", uid, C.ANSWER_MODEL, self.answer_system, question, 450)
            ask_team, reply = split_ask_team(raw)
            reply = safe_answer(reply)
            verdict = await self.self_check(uid, reply)
        except BudgetRefused:
            self.stats["unanswered"] += 1
            return
        except aiohttp.ClientResponseError as e:
            log.warning("answer HTTP %s", e.status)
            self.stats["unanswered" if e.status == 429 else "errors"] += 1
            return
        except Exception:
            log.exception("answer failed")
            self.stats["errors"] += 1
            return
        finally:
            self.answering.discard(uid)
        if C.SHADOW or verdict:
            await self.draft(msg, question, reply, verdict, now)
            return
        if ask_team:
            await self.ask_team(msg, question)
        text = (prefix + reply)[:1300]
        if text.count("```") % 2:
            text += "\n```"  # close a code block the cut left open, so the footer stays outside it
        try:
            sent = await msg.reply(text + C.AI_FOOTER, mention_author=False, suppress_embeds=True)
        except Exception:
            log.exception("reply failed")
            self.stats["errors"] += 1
            return
        self.stats["answered"] += 1
        self.store.bump(week_key(utc_today()), "answered")
        self.store.add_answer(sent.id, uid)
        for emoji in (UP, DOWN):  # one tap to say whether it helped
            try:
                await sent.add_reaction(emoji)
            except Exception:
                break

    async def draft(self, msg, question, reply, verdict, now):
        """Shadow mode, or an answer the self-check stopped: the team sees it, members don't."""
        if C.SHADOW:
            self.draft_times = collections.deque(t for t in self.draft_times if now - t < 3600)
            if len(self.draft_times) >= C.DRAFTS_PER_HOUR:
                self.stats["capped"] += 1
                return
            self.draft_times.append(now)
        title = "Draft answer** (shadow mode, not posted)" if C.SHADOW else "Answer withheld** (not posted)"
        note = f"\n-# Self-check: {'would be withheld, ' if C.SHADOW else ''}{verdict}" if verdict else ""
        ok = await self.mod_send(C.ALERTS_CHANNEL,
            f"**{title} to {msg.author.mention} in {msg.channel.mention}\n{msg.jump_url}\n"
            f"{quote(question, 200, 4)}\n**Draft:**\n{quote(reply, 600, 15)}{C.AI_FOOTER}{note}")
        self.stats["withheld" if verdict else "answered"] += ok

    async def self_check(self, uid: int, reply: str) -> str:
        """Run its own answer through the rule check before anyone sees it. Returns "" if fine, else why not."""
        try:
            out = await self.llm("selfcheck", uid, C.FLAG_MODEL, self.flag_system,
                                 f"NEW MESSAGES TO CHECK:\n[1] {reply}", 120)
        except BudgetRefused:
            return "self-check budget used up"
        except Exception:
            log.exception("self-check failed")
            return "self-check failed"
        rule, conf, _ = parse_flag(out, self.max_rule)
        return f"the answer itself looks like a rule {rule} break" if rule and conf >= C.FLAG_THRESHOLD else ""

    # ---- learning loop ---------------------------------------------------------------------------------------------

    async def ask_team(self, msg: discord.Message, question: str):
        """Pass a project question the bot can't answer to the team, once per question, capped per day. Only the part
        the team is shown is stored, so a team reply can't carry hidden member text into the FAQ and the prompt.
        The owner is pinged for the first question of the day; the rest wait in #mod-chat."""
        seen = "\n".join(question[:600].splitlines()[:10])
        if self.store.open_question_like(seen) or self.store.questions_today() >= C.QUESTIONS_PER_DAY:
            return
        ping_key = f"ask-ping:{utc_today()}"
        ping = not self.store.get(ping_key)
        owner = discord.Object(self.owner_id())
        try:
            sent = await self.get_channel(C.DIGEST_CHANNEL).send(
                (f"<@{owner.id}> " if ping else "") + f"**Question for the team** from {msg.author.mention} in "
                f"{msg.channel.mention}:\n{quote(seen, 600, 10)}\n{msg.jump_url}\n-# Reply to this message with the "
                f"answer. I'll post it in <#{C.FAQ_CHANNEL}>, tell the member, and know it from then on.",
                allowed_mentions=discord.AllowedMentions(users=[owner] if ping else []), suppress_embeds=True)
        except Exception:
            log.exception("ask team failed")
            return
        if ping:
            self.store.put(ping_key, "1")
        self.store.add_question(msg.author.id, msg.channel.id, msg.id, seen, sent.id)
        self.stats["asked_team"] += 1
        self.store.bump(week_key(utc_today()), "asked_team")

    async def on_team_reply(self, msg: discord.Message):
        """A person replied to a question the bot passed on: that reply becomes the FAQ answer."""
        found = self.store.question_for(msg.reference.message_id)
        if not found or not msg.content.strip():
            return
        qid, uid, channel_id, msg_id, question = found
        answer = msg.content.strip()[:1500]
        self.store.answer_question(qid)
        self.store.add_faq(question, answer)
        self.store.bump(week_key(utc_today()), "faq_added")
        if self.docs:  # before the first doc load there is no prompt to rebuild; the load includes the FAQ
            self.rebuild_prompts()
        try:
            await self.get_channel(C.FAQ_CHANNEL).send(f"**Q: {discord.utils.escape_markdown(question[:300])}**\n"
                                                       f"{answer}", suppress_embeds=True)
        except Exception:
            log.exception("FAQ post failed")
        try:
            channel = self.get_channel(channel_id)
            original = await channel.fetch_message(msg_id)
            await original.reply(f"Update on your question, from the team:\n{answer}", mention_author=True,
                                 allowed_mentions=discord.AllowedMentions(users=[discord.Object(uid)]),
                                 suppress_embeds=True)
        except Exception:
            log.exception("could not tell the member")
        try:
            await msg.add_reaction("✅")
        except Exception:
            pass
