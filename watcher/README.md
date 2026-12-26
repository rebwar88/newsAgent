# newsagent-watch

A small Cloudflare Worker (free plan) that runs every minute. It has no public address.

- **Speed:** when a Telegram channel in `agents.json` has a new post and no round is running, it starts `news_bot.yml` with `after_intake=true`. That round only delivers, so it starts no paid Facebook or health intake.
- **Alarm:** it sends one Telegram message when PNA has not answered for 5 minutes, when newsAgent has had no successful round for 30 minutes, or when its GitHub key is refused, and one message when the problem is over.

newsAgent's five-minute rounds do not depend on it.

## Set up in Cloudflare

| Name | Type | Purpose |
|---|---|---|
| `DB` | D1 database `newsagent-watch` | Last post of each channel and the state of each alarm |
| `GITHUB_TOKEN` | Secret | Fine-grained key for this repository only, Actions: read and write |
| `ALERT_BOT_TOKEN` | Secret | A Telegram bot used only for the alarms |
| `ENROLL_CODE` | Secret | The first person who sends this code to the bot receives the alarms |

Cron trigger: `* * * * *`. The table is `CREATE TABLE state (k TEXT PRIMARY KEY, v TEXT NOT NULL)`.

Each part stays off until its secret exists. The channel list is read again from `agents.json` every hour. Merging a change here does not deploy it: upload `worker.js` to the Worker and keep the existing secrets.

Test: `node --test watcher/worker.test.mjs`
