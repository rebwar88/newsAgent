"""Read-only reporting for the encrypted distribution outbox; never sends or mutates state."""
import json
import os

import distribution_engine as engine
from json_state import GitJsonState


def main():
    key = os.getenv("NEWSAGENT_JSON_KEY", "")
    if not key:
        raise SystemExit("NEWSAGENT_JSON_KEY is required")

    store = GitJsonState(key, bootstrap=False, read_only=True)
    try:
        state = store.state
        report = {
            "outbox_by_destination": engine.summaries(state),
            "delivered_totals_by_agent_and_destination": engine.agent_delivery_totals(state),
            "pending_by_agent_and_destination": engine.agent_pending_summaries(state),
            "failures_by_agent_destination_and_reason": engine.agent_failure_summaries(state),
        }
        rendered = json.dumps(report, ensure_ascii=False, sort_keys=True)
        print("DISTRIBUTION_READ_ONLY_REPORT " + rendered)

        summary_path = os.getenv("GITHUB_STEP_SUMMARY")
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as summary:
                summary.write("# Distribution outbox diagnostics (read-only)\n\n")
                summary.write("No delivery calls were made and no state was modified.\n\n")
                summary.write(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    finally:
        store.close()


if __name__ == "__main__":
    main()
