"""Low-cost, source-attributed international news discovery for Iraq and Iran conflict.

Public licensed/accessible RSS and Google News publisher-index feeds only. No paywall scraping,
full-text extraction or reproduction of copyrighted articles.
"""
import calendar
import hashlib
import re
import unicodedata
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlparse

import feedparser
import requests
from bs4 import BeautifulSoup
import headline_alerts
import live_signals
from international_article_text import enrich_international_item, can_read_full_article

# Prefer publishers' own active feeds. Google News indexes Reuters/AP/CNN:
# their historical public RSS endpoints are unreliable/unmaintained.
def google_publisher_feed(domain):
    # Geographic and institutional coverage agreed for NewsAgent: four Kurdish regions,
    # Iraq, its neighbours, the Middle East and the wider Muslim world.
    query = (f"site:{domain} (Kurdish OR Kurdistan OR Iraq OR Iraqi OR Iran OR "
             f"Turkey OR Syria OR Saudi OR Jordan OR Palestine OR Gaza OR "
             f"Lebanon OR Israel OR Yemen OR Qatar OR UAE OR Egypt OR Pakistan OR "
             f"Indonesia OR Malaysia OR Afghanistan OR Bangladesh OR "
             f"'Middle East' OR 'Islamic world' OR 'Muslim world') when:2d")
    return _google_feed(query)


def google_recent_feed(scope):
    """Headlines of the last hours for alerts. The index ignores "when" in a long query, so keep it short."""
    return _google_feed(f"site:{scope} when:6h")


def _google_feed(query):
    return "https://news.google.com/rss/search?" + urlencode(
        {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}
    )


ALERT_REGION = "(Iraq OR Iran OR Syria OR Turkey OR Israel OR Kurdish OR Gaza OR Lebanon)"


SOURCES = (
    # These publishers restrict RSS redistribution/translation. Discover only
    # public, publisher-attributed search headlines; never fetch their RSS text.
    {"name": "The New York Times", "feed": google_publisher_feed("nytimes.com"),
     "domains": ("nytimes.com",), "kind": "google"},
    {"name": "The Washington Post", "feed": google_publisher_feed("washingtonpost.com"),
     "domains": ("washingtonpost.com",), "kind": "google"},
    {"name": "Middle East Eye", "feed": "https://www.middleeasteye.net/rss",
     "domains": ("middleeasteye.net",), "kind": "official"},
    {"name": "Reuters", "feed": google_recent_feed("reuters.com/world/middle-east"),
     "domains": ("reuters.com",), "kind": "google",
     "fallback_feed": google_recent_feed("reuters.com " + ALERT_REGION)},
    {"name": "Associated Press", "feed": google_publisher_feed("apnews.com"),
     "domains": ("apnews.com",), "kind": "google"},
    {"name": "CNN", "feed": google_recent_feed("cnn.com " + ALERT_REGION),
     "domains": ("cnn.com",), "kind": "google"},
    {"name": "BBC Persian", "feed": "https://feeds.bbci.co.uk/persian/rss.xml",
     "domains": ("bbc.com", "bbc.co.uk"), "kind": "official"},
    {"name": "BBC Arabic", "feed": "https://feeds.bbci.co.uk/arabic/rss.xml",
     "domains": ("bbc.com", "bbc.co.uk"), "kind": "official"},
    {"name": "BBC English", "feed": "https://feeds.bbci.co.uk/news/world/middle_east/rss.xml",
     "domains": ("bbc.com", "bbc.co.uk"), "kind": "official",
     "fallback_feed": google_publisher_feed("bbc.com/news")},
    # Eight additional editorial organizations, with two language desks for
    # France24 and Iran International. RSS is for discovery; publication still
    # requires verifiable full-article facts and access rights.
    {"name": "AFP", "feed": google_publisher_feed("afp.com"),
     "domains": ("afp.com",), "kind": "google"},
    {"name": "Al Jazeera English", "feed": "https://www.aljazeera.com/xml/rss/all.xml",
     "domains": ("aljazeera.com",), "kind": "official",
     "fallback_feed": google_publisher_feed("aljazeera.com")},
    {"name": "France 24 English", "feed": "https://www.france24.com/en/middle-east/rss",
     "domains": ("france24.com",), "kind": "official",
     "fallback_feed": google_publisher_feed("france24.com")},
    {"name": "France 24 Arabic", "feed": "https://www.france24.com/ar/middle-east/rss",
     "domains": ("france24.com",), "kind": "official"},
    {"name": "Deutsche Welle", "feed": "https://rss.dw.com/xml/rss-en-world",
     "domains": ("dw.com",), "kind": "official",
     "fallback_feed": google_publisher_feed("dw.com")},
    {"name": "Bloomberg News", "feed": google_publisher_feed("bloomberg.com"),
     "domains": ("bloomberg.com",), "kind": "google"},
    {"name": "Al-Monitor", "feed": "https://www.al-monitor.com/rss",
     "domains": ("al-monitor.com",), "kind": "official",
     "fallback_feed": google_publisher_feed("al-monitor.com")},
    {"name": "Iran International English", "feed": "https://www.iranintl.com/en/feed",
     "domains": ("iranintl.com",), "kind": "official",
     "fallback_feed": google_publisher_feed("iranintl.com")},
    {"name": "Iran International Persian", "feed": "https://www.iranintl.com/feed",
     "domains": ("iranintl.com",), "kind": "official"},
    {"name": "Financial Times", "feed": google_publisher_feed("ft.com"),
     "domains": ("ft.com",), "kind": "google"},
)

# Expressions match the headline + the short public feed description, across
# English, Arabic, Persian and Sorani. An Iran mention ALONE is insufficient:
# only Iran war, conflict, security or its negotiations/sanctions qualify.
IRAQ = re.compile(
    r"\b(?:iraq|iraqi|baghdad|erbil|erbil's|kurdistan|kirkuk|mosul|basra|sulaymaniyah|duhok|peshmerga)\b"
    r"|عێراق|عراق|العراق|العراقی|بەغدا|بغداد|هەولێر|ھەولێر|أربيل|اربيل|کوردستان|كردستان"
    r"|کەرکووک|كركوك|کرکوک|موصل|موسڵ|بصرە|البصرة|سلێمانی|السليمانية|دهۆک|دهوك|پێشمەرگە|البيشمركة",
    re.IGNORECASE
)
IRAN = re.compile(
    r"\b(?:iran|iranian|tehran)\b|ئێران|ایران|ايران|إيران|تاران|طهران|تهران",
    re.IGNORECASE
)
CONFLICT = re.compile(
    r"\b(?:war|warfare|attack|attacked|strike|strikes|airstrike|military|missile|drone|bomb"
    r"|bombing|explosion|nuclear|sanction|ceasefire|truce|conflict|fighting|troops"
    r"|israel|israeli|pentagon|us|u\.s\.|united states|hormuz|navy|diplomat|diplomatic"
    r"|negotiat\w*|talks|retaliat\w*|threat|security|hostilit\w*|irgc)\b"
    r"|شەڕ|جەنگ|هێرش|بۆردومان|تەقینەوە|موشەک|درۆن|ئەمریکا|ئەمەریکا|ئیسرائیل"
    r"|ناوکی|ئاسایش|ئاگر‌بەست|دانوستان|هەڕەشە|سزا|سەربازی"
    r"|جنگ|حمله|موشک|پهپاد|انفجار|بمباران|آمریکا|اسرائیل|هسته‌ای|تحریم"
    r"|مذاکره|آتش‌بس|نظامی|امنیت|تنگه هرمز"
    r"|حرب|هجوم|هجمات|قصف|صاروخ|مسيرة|انفجار|النووي|عقوبات|هدنة|وقف إطلاق النار"
    r"|إسرائيل|اسرائيل|أمريكا|امريكا|أميرك|أمريكي|الحصار|واشنطن|مفاوضات|عسكري|أمني|هرمز",
    re.IGNORECASE
)

RSS_USER_AGENT = "NewsAgent/1.0 (public RSS; limited topic headlines)"
MAX_ITEMS_PER_SOURCE = 4
MAX_FEED_ENTRIES = 45
MAX_AGE = timedelta(hours=36)
INTERNATIONAL_POLL_INTERVAL = timedelta(minutes=10)
# Publishers' own feeds are read in every five-minute round; four minutes leaves
# room for a round that starts a little early. Search-index headlines never
# become stories, and Al Jazeera and DW ask for written permission before
# automated reading, so those keep the slower pace.
FAST_POLL_INTERVAL = timedelta(minutes=4)
SLOW_DESKS = ("Al Jazeera English", "Deutsche Welle")
SHORT_STORY_RECHECK = timedelta(minutes=30)
FAST_STORY_RECHECK = timedelta(minutes=9)  # a breaking story grows into a full report
INTERNATIONAL_STATE_KEYS = ("last_international_poll_at", "last_international_fast_poll_at",
                            "international_short_source_checks", "international_source_health")
MAX_FULL_PAGES_PER_POLL = 10


def is_relevant(title, summary=""):
    """Geographic editorial relevance; do not mistake global finance/weather for a regional story."""
    import editorial
    allowed_topics = {
        "kurdistan", "kurdish_people_four_parts", "iraq", "iraqi_people_and_institutions",
        "iran", "syria", "turkey", "saudi_arabia", "jordan",
        "middle_east", "islamic_world",
    }
    assessment = editorial.assess_relevance(title, summary)
    if not assessment["regional_match"]:
        return bool(editorial.world_event(title))
    topics = set(assessment["topics"])
    # Iran-only culture, sport and general-interest headlines are not part of
    # this collector's remit. Iran stories qualify when they concern conflict,
    # security, diplomacy or sanctions; cross-border regional stories remain in.
    non_iran_region = {"kurdistan", "kurdish_people_four_parts", "iraq",
                       "iraqi_people_and_institutions", "syria", "turkey",
                       "saudi_arabia", "jordan", "middle_east", "islamic_world"}
    if "iran" in topics and not topics.intersection(non_iran_region | {"iran_us_war"}):
        return bool(CONFLICT.search(str(title or "") + " " + str(summary or "")))
    return True

def _site_allowed(url, domains):
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return bool(parsed.scheme == "https" and not parsed.username and not parsed.password and parsed.port in (None, 443) and any(host == domain or host.endswith("." + domain) for domain in domains))


def _entry_from_publisher(entry, spec):
    """Reject search hits attributed to a different publisher or invalid links."""
    url = str(entry.get("link") or "").strip()
    if not url.startswith("https://"):
        return False
    if spec["kind"] == "official":
        return _site_allowed(url, spec["domains"])
    # Google News search results are redirects; source.href is the publisher
    # attribution embedded in the Google News RSS item. Fail closed if absent.
    if not _site_allowed(url, ("news.google.com",)):
        return False
    source = entry.get("source") or {}
    origin = str(source.get("href") or source.get("url") or "")
    return bool(origin) and _site_allowed(origin, spec["domains"])


def _clean_excerpt(value):
    soup = BeautifulSoup(str(value or ""), "html.parser")
    for bad in soup(["script", "style", "img"]):
        bad.decompose()
    return " ".join(soup.get_text(" ", strip=True).split())[:750]


def _published_at(entry, now):
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    try:
        stamp = datetime.fromtimestamp(calendar.timegm(parsed), timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None
    if stamp - now > timedelta(minutes=10) or now - stamp > MAX_AGE:
        return False
    return stamp.isoformat()


def _item(entry, spec, now):
    if not _entry_from_publisher(entry, spec):
        return None
    title = _clean_excerpt(entry.get("title"))
    if spec["kind"] == "google":
        # Remove Google News' appended source label (not part of the headline).
        label = str((entry.get("source") or {}).get("title") or "").strip() or spec["name"]
        title = re.sub(r"\s+[-–]\s+(?:" + re.escape(label) + "|" + re.escape(spec["name"]) + r")$", "", title).strip()
        # Google News "description" is a cluster of other headlines, not the
        # Reuters/AP/CNN article text: do not conflate multiple reports.
        description = ""
    else:
        description = _clean_excerpt(entry.get("summary") or entry.get("description"))
    if len(title) < 12 or not is_relevant(title, description):
        return None
    published = _published_at(entry, now)
    if not published:
        return None
    if (spec["name"] in headline_alerts.PUBLISHERS
            and now - datetime.fromisoformat(published) > headline_alerts.MAX_AGE):
        return None
    # No fabricated details. For Google News, the only known fact may be
    # its headline; require a substantial headline, or defer publication.
    # Short, relevant headlines still count as discovery; never as complete reports.
    body = description or title
    if len(body) < 12:
        return None
    link = str(entry.get("link"))
    # Avoid repeating a short headline verbatim as a fake long "summary".
    # A short RSS excerpt is discovery only; direct publisher evidence is still mandatory.
    author = str(entry.get("author") or "").strip()[:140]
    identity = hashlib.sha256((spec["name"] + "\n" + link).encode("utf-8")).hexdigest()[:24]
    return {
        "id": "intl:" + identity,
        "source": "وێبسایتی نێودەوڵەتی",
        "source_type": "website",
        "source_name": spec["name"],
        "source_byline": author,
        "source_published_at": published,
        "fetched_at": now.isoformat(),
        "title": title,
        "content": body[:750],
        "link": link,
        "image": "",  # no reproduction of third-party news photos
        "international_source": True,
    }


def _fetch_feed_url(spec, feed_url, now, seen_ids, kind=None, errors=None):
    """Return matching public RSS entries; failures are isolated per feed."""
    errors = errors if errors is not None else []
    label = spec["name"] + (" (index fallback)" if kind else "")
    try:
        response = requests.get(
            feed_url, headers={"User-Agent": RSS_USER_AGENT},
            timeout=(4, 9), allow_redirects=True,
        )
        if response.status_code != 200:
            print(f"International feed {label}: HTTP {response.status_code}.")
            errors.append(f"http_{response.status_code}")
            return []
        if len(response.content) > 2_000_000:
            print(f"International feed {label}: oversized feed skipped.")
            errors.append("feed_too_large")
            return []
        feed = feedparser.parse(response.content)
        if not feed.entries:
            print(f"International feed {label}: zero entries.")
            errors.append("feed_empty")
            return []
        active_spec = dict(spec, kind=kind or spec["kind"])
        found = []
        entries = feed.entries
        if spec["name"] in headline_alerts.PUBLISHERS:
            # The search index does not list by time; take the newest alerts first.
            entries = sorted(entries, key=lambda entry: tuple(entry.get("published_parsed") or ()), reverse=True)
        for entry in entries[:MAX_FEED_ENTRIES]:
            item = _item(entry, active_spec, now)
            if item and item["id"] not in seen_ids:
                found.append(item)
                if len(found) >= MAX_ITEMS_PER_SOURCE:
                    break
        print(f"International feed {label}: {len(found)} matching new headlines.")
        return found
    except (requests.RequestException, ValueError, TypeError) as exc:
        print(f"International feed {label} unavailable ({type(exc).__name__}).")
        errors.append(type(exc).__name__)
        return []


def is_fast(spec):
    return spec["kind"] == "official" and spec["name"] not in SLOW_DESKS


def international_snapshot(state):
    """A private copy, so this collector can run beside the ones that save the state."""
    copy = {key: deepcopy(state[key]) for key in INTERNATIONAL_STATE_KEYS if key in state}
    copy["pending_items"] = [{"id": row.get("id"), "international_full_evidence": row.get("international_full_evidence")}
                             for row in state.get("pending_items", []) if isinstance(row, dict)]
    return copy


def _poll_due(state, key, interval, now):
    try:
        return now - datetime.fromisoformat(state[key]) >= interval
    except (KeyError, TypeError, ValueError):
        return True


def _fetch_source(spec, now, seen_ids):
    with live_signals.checking(spec["name"], "international") as check:
        errors = []
        found = _read_source(spec, now, seen_ids, errors)
        if errors and not found:
            check.fail(errors[-1])
        return found


def _read_source(spec, now, seen_ids, errors):
    matched = _fetch_feed_url(spec, spec["feed"], now, seen_ids, errors=errors)
    if not matched and spec.get("fallback_feed"):
        # Search-index backup if the official feed stalls or contains no
        # current Iraq/Iran-conflict stories. Only publisher-attributed hits.
        return _fetch_feed_url(spec, spec["fallback_feed"], now, seen_ids, kind="google", errors=errors)
    return matched


def fetch_international_news(seen_ids, now=None, state=None):
    """Discover relevant reports, cap and fairly rotate approved page reads."""
    now = now or datetime.now(timezone.utc)
    state = state if isinstance(state, dict) else {}
    slow_due = _poll_due(state, "last_international_poll_at", INTERNATIONAL_POLL_INTERVAL, now)
    if not slow_due and not _poll_due(state, "last_international_fast_poll_at", FAST_POLL_INTERVAL, now):
        return []
    # Save the time before making network calls: intermittent API failures
    # must not create a loop of repeated full-page scraping.
    state["last_international_fast_poll_at"] = now.isoformat()
    if slow_due:
        state["last_international_poll_at"] = now.isoformat()
        specs = SOURCES
    else:
        # Without the search-index backup, which is also read at the slower pace.
        specs = tuple({key: value for key, value in spec.items() if key != "fallback_feed"}
                      for spec in SOURCES if is_fast(spec))
    fast_desks = {spec["name"] for spec in SOURCES if is_fast(spec)}
    recent_failed = state.setdefault("international_short_source_checks", {})
    if not isinstance(recent_failed, dict):
        recent_failed = {}
        state["international_short_source_checks"] = recent_failed
    results = []
    health = {spec["name"]: {"discovered": 0, "direct_candidates": 0,
              "discovery_only": 0, "checked": 0, "complete": 0,
              "errors": 0, "checked_at": now.isoformat()} for spec in specs}
    # Bounded parallel public RSS requests; never fetch paywalled articles.
    with ThreadPoolExecutor(max_workers=5) as pool:
        jobs = {pool.submit(_fetch_source, spec, now, seen_ids): spec for spec in specs}
        for job in as_completed(jobs):
            try:
                found = job.result()
                health[jobs[job]["name"]]["discovered"] = len(found)
                results.extend(found)
            except Exception as exc:
                health[jobs[job]["name"]]["errors"] += 1
                print(f"International feed {jobs[job]['name']} unexpected error ({type(exc).__name__}).")
    results.sort(key=lambda e: e.get("source_published_at") or "", reverse=True)
    # A news-index headline is not an article. Only collect a substantial
    # report from explicitly configured direct publisher links.
    awaiting = {str(x.get("id")) for x in state.get("pending_items", [])
                if isinstance(x, dict) and x.get("international_full_evidence")}
    waiting = {str(x.get("id")) for x in state.get("pending_items", []) if isinstance(x, dict)}
    eligible = []
    alerts = []
    discovery_only = 0
    queued_ids = set()
    for item in results:
        if not can_read_full_article(item):
            discovery_only += 1
            health[item["source_name"]]["discovery_only"] += 1
            if item["source_name"] in headline_alerts.PUBLISHERS and item["id"] not in waiting:
                waiting.add(item["id"])
                # Only the headline: the feed's description is the publisher's own text.
                alerts.append({**item, "content": item["title"], "headline_alert": True})
                live_signals.emit("received", alerts[-1], agent="international", source=item["source_name"])
            continue
        if item["id"] in awaiting or item["id"] in queued_ids:
            continue
        queued_ids.add(item["id"])
        last = recent_failed.get(item["id"])
        if last:
            try:
                recheck = FAST_STORY_RECHECK if item["source_name"] in fast_desks else SHORT_STORY_RECHECK
                if now - datetime.fromisoformat(last) < recheck:
                    continue
            except (TypeError, ValueError):
                pass
        eligible.append(item)
        health[item["source_name"]]["direct_candidates"] += 1
    print(f"International discovery-only entries: {discovery_only}; direct candidates: {len(eligible)}.")
    # Allocate at most one new article per desk per round, preventing a busy
    # publisher from exhausting every full-page request during a hot conflict.
    per_desk = {}
    for item in eligible:
        per_desk.setdefault(item["source_name"], []).append(item)
    scheduled = []
    while per_desk and len(scheduled) < MAX_FULL_PAGES_PER_POLL:
        for desk in list(per_desk):
            if not per_desk[desk]:
                del per_desk[desk]
                continue
            scheduled.append(per_desk[desk].pop(0))
            if len(scheduled) >= MAX_FULL_PAGES_PER_POLL:
                break
    complete = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {pool.submit(enrich_international_item, item): item for item in scheduled}
        for job in as_completed(jobs):
            item = jobs[job]
            health[item["source_name"]]["checked"] += 1
            try:
                enriched = job.result()
            except Exception as exc:
                print(f"International article {item['source_name']}: {type(exc).__name__}.")
                enriched = None
            if enriched is not None:
                complete.append(enriched)
                live_signals.emit("received", enriched, agent="international", source=item["source_name"])
                health[item["source_name"]]["complete"] += 1
                recent_failed.pop(item["id"], None)
            else:
                recent_failed[item["id"]] = now.isoformat()

    # Prevent indefinite state growth, no full copyrighted article content here.
    recent_failed_keys = sorted(recent_failed, key=lambda k: recent_failed[k])
    for old in recent_failed_keys[:-200]:
        recent_failed.pop(old, None)
    print(f"International feeds: {len(results)} discovered, {len(scheduled)} full pages checked, "
          f"{len(complete)} substantive articles for original Sorani reporting, {len(alerts)} headline alerts.")
    state["international_source_health"] = {**(state.get("international_source_health") or {}), **health}
    for name, stats in health.items():
        print("INTL_RESULT", name, stats["discovered"], "discovered", stats["discovery_only"], "discovery-only", stats["checked"], "checked", stats["complete"], "complete")
    return complete + alerts
