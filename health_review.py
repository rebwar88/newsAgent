"""Human approval gate and PNA delivery. Nothing reaches PNA without a named approval."""
import hashlib
import json

from distribution_transports import send_json
from health_fulltext import retraction_status


def content_hash(row):
    raw = json.dumps([row.get("draft"), row.get("link"), row.get("doi")], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def get(state, ident):
    row = state.get("health_items", {}).get(ident)
    if not row:
        raise ValueError("unknown item id")
    return row


def approve(state, ident, reviewer, now, acknowledge_flags=False):
    row = get(state, ident)
    if not reviewer.strip():
        raise ValueError("reviewer name is required")
    if row.get("retracted") or row.get("review_status") != "pending" or not row.get("draft"):
        raise ValueError("item is not awaiting review")
    if row.get("flags") and not acknowledge_flags:
        raise ValueError("flags must be checked and acknowledged: " + "; ".join(row["flags"]))
    row.update(review_status="approved", reviewer=reviewer.strip()[:100],
               approved_at=now.isoformat(), approved_hash=content_hash(row))


def reject(state, ident, reviewer, now):
    row = get(state, ident)
    if row.get("review_status") in ("sending", "published"):
        raise ValueError("already sent")
    row.update(review_status="rejected", reviewer=reviewer.strip()[:100], rejected_at=now.isoformat())


def job_for(row):
    article = {"id": "health:" + row["id"], "source_type": row["discovery_method"],
               "source_name": row.get("journal") or row["source_name"], "link": row["link"],
               "prepared_method": "gemini", "source_published_at": row.get("source_published_at")}
    # The only extra metadata the existing PNA contract carries is sent for official notices.
    return {"article": article, "prepared": {k: row["draft"][k] for k in ("title", "body")},
            "created_at": row["approved_at"]}


def publish(store, fetch, endpoint, token, now, enabled, limit=5, sender=send_json):
    counts = {"delivered": 0, "held": 0}
    if not enabled:
        print("HEALTH_PUBLISH disabled")
        return counts
    for row in list(store.state.get("health_items", {}).values()):
        if counts["delivered"] >= limit:
            break
        if row.get("review_status") != "approved":
            continue
        if row.get("approved_hash") != content_hash(row):
            row["review_status"] = "pending"  # changed after approval
            counts["held"] += 1
            continue
        retracted = retraction_status(row, fetch)
        if retracted:
            row.update(retracted=True, review_status="blocked_retracted")
        if retracted is not False:
            counts["held"] += 1
            continue
        row["review_status"] = "sending"
        store.durable_checkpoint()  # claim before the network side effect
        outcome, reason, _ = sender("pna", job_for(row), endpoint, token)
        if outcome == "delivered":
            row.update(review_status="published", published_at=now.isoformat())
            counts["delivered"] += 1
        else:
            # Only a definite non-delivery is retried; ambiguity needs a human.
            row.update(review_status="approved" if outcome == "retry" else "uncertain", delivery_reason=reason)
            counts["held"] += 1
        store.durable_checkpoint()
        if outcome != "delivered":
            break
    store.durable_checkpoint()
    return counts
