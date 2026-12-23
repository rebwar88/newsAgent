# Independent distribution — encrypted JSON rollout

**Current rollout state (2026-12-23):** independent distribution is enabled and the encrypted state ref `newsagent-json-state-v1` exists. `NEWSAGENT_SCHEDULE_PAUSED=true` remains in place for controlled validation. The workflow now forces `NEWSAGENT_JSON_BOOTSTRAP=false`; do not re-run the legacy bootstrap against this established state. The procedures below describe initial setup and controlled recovery for a fresh environment. No production schedules should be resumed until receiver delivery and the pending outboxes are reconciled.

## Design and safety

- Preparation and delivery are separated. Telegram, PNA and WordPress have separate concurrent delivery lanes.
- The private state and seen-ID list are serialized as JSON, compressed, authenticated and encrypted using Fernet. The repository's dedicated ref `refs/heads/newsagent-json-state-v1` holds only ciphertext, never a plaintext queue.
- The encrypted control document binds the two data components by hash, tracks a generation number and carries an expiring writer lease. Each write is confirmed by compare-and-swap of that exact state ref. The code branch is never rewritten.
- The state ref intentionally uses parentless rolling snapshots. It retains the current and previous encrypted generation; only this state ref is eligible for a force-with-lease update. GitHub may retain unreachable objects, so this is not a guarantee of history erasure or bounded server-side storage. Do not protect this branch against its intended updates; do not grant such permissions on main.
- If a checkpoint cannot be confirmed, no new send is attempted. A lost response after a send is uncertain and requires reconciliation, not blind retry.
- A delivery batch is claimed in a durable checkpoint before any HTTP request. Lanes then run concurrently, with another checkpoint for outcomes. A confirmed Telegram intermediate part is persisted before sending the next part. A process crash may quarantine an entire unconfirmed batch, including entries not yet attempted; this conservatively prevents duplicate sends. A normally stopped lane restores its unattempted claims.
- PNA is the exception to quarantine: it upserts by source and external ID, so ambiguous PNA results and interrupted PNA claims are retried automatically. Telegram and WordPress still require reconciliation, unless the connection was never opened.
- Destinations, priority and sources of each agent come from `agents.json`. A story that has waited 45 minutes is sent ahead of priority order.
- Known flood-control responses use route-specific backoff. Telegram pace is independent of the two JSON API destinations. The existing source QA and translation requirements remain.
- Other destinations get unsplit prepared Kurdish text. Telegram keeps the two-part constraint; an oversize article is held for manual review. The PNA API uses the source identity plus external article ID for idempotent upsert, covered by its feature tests. WordPress receiver-side idempotency still requires separate verification.
- The legacy JSON file writes also use atomic local replacement; an ephemeral local file alone is not treated as a durable remote checkpoint.
- During explicit bootstrap, legacy `government_sealed` queue envelopes are authenticated and decrypted in memory with `GOVERNMENT_STATE_KEY`, with queue name and item ID checked before the original record is placed in the encrypted private checkpoint. Missing or incorrect keys fail closed; plaintext is never logged and the public legacy files are not rewritten by the migration reader.
- No new paid API or database subscription is introduced. GitHub operations, state size, runner time, and repository storage must be monitored after rollout. The state component reuses ciphertext objects when plaintext is unchanged. Each component has a 24 MiB plaintext safety limit, not a promise of unlimited queue capacity.

## Activation checklist

1. In a trusted terminal generate a separate random 32-byte URL-safe key, for example:
   `python -c "import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"`
   Save a private backup of this key. Losing it makes the encrypted state unreadable. Never paste it into a chat, issue, commit or log.
2. Add repository Actions secret `NEWSAGENT_JSON_KEY` using that value. Verify the repository's workflow permissions allow writes to its dedicated state ref.
3. Set repository variable `NEWSAGENT_SCHEDULE_PAUSED=true`. This skips automatic push/schedule runs while leaving `workflow_dispatch` available. Wait for existing and queued publication workflows to finish or be cancelled. Reconcile any uncertain in-flight deliveries and drain both existing destination outboxes. Take a private backup of the latest legacy state and seen IDs.
4. Set repository variables `NEWSAGENT_JSON_BOOTSTRAP=true` and `INDEPENDENT_DISTRIBUTION_ENABLED=true` together, with the new workflow already on main. Run **Automated News Workflow** once manually from the `main` branch. Migration fails closed if the legacy state is missing/corrupt or holds unresolved delivery operations.
5. After the first controlled migration, verify the encrypted state ref, per-destination acknowledgment counts, runtime and Git overhead. Only then set `NEWSAGENT_JSON_BOOTSTRAP=false` and `NEWSAGENT_SCHEDULE_PAUSED=false` (or remove the pause variable) to restore regular scheduling. Keep `INDEPENDENT_DISTRIBUTION_ENABLED=true`.
6. The workflow refuses legacy publication if the encrypted state ref exists and the independent flag is off. Never simply disable the flag, delete the state branch or restore the older snapshot: first reconcile remote deliveries and privately export the authoritative state under a controlled rollback plan.
7. Private-mode logs report aggregate counts only. The older public status dashboard stops updating in private mode. Existing plaintext in public Git history is not erased by this rollout.

## Reconciliation

On an authorized machine with the repository checkout and the key set in its environment, run `python distribution_admin.py --list` to see blocked article IDs and destinations. Verify the actual receiver before reconciling with `--article ID --destination telegram|pna|wordpress --verified delivered|not-delivered --reason "verified evidence"`. The not-delivered action is only appropriate after verifying the outstanding operation never reached the destination. Do not clear confirmed Telegram part checkpoints. The operator tool records an audit entry and acquires/releases the same state lease; it does not send messages.

## Verification boundaries

The tests use isolated local Git repositories and mocked destination HTTP calls. GitHub's production ref policy, actual network timings, encryption-key provisioning, and receiver acknowledgments require a controlled live rollout. The scheduled legacy runtime remains active until the explicit migration. No database credentials are needed.
