"""Initial health collector. No publishing or production state mutation."""
import argparse
import hashlib
import json
import logging
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import urlparse
import requests
import feedparser
from health_editorial import annotate

LOG = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent

def candidate(source, title, link, content, published=None, doi=None):
    if not title or urlparse(link).scheme not in ("https", "http"):
        return None
    key = ("doi:" + doi.lower().strip()) if doi else link
    return annotate(dict(id=hashlib.sha256(key.encode()).hexdigest(),
        title=title, link=link, content=content or "", source=source["url"],
        source_group=source["group"], source_published_at=published,
        fetched_at=datetime.now(timezone.utc).isoformat(), doi=doi,
        abstract_only=True))

def rss(source, session):
    for url in source.get("feed_urls", []):
        response = session.get(url, timeout=20)
        response.raise_for_status()
        feed = feedparser.parse(response.content)
        for entry in feed.entries[:30]:
            row = candidate(source, entry.get("title"), entry.get("link", ""),
                            entry.get("summary", ""), entry.get("published"))
            if row:
                yield row

def europe_pmc(source, session):
    response = session.get("https://www.ebi.ac.uk/europepmc/webservices/rest/search",
        params={"query":source["query"], "format":"json", "resultType":"core",
                "sort":"FIRST_PDATE_D desc", "pageSize":25}, timeout=20)
    response.raise_for_status()
    for item in response.json().get("resultList", {}).get("result", []):
        identifier = item.get("id")
        if not identifier:
            continue
        doi = item.get("doi")
        link = "https://europepmc.org/article/" + item.get("source", "MED") + "/" + identifier
        row = candidate(source, item.get("title"), link, item.get("abstractText"),
                        item.get("firstPublicationDate"), doi)
        if row:
            row["health_preprint"] = item.get("source") == "PPR"
            yield row

def collect(config, session):
    seen = set()
    for source in config["sources"]:
        if not source.get("enabled"):
            continue
        try:
            adapter = source.get("adapter")
            if adapter == "rss":
                rows = rss(source, session)
            elif adapter == "europe_pmc":
                rows = europe_pmc(source, session)
            else:
                LOG.warning("Unsupported adapter: %s", source["url"])
                continue
            for row in rows:
                if row["id"] not in seen:
                    seen.add(row["id"])
                    yield row
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            LOG.warning("Source failed: %s (%s)", source["url"], type(exc).__name__)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=ROOT / "health_sources.json")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8"))
    with requests.Session() as session:
        session.headers["User-Agent"] = "NewsAgent-Health/0.1"
        rows = list(collect(config, session))
    temp = args.output.with_suffix(args.output.suffix + ".tmp")
    temp.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(args.output)
    print("Health review candidates:", len(rows))

if __name__ == "__main__":
    main()
