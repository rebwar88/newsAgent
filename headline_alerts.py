"""Attributed one-sentence alerts for publishers whose article text we may not read.

Reuters, CNN and the BBC refuse automated readers or licence their text, so only
the public headline is used: translated, credited to the publisher, with the
time and link. Alerts go to PNA only, where a journalist opens the link.
"""
from datetime import timedelta

import editorial

# English names as in international_sources.SOURCES. BBC Persian is left out:
# its official Telegram channel already brings the news itself. AFP is too: its
# public site holds fact checks, not its news reports.
PUBLISHERS = {
    "Reuters": "ڕۆیتەرز",
    "CNN": "CNN",
    "BBC Arabic": "BBC عەرەبی",
    "BBC English": "BBC",
}
MAX_AGE = timedelta(hours=3)  # an alert is only useful while the news is new
DESTINATIONS = ("pna",)


def is_alert(item):
    return bool(isinstance(item, dict) and item.get("international_source") and item.get("headline_alert"))


def compose(publisher, headline):
    """The alert a journalist sees; it claims nothing beyond the publisher's headline."""
    name = PUBLISHERS.get(publisher, publisher)
    return {"title": f"{name}: {headline}",
            "body": f"{name} بڵاوی کردووەتەوە: {headline}\n\n"
                    "ئەمە تەنها ناونیشانی هەواڵەکەیە؛ دەقی تەواو لە لینکی سەرچاوەکەدایە."}


def find_duplicate(state, headline):
    """An earlier alert, or a story that already arrived in full, with the same news."""
    fingerprint = editorial.fingerprint(headline, "final")
    return (editorial.find_duplicate(fingerprint, state.get("headline_alerts", {}), "final")
            or editorial.find_duplicate(fingerprint, state, "final"))


def remember(state, headline):
    """Kept apart from the stories, so that an alert never blocks the full story."""
    editorial.remember(state.setdefault("headline_alerts", {}),
                       editorial.fingerprint(headline, "final"), "final", headline)
