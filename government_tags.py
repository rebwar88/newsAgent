"""Stable source labels for the standalone government inbox and its alerts."""
from functools import lru_cache
from urllib.parse import urlparse

from government_agent import DIRECT_CHANNELS, load_builtin_sources, page_key

TOPIC = "official-government"
LABEL = "ڕاگەیەندراوی_حکومی"
REGIONS = {"KRG": "حکومەتی_هەرێم", "Iraq": "حکومەتی_عێراق"}
FEDERAL = {channel.lower() for channel, _ in DIRECT_CHANNELS} | {"mofiraq"}


@lru_cache(maxsize=1)
def pages():
    return {page_key(row["url"]): row.get("jurisdiction")
            for row in load_builtin_sources()}


def region(item):
    page = item.get("source_page")
    if page:
        return pages().get(page_key(page))
    link = urlparse(item.get("link") or "")
    if link.hostname == "gov.krd" and link.path.startswith("/mofe/"):
        return "KRG"
    if link.hostname == "t.me" and link.path.strip("/").split("/")[0].lower() in FEDERAL:
        return "Iraq"
    return None


def tag(item):
    if item.get("government_official") is not True:
        return []
    area = region(item)
    labels = [LABEL]
    if area in REGIONS:
        item["government_region"] = area
        labels.append(REGIONS[area])
    for field, additions in (("topics", [TOPIC]), ("tags", labels)):
        prior = item.get(field) or []
        if isinstance(prior, str):
            prior = [prior]
        item[field] = list(dict.fromkeys([*prior, *additions]))
    return labels


def classify(state):
    counts = {"KRG":0, "Iraq":0, "other":0}
    rows = [*state.get("pending_items", []),
            *state.get("government_review_queue", {}).values(),
            *state.get("government_overlap", {}).values()]
    for row in rows:
        if tag(row):
            counts[row.get("government_region") if row.get("government_region") in REGIONS else "other"] += 1
    return counts


def filtered(state, selected):
    rows = state.get("government_review_queue", {})
    if selected in ("", "all"):
        return state
    if selected not in REGIONS:
        raise ValueError("Unknown government region")
    return {"government_review_queue": {k:v for k,v in rows.items()
            if v.get("government_region") == selected}}
