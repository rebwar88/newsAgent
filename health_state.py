"""JSON state: deduplication, scheduling and source health. No database."""
import hashlib
import json
import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

MAX_ITEMS = 1500
MAX_KEYS = 60000
MAX_STATE_BYTES = 12 * 1024 * 1024  # well under the 24 MB checkpoint limit
BRANCH = "health-intelligence-state-v1"


def normalize_doi(value):
    value = re.sub(r"(?i)^(https?://(dx\.)?doi\.org/|doi:\s*)", "", str(value or "").strip())
    return value.lower().rstrip(".") if value.startswith("10.") else None


def canonical_url(url):
    p = urlparse(url)
    query = [(k, v) for k, v in parse_qsl(p.query) if not re.match(r"(?i)(utm_|fbclid|gclid|rss|cmp$)", k)]
    return urlunparse(("https", p.netloc.lower().removeprefix("www."), p.path.rstrip("/"), "",
                       urlencode(sorted(query)), ""))


def keys_for(row):
    keys = []
    if normalize_doi(row.get("doi")):
        keys.append("doi:" + normalize_doi(row["doi"]))
    if row.get("pmid"):
        keys.append("pmid:" + str(row["pmid"]))
    keys.append("url:" + canonical_url(row["link"]))
    title = re.sub(r"\W+", " ", unicodedata.normalize("NFKC", row["title"]).casefold()).strip()
    if len(title) >= 40:
        # A preprint and its later peer-reviewed version are different records.
        keys.append(f"title:{int(bool(row.get('preprint')))}:{title}")
    return [hashlib.sha256(k.encode()).hexdigest()[:32] for k in keys]


def add_item(state, row, now):
    """Return the new item id, or None for a duplicate. Retractions still propagate."""
    index = state.setdefault("health_keys", {})
    items = state.setdefault("health_items", {})
    keys = keys_for(row)
    match = next((index[k] for k in keys if k in index), None)
    if match:
        for key in keys:
            index.setdefault(key, match)
        if row.get("retracted") and match in items:
            items[match].update(retracted=True, review_status="blocked_retracted")
        return None
    ident = keys[0]
    items[ident] = dict(row, id=ident, doi=normalize_doi(row.get("doi")), fetched_at=now.isoformat(), review_status="blocked_retracted" if row.get("retracted") else "pending")
    for key in keys:
        index[key] = ident
    return ident


def prune(state):
    items = state.get("health_items", {})
    for row in items.values():
        if row.get("review_status") in ("rejected", "published", "blocked_retracted"):
            row["content"] = ""  # decision is final; keep identity and receipt only
    def size(row):
        return len(json.dumps(row, ensure_ascii=False).encode())
    total = sum(size(r) for r in items.values())
    if len(items) > MAX_ITEMS or total > MAX_STATE_BYTES:
        # Never drop approved or in-flight editorial work.
        removable = sorted((i for i, r in items.items()
                            if r.get("review_status") in ("published", "rejected", "blocked_retracted")),
                           key=lambda i: items[i]["fetched_at"])
        for ident in removable:
            if len(items) <= MAX_ITEMS and total <= MAX_STATE_BYTES:
                break
            total -= size(items.pop(ident))
    index = state.get("health_keys", {})
    for key in list(index)[:max(0, len(index) - MAX_KEYS)]:
        del index[key]


def due_sources(state, sources, now, limit=25):
    health = state.setdefault("health_sources", {})
    due = []
    for source in sources:
        if source.get("enabled") is not True:
            continue
        next_due = health.get(source["url"], {}).get("next_due")
        if not next_due or datetime.fromisoformat(next_due) <= now:
            due.append((next_due or "", source["url"], source))
    return [row[2] for row in sorted(due, key=lambda r: r[:2])][:limit]


def record(state, source, now, count, method, errors):
    info = state.setdefault("health_sources", {}).setdefault(source["url"], {"failures": 0})
    interval = max(15, int(source.get("interval_minutes", 60)))
    failed = method is None and not (errors and all(e.endswith(":empty") for e in errors))
    info["failures"] = info["failures"] + 1 if failed else 0
    wait = min(interval * 2 ** min(info["failures"], 8), 1440) if failed else interval
    info.update(last_checked=now.isoformat(), next_due=(now + timedelta(minutes=wait)).isoformat(),
                last_count=count, method=method, errors=errors[-7:],
                status="failing" if info["failures"] >= 6 else "degraded" if info["failures"] >= 3
                else "retrying" if failed else "ok")
    if method:
        info["last_success"] = now.isoformat()


class LocalStore:
    """For dry runs and tests. Production uses the encrypted Git checkpoint."""
    def __init__(self, path):
        self.path = Path(path)
        self.state = json.loads(self.path.read_text("utf-8")) if self.path.exists() else {"pending_items": []}

    def durable_checkpoint(self):
        temp = self.path.with_name(self.path.name + ".tmp")
        temp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), "utf-8")
        os.replace(temp, self.path)

    def release(self):
        self.durable_checkpoint()

    def close(self):
        pass


def open_store(local=None, bootstrap=False):
    if local:
        return LocalStore(local)
    from government_standalone import isolated_storage
    module = isolated_storage()  # private instance; never touches news or government refs
    module.STATE_BRANCH, module.STATE_REF = BRANCH, "refs/heads/" + BRANCH
    return module.GitJsonState(os.environ["HEALTH_STATE_KEY"], bootstrap=bootstrap)
