# SPDX-License-Identifier: Apache-2.0
"""Edit the bot's rules posts in #welcome-and-rules to match RULES.md. Needs DISCORD_TOKEN (the bot's) in the
environment. `--check` only validates the file."""
import json
import os
import pathlib
import re
import sys
import urllib.request

RULES_CHANNEL = 1558905022211690527
UA = "DiscordBot (https://github.com/MusicTribeOpenSource/community-bot, 1.0)"


def posts(text: str) -> dict[int, str]:
    found = {int(i): body.strip() for i, body in re.findall(r"<!-- post (\d+) -->\n(.*?)\n<!-- end -->", text, re.S)}
    for i, body in found.items():
        if not body or len(body) > 2000:
            raise SystemExit(f"post {i}: {len(body)} characters (must be 1 to 2000)")
    if not found:
        raise SystemExit("no posts found")
    return found


def main():
    found = posts((pathlib.Path(__file__).parent.parent / "RULES.md").read_text())
    if sys.argv[1:] == ["--check"]:
        print({i: len(b) for i, b in found.items()})
        return
    token = os.environ["DISCORD_TOKEN"]
    for i, body in found.items():
        req = urllib.request.Request(
            f"https://discord.com/api/v10/channels/{RULES_CHANNEL}/messages/{i}", method="PATCH",
            data=json.dumps({"content": body, "allowed_mentions": {"parse": []}, "flags": 4}).encode(),
            headers={"Authorization": f"Bot {token}", "Content-Type": "application/json", "User-Agent": UA})
        with urllib.request.urlopen(req, timeout=30) as r:
            print(i, r.status)


if __name__ == "__main__":
    main()
