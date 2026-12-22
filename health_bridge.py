"""Read approved health translations into the existing NewsAgent queue."""
import os
from datetime import datetime, timezone
from health_review import content_hash

def candidates(snapshot, seen, pending):
    known = set(seen) | {r.get("id") for r in pending}
    rows = []
    for row in snapshot.get("health_items", {}).values():
        ident = "health:" + row["id"]
        if ident in known or row.get("review_status") not in ("pending", "approved") or row.get("retracted") or not row.get("enriched"):
            continue
        if not row.get("content") or not row.get("title"):
            continue
        if not row.get("draft") and not row.get("translation_error") and row.get("translation_attempts", 0) < 3:
            continue
        draft = row.get("draft") or {"title": row["title"], "body": row["content"]}
        method = "translation" if row.get("draft") else "original_pending_translation"
        rows.append(dict(id=ident, source=row.get("source") or row["source_name"], source_name=row.get("journal") or row["source_name"],
                         source_type="health", title=draft["title"], content=draft["body"],
                         link=row["link"], source_published_at=row.get("source_published_at"),
                         fetched_at=datetime.now(timezone.utc).isoformat(), category="health",
                         health_category=row.get("health_category", "health_news"),
                         tags=["health", row.get("health_category", "health_news")],
                         prepared_text={"title":draft["title"], "body":draft["body"]},
                         prepared_method=method, health_inbox=True))
        known.add(ident)
    return rows

def receive(seen, pending):
    if os.getenv("HEALTH_BRIDGE_ENABLED", "").lower() != "true":
        return []
    try:
        from government_standalone import isolated_storage
        from health_state import BRANCH
        module = isolated_storage()
        module.STATE_BRANCH, module.STATE_REF = BRANCH, "refs/heads/" + BRANCH
        store = module.GitJsonState(os.environ["HEALTH_STATE_KEY"], read_only=True)
        try:
            return candidates(store.state, seen, pending)
        finally:
            store.close()
    except Exception as exc:
        print("HEALTH_BRIDGE deferred:", type(exc).__name__)
        return []
