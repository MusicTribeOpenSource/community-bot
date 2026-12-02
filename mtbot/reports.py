# SPDX-License-Identifier: Apache-2.0
"""What the owner sees: a daily summary, a weekly report against the targets, and the heartbeat for outage alerts."""
import datetime as dt
import logging
import re
import time

from discord.ext import tasks

from . import config as C
from .text import utc_now, utc_today, week_key

log = logging.getLogger("mtbot")
UTC = dt.timezone.utc


def accuracy(up: int, down: int) -> str:
    return f"{up / (up + down):.0%}" if up + down else "no votes yet"


class ReportsMixin:
    @tasks.loop(time=dt.time(8, 0, tzinfo=UTC))
    async def digest(self):
        """Daily summary in #mod-chat; counts reset after each one."""
        s, self.stats = self.stats, dict.fromkeys(self.stats, 0)
        mode = "shadow mode (answers are drafts)" if C.SHADOW else "answering publicly"
        mod = "acting" if C.MOD_LIVE_AFTER and utc_now() >= C.MOD_LIVE_AFTER else "logging only"
        await self.mod_send(C.DIGEST_CHANNEL,
            f"**Daily summary** (last 24 h, {mode}, moderation {mod})\n"
            f"Members: {s['joined']} joined, {s['left']} left.\n"
            f"Answers: {s['answered']} posted, {s['withheld']} withheld by the self-check, {s['unanswered']} not "
            f"answered (limits), {s['asked_team']} questions passed to the team.\n"
            f"Moderation: {s['flagged']} flagged for a person, {s['removed']} messages removed, {s['timeouts']} "
            f"timeouts, {s['holds']} long holds waiting for you.\n"
            f"Gaps: {s['skipped']} messages not checked, {s['capped']} alerts held back, {s['errors']} AI or "
            f"Discord errors.")

    @tasks.loop(time=dt.time(8, 5, tzinfo=UTC))
    async def weekly_report(self):
        """Mondays: last week against the 10/10 targets, to the owner."""
        today = utc_today()
        if today.weekday() != 0:
            return
        last, before = week_key(today - dt.timedelta(days=7)), week_key(today - dt.timedelta(days=14))
        if self.store.get(f"weekly:{last}"):
            return
        c = self.store.counters(last)
        answers, up, down = self.store.votes_since(time.time() - 7 * 86400)
        active, active_before = self.store.active_count(last), self.store.active_count(before)
        n = lambda k: c.get(k, 0)  # noqa: E731
        if await self.mod_send(C.DIGEST_CHANNEL,
                f"**Weekly report {last}**\n"
                f"Community: {active} active members (week before: {active_before}), {n('joined')} joined, "
                f"{n('left')} left, {n('trusted')} new Trusted Contributors.\n"
                f"Answers: {n('answered')} posted ({answers} since last Monday), rated helpful {accuracy(up, down)} "
                f"({up} 👍, {down} 👎; target 95%). {n('asked_team')} questions passed to the team, {n('faq_added')} "
                f"added to #faq.\n"
                f"Moderation: {n('flagged')} flagged, {n('removed')} removed, {n('timeouts')} timeouts, "
                f"{n('holds')} long holds, {n('would_remove')} would-have-removed while logging only, "
                f"{n('appeals')} appeals.\n"
                f"Reliability: {n('restarts')} restarts.", ping_owner=True):
            self.store.put(f"weekly:{last}", "1")

    @tasks.loop(minutes=5)
    async def heartbeat(self):
        """Edits one webhook message with the time. A scheduled GitHub check (scripts/heartbeat_watch.py), which runs
        outside the Mac mini, alerts the owner when the time goes stale."""
        await self.wait_until_ready()
        try:
            if self.heartbeat_hook is None:
                self.heartbeat_hook = await self.fetch_webhook(C.HEARTBEAT_WEBHOOK_ID)  # comes with its token
            old = await self.heartbeat_hook.fetch_message(C.HEARTBEAT_MESSAGE_ID)
            if "outage alerted" in old.content:
                m = re.search(r"heartbeat (\d+)", old.content)
                since = f" (last heartbeat <t:{m.group(1)}:f>)" if m else ""
                await self.mod_send(C.ALERTS_CHANNEL, f"✅ Back online after an outage{since}.", ping_owner=True)
            await self.heartbeat_hook.edit_message(
                C.HEARTBEAT_MESSAGE_ID, content=f"heartbeat {int(time.time())}\n-# The Music Tribe bot updates this "
                                                f"every 5 minutes; a GitHub check alerts the owner if it stops.")
        except Exception:
            log.exception("heartbeat failed")
