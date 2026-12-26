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
import live_signals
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
HEALTH_FIELDS = ("actor", "lane", "checked_at", "status", "pages", "returned", "unseen", "http_status",
                 "error_type", "reserved_month_cents", "reserved_day_cents", "max_charge_usd",
                 "next_cursor", "max_items")
MAX_CENTS = 1
MAX_LOOKBACK_HOURS = 48
MAX_REVIEW = 2000
MIN_TEXT = 30
MAX_RECENT_IDS = 160
DAILY_CENTS = 15
MONTHLY_CENTS = 450
# The provider charges per returned post and nothing for an empty answer, so frequent
# checks of a few pages are cheap. Reserve MAX_CENTS first, then keep the actual cost.
CENTS_PER_POST = 0.12
FAST_MINUTES = 10
# The rotation leaves this much for the priority pages at the start of a day, and less as
# the day goes on, so it can use up what they did not need.
FAST_RESERVE_CENTS = 8
BATCH_PAGES = 10
PRIORITY_PAGES = 20
# Pages are read at least every two hours, so older posts would only use up the day's cents.
START_DATE = "24 hours"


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
                       "finance_priority": entry.get("priority") == "finance" and key in ("page:mof.gov.iq", "page:mof.krg"),
                       "always": entry.get("priority") == "always"}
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


def stamp(value):
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("naive timestamp")
    return parsed


def fixed_pages(sources):
    """The offices the newsroom puts first are read in every intake."""
    return [k for k in sources if sources[k]["finance_priority"] or sources[k].get("always")][:PRIORITY_PAGES]


def rotation_limit(now):
    """Cents of the day after which only the priority pages are still read."""
    left = 1 - (now.hour*60 + now.minute) / 1440
    return DAILY_CENTS - FAST_RESERVE_CENTS*left


def choose_batch(sources, pages, now, cursor):
    """Rotate the ordinary pages; balance oldest attempts and recovery."""
    fixed = fixed_pages(sources)
    ordinary = [k for k in sources if k not in fixed]
    count = min(BATCH_PAGES, len(ordinary))
    rotated = ordinary[cursor % len(ordinary):] + ordinary[:cursor % len(ordinary)] if ordinary else []
    important = {"page:kurdistan","page:iraqipresidency.media","page:iraqgovspox","page:krg.moi.official",
                 "page:ministry.of.interior.iraq","page:mod.mil.iq","page:krg.mopa.official"}
    def age(k):
        last = stamp(pages.get(k, {}).get("last_attempt"))
        if not last:
            return float("inf")
        recent = stamp(pages.get(k, {}).get("last_returned_at"))
        # Bounded bonus gives active/important pages an earlier turn, without starving others.
        bonus = (1800 if k in important else 0) + (1800 if recent and now-recent < timedelta(hours=6) else 0)
        return (now-last).total_seconds()+bonus
    # Reserve at most two slots for saturated pages so recovery cannot starve other pages.
    recovery = sorted([k for k in rotated if pages.get(k, {}).get("needs_recovery")], key=age, reverse=True)
    # Never let retries displace pages that have not yet been attempted.
    selected = [] if any(not pages.get(k,{}).get("last_attempt") for k in ordinary) else recovery[:min(2,max(0,count-1))]
    remaining = [k for k in rotated if k not in selected]
    remaining.sort(key=age, reverse=True)
    selected += remaining[:count-len(selected)]
    return selected, (cursor+count) % len(ordinary) if ordinary else 0


def safe_post(raw, key, source, now):
    """Normalize documented default schema. Preserve short/image-only posts for review."""
    post_id = raw.get("post_id") or raw.get("postId")
    if not isinstance(post_id, (str,int)) or not re.fullmatch(r"[A-Za-z0-9_-]{1,150}", str(post_id)):
        return None
    url = raw.get("url") or raw.get("postUrl") or raw.get("top_level_url") or raw.get("topLevelUrl")
    try:
        link = urlparse(url or "")
        if link.scheme != "https" or link.netloc not in ("facebook.com", "www.facebook.com", "m.facebook.com") or not link.path.strip("/"):
            return None
    except (ValueError, TypeError):
        return None
    posted = media.parse_post_time(raw)
    if not posted or not timedelta(minutes=-10) <= now-posted <= timedelta(hours=MAX_LOOKBACK_HOURS):
        return None
    text = str(raw.get("message") or raw.get("text") or "").strip()
    images = media.extract_media_urls(raw.get("images")) or media.extract_media_urls(raw.get("image")) or media.extract_media_urls(raw.get("media"))
    item = {"id":"fb:"+str(post_id),"source":"facebook:"+key,"source_type":"facebook",
            "source_name":source["name"],"source_published_at":posted.isoformat(),
            "fetched_at":now.isoformat(),"title":"","content":text,"link":url,
            "image":images[0] if images else "", "images":images,"video":"",
            "government_official":True,"source_page":source["url"],"collector":"government",
            "finance_priority":source["finance_priority"],"topics":["official-government"]}
    norm = normalize(text)
    courtesy = any(normalize(k) in norm for k in COURTESY) and not any(normalize(k) in norm for k in STRONG)
    if courtesy:
        return "filtered", item
    # The newsroom decided on 2026-12-24 that these posts need no approval first.
    if len(text) >= MIN_TEXT:
        return "news", item
    # Nothing to translate: an image without a usable caption stays for OCR and review.
    return "review", item


def release_waiting(state, seen, now):
    """Send on waiting posts that have text and are recent enough for the newsAgent import."""
    queue = state.get("government_review_queue", {})
    pending = state["pending_items"]
    known = seen.union(row["id"] for row in pending)
    counts = {"released": 0, "too_old": 0, "image_only": 0}
    ages = []
    for uid, item in list(queue.items()):
        if len(str(item.get("content") or "").strip()) < MIN_TEXT:
            counts["image_only"] += 1
            continue
        age = now - stamp(item["source_published_at"])
        if age > timedelta(hours=MAX_LOOKBACK_HOURS):
            counts["too_old"] += 1
            continue
        if len(pending) >= 1992:
            break
        del queue[uid]
        if uid in known:
            continue
        pending.append({k: v for k, v in item.items() if not k.startswith("ocr_") and k != "review_status"})
        ages.append(age.total_seconds()/3600)
    counts["released"] = len(ages)
    counts["hours_old"] = {label: sum(low <= a < high for a in ages)
                           for label, low, high in (("0-12",-1,12),("12-24",12,24),("24-48",24,49))}
    print("GOV_WAITING " + json.dumps(counts, sort_keys=True))
    return counts


def fetch_government_news(seen, state, checkpoint, now=None):
    """Budgeted, overlapping polling. Commit collected posts before skipping them next time."""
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
        interval = max(25, min(1440, int(os.getenv("GOVERNMENT_APIFY_INTERVAL_MINUTES") or "25")))
        previous_fast = stamp(state.get("government_last_fast_at"))
        # Before the first fast check, the old single timestamp still belongs to the rotation.
        previous = stamp(state.get("government_last_rotation_at") or
                         (None if previous_fast else state.get("government_last_apify_at")))
        pages = state.setdefault("government_page_state", {})
        review = state.setdefault("government_review_queue", {})
        pending = state.setdefault("pending_items", [])
        if not isinstance(pages,dict) or not isinstance(review,dict) or not isinstance(pending,list):
            raise ValueError("invalid government state")
        for k in sources:
            p = pages.get(k,{})
            if not isinstance(p,dict) or not isinstance(p.get("recent_ids",[]),list):
                raise ValueError("invalid page state")
            stamp(p.get("last_attempt"))
            stamp(p.get("last_returned_at"))
        recovery_count = sum(bool(pages.get(k,{}).get("needs_recovery")) for k in sources)
        fixed = fixed_pages(sources)
        fast_due = bool(fixed) and (not previous_fast or now-previous_fast >= timedelta(minutes=FAST_MINUTES))
        rotation_due = len(sources) > len(fixed) and (not previous or now-previous >= timedelta(minutes=interval))
        if sources and not fast_due and not rotation_due:
            return []
        ledger = state.get("government_apify_budget", {})
        if not isinstance(ledger, dict):
            raise ValueError("invalid ledger")
        month, day = now.strftime("%Y-%m"), now.strftime("%Y-%m-%d")
        month_used = ledger.get("month_cents", 0) if ledger.get("month") == month else 0
        day_used = ledger.get("day_cents", 0) if ledger.get("day") == day else 0
        if any(type(x) not in (int, float) or not 0 <= x < float("inf") for x in (month_used, day_used)):
            raise ValueError("invalid budget")
        cursor = state.get("government_apify_cursor", 0)
        if type(cursor) is not int or cursor < 0:
            raise ValueError("invalid cursor")
    except (OSError, ValueError, TypeError, OverflowError, AttributeError):
        health(state, now, "invalid_configuration_or_state")
        return []
    if not sources:
        health(state, now, "missing_verified_pages")
        return []
    if len(review) >= MAX_REVIEW-8:
        health(state, now, "review_queue_full", review_pending=len(review))
        return []
    if rotation_due and fixed and day_used + MAX_CENTS > rotation_limit(now):
        rotation_due = False
        if not fast_due:
            return []
    if month_used + MAX_CENTS > MONTHLY_CENTS or day_used + MAX_CENTS > DAILY_CENTS:
        health(state, now, "budget_limit", reserved_month_cents=month_used, reserved_day_cents=day_used,
               recovery_pages=recovery_count, review_pending=len(review))
        return []
    # One request per call. When both are due, the priority pages go first; the caller asks again.
    if fast_due:
        batch, next_cursor = fixed, cursor
        state["government_last_fast_at"] = now.isoformat()
    else:
        batch, next_cursor = choose_batch(sources,pages,now,cursor)
        state["government_last_rotation_at"] = now.isoformat()
    max_items = 8
    # The external monitor can advance its cursor before our storage is durable.
    # Instead use a rolling window and only skip locally checkpointed IDs.
    skip = list(dict.fromkeys(str(i) for k in batch for i in pages.get(k,{}).get("recent_ids",[])
                              if re.fullmatch(r"[A-Za-z0-9_-]{1,150}",str(i))))[-1000:]
    payload = {"startUrls":[sources[k]["url"] for k in batch],
               "keywordFilter":"", "monitorMode":False, "monitorStoreName":STORE_NAME,
               "startDate":START_DATE,"skipPostIds":skip,"maxPostsPerPage":max_items,"maxItems":max_items,
               "includePostDetails":False,"captionText":False,"maxConcurrency":6,"outputFormat":"default"}
    state["government_apify_budget"] = {"month":month,"month_cents":month_used+MAX_CENTS,
                                         "day":day,"day_cents":day_used+MAX_CENTS}
    state["government_last_apify_at"] = now.isoformat()
    metrics = {"lane":"fast" if fast_due else "rotation","pages":len(batch),"max_items":max_items,"max_charge_usd":MAX_CENTS/100,
               "reserved_month_cents":month_used+MAX_CENTS,"reserved_day_cents":day_used+MAX_CENTS}
    for k in batch:
        pages.setdefault(k,{})["last_attempt"] = now.isoformat()
        pages[k]["needs_recovery"] = True
    health(state,now,"requested",**metrics)
    checkpoint()
    live = live_signals.Batch({k: sources[k].get("name") or k for k in batch}, "government")
    try:
        response = requests.post("https://api.apify.com/v2/acts/"+ACTOR+"/run-sync-get-dataset-items",
                                 headers={"Authorization":"Bearer "+token},
                                 params={"timeout":90,"maxItems":max_items,"maxTotalChargeUsd":MAX_CENTS/100},
                                 json=payload,timeout=105,allow_redirects=False)
        if not 200 <= response.status_code < 300:
            health(state,now,"http_error",http_status=response.status_code,error_type=media.error_type(response),**metrics)
            live.fail(f"http_{response.status_code}")
            checkpoint()
            return []
        rows = response.json()
        if not isinstance(rows,list):
            health(state,now,"invalid_response",**metrics)
            live.fail("invalid_response")
            checkpoint()
            return []
    except (requests.RequestException,ValueError) as exc:
        health(state,now,"request_error",error_type=type(exc).__name__,**metrics)
        live.fail(type(exc).__name__)
        checkpoint()
        return []
    # Only a readable answer replaces the reservation; after an error the full amount stays counted.
    actual=min(MAX_CENTS,len(rows)*CENTS_PER_POST)
    state["government_apify_budget"].update(month_cents=round(month_used+actual,2),day_cents=round(day_used+actual,2))
    metrics.update(reserved_month_cents=round(month_used+actual,2),reserved_day_cents=round(day_used+actual,2))
    items={}
    pending_ids={i.get("id") for i in pending if isinstance(i,dict)}
    returned_pages=set()
    invalid=0
    saturated=len(rows)>=max_items
    for raw in rows:
        if not isinstance(raw,dict):
            invalid+=1
            continue
        key=page_key(raw.get("input_url") or raw.get("inputUrl") or raw.get("source_url") or raw.get("sourceUrl") or raw.get("facebookUrl") or "")
        if key not in batch:
            invalid+=1
            continue
        parsed=safe_post(raw,key,sources[key],now)
        if not parsed:
            invalid+=1
            continue
        disposition,item=parsed
        returned_pages.add(key)
        p=pages[key]
        current=stamp(p.get("last_returned_at"))
        posted=stamp(item["source_published_at"])
        if current is None or posted>current:
            p["last_returned_at"]=posted.isoformat()
            p["last_post_id"]=item["id"][3:]
        if item["id"] not in seen and item["id"] not in pending_ids and item["id"] not in review:
            if disposition=="news":
                pending.append(item)
                pending_ids.add(item["id"])
                items[item["id"]]=item
                live.received(key,item)
            elif disposition=="review":
                if len(review)>=MAX_REVIEW:
                    invalid+=1
                    continue
                review[item["id"]]={**item,"review_status":"needs_text_review"}
        p["recent_ids"]=list(dict.fromkeys(p.get("recent_ids",[])+[item["id"][3:]]))[-MAX_RECENT_IDS:]
    # A dataset response cannot certify every requested page was scanned.
    # Keep possible gaps visible; prioritize retries fairly, never mark empty pages complete.
    for k in batch:
        pages[k]["last_response_at"]=now.isoformat()
        pages[k]["needs_recovery"]=saturated or bool(invalid) or k not in returned_pages
    state["government_apify_cursor"]=next_cursor
    overdue = sum(not pages.get(k,{}).get("last_attempt") or now-stamp(pages[k]["last_attempt"]) > timedelta(hours=12) for k in sources)
    health(state,now,"ok",returned=len(rows),unseen=len(items),invalid_rows=invalid,overdue_pages=overdue,
           saturated=saturated,confirmed_returning_pages=len(returned_pages),
           recovery_pages=sum(bool(pages.get(k,{}).get("needs_recovery")) for k in sources),
           review_pending=len(review),next_cursor=next_cursor,**metrics)
    live.finish()
    checkpoint()  # pending items, review queue and skip IDs are committed together.
    return sorted(items.values(),key=lambda x:x["source_published_at"])


DIRECT_CHANNELS = (
    ("IraqiPmo", "دەفتەری میدیایی سەرۆک وەزیرانی عێراق"),
    ("cabinetmedia", "ئەمانەتداری گشتی ئەنجومەنی وەزیرانی عێراق"),
    ("iqmofa", "وەزارەتی دەرەوەی عێراق"),
    ("educationiq", "وەزارەتی پەروەردەی عێراق"),
)


def fetch_direct_government(seen, state, fetch_channel):
    """Two public official Telegram channels per run, independently of Apify."""
    result=[]
    try:
        cursor=int(state.get("government_direct_cursor",0)) % len(DIRECT_CHANNELS)
    except (ValueError,TypeError):
        cursor=0
    for i in range(2):
        channel,name=DIRECT_CHANNELS[(cursor+i)%len(DIRECT_CHANNELS)]
        for item in fetch_channel(channel,seen):
            try:
                p=urlparse(item.get("link",""))
                if p.scheme!="https" or p.netloc!="t.me" or not re.fullmatch("/"+re.escape(channel)+r"/\d+",p.path,re.I):
                    continue
            except (TypeError,ValueError):
                continue
            if not official_statement(item.get("content","")):
                continue
            item.update(source_name=name, government_official=True, collector="government_direct",
                        topics=["official-government"])
            result.append(item)
    state["government_direct_cursor"]=(cursor+2)%len(DIRECT_CHANNELS)
    return result
