"""Government Intelligence: isolated official-page intake, not a publisher.

Requires authorized provider account use and an operator-verified page registry.
No fallback or key rotation. Budget reservations are conservative ceilings,
not actual Apify invoices. No secrets are written into state.
"""
import json
import os
from pathlib import Path
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse, parse_qs

import requests
import apify_facebook as media

ACTOR = "topapi~facebook-page-posts-scraper"
STORE_NAME = "newsagent-government-statements-v1"
KEYWORDS = (
    "ڕاگەیەندراو", "راگەیەندراو", "بەیاننامە", "بڕیار", "بەڕێوەبردن", "فەرمان", "ئاگادارکردنەوە", "مووچە",
    "بودجە", "پشووی فەرمی", "هەڵوێست", "بەیان", "ڕێنمایی", "راگەیاندن", "ڕاگەیاندن",
    "بيان", "تصريح", "قرار", "قرارات", "توضيح", "تنويه", "تعلن", "أعلنت", "اعلنت",
    "توجيه", "أمر", "مرسوم", "تعطيل", "رواتب", "الموازنة", "تحذير", "مجلس الوزراء", "إعلان",
    "statement", "announcement", "decision", "decree", "directive", "advisory", "warning", "cabinet", "salary", "budget",
    "بیانیه", "اطلاعیه", "تصمیم", "مصوبه", "دستور", "هشدار", "اعلام", "تعطیلی",
    "açıklama", "duyuru", "karar", "uyarı", "genelge", "bakanlar kurulu"
)
COURTESY = ("پیرۆزبایی", "سەرەخۆشی", "تهنئة", "تعزية", "congratulations", "condolences", "تسلیت", "tebrik", "başsağlığı")
STRONG = ("بڕیار", "فەرمان", "مووچە", "بودجە", "پشووی فەرمی", "قرار", "مرسوم", "رواتب", "الموازنة", "تحذير",
          "decision", "decree", "salary", "budget", "warning", "مصوبه", "دستور", "karar", "uyarı")
HEALTH_FIELDS = ("actor", "checked_at", "status", "pages", "returned", "unseen", "http_status",
                 "error_type", "reserved_month_cents", "reserved_day_cents", "max_charge_usd",
                 "next_cursor", "max_items")
MAX_CENTS = 1
DAILY_CENTS = 15
MONTHLY_CENTS = 450


def flag(name):
    return os.getenv(name, "").lower() == "true"


def page_key(url):
    """Accept public page URLs only; not posts, share links, groups or lookalike hosts."""
    try:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in ("facebook.com", "www.facebook.com", "m.facebook.com"):
            return None
        if parsed.username or parsed.password or parsed.port is not None or parsed.fragment:
            return None
        path = parsed.path.strip("/")
        if path == "profile.php":
            ids = parse_qs(parsed.query).get("id", [])
            return "id:" + ids[0] if len(ids) == 1 and re.fullmatch(r"\d{5,30}", ids[0]) else None
        if not re.fullmatch(r"[A-Za-z0-9.]{3,100}", path) or path.lower() in (
            "watch", "reels", "groups", "share", "pages", "people", "events", "login", "marketplace", "help"
        ):
            return None
        return "page:" + path.lower()
    except (ValueError, TypeError, AttributeError):
        return None


def load_builtin_sources():
    catalog = json.loads(Path(__file__).with_name("government_sources.json").read_text(encoding="utf-8"))
    if not isinstance(catalog, dict) or catalog.get("schema") != 1 or not isinstance(catalog.get("verified"), list):
        raise ValueError("invalid built-in registry")
    return catalog["verified"]


def registry():
    # Built-in evidence-backed pages are maintained in Git, not entered by users.
    # An optional variable can add explicitly reviewed pages; it cannot replace the built-ins.
    custom = json.loads(os.getenv("GOVERNMENT_FACEBOOK_PAGES") or "[]")
    if not isinstance(custom, list):
        raise ValueError("invalid custom registry")
    result = {}
    media_keys = {page_key(p) for p in media.FACEBOOK_PAGE_URLS}
    for entry in load_builtin_sources() + custom:
        if not isinstance(entry, dict):
            raise ValueError("invalid page entry")
        key = page_key(entry.get("url"))
        name = entry.get("name")
        if not key or key in media_keys or not isinstance(name, str) or not name.strip() or len(name) > 150:
            raise ValueError("invalid or overlapping page")
        if key in result:
            continue  # retain the evidence-backed source identity
        result[key] = {"url": entry["url"], "name": name.strip(),
                       "finance_priority": entry.get("priority") == "finance" and key in ("page:mof.gov.iq", "page:mof.krg")}
    if len(result) > 50:
        raise ValueError("registry exceeds 50 pages")
    return result


def health(state, now, status, **fields):
    info = {"actor": ACTOR, "checked_at": now.isoformat(), "status": status, **fields}
    state["government_apify_health"] = info
    print("GOVERNMENT_APIFY_HEALTH " + json.dumps(info, ensure_ascii=True, sort_keys=True))


def normalize(value):
    return "".join(c for c in unicodedata.normalize("NFKC", value).casefold() if not unicodedata.combining(c))


def official_statement(text):
    value = normalize(text)
    if not any(normalize(k) in value for k in KEYWORDS):
        return False
    if any(normalize(k) in value for k in COURTESY) and not any(normalize(k) in value for k in STRONG):
        return False
    return True


def fetch_government_news(seen, state, checkpoint, now=None):
    """Return normalized candidates for the existing newsAgent editorial pipeline."""
    if not flag("GOVERNMENT_AGENT_ENABLED"):
        return []
    now = now or datetime.now(timezone.utc)
    if not flag("GOVERNMENT_APIFY_AUTHORIZED"):
        health(state, now, "authorization_required")
        return []
    token = os.getenv("GOVERNMENT_APIFY_TOKEN", "")
    if not token:
        health(state, now, "missing_token")
        return []
    if token == media.APIFY_TOKEN:
        health(state, now, "shared_token_rejected")
        return []
    try:
        sources = registry()
        interval = max(60, min(1440, int(os.getenv("GOVERNMENT_APIFY_INTERVAL_MINUTES") or "120")))
        previous = state.get("government_last_apify_at")
        if previous:
            elapsed = now - datetime.fromisoformat(previous)
            if elapsed < timedelta(minutes=interval):
                return []
        ledger = state.get("government_apify_budget", {})
        if not isinstance(ledger, dict):
            raise ValueError("invalid ledger")
        month, day = now.strftime("%Y-%m"), now.strftime("%Y-%m-%d")
        month_used = ledger.get("month_cents", 0) if ledger.get("month") == month else 0
        day_used = ledger.get("day_cents", 0) if ledger.get("day") == day else 0
        if any(type(x) is not int or x < 0 for x in (month_used, day_used)):
            raise ValueError("invalid budget")
        cursor = state.get("government_apify_cursor", 0)
        if type(cursor) is not int or cursor < 0:
            raise ValueError("invalid cursor")
    except (OSError, ValueError, TypeError, OverflowError):
        health(state, now, "invalid_configuration_or_state")
        return []
    if not sources:
        health(state, now, "missing_verified_pages")
        return []
    if month_used + MAX_CENTS > MONTHLY_CENTS or day_used + MAX_CENTS > DAILY_CENTS:
        health(state, now, "budget_limit", reserved_month_cents=month_used, reserved_day_cents=day_used)
        return []
    # Both finance ministries receive permanent slots. Widen the rotation
    # when both are configured so ordinary sources are not starved.
    finance = [key for key in sources if sources[key].get("finance_priority")]
    ordinary = [key for key in sources if key not in finance]
    cursor = cursor % len(ordinary) if ordinary else 0
    # With the expanded registry, eight rotating slots cover up to forty
    # ordinary pages in five successful batches. Preserve request/item caps.
    batch_size = 10 if len(finance) == 2 else 3
    batch = finance[:2] + [ordinary[(cursor+i) % len(ordinary)]
                           for i in range(min(batch_size-len(finance[:2]),len(ordinary)))]
    next_cursor = (cursor+len(batch)-len(finance[:2])) % len(ordinary) if ordinary else 0
    payload = {"startUrls": [sources[k]["url"] for k in batch],
               "keywordFilter": ", ".join(KEYWORDS), "monitorMode": True, "monitorStoreName": STORE_NAME,
               "startDate": "12 hours", "maxPostsPerPage": 5, "maxItems": 5,
               "includePostDetails": False, "captionText": False, "outputFormat": "default"}
    # Reserve worst-case request cap, not actual spending, before making the call.
    state["government_apify_budget"] = {"month": month, "month_cents": month_used + MAX_CENTS,
                                         "day": day, "day_cents": day_used + MAX_CENTS}
    state["government_last_apify_at"] = now.isoformat()
    metrics = {"pages": len(batch), "max_items": 5, "max_charge_usd": MAX_CENTS / 100,
               "reserved_month_cents": month_used + MAX_CENTS, "reserved_day_cents": day_used + MAX_CENTS}
    health(state, now, "requested", **metrics)
    checkpoint()  # if this fails, caller must stop; never make the paid request
    try:
        response = requests.post("https://api.apify.com/v2/acts/" + ACTOR + "/run-sync-get-dataset-items",
                                 headers={"Authorization": "Bearer " + token},
                                 params={"timeout": 90, "maxItems": 5, "maxTotalChargeUsd": MAX_CENTS / 100},
                                 json=payload, timeout=105, allow_redirects=False)
        if not response.ok:
            health(state, now, "http_error", http_status=response.status_code, error_type=media.error_type(response), **metrics)
            return []
        rows = response.json()
        if not isinstance(rows, list):
            health(state, now, "invalid_response", **metrics)
            return []
    except (requests.RequestException, ValueError) as exc:
        health(state, now, "request_error", error_type=type(exc).__name__, **metrics)
        return []
    items = {}
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        page = raw.get("input_url") or raw.get("inputUrl") or raw.get("source_url") or raw.get("sourceUrl") or raw.get("facebookUrl") or ""
        key = page_key(page)
        if key not in batch:
            continue  # never trust an unexpected page or infer the page from display name
        normalized = dict(raw)
        normalized["postUrl"] = raw.get("postUrl") or raw.get("url") or raw.get("topLevelUrl") or ""
        normalized["time"] = raw.get("time") or raw.get("published_at") or raw.get("timestamp")
        normalized["text"] = raw.get("text") or raw.get("message") or ""
        try:
            link = urlparse(str(normalized["postUrl"]))
        except ValueError:
            continue
        if link.scheme != "https" or link.hostname not in ("facebook.com", "www.facebook.com", "m.facebook.com"):
            continue
        if not official_statement(str(normalized["text"])):
            continue
        item = media.post_to_item(normalized, sources[key]["url"], now)
        if not item or item["id"] in seen:
            continue
        # Metadata comes from the verified registry, not the untrusted Actor's display name.
        item.update(source_name=sources[key]["name"], government_official=True,
                    source_page=sources[key]["url"], collector="government",
                    finance_priority=sources[key].get("finance_priority", False))
        items.setdefault(item["id"], item)
    results = sorted(items.values(), key=lambda x: x["source_published_at"])[:5]
    state["government_apify_cursor"] = next_cursor
    health(state, now, "ok", returned=len(rows), unseen=len(results),
           next_cursor=state["government_apify_cursor"], **metrics)
    return results
