"""Read health material into the existing NewsAgent queue."""
import os
from datetime import datetime, timezone

def candidates(snapshot, seen, pending):
    known = set(seen) | {r.get("id") for r in pending}
    rows = []
    for row in snapshot.get("health_items", {}).values():
        ident = "health:" + row["id"]
        if ident in known or row.get("review_status") not in ("pending", "approved") or row.get("retracted"):
            continue
        if not row.get("content") or not row.get("title"):
            continue
        from health_editorial import annotate
        row = annotate(dict(row)) if not row.get("health_category") else row
        usable_draft = row.get("draft") if not row.get("flags") else None
        draft = usable_draft or {"title": row["title"], "body": row["content"]}
        method = "translation" if usable_draft else "original_pending_translation"
        item = dict(id=ident, source=row.get("source") or row["source_name"], source_name=row.get("journal") or row["source_name"],
                         source_type="health", agent_key="health", title=draft["title"], content=draft["body"],
                         link=row["link"], source_published_at=row.get("source_published_at"),
                         fetched_at=datetime.now(timezone.utc).isoformat(), category="health",
                         health_category=row.get("health_category", "health_news"),
                         tags=["health", row.get("health_category", "health_news")],
                         health_inbox=True, translation_status=method)
        if row.get("draft") and not row.get("flags"):
            item.update(prepared_text={"title":draft["title"], "body":draft["body"]}, prepared_method=method)
        rows.append(item)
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
            rows = candidates(store.state, seen, pending)
            print("HEALTH_BRIDGE inbox", len(store.state.get("health_items", {})), "new", len(rows))
            return rows
        finally:
            store.close()
    except Exception as exc:
        print("HEALTH_BRIDGE deferred:", type(exc).__name__)
        return []


def fields(item):
    """Stable classification for both legacy and independent PNA ingestion."""
    if not (item.get("health_inbox") or item.get("source_type") == "health" or item.get("category") == "health"):
        return {}
    from health_editorial import CATEGORIES
    kind = item.get("health_category", "health_news")
    if kind not in CATEGORIES:
        kind = "health_news"
    tags = item.get("tags") or []
    if not isinstance(tags, list):
        tags = []
    return {"category": "health", "health_category": kind,
            "topics": ["health"], "tags": list(dict.fromkeys(["health", kind] + [t for t in tags if isinstance(t, str)]))}
