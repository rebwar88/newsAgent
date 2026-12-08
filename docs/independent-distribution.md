# Independent distribution — staged rollout

The new engine is disabled by default. The legacy runtime continues until the private database is configured, migration checks pass, and independent distribution is explicitly enabled. No live destination calls are made by the test workflow.

## Design

- Preparation and distribution are separate. Every fully prepared, QA-approved story is atomically queued with its seen ID and fingerprints in PostgreSQL.
- Telegram, PayamNewsAggregator, and WordPress have separate concurrent lanes. Each keeps its own acknowledgment, attempts, cooldown and status.
- Confirmed flood-control responses use backoff. Ambiguous network outcomes are quarantined, not retried blindly. An Idempotency-Key is sent to JSON APIs, but receiver-side idempotency still needs validation; this is not a guarantee of exactly-once delivery.
- Telegram checkpoints the first confirmed long-text part or media caption; only the outstanding part is retried after a confirmed failure. Stories too long for two messages remain in Telegram manual review; other destinations receive unsplit text.
- Failed jobs are never silently truncated or removed from the distribution outbox. Existing preparation-stage expiry still applies to raw unprepared news.
- PostgreSQL uses one direct TLS connection and an exclusive session lock. State and seen IDs are stored together. This first stage checkpoints a JSONB document, not separately indexed per-destination tables; database load must be monitored before scaling.
- Private mode stops committing state and detailed telemetry to the public repository. Only aggregate delivery counts are logged. Previously committed public data and Git history are not removed.

## Activation checklist

1. Create a dedicated private PostgreSQL database (direct endpoint, not a transaction-pooler). Use a TLS connection string, preferably sslmode=verify-full.
2. Set GitHub Actions secret NEWSAGENT_DATABASE_URL; never paste the value into a chat, code or issue.
3. Verify destination secrets and actual receiver response contracts with an approved staging article. Validate database storage, TLS, retention, quotas and backup.
4. Pause scheduled legacy runs and allow active workflows to finish. Ensure legacy outboxes are empty and reconcile any ambiguous legacy delivery. Make a private backup of state and seen IDs.
5. Set repository variables NEWSAGENT_DB_BOOTSTRAP=true and INDEPENDENT_DISTRIBUTION_ENABLED=true together. Bootstrap is refused if legacy deliveries are unresolved. Run one controlled workflow and verify per-destination counts.
6. After successful migration, set NEWSAGENT_DB_BOOTSTRAP=false. Do not simply switch independent mode off: public JSON will be stale. Any rollback requires a coordinated private-state export/reconciliation and controlled cutover to avoid duplicate news.
7. Restore scheduling only after verifying all destination acknowledgments. No new paid API calls or subscription purchases are introduced.

## Reconciliation

On an authorized private machine, run python distribution_admin.py --list to view blocked article IDs and destinations. Verify the remote destination before reconciling. Use --article ID --destination telegram|pna|wordpress --verified delivered|not-delivered --reason "verified evidence". The not-delivered option must only be used after verifying that the outstanding operation did not reach the destination. Never clear a confirmed Telegram first part or media checkpoint. The admin tool records reconciliation history. It does not send any messages.

## Remaining rollout work

Actual production database credentials are not configured by this branch. The current public status dashboard is not updated in private mode; a private authenticated monitoring UI should be connected before general rollout. Existing legacy public state files require a separate retention/visibility review. Verify PNA and WordPress idempotency semantics before enabling automatic retries for ambiguous requests. The live delivery cadence is a conservative starting point and should be tuned using production measurements.
