# SPDX-License-Identifier: Apache-2.0
"""Rule checks on every public message, the timeout ladder, evidence for the team, and appeals."""
import asyncio
import collections
import datetime as dt
import logging
import time

import aiohttp
import discord
from discord.ext import tasks

from . import config as C
from .text import (BudgetRefused, check_text, human_duration, ladder_seconds, parse_action, parse_flag, quote,
                   utc_now, utc_today, week_key)

log = logging.getLogger("mtbot")


def moderation_live(now: dt.datetime) -> bool:
    return C.MOD_LIVE_AFTER is not None and now >= C.MOD_LIVE_AFTER


class ModerationMixin:
    def init_moderation(self):
        self.last_flag: dict[int, float] = {}
        # Per member: messages waiting for a rule check, with their text as posted (later edits are queued separately).
        self.queues: dict[int, collections.deque[tuple[discord.Message, str]]] = {}
        self.workers: set[int] = set()
        self.recent: dict[int, collections.deque[str]] = {}  # recently checked text per member, for context
        # Per member: messages that were not checked or whose alert was held back, kept as evidence.
        self.unreviewed: dict[int, list[tuple[str, discord.Message, str, bool]]] = {}
        self.alert_times: dict[int, list[float]] = {}
        self.action_times: collections.deque[float] = collections.deque()
        self.edit_checked: collections.OrderedDict[int, str] = collections.OrderedDict()
        self.removed_ids: collections.OrderedDict[int, None] = collections.OrderedDict()  # already acted on
        self.appeal_counts: dict[tuple[int, dt.date], int] = {}
        # Timeouts this bot gave, by member. A message's author object is a snapshot from when it was posted, so its
        # is_timed_out() can't see a timeout given seconds later; this can.
        self.timed_out_until: dict[int, float] = {}

    # ---- edits ---------------------------------------------------------------------------------------------------

    async def on_edit(self, payload: discord.RawMessageUpdateEvent):
        # Raw event: also covers messages from before a restart or outside the cache.
        m = payload.message
        old = payload.cached_message
        if not m.edited_at or (old is not None and check_text(old) == check_text(m)) \
                or self.edit_checked.get(m.id) == check_text(m):
            return
        if self.wants_check(m):
            self.edit_checked[m.id] = check_text(m)
            while len(self.edit_checked) > 2000:
                self.edit_checked.popitem(last=False)
            await self.enqueue(m)  # the new text joins the queue; any queued original is still checked as posted

    # ---- evidence ------------------------------------------------------------------------------------------------

    def keep_unreviewed(self, reason: str, msg: discord.Message, text: str, priority: bool = False):
        """Keep a message nobody has seen checked, so the team gets its text as posted. When full, a priority item
        (an AI flag held back or not delivered) replaces this member's oldest ordinary item."""
        held = self.unreviewed.get(msg.author.id, [])
        if len(held) >= C.MAX_UNREVIEWED_PER_MEMBER or \
                sum(map(len, self.unreviewed.values())) >= C.MAX_UNREVIEWED_TOTAL:
            ordinary = next((i for i, item in enumerate(held) if not item[3]), None)
            if not priority or ordinary is None:
                return
            held.pop(ordinary)
        held.append((reason, msg, text, priority))
        self.unreviewed[msg.author.id] = held  # only ever stored non-empty

    @tasks.loop(minutes=1)
    async def report_unreviewed(self):
        """Each minute, one evidence report per member (up to REPORTS_PER_MINUTE) for unchecked or held-back text."""
        for uid in [u for u, items in self.unreviewed.items() if items][:C.REPORTS_PER_MINUTE]:
            try:
                items = self.unreviewed[uid]
                batch = list(items)  # items added while posting stay for the next report
                reasons = collections.Counter(r for r, _, _, _ in batch)
                msg = batch[-1][1]
                summary = "; ".join(f"{n} {r}" for r, n in reasons.items())
                links = " ".join(m.jump_url for _, m, _, _ in batch[-5:])
                evidence = "\n---\n".join(f"[{r}] {m.jump_url}\n{t}" for r, m, t, _ in batch)
                if await self.mod_send(C.ALERTS_CHANNEL,
                        f"**Not reviewed by the AI** for {msg.author.mention}: {summary}.\n{links}\n"
                        f"-# The text as posted is attached.", evidence=evidence):
                    reported = {id(item) for item in batch}
                    items[:] = [item for item in items if id(item) not in reported]
                    if not items:
                        self.unreviewed.pop(uid, None)
            except Exception:  # never let one bad entry stop the reports for good
                log.exception("evidence report for member %s failed", uid)

    # ---- queue ---------------------------------------------------------------------------------------------------

    async def enqueue(self, msg: discord.Message):
        if not self.rules:
            return
        uid, text = msg.author.id, check_text(msg)
        if len(self.queues.get(uid, ())) >= C.MAX_QUEUED_PER_MEMBER:
            self.stats["skipped"] += 1
            self.keep_unreviewed("posted faster than the AI can check", msg, text)
            return
        if sum(map(len, self.queues.values())) >= C.MAX_QUEUED_TOTAL:
            self.stats["skipped"] += 1
            self.keep_unreviewed("rule-check queue full", msg, text)
            await self.notice_once("queue-full", "The AI rule-check queue is full (possible raid), so new messages "
                                                 "are going unchecked. Their text is being collected here.",
                                   ping_owner=True)
            return
        self.queues.setdefault(uid, collections.deque()).append((msg, text))
        if uid not in self.workers:
            self.workers.add(uid)
            self.spawn(self.member_worker(uid))

    async def member_worker(self, uid: int):
        """The only checker for this member: one chunk at a time, cooldown before every chunk, in posting order."""
        try:
            while self.queues.get(uid):
                wait = C.FLAG_COOLDOWN_S - (time.monotonic() - self.last_flag.get(uid, -C.FLAG_COOLDOWN_S))
                if wait > 0:
                    await asyncio.sleep(wait)
                q = self.queues[uid]
                chunk = [q.popleft() for _ in range(min(C.CHUNK, len(q)))]
                self.last_flag[uid] = time.monotonic()
                try:
                    await self.check(uid, chunk)
                except BudgetRefused as e:
                    dropped = chunk + list(self.queues.pop(uid, ()))
                    self.stats["skipped"] += len(dropped)
                    why = "over today's AI check limit for this member" if e.reason == "member" \
                        else "today's AI check budget is used up"
                    for m, t in dropped:
                        self.keep_unreviewed(why, m, t)
                    if e.reason == "global":
                        await self.notice_once("budget", "Today's AI rule-check budget is used up, so checking is "
                                                         "paused for everyone until 00:00 UTC.", ping_owner=True)
                    return
        finally:
            self.workers.discard(uid)
            if self.queues.get(uid) and not self.is_closed():
                self.workers.add(uid)  # messages arrived as this worker was finishing: never leave them stranded
                self.spawn(self.member_worker(uid))
            elif not self.queues.get(uid):
                self.queues.pop(uid, None)

    # ---- one check -----------------------------------------------------------------------------------------------

    async def check(self, uid: int, chunk: list[tuple[discord.Message, str]]):
        """Rule-check one chunk, with the member's recent messages as context; BudgetRefused goes to the worker."""
        text = "\n---\n".join(f"[{i}] {content}" for i, (_, content) in enumerate(chunk, 1))
        context = "\n---\n".join(self.recent.get(uid, ()))
        prompt = (f"EARLIER MESSAGES (context only, already checked):\n{context}\n\n" if context else "") + \
            f"NEW MESSAGES TO CHECK:\n{text}"
        try:
            out = await self.llm("flag", uid, C.FLAG_MODEL, self.flag_system, prompt, 160)
        except BudgetRefused:
            raise
        except aiohttp.ClientResponseError as e:
            log.warning("flag check HTTP %s", e.status)
            self.stats["skipped" if e.status == 429 else "errors"] += len(chunk)
            for m, t in chunk:
                self.keep_unreviewed("AI check failed", m, t)
            return
        except Exception:
            log.exception("flag check failed")
            self.stats["errors"] += len(chunk)
            for m, t in chunk:
                self.keep_unreviewed("AI check failed", m, t)
            return
        self.recent.setdefault(uid, collections.deque(maxlen=C.CONTEXT)).extend(t for _, t in chunk)
        rule, conf, reason = parse_flag(out, self.max_rule)
        if rule == 0 or conf < C.FLAG_THRESHOLD:
            return
        action, which = parse_action(out, len(chunk))
        if action == "remove" and rule in C.AUTO_RULES and conf >= C.REMOVE_THRESHOLD and self.action_room():
            await self.enforce(uid, chunk, which, rule, reason, conf, text, context)
            return
        await self.report_flag(uid, chunk, rule, reason, conf, text, context)

    def action_room(self) -> bool:
        now = time.monotonic()
        while self.action_times and now - self.action_times[0] > 3600:
            self.action_times.popleft()
        return len(self.action_times) < C.AUTO_ACTIONS_PER_HOUR

    async def report_flag(self, uid, chunk, rule, reason, conf, text, context):
        """A possible break the bot doesn't act on alone: reported with evidence for a person."""
        now = time.monotonic()
        recent = [t for t in self.alert_times.get(uid, []) if now - t < 3600]
        if len(recent) >= C.ALERTS_PER_MEMBER_HOUR:
            self.stats["capped"] += 1
            for m, t in chunk:  # held back from its own alert, never lost: goes into the next evidence report
                self.keep_unreviewed(f"flagged (rule {rule}), alert held back by the hourly limit", m, t, priority=True)
            return
        msgs = [m for m, _ in chunk]
        # Links come before the quote, so trimming to 2,000 characters can never cut them off.
        evidence = (f"Earlier messages (context):\n{context}\n\n" if context else "") + f"Flagged messages:\n{text}"
        if await self.mod_send(C.ALERTS_CHANNEL,
                f"**Possible rule {rule} break** ({conf:.0%}) by {msgs[-1].author.mention} in "
                f"{msgs[-1].channel.mention}\n{' '.join(m.jump_url for m in msgs)}\n"
                f"{quote(reason, 200, 2)}\n{quote(text, 400, 8)}\n-# AI flag, not acted on: for a person to look at. "
                f"Full text as posted is attached.", evidence=evidence):
            self.alert_times[uid] = recent + [now]  # only delivered alerts count toward the hourly cap
            self.stats["flagged"] += 1
            self.store.bump(week_key(utc_today()), "flagged")
        else:
            for m, t in chunk:
                self.keep_unreviewed(f"flagged (rule {rule}), alert failed to post", m, t, priority=True)

    # ---- acting ----------------------------------------------------------------------------------------------------

    async def enforce(self, uid, chunk, which, rule, reason, conf, text, context):
        """Remove the offending messages and time the member out on the ladder; past the ladder, hold them for the
        longest time Discord allows and ask the owner to confirm a ban or lift it. Before MOD_LIVE_AFTER: log only."""
        # A message acted on before (an edit queued separately, or the same burst split over chunks) is skipped.
        which = [i for i in which if chunk[i][0].id not in self.removed_ids]
        if not which:
            return
        self.action_times.append(time.monotonic())
        msgs = [chunk[i][0] for i in which]
        for m in msgs:
            self.removed_ids[m.id] = None
        while len(self.removed_ids) > 5000:
            self.removed_ids.popitem(last=False)
        member = msgs[0].author
        evidence = (f"Earlier messages (context):\n{context}\n\n" if context else "") + f"Removed messages:\n" + \
            "\n---\n".join(chunk[i][1] for i in which)
        if not moderation_live(utc_now()):
            # Logging only: no member action and nothing member-visible. A person still sees the case, as an AI flag in
            # the private team channel; the container log keeps ids, score and reason only.
            log.info("would remove: rule=%s score=%.2f author=%s messages=%s reason=%r", rule, conf, member.id,
                     [m.id for m in msgs], reason[:200])
            self.store.bump(week_key(utc_today()), "would_remove")
            await self.report_flag(uid, [chunk[i] for i in which], rule, reason, conf,
                                   "\n---\n".join(f"[{n}] {chunk[i][1]}" for n, i in enumerate(which, 1)), context)
            return
        removed = 0
        for m in msgs:
            try:
                await m.delete()
                removed += 1
            except discord.NotFound:
                removed += 1
            except Exception:
                log.exception("delete failed")
        week = week_key(utc_today())
        self.stats["removed"] += removed
        self.store.bump(week, "removed", removed)
        if self.timed_out_until.get(uid, 0) > time.monotonic() or \
                (isinstance(member, discord.Member) and member.is_timed_out()):
            # Posted before the timeout landed: the same incident, so no new strike and no longer timeout.
            await self.mod_send(C.ALERTS_CHANNEL,
                f"**Removed** {removed} more message(s) by {member.mention} in {msgs[-1].channel.mention}: rule {rule} "
                f"({conf:.0%}), same incident, already timed out.", evidence=evidence)
            return
        strikes = self.store.add_strike(uid, rule, C.STRIKE_WINDOW_S)
        seconds, hold = ladder_seconds(strikes, C.TIMEOUT_LADDER_S, C.HOLD_S)
        timed_out = False
        if isinstance(member, discord.Member):
            try:
                await member.timeout(dt.timedelta(seconds=seconds), reason=f"Rule {rule}: {reason}"[:500])
                timed_out = True
                self.timed_out_until[uid] = time.monotonic() + seconds
                if len(self.timed_out_until) > 1000:
                    self.timed_out_until = {k: v for k, v in self.timed_out_until.items() if v > time.monotonic()}
            except Exception:
                log.exception("timeout failed for %s", uid)
        if timed_out:
            self.stats["timeouts"] += 1
            self.store.bump(week, "timeouts")
            if hold:
                self.stats["holds"] += 1
                self.store.bump(week, "holds")
        appeal = f"<#{C.APPEALS_CHANNEL}>"
        span = human_duration(seconds)
        try:
            await member.send(f"Hi, I'm the Music Tribe bot. I removed your message in #{msgs[-1].channel.name}: "
                              f"rule {rule} ({reason[:150]}). "
                              + (f"You're timed out for {span}. " if timed_out else "")
                              + f"If I got it wrong, appeal in {appeal}: a person reads every appeal.")
        except Exception:
            pass  # DMs closed: the channel note and the log still say what happened
        try:
            await msgs[-1].channel.send(f"🧹 Removed {removed} message(s) from {member.mention} (rule {rule}). "
                                        f"Appeals: {appeal}", allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            log.exception("channel note failed")
        status = ("**timeout failed** (role above the bot, or they left?)" if not timed_out
                  else f"held for {span}: **please confirm a ban or lift the timeout**" if hold
                  else f"timed out for {span}")
        # A hold that landed always pings; a failed timeout pings once per member per day (someone who left repeats).
        urgent = (hold and timed_out) or (not timed_out and self.notices.get(("timeout-failed", uid)) != utc_today())
        if await self.mod_send(C.ALERTS_CHANNEL,
                f"**Removed** {removed} message(s) by {member.mention} in {msgs[-1].channel.mention}: rule {rule} "
                f"({conf:.0%}), strike {strikes} in 30 days, {status}.\n{quote(reason, 200, 2)}\n"
                f"-# Undo: right-click the member → Remove Timeout. The removed text is attached.",
                evidence=evidence, urgent=urgent) and not timed_out:
            self.notices[("timeout-failed", uid)] = utc_today()

    # ---- appeals ---------------------------------------------------------------------------------------------------

    async def on_appeal(self, msg: discord.Message):
        """Every appeal reaches a person. Per member and day: the first is acknowledged and forwarded with an owner
        ping, the next two are forwarded quietly, the rest stay in #moderation-appeals, where the owner reads them."""
        key = (msg.author.id, utc_today())
        n = self.appeal_counts[key] = self.appeal_counts.get(key, 0) + 1
        if len(self.appeal_counts) > 5000:
            self.appeal_counts = {key: n}
        self.store.bump(week_key(utc_today()), "appeals")
        if n > 3:
            return
        if n == 1:
            try:
                await msg.reply("Got it. I've passed your appeal to a person from the team; you'll hear back here.",
                                mention_author=False)
            except Exception:
                log.exception("appeal ack failed")
        await self.mod_send(C.ALERTS_CHANNEL, f"**Appeal** from {msg.author.mention}: {msg.jump_url}\n"
                                              f"{quote(msg.content, 400, 8)}", ping_owner=n == 1)
