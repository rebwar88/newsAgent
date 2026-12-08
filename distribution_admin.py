"""Authorized local operator tools. Never invoked by automatic workflows."""
import argparse
import json
import os
from datetime import datetime, timezone
from json_state import GitJsonState
import distribution_engine as engine


def main():
    parser = argparse.ArgumentParser(description="Inspect or reconcile private distribution records.")
    parser.add_argument("--list", action="store_true", help="List blocked job IDs and destinations; no article contents.")
    parser.add_argument("--article")
    parser.add_argument("--destination", choices=engine.DESTINATIONS)
    parser.add_argument("--verified", choices=("delivered", "not-delivered"))
    parser.add_argument("--reason", help="Record verification evidence without credentials or source text.")
    args = parser.parse_args()
    if not args.list and not all((args.article, args.destination, args.verified, args.reason)):
        parser.error("Reconciliation requires article, destination, verified outcome and reason")
    key = os.getenv("NEWSAGENT_JSON_KEY")
    if not key:
        parser.error("Encrypted JSON key is not configured")
    store = GitJsonState(key, bootstrap=False)
    try:
        if args.list:
            print(json.dumps(engine.summaries(store.state), indent=2))
            for ident, job in engine.queue(store.state).items():
                for dest, target in job["targets"].items():
                    if target["status"] in engine.BLOCKED:
                        print(ident, dest, target["status"], target.get("reason", ""))
            store.release()
            return
        job = engine.queue(store.state).get(args.article)
        if not job:
            parser.error("Unknown article ID")
        target = job["targets"][args.destination]
        if target["status"] not in engine.BLOCKED:
            parser.error("Only uncertain or manual-review records can be reconciled")
        now = datetime.now(timezone.utc).isoformat()
        audit = target.setdefault("reconciliation", [])
        audit.append({"previous_status": target["status"], "verified": args.verified,
                      "reason": args.reason[:500], "at": now})
        if args.verified == "delivered":
            target.update(status="delivered", delivered_at=now, updated_at=now, reason="operator_verified")
        else:
            # Any confirmed Telegram first part/media remains checkpointed.
            # Verify only the outstanding operation before choosing this action.
            target.update(status="retry", attempts=0, next_at=now, updated_at=now,
                          reason="operator_verified_not_delivered")
        store.release()
        print("Reconciled", args.article, args.destination, target["status"])
    finally:
        store.close()


if __name__ == "__main__":
    main()
