# PayamNewsAggregator direct delivery

## Current data flow

1. NewsAgent collects source material through its existing collectors and specialist inboxes.
2. NewsAgent applies its existing relevance, Sorani quality, translation and editorial preparation steps.
3. The independent encrypted outbox stores the prepared Kurdish title/body and source metadata.
4. The PNA delivery lane sends the prepared title/body directly to `POST /api/v1/agent/news`. This delivery does not depend on Telegram messages.
5. Telegram and WordPress remain separate destination lanes. A failure in one lane does not cancel an acknowledged delivery to another.

The existing Telegram publication implementation is not replaced by this API path.

## API contract

- Method: `POST`
- Path: `/api/v1/agent/news`
- Authentication: `Authorization: Bearer <token>`
- Transport: HTTPS (loopback HTTP is only allowed for an explicit local development test).
- Batch size: 1–50 items.
- Prepared fields: `title`, `content`, `prepared_method`.
- Attribution fields: `id`, `source_type`, `source_name`, `agent_key`, `link`, `author`, `source_published_at`.
- The panel stores the stable producer key in `news_items.agent_key`.
- The response includes `accepted`, `created`, `existing` and per-agent accepted/created/existing counts.

The panel marks accepted prepared Kurdish content as rewritten and stores it as a completed NewsAgent rewrite. It does not run a second automatic rewrite on this path.

## Agent attribution

The collector assigns an explicit producer key before queueing. Current keys include `health`, `government`, `finance`, `international`, `kurdish`, `news_collection`, `telegram` and `facebook`. Existing explicit keys are preserved.

NewsAgent's encrypted state accumulates confirmed delivery totals by agent and destination. Pending/retry/uncertain counts are reported separately. A confirmed API acknowledgment is not conflated with an ambiguous network outcome.

## GitHub Actions configuration

In `rebwar88/newsAgent`, configure:

- `PAYAM_AGGREGATOR_INGEST_URL`: the full HTTPS endpoint ending in `/api/v1/agent/news`.
- `PAYAM_AGGREGATOR_INGEST_TOKEN`: the matching bearer token.

On the Payam server, set `PAYAM_NEWS_AGENT_TOKEN` in the private environment. Never commit, log or put the token in the URL.

## Safe verification

Do not run a production publishing workflow merely to test the integration. Use the isolated unit/feature tests first. A controlled live test requires the Payam migration to be deployed, the endpoint and matching secrets to be present, and the NewsAgent schedule to remain paused until an operator deliberately resumes it.

Verify all three separately:
1. NewsAgent logs show `DISTRIBUTION_RESULT pna delivered agent=<key> reason=api_acknowledged`.
2. The cumulative `DISTRIBUTION_AGENT_DELIVERED` metric increments for that agent and PNA destination.
3. The Payam newsroom displays the same prepared Kurdish title/body and `agent_key`; repeated delivery must not create a second row for the same source ID.

Unit and feature tests use mocked transports / SQLite. They do not prove production network reachability, server migration status, or panel-level receipt.
