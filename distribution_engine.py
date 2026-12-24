"""Independent destination outbox. No network calls and no secret handling here.

Persist the outbox before invoking any destination. Ambiguous outcomes are
quarantined, not blindly retried. A destination failure never blocks the others.
The caller must supply a durable private checkpoint function.
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from threading import RLock, Event
from concurrent.futures import ThreadPoolExecutor
import re
import time

import live_signals

DESTINATIONS = ("telegram", "pna", "wordpress")
TERMINAL = {"delivered", "disabled"}
BLOCKED = {"uncertain", "manual_review"}
# Problems of one story, which say nothing about the Telegram route itself.
STORY_ONLY_REASONS = {"translation_pending", "article_exceeds_two_messages", "multipart_signature_changed"}
RETRY_DELAYS = (30, 60, 120, 300, 600, 1800, 3600)
MAX_ATTEMPTS = 12
# PNA upserts by source and external ID, so repeating a request cannot create a
# second story. Telegram and WordPress have no such verified guarantee.
IDEMPOTENT = {"pna"}
MAX_PRIORITY_WAIT = timedelta(minutes=45)


def _resolve(dest, outcome):
    return "retry" if outcome == "uncertain" and dest in IDEMPOTENT else outcome


def article_agent_key(article):
    """Return a bounded, stable producer key for delivery accounting."""
    key = article.get("agent_key") if isinstance(article, dict) else None
    if not key and isinstance(article, dict):
        if article.get("health_inbox") is True:
            key = "health"
        elif article.get("government_inbox") is True:
            key = "government"
    if not isinstance(key, str) or not key.strip():
        return "unknown"
    return re.sub(r"[^a-z0-9_-]+", "_", key.strip().lower())[:40] or "unknown"


def _record_agent_delivery(state, article, dest, delivered_at):
    agent = article_agent_key(article)
    totals = state.setdefault("distribution_agent_totals", {})
    by_destination = totals.setdefault(agent, {})
    route = by_destination.setdefault(dest, {"delivered": 0})
    route["delivered"] = int(route.get("delivered", 0)) + 1
    route["last_delivered_at"] = delivered_at


def agent_delivery_totals(state):
    """Cumulative, durable successful deliveries, retained after outbox compaction."""
    totals = state.get("distribution_agent_totals", {})
    return deepcopy(totals) if isinstance(totals, dict) else {}


def agent_pending_summaries(state):
    """Current non-terminal delivery states, separated by producer and destination."""
    result = {}
    for job in queue(state).values():
        article = job.get("article", {})
        agent = article_agent_key(article)
        for dest, target in job.get("targets", {}).items():
            status = target.get("status", "unknown")
            if status in TERMINAL:
                continue
            result.setdefault(agent, {}).setdefault(dest, {})
            bucket = result[agent][dest]
            bucket[status] = bucket.get(status, 0) + 1
    return result


def agent_failure_summaries(state):
    """Summarize retained retry/ambiguous failures without exposing article data."""
    result = {}
    for job in queue(state).values():
        article = job.get("article", {})
        agent = article_agent_key(article)
        for dest, target in job.get("targets", {}).items():
            status = target.get("status", "unknown")
            if status not in (BLOCKED | {"retry"}):
                continue
            reason = target.get("reason") or "unknown"
            token = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(reason)).strip("_")[:80] or "unknown"
            bucket = result.setdefault(agent, {}).setdefault(dest, {}).setdefault(status, {})
            bucket[token] = bucket.get(token, 0) + 1
    return result


def utcnow():
    return datetime.now(timezone.utc)


def stamp(now):
    return now.isoformat()


def queue(state):
    data = state.setdefault("distribution_outbox", {})
    if not isinstance(data, dict):
        raise RuntimeError("Invalid distribution outbox")
    return data


def enqueue(state, item, prepared, destinations, checkpoint, now=None, urgent=False, priority=1):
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
              "audios", "prepared_method", "international_source", "government_official",
              "government_region", "topics", "tags", "source_page", "category", "health_category", "health_inbox", "government_inbox", "agent_key")
    metadata = {key: deepcopy(item[key]) for key in fields if key in item}
    metadata["id"] = article_id
    metadata["progress"] = {"method": item.get("prepared_method", "unknown"),
                            "received_at": item.get("fetched_at", stamp(now))}
    job = {"article": metadata, "prepared": deepcopy(prepared),
           "created_at": stamp(now), "urgent": bool(urgent), "priority": priority, "targets": {}}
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
        for dest, target in job["targets"].items():
            if target["status"] == "sending":
                target.update(status="uncertain", reason="interrupted_delivery", updated_at=stamp(utcnow()))
                changed = True
            if target["status"] == "uncertain" and dest in IDEMPOTENT:
                target.update(status="retry", next_at=stamp(utcnow()), updated_at=stamp(utcnow()))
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
    pause = state.get("distribution_route_pause", {}).get(dest)
    if pause:
        try:
            if datetime.fromisoformat(pause) > now:
                return []
        except (TypeError, ValueError):
            raise RuntimeError("Invalid destination cooldown")
    jobs = [(ident, job) for ident, job in queue(state).items() if due(job["targets"][dest], now)]
    # Confirmed first Telegram part must finish before another story; otherwise
    # breaking stories first, then oldest prepared article.
    def order(pair):
        _, job = pair
        article = job["article"]
        partial = dest == "telegram" and (article.get("telegram_delivery", {}).get("sent") == 1
                                          or article.get("telegram_media_sent"))
        # Priority orders busy queues, but a long wait always wins over it.
        waited = now - datetime.fromisoformat(job["created_at"]) > MAX_PRIORITY_WAIT
        priority = 0 if waited else job.get("priority", 1)
        return (not bool(partial), not job.get("urgent", False), priority, job["created_at"])
    return sorted(jobs, key=order)


def dispatch_one(state, article_id, dest, sender, checkpoint, now=None, lock=None):
    """Claim and persist before sending; isolate worker mutations from shared state."""
    now = now or utcnow()
    lock = lock or RLock()
    with lock:
        job = queue(state)[article_id]
        target = job["targets"][dest]
        if not due(target, now):
            return False
        target.update(status="sending", attempts=target["attempts"] + 1, updated_at=stamp(now))
        checkpoint()
        local_job = deepcopy(job)

    def save_progress():
        # Only Telegram owns these per-message delivery checkpoints.
        if dest != "telegram":
            return
        with lock:
            original = queue(state)[article_id]["article"]
            for key, value in local_job["article"].items():
                if key.startswith("telegram_"):
                    original[key] = deepcopy(value)
            checkpoint()

    try:
        outcome, reason, retry_after = sender(local_job, save_progress)
    except Exception as exc:
        outcome, reason, retry_after = "uncertain", type(exc).__name__, 0
    if outcome not in ("delivered", "retry", "uncertain", "manual_review"):
        outcome, reason = "uncertain", "invalid_sender_response"
    outcome = _resolve(dest, outcome)
    with lock:
        job = queue(state)[article_id]
        target = job["targets"][dest]
        if dest == "telegram":
            for key, value in local_job["article"].items():
                if key.startswith("telegram_"):
                    job["article"][key] = deepcopy(value)
        if outcome == "retry" and target["attempts"] >= MAX_ATTEMPTS:
            outcome, reason = "manual_review", "retry_limit"
        target.update(status=outcome, reason=str(reason)[:120], updated_at=stamp(utcnow()))
        if outcome == "retry":
            delay = max(RETRY_DELAYS[min(target["attempts"] - 1, len(RETRY_DELAYS) - 1)],
                        max(int(retry_after or 0), 0))
            target["next_at"] = stamp(utcnow() + timedelta(seconds=delay))
            if reason == "rate_limited":
                state.setdefault("distribution_route_pause", {})[dest] = target["next_at"]
        if outcome == "delivered":
            target["delivered_at"] = stamp(utcnow())
            state.setdefault("distribution_last_delivered", {})[dest] = target["delivered_at"]
            _record_agent_delivery(state, local_job["article"], dest, target["delivered_at"])
        checkpoint()
    reason_token = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(reason))[:100] or "unknown"
    print("DISTRIBUTION_RESULT", dest, outcome, "agent=" + article_agent_key(local_job["article"]),
          "reason=" + reason_token)
    return outcome == "delivered"


def drain(state, senders, checkpoint, max_per_destination=10, seconds=60, telegram_interval=None):
    """Three concurrent lanes, one in-flight request per destination.

    Only the locked checkpoint sections share mutable state or the database
    connection. A failed destination does not block other workers. The
    deadline limits new claims; an already-started request may finish later.
    """
    lock, stop = RLock(), Event()
    deadline = time.monotonic() + seconds
    counts = {dest: 0 for dest in senders}

    def run_lane(dest, sender):
        try:
            limit = max_per_destination.get(dest, 10) if isinstance(max_per_destination, dict) else max_per_destination
            for _ in range(limit):
                if stop.is_set() or time.monotonic() >= deadline:
                    break
                with lock:
                    jobs = eligible(state, dest)
                    if not jobs:
                        break
                    ident, job = jobs[0]
                    if dest == "telegram" and telegram_interval:
                        last = state.get("distribution_last_delivered", {}).get(dest)
                        if last:
                            age = (utcnow() - datetime.fromisoformat(last)).total_seconds()
                            delay = telegram_interval(len(jobs), job.get("urgent", False))
                            if age < delay:
                                # No long sleeps in a scheduled runner.
                                wait = delay - age
                                if wait > 60 or time.monotonic() + wait >= deadline:
                                    break
                            else:
                                wait = 0
                        else:
                            wait = 0
                    else:
                        wait = 0
                if wait and stop.wait(wait):
                    break
                if stop.is_set() or time.monotonic() >= deadline:
                    break
                if dispatch_one(state, ident, dest, sender, checkpoint, lock=lock):
                    counts[dest] += 1
        except BaseException:
            stop.set()
            raise

    with ThreadPoolExecutor(max_workers=len(senders) or 1) as pool:
        futures = [pool.submit(run_lane, dest, sender) for dest, sender in senders.items()]
        for future in futures:
            future.result()
    return counts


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
            receipts.append({"id": ident, "agent_key": article_agent_key(job.get("article", {})),
                             "targets": {k: {"status": v["status"],
                             "delivered_at": v.get("delivered_at")} for k, v in job["targets"].items()}})
            finished.append(ident)
    for ident in finished:
        del queue(state)[ident]
    if finished:
        del receipts[:-500]
        checkpoint()
    return len(finished)

def drain_batch(state, senders, durable_checkpoint, max_per_destination=10, seconds=60, telegram_interval=None):
    """Claim bounded batches atomically, then send in independent lanes.

    Remote JSON storage needs far fewer writes than a per-request database.
    One confirmed checkpoint claims the batch, one confirms outcomes. A
    confirmed Telegram intermediate part is committed before the next part.
    If the process dies, unconfirmed claims are quarantined for reconciliation
    (including claims not yet attempted). They are never silently retried.
    """
    lock, stop = RLock(), Event()
    counts = {dest: 0 for dest in senders}
    claimed = {dest: [] for dest in senders}
    backlog = {}
    now = utcnow()
    for dest in senders:
        available = eligible(state, dest, now)
        backlog[dest] = len(available)
        limit = max_per_destination.get(dest, 10) if isinstance(max_per_destination, dict) else max_per_destination
        for ident, job in available[:max(0, limit)]:
            target = job["targets"][dest]
            original = deepcopy(target)
            target.update(status="sending", attempts=target["attempts"] + 1, updated_at=stamp(now))
            claimed[dest].append((ident, original))
    if not any(claimed.values()):
        return counts

    # No remote send if the complete batch claim was not persisted.
    durable_checkpoint()
    deadline = time.monotonic() + seconds

    def commit_progress():
        try:
            durable_checkpoint()
        except BaseException:
            stop.set()
            raise

    def run_lane(dest, sender):
        for index, (ident, original) in enumerate(claimed[dest]):
            if stop.is_set() or time.monotonic() >= deadline:
                break
            if dest == "telegram" and telegram_interval:
                with lock:
                    job = queue(state)[ident]
                    last = state.get("distribution_last_delivered", {}).get(dest)
                    delay = telegram_interval(max(1, backlog[dest] - index), job.get("urgent", False))
                    age = (utcnow() - datetime.fromisoformat(last)).total_seconds() if last else delay
                    wait = max(0, delay - age)
                if wait and (time.monotonic() + wait >= deadline or stop.wait(wait)):
                    break
            if stop.is_set() or time.monotonic() >= deadline:
                break
            with lock:
                local_job = deepcopy(queue(state)[ident])

            def save_progress():
                if dest != "telegram":
                    return
                with lock:
                    if stop.is_set():
                        raise RuntimeError("Checkpoint lane stopped")
                    stored = queue(state)[ident]["article"]
                    for key, value in local_job["article"].items():
                        if key.startswith("telegram_"):
                            stored[key] = deepcopy(value)
                    commit_progress()

            live = {"agent": article_agent_key(local_job["article"]), "dest": dest,
                    "title": local_job["prepared"].get("title")}
            live_signals.emit("sending", ident, count=local_job["targets"][dest]["attempts"], **live)
            try:
                outcome, reason, retry_after = sender(local_job, save_progress)
            except Exception as exc:
                if stop.is_set():
                    raise
                outcome, reason, retry_after = "uncertain", type(exc).__name__, 0
            if outcome not in ("delivered", "retry", "uncertain", "manual_review"):
                outcome, reason, retry_after = "uncertain", "invalid_sender_response", 0
            ambiguous = outcome == "uncertain"
            outcome = _resolve(dest, outcome)
            with lock:
                job = queue(state)[ident]
                target = job["targets"][dest]
                if dest == "telegram":
                    for key, value in local_job["article"].items():
                        if key.startswith("telegram_"):
                            job["article"][key] = deepcopy(value)
                if outcome == "retry" and target["attempts"] >= MAX_ATTEMPTS:
                    outcome, reason = "manual_review", "retry_limit"
                target.update(status=outcome, reason=str(reason)[:120], updated_at=stamp(utcnow()))
                if outcome == "retry":
                    delay = max(RETRY_DELAYS[min(target["attempts"] - 1, len(RETRY_DELAYS) - 1)],
                                max(int(retry_after or 0), 0))
                    target["next_at"] = stamp(utcnow() + timedelta(seconds=delay))
                    if reason == "rate_limited":
                        state.setdefault("distribution_route_pause", {})[dest] = target["next_at"]
                elif outcome == "delivered":
                    target["delivered_at"] = stamp(utcnow())
                    state.setdefault("distribution_last_delivered", {})[dest] = target["delivered_at"]
                    _record_agent_delivery(state, local_job["article"], dest, target["delivered_at"])
                    counts[dest] += 1
                live_signals.emit({"delivered": "delivered", "retry": "send_retry"}.get(outcome, "send_failed"),
                                  ident, reason=None if outcome == "delivered" else reason,
                                  count=target["attempts"], **live)
                reason_token = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(reason))[:100] or "unknown"
                print("DISTRIBUTION_RESULT", dest, outcome, "agent=" + article_agent_key(local_job["article"]),
                      "reason=" + reason_token)
            # Stop only this lane on rate limits, ambiguous transport or bad
            # destination configuration. Other destinations continue.
            if ambiguous or reason in (
                "rate_limited", "missing_or_invalid_destination_config",
                "telegram_destination_not_configured", "http_401", "http_403",
                "http_404", "http_405", "connection_timeout", "connection_not_established"
            ):
                break
            if dest == "telegram" and outcome != "delivered" and reason not in STORY_ONLY_REASONS:
                break

        # Only the live worker knows which claims were never attempted. Release
        # those unchanged on normal completion, never during crash recovery.
        with lock:
            if not stop.is_set():
                for ident, original in claimed[dest]:
                    target = queue(state)[ident]["targets"][dest]
                    if target["status"] == "sending":
                        job = queue(state)[ident]
                        job["targets"][dest] = original

    def worker(dest, sender):
        try:
            run_lane(dest, sender)
        except BaseException:
            stop.set()
            raise

    with ThreadPoolExecutor(max_workers=len(senders) or 1) as pool:
        futures = [pool.submit(worker, dest, sender) for dest, sender in senders.items() if claimed[dest]]
        for future in futures:
            future.result()
    if stop.is_set():
        raise RuntimeError("Distribution checkpoint failed; claims remain quarantined")
    durable_checkpoint()
    return counts
