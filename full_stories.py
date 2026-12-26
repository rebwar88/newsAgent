"""Read the publisher's own page when a feed or channel carries only the opening of a story.

Only public pages of the publisher that supplied the link are read, robots.txt is
respected at every step, and a page that cannot be read never loses the story.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from kurdish_sources import _article_text, _host_matches, _read_html

# Below this a feed entry is a lead, not a report (the same limit the
# international desk uses for a substantive article).
FULL_STORY_CHARS = 680
MAX_PAGES_PER_WAVE = 16
PAGE_READERS = 8
# A page that does not answer is asked again for this long; after that the
# short text is sent, because short news is better than none.
WAIT_FOR_PAGE = timedelta(minutes=20)


def publisher_host(url):
    return (urlparse(str(url or "")).hostname or "").lower().removeprefix("www.")


def article_link(node, site):
    """The first link in a channel post that leads to an article on the channel's own site."""
    for anchor in node.select("a[href]") if site else ():
        href = str(anchor["href"])
        if _host_matches(href, site) and urlparse(href).path.strip("/"):
            return href
    return ""


def read_article(url):
    host = publisher_host(url)
    soup = _read_html(url, host) if host else None
    found = _article_text(soup, strict=True, host=host) if soup else None
    return found[1] if found else ""


def _expired(item, now):
    try:
        return now - datetime.fromisoformat(item["fetched_at"]) >= WAIT_FOR_PAGE
    except (KeyError, TypeError, ValueError):
        return True


def complete(pending, skip=(), now=None):
    """Replace leads in the queue with the full story; return the IDs that must wait."""
    now = now or datetime.now(timezone.utc)
    short = [item for item in pending if item.get("full_story_url") and item["id"] not in skip]
    batch, later = short[:MAX_PAGES_PER_WAVE], short[MAX_PAGES_PER_WAVE:]

    def read(item):
        try:
            return read_article(item["full_story_url"])
        except Exception as exc:
            print(f"Full story {publisher_host(item['full_story_url'])}: {type(exc).__name__}.")
            return ""

    with ThreadPoolExecutor(max_workers=PAGE_READERS) as pool:
        texts = list(pool.map(read, batch))
    waiting, full, sent_short = {item["id"] for item in later}, 0, 0
    for item, text in zip(batch, texts):
        if len(text) > len(item["content"]):
            item["content"] = text
            full += 1
        # A channel post is a story of its own; only a feed lead waits for its page.
        elif item.get("source_type") != "telegram" and not _expired(item, now):
            waiting.add(item["id"])
            continue
        else:
            sent_short += 1
        item.pop("full_story_url")
    if short:
        print(f"FULL_STORIES full={full} short={sent_short} waiting={len(waiting)}")
    return waiting
