"""Private PostgreSQL checkpoint store for the independent distribution rollout.

A single session advisory lock prevents two agents modifying the checkpoint.
State and seen IDs are committed together. No fallback to public JSON on errors.
The initial bootstrap is explicit; credentials and data are never logged here.
"""
import json
import os

LOCK_ID = 723960851
STORE_ID = "newsagent-distribution-v1"


class PrivateStateStore:
    def __init__(self, dsn):
        import psycopg
        from psycopg.conninfo import conninfo_to_dict
        from psycopg.types.json import Jsonb
        settings = conninfo_to_dict(dsn)
        if settings.get("sslmode") not in ("require", "verify-ca", "verify-full"):
            raise RuntimeError("Private state database requires TLS")
        host = settings.get("host", "")
        if not host or "," in host or "-pooler" in host.lower():
            raise RuntimeError("Private state needs a direct, single PostgreSQL endpoint")
        self.jsonb = Jsonb
        self.conn = psycopg.connect(dsn, connect_timeout=8, autocommit=True)
        try:
            locked = self.conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_ID,)).fetchone()[0]
            if not locked:
                raise RuntimeError("Private state is already locked by another worker")
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS newsagent_checkpoint (
                    agent_id text PRIMARY KEY,
                    state jsonb NOT NULL,
                    seen jsonb NOT NULL,
                    updated_at timestamptz NOT NULL DEFAULT now()
                )
            """)
            row = self.conn.execute("SELECT state, seen FROM newsagent_checkpoint WHERE agent_id=%s", (STORE_ID,)).fetchone()
            if row is None:
                if os.getenv("NEWSAGENT_DB_BOOTSTRAP", "").lower() != "true":
                    raise RuntimeError("Private checkpoint has not been bootstrapped")
                with open("publication_state.json", encoding="utf-8") as f:
                    state = json.load(f)
                with open("seen_urls.json", encoding="utf-8") as f:
                    seen = json.load(f)
                if not isinstance(state, dict) or not isinstance(seen, list):
                    raise RuntimeError("Invalid legacy state")
                # An explicit migration is needed for unacknowledged legacy
                # deliveries; never silently drop or duplicate them.
                if state.get("aggregator_sync_pending") or state.get("dashboard_sync_pending"):
                    raise RuntimeError("Drain legacy destination outboxes before bootstrap")
                if any((x.get("progress") or {}).get("stage") in
                       ("sending", "published", "delivery_failed", "sending_to_aggregator", "aggregator_queued")
                       for x in state.get("pending_items", [])):
                    raise RuntimeError("Reconcile legacy in-flight deliveries before bootstrap")
                self.state = state
                self.seen = set(seen)
                self.checkpoint()
                print("Private checkpoint initialized from legacy files; no remote publication during initialization.")
            else:
                self.state, seen = row
                if not isinstance(seen, list) or not all(isinstance(x, str) for x in seen):
                    raise RuntimeError("Invalid private seen state")
                self.seen = set(seen)
            if not isinstance(self.state, dict):
                raise RuntimeError("Invalid private checkpoint state")
        except BaseException:
            self.conn.close()
            raise

    def checkpoint(self):
        self.conn.execute("""
            INSERT INTO newsagent_checkpoint (agent_id, state, seen, updated_at)
            VALUES (%s, %s, %s, now())
            ON CONFLICT (agent_id) DO UPDATE
              SET state=EXCLUDED.state, seen=EXCLUDED.seen, updated_at=now()
        """, (STORE_ID, self.jsonb(self.state), self.jsonb(sorted(self.seen))))

    def close(self):
        self.conn.close()
