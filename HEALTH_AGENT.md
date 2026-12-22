# Health Intelligence Agent

Flow: discover → deduplicate → fetch accessible text → Gemini Sorani draft → human approval → PNA.
Nothing is collected or published until enabled. No Telegram or WordPress output.

## Setup, in order
1. Push this branch. The workflow runs tests and live source validation. Download the `health-validation`
   artifact, review it and each publisher's terms, then commit the updated `health_sources.json`.
2. Add secrets `HEALTH_STATE_KEY` (`python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"`)
   and `HEALTH_GEMINI_API_KEY` (use a separate free-tier project so news quota is untouched).
3. Merge to `main`, then set variable `HEALTH_AGENT_ENABLED=true`. Scheduled runs only work from `main`.
4. Review: run operation `list` (drafts go to the private log chat), check each against its source,
   then `approve` with item id and your name. `ack_flags` confirms you checked every flag.
5. Test one item against PNA, check how the desk receives it, then set `HEALTH_PNA_PUBLISH_ENABLED=true`
   and run `publish`.

Rollback: unset `HEALTH_AGENT_ENABLED`. State lives only on `health-intelligence-state-v1`.

## Content levels
`full_text` (Europe PMC open access), `page_text` (public page, completeness unverified), `partial_text`,
`abstract`, `summary`, `headline` (never translated). Paywalls are not bypassed.

## Known limits
- Number checking catches figures absent from the source, not wrong meaning; editors must verify.
- Drafts are attributed original summaries, not verbatim translations.
- PNA has no health category field in the known payload; items are identified by the `health:` id prefix.
- Retraction checks use Crossref and PubMed; if a check fails, the item is held.
- DNS is checked before each request but not pinned.

- A queued manual run can be displaced by a newer one in the same concurrency group; confirm with `status`.
- Retractions published after delivery are not monitored.
