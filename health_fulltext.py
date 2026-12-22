"""Legally accessible full text only; anything else stays labelled abstract/summary/headline."""
import json
import re

from bs4 import BeautifulSoup

from health_discovery import EPMC, decode_json, xml_root
from health_net import FetchError
from international_article_text import full_story_text

MAX_CHARS = 60000
OPEN_LICENSE = re.compile(r"creativecommons\.org/(licenses/by/|publicdomain)|^cc[ -]?(by|0)$", re.I)
# Publishers whose pages are discovery-only for us.
DISCOVERY_ONLY = ("reuters.com", "apnews.com", "bbc.com", "bbc.co.uk")


def pmc_full_text(row, fetch):
    if not (row.get("pmcid") and re.fullmatch(r"PMC\d+", row["pmcid"])):
        return None
    body, _ = fetch.get(EPMC + row["pmcid"] + "/fullTextXML", api=True)
    root = xml_root(body)
    text_node = root.find(".//body")
    if text_node is None:
        return None
    parts = [" ".join("".join(n.itertext()).split()) for n in text_node.iter() if n.tag in ("title", "p")]
    text = "\n".join(p for p in parts if p)
    license_node = root.find(".//license")
    license_url = ""
    if license_node is not None:
        license_url = " ".join([*license_node.attrib.values(),
                                *[(n.text or "") for n in license_node.iter()
                                  if n.tag.endswith("license_ref")]])
    open_license = any(OPEN_LICENSE.search(x) for x in license_url.split())
    return (text, open_license) if len(text.split()) >= 300 else None


def enrich(row, fetch):
    row = dict(row, rights="unverified")
    if row.get("license") and OPEN_LICENSE.search(row["license"]):
        row["rights"] = "open_license"
    try:
        found = pmc_full_text(row, fetch)
        if found:
            text, is_open = found
            row.update(content=text[:MAX_CHARS], rights="open_license" if is_open else row["rights"],
                       content_level="full_text" if len(text) <= MAX_CHARS else "partial_text")
            return row
        host = re.sub(r"^https://([^/]+).*", r"\1", row["link"]).lower()
        if (row["discovery_method"] in ("rss", "sitemap", "html")
                and not any(host == d or host.endswith("." + d) for d in DISCOVERY_ONLY)):
            body, _ = fetch.get(row["link"])
            page = body.decode("utf-8", "replace")
            if not re.search(r'"isAccessibleForFree"\s*:\s*"?false', page, re.I):
                text = full_story_text(page)
                if text:
                    # Heuristic extraction: editors must confirm completeness at the source.
                    row.update(content=text, content_level="page_text")
                elif not row.get("content"):
                    meta = BeautifulSoup(page, "html.parser").select_one('meta[name="description"]')
                    if meta and meta.get("content"):
                        row.update(content=" ".join(meta["content"].split()), content_level="summary")
    except (FetchError, ValueError, LookupError, TypeError, AttributeError) as exc:
        row["enrich_error"] = str(exc)[:100]
    row["abstract_only"] = row.get("content_level") == "abstract"
    return row


def retraction_status(row, fetch):
    """True = retracted, False = no retraction recorded, None = could not check."""
    if row.get("retracted"):
        return True
    checked, failed = False, False
    try:
        if row.get("doi"):
            body, _ = fetch.get("https://api.crossref.org/works/" + row["doi"], api=True)
            message = decode_json(body)["message"]
            if any("retract" in str(u.get("type", "")).lower() for u in message.get("updated-by", [])):
                return True
            checked = True
    except (FetchError, KeyError, TypeError, AttributeError):
        failed = True
    try:
        if row.get("pmid"):
            body, _ = fetch.get("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi",
                                {"db": "pubmed", "id": row["pmid"], "retmode": "xml"}, api=True)
            root = xml_root(body)
            if root.find(".//PubmedArticle") is None:
                raise FetchError("record_missing")
            if any(n.text == "Retracted Publication" for n in root.findall(".//PublicationType")):
                return True
            checked = True
    except FetchError:
        failed = True
    if checked:
        return False
    # Web news has no scholarly identifier to check.
    return None if failed or row.get("doi") or row.get("pmid") else False
