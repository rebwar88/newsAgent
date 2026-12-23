"""Initialize legacy state only when the encrypted checkpoint is absent; otherwise validate read-only."""
import os
import sys
from pathlib import Path

# When executed as `python scripts/bootstrap_json_state.py`, Python places
# the scripts directory (not the repository root) on sys.path. Add the root
# explicitly so the sibling json_state.py module can be imported reliably.
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from json_state import GitJsonState


QUEUE_NAMES = (
    "pending_items",
    "distribution_outbox",
    "aggregator_sync_pending",
    "dashboard_sync_pending",
)


def summary(store):
    counts = {}
    for name in QUEUE_NAMES:
        value = store.state.get(name, [])
        if isinstance(value, dict):
            counts[name] = sum(
                len(rows) for rows in value.values() if isinstance(rows, list)
            )
        elif isinstance(value, list):
            counts[name] = len(value)
        else:
            counts[name] = 0
    return len(store.seen), counts


def main():
    key = os.getenv("NEWSAGENT_JSON_KEY", "")
    if not key:
        raise SystemExit("NEWSAGENT_JSON_KEY is required")

    # First probe without acquiring a lease or writing anything. If the
    # encrypted ref already exists, validate/decrypt it and leave it untouched.
    probe = GitJsonState(
        key=key,
        bootstrap=True,
        root=".",
        remote="origin",
        read_only=True,
    )
    seen_count, counts = summary(probe)

    if probe.head:
        print(
            "STATE_VALIDATED_EXISTING "
            f"generation={probe.generation} "
            f"seen_ids={seen_count} "
            f"queues={counts}"
        )
        return

    # No encrypted ref exists: initialize from guarded legacy_snapshot().
    # GitJsonState refuses unsafe/in-flight legacy queues and writes only the
    # encrypted state branch. No collection, editorial, or delivery code runs.
    store = GitJsonState(
        key=key,
        bootstrap=True,
        root=".",
        remote="origin",
    )
    try:
        seen_count, counts = summary(store)
        store.release()
        print(
            "STATE_BOOTSTRAP_CREATED "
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
