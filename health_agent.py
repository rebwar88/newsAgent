"""Health Intelligence Agent: collect, draft in Sorani, stage for NewsAgent."""
import argparse
import io
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

import health_review
import health_state
import live_signals
from health_discovery import discover
from health_editorial import annotate
from health_fulltext import enrich
from health_net import Fetcher
from health_translate import QuotaExceeded, translatable, translate

ROOT = Path(__file__).resolve().parent
ACTIONS = ("run", "collect", "translate", "status", "list", "show", "approve", "reject", "publish")
RUN_SECONDS = 420  # stays well inside the 900 second state lease
REVIEW_BACKLOG = 200


def flag(name):
    return os.getenv(name, "").lower() == "true"


def load_sources(path=ROOT / "health_sources.json"):
    return json.loads(Path(path).read_text("utf-8"))["sources"]


def collect(store, sources, fetch, now=None, deadline=None, enrich_limit=40):
    now = now or datetime.now(timezone.utc)
    deadline = deadline or time.monotonic() + RUN_SECONDS / 2
    added = []
    enrich_pending(store, fetch, min(deadline, time.monotonic() + 45), enrich_limit)
    for source in health_state.due_sources(store.state, sources, now):
        if time.monotonic() >= deadline:
            break
        with live_signals.checking(source.get("name") or source["url"], "health") as check:
            rows, method, errors = discover(source, fetch)
            for row in rows:
                ident = health_state.add_item(store.state, row, now)
                if ident:
                    added.append(ident)
                    check.received([row], ident=lambda _: "health:" + ident)
            health_state.record(store.state, source, now, len(rows), method, errors)
            if method is None and any(not error.endswith(":empty") for error in errors):
                check.fail(next(e for e in reversed(errors) if not e.endswith(":empty")))
    enrich_pending(store, fetch, deadline, enrich_limit)
    health_state.prune(store.state)
    store.durable_checkpoint()
    return len(added)


def enrich_pending(store, fetch, deadline, limit):
    """Items not reached this run stay queued for the next one."""
    items = store.state.get("health_items", {})
    for ident, row in list(items.items()):
        if limit <= 0 or time.monotonic() >= deadline:
            break
        if not row.get("enriched"):
            items[ident] = annotate(dict(enrich(row, fetch), enriched=True))
            if items[ident].get("not_news"):
                items[ident]["review_status"] = "rejected"
            limit -= 1


def draft(store, key, deadline=None, limit=5, translator=translate, sleep=time.sleep):
    deadline = deadline or time.monotonic() + RUN_SECONDS / 2
    items = store.state.get("health_items", {})
    waiting = sum(1 for r in items.values() if r.get("draft") and r.get("review_status") == "pending")
    # Official alerts first, then newest.
    order = sorted(items.values(), key=lambda r: r["fetched_at"], reverse=True)
    order.sort(key=lambda r: r.get("source_group") not in ("official", "regional"))
    done = 0
    for row in order:
        if done >= limit or waiting + done >= REVIEW_BACKLOG or time.monotonic() >= deadline:
            break
        if (row.get("draft") or not row.get("enriched") or row.get("review_status") != "pending"
                or row.get("translation_attempts", 0) >= 3 or not translatable(row)):
            continue
        row["translation_attempts"] = row.get("translation_attempts", 0) + 1
        try:
            result, info = translator(row, key)
        except QuotaExceeded:
            row["translation_attempts"] -= 1
            print("HEALTH_TRANSLATE quota reached; retry next run")
            break
        if result:
            row.update(draft=result, flags=info)
            row.pop("translation_error", None)
            done += 1
        else:
            row["translation_error"] = info
        store.durable_checkpoint()
        sleep(4)
    return done


def summary(state):
    statuses, sources = {}, {}
    for row in state.get("health_items", {}).values():
        label = "drafted" if row.get("draft") and row["review_status"] == "pending" else row["review_status"]
        statuses[label] = statuses.get(label, 0) + 1
    for info in state.get("health_sources", {}).values():
        sources[info["status"]] = sources.get(info["status"], 0) + 1
    return {"items": statuses, "sources": sources}


def send_private(state):
    """Drafts go only to the restricted Telegram log chat, never to public CI logs."""
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN", ""), os.getenv("TELEGRAM_LOG_CHAT_ID", "")
    if not token or not chat or chat == os.getenv("TELEGRAM_CHAT_ID", ""):
        raise RuntimeError("distinct private log chat required")
    rows = [r for r in state.get("health_items", {}).values()
            if r.get("draft") and r.get("review_status") == "pending"]
    rows.sort(key=lambda r: r["fetched_at"], reverse=True)
    report = [{k: r.get(k) for k in ("id", "draft", "flags", "title", "link", "doi", "content_level",
                                     "health_category", "preprint")} for r in rows[:20]]
    try:
        response = requests.post(f"https://api.telegram.org/bot{token}/sendDocument",
            data={"chat_id": chat, "caption": "Health drafts awaiting editorial review"},
            files={"document": ("health-review.json", io.BytesIO(
                json.dumps(report, ensure_ascii=False, indent=2).encode()), "application/json")},
            timeout=20, allow_redirects=False)
        ok = response.ok and response.json().get("ok") is True
    except (requests.RequestException, ValueError):
        ok = False
    if not ok:
        raise RuntimeError("private review delivery failed")
    print("Health review report delivered:", len(report))


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=ACTIONS)
    parser.add_argument("--local", help="plain JSON state file for dry runs (never publishes)")
    parser.add_argument("--config", default=ROOT / "health_sources.json")
    parser.add_argument("--id", default=os.getenv("HEALTH_REVIEW_ID", ""))
    parser.add_argument("--reviewer", default=os.getenv("HEALTH_REVIEWER", ""))
    parser.add_argument("--ack-flags", action="store_true", default=flag("HEALTH_ACK_FLAGS"))
    args = parser.parse_args(argv)
    if args.action in ("run", "collect", "translate") and not args.local and not flag("HEALTH_AGENT_ENABLED"):
        print("Health agent disabled (HEALTH_AGENT_ENABLED is not true)")
        return
    now = datetime.now(timezone.utc)
    store = health_state.open_store(args.local, bootstrap=args.action in ("run", "collect"))
    start = time.monotonic()
    try:
        if args.action in ("run", "collect"):
            live_signals.start("health")
            print("HEALTH_COLLECT new", collect(store, load_sources(args.config), Fetcher(),
                                                deadline=start + RUN_SECONDS / 2))
            live_signals.finish()
        if args.action == "run" and os.getenv("HEALTH_BRIDGE_ENABLED", "true").lower() == "true":
            print("HEALTH_TRANSLATE deferred to central NewsAgent")
        elif args.action in ("run", "translate"):
            key = os.getenv("HEALTH_GEMINI_API_KEY", "")
            if key:
                print("HEALTH_TRANSLATE drafted", draft(store, key, deadline=start + RUN_SECONDS))
            else:
                print("HEALTH_TRANSLATE skipped: HEALTH_GEMINI_API_KEY not set")
        elif args.action == "list":
            send_private(store.state)
        elif args.action == "show":
            if not args.local:
                raise RuntimeError("show prints drafts and is only for local use")
            print(json.dumps(health_review.get(store.state, args.id), ensure_ascii=False, indent=2))
        elif args.action == "approve":
            health_review.approve(store.state, args.id, args.reviewer, now, args.ack_flags)
        elif args.action == "reject":
            health_review.reject(store.state, args.id, args.reviewer, now)
        elif args.action == "publish":
            raise RuntimeError("Direct PNA delivery disabled; use NewsAgent health bridge")
        print("HEALTH_STATUS", json.dumps(summary(store.state)))
        store.release()
    finally:
        live_signals.finish(failed=True)  # does nothing after a completed collection
        store.close()


if __name__ == "__main__":
    main()
