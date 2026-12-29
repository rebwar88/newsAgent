import os
import calendar
from functools import partial
import json
import hashlib
import tempfile
from concurrent.futures import ThreadPoolExecutor
import html
import re
from urllib.parse import urlparse
from datetime import datetime, timezone, timedelta
import requests
import time
import feedparser
from bs4 import BeautifulSoup
import editorial
import intake_diagnostics
import live_signals
import government_bridge
import microsoft_translator
import persian_dates
from sorani_spelling import join_pieces
from translation_grounding import correct_terms, ground, restore_months
import headline_alerts
import health_bridge
from government_tags import tag as tag_government
import sorani_quality
import distribution_engine as distribution
from distribution_transports import send_json as send_distribution_json, agent_metadata
import full_stories
from international_sources import fetch_international_news, international_snapshot, is_relevant, INTERNATIONAL_STATE_KEYS
import kurdish_sources
from kurdish_sources import fetch_kurdish_news
from international_article_text import has_complete_international_evidence
import agent_config
from apify_facebook import fetch_facebook_via_apify
from government_agent import fetch_government_news, fetch_direct_government, flag as government_flag, health as government_health
from government_ocr import process_review_queue
from finance_sources import fetch_krg_finance, mark_iraq_finance, priority as finance_priority, IRAQ_CHANNEL
from facebook_public import fetch_facebook_public_posts, discover_public_page_posts, FACEBOOK_PAGE_SHARE_URLS

# ================= Configuration =================
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
OPENROUTER_MODELS = [m.strip() for m in os.getenv("OPENROUTER_MODELS", "google/gemini-2.5-flash,openrouter/free").split(",") if m.strip()]
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
DASHBOARD_NEWS_API_URL = os.getenv("DASHBOARD_NEWS_API_URL", "").strip()
DASHBOARD_NEWS_API_KEY = os.getenv("DASHBOARD_NEWS_API_KEY", "").strip()
PAYAM_AGGREGATOR_INGEST_URL = os.getenv("PAYAM_AGGREGATOR_INGEST_URL", "").strip()
PAYAM_AGGREGATOR_INGEST_TOKEN = os.getenv("PAYAM_AGGREGATOR_INGEST_TOKEN", "").strip()
PAYAM_AGGREGATOR_ALLOW_LOCAL_HTTP = os.getenv("PAYAM_AGGREGATOR_ALLOW_LOCAL_HTTP", "false").lower() == "true"
AGGREGATOR_SYNC_ONLY = os.getenv("AGGREGATOR_SYNC_ONLY", "false").lower() == "true"

GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
PUBLISH_ENABLED = os.getenv("PUBLISH_ENABLED", "false").lower() == "true"
INDEPENDENT_DISTRIBUTION = os.getenv("INDEPENDENT_DISTRIBUTION_ENABLED", "false").lower() == "true"
PRIVATE_STORE = None

SEEN_FILE = "seen_urls.json"
MAX_ITEMS_PER_RUN = 1
GEMINI_INTERVAL = timedelta(minutes=8)  # limit Gemini calls independently of the 5-minute publishing interval
QUOTA_BACKOFF = timedelta(minutes=30)
PUBLISH_STATE_FILE = "publication_state.json"
# Comma-separated public Facebook POST permalinks; no login or Meta API required.
FACEBOOK_PUBLIC_POST_URLS = [u.strip() for u in os.getenv("FACEBOOK_PUBLIC_POST_URLS", "").split(",") if u.strip()]
NORMAL_INTERVAL = timedelta(minutes=5)  # minimum interval between normal-news publications

# Agents, their sources, destinations and priorities live in agents.json.
AGENTS, AGENT_CONFIG_ERRORS = agent_config.load()
RSS_FEEDS = agent_config.feeds(AGENTS["news_collection"])
ARTICLE_SITES = agent_config.article_sites(AGENTS)
TELEGRAM_CHANNELS = agent_config.channels(AGENTS["telegram"])


def tag_agent_items(items, agent_key):
    """Attach the collector identity before items enter the shared queue."""
    for item in items or []:
        if isinstance(item, dict) and not item.get("agent_key"):
            item["agent_key"] = agent_key
    return items or []

def atomic_json_write(path, value):
    # Local legacy writes remain atomic even before independent JSON activation.
    directory = os.path.dirname(os.path.abspath(path))
    fd, temp = tempfile.mkstemp(prefix=".newsagent-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def load_seen_ids():
    if PRIVATE_STORE is not None:
        return PRIVATE_STORE.seen
    """هەواڵە بینراوەکان لە فایلی JSON دەخوێنێتەوە."""
    if os.path.exists(SEEN_FILE):
        try:
            with open(SEEN_FILE, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception as e:
            raise RuntimeError(f"Unsafe seen file; publication stopped: {e}")
    return set()

def save_seen_ids(seen_ids):
    if PRIVATE_STORE is not None:
        if seen_ids is not PRIVATE_STORE.seen:
            raise RuntimeError("Private seen state mismatch")
        PRIVATE_STORE.checkpoint()
        return
    """لیستی هەواڵە بینراوەکان نوێ دەکاتەوە و تەنها دوایین ١٠٠٠ هەواڵ دەهێڵێتەوە."""
    trimmed = sorted(seen_ids)  # Keep all published IDs; a set has no chronological order
    atomic_json_write(SEEN_FILE, trimmed)

def load_publication_state():
    if PRIVATE_STORE is not None:
        return PRIVATE_STORE.state
    if not os.path.exists(PUBLISH_STATE_FILE):
        return {"last_normal_at": None, "last_gemini_at": None, "quota_blocked_until": None}
    try:
        with open(PUBLISH_STATE_FILE, "r", encoding="utf-8") as f:
            state = json.load(f)
        if not isinstance(state, dict):
            raise ValueError("Expected object")
        return government_bridge.protect(state, decrypt=True)
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Invalid publication state: {exc}")

def save_publication_state(state):
    if PRIVATE_STORE is not None:
        if state is not PRIVATE_STORE.state:
            raise RuntimeError("Private publication state mismatch")
        PRIVATE_STORE.checkpoint()
        return
    atomic_json_write(PUBLISH_STATE_FILE, government_bridge.protect(state))

def is_breaking(item):
    if finance_priority(item):
        return True
    text = (item.get("title", "") + " " + item.get("content", ""))[:350]
    return bool(re.search(r"(?i)(?:^|[\s:!🚨🔴])(?:breaking(?: news)?|urgent|عاجل|بەپەلە|فوری)(?:[\s:!🚨🔴]|$)", text))

def normal_slot_available(state, now):
    last = state.get("last_normal_at")
    if not last:
        return True
    try:
        previous = datetime.fromisoformat(last)
        if previous.tzinfo is None:
            raise ValueError("Missing timezone")
        return now - previous >= NORMAL_INTERVAL
    except (ValueError, TypeError):
        raise RuntimeError("Invalid last publication timestamp")

def gemini_slot_available(state, now):
    blocked = state.get("quota_blocked_until")
    if blocked and now < datetime.fromisoformat(blocked):
        return False
    previous = state.get("last_gemini_at")
    if previous and now - datetime.fromisoformat(previous) < GEMINI_INTERVAL:
        return False
    return True

IMAGE_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
MAX_IMAGE_BYTES = 9_000_000

def extract_telegram_image(msg):
    """Return the first photo (or link-preview image) URL of a public Telegram web-preview message."""
    for css in ("tgme_widget_message_photo_wrap", "link_preview_image", "link_preview_right_image"):
        node = msg.find(["a", "i"], class_=css)
        if node:
            m = re.search(r"url\(['\"]?([^'\")]+)", node.get("style", ""))
            if m and m.group(1).startswith("https://"):
                return html.unescape(m.group(1))
    return ""

MAX_ALBUM_IMAGES = 10  # Telegram albums hold at most 10 items

def extract_telegram_images(msg):
    """Return every photo URL (in order, no duplicates, max 10) of a public Telegram web-preview message."""
    urls = []
    for node in msg.find_all(["a", "i"], class_="tgme_widget_message_photo_wrap"):
        m = re.search(r"url\(['\"]?([^'\")]+)", node.get("style", ""))
        if m and m.group(1).startswith("https://"):
            url = html.unescape(m.group(1))
            if url not in urls:
                urls.append(url)
    if not urls:
        single = extract_telegram_image(msg)  # link-preview image as a fallback
        if single:
            urls.append(single)
    return urls[:MAX_ALBUM_IMAGES]

def extract_rss_image(entry, summary_html):
    for media in entry.get("media_content", []) or []:
        url = media.get("url", "")
        if url.startswith("https://") and (media.get("type", "image").startswith("image") or media.get("medium") == "image"):
            return url
    for link in entry.get("links", []) or []:
        if str(link.get("type", "")).startswith("image/") and str(link.get("href", "")).startswith("https://"):
            return link["href"]
    img = BeautifulSoup(summary_html or "", "html.parser").find("img")
    src = img.get("src", "") if img else ""
    return src if src.startswith("https://") else ""

def download_image(url):
    """Download an image so it can be uploaded to Telegram. Returns (bytes, content_type) or None."""
    if not url or not url.startswith("https://"):
        return None
    try:
        res = requests.get(url, headers=IMAGE_UA, timeout=15)
        content_type = res.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if not res.ok or not content_type.startswith("image/"):
            print(f"Image skipped (HTTP {res.status_code}, type {content_type or 'unknown'}).")
            return None
        if not 1000 <= len(res.content) <= MAX_IMAGE_BYTES:
            print("Image skipped (unsuitable size).")
            return None
        return res.content, content_type
    except requests.RequestException as exc:
        print(f"Image download failed ({type(exc).__name__}).")
        return None

MAX_VIDEO_BYTES = 45_000_000  # Telegram bots can upload up to 50 MB

def read_mp4_info(data):
    """Read (width, height, duration_seconds) of the first video track from an MP4/MOV file. Returns None if unreadable."""
    def boxes(start, end):
        pos = start
        while pos + 8 <= end:
            size = int.from_bytes(data[pos:pos + 4], "big")
            kind = data[pos + 4:pos + 8]
            header = 8
            if size == 1:
                size = int.from_bytes(data[pos + 8:pos + 16], "big")
                header = 16
            elif size == 0:
                size = end - pos
            if size < header:
                return
            yield kind, pos + header, min(pos + size, end)
            pos += size
    try:
        moov = next(((a, b) for kind, a, b in boxes(0, len(data)) if kind == b"moov"), None)
        if not moov:
            return None
        duration = 0.0
        found = None
        for kind, a, b in boxes(*moov):
            if kind == b"mvhd":
                version = data[a]
                offset = a + (20 if version == 1 else 12)
                timescale = int.from_bytes(data[offset:offset + 4], "big")
                dur = int.from_bytes(data[offset + 4:offset + (12 if version == 1 else 8)], "big")
                duration = dur / timescale if timescale else 0.0
            elif kind == b"trak" and not found:
                tkhd = None
                is_video = False
                for k2, a2, b2 in boxes(a, b):
                    if k2 == b"tkhd":
                        tkhd = a2
                    elif k2 == b"mdia":
                        for k3, a3, b3 in boxes(a2, b2):
                            if k3 == b"hdlr" and data[a3 + 8:a3 + 12] == b"vide":
                                is_video = True
                if tkhd is not None and is_video:
                    version = data[tkhd]
                    base = tkhd + (52 if version == 1 else 40)
                    matrix = [int.from_bytes(data[base + i * 4:base + i * 4 + 4], "big", signed=True) for i in range(9)]
                    wpos = base + 36
                    width = int.from_bytes(data[wpos:wpos + 4], "big") >> 16
                    height = int.from_bytes(data[wpos + 4:wpos + 8], "big") >> 16
                    if matrix[0] == 0 and matrix[4] == 0 and matrix[1] != 0 and matrix[3] != 0:
                        width, height = height, width  # rotated 90/270 degrees: the displayed size is swapped
                    if width > 0 and height > 0:
                        found = (width, height)
        if not found:
            return None
        return found[0], found[1], int(round(duration))
    except (IndexError, ValueError, ZeroDivisionError):
        return None

def extract_telegram_video(msg):
    """Return the direct video URL of a public Telegram web-preview message (only small videos expose one)."""
    node = msg.find("video")
    src = node.get("src", "") if node else ""
    return html.unescape(src) if src.startswith("https://") else ""

def download_video(url):
    """Download a video for upload to Telegram. Returns (bytes, content_type) or None. Never touches Gemini."""
    if not url or not url.startswith("https://"):
        return None
    try:
        res = requests.get(url, headers=IMAGE_UA, timeout=(10, 60), stream=True)
        content_type = res.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if not res.ok or not content_type.startswith("video/"):
            print(f"Video skipped (HTTP {res.status_code}, type {content_type or 'unknown'}).")
            return None
        chunks, size = [], 0
        for chunk in res.iter_content(chunk_size=1024 * 256):
            size += len(chunk)
            if size > MAX_VIDEO_BYTES:
                print("Video skipped (larger than the 45 MB upload limit).")
                return None
            chunks.append(chunk)
        data = b"".join(chunks)
        return (data, content_type) if len(data) >= 1000 else None
    except requests.RequestException as exc:
        print(f"Video download failed ({type(exc).__name__}).")
        return None

MAX_VIDEO_BYTES = 45_000_000  # Telegram bots can upload up to 50 MB

def extract_telegram_video(msg):
    """Return the direct video URL of a public Telegram web-preview message, if the page exposes one."""
    node = msg.find("video")
    src = node.get("src", "") if node else ""
    return html.unescape(src) if src.startswith("https://") else ""

def download_video(url):
    """Download a video (max 45 MB) so it can be uploaded to Telegram. Returns (bytes, content_type) or None."""
    if not url or not url.startswith("https://"):
        return None
    res = None
    try:
        res = requests.get(url, headers=IMAGE_UA, timeout=(10, 60), stream=True)
        content_type = res.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if not res.ok or not (content_type.startswith("video/") or content_type == "application/octet-stream"):
            print(f"Video skipped (HTTP {res.status_code}, type {content_type or 'unknown'}).")
            return None
        try:
            declared = int(res.headers.get("Content-Length") or 0)
        except ValueError:
            declared = 0
        if declared > MAX_VIDEO_BYTES:
            print("Video skipped (larger than the 45 MB limit).")
            return None
        chunks, total = [], 0
        for chunk in res.iter_content(262144):
            total += len(chunk)
            if total > MAX_VIDEO_BYTES:
                print("Video skipped (larger than the 45 MB limit).")
                return None
            chunks.append(chunk)
        data = b"".join(chunks)
        if len(data) < 5000:
            print("Video skipped (unsuitable size).")
            return None
        return data, (content_type if content_type.startswith("video/") else "video/mp4")
    except requests.RequestException as exc:
        print(f"Video download failed ({type(exc).__name__}).")
        return None
    finally:
        if res is not None:
            res.close()

RSS_MAX_AGE = timedelta(hours=48)
INTERNATIONAL_CHANNEL_MAX_AGE = timedelta(hours=6)
SOURCE_READERS = 8  # sources of one agent read at the same time


def fetch_rss_news(seen_ids, feeds=None, names=None):
    """هەواڵە نوێیەکان لە فیدی RSSی ماڵپەڕەکان کۆدەکاتەوە."""
    news_items = []
    for feed_url in RSS_FEEDS if feeds is None else feeds:
        try:
            with live_signals.checking((names or {}).get(feed_url) or urlparse(feed_url).hostname or feed_url) as check:
                found_before = len(news_items)
                response = requests.get(feed_url, timeout=(4, 10),
                                        headers={"User-Agent": "NewsAgent/1.0 (+public news link discovery; source attribution)"})
                response.raise_for_status()
                feed = feedparser.parse(response.content)
                for entry in feed.entries[:20]:
                    # A newly added feed must not publish its archive as fresh news.
                    if entry.get("published_parsed"):
                        published = datetime.fromtimestamp(calendar.timegm(entry["published_parsed"]), timezone.utc)
                        if datetime.now(timezone.utc) - published > RSS_MAX_AGE:
                            continue
                    link = entry.get("link", "")
                    if "/live-blog/" in link:
                        continue  # a rolling page, not a report
                    title = entry.get("title", "")
                    summary = entry.get("summary", "") or entry.get("description", "")
                
                    # پاککردنەوەی تاگە HTMLەکان لە ناو تێکست
                    clean_text = BeautifulSoup(summary, "html.parser").get_text(separator=" ").strip()
                    # Some feeds carry the whole story beside its summary.
                    for part in entry.get("content", []):
                        whole = BeautifulSoup(str(part.get("value") or ""), "html.parser").get_text(separator="\n", strip=True)
                        clean_text = max(clean_text, whole, key=len)
                    news_id = hashlib.md5(link.encode('utf-8')).hexdigest()

                    if news_id not in seen_ids and link:
                        news_items.append({
                            "id": news_id,
                            "source": "وێبسایت",
                            "source_type": "website",
                            "source_published_at": datetime.fromtimestamp(calendar.timegm(entry["published_parsed"]), timezone.utc).isoformat() if entry.get("published_parsed") else None,
                            "fetched_at": datetime.now(timezone.utc).isoformat(),
                            # "Publisher | slogan" is a common feed title; credit the publisher.
                            "source_name": (names or {}).get(feed_url)
                            or (feed.feed.get("title") or "").split("|")[0].strip()
                            or urlparse(link or feed_url).hostname,
                            "title": title,
                            "content": clean_text or title,
                            "link": link,
                            "image": extract_rss_image(entry, summary)
                        })
                        if len(clean_text) < full_stories.FULL_STORY_CHARS:
                            news_items[-1]["full_story_url"] = link
                check.received(news_items[found_before:])
        except Exception as e:
            print(f"Error fetching RSS {feed_url}: {e}")
    return news_items

LAST_PRIORITY = 3  # agents.json priority from which an agent only uses what the others leave over


LAST_SECONDS = 20  # preparation time of each such agent in one round; the rest waits for the next
LAST_MAX_AGE = timedelta(hours=12)  # their older stories are not worth the translation time


def too_old(item, limit):
    if not item.get("source_published_at"):
        return False
    published = datetime.fromisoformat(item["source_published_at"])
    if (published.hour, published.minute, published.second) == (0, 0, 0):
        published += timedelta(days=1)  # only the day is known: count from its end
    return datetime.now(timezone.utc) - published > limit


def waits_last(item):
    """High-volume desks such as sports never delay the other desks' stories."""
    return agent_config.for_item(AGENTS, item)["priority"] >= LAST_PRIORITY


def collect_configured_agent(agent, seen_ids, checks=None):
    """Collect every source of an agent that exists only in agents.json."""
    names = agent_config.feed_names(agent)
    readers = [partial(fetch_rss_news, seen_ids, [feed], names) for feed in agent_config.feeds(agent)]
    readers += [partial(fetch_telegram_public_channel, channel, seen_ids) for channel in agent_config.channels(agent)]
    with ThreadPoolExecutor(max_workers=SOURCE_READERS) as pool:
        rows = [row for page in pool.map(lambda read: read(), readers) for row in page]
    if agent_config.websites(agent):
        rows.extend(fetch_kurdish_news(seen_ids, agent_config.websites(agent), checks=checks))
    if agent["priority"] >= LAST_PRIORITY:
        rows = [row for row in rows if not too_old(row, LAST_MAX_AGE)]
    return rows


def collect_international_channels(agent, seen_ids):
    """Official channels and feeds of the international desk: short stories, minutes after publication.

    The desk's own rules apply (is_relevant), and a story that is already old is
    left out, so a newly added source does not fill the queue with its archive.
    """
    fresh = []
    for item in collect_configured_agent(agent, seen_ids):
        published = item.get("source_published_at")
        if published and datetime.now(timezone.utc) - datetime.fromisoformat(published) > INTERNATIONAL_CHANNEL_MAX_AGE:
            live_relevance({**item, "agent_key": agent["key"]}, False, "rejected_too_old")
        elif not (is_relevant(item.get("title", ""), item.get("content", "")) or editorial.local_desk_match(item)):
            live_relevance({**item, "agent_key": agent["key"]}, False, "rejected_no_regional_match")
        else:
            fresh.append(item)
    return fresh


def fetch_telegram_public_channel(channel_username, seen_ids):
    with live_signals.checking("@" + channel_username) as check:
        rows, error = _read_telegram_channel(channel_username, seen_ids)
        check.received(rows)
        if error:
            check.fail(error)
        return rows


# Lines that only point elsewhere (read more, follow us, a bare address) are not
# part of the story, and a translated web address no longer works.
FOOTER_LINE = re.compile(
    r"[^\w\n@]*(?:"
    r"للمزيد|المزيد|(?:اقرأ|إقرأ|لقراءة) المزيد|(?:لل|ال|لمزيد من ال)تفاصيل(?: (?:على|عبر) الرابط)?|"
    r"ادامه مطلب|بیشتر بخوانید|read more|زیاتر بخوێنەوە|"
    r"(?:و?(?:كما )?يمكنكم متابعتنا|تابعونا|تابعنا|تابع حسابنا|اشترك(?:وا)? (?:بقناة|في قناة|بقناتنا|في قناتنا)|"
    r"follow us|subscribe to)\b.{0,60}|"
    r"x|twitter|facebook|instagram|youtube|whatsapp|تويتر|فيسبوك|(?:إ|ا)نستغرام|(?:إ|ا)نستقرام|يوتيوب|واتساب|\||"
    r"@\w+|(?:https?://|www\.|t\.me/)\S+"
    r")[^\w\n]*", re.IGNORECASE)


def without_footer_lines(text):
    return "\n".join(line for line in text.splitlines() if not FOOTER_LINE.fullmatch(line)).strip()


def _read_telegram_channel(channel_username, seen_ids):
    """پەیامە نوێیەکان لە ڕووکاری وێبی چەناڵی تێلیگرام وەردەگرێت بێ پێویستی بە ئەکاونت."""
    news_items = []
    error = None
    url = f"https://t.me/s/{channel_username}"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    
    try:
        res = requests.get(url, headers=headers, timeout=10)
        if res.status_code != 200:
            error = f"http_{res.status_code}"
        else:
            soup = BeautifulSoup(res.text, "html.parser")
            channel_title = soup.select_one(".tgme_channel_info_header_title")
            channel_name = channel_title.get_text(" ", strip=True) if channel_title else channel_username
            messages = soup.find_all("div", class_="tgme_widget_message")
            
            for msg in messages[-20:]:  # bounded lookback to avoid losing busy-channel posts
                text_div = msg.find("div", class_="tgme_widget_message_text")
                if not text_div:
                    continue
                content = without_footer_lines(text_div.get_text(separator="\n"))
                stamp_node = msg.select_one("time[datetime]")
                try:
                    published = datetime.fromisoformat(stamp_node["datetime"].replace("Z", "+00:00"))
                    age = datetime.now(timezone.utc) - published
                    if age > timedelta(hours=48) or age < timedelta(minutes=-10):
                        continue
                except (TypeError, KeyError, ValueError):
                    continue
                
                # وەرگرتنی لینکی پەیامەکە
                data_post = msg.get("data-post", "")
                post_id = hashlib.md5((data_post or (channel_username + content)).encode("utf-8")).hexdigest()
                
                if post_id not in seen_ids and len(content) > 30:
                    news_items.append({
                        "id": post_id,
                        "source": f"تێلیگرام (@{channel_username})",
                        "source_type": "telegram",
                        "source_published_at": published.isoformat(),
                        "fetched_at": datetime.now(timezone.utc).isoformat(),
                        "source_name": channel_name,
                        "title": "",
                        "content": content,
                        "link": f"https://t.me/{data_post}" if data_post else "",
                        "image": extract_telegram_image(msg),
                        "images": extract_telegram_images(msg),
                        "video": extract_telegram_video(msg)
                    })
                    article = full_stories.article_link(text_div, ARTICLE_SITES.get(channel_username))
                    if article and len(content) < full_stories.FULL_STORY_CHARS:
                        news_items[-1]["full_story_url"] = article
    except Exception as e:
        error = type(e).__name__
        print(f"Error fetching Telegram @{channel_username}: {e}")
    print(f"Telegram @{channel_username}: {len(news_items)} new candidates.")
    return news_items, error

def rewrite_with_gemini(raw_text):
    """دەقی هەواڵەکە بە Gemini دادەڕێژێتەوە بەپێی ڕێنماییە کوردییەکان."""
    if not GEMINI_API_KEY:
        print("GEMINI_API_KEY is not set; skipping publication.")
        return None

    base_url = "https://generativelanguage.googleapis.com/v1beta"
    headers = {"x-goog-api-key": GEMINI_API_KEY}
    model = GEMINI_MODEL

    system_prompt = (
        "تۆ وەرگێڕ و سەرنووسەری شارەزای هەواڵی کوردیی سۆرانی (شێوازی ڕۆژنامەوانیی کوردستانی عێراق)یت. "
        "سەرچاوە دەتوانێت فارسی، عەرەبی، ئینگلیزی یان کوردی بێت؛ سەرەتا واتای هەواڵەکە تێبگە، "
        "پاشان بە سۆرانییەکی سروشتی، ڕەوان و ڕۆژنامەوانی دایبڕێژەوە، نەک وەرگێڕانی وشە بە وشە. "
        "ڕستەسازی فارسی و عەرەبی مەگوازەوە بۆ کوردی؛ وشە و دەستەواژەی باوی سۆرانی بەکاربهێنە. "
        "ناوە تایبەتەکان، ژمارەکان، بەروارەکان، شوێنەکان و وتە ڕاستەوخۆکان بە وردی بپارێزە. "
        "هیچ زانیاری، هۆکار، ژمارە یان وتەیەکی نەبوو لە سەرچاوە زیاد مەکە. "
        "ئەگەر بانگەشەیەک پشتڕاست نەکرابێتەوە، بە ڕوونی بیخە پاڵ سەرچاوەکە. "
        "تەنها JSON ـێکی دروست بە دوو خانەی title و body بگەڕێنەوە. "
        "title سەردێڕێکی کورت و ڕوونی سۆرانی بێت؛ body ئەگەر سەرچاوە وردەکارییەکی بەس هەیە سێ تا پێنج پەرەگرافی ڕەوان بێت، "
        "بەڵام ئەگەر دەقی سەرچاوە کورتە، هەواڵەکە بە زۆر درێژ مەکەوە. "
        "دەقی فارسی یان عەرەبی بە خاوی مەهێڵەوە و بە تێکەڵاوی زمانەکان مەینووسە. "
        "سەردێڕ و هەموو ناوەڕۆک بە کوردیی سۆرانیی پاک و سروشتی بنووسە؛ بە تایبەتی وشەی فارسی وەک بهای، برای، است، شد و درباره مەهێڵەوە. "
        "سەردێڕەکە دەبێت سێ وشە یان زیاتر بێت و واتای هەواڵەکە بگەیەنێت، نەک تەنها ناوێک یان ژمارەیەک. "
        "هیچ بەشێکی دەقی سەرچاوە لە وەرگێڕاندا مەسڕەوە؛ پێش گەڕاندنەوەی JSON خۆت بپشکنە کە هیچ ڕستەی فارسی یان عەرەبی تێدا نەماوە. "
        "هیچ URL، لینک، هاشتاگ، HTML، Markdown یان @username مەنووسە."
    )

    payload = {
        "contents": [
            {
                "parts": [
                    {"text": f"{system_prompt}\n\nدەقی خاوی هەواڵەکە:\n{raw_text}"}
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.4,
            "maxOutputTokens": 2400,
            "responseMimeType": "application/json"
        }
    }

    def request_with_retry(selected_model):
        endpoint = f"{base_url}/models/{selected_model}:generateContent"
        for attempt in range(3):
            try:
                response = requests.post(endpoint, headers=headers, json=payload, timeout=45)
            except (requests.Timeout, requests.ConnectionError) as exc:
                if attempt == 2:
                    print(f"Gemini transport unavailable after retries ({type(exc).__name__}).")
                    return None
                delay = (5, 15)[attempt]
                print(f"Gemini transport issue; retry {attempt + 1}/2 in {delay}s.")
                time.sleep(delay)
                continue
            if response.status_code not in (500, 502, 503, 504):
                return response
            if attempt == 2:
                print(f"Gemini HTTP {response.status_code} after 3 attempts; keeping article for retry.")
                return response
            delay = (5, 15)[attempt]
            print(f"Gemini HTTP {response.status_code}; retry {attempt + 1}/2 in {delay}s.")
            time.sleep(delay)
        return None

    try:
        response = request_with_retry(model)
        if response is None:
            return None
        if response.status_code == 404:
            # Some keys/projects have a different set of supported models.
            models_response = requests.get(f"{base_url}/models", headers=headers, timeout=15)
            models_response.raise_for_status()
            supported = [
                m["name"].removeprefix("models/")
                for m in models_response.json().get("models", [])
                if "generateContent" in m.get("supportedGenerationMethods", [])
                and "flash" in m.get("name", "").lower()
            ]
            if not supported:
                print("No accessible Gemini Flash models found for this API key.")
                return None
            model = next((m for m in supported if m.startswith("gemini-3.8-flash")), next((m for m in supported if m != GEMINI_MODEL), supported[0]))
            print(f"Requested model unavailable; retrying with available model: {model}")
            response = request_with_retry(model)
            if response is None:
                return None
        if response.status_code == 429:
            raise RuntimeError("GEMINI_QUOTA_EXCEEDED")
        if not response.ok:
            print(f"Gemini API returned HTTP {response.status_code}: {response.text[:300]}")
            return None
        res_json = response.json()
        candidate = res_json["candidates"][0]
        rewritten = "".join(part.get("text", "") for part in candidate.get("content", {}).get("parts", [])).strip()
        if candidate.get("finishReason") == "MAX_TOKENS":
            print("Gemini output truncated at token limit; keeping item for retry.")
            return None
        try:
            data = json.loads(rewritten)
        except json.JSONDecodeError as exc:
            print(f"Gemini returned invalid JSON ({exc.msg}); keeping item for retry.")
            return None
        if not isinstance(data, dict):
            return None
        title = re.sub(r"https?://\S+|www\.\S+", "", str(data.get("title", ""))).strip()
        body = re.sub(r"https?://\S+|www\.\S+", "", str(data.get("body", ""))).strip()
        if len(title) < 8 or len(body) < 60:
            print("Gemini returned an incomplete article; skipping.")
            return None
        return validate_ai_news({"title": title, "body": body}, source_text=raw_text)
    except RuntimeError as e:
        if str(e) == "GEMINI_QUOTA_EXCEEDED":
            raise
        print(f"Error calling Gemini: {e}")
        return None
    except Exception as e:
        print(f"Error calling Gemini: {e}")
        return None


def validate_ai_news(data, source_text=""):
    """Fail closed on incomplete, Persian, Arabic or unfaithfully copied text."""
    if not isinstance(data, dict):
        return None
    title = re.sub(r"https?://\S+|www\.\S+", "", str(data.get("title") or "")).strip()
    body = re.sub(r"https?://\S+|www\.\S+", "", str(data.get("body") or "")).strip()
    issue = sorani_quality.article_issue(title, body, source_text)
    if issue:
        print(f"News quality gate rejected article: {issue}.")
        return None
    return {"title": title, "body": body}


def rewrite_with_openrouter(raw_text):
    """Use OpenRouter only after Gemini cannot prepare the article."""
    if not OPENROUTER_API_KEY or not OPENROUTER_MODELS:
        print("OpenRouter not configured.")
        return None
    instructions = (
        "You are an experienced Iraqi Kurdish Sorani news editor. Translate Persian, Arabic, "
        "English or Kurdish source news into natural, fluent Kurdish Sorani (Arabic script), "
        "not literal Persian/Arabic calques. Preserve every name, number, date, attribution "
        "and uncertainty. Never invent facts. Return ONLY valid JSON with string fields "
        "title and body, a concise headline and a factual news article. No URLs, hashtags "
        "or markdown. Both fields MUST be Kurdish Sorani. Do not retain Persian or Arabic "
        "grammar such as بهای، برای، است، شد، درباره or any untranslated sentences. "
        "Write a complete headline with at least three meaningful words and translate the entire "
        "source, never just the first sentence. For full-source reports, cover all substantiated "
        "main facts in three to five clear paragraphs without adding claims not in the source. "
        "Check both fields for Sorani before replying."
    )
    for model in OPENROUTER_MODELS:
        try:
            response = requests.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={"Authorization": f"Bearer {OPENROUTER_API_KEY}",
                         "Content-Type": "application/json"},
                json={"model": model, "messages": [
                    {"role": "system", "content": instructions},
                    {"role": "user", "content": raw_text[:20000]}],
                    "temperature": 0.3, "max_tokens": 1800},
                timeout=35)
            if not response.ok:
                print(f"OpenRouter {model} HTTP {response.status_code}.")
                if response.status_code == 401:
                    break  # Invalid key: no other model can work.
                # 402 (no credit for a paid model) or 429 (rate limit): try the next model, e.g. the free router.
                continue
            body = response.json()
            if not isinstance(body, dict) or not body.get("choices"):
                err = body.get("error") if isinstance(body, dict) else None
                detail = err.get("message") if isinstance(err, dict) else (err or "unexpected response")
                print(f"OpenRouter {model} returned no result: {str(detail)[:120]}")
                continue
            content = body["choices"][0]["message"]["content"]
            if isinstance(content, list):
                content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
            content = str(content).strip()
            if content.startswith("```"):
                content = re.sub(r"^\x60{3}(?:json)?\s*|\s*\x60{3}$", "", content).strip()
            prepared = validate_ai_news(json.loads(content), source_text=raw_text)
            if prepared:
                return prepared
            print(f"OpenRouter {model}: incomplete or untranslated output.")
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError) as exc:
            snippet = ""
            if isinstance(exc, ValueError) and "response" in locals():
                snippet = f" HTTP {response.status_code}, body starts: {response.text[:80]!r}"
            print(f"OpenRouter {model} failed ({type(exc).__name__}).{snippet}")
    return None


def format_without_ai(item):
    """Safely format existing Sorani text without inventing or translating facts."""
    raw_title = str(item.get("title") or "")
    raw_body = str(item.get("content") or "")
    def clean(value):
        value = re.sub(r"https?://\S+|www\.\S+|@[A-Za-z0-9_]+|#[\w]+", "", value)
        value = re.sub(r"<[^>]*>", "", value)
        value = re.sub(r"[ \t]+", " ", value)
        return re.sub(r"\n{3,}", "\n\n", value).strip()
    title, body = clean(raw_title), clean(raw_body)
    # Do not publish untranslated foreign-language or nearly empty news.
    sorani_chars = re.findall(r"[ئۆێەڕڵڤ]", title + body)
    if len(sorani_chars) < 5 or len(body) < 60:
        print("Non-AI fallback rejected: insufficient Sorani text or article content.")
        return None
    if not title:
        meaningful_lines = [line.strip(" •-–—:،.؛!؟") for line in body.splitlines() if len(line.strip(" •-–—:،.؛!؟")) >= 8]
        title = (meaningful_lines[0] if meaningful_lines else body.strip(" •-–—:،.؛!؟"))[:110].strip()
    if len(title) < 8:
        print("Non-AI fallback rejected: missing meaningful title.")
        return None
    if len(title) + len(body) > 3600:
        body = body[: max(0, 3550 - len(title))].rsplit(" ", 1)[0] + "…"
    return validate_ai_news({"title": title, "body": body})


TRANSLATE_FALLBACK_ENABLED = os.getenv("TRANSLATE_FALLBACK_ENABLED", "true").lower() == "true"
TRANSLATE_ENDPOINT = "https://translate.googleapis.com/translate_a/single"
SORANI_LETTERS = r"[ئۆێەڕڵڤ]"

TRANSLATE_RETRY_SECONDS = (2, 5)
TRANSLATE_ERRORS = {}  # why the free service did not answer in this run, for the run log
TRANSLATE_SERVICE_FAILED = False  # set when the free translation service itself is unreachable

def _lost_text(text, translated):
    """True when a translation is far too short to hold the whole text."""
    return len(text) >= 60 and len(translated) < len(text) * 0.3


def _translate_text(text):
    """Free machine translation to Sorani (no Gemini). Returns None on any failure.

    Google is asked first; Microsoft only translates what Google refuses or leaves incomplete.
    """
    global TRANSLATE_SERVICE_FAILED
    params = {"client": "gtx", "sl": "auto", "tl": "ckb", "dt": "t"}

    def note(reason):
        reason = "translation_" + re.sub(r"[^a-z0-9]+", "_", reason.lower())
        TRANSLATE_ERRORS[reason] = TRANSLATE_ERRORS.get(reason, 0) + 1

    asked = []

    def ask_microsoft():
        if asked:
            return None
        asked.append(True)
        translated, reason = microsoft_translator.translate(text)
        if translated and _lost_text(text, translated):
            translated, reason = None, "microsoft_incomplete"
        if not translated:
            if reason:
                note(reason)
            return None
        TRANSLATE_ERRORS["translated_by_microsoft"] = TRANSLATE_ERRORS.get("translated_by_microsoft", 0) + 1
        return correct_terms(text, restore_months(text, join_pieces(translated)))

    for attempt in range(1 + len(TRANSLATE_RETRY_SECONDS)):
        try:
            res = requests.post(TRANSLATE_ENDPOINT, params=params, data={"q": text}, timeout=10,
                                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
            if not res.ok:
                note(f"http_{res.status_code}")
                print(f"Translation service HTTP {res.status_code}.")
                if res.status_code == 429:
                    # Google refuses for the whole round, so do not wait for a retry.
                    translated = ask_microsoft()
                    if translated:
                        return translated
            else:
                segments = res.json()[0]
                translated = "".join(seg[0] for seg in segments if seg and seg[0]).strip()
                if translated and not _lost_text(text, translated):
                    return correct_terms(text, restore_months(text, join_pieces(translated)))
                if translated:
                    # The service sometimes returns only the first line, such as
                    # "Iran:" above the news itself. Ask again on one line.
                    note("incomplete")
                    print("Translation left out most of the text.")
                    # A short label ("Iraq: ...") is what it stops at, so send the rest alone.
                    label = re.match(r"\s*[^:\n]{1,60}:\s*(?=\S.{20})", text, re.DOTALL)
                    if label and len(translated) <= 2 * label.end() + 10:
                        rest = _translate_text(text[label.end():])
                        return f"{translated.strip(' .:،')}: {rest}" if rest else None
                    joined = " ".join(text.split())
                    return _translate_text(joined) if joined != text else ask_microsoft()
        except (requests.RequestException, ValueError, IndexError, TypeError) as exc:
            note(type(exc).__name__)
            print(f"Translation attempt {attempt + 1} failed ({type(exc).__name__}).")
        if attempt < len(TRANSLATE_RETRY_SECONDS):
            time.sleep(TRANSLATE_RETRY_SECONDS[attempt])
    translated = ask_microsoft()
    if translated:
        return translated
    TRANSLATE_SERVICE_FAILED = True
    return None


def translate_to_sorani(text):
    """Translate to Sorani with every date of a Persian text calculated, not guessed.

    Returns None on any failure.
    """
    marked, dates = persian_dates.protect(text)
    translated = _translate_text(marked)
    if not dates or translated is None:
        return translated
    restored = persian_dates.restore(translated, dates)
    if restored is not None:
        return restored
    TRANSLATE_ERRORS["translation_lost_date"] = TRANSLATE_ERRORS.get("translation_lost_date", 0) + 1
    return _translate_text(persian_dates.plain(text))


def _fallback_headline(translated_body):
    """Create a meaningful headline from translated facts, not a broken first line."""
    text = re.sub(r"\s+", " ", str(translated_body or "")).strip()
    words = text.split()
    headline = " ".join(words[:14]).strip(" •-–—:،.؛!؟")
    if len(headline) > 120:
        headline = " ".join(headline[:120].split()[:-1]).strip(" •-–—:،.؛!؟")
    return headline


def headline_from_body(body, max_chars=110):
    """Headline for a post without one, such as a Telegram message.

    Telegram puts emoji, hashtags and bold text on lines of their own, so the
    first line can be only "🔴" or "#عاجل". Start at the first line with real
    words and join short pieces until they read as a headline.
    """
    picked = []
    for line in str(body or "").splitlines():
        line = re.sub(r"https?://\S+|www\.\S+|[#@]\w+", "", line)
        line = re.sub(r"^[^\w«\"(]+|[^\w»\").!؟?]+$", "", line).strip()
        if not line:
            continue
        picked.append(line)
        if len(re.findall(r"[^\W\d_]{2,}", " ".join(picked))) >= 4:
            break
    headline = " ".join(picked) or " ".join(str(body or "").split())
    if len(headline) > max_chars:
        headline = headline[:max_chars + 1].rsplit(" ", 1)[0][:max_chars]
    return headline


def _translation_chunks(text, max_chars=1400):
    """Split on whitespace so long reports are not silently cut at 2,000 chars."""
    result = []
    remaining = text.strip()
    while remaining:
        if len(remaining) <= max_chars:
            result.append(remaining)
            break
        split = max(remaining.rfind("\n", 0, max_chars + 1), remaining.rfind(" ", 0, max_chars + 1))
        if split < max_chars // 2:
            split = max_chars
        result.append(remaining[:split].strip())
        remaining = remaining[split:].strip()
    return [piece for piece in result if piece]


def translate_without_gemini(item):
    """Translate the FULL article and QA the Sorani title and body independently."""
    if not TRANSLATE_FALLBACK_ENABLED:
        return None

    def clean(value):
        value = re.sub(r"https?://\S+|www\.\S+|@[A-Za-z0-9_]+|#[\w]+", "", str(value or ""))
        value = re.sub(r"<[^>]*>", "", value)
        value = re.sub(r"[ \t]+", " ", value)
        return re.sub(r"\n{3,}", "\n\n", value).strip()

    title, body = clean(item.get("title")), clean(item.get("content"))
    if len(body) < 60:
        return None
    # Never silently truncate a story: keep it pending if the free fallback
    # cannot safely cover its full content within a single workflow run.
    if len(title) + len(body) > 3600:
        print("Translation fallback deferred: article exceeds safe translation budget.")
        return None

    translated_parts = []
    for chunk in _translation_chunks(ground(body, item)):
        translated = translate_to_sorani(chunk)
        if not translated:
            print("Translation fallback unavailable; keeping item pending.")
            return None
        translated_parts.append(translated.strip())
    translated_body = "\n\n".join(translated_parts).strip()

    # Many Telegram posts have no title. For those, derive it from a complete
    # Sorani sentence, never from the raw Persian first line.
    if title and len(sorani_quality._words(title)) >= 3 and len(title) >= 12:
        translated_title = translate_to_sorani(ground(title, item))
        if not translated_title:
            print("Translation fallback could not translate headline.")
            return None
        translated_title = re.sub(r"\s+", " ", translated_title).strip()
    else:
        translated_title = _fallback_headline(translated_body)

    result = validate_ai_news(
        {"title": translated_title, "body": translated_body},
        source_text=(title + "\n" + body).strip()
    )
    if not result:
        print("Translation fallback rejected by language and completeness QA; item remains pending.")
    return result


def post_telegram(method, data, files=None, timeout=40, result_meta=None):
    """Distinguish a confirmed rejection from unknown delivery, without leaking tokens."""
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/{method}"
    try:
        res = requests.post(url, json=data, timeout=(5, 15), allow_redirects=False) if files is None else requests.post(url, data=data, files=files, timeout=(5, timeout), allow_redirects=False)
    except requests.RequestException as exc:
        print(f"Telegram transport error ({type(exc).__name__}); delivery status uncertain.")
        return "uncertain"
    try:
        result = res.json()
    except ValueError:
        result = {}
    if not isinstance(result, dict):
        result = {}
    if res.ok and result.get("ok") is True:
        if result_meta is not None:
            messages = result.get("result")
            messages = messages if isinstance(messages, list) else [messages]
            ids = [m.get("message_id") for m in messages if isinstance(m, dict)
                   and isinstance(m.get("message_id"), int)]
            if not ids:
                return "uncertain"
            result_meta["message_ids"] = ids
        return "ok"
    print(f"Telegram response not confirmed: {method} HTTP {res.status_code}.")
    if res.status_code == 429 and result.get("ok") is False and result.get("error_code") == 429:
        if result_meta is not None:
            delay = (result.get("parameters") or {}).get("retry_after", 60)
            try:
                result_meta["retry_after"] = max(30, int(delay))
            except (TypeError, ValueError):
                result_meta["retry_after"] = 60
            return "rate_limited"
        return "uncertain"
    if res.status_code == 403 and result_meta is None:
        raise PermissionError("Telegram bot lacks access to the configured destination channel")
    if 400 <= res.status_code < 500 and result.get("ok") is False:
        if result_meta is not None:
            result_meta["error_code"] = res.status_code
        return "rejected"
    return "uncertain"


def publication_source(item):
    """Build attribution from collector metadata, independently of AI output."""
    kind = item.get("source_type")
    name = item.get("source_name") or ""
    source = str(item.get("source") or "")
    if not kind:
        if source.startswith("تێلیگرام"):
            kind = "telegram"
            name = source.removeprefix("تێلیگرام").strip(" ()@")
        elif source.startswith("facebook:"):
            kind = "facebook"
            name = source.split(":", 1)[1]
        else:
            kind = "website"
            name = urlparse(item.get("link") or "").hostname or source
    name = " ".join(str(name).split())[:150] or "نەناسراو"
    prefix = {"telegram": "تلگرامی", "facebook": "پەیجی", "website": "سایتی"}.get(kind, "سایتی")
    if item.get("government_official") is True:
        prefix = "ڕاگەیەندراوی فەرمی"
    return f"{prefix} - {name}"


def publication_credit(item):
    """Show source publication time, or explicitly label the collection time."""
    label = publication_source(item)
    if item.get('government_official') is True:
        label += ' ' + ' '.join('#'+t for t in tag_government(item))
    if item.get("international_source"):
        byline = " ".join(str(item.get("source_byline") or "").split())[:120]
        if byline:
            label += "\nنووسەر: " + byline
        original = str(item.get("link") or "").strip()
        if original.startswith("https://"):
            label += "\nسەرچاوەی هەواڵ: " + original
    method = (item.get("progress") or {}).get("method")
    method_labels = {
        "gemini": "داڕشتنەوەی جێمێنای",
        "translation": "وەرگێڕاوی ئەیجێنت",
        "source": "خاو لە سەرچاوەکەوە",
    }
    if method in method_labels:
        label += "\n- " + method_labels[method]
    candidates = [
        (item.get("source_published_at"), "کاتی بڵاوکردنەوە لە سەرچاوە"),
        (item.get("fetched_at") or (item.get("progress") or {}).get("received_at"), "کاتی وەرگرتن"),
    ]
    for value, caption in candidates:
        if not value:
            continue
        try:
            stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                continue  # Do not guess the source timezone.
            local = stamp.astimezone(timezone(timedelta(hours=3)))
            if value == item.get("source_published_at") and item.get("source_date_precision") == "day":
                return label + "\nبەرواری بڵاوکردنەوە لە سەرچاوە: " + local.strftime("%d/%m/%Y")
            return label + "\n" + caption + ": " + local.strftime("%d/%m/%Y - %H:%M") + " (کاتی عێراق)"
        except (ValueError, TypeError, OverflowError):
            continue
    return label + "\nکاتی سەرچاوە بەردەست نییە"


def telegram_text_length(value):
    """Count UTF-16 code units, matching Telegram's text-length accounting."""
    return len(str(value).encode("utf-16-le")) // 2


def split_long_telegram_article(title, body, source_label="", limit=4000):
    """Split a long report into as many complete Telegram texts as required.

    Preserve the body verbatim. Prefer paragraph/sentence boundaries and
    reserve the source attribution for the final part. Every rendered part,
    including its HTML header, must fit Telegram's message limit.
    """
    title = str(title or "").strip()
    body = str(body or "")
    if len(body) < 2 or limit < 200:
        return None

    title_html = html.escape(title)
    attribution = "\n\n" + html.escape(source_label) if source_label else ""
    parts = []
    offset = 0

    while offset < len(body):
        part_number = len(parts) + 1
        label = "یەکەم" if part_number == 1 else str(part_number)
        heading = f"{title_html} — بەشی {label}" if title else f"بەشی {label}"
        prefix = f"<b>{heading}</b>\n\n"

        # Prefer to finish the whole remainder in this part when it fits,
        # including attribution. Otherwise find the largest safe body slice.
        remaining = body[offset:]
        if telegram_text_length(prefix + html.escape(remaining) + attribution) <= limit:
            parts.append(prefix + html.escape(remaining))
            offset = len(body)
            break

        # Reserve room for the source credit in case this becomes the final part.
        available = limit - telegram_text_length(prefix) - telegram_text_length(attribution)
        low, high = 1, len(remaining)
        while low < high:
            middle = (low + high + 1) // 2
            if telegram_text_length(html.escape(remaining[:middle])) <= available:
                low = middle
            else:
                high = middle - 1
        cut = low
        if cut <= 0:
            return None

        # Move to a nearby natural boundary without exceeding the limit.
        for delimiter in ("\n\n", "\n", "؟ ", ". ", "؛ ", "، ", " "):
            candidates = []
            before = remaining.rfind(delimiter, max(0, cut - 450), cut)
            after = remaining.find(delimiter, cut, min(len(remaining), cut + 450))
            for found in (before, after):
                if found >= 0:
                    boundary = found + len(delimiter)
                    if 1 <= boundary <= cut and telegram_text_length(html.escape(remaining[:boundary])) <= available:
                        candidates.append(boundary)
            if candidates:
                cut = min(candidates, key=lambda value: abs(value - cut))
                break

        chunk = remaining[:cut]
        if not chunk.strip():
            return None
        parts.append(prefix + html.escape(chunk))
        offset += cut

    if not parts:
        return None
    parts[-1] += attribution
    if len(parts) < 2 or any(telegram_text_length(part) > limit for part in parts):
        return None
    # The source credit is appended only after the final part is determined.
    return tuple(parts)


def send_to_telegram(message_text, source_link=None, image_url=None, video_url=None, image_urls=None, source_label=None, delivery_state=None, on_part_confirmed=None, independent=False):
    """هەواڵە داڕێژراوەکە (و ڤیدیۆ یان وێنەکەی ئەگەر هەبێت) دەنێرێت بۆ چەناڵی مەبەست بە بۆتی تێلیگرام."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("Telegram destination is not configured.")
        return False

    if independent and not isinstance(delivery_state, dict):
        raise ValueError("Independent Telegram delivery requires a checkpoint")

    def post(method, data, files=None, timeout=40):
        if not independent:
            return post_telegram(method, data, files, timeout)
        meta = {}
        status = post_telegram(method, data, files, min(timeout, 60), result_meta=meta)
        delivery_state["telegram_last_status"] = status
        delivery_state["telegram_retry_after"] = meta.get("retry_after", 0)
        delivery_state["telegram_error_code"] = meta.get("error_code")
        if meta.get("message_ids"):
            ids = delivery_state.setdefault("telegram_message_ids", [])
            ids.extend(i for i in meta["message_ids"] if i not in ids)
        return status

    title = body = ""
    if isinstance(message_text, dict):
        title = message_text.get("title", "").strip()
        body = message_text.get("body", "").strip()
        if not title or not body:
            return False
        full_text = "<b>" + html.escape(title) + "</b>\n\n" + html.escape(body)
    else:
        body = re.sub(r"</?b>", "", str(message_text), flags=re.IGNORECASE)
        full_text = html.escape(body)
    attribution = "\n\n" + html.escape(source_label) if source_label else ""
    full_text += attribution
    if independent and delivery_state.get("telegram_media_sent"):
        # A confirmed media caption must not be posted twice after the body fails.
        payload = {"chat_id": TELEGRAM_CHAT_ID, "text": html.escape(body) + attribution,
                   "parse_mode": "HTML", "disable_web_page_preview": True}
        return post("sendMessage", payload) == "ok"
    if telegram_text_length(full_text) > 4000:
        # Long news is split into as many complete Telegram messages as
        # required. Other destinations receive the original unsplit report.
        # Do not send media in this branch: a caption would create an extra
        # message and complicate resumable multipart delivery.
        split_parts = split_long_telegram_article(title, body, source_label)
        if split_parts is None:
            print("Article cannot be safely split for Telegram; keeping it pending.")
            if independent:
                delivery_state["telegram_block_reason"] = "article_exceeds_two_messages"
            return False
        signature = hashlib.sha256("\u0000".join(split_parts).encode("utf-8")).hexdigest()
        delivered = 0
        if isinstance(delivery_state, dict):
            previous = delivery_state.get("telegram_delivery")
            if isinstance(previous, dict):
                if previous.get("signature") != signature:
                    print("Telegram multipart delivery changed after sending part one; refusing duplicate/mismatched resend.")
                    if independent:
                        delivery_state["telegram_block_reason"] = "multipart_signature_changed"
                    return False
                delivered = previous.get("sent", 0)
                if not isinstance(delivered, int) or not 0 <= delivered <= len(split_parts):
                    return False
        for i in range(delivered, len(split_parts)):
            payload = {
                "chat_id": TELEGRAM_CHAT_ID, "text": split_parts[i],
                "parse_mode": "HTML", "disable_web_page_preview": True,
            }
            status = post("sendMessage", payload)
            if status != "ok":
                print(f"Telegram long news part {i + 1}/{len(split_parts)} not confirmed; will retry from saved checkpoint.")
                return False
            if isinstance(delivery_state, dict):
                delivery_state["telegram_delivery"] = {
                    "signature": signature, "sent": i + 1,
                }
                if on_part_confirmed:
                    on_part_confirmed()
        print(f"Telegram long news delivered in {len(split_parts)} complete parts.")
        return True

    text_payload = {"chat_id": TELEGRAM_CHAT_ID, "text": full_text, "parse_mode": "HTML", "disable_web_page_preview": True}

    def build_caption():
        """Returns (caption, is_short) or None when the article cannot be captioned."""
        if len(full_text) <= 1000:
            return full_text, True
        if not title:
            return None
        return "<b>" + html.escape(title[:900]) + "</b>", False

    def finish(status, method, short):
        """Returns True (delivered), False (uncertain; retry later) or None (rejected; try the next option)."""
        if status == "ok":
            if short:
                return True
            # Telegram captions are limited to 1024 characters: media with the headline, article in a second message.
            if independent:
                delivery_state["telegram_media_sent"] = True
                if on_part_confirmed:
                    on_part_confirmed()
            return post("sendMessage", dict(text_payload, text=html.escape(body) + attribution)) == "ok"
        if status in ("uncertain", "rate_limited"):
            return False
        if independent and delivery_state.get("telegram_error_code") in (401, 403, 404):
            return False
        print(f"{method} rejected; trying the next option.")
        return None

    def send_media(method, field, filename, data, content_type, upload_timeout, extra=None):
        built = build_caption()
        if not built:
            return None
        caption, short = built
        payload = {"chat_id": TELEGRAM_CHAT_ID, "caption": caption, "parse_mode": "HTML"}
        payload.update(extra or {})
        return finish(post(method, payload, {field: (filename, data, content_type)}, upload_timeout), method, short)

    def send_album(photos):
        built = build_caption()
        if not built:
            return None
        caption, short = built
        media, files = [], {}
        for i, (data, content_type) in enumerate(photos):
            entry = {"type": "photo", "media": f"attach://photo{i}"}
            if i == 0:
                entry.update({"caption": caption, "parse_mode": "HTML"})
            media.append(entry)
            files[f"photo{i}"] = (f"news{i}.jpg", data, content_type)
        status = post("sendMediaGroup", {"chat_id": TELEGRAM_CHAT_ID, "media": json.dumps(media)}, files, 90)
        return finish(status, "sendMediaGroup", short)

    video = download_video(video_url) if video_url else None
    if video:
        data, content_type = video
        extra = {"supports_streaming": "true"}
        info = read_mp4_info(data)
        if info:
            # Without explicit size Telegram may guess the aspect ratio wrong (stretched or cropped video).
            extra.update({"width": str(info[0]), "height": str(info[1])})
            if info[2] > 0:
                extra["duration"] = str(info[2])
        outcome = send_media("sendVideo", "video", "news." + content_type.split("/")[-1], data, content_type, 180, extra)
        if outcome is not None:
            return outcome

    urls = list(image_urls or ([image_url] if image_url else []))[:MAX_ALBUM_IMAGES]
    photos = [p for p in (download_image(u) for u in urls) if p]
    if len(photos) >= 2:
        outcome = send_album(photos)
        if outcome is not None:
            return outcome
    if photos:
        data, content_type = photos[0]
        outcome = send_media("sendPhoto", "photo", "news." + content_type.split("/")[-1].replace("jpeg", "jpg"), data, content_type, 40)
        if outcome is not None:
            return outcome

    return post("sendMessage", text_payload) == "ok"


DRAIN_TARGET = timedelta(minutes=10)  # drain a busy newsroom queue promptly without flooding Telegram
MAX_POSTS_PER_RUN = 60  # bounded by runtime; Telegram transport limits still apply

def adaptive_interval(pending_count):
    """Publish faster as backlog grows: 5m quiet, 3m small, down to 25s busy."""
    if pending_count <= 1:
        return timedelta(minutes=5)
    seconds = DRAIN_TARGET.total_seconds() / pending_count
    return timedelta(seconds=min(180, max(25, seconds)))


PENDING_MAX_AGE = timedelta(hours=6)   # older news is stale: drop it instead of publishing it late
BLOCKED_MAX_AGE = timedelta(hours=1)   # items that cannot be turned into safe text are retried for an hour at most
RECENT_LIMIT = 30

def prune_pending(state, seen_ids, now=None):
    """Remove stale or permanently blocked items from the queue and mark them as seen. Returns how many were dropped."""
    now = now or datetime.now(timezone.utc)
    kept, dropped = [], 0
    for item in state.get("pending_items", []):
        if not isinstance(item, dict) or not item.get("id"):
            continue
        progress = item.get("progress") or {}
        try:
            received = datetime.fromisoformat(str(progress.get("received_at") or item.get("fetched_at") or ""))
            age = now - received
        except (ValueError, TypeError):
            age = timedelta(0)
        # A successfully delivered part 1 must never be discarded as stale:
        # otherwise Telegram would be left with an incomplete news report.
        multipart = item.get("telegram_delivery") or {}
        if isinstance(multipart, dict) and isinstance(multipart.get("sent"), int) and multipart.get("sent") > 0:
            kept.append(item)
            continue
        limit = BLOCKED_MAX_AGE if progress.get("stage") == "blocked_content" else PENDING_MAX_AGE
        if item.get("topics") == []:
            limit = min(limit, timedelta(minutes=editorial.load_policy()["unmatched_max_age_minutes"]))
        if age > limit:
            seen_ids.add(item["id"])
            live_signals.emit("dropped", item, reason="waited_too_long")
            dropped += 1
        else:
            kept.append(item)
    state["pending_items"] = kept
    return dropped

def merge_pending(state, items, seen_ids):
    """Persist unposted news across runs, including Facebook polling cooldowns."""
    pending = state.get("pending_items", [])
    if not isinstance(pending, list):
        raise RuntimeError("Invalid pending news queue")
    merged = {}
    for item in pending + items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        if item["id"] not in seen_ids:
            merged.setdefault(item["id"], item)
    state["pending_items"] = list(merged.values())
    return state["pending_items"]


def source_key(item):
    if item.get("source_type") and item.get("source_name"):
        return str(item["source_type"]) + ":" + str(item["source_name"])
    return str(item.get("source") or publication_source(item))


def choose_pending(items, state, attempted, now=None):
    """Least recently served source first; honor per-item delivery retry backoff."""
    now = now or datetime.now(timezone.utc)
    available = []
    for item in items:
        if item["id"] in attempted:
            continue
        eligible_at = (item.get("progress") or {}).get("eligible_at")
        if eligible_at:
            try:
                if datetime.fromisoformat(eligible_at) > now:
                    continue
            except (TypeError, ValueError):
                # A malformed retry timestamp must not permanently poison the queue.
                print("Invalid item retry timestamp; making item eligible for recovery.")
        available.append(item)
    # Finish a confirmed Telegram part 1 before publishing a different story.
    unfinished = [item for item in available if isinstance(item.get("telegram_delivery"), dict)
                  and isinstance(item["telegram_delivery"].get("sent"), int) and item["telegram_delivery"].get("sent") > 0]
    if unfinished:
        return unfinished[0]
    others = [item for item in available if not waits_last(item)]
    if others:
        available = others
    else:
        order = lambda item: agent_config.for_item(AGENTS, item)["priority"]
        nearest = min(map(order, available), default=None)
        available = [item for item in available if order(item) == nearest]
        # What such a desk wants most (for sports: stars and European leagues) goes first.
        available = [item for item in available if agent_config.leads(
            agent_config.for_item(AGENTS, item), item.get("title") or str(item.get("content"))[:200])] or available
    # A story the translation service failed on waits behind the others, so it
    # cannot use up the few failures allowed per round and block every story.
    untried = [item for item in available if not item.get("translation_failures")]
    if untried:
        available = untried
    # Verified finance statements precede ordinary source turns in both modes.
    finance = [item for item in available if finance_priority(item)]
    if finance:
        return min(finance, key=lambda item: item.get("source_published_at") or item.get("fetched_at") or "")
    if INDEPENDENT_DISTRIBUTION:
        # Breaking news has global priority rather than waiting behind a quiet source.
        urgent = [item for item in available if is_breaking(item)]
        if urgent:
            available = urgent
    # Already-prepared Gemini stories always have publication priority.
    gemini_ready = [item for item in available if item.get("prepared_method") == "gemini"]
    if gemini_ready:
        available = gemini_ready
    # Wanted topics first; items outside the policy only run when nothing wanted is waiting.
    wanted = [item for item in available if item.get("topics", ["legacy"])]
    if wanted:
        available = wanted
    # News of the region goes before major events elsewhere.
    available = [item for item in available if item.get("topics") != ["world"]] or available
    # A full story of the same news replaces the alert, so it is prepared first.
    available = [item for item in available if not headline_alerts.is_alert(item)] or available
    if not available:
        return None
    turns = state.get("source_turns", {})
    sources = list(dict.fromkeys(source_key(item) for item in available))
    selected = min(sources, key=lambda key: turns.get(key, 0))
    candidates = [item for item in available if source_key(item) == selected]
    return next((item for item in candidates if is_breaking(item)), candidates[0])


def schedule_delivery_retry(item, state, now=None):
    """Back off one failed destination without blocking unrelated queued stories."""
    now = now or datetime.now(timezone.utc)
    progress = item.setdefault("progress", {})
    attempts = progress.get("delivery_attempts", 0)
    if not isinstance(attempts, int) or isinstance(attempts, bool) or attempts < 0:
        attempts = 0
    attempts += 1
    delays = (60, 120, 300, 600, 1800)
    delay = delays[min(attempts - 1, len(delays) - 1)]
    progress["delivery_attempts"] = attempts
    progress["eligible_at"] = (now + timedelta(seconds=delay)).isoformat()
    track_article(item, state, "delivery_retry",
                  f"ناردنی تێلیگرام سەرکەوتوو نەبوو؛ دوای {delay} چرکە دووبارە هەوڵ دەدرێتەوە")
    return delay


# Preparation stages the PNA live page shows, by their signal name.
LIVE_STAGES = {"selected": "checking", "duplicate": "duplicate",
               "translation_pending": "held", "blocked_content": "held"}


def track_article(item, state, stage, reason="", method=None):
    """Persist per-article progress; titles are taken from the source or prepared text."""
    now = datetime.now(timezone.utc).isoformat()
    progress = item.setdefault("progress", {})
    progress.setdefault("received_at", now)
    progress.update({"stage": stage, "updated_at": now, "reason": reason})
    if method is not None:
        progress["method"] = method
    history = progress.setdefault("history", [])
    if not history or history[-1].get("stage") != stage or history[-1].get("reason") != reason:
        history.append({"stage": stage, "at": now, "reason": reason,
                        "method": progress.get("method", "undecided")})
        del history[:-30]
    if stage in LIVE_STAGES:
        live_signals.emit(LIVE_STAGES[stage], item,
                          reason=reason if stage in ("translation_pending", "blocked_content") else None)
    save_publication_state(state)


def story_text(prepared):
    """Title and body of a prepared story (dict) or the plain text itself."""
    if isinstance(prepared, dict):
        return str(prepared.get("title", "")) + "\n" + str(prepared.get("body", ""))
    return str(prepared)



def dashboard_media_items(item, title):
    """Build a compact, deduplicated WordPress media manifest from the original source item."""
    media = []
    seen_media_urls = set()

    image_urls = item.get("images") if isinstance(item.get("images"), list) else []
    if item.get("image"):
        image_urls = [item.get("image")] + image_urls

    for image_url in image_urls[:10]:
        media_url = str(image_url or "").strip()
        if media_url.startswith("https://") and media_url not in seen_media_urls:
            media.append({"type": "image", "url": media_url, "alt": title})
            seen_media_urls.add(media_url)

    video_url = str(item.get("video") or item.get("video_url") or "").strip()
    if video_url.startswith("https://") and video_url not in seen_media_urls:
        media.append({"type": "video", "url": video_url, "alt": title})
        seen_media_urls.add(video_url)

    return media


def send_news_to_dashboard(item, prepared_text):
    """Send a Telegram-published article to the configured WordPress archive."""
    if not DASHBOARD_NEWS_API_URL or not DASHBOARD_NEWS_API_KEY:
        return None
    if not isinstance(prepared_text, dict):
        print("WordPress news sync skipped: prepared article is not structured.")
        return False

    title = str(prepared_text.get("title", "")).strip()
    body = str(prepared_text.get("body", "")).strip()
    if not title or not body:
        print("WordPress news sync skipped: title/body missing.")
        return False

    if sorani_quality.delivery_issue(title, body, item.get("prepared_method")):
        print("WordPress translation held")
        return False

    # Keep the Telegram album and video with the WordPress news item.
    media = dashboard_media_items(item, title)
    image_urls = item.get("images") if isinstance(item.get("images"), list) else []
    first_image_url = str(item.get("image") or (image_urls[0] if image_urls else "")).strip()

    payload = {
        "id": str(item.get("id", "")).strip(),
        "title": title,
        "body": body,
        "source": str(item.get("source_name") or item.get("source") or "Telegram"),
        **government_bridge.fields(item),
        "source_url": str(item.get("link") or ""),
        "image_url": first_image_url,
        "media": media,
        "published_at": datetime.now(timezone.utc).isoformat(),
    }
    if not payload["id"]:
        print("WordPress news sync skipped: article id missing.")
        return False

    headers = {
        "X-WM-News-Key": DASHBOARD_NEWS_API_KEY,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    for attempt in range(3):
        try:
            response = requests.post(
                DASHBOARD_NEWS_API_URL,
                headers=headers,
                json=payload,
                timeout=(5, 90),
                allow_redirects=False,
            )
            if response.status_code in (200, 201):
                print("WordPress news sync succeeded.")
                return True
            print(f"WordPress news sync returned HTTP {response.status_code}.")
            if response.status_code < 500 and response.status_code != 429:
                return False
        except requests.RequestException as exc:
            print(f"WordPress news sync attempt {attempt + 1}/3 failed ({type(exc).__name__}).")
        if attempt < 2:
            time.sleep(2 * (attempt + 1))
    return False


def retry_pending_dashboard_news(state):
    """Retry durable WordPress sync items independently of Telegram publication."""
    if not DASHBOARD_NEWS_API_URL or not DASHBOARD_NEWS_API_KEY:
        return
    pending = state.setdefault("dashboard_sync_pending", [])
    if not isinstance(pending, list) or not pending:
        return
    remaining = []
    for entry in pending[-100:]:
        item = entry.get("item", {})
        prepared = entry.get("prepared_text", {})
        if not send_news_to_dashboard(item, prepared):
            remaining.append(entry)
    state["dashboard_sync_pending"] = remaining
    save_publication_state(state)


def sync_pending_aggregator_news(state, new_items):
    """Send only fully prepared Sorani articles to PayamNewsAggregator; never raw source text."""
    if not PAYAM_AGGREGATOR_INGEST_URL or not PAYAM_AGGREGATOR_INGEST_TOKEN:
        if AGGREGATOR_SYNC_ONLY:
            raise RuntimeError("Aggregator sync-only mode requires PAYAM_AGGREGATOR_INGEST_URL and PAYAM_AGGREGATOR_INGEST_TOKEN.")
        return
    endpoint = urlparse(PAYAM_AGGREGATOR_INGEST_URL)
    local_http = endpoint.scheme == "http" and endpoint.hostname in ("localhost", "127.0.0.1", "::1") and PAYAM_AGGREGATOR_ALLOW_LOCAL_HTTP
    if not endpoint.netloc or (endpoint.scheme != "https" and not local_http):
        print("Payam aggregator sync skipped: use HTTPS, or explicitly allow HTTP only for localhost testing.")
        return

    queue = state.setdefault("aggregator_sync_pending", [])
    if not isinstance(queue, list):
        queue = []
    # Never retry legacy raw-source entries; only completed articles belong in this outbox.
    queue = [entry for entry in queue if isinstance(entry, dict)
             and entry.get("prepared_method") and entry.get("title") and entry.get("content")]
    state["aggregator_sync_pending"] = queue
    queued_keys = {
        (str(entry.get("source_type", "")), str(entry.get("source_name", "")), str(entry.get("id", "")))
        for entry in queue if isinstance(entry, dict)
    }

    for item in new_items:
        if not isinstance(item, dict) or not item.get("id") or not item.get("content") or not item.get("prepared_method"):
            continue
        key = (str(item.get("source_type") or "unknown"),
               str(item.get("source_name") or item.get("source") or "نەناسراو"),
               str(item.get("id")))
        if key not in queued_keys:
            queue.append(item)
            queued_keys.add(key)

    # Keep retries bounded per run; remaining entries stay in the durable state file.
    eligible = [entry for entry in queue if not sorani_quality.delivery_issue(entry.get("title"), entry.get("content"), entry.get("prepared_method"))]
    print("PNA_TRANSLATION_HELD", len(queue) - len(eligible))
    batch_limit = min(len(eligible), 100)
    acknowledged = set()
    for offset in range(0, batch_limit, 25):
        batch = eligible[offset:offset + 25]
        payload_items = []
        for item in batch:
            published = item.get("source_published_at")
            if published:
                try:
                    published = datetime.fromisoformat(str(published).replace("Z", "+00:00")).isoformat()
                except ValueError:
                    published = None
            link = str(item.get("link") or "").strip()
            if not link.startswith(("https://", "http://")):
                link = None
            image_candidates = item.get("images") if isinstance(item.get("images"), list) else []
            image_url = item.get("image_url") or item.get("image") or (image_candidates[0] if image_candidates else None)
            if not isinstance(image_url, str) or not image_url.startswith(("https://", "http://")):
                image_url = None
            audio_candidates = item.get("audios") if isinstance(item.get("audios"), list) else []
            audio_url = item.get("audio_url") or item.get("audio") or (audio_candidates[0] if audio_candidates else None)
            if not isinstance(audio_url, str) or not audio_url.startswith(("https://", "http://")):
                audio_url = None
            payload_items.append({
                **government_bridge.fields(item),
                **health_bridge.fields(item),
                **agent_metadata(item),
                "id": str(item.get("id", "")),
                "source_type": str(item.get("source_type") or "unknown")[:40],
                "source_name": str(item.get("source_name") or item.get("source") or "نەناسراو")[:190],
                "title": str(item.get("title") or "")[:700],
                "content": str(item.get("content") or "")[:200000],
                "prepared_method": str(item.get("prepared_method") or "unknown")[:40],
                "link": link,
                "image_url": image_url,
                "audio_url": audio_url,
                "author": str(item.get("author") or "")[:190] or None,
                "source_published_at": published,
            })

        headers = {
            "Authorization": "Bearer " + PAYAM_AGGREGATOR_INGEST_TOKEN,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        try:
            response = requests.post(
                PAYAM_AGGREGATOR_INGEST_URL,
                headers=headers,
                json={"items": payload_items},
                timeout=(5, 30),
                allow_redirects=False,
            )
            try:
                result = response.json()
            except ValueError:
                body = (response.text or "").replace("\\r", " ").replace("\\n", " ")[:1500]
                print(f"PayamNewsAggregator returned non-JSON response (HTTP {response.status_code}); body: {body}; items remain queued.")
                break
            if response.status_code == 200 and isinstance(result, dict):
                if result.get("accepted") == len(batch):
                    for item in batch:
                        acknowledged.add((
                            str(item.get("source_type") or "unknown"),
                            str(item.get("source_name") or item.get("source") or "نەناسراو"),
                            str(item.get("id", "")),
                        ))
                    print(f"PayamNewsAggregator sync accepted {len(batch)} source items.")
                    continue
            if response.status_code == 422:
                details = result.get("errors", result) if isinstance(result, dict) else result
                print(f"PayamNewsAggregator validation failed (HTTP 422): {str(details)[:1500]}; items remain queued.")
            else:
                print(f"PayamNewsAggregator sync returned HTTP {response.status_code}: {str(result)[:1500]}; items remain queued.")
        except requests.RequestException as exc:
            print(f"PayamNewsAggregator sync failed ({type(exc).__name__}: {exc}); items remain queued.")
            break

    state["aggregator_sync_pending"] = [
        item for item in queue
        if (
            str(item.get("source_type") or "unknown"),
            str(item.get("source_name") or item.get("source") or "نەناسراو"),
            str(item.get("id", "")),
        ) not in acknowledged
    ]



MAX_TRANSLATION_FAILURES = 3  # per wave
TRANSLATORS = 4      # requests to the free translation service at the same time
TRANSLATE_AHEAD = 8  # stories translated together
TRANSLATION_HOLD = timedelta(minutes=15)


def telegram_delivery_interval(count, urgent):
    """Seconds between stories. A story may need three messages (photo and two
    parts) and Telegram allows about 20 messages a minute in one chat."""
    return 8 if urgent else 12


def final_delivery_seconds(elapsed):
    """Telegram needs seconds between stories: a quick round gives it the time left
    before the next one starts. An empty queue ends the round at once."""
    return max(10, min(90, 430 - elapsed), min(170, 265 - elapsed))


def world_event_is_new(state, key, now=None):
    """One story per major world event per hour: twenty sources report the same strike."""
    now = now or datetime.now(timezone.utc)
    gap = timedelta(minutes=editorial.load_policy()["world_events"]["same_event_minutes"])
    recent = {name: at for name, at in state.get("world_events", {}).items()
              if now - datetime.fromisoformat(at) < gap}
    new = key not in recent
    if new:
        recent[key] = now.isoformat()
    state["world_events"] = recent
    return new


def live_relevance(item, accepted, outcome):
    """A rejected story is collected again every round; report its rejection once."""
    if accepted:
        live_signals.emit("accepted", item)
    elif live_signals.first_time("rejected", item.get("id")):
        live_signals.emit("rejected", item, reason=outcome.removeprefix("rejected_"))


def run_agent():
    if not PUBLISH_ENABLED and not AGGREGATOR_SYNC_ONLY:
        print("Safe mode: publication disabled until explicitly enabled.")
        return
    started = time.monotonic()
    print("Checking for new articles...")
    seen_ids = load_seen_ids()
    state = load_publication_state()
    microsoft_translator.start(state)
    if INDEPENDENT_DISTRIBUTION:
        distribution.recover(state, PRIVATE_STORE.checkpoint)
        # Reconcile any durable job which was queued before an interrupted preparation cleanup.
        registered = set(distribution.queue(state))
        seen_ids.update(registered)
        state["pending_items"] = [item for item in state.get("pending_items", []) if item.get("id") not in registered]
        PRIVATE_STORE.checkpoint()
        run_distribution(state, seen_ids, seconds=25, max_per_destination=4)
    else:
        sync_pending_aggregator_news(state, [])
        if not AGGREGATOR_SYNC_ONLY:
            retry_pending_dashboard_news(state)
    # Collectors remain unchanged; this wrapper records safe aggregate counts only.
    new_items = []
    collection_counts = {}
    source_counts = {}
    collection_skips = {}

    def add_collected(collector, agent_key, rows):
        tagged = tag_agent_items(rows, agent_key)
        intake_diagnostics.record_collection(
            tagged, collector, agent_key, collection_counts, source_counts
        )
        new_items.extend(tagged)

    if AGENT_CONFIG_ERRORS:
        print("AGENT_CONFIG_ERROR " + " ".join(AGENT_CONFIG_ERRORS))
    # International pages take about a minute. They are read beside the quick
    # sources, on a private copy of their state, so no other story waits for them.
    international = None
    if AGENTS["international"]["enabled"]:
        international_state = international_snapshot(state)
        international_pool = ThreadPoolExecutor(max_workers=1)
        international = international_pool.submit(
            fetch_international_news, frozenset(seen_ids), state=international_state)
        international_pool.shutdown(wait=False)
    # Specialist agents first: when two agents share a source, the story keeps
    # the specialist identity because the queue retains the first copy of an ID.
    def collect_custom(agent):
        live_signals.set_agent(agent["key"])
        add_collected("agent_" + agent["key"], agent["key"], collect_configured_agent(
            agent, seen_ids, checks=state.setdefault("kurdish_page_checks", {})))

    custom = agent_config.custom_agents(AGENTS)
    for agent in custom:
        if agent["priority"] < LAST_PRIORITY:
            collect_custom(agent)
    if AGENTS["international"]["enabled"] and AGENTS["international"]["sources"]:
        live_signals.set_agent("international")
        add_collected("international_channels", "international",
                      collect_international_channels(AGENTS["international"], seen_ids))
    # Free direct sources run first; they do not need an Apify account.
    if AGENTS["government"]["enabled"]:
        add_collected("government_bridge", "government",
                      government_bridge.receive(seen_ids, state.get("pending_items", [])))
    if os.getenv("HEALTH_BRIDGE_ENABLED", "").lower() == "true" and AGENTS["health"]["enabled"]:
        add_collected("health_bridge", "health",
                      health_bridge.receive(seen_ids, state.get("pending_items", [])))
    else:
        collection_skips["health_bridge"] = "disabled"
        intake_diagnostics.record_collection([], "health_bridge", "health",
                                             collection_counts, source_counts)
    if AGENTS["finance"]["enabled"]:
        live_signals.set_agent("finance")
        add_collected("krg_finance", "finance", fetch_krg_finance(seen_ids))
    if AGENTS["finance"]["enabled"]:
        live_signals.set_agent("finance")
        add_collected("iraq_finance_telegram", "finance",
                      mark_iraq_finance(fetch_telegram_public_channel(IRAQ_CHANNEL, seen_ids)))
    if AGENTS["government"]["enabled"]:
        live_signals.set_agent("government")
        add_collected("direct_government", "government",
                      fetch_direct_government(seen_ids, state, fetch_telegram_public_channel))
    if AGENTS["news_collection"]["enabled"]:
        live_signals.set_agent("news_collection")
        add_collected("rss", "news_collection", fetch_rss_news(seen_ids))
    if AGENTS["kurdish"]["enabled"]:
        live_signals.set_agent("kurdish")
        add_collected("kurdish", "kurdish", fetch_kurdish_news(
            seen_ids, checks=state.setdefault("kurdish_page_checks", {})))
    if AGENTS["telegram"]["enabled"]:
        live_signals.set_agent("telegram")
        with ThreadPoolExecutor(max_workers=SOURCE_READERS) as pool:
            pages = list(pool.map(lambda ch: fetch_telegram_public_channel(ch, seen_ids), TELEGRAM_CHANNELS))
        for ch, rows in zip(TELEGRAM_CHANNELS, pages):
            add_collected("telegram_" + ch, "telegram", rows)

    run = PreparationRun(started)
    skips = dict(collection_skips, international="next_wave", facebook_apify="next_wave")
    pending = accept_collected(state, seen_ids, new_items, collection_counts, source_counts, skips)
    # A full queue must leave time for the international stories that follow.
    prepare_pending(state, seen_ids, pending, run, prepare_budget=150)
    if INDEPENDENT_DISTRIBUTION:
        # PNA and the dashboard take a story at once. Telegram needs seconds
        # between posts, so its lane runs once, at the end of the round.
        run_distribution(state, seen_ids, seconds=25,
                         max_per_destination={"telegram": 0, "pna": 25, "wordpress": 25})

    new_items = []
    run.retry_failed_translations()
    if international is not None:
        rows = international.result()
        state.update({key: international_state[key] for key in INTERNATIONAL_STATE_KEYS
                      if key in international_state})
        add_collected("international", "international", rows)
    # Large desks are read after the quick stories have been delivered.
    for agent in custom:
        if agent["priority"] >= LAST_PRIORITY:
            collect_custom(agent)
    media_last = state.get("last_apify_at")
    if AGENTS["facebook"]["enabled"]:
        live_signals.set_agent("facebook")
        add_collected("facebook_apify", "facebook",
                      fetch_facebook_via_apify(seen_ids, state))
    # Keep at most one paid Actor invocation in each workflow. Government is
    # independently due; media failures never trigger a second-account fallback.
    if not AGENTS["government"]["enabled"]:
        collection_skips["government_apify"] = "agent_disabled"
    elif state.get("last_apify_at") == media_last:
        def government_checkpoint():
            if PRIVATE_STORE is not None:
                PRIVATE_STORE.durable_checkpoint()
            else:
                save_publication_state(state)
        if PRIVATE_STORE is not None:
            live_signals.set_agent("government")
            add_collected("government_apify", "government",
                          fetch_government_news(seen_ids, state, government_checkpoint))
        elif government_flag("GOVERNMENT_AGENT_ENABLED"):
            collection_skips["government_apify"] = "encrypted_state_required"
            intake_diagnostics.record_collection([], "government_apify", "government",
                                                 collection_counts, source_counts)
            government_health(state, datetime.now(timezone.utc), "encrypted_state_required")
            save_publication_state(state)
        else:
            collection_skips["government_apify"] = "disabled"
            intake_diagnostics.record_collection([], "government_apify", "government",
                                                 collection_counts, source_counts)
    else:
        collection_skips["government_apify"] = "media_actor_used_this_run"
        intake_diagnostics.record_collection([], "government_apify", "government",
                                             collection_counts, source_counts)

    pending = accept_collected(state, seen_ids, new_items, collection_counts, source_counts, collection_skips)
    prepare_pending(state, seen_ids, pending, run)
    save_seen_ids(seen_ids)
    save_publication_state(state)
    if INDEPENDENT_DISTRIBUTION:
        run_distribution(state, seen_ids, seconds=final_delivery_seconds(time.monotonic() - started))
        print("PREPARATION_HELD " + json.dumps({**run.preparation, **TRANSLATE_ERRORS}, sort_keys=True))
        print(f"Completed run. Prepared {run.processed} articles for independent delivery.")
    else:
        print(f"Completed run. Processed {run.processed} articles.")


def accept_collected(state, seen_ids, new_items, collection_counts, source_counts, collection_skips):
    """Check relevance of newly collected stories and add the accepted ones to the queue."""
    pending_before = len(state.get("pending_items", []))
    collected_count = len(new_items)
    print("INTAKE_COLLECTION_COUNTS " + json.dumps({
        "collectors": collection_counts, "sources": source_counts,
        "skips": collection_skips, "total_candidates": collected_count,
        "pending_before": pending_before,
    }, ensure_ascii=False, sort_keys=True))
    dropped = prune_pending(state, seen_ids)
    if dropped:
        print(f"Dropped {dropped} stale or blocked articles from the queue.")
        save_seen_ids(seen_ids)
    # Relevance is evaluated uniformly for all newly collected items, before AI.
    accepted = []
    relevance_counts = {"outcomes": {}, "agents": {}, "sources": {}}
    for candidate in new_items:
        assessment = editorial.assess_relevance(candidate.get("title", ""), candidate.get("content", ""))
        candidate["relevance"] = assessment
        candidate["topics"] = assessment["topics"]
        tag_government(candidate)
        if finance_priority(candidate):
            candidate["topics"] = sorted(set(candidate["topics"]) | {"official-finance"})
            outcome = "accepted_finance_priority"
        elif candidate.get("government_official") is True and candidate.get("collector") in ("government","government_direct"):
            candidate["topics"] = sorted(set(candidate["topics"]) | {"official-government"})
            outcome = "accepted_government_official"
        elif candidate.get("health_inbox"):
            candidate["topics"] = ["health"]
            outcome = "accepted_health"
        elif agent_config.for_item(AGENTS, candidate)["relevance"] == "all":
            candidate["topics"] = sorted(set(candidate["topics"]) | {candidate["agent_key"]})
            outcome = "accepted_agent_policy"
        elif assessment["regional_match"]:
            outcome = "accepted_regional_match"
        elif editorial.local_desk_match(candidate):
            candidate["topics"] = ["local-desk"]
            outcome = "accepted_local_desk"
        elif world_key := editorial.world_event(candidate.get("title", "")):
            candidate["topics"] = ["world"]
            if world_event_is_new(state, world_key):
                outcome = "accepted_world_event"
            else:
                # Not looked at again: it would return as old news once the hour is over.
                outcome = "rejected_world_event_covered"
                seen_ids.add(candidate["id"])
        else:
            outcome = "rejected_no_regional_match"
            print("Collection relevance rejected: " + source_key(candidate))
            if str(candidate["id"]).startswith("kurdish:"):
                # Free the site's next read for a newer story.
                kurdish_sources.set_aside(state.setdefault("kurdish_page_checks", {}), candidate["id"], "rejected")
        intake_diagnostics.record_relevance(candidate, outcome, relevance_counts)
        live_relevance(candidate, outcome.startswith("accepted_"), outcome)
        if outcome.startswith("accepted_"):
            accepted.append(candidate)
    if relevance_counts["outcomes"].get("rejected_world_event_covered"):
        save_seen_ids(seen_ids)
    print(f"Collection relevance: {len(accepted)}/{len(new_items)} candidates accepted.")
    print("INTAKE_RELEVANCE_COUNTS " + json.dumps(relevance_counts, ensure_ascii=False, sort_keys=True))
    new_items = accepted
    pending = merge_pending(state, new_items, seen_ids)
    print("INTAKE_QUEUE_COUNTS " + json.dumps({
        "pending_before": pending_before, "collected": collected_count,
        "accepted": len(accepted), "pending_after_merge": len(pending),
        "pruned": dropped,
    }, sort_keys=True))
    for queued in pending:
        if "topics" not in queued:
            queued["topics"] = editorial.match_topics(queued.get("title", "") + "\n" + queued.get("content", ""))
    for queued in pending:
        if not queued.get("progress"):
            track_article(queued, state, "received")
            track_article(queued, state, "waiting_turn", "چاوەڕوانی نۆرەی سەرچاوە")
    save_publication_state(state)
    print(f"Found {len(new_items)} new items.")
    print(f"Pending queue: {len(pending)} articles.")
    return pending


class PreparationRun:
    """What the waves of one round share: time budget, attempts and held counts."""
    def __init__(self, started):
        self.started = started
        self.processed = 0
        self.gemini_attempted = False
        self.attempted = set()
        self.preparation = {}
        self.translation_failures = 0
        self.untranslated = set()
        self.translations = {}
        self.translated_ahead = set()
        self.last_seconds = {}  # time used by each agent that waits for the others

    def translate(self, text):
        return self.translations.get(text) or translate_to_sorani(text)

    def retry_failed_translations(self):
        """Let the next wave try again what the translation service did not answer."""
        self.attempted -= self.untranslated
        self.untranslated = set()
        self.translation_failures = 0


def upcoming_translations(pending, state, attempted, count):
    """The next stories in queue order that still need the translation service."""
    ahead, picked = {"source_turns": dict(state.get("source_turns", {}))}, []
    skipped = set(attempted)
    while len(picked) < count:
        item = choose_pending(pending, ahead, skipped)
        if item is None:
            break
        skipped.add(item["id"])
        turns = ahead["source_turns"]
        turns[source_key(item)] = max(turns.values(), default=0) + 1
        title, body = str(item.get("title") or "").strip(), str(item.get("content") or "").strip()
        if (not body or not (item.get("health_inbox") or has_complete_international_evidence(item))
                or not sorani_quality.delivery_issue(title or headline_from_body(body), body)
                or editorial.find_duplicate(editorial.fingerprint(item.get("title", "") + "\n" + item["content"], "raw"),
                                            state, "raw")):
            continue
        picked.append(item)
    return picked


def translate_ahead(run, items):
    """Translate several stories at once; what fails is tried again in the story's own turn."""
    texts = []
    for item in items:
        run.translated_ahead.add(item["id"])
        body = str(item.get("content") or "").strip()
        texts.extend(_translation_chunks(ground(body, item)))
        texts.append(ground(str(item.get("title") or "").strip() or headline_from_body(body), item))
    texts = [text for text in dict.fromkeys(texts) if text not in run.translations]
    def translate(text):
        # When the service stops answering, do not queue up behind its timeouts.
        return None if TRANSLATE_SERVICE_FAILED else translate_to_sorani(text)

    with ThreadPoolExecutor(max_workers=TRANSLATORS) as pool:
        for text, translated in zip(texts, pool.map(translate, texts)):
            if translated:
                run.translations[text] = translated
    # Only a failure in the story's own turn counts against the service.
    globals()["TRANSLATE_SERVICE_FAILED"] = False


def prepare_pending(state, seen_ids, pending, run, prepare_budget=240):
    """Prepare queued stories in Sorani and hand them to the delivery queue."""
    # Spread publications within a five-minute trigger window. Leave time for
    # telemetry and the state commit; never increase Gemini calls with backlog.
    started, attempted, preparation = run.started, run.attempted, run.preparation
    # Stories still waiting for their page are left for the next round.
    attempted |= full_stories.complete(sorted(pending, key=waits_last), skip=attempted)
    prepare_limit = 60 if INDEPENDENT_DISTRIBUTION else MAX_POSTS_PER_RUN
    timed = None
    while run.processed < prepare_limit and time.monotonic() - started < prepare_budget:
        if timed:
            run.last_seconds[timed[0]] = run.last_seconds.get(timed[0], 0) + time.monotonic() - timed[1]
            timed = None
        item = choose_pending(pending, state, attempted)
        if item is None:
            break
        if waits_last(item):
            # A long queue here would lengthen the round and delay the next urgent story.
            desk = item.get("agent_key")
            if run.last_seconds.get(desk, 0) >= LAST_SECONDS:
                attempted |= {row["id"] for row in pending if row.get("agent_key") == desk}
                continue
            timed = (desk, time.monotonic())
        # Only the separate delivery queues can keep an alert out of Telegram.
        misplaced_alert = headline_alerts.is_alert(item) and not INDEPENDENT_DISTRIBUTION
        if misplaced_alert or (not item.get("health_inbox") and not has_complete_international_evidence(item)):
            # Purge previously queued RSS/Google headline-only entries, including
            # old prepared drafts. Do not mark as seen: a later full article may
            # still become available from an authorized publisher source.
            print("International headline-only or short live update skipped: no full source evidence.")
            live_signals.emit("rejected", item, reason="no_full_source_text")
            pending.remove(item)
            save_publication_state(state)
            continue
        track_article(item, state, "selected", "نۆرەی ئەم سەرچاوەیە هاتووە")
        raw_fp = editorial.fingerprint(item.get("title", "") + "\n" + item["content"], "raw")
        dup = editorial.find_duplicate(raw_fp, state, "raw")
        if dup:
            print(f"Duplicate of an already published story ({dup.get('title', '')[:60]}); skipping.")
            track_article(item, state, "duplicate", "duplicate of " + dup.get("title", "")[:60])
            seen_ids.add(item["id"])
            pending.remove(item)
            save_seen_ids(seen_ids)
            save_publication_state(state)
            continue
        delivery = item.get("telegram_delivery") or {}
        resuming_long_story = isinstance(delivery, dict) and isinstance(delivery.get("sent"), int) and delivery.get("sent") > 0
        interval = (timedelta(0) if INDEPENDENT_DISTRIBUTION or AGGREGATOR_SYNC_ONLY or resuming_long_story
                    else min(adaptive_interval(len(pending)), timedelta(seconds=8)) if finance_priority(item)
                    else min(adaptive_interval(len(pending)), timedelta(seconds=3)))
        now = datetime.now(timezone.utc)
        last = state.get("last_published_at") or state.get("last_normal_at")
        if last and not INDEPENDENT_DISTRIBUTION:
            previous = datetime.fromisoformat(last)
            if previous.tzinfo is None:
                raise RuntimeError("Invalid last publication timestamp")
            wait_seconds = max(0, (previous + interval - now).total_seconds())
            if wait_seconds:
                item["progress"]["eligible_at"] = (previous + interval).isoformat()
                track_article(item, state, "waiting_slot", "چاوەڕوانی کاتی بڵاوکردنەوە؛ ئامادەکردنی دەق دوای نۆرە")
            # A five-minute interval is handled by the next scheduled run.
            if wait_seconds and (interval >= timedelta(minutes=5) or
                                 time.monotonic() - started + wait_seconds >= 240):
                print("Waiting for next publishing slot; queue saved.")
                break
            while wait_seconds > 0:
                time.sleep(min(wait_seconds, 30))
                wait_seconds = max(0, (previous + interval - datetime.now(timezone.utc)).total_seconds())

        attempted.add(item["id"])
        print(f"Processing item from {item['source']}...")
        now = datetime.now(timezone.utc)
        rewritten_text = item.get("prepared_text")
        method = item.get("prepared_method")
        if os.getenv("NEWS_TRANSLATION_ONLY", "true").lower() == "true":
            title = str(item.get("title") or "").strip()
            body = str(item.get("content") or "").strip()
            if not body:
                attempted.add(item['id'])
                continue
            title = title or headline_from_body(body)
            rewritten_text = {"title": title, "body": body}
            method = "source"
            if sorani_quality.delivery_issue(title, body):
                method = "original_pending_translation"
                if TRANSLATE_FALLBACK_ENABLED and run.translation_failures < MAX_TRANSLATION_FAILURES:
                    live_signals.emit("translating", item)
                    if item["id"] not in run.translated_ahead and time.monotonic() - started < 200:
                        translate_ahead(run, [item] + upcoming_translations(
                            pending, state, attempted | run.translated_ahead, TRANSLATE_AHEAD - 1))
                    parts = []
                    for chunk in _translation_chunks(ground(body, item)):
                        if time.monotonic() - started >= 200 and chunk not in run.translations:
                            parts.append(None)
                            break
                        part = run.translate(chunk)
                        parts.append(part)
                        if not part:
                            break
                    translated_title = run.translate(ground(title, item)) if all(parts) else None
                    if translated_title and parts and all(parts):
                        translated_body = "\n\n".join(parts)
                        if sorani_quality.delivery_issue(translated_title, translated_body, "translation"):
                            # A short or name-only headline can come back unchanged.
                            # Use the translated story's own words when those pass.
                            fallback = headline_from_body(translated_body)
                            if not sorani_quality.delivery_issue(fallback, translated_body, "translation"):
                                translated_title = fallback
                        rewritten_text = {"title": translated_title, "body": translated_body}
                        method = "translation"
                    if TRANSLATE_SERVICE_FAILED:
                        globals()["TRANSLATE_SERVICE_FAILED"] = False
                        run.translation_failures += 1
                        item["translation_failures"] = item.get("translation_failures", 0) + 1
                        preparation["translation_service_failed"] = preparation.get("translation_service_failed", 0) + 1
        else:
            if not rewritten_text and not run.gemini_attempted and gemini_slot_available(state, now):
                track_article(item, state, "waiting_gemini", "هەڵبژێردراوە بۆ داڕشتنەوە بە Gemini", "gemini")
                run.gemini_attempted = True
                state["last_gemini_at"] = now.isoformat()
                save_publication_state(state)
                try:
                    track_article(item, state, "processing_gemini", "داواکاری بۆ Gemini نێردراوە", "gemini")
                    rewritten_text = rewrite_with_gemini((item.get("title", "") + "\n" + item["content"]).strip())
                    if rewritten_text:
                        method = "gemini"
                except RuntimeError as exc:
                    if str(exc) != "GEMINI_QUOTA_EXCEEDED":
                        raise
                    state["quota_blocked_until"] = (datetime.now(timezone.utc) + QUOTA_BACKOFF).isoformat()
                    save_publication_state(state)
                    print("Gemini quota exhausted; using safe non-AI fallback.")
            if not rewritten_text:
                track_article(item, state, "processing_openrouter", "Gemini نەیتوانی دابڕێژێتەوە؛ هەوڵی OpenRouter", "openrouter")
                rewritten_text = rewrite_with_openrouter((item.get("title", "") + "\n" + item["content"]).strip())
                if rewritten_text:
                    method = "openrouter"
            if not rewritten_text:
                # Never post foreign-language source text unchanged.
                track_article(item, state, "formatting_source", "هەردوو AI شکستیان هێنا؛ پشکنینی کوردی", "source")
                rewritten_text = format_without_ai(item)
                if rewritten_text:
                    method = "source"
                else:
                    track_article(item, state, "translating", "وەرگێڕانی جێگرەوە بەبێ AI", "translation")
                    blocked = state.get("translate_blocked_until")
                    if blocked and datetime.now(timezone.utc) < datetime.fromisoformat(blocked):
                        rewritten_text = None
                    else:
                        rewritten_text = translate_without_gemini(item)
                        if TRANSLATE_SERVICE_FAILED:
                            globals()["TRANSLATE_SERVICE_FAILED"] = False
                            state["translate_blocked_until"] = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
                            print("Translation service unreachable; pausing it for 30 minutes.")
                    if rewritten_text:
                        method = "translation"
            if not rewritten_text:
                track_article(item, state, "blocked_content", "دەقێکی گونجاو ئامادە نەبوو؛ لە ڕەنی داهاتوودا هەوڵ دەدرێتەوە")
                print("No safe publishable text; keeping item pending.")
                continue
            # Recheck cached/prepared stories too: no code path may bypass Sorani QA.
            checked_text = validate_ai_news(
                rewritten_text,
                source_text=(item.get("title", "") + "\n" + item["content"]).strip()
            )
            if not checked_text:
                item.pop("prepared_text", None)
                item.pop("prepared_method", None)
                track_article(item, state, "blocked_content",
                              "پشکنینی زمانی کۆتایی هەواڵەکەی ڕاگرت؛ هەوڵی دووبارە دەدرێت")
                print("Publication blocked by final Sorani quality gate; keeping item pending.")
                continue
            rewritten_text = checked_text
        issue = sorani_quality.delivery_issue(rewritten_text.get("title"), rewritten_text.get("body"), method)
        if issue:
            track_article(item, state, "translation_pending", issue)
            reason = "held_" + re.sub(r"[^a-z]+", "_", issue.lower()).strip("_")
            preparation[reason] = preparation.get(reason, 0) + 1
            if method == "translation":
                # The same text fails the same check: let other stories use the budget first.
                item["translation_holds"] = item.get("translation_holds", 0) + 1
                item["progress"]["eligible_at"] = (
                    now + min(item["translation_holds"], 4) * TRANSLATION_HOLD).isoformat()
            elif method == "original_pending_translation":
                run.untranslated.add(item["id"])
            print("TRANSLATION_HELD", item["id"], issue)
            save_publication_state(state)
            continue
        is_alert = headline_alerts.is_alert(item)
        headline = rewritten_text["title"] if is_alert else ""
        final_fp = editorial.fingerprint(story_text(rewritten_text), "final")
        dup = (headline_alerts.find_duplicate(state, headline) if is_alert
               else editorial.find_duplicate(final_fp, state, "final"))
        if dup:
            print(f"Duplicate of an already published story ({dup.get('title', '')[:60]}); skipping.")
            track_article(item, state, "duplicate", "duplicate of " + dup.get("title", "")[:60])
            seen_ids.add(item["id"])
            pending.remove(item)
            save_seen_ids(seen_ids)
            save_publication_state(state)
            continue
        if is_alert:
            rewritten_text = headline_alerts.compose(item["source_name"], headline)
        item["prepared_text"] = rewritten_text
        item["prepared_method"] = method or "unknown"
        track_article(item, state, "ready", "دەق ئامادەی ناردنە")
        live_signals.emit("ready", item, title=rewritten_text.get("title"))
        if INDEPENDENT_DISTRIBUTION:
            route = agent_config.for_item(AGENTS, item)
            destinations = ("pna",) if AGGREGATOR_SYNC_ONLY else route["destinations"]
            if is_alert:
                destinations = headline_alerts.DESTINATIONS
            def commit_prepared():
                # Stage the prepared job, seen ID and fingerprints together.
                # The batch claim persists all of them before external delivery.
                item["progress"].update(stage="distribution_queued", updated_at=datetime.now(timezone.utc).isoformat(),
                                        reason="دەق ئامادە و لە ڕیزەکانی ناردندایە")
                recent = state.setdefault("recent_articles", [])
                recent.append({"id": item["id"], "title": rewritten_text["title"],
                               "source": publication_source(item), "progress": item["progress"]})
                del recent[:-RECENT_LIMIT]
                if is_alert:
                    headline_alerts.remember(state, headline)
                else:
                    editorial.remember(state, raw_fp, "raw", rewritten_text["title"])
                    editorial.remember(state, final_fp, "final", rewritten_text["title"])
                seen_ids.add(item["id"])
                pending.remove(item)
                turns = state.setdefault("source_turns", {})
                turns[source_key(item)] = max(turns.values(), default=0) + 1
                PRIVATE_STORE.checkpoint()
            if not distribution.enqueue(state, item, rewritten_text, destinations, commit_prepared,
                                        urgent=is_breaking(item), priority=route["priority"]):
                seen_ids.add(item["id"])
                pending.remove(item)
                PRIVATE_STORE.checkpoint()
            run.processed += 1
            print("Prepared article staged for independent destinations.")
            continue
        if AGGREGATOR_SYNC_ONLY or method == "original_pending_translation" or item.get("health_inbox"):
            track_article(item, state, "sending_to_aggregator", "ناردنی دەقی ئامادەکراو بۆ PayamNewsAggregator")
            success = True
        else:
            track_article(item, state, "sending", "ناردن بۆ تێلیگرام")
            success = send_to_telegram(rewritten_text, image_url=item.get("image"),
                                       video_url=item.get("video"), image_urls=item.get("images"),
                                       source_label=publication_credit(item),
                                       delivery_state=item,
                                       on_part_confirmed=lambda: save_publication_state(state))
        if not success:
            delay = schedule_delivery_retry(item, state)
            print(f"Telegram publication failed; item retained for retry in {delay}s. Continuing with other queued stories.")
            # This item remains durable and is excluded by choose_pending until
            # its backoff expires. A transient failure cannot starve the queue.
            continue
        if AGGREGATOR_SYNC_ONLY or method == "original_pending_translation" or item.get("health_inbox"):
            track_article(item, state, "aggregator_queued", "دەقی ئامادەکراو بۆ PayamNewsAggregator نێردرا")
        else:
            track_article(item, state, "published", "تێلیگرام بڵاوکردنەوەکەی پشتڕاست کردەوە")
        aggregator_item = dict(item)
        aggregator_item.update({
            "title": rewritten_text["title"],
            "content": rewritten_text["body"],
            "prepared_method": method or "unknown",
        })
        sync_pending_aggregator_news(state, [aggregator_item])
        if item.get("health_inbox") or item.get("government_inbox"):
            queued_for_pna = any(entry.get("id") == item["id"] for entry in state.get("aggregator_sync_pending", []))
            print("SPECIAL_INTAKE_PNA", item["id"], "queued" if queued_for_pna else "outbox_clear")
        dashboard_sync_result = None
        if not AGGREGATOR_SYNC_ONLY and method != "original_pending_translation" and not item.get("health_inbox"):
            try:
                dashboard_sync_result = send_news_to_dashboard(item, rewritten_text)
            except Exception as exc:
                # A WordPress sync failure must never undo a confirmed Telegram publication.
                print(f"WordPress news sync failed safely ({type(exc).__name__}); queueing retry.")
                dashboard_sync_result = False
        if dashboard_sync_result is False:
            # Durable outbox: WordPress may be offline while Telegram succeeds.
            sync_pending = state.setdefault("dashboard_sync_pending", [])
            sync_pending = [entry for entry in sync_pending if entry.get("id") != item["id"]]
            sync_pending.append({
                "id": item["id"],
                "item": item,
                "prepared_text": rewritten_text,
                "queued_at": datetime.now(timezone.utc).isoformat(),
            })
            state["dashboard_sync_pending"] = sync_pending[-100:]
            save_publication_state(state)
        recent = state.setdefault("recent_articles", [])
        recent.append({"id": item["id"], "title": rewritten_text.get("title", ""),
                       "source": publication_source(item), "progress": item["progress"]})
        del recent[:-RECENT_LIMIT]
        editorial.remember(state, raw_fp, "raw", rewritten_text.get("title", "") if isinstance(rewritten_text, dict) else "")
        editorial.remember(state, final_fp, "final", rewritten_text.get("title", "") if isinstance(rewritten_text, dict) else "")
        seen_ids.add(item["id"])
        pending.remove(item)
        if not AGGREGATOR_SYNC_ONLY and method != "original_pending_translation" and not item.get("health_inbox"):
            stamp = datetime.now(timezone.utc).isoformat()
            state["last_published_at"] = stamp
            state["last_normal_at"] = stamp
        turns = state.setdefault("source_turns", {})
        turns[source_key(item)] = max(turns.values(), default=0) + 1
        save_seen_ids(seen_ids)
        save_publication_state(state)
        run.processed += 1
        print("Prepared article synchronized to PayamNewsAggregator." if AGGREGATOR_SYNC_ONLY else "Successfully published!")


def independent_telegram_sender(job, checkpoint):
    article = job["article"]
    if sorani_quality.delivery_issue(job["prepared"].get("title"), job["prepared"].get("body"), article.get("prepared_method")):
        return "manual_review", "translation_pending", 0
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return "manual_review", "telegram_destination_not_configured", 0
    for key in ("telegram_last_status", "telegram_error_code", "telegram_retry_after", "telegram_block_reason"):
        article.pop(key, None)
    ok = send_to_telegram(job["prepared"], image_url=article.get("image"),
                          video_url=article.get("video"), image_urls=article.get("images"),
                          source_label=publication_credit(article), delivery_state=article,
                          on_part_confirmed=checkpoint, independent=True)
    if ok:
        return "delivered", "telegram_acknowledged", 0
    status = article.get("telegram_last_status")
    if status == "rate_limited":
        return "retry", "rate_limited", article.get("telegram_retry_after", 60)
    if status == "uncertain":
        return "uncertain", "telegram_response_unknown", 0
    return "manual_review", article.get("telegram_block_reason") or "telegram_rejected_or_invalid", 0


def run_distribution(state, seen_ids, seconds=60, max_per_destination=None):
    senders = {
        "pna": lambda job, checkpoint: send_distribution_json(
            "pna", job, PAYAM_AGGREGATOR_INGEST_URL, PAYAM_AGGREGATOR_INGEST_TOKEN,
            PAYAM_AGGREGATOR_ALLOW_LOCAL_HTTP),
    }
    if not AGGREGATOR_SYNC_ONLY:
        senders.update({
            "telegram": independent_telegram_sender,
            "wordpress": lambda job, checkpoint: send_distribution_json(
                "wordpress", job, DASHBOARD_NEWS_API_URL, DASHBOARD_NEWS_API_KEY),
        })
    limits = max_per_destination if max_per_destination is not None else {"telegram": 15, "pna": 25, "wordpress": 25}
    counts = distribution.drain_batch(state, senders, PRIVATE_STORE.durable_checkpoint,
                                max_per_destination=limits, seconds=seconds,
                                telegram_interval=telegram_delivery_interval)
    distribution.compact(state, PRIVATE_STORE.checkpoint, seen_ids)
    print("DISTRIBUTION_COUNTS", json.dumps(counts, sort_keys=True))
    print("DISTRIBUTION_PENDING", json.dumps(distribution.summaries(state), sort_keys=True))
    print("DISTRIBUTION_AGENT_DELIVERED", json.dumps(distribution.agent_delivery_totals(state), sort_keys=True))
    print("DISTRIBUTION_AGENT_PENDING", json.dumps(distribution.agent_pending_summaries(state), sort_keys=True))
    print("DISTRIBUTION_AGENT_FAILURES", json.dumps(distribution.agent_failure_summaries(state), sort_keys=True))


def main():
    global PRIVATE_STORE
    if not PUBLISH_ENABLED and not AGGREGATOR_SYNC_ONLY:
        print("Safe mode: publication disabled until explicitly enabled.")
        return
    if not INDEPENDENT_DISTRIBUTION:
        run_agent()
        return
    from json_state import GitJsonState
    key = os.getenv("NEWSAGENT_JSON_KEY", "")
    if not key:
        raise RuntimeError("Independent distribution requires an encrypted JSON key; refusing public state fallback")
    try:
        PRIVATE_STORE = GitJsonState(key, bootstrap=os.getenv("NEWSAGENT_JSON_BOOTSTRAP", "").lower() == "true")
    except Exception as exc:
        print("Private state initialization failed:", type(exc).__name__)
        raise RuntimeError("Encrypted JSON checkpoint unavailable; no publication attempted") from None
    live_signals.start("news", PRIVATE_STORE.state, AGENTS)
    completed = False
    try:
        run_agent()
        completed = True
        live_signals.finish(PRIVATE_STORE.state)
        # Review-only OCR runs after urgent delivery work; do not consume Gemini quota.
        if government_flag("GOVERNMENT_AGENT_ENABLED"):
            process_review_queue(PRIVATE_STORE.state, PRIVATE_STORE.durable_checkpoint)
        PRIVATE_STORE.release()
    finally:
        if not completed:
            live_signals.finish(failed=True)
        PRIVATE_STORE.close()
        PRIVATE_STORE = None


if __name__ == "__main__":
    main()
