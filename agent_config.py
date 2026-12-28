"""Agent registry: add, pause or route a news agent by editing agents.json only.

A malformed file or agent never stops the newsroom: the bad entry is skipped,
the established agents keep running, and AGENT_CONFIG_ERROR marks the run failed.
"""
import json
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

from distribution_engine import DESTINATIONS

CONFIG_FILE = Path(__file__).resolve().parent / "agents.json"
# Same contract as the PayamNewsAggregator agent registry.
KEY = re.compile(r"[a-z][a-z0-9_-]{0,39}")
SITE = re.compile(r"(?!www\.)[a-z0-9-]+(?:\.[a-z0-9-]+)+")
CHANNEL = re.compile(r"[A-Za-z][A-Za-z0-9_]{3,31}")
# These agents have their own collector code; agents.json controls their routing.
BUILTIN = ("government", "health", "finance", "news_collection", "international",
           "kurdish", "telegram", "facebook")
# Health news is for the PNA health group only, even if agents.json is unreadable.
BUILTIN_DEFAULTS = {"health": {"destinations": ["pna"], "priority": 2}}
RELEVANCE = ("regional", "all")
DEFAULT_PRIORITY = 1


class ConfigError(ValueError):
    pass


def _https_host(url):
    parsed = urlparse(url if isinstance(url, str) else "")
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ConfigError("source url must be a plain https address")
    return parsed.hostname.lower().removeprefix("www.")


def _source(raw):
    if not isinstance(raw, dict):
        raise ConfigError("source must be an object")
    kind = raw.get("type")
    if kind == "telegram":
        channel = str(raw.get("channel") or "").lstrip("@")
        if not CHANNEL.fullmatch(channel):
            raise ConfigError("invalid telegram channel")
        site = raw.get("site", "")
        if site and (not isinstance(site, str) or not SITE.fullmatch(site)):
            raise ConfigError("invalid channel site")
        return {"type": kind, "channel": channel, **({"site": site} if site else {})}
    if kind == "rss":
        _https_host(raw.get("url"))
        return {"type": kind, "url": raw["url"], "name": str(raw.get("name") or "")}
    if kind == "website":
        host = _https_host(raw.get("url"))
        try:
            re.compile(raw["pattern"])
        except (KeyError, TypeError, re.error):
            raise ConfigError("website needs a valid article path pattern") from None
        return {"type": kind, "url": raw["url"], "host": host, "pattern": raw["pattern"],
                "query": None, "name": str(raw.get("name") or host),
                "language": str(raw.get("language") or "ckb")}
    raise ConfigError("unknown source type")


def parse_agent(raw):
    if not isinstance(raw, dict):
        raise ConfigError("agent must be an object")
    key = raw.get("key")
    if not isinstance(key, str) or not KEY.fullmatch(key):
        raise ConfigError("invalid agent key")
    enabled = raw.get("enabled", True)
    destinations = raw.get("destinations", list(DESTINATIONS))
    relevance = raw.get("relevance", "regional")
    priority = raw.get("priority", DEFAULT_PRIORITY)
    sources = raw.get("sources", [])
    first = raw.get("first", [])
    if not isinstance(enabled, bool):
        raise ConfigError("enabled must be true or false")
    if (not isinstance(destinations, list) or not destinations
            or any(d not in DESTINATIONS for d in destinations)):
        raise ConfigError("invalid destinations")
    if relevance not in RELEVANCE:
        raise ConfigError("invalid relevance")
    if isinstance(priority, bool) or not isinstance(priority, int) or not 0 <= priority <= 9:
        raise ConfigError("priority must be 0-9")
    if not isinstance(sources, list):
        raise ConfigError("sources must be a list")
    if not isinstance(first, list) or not all(isinstance(w, str) and w.strip() for w in first):
        raise ConfigError("first must be a list of words")
    return {"key": key, "name": str(raw.get("name") or key), "enabled": enabled,
            "destinations": tuple(destinations), "relevance": relevance,
            "priority": priority, "first": tuple(first), "sources": [_source(s) for s in sources]}


def load(path=CONFIG_FILE):
    """Return (agents by key, error labels). Errors never contain file content."""
    agents, errors = {}, []
    try:
        rows = json.loads(Path(path).read_text(encoding="utf-8"))["agents"]
        if not isinstance(rows, list):
            raise TypeError
    except (OSError, ValueError, KeyError, TypeError):
        rows, errors = [], ["file_unreadable"]
    for index, raw in enumerate(rows):
        try:
            agent = parse_agent(raw)
            if agent["key"] in agents:
                raise ConfigError("duplicate agent key")
            agents[agent["key"]] = agent
        except ConfigError as exc:
            errors.append(f"agent_{index + 1}_" + re.sub(r"[^a-z0-9]+", "_", str(exc).lower()).strip("_"))
    for key in BUILTIN:
        agents.setdefault(key, parse_agent({"key": key, **BUILTIN_DEFAULTS.get(key, {})}))
    return agents, errors


def for_item(agents, item):
    """Routing for an article; an agent absent from the file uses safe defaults."""
    return agents.get(item.get("agent_key")) or parse_agent({"key": "news_collection"})


@lru_cache(maxsize=32)
def _word_pattern(words):
    return re.compile(r"(?<![A-Za-z])(?:" + "|".join(map(re.escape, words)) + r")(?![A-Za-z])", re.I)


def leads(agent, title):
    """Whether a headline names one of the words this agent wants prepared first."""
    return bool(agent["first"] and _word_pattern(agent["first"]).search(str(title or "")))


def custom_agents(agents):
    return [a for key, a in agents.items() if key not in BUILTIN and a["enabled"]]


def channels(agent):
    return [s["channel"] for s in agent["sources"] if s["type"] == "telegram"]


def article_sites(agents):
    """Channels whose posts link to the full article, with the publisher's site."""
    return {s["channel"]: s["site"] for a in agents.values() for s in a["sources"] if s.get("site")}


def feeds(agent):
    return [s["url"] for s in agent["sources"] if s["type"] == "rss"]


def feed_names(agent):
    """Publisher names for feeds whose own title does not say who publishes them."""
    return {s["url"]: s["name"] for s in agent["sources"] if s["type"] == "rss" and s["name"]}


def websites(agent):
    return [s for s in agent["sources"] if s["type"] == "website"]
