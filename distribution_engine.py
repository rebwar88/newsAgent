"""Independent destination outbox. No network calls and no secret handling here.

Persist the outbox before invoking any destination. Ambiguous outcomes are
quarantined, not blindly retried. A destination failure never blocks the others.
The caller must supply a durable private checkpoint function.
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import time

DESTINATIONS = ("telegram", "pna", "wordpress")
TERMINAL = {"delivered", "disabled"}
BLOCKED = {"uncertain", "manual_review"}
RETRY_DELAYS = (30, 60, 120, 300, 600, 1800, 3600)
MAX_ATTEMPTS = 12


def utcnow():
    return datetime.now(timezone.utc)


def stamp(now):
    return now.isoformat()


def queue(state):
    data = state.setdefault("distribution_outbox", {})
    if not isinstance(data, dict):
        raise RuntimeError("Invalid distribution outbox")
    return data


def enqueue(state, item, prepared, destinations, checkpoint, now=None, urgent=False):
    now = now or utcnow()
    article_id = str(item.get("id") or "")
    if not article_id or not isinstance(prepared, dict) or not prepared.get("title") or not prepared.get("body"):
        raise ValueError("Missing prepared article identity or content")
    if article_id in queue(state):
        return False
    selected = set(destinations)
    if not selected or not selected.issubset(DESTINATIONS):
        raise ValueError("No valid destinations")
    # Store only delivery metadata and the prepared story, not another raw body.
    fields = ("id", "source", "source_type", "source_name", "source_byline",
              "author", "source_published_at", "fetched_at", "link", "image",
              "image_url", "images", "video", "video_url", "audio", "audio_url",
              "audios", "prepared_method", "international_source")
    metadata = {key: deepcopy(item[key]) for key in fields if key in item}
    metadata["id"] = article_id
    metadata["progress"] = {"method": item.get("prepared_method", "unknown"),
                            "received_at": item.get("fetched_at", stamp(now))}
    job = {"article": metadata, "prepared": deepcopy(prepared),
           "created_at": stamp(now), "urgent": bool(urgent), "targets": {}}
    for dest in DESTINATIONS:
        job["targets"][dest] = {"status": "queued" if dest in selected else "disabled",
                                "attempts": 0, "next_at": stamp(now)}
    # Preserve an already confirmed first part when migrating an old pending article.
    if item.get("telegram_delivery"):
        job["article"]["telegram_delivery"] = deepcopy(item["telegram_delivery"])
    queue(state)[article_id] = job
    checkpoint()
    return True


def recover(state, checkpoint):
    """A crash after a remote side effect cannot be distinguished from success."""
    changed = False
    for job in queue(state).values():
        for target in job["targets"].values():
            if target["status"] == "sending":
                target.update(status="uncertain", reason="interrupted_delivery", updated_at=stamp(utcnow()))
                changed = True
    if changed:
        checkpoint()


def due(target, now):
    if target.get("status") not in ("queued", "retry"):
        return False
    try:
        return datetime.fromisoformat(target["next_at"]) <= now
    except (TypeError, ValueError, KeyError):
        return False


def eligible(state, dest, now=None):
    now = now or utcnow()
    jobs = [(ident, job) for ident, job in queue(state).items() if due(job["targets"][dest], now)]
    # Confirmed first Telegram part must finish before another story; otherwise
    # breaking stories first, then oldest prepared article.
    def order(pair):
        _, job = pair
        article = job["article"]
        partial = dest == "telegram" and (article.get("telegram_delivery", {}).get("sent") == 1
                                          or article.get("telegram_media_sent"))
        return (not bool(partial), not job.get("urgent", False), job["created_at"])
    return sorted(jobs, key=order)


def dispatch_one(state, article_id, dest, sender, checkpoint, now=None):
    """Sender returns (status, reason, optional retry seconds).

    'retry' is reserved for a confirmed failure without a remote side effect
    or a verified idempotent endpoint. 'uncertain' requires reconciliation.
    """
    now = now or utcnow()
    job = queue(state)[article_id]
    target = job["targets"][dest]
    if not due(target, now):
        return False
    target.update(status="sending", attempts=target["attempts"] + 1, updated_at=stamp(now))
    checkpoint()  # No network if durable persistence failed.
    try:
        outcome, reason, retry_after = sender(job, checkpoint)
    except Exception as exc:
        outcome, reason, retry_after = "uncertain", type(exc).__name__, 0
    if outcome not in ("delivered", "retry", "uncertain", "manual_review"):
        outcome, reason = "uncertain", "invalid_sender_response"
    if outcome == "retry" and target["attempts"] >= MAX_ATTEMPTS:
        outcome, reason = "manual_review", "retry_limit"
    target.update(status=outcome, reason=str(reason)[:120], updated_at=stamp(utcnow()))
    if outcome == "retry":
        delay = max(RETRY_DELAYS[min(target["attempts"] - 1, len(RETRY_DELAYS) - 1)],
                    min(max(int(retry_after or 0), 0), 86400))
        target["next_at"] = stamp(utcnow() + timedelta(seconds=delay))
    if outcome == "delivered":
        target["delivered_at"] = stamp(utcnow())
    checkpoint()
    print("DISTRIBUTION_RESULT", dest, outcome, article_id)
    return outcome == "delivered"


def summaries(state):
    result = {dest: {} for dest in DESTINATIONS}
    for job in queue(state).values():
        for dest, target in job["targets"].items():
            status = target["status"]
            result[dest][status] = result[dest].get(status, 0) + 1
    return result


def compact(state, checkpoint, seen_ids):
    """Remove only completed jobs whose source ID was durably registered.
    Keep bounded receipt metadata, no story text. Never discard failed jobs.
    """
    receipts = state.setdefault("distribution_receipts", [])
    finished = []
    for ident, job in queue(state).items():
        if ident in seen_ids and all(t["status"] in TERMINAL for t in job["targets"].values()):
            receipts.append({"id": ident, "targets": {k: {"status": v["status"],
                             "delivered_at": v.get("delivered_at")} for k, v in job["targets"].items()}})
            finished.append(ident)
    for ident in finished:
        del queue(state)[ident]
    if finished:
        del receipts[:-500]
        checkpoint()
    return len(finished)
