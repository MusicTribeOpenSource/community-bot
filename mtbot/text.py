# SPDX-License-Identifier: Apache-2.0
"""Pure helpers: parsing model output, making member and model text inert, reading messages."""
import datetime as dt
import json
import re
import urllib.parse

import discord

from .config import ALLOWED_LINKS, GH_ORG


class BudgetRefused(Exception):
    def __init__(self, reason: str):  # "member" or "global"
        super().__init__(reason)
        self.reason = reason


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def utc_today() -> dt.date:
    return utc_now().date()


def first_json(text: str) -> dict:
    """The first JSON object in a model reply; anything unparseable is {}."""
    i = text.find("{")
    try:
        d = json.JSONDecoder().raw_decode(text, i)[0] if i >= 0 else {}
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


def parse_flag(text: str, max_rule: int) -> tuple[int, float, str]:
    """(rule, confidence, reason) from a rule-check reply; anything unparseable counts as no flag."""
    d = first_json(text)
    try:
        rule, conf = int(d.get("rule", 0)), float(d.get("confidence", 0))
    except (ValueError, TypeError, OverflowError):
        return 0, 0.0, ""
    if not 1 <= rule <= max_rule or not 0 <= conf <= 1:
        return 0, 0.0, ""
    return rule, conf, str(d.get("reason", ""))[:200]


def parse_action(text: str, n_new: int) -> tuple[str, list[int]]:
    """("remove", [0-based indices]) only when the model says remove and names valid new messages; else ("review", [])."""
    d = first_json(text)
    if d.get("action") != "remove" or not isinstance(d.get("which"), list):
        return "review", []
    which = sorted({int(i) - 1 for i in d["which"] if isinstance(i, int) and not isinstance(i, bool) and 1 <= i <= n_new})
    return ("remove", which) if which else ("review", [])


def unmask_links(text: str) -> str:
    """Break every markdown link so the real URL shows: a steered model can't hide a phishing link."""
    return re.sub(r"\]\s*\(", "] (", text)


def remove_foreign_links(text: str) -> str:
    """Keep only links to our own GitHub org, our domains and this server; a steered model can't post others."""
    def keep(m: re.Match) -> str:
        url = m.group(0)
        parts = urllib.parse.urlsplit(url)
        if "\\" in url or "@" in parts.netloc or re.search(r"(^|/)(\.|%2e){1,2}(/|$)", parts.path, re.I):
            return "[link removed]"  # host or path a browser would resolve differently from this check
        host, path = (parts.hostname or "").lower(), parts.path.lower()
        ok = any((host == h or host.endswith("." + h)) and (not p or path == p or path.startswith(p + "/"))
                 for h, p in ALLOWED_LINKS)  # whole path segment: a look-alike org name doesn't match
        return url if ok else "[link removed]"
    return re.sub(r"https?://[^\s<>()\[\]]+", keep, text, flags=re.I)


def safe_answer(text: str) -> str:
    return remove_foreign_links(unmask_links(text))


def quote(text: str, limit: int = 300, max_lines: int = 10) -> str:
    """Member or model text as an inert quote: links broken, markdown escaped, every line quoted, size bounded."""
    lines = unmask_links(discord.utils.escape_markdown(text[:limit])).splitlines()[:max_lines] or [""]
    return "\n".join("> " + line for line in lines)


def check_text(msg) -> str:
    """Everything a member wrote in this message: text, forwarded text, poll question and answers, forum title."""
    parts = [msg.content]
    parts += [getattr(s, "content", "") for s in (getattr(msg, "message_snapshots", None) or ())]
    poll = getattr(msg, "poll", None)
    if poll:
        q = getattr(poll, "question", "")
        parts += [q if isinstance(q, str) else getattr(q, "text", "")]
        parts += [getattr(a, "text", "") or "" for a in (getattr(poll, "answers", None) or ())]
    channel = getattr(msg, "channel", None)
    if isinstance(channel, discord.Thread) and channel.id == msg.id:  # first post of a forum thread: its title
        parts.append(channel.name)
    return "\n".join(p for p in parts if p)


def mentions_bot(msg, user) -> bool:
    """@Music Tribe: Discord's autocomplete often picks the bot's role (same name) instead of the bot itself."""
    role = getattr(msg.guild, "self_role", None)
    return user in msg.mentions or (role is not None and role in msg.role_mentions)


def is_mod(author) -> bool:
    perms = getattr(author, "guild_permissions", None)
    return bool(perms and perms.moderate_members)


def clean_question(content: str, bot_id: int, own_role_id: int) -> str:
    """The question without the bot's mention; other mentions neutralised so no private names reach the model."""
    q = re.sub(rf"<@!?{bot_id}>|<@&{own_role_id}>", "", content)
    q = re.sub(r"<(@[!&]?|#)\d+>", lambda m: "#channel" if m.group(1) == "#" else "@someone", q)
    return q.strip()


ASK_TEAM = "[ASK_TEAM]"


def split_ask_team(reply: str) -> tuple[bool, str]:
    """The answer model starts with [ASK_TEAM] when a project fact is missing from everything it was given."""
    stripped = reply.lstrip()
    if stripped.upper().startswith(ASK_TEAM):
        return True, stripped[len(ASK_TEAM):].strip()
    return False, reply


def ladder_seconds(strikes: int, ladder: tuple[int, ...], hold: int) -> tuple[int, bool]:
    """Timeout for a member's Nth strike (1-based) within the window; past the ladder, the long hold for the owner."""
    if strikes <= len(ladder):
        return ladder[strikes - 1], False
    return hold, True


def human_duration(seconds: int) -> str:
    if seconds >= 86400:
        days = round(seconds / 86400)
        return f"{days} day" + ("s" if days != 1 else "")
    if seconds >= 3600:
        hours = round(seconds / 3600)
        return f"{hours} hour" + ("s" if hours != 1 else "")
    minutes = round(seconds / 60)
    return f"{minutes} minute" + ("s" if minutes != 1 else "")


def issue_url(repo: str, title: str, body: str) -> str:
    """A prefilled 'new issue' link: the member files it under their own account, so the bot needs no GitHub token."""
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", repo):
        raise ValueError("bad repository name")
    query = urllib.parse.urlencode({"title": title[:200], "body": body[:5000]})
    return f"https://github.com/{GH_ORG}/{repo}/issues/new?{query}"


def fit_issue_url(repo: str, title: str, body: str, limit: int = 1800) -> str:
    """issue_url short enough for one Discord message: the body shrinks first, then the title (every non-ASCII
    character becomes 9 to 12 characters once encoded, so a long title alone can exceed the limit)."""
    url = issue_url(repo, title, body)
    while len(url) > limit and (body or len(title) > 1):
        if body:
            body = body[:int(len(body) * 0.8)]
        else:
            title = title[:max(1, int(len(title) * 0.8))]
        url = issue_url(repo, title, body)
    return url


def week_key(day: dt.date) -> str:
    y, w, _ = day.isocalendar()
    return f"{y}-W{w:02d}"


def is_unanswered(post_time: dt.datetime, later: list[tuple[int, dt.datetime, int | None]], author_id: int,
                  post_id: int, now: dt.datetime, min_age_h: int = 24, max_age_d: int = 7) -> bool:
    """A help post nobody followed up: old enough, not too old, and no other member wrote in the channel within a day
    after it or replied to it. `later` holds (author_id, time, replied_to_id) for messages after the post."""
    age = now - post_time
    if age < dt.timedelta(hours=min_age_h) or age > dt.timedelta(days=max_age_d):
        return False
    for other, when, replied_to in later:
        if other == author_id:
            continue
        if replied_to == post_id or when - post_time <= dt.timedelta(hours=24):
            return False
    return True


def parse_secrets(text: str) -> dict[str, str]:
    """KEY=value lines; tolerates a BOM, CRLF, comments, `export `, spaces and quotes around values."""
    pairs = (line.split("=", 1) for line in text.lstrip("\ufeff").splitlines()
             if "=" in line and not line.lstrip().startswith("#"))
    return {k.strip().removeprefix("export ").strip(): v.strip().strip("'\"") for k, v in pairs}
