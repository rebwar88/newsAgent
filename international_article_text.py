"""Bounded article evidence enrichment, only for publishers explicitly approved.

No paywall bypass, login, headless browser, proxy or Google cache. The retrieved
source text is evidence for creating an original attributed Sorani report, not a
license to republish verbatim copyrighted reporting.
"""
import json
import os
import re
from functools import lru_cache
from urllib.parse import urlparse, urljoin
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

# Public robots and article URLs have been checked in read-only smoke tests.
# Content is evidence for original factual reports, never verbatim syndication.
# AFP, Bloomberg and FT are discovery-only pending licensed content access.
DEFAULT_APPROVED_DOMAINS = (
    "middleeasteye.net", "aljazeera.com", "france24.com", "dw.com",
    "al-monitor.com", "iranintl.com",
)
MAX_HTML_BYTES = 1_600_000
MAX_SOURCE_CHARS = 17000
MIN_REPORT_WORDS = 125
MIN_REPORT_PARAGRAPHS = 3
MIN_REPORT_CHARS = 680
HEADERS = {
    "User-Agent": "NewsAgent/1.0 (+public editorial source reading; no bulk archiving)",
    "Accept": "text/html,application/xhtml+xml",
}
PUBLISHER_CONTENT_SELECTORS = {
    "aljazeera.com": (".wysiwyg.wysiwyg--all-content",),
    "france24.com": (".t-content__body",),
    "iranintl.com": ("div.blocks",),
    "middleeasteye.net": (".field--name-body", ".article-body"),
    "dw.com": ("[data-testid='rich-text']", ".rich-text"),
    "al-monitor.com": (".article-body", ".field--name-body"),
}
CONTENT_SELECTORS = (
    "article .article-body",
    "article .article__body",
    "article .field--name-body",
    "article .field--name-field-body",
    "article .wysiwyg",
    "article .rich-text",
    "article",
)
BLOCKED_DOMAINS = {
    "nytimes.com", "washingtonpost.com", "bbc.com", "bbc.co.uk",
    "reuters.com", "apnews.com", "cnn.com",
}


def _allowed_hostname(url, approved):
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443):
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    if any(host == blocked or host.endswith("." + blocked) for blocked in BLOCKED_DOMAINS):
        return False
    return any(host == domain or host.endswith("." + domain) for domain in approved)


@lru_cache(maxsize=32)
def _robots_allowed(host, path):
    """Fail closed when robots policy is unavailable or disallows a URL."""
    try:
        response = requests.get(f"https://{host}/robots.txt", headers=HEADERS,
                                timeout=(4, 9), allow_redirects=False)
        if response.status_code == 404:
            return True
        if response.status_code != 200 or len(response.content) > 500_000:
            return False
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        return parser.can_fetch(HEADERS["User-Agent"], f"https://{host}{path}")
    except requests.RequestException:
        return False


def _substantive(parts, structured=False):
    text = "\n\n".join(parts).strip()
    return (MIN_REPORT_CHARS <= len(text) <= MAX_SOURCE_CHARS and
            len(text.split()) >= MIN_REPORT_WORDS and
            (structured or len(parts) >= MIN_REPORT_PARAGRAPHS))


def _article_records(value):
    if isinstance(value, dict):
        kinds = value.get("@type", [])
        kinds = [kinds] if isinstance(kinds, str) else kinds
        if isinstance(kinds, list) and any(k in ("NewsArticle", "Article", "ReportageNewsArticle") for k in kinds):
            yield value
        for child in value.get("@graph", []):
            yield from _article_records(child)
    elif isinstance(value, list):
        for child in value:
            yield from _article_records(child)


def _paragraphs_from_html(raw_html, site_host=""):
    soup = BeautifulSoup(raw_html, "html.parser")
    for node in soup.select("script[type='application/ld+json']"):
        try:
            parsed = json.loads(node.string or node.get_text())
            for record in _article_records(parsed):
                # An explicitly non-free article is not eligible.
                if record.get("isAccessibleForFree") in (False, "false", "False"):
                    return []
                body = record.get("articleBody")
                if isinstance(body, str):
                    parts = [part.strip() for part in re.split(r"\n+", body) if part.strip()]
                    if _substantive(parts, structured=True):
                        return parts
        except (ValueError, TypeError):
            continue
    site_selectors = next((selectors for domain, selectors in PUBLISHER_CONTENT_SELECTORS.items()
                           if site_host == domain or site_host.endswith("." + domain)), ())
    for selector in site_selectors + CONTENT_SELECTORS:
        for node in soup.select(selector)[:3]:
            root = BeautifulSoup(str(node), "html.parser")
            for bad in root.select(
                "script, style, nav, header, footer, aside, figure, figcaption, "
                ".related, .share, .social, .newsletter, .advertisement, .ad-container, "
                ".byline, .author, .date, .tags"
            ):
                bad.decompose()
            parts = []
            for p in root.select("p"):
                text = " ".join(p.get_text(" ", strip=True).split())
                if len(text) >= 35 and text not in parts:
                    parts.append(text)
            # Don't let an incomplete first selector mask a valid article body.
            if _substantive(parts):
                return parts
    return []


def full_story_text(html, site_host=""):
    """Return substantive accessible evidence; never truncate or pass snippets."""
    paragraphs = _paragraphs_from_html(html, site_host=site_host)
    if not paragraphs:
        return None
    return "\n\n".join(paragraphs).strip()


def can_read_full_article(item, approved_domains=DEFAULT_APPROVED_DOMAINS):
    """Preflight: only configured direct HTTPS publisher URLs are eligible."""
    return bool(isinstance(item, dict) and item.get("international_source") and
                _allowed_hostname(str(item.get("link") or ""), approved_domains))


def enrich_international_item(item, approved_domains=DEFAULT_APPROVED_DOMAINS):
    """Read one publicly accessible, permitted publisher article before rewriting.

    Returns None if only a brief/Google headline is available. No publication
    is possible without verified substantive source evidence.
    """
    if not isinstance(item, dict) or not item.get("international_source"):
        return None
    url = str(item.get("link") or "")
    if not _allowed_hostname(url, approved_domains):
        return None
    initial_host = urlparse(url).hostname.lower()
    text = None
    for _ in range(4):
        if not _allowed_hostname(url, approved_domains):
            return None
        parsed = urlparse(url)
        host = parsed.hostname.lower()
        # A publisher may canonicalize between www and bare host, but never
        # redirect to a different publisher or a third-party URL.
        if host.removeprefix("www.") != initial_host.removeprefix("www."):
            return None
        path = parsed.path or "/"
        if not _robots_allowed(host, path + (("?" + parsed.query) if parsed.query else "")):
            print("International source page skipped: robots access not permitted or not verifiable.")
            return None
        try:
            with requests.get(url, headers=HEADERS, timeout=(5, 12),
                              allow_redirects=False, stream=True) as res:
                if res.status_code in (301, 302, 303, 307, 308):
                    location = res.headers.get("Location")
                    if not location:
                        return None
                    url = urljoin(url, location)
                    continue
                if res.status_code != 200:
                    print(f"International source page returned HTTP {res.status_code}; not republishing excerpt.")
                    return None
                if "text/html" not in res.headers.get("Content-Type", "").lower():
                    return None
                raw = bytearray()
                for chunk in res.iter_content(65536):
                    raw.extend(chunk)
                    if len(raw) > MAX_HTML_BYTES:
                        return None
                text = full_story_text(bytes(raw).decode(res.encoding or "utf-8", errors="replace"),
                                       site_host=host)
                break
        except requests.RequestException as exc:
            print(f"International full article unavailable ({type(exc).__name__}).")
            return None
    if not text:
        print("International source is a short update or a partial page; full-story publishing skipped.")
        return None
    enriched = dict(item)
    enriched["content"] = text
    enriched["international_full_evidence"] = True
    enriched["source_word_count"] = len(text.split())
    return enriched


def has_complete_international_evidence(item):
    """Prevent old short-feed pending items from being mistaken for full news."""
    # A headline alert says itself that it is only the headline.
    return bool(not item.get("international_source") or item.get("headline_alert") or (
        item.get("international_full_evidence") and
        len(str(item.get("content") or "").split()) >= MIN_REPORT_WORDS and
        len(str(item.get("content") or "")) >= MIN_REPORT_CHARS
    ))
