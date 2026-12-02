# SPDX-License-Identifier: Apache-2.0
"""Outage alert, run by a scheduled GitHub workflow so it works even when the Mac mini is down.
The bot writes `heartbeat <unix time>` into one webhook message every 5 minutes. If that time is older than STALE_S,
this posts an alert through the same webhook (pinging the owner) once, and marks the message `outage alerted`;
the bot posts "back online" when it next writes the heartbeat.
Env: HEARTBEAT_WEBHOOK_URL (secret), HEARTBEAT_MESSAGE_ID, OWNER_ID."""
import json
import os
import re
import time
import urllib.request

STALE_S = 20 * 60
UA = "DiscordBot (https://github.com/MusicTribeOpenSource/community-bot, 1.0)"


def call(method: str, url: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
    return json.loads(raw) if raw else {}


def decide(content: str, now: float) -> str:
    """"ok", "alert" (stale and not yet alerted) or "alerted" (stale, already alerted)."""
    m = re.search(r"heartbeat (\d+)", content)
    if m and now - int(m.group(1)) <= STALE_S:
        return "ok"
    return "alerted" if "outage alerted" in content else "alert"


def main():
    hook, msg_id, owner = (os.environ[k] for k in ("HEARTBEAT_WEBHOOK_URL", "HEARTBEAT_MESSAGE_ID", "OWNER_ID"))
    msg = call("GET", f"{hook}/messages/{msg_id}")
    state = decide(msg["content"], time.time())
    print(state)
    if state != "alert":
        return
    m = re.search(r"heartbeat (\d+)", msg["content"])
    since = f" since <t:{m.group(1)}:R>" if m else ""
    call("POST", hook, {"content": f"<@{owner}> 🚨 The Music Tribe bot has been silent{since}. Check the Mac mini: "
                                   f"`docker --context colima-mtbot ps -a` and `~/Library/Logs/mtbot-launch.log`.",
                        "allowed_mentions": {"users": [owner]}})
    call("PATCH", f"{hook}/messages/{msg_id}", {"content": msg["content"] + "\noutage alerted"})


if __name__ == "__main__":
    main()
