"""Import only public-ready notices from the encrypted government inbox."""
import json
import os
from datetime import datetime, timezone, timedelta
from urllib.parse import urlparse

from government_delivery import legacy_id
from government_tags import tag

QUEUES = ("pending_items", "dashboard_sync_pending", "aggregator_sync_pending")


def fields(item):
    if item.get("government_official") is not True:
        return {}
    tag(item)
    return {k:item[k] for k in ("government_official","government_region","topics","tags") if k in item}


def candidates(snapshot, seen, pending, now):
    known = seen.union(row["id"] for row in pending if row.get("id"))
    receipts = snapshot.get("government_receipts", {})
    result = []
    skipped = {}
    def skip(reason):
        skipped[reason] = skipped.get(reason, 0) + 1
    for item in snapshot.get("pending_items", []):
        uid = item.get("id")
        if (not uid or uid in receipts or uid in snapshot.get("government_review_queue", {})
                or item.get("government_official") is not True or item.get("review_status")
                or not (item.get("content") or "").strip()):
            skip("not_ready_or_receipted")
            continue
        try:
            link = urlparse(item["link"])
            if link.scheme != "https" or link.netloc not in (
                    "www.facebook.com","facebook.com","m.facebook.com","gov.krd","t.me"):
                skip("link_not_allowed")
                continue
            published = datetime.fromisoformat(item["source_published_at"])
            if item.get("source_date_precision") == "day":
                if not 0 <= (now.astimezone(timezone(timedelta(hours=3))).date()-published.date()).days <= 1:
                    skip("date_outside_window")
                    continue
            elif not -timedelta(minutes=10) <= now-published <= timedelta(hours=48):
                skip("date_outside_window")
                continue
            canonical = legacy_id(item)
        except (KeyError, ValueError, TypeError):
            skip("invalid_metadata")
            continue
        if canonical in known or uid in known:
            skip("already_known")
            continue
        row = {k:item[k] for k in ("source","source_name","source_type","source_published_at",
            "source_date_precision","source_page","title","content","link","image","images","video",
            "collector","government_official","finance_priority","topics","tags","editor_verified_ocr") if k in item}
        row.update(id=canonical, agent_key="government", government_inbox=True, fetched_at=now.isoformat())
        tag(row)
        result.append(row)
        known.add(canonical)
    print("GOV_BRIDGE skipped", json.dumps(skipped, sort_keys=True))
    return result


def receive(seen, pending):
    if os.getenv("GOVERNMENT_STANDALONE_ENABLED","").lower() != "true":
        return []
    try:
        from government_standalone import isolated_storage
        store = isolated_storage().GitJsonState(os.environ["GOVERNMENT_STATE_KEY"], read_only=True)
        rows = candidates(store.state, seen, pending, datetime.now(timezone.utc))
        print("GOV_NEWSAGENT inbox",len(store.state["pending_items"]),"new",len(rows))
        return rows
    except Exception as exc:
        print("::warning::Government inbox deferred; retry next run:",type(exc).__name__)
        return []


def reconcile(store, seen):
    # Only retire IDs observed in a committed newsAgent snapshot. Never assert delivery.
    pending = store.state["pending_items"]
    retired = 0
    for row in pending[:]:
        uid = row["id"]
        if uid not in store.state.get("government_receipts",{}) and legacy_id(row) in seen:
            store.seen.add(uid)
            pending.remove(row)
            retired += 1
    print("GOV_NEWSAGENT handled IDs",retired,"awaiting",len(pending))


def protect(state, decrypt=False):
    """Keep government work and retry bodies encrypted on the legacy public branch."""
    result = dict(state)
    for name in QUEUES:
        if name not in state:
            continue
        items = []
        for row in state[name]:
            if decrypt and "government_sealed" in row:
                from cryptography.fernet import Fernet
                raw = Fernet(os.environ["GOVERNMENT_STATE_KEY"]).decrypt(row["government_sealed"].encode())
                decoded = json.loads(raw)
                if decoded["queue"] != name or decoded["item"]["id"] != row["id"]:
                    raise RuntimeError("Invalid government queue envelope")
                row = decoded["item"]
            elif not decrypt and (row.get("item") or row).get("government_inbox"):
                from cryptography.fernet import Fernet
                raw = json.dumps({"queue":name,"item":row},ensure_ascii=False).encode()
                row = {"id":row["id"],"government_sealed":Fernet(os.environ["GOVERNMENT_STATE_KEY"]).encrypt(raw).decode()}
            items.append(row)
        result[name] = items
    return result
