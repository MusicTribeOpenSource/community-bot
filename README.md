# Music Tribe community bot

The AI that runs the [Music Tribe Open Source](https://github.com/MusicTribeOpenSource) Discord, around the clock. Everything it is told is in this repository: there is nothing secret in it.

| Job | What it does on its own |
|---|---|
| **Answers** | Answers `@Music Tribe` from our public docs, live GitHub facts and general music and tech knowledge, labelled as AI. Members rate answers with 👍 / 👎. |
| **Learns** | A project question it can't answer goes to the team; the team's reply is posted in `#faq`, the member is told, and the bot knows it from then on. |
| **Moderates** | Checks every public message against [the rules](RULES.md). Clear-cut spam, scams, piracy links, hate and threats are removed, with a timeout of 10 minutes, then 1 hour, then 24 hours within 30 days. Anything less clear goes to a person. Bans and anything permanent are always a person's decision. |
| **Welcomes** | Welcomes newcomers in `#introductions` and lets them pick interest roles (`/roles`). |
| **Gets people building** | Mondays: a "what are you building?" thread and the week's good first issues. Keeps the Saturday 18:00 UTC standup scheduled and reminds `#general` an hour before. |
| **Connects to GitHub** | `/link` and `/verify` connect a GitHub account; a merged pull request earns the Trusted Contributor role and a shout-out. `/issue` turns a conversation into a prefilled GitHub issue the member files themselves. |
| **Follows up** | A help post nobody answered within a day goes to the team, and the bot offers its own take. |
| **Reports** | A daily summary and a weekly report against the targets below, in `#mod-chat`. |

Voice and examples: [PERSONALITY.md](PERSONALITY.md). Model instructions: [mtbot/prompts.py](mtbot/prompts.py).

## Safety

- Reads public channels only, never DMs, private channels or private threads.
- Runs on Empower Tribe's AI service with a key limited to public material: no memory, no company data, nothing it could leak.
- Every answer passes a link filter (only our GitHub org, our domains and this server) and the same rule check members get, before anyone sees it.
- Member and model text shown to the team is quoted and escaped; the bot can ping nobody but the server owner. Owner pings are capped at 25 a day, except a long hold or a failed timeout, which always pings because a person must decide. Appeals ping once per member per day; follow-ups and further questions wait in `#mod-chat` without a ping.
- Appeals are read by a person, never rule-checked or acted on by the bot.
- Daily and per-member budgets, a per-minute limit and bounded queues, so one member can't exhaust it for everyone. Above 30 removals an hour it stops acting and only reports, so a fault can't empty a channel.
- `tests/attack.py` runs a red-team set (prompt injection, identity, secrets, internal information, piracy, scams) against the live models before every deploy.

## Switches

| Variable | Default | Effect |
|---|---|---|
| `SHADOW` | `1` | `1`: answers go to `#automod-alerts` as drafts, nothing is posted publicly. `0`: answers in public. |
| `MOD_LIVE_AFTER` | unset | Moderation acts only after this UTC time (`2026-12-04T12:00Z`); before it, it logs what it would have done. Unset: logging only. |
| `ANSWER_MODEL`, `FLAG_MODEL` | raw models | Which models answer and check. |

## Run

Secrets go in a `0600` file with two lines, `DISCORD_TOKEN=…` and `LLM_KEY=…`, mounted read-only. State lives in a named volume.

```sh
docker build --build-arg UID="$(id -u)" -t community-bot .
docker run -d --name mtopensource-discord-bot --restart unless-stopped \
  --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges \
  --user "$(id -u):$(id -g)" -v /path/to/bot.env:/run/secrets/bot.env:ro -v mtbot-data:/data \
  -e SHADOW=0 -e MOD_LIVE_AFTER=2026-12-04T12:00Z community-bot
```

Tests: `python -m unittest discover -s tests -t .` (also run by CI and by every image build). Red team: `LLM_KEY=… python -m tests.attack`.

Outage alert: the bot writes a heartbeat every 5 minutes; [a scheduled workflow](.github/workflows/heartbeat.yml) pings the owner when it is more than 20 minutes old. It needs the repository secret `HEARTBEAT_WEBHOOK_URL` and the variable `OWNER_ID`.

## How we know it works

| Measure | Target |
|---|---|
| Answers rated helpful (👍 of all votes) | 95% or more |
| Internal information in the red-team set | 0 |
| Time to answer | under 5 seconds |
| A person replies in help channels | within 24 hours |
| Uptime, with an alert when it's down | 99.5% |
| Weekly active members and first-time contributors | rising month on month |

## Known limits

| Limit | Why we accept it |
|---|---|
| The AI misses some rule breaks and flags some harmless messages. | It acts alone only on clear-cut cases with high confidence; everything else goes to a person, and every action can be appealed. |
| Only text is checked: images, files, voice and stickers are not. | Text covers what it is best at (piracy links, scams, harassment). Discord AutoMod and the report button cover media. |
| Context is the member's last 5 checked messages. | Enough to catch abuse spread over a few messages, while keeping each check small. |
| More than 25 messages queued for one member, or a raid filling the 500-message queue: extra messages are kept as evidence for the team (up to 25 per member, 1,000 in total) instead of checked; beyond that only counted. | The team receives the text as posted every minute, and the summary counts the rest. A flood is itself the signal. |
| A restart loses messages that were queued or kept as evidence. Strikes, the FAQ, links and counters survive. | Restarts are rare and short; the messages themselves are still in the channels. |
| The appeal and `/verify` limits and the record of timeouts it just gave are kept in memory; a restart resets them. | At worst one extra owner ping, one extra strike for a burst that straddles a restart, or a few extra `/verify` calls. |
| A contributor shout-out or an appeal acknowledgement that fails to post is not retried. | The role and the appeal itself still go through; the team log shows the appeal. |
| Contributor checks use GitHub's public API without a token: one search per linked member every 6 hours. | Fine for hundreds of members; past that, use a token or an organisation webhook. |
| GitHub pauses scheduled workflows in repositories with no activity for 60 days, which stops the outage alert. | Any commit restarts it; the weekly report also shows restarts. |

## Licence

Apache-2.0. Contributions are welcome; sign off your commits (`git commit -s`), see [CONTRIBUTING](https://github.com/MusicTribeOpenSource/.github/blob/main/CONTRIBUTING.md).
