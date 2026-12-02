# SPDX-License-Identifier: Apache-2.0
"""Settings. Server IDs are public (they appear in every Discord link); secrets never live here."""
import datetime as dt
import os

GUILD_ID = int(os.environ.get("GUILD_ID", "1558905021477949582"))
RULES_CHANNEL = 1558905022211690527
ALERTS_CHANNEL = 1559921627888623616      # #automod-alerts: the bot's log, the owner reads it
DIGEST_CHANNEL = 1558924135281729688      # #mod-chat: summaries and questions for the team
TEAM_CHANNELS = (ALERTS_CHANNEL, DIGEST_CHANNEL)  # both private; the only channels mod_send will post to
APPEALS_CHANNEL = 1558924128470306936     # #moderation-appeals
FAQ_CHANNEL = 1577646529559265351         # #faq: public, read-only, written by the bot
INTRO_CHANNEL = 1558930327018151967       # #introductions
GENERAL_CHANNEL = 1558905022211690531
SHOWCASE_CHANNEL = 1558924075261497494
CONTRIB_CHANNEL = 1558924121293983905     # #contribution-help
HELP_CHANNELS = (1558924085927354458, 1558924082479632504, 1558924121293983905)  # rescue, hardware, contribution
INTEREST_ROLES = {"Hardware": 1577646532939751504, "Firmware": 1577646534835707945,
                  "Software & apps": 1577646537012416614, "Music making": 1577646538128236566}
INTEREST_TIPS = {1577646532939751504: "Start in <#1558924078893498419> and <#1558924082479632504>.",
                 1577646534835707945: "Start in <#1558924089366810788>, <#1558924092793561128> and "
                                      "<#1558924096312713329>.",
                 1577646537012416614: "Start in <#1558924099651379342>.",
                 1577646538128236566: "Show what you make in <#1558924075261497494>."}
TRUSTED_ROLE_NAME = "Trusted Contributor"
STANDUP_VOICE_NAME = "Standup"
HEARTBEAT_WEBHOOK_ID = 1577646541664030921
HEARTBEAT_MESSAGE_ID = 1577646543316713514

LLM_URL = os.environ.get("LLM_URL", "https://uliverse.ai/api/v1/chat/completions")
# Raw models skip the uliverse.ai wrap (doctrine, company RAG, memory): the bot sees only public material.
ANSWER_MODEL = os.environ.get("ANSWER_MODEL", "uliverse-llm-raw")
FLAG_MODEL = os.environ.get("FLAG_MODEL", "uliverse-instant-raw")
SHADOW = os.environ.get("SHADOW", "1") != "0"  # shadow: answers go to the log as drafts, never public
DATA_DIR = os.environ.get("DATA_DIR", "/data")


def _when(value: str) -> dt.datetime | None:
    """An ISO time; without a timezone it means UTC (comparing naive and aware times would crash moderation)."""
    if not value:
        return None
    d = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


# Moderation acts only after this moment; before it, it logs what it would have done.
MOD_LIVE_AFTER = _when(os.environ.get("MOD_LIVE_AFTER", ""))

GH_ORG = "MusicTribeOpenSource"
GH_RAW = f"https://raw.githubusercontent.com/{GH_ORG}"
DOC_URLS = [f"{GH_RAW}/.github/main/{p}" for p in (
    "profile/README.md", "CONTRIBUTING.md", "CODE_OF_CONDUCT.md", "GOVERNANCE.md",
    "LICENSING.md", "TRADEMARKS.md", "SECURITY.md", "SUPPORT.md")] + [
    f"{GH_RAW}/0700-AAM/main/README.md", f"{GH_RAW}/0716-AAF/main/README.md"]
# Links an answer may contain: everything else becomes "[link removed]".
ALLOWED_LINKS = (("github.com", "/musictribeopensource"), ("raw.githubusercontent.com", "/musictribeopensource"),
                 ("musictribe.com", ""), ("behringer.com", ""), ("discord.com", "/channels/1558905021477949582"))

AI_FOOTER = "\n-# AI answer. It can be wrong."
MAX_INPUT_CHARS = 1500
ANSWER_COOLDOWN_S = 30
FLAG_COOLDOWN_S = 10
CHUNK = 5
CONTEXT = 5
MAX_QUEUED_PER_MEMBER = 25
MAX_QUEUED_TOTAL = 500
MAX_UNREVIEWED_PER_MEMBER = 25
MAX_UNREVIEWED_TOTAL = 1000
REPORTS_PER_MINUTE = 5
ALERTS_PER_MEMBER_HOUR = 3
DRAFTS_PER_HOUR = 20
CALLS_PER_MINUTE = 55
DAILY_CAP = {"flag": 3000, "answer": 600, "selfcheck": 600, "assist": 300}  # the key allows 5,000
MEMBER_DAILY_CAP = {"flag": 150, "answer": 20, "selfcheck": 25, "assist": 10}
MIN_FLAG_CHARS = 1
MAX_ANSWERS_IN_FLIGHT = 6
FLAG_THRESHOLD = 0.8

# Moderation ladder (doctrine CUL.P5: AI first pass, graduated response, human review for anything permanent).
AUTO_RULES = {1, 3, 6, 10}          # harassment and hate, piracy, counterfeit sales, scams and spam
REMOVE_THRESHOLD = 0.9
TIMEOUT_LADDER_S = (600, 3600, 86400)   # 10 min, 1 h, 24 h
HOLD_S = 28 * 86400 - 3600          # Discord's maximum timeout, just under 28 days: the owner confirms or lifts
STRIKE_WINDOW_S = 30 * 86400
AUTO_ACTIONS_PER_HOUR = 30          # above this the bot only reports, so a fault can't empty a channel
OWNER_PINGS_PER_DAY = 25
QUESTIONS_PER_DAY = 25              # questions passed to the team
FOLLOWUPS_PER_RUN = 3
