"""Safely initialize or validate the encrypted NewsAgent state without publishing news."""
import os
import sys

from json_state import GitJsonState


def main():
    key = os.getenv("NEWSAGENT_JSON_KEY", "")
    if not key:
        raise SystemExit("NEWSAGENT_JSON_KEY is required")

    store = GitJsonState(
        key=key,
        bootstrap=True,
        root=".",
        remote="origin",
    )
    try:
        # Report aggregate metadata only; never print article content or IDs.
        queue_names = (
            "pending_items",
            "distribution_outbox",
            "aggregator_sync_pending",
            "dashboard_sync_pending",
        )
        counts = {}
        for name in queue_names:
            value = store.state.get(name, [])
            if isinstance(value, dict):
                counts[name] = sum(len(rows) for rows in value.values() if isinstance(rows, list))
            elif isinstance(value, list):
                counts[name] = len(value)
            else:
                counts[name] = 0

        seen_count = len(store.seen)
        store.release()
        print(
            "STATE_BOOTSTRAP_OK "
            f"generation={store.generation} "
            f"seen_ids={seen_count} "
            f"queues={counts}"
        )
    finally:
        if not store.closed:
            store.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # json_state exceptions intentionally avoid secrets and remote URL details.
        print(f"STATE_BOOTSTRAP_FAILED {type(exc).__name__}: {exc}", file=sys.stderr)
        raise
