"""Opt-in, read-only entitlement pilot for international newsroom feeds.

This is deliberately separate from the public publication state and delivery
pipeline. It prints counts only; it never buys, downloads AP renditions,
publishes, saves source text, or automatically enables any subscription.
"""
import calendar
import os
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import feedparser
import requests
from bs4 import BeautifulSoup
import editorial

MAX_BYTES = 2_000_000
MAX_ENTRIES = 30
TIMEOUT = (5, 25)
PROVIDERS = {
    "REUTERS": "Reuters",
    "AFP": "AFP",
    "BBC": "BBC",
    "CNN": "CNN",
    "AP": "Associated Press",
}
AP_ENDPOINT = "https://api.ap.org/media/v/content/feed"


def safe_https(url, host):
    try:
        parsed = urlparse(url)
        return (parsed.scheme == "https" and parsed.hostname == host
                and not parsed.username and not parsed.password
                and parsed.port in (None, 443))
    except ValueError:
        return False


def fetch_bytes(url, host, headers=None, params=None):
    if not safe_https(url, host):
        raise ValueError("unapproved HTTPS destination")
    # Auth headers and secret URLs must never follow arbitrary redirects.
    with requests.get(url, headers=headers or {}, params=params, timeout=TIMEOUT,
                      allow_redirects=False, stream=True) as res:
        if res.status_code != 200:
            return None, res.status_code
        raw = bytearray()
        for block in res.iter_content(32768):
            raw.extend(block)
            if len(raw) > MAX_BYTES:
                return None, "oversize"
        return bytes(raw), 200


def fresh(stamp, now):
    return bool(stamp and stamp.tzinfo and
                timedelta(minutes=-10) <= now - stamp <= timedelta(hours=48))


def ap_included_story(item):
    """AP documents 'priced' and 'pricetag'; never acknowledge any charge.

    Only return a validated NITF rendition URL as a candidate. The pilot does
    not download it. The signed URL must not be logged or persisted.
    """
    if item.get("type") != "text":
        return None
    rendition = (item.get("renditions") or {}).get("nitf") or {}
    if rendition.get("priced") not in (None, False, "false", "False"):
        return None
    if rendition.get("pricetag") not in (None, "", "Unlimited", "LimitedDuration"):
        return None
    url = rendition.get("href") or ""
    if not safe_https(url, "api.ap.org"):
        return None
    parsed = urlparse(url)
    if not re.fullmatch(r"/media/v(?:\d+(?:\.\d+)?)?/content/[a-zA-Z0-9_-]+/download", parsed.path):
        return None
    if any(k.lower() == "pricetag" for k in parse_qs(parsed.query)):
        return None
    return url


def assess_ap_response(payload, now=None):
    """Count eligible text metadata only, not acquired article bodies."""
    now = now or datetime.now(timezone.utc)
    out = {"items": 0, "regional": 0, "included_text_candidates": 0, "full_text": 0}
    for wrapper in (payload.get("data") or {}).get("items", [])[:MAX_ENTRIES]:
        item = wrapper.get("item") or {}
        out["items"] += 1
        raw_date = item.get("firstcreated") or item.get("versioncreated") or ""
        try:
            stamp = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
        except (ValueError, TypeError, AttributeError):
            continue
        if not fresh(stamp, now):
            continue
        title = str(item.get("headline") or "")
        if not editorial.assess_relevance(title, str(item.get("description_text") or ""))["regional_match"]:
            continue
        out["regional"] += 1
        if ap_included_story(item):
            out["included_text_candidates"] += 1
    return out


def check_ap():
    import json
    key = os.getenv("AP_MEDIA_API_KEY", "").strip()
    product = os.getenv("AP_MEDIA_PRODUCT_ID", "").strip()
    if os.getenv("AP_MEDIA_AUTHORIZED", "").lower() != "true" or not key or not product.isdigit():
        return {"status": "not_configured"}
    raw, status = fetch_bytes(AP_ENDPOINT, "api.ap.org",
                              headers={"x-api-key": key, "Accept": "application/json"},
                              params={"q": "productid:" + product, "in_my_plan": "true",
                                      "pricing": "true", "page_size": MAX_ENTRIES})
    if raw is None:
        return {"status": str(status)}
    return {"status": "ok", **assess_ap_response(json.loads(raw))}


def assess_rss(raw, now=None):
    """Accept actual full content only; summary/description is not full text."""
    now = now or datetime.now(timezone.utc)
    stats = {"items": 0, "regional": 0, "full_text": 0}
    for entry in feedparser.parse(raw).entries[:MAX_ENTRIES]:
        stats["items"] += 1
        date = entry.get("published_parsed")
        try:
            stamp = datetime.fromtimestamp(calendar.timegm(date), timezone.utc) if date else None
        except (TypeError, ValueError, OverflowError):
            continue
        if not fresh(stamp, now):
            continue
        title = BeautifulSoup(str(entry.get("title", "")), "html.parser").get_text(" ", strip=True)
        body = BeautifulSoup("\n".join(str(c.get("value", "")) for c in entry.get("content", [])),
                             "html.parser")
        for bad in body.select("script, style, nav, aside, footer, .advertisement, .related"):
            bad.decompose()
        text = body.get_text("\n", strip=True)
        if not editorial.assess_relevance(title, text or str(entry.get("summary", "")))["regional_match"]:
            continue
        stats["regional"] += 1
        if len(title) >= 12 and 680 <= len(text) <= 50_000 and len(text.split()) >= 125:
            stats["full_text"] += 1
    return stats


def check_rss(provider):
    # Set URL/host from the provider's own onboarding instructions, not a
    # guessed endpoint. Explicit authorization is mandatory.
    prefix = provider + "_LICENSED_FEED_"
    if os.getenv(prefix + "AUTHORIZED", "").lower() != "true":
        return {"status": "not_configured"}
    url = os.getenv(prefix + "URL", "").strip()
    host = os.getenv(prefix + "HOST", "").strip().lower()
    if not host or not safe_https(url, host):
        return {"status": "invalid_configuration"}
    token = os.getenv(prefix + "BEARER", "").strip()
    headers = {"Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml",
               "User-Agent": "NewsAgent/1.0 (authorized newsroom feed validation)"}
    if token:
        headers["Authorization"] = "Bearer " + token
    raw, status = fetch_bytes(url, host, headers=headers)
    if raw is None:
        return {"status": str(status)}
    return {"status": "ok", **assess_rss(raw)}


def main():
    # Do not log exceptions themselves: they may contain private feed URLs.
    for key, name in PROVIDERS.items():
        try:
            stats = check_rss(key)
        except Exception as exc:
            stats = {"status": type(exc).__name__}
        print("LICENSED_FEED_RESULT", name, stats)
    try:
        stats = check_ap()
    except Exception as exc:
        stats = {"status": type(exc).__name__}
    print("AP_METADATA_RESULT", stats)


if __name__ == "__main__":
    main()
