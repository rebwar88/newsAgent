"""Discovery adapters with ordered fallback. Every adapter returns plain candidate dicts."""
import html
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlparse

import feedparser
from bs4 import BeautifulSoup

from health_net import FetchError

LIMIT = 15
MAX_AGE_DAYS = 14
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/"


def is_event_page(link):
    """Meetings, classes and calendars are published beside news but are not news."""
    segments = urlparse(link).path.lower().split("/")
    return any(part in ("event", "events", "calendar") for part in segments)


# Standing pages of a site. A sitemap re-dates them, so they look published today.
SITE_PAGE = re.compile(
    r"(privacy|cookies?|terms|legal|copyright|disclaimer|accessibility|imprint|community|republishing|editorial)"
    r"(-(and|of|the|policy|policies|notice|statement|terms|conditions|use|service|privacy|cookies?|legal"
    r"|copyright|disclaimer|accessibility|standards|guidelines|media|republishing))*"
    r"|(contact|about)(-us)?|sobre-nosotros|resources-for-media|newsletters?|subscribe|careers|jobs"
    r"|donate|giving|site-?map|log-?in|sign-?(in|up)|faqs?|our-(team|people|charter)|who-we-are")
ABOUT_SECTION = re.compile(r"about(-us)?|sobre-nosotros|who-we-are|careers|jobs|legal")
NEWS_SECTION = re.compile(r"news|newsroom|press|press-releases?|media-releases?|stories|articles?|blog|\d{4}")


def is_site_page(link):
    """Terms, privacy, contact and "about us" pages are not news. A story filed
    under such a section ("/about-us/news/...") still is."""
    segments = [re.sub(r"\.(html?|aspx?|php)$", "", part)
                for part in urlparse(link).path.lower().split("/") if part]
    if not segments:
        return True
    if SITE_PAGE.fullmatch(segments[-1]):
        return True
    return (any(ABOUT_SECTION.fullmatch(part) for part in segments[:-1])
            and not any(NEWS_SECTION.fullmatch(part) for part in segments))


def in_news_section(link):
    segments = [part for part in urlparse(link).path.lower().split("/") if part]
    return any(NEWS_SECTION.fullmatch(part) for part in segments[:-1])


def clean(value):
    text = BeautifulSoup(html.unescape(str(value or "")), "html.parser").get_text(" ")
    return " ".join(text.split())


def parse_date(value):
    value = str(value or "").strip()
    for parse in (lambda v: datetime.fromisoformat(v.replace("Z", "+00:00")), parsedate_to_datetime):
        try:
            parsed = parse(value)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except (ValueError, TypeError, IndexError, OverflowError):
            continue
    return None


def fresh(value, now=None):
    parsed = parse_date(value)
    return parsed is None or (now or datetime.now(timezone.utc)) - parsed <= timedelta(days=MAX_AGE_DAYS)


def item(source, method, title, link, content="", published=None, level="summary", **extra):
    title, link = clean(title), str(link or "").strip()
    if len(title) < 12 or urlparse(link).scheme != "https" or is_event_page(link) or is_site_page(link) or not fresh(published):
        return None
    row = dict(title=title[:500], link=link, content=clean(content)[:60000],
               content_level=level if content else "headline", source=source["url"],
               source_name=source.get("name") or urlparse(source["url"]).hostname,
               source_group=source["group"], source_published_at=published,
               discovery_method=method, doi=None, pmid=None, pmcid=None,
               preprint=False, retracted=False)
    row.update(extra)
    if re.match(r"(?i)^(retraction|retracted)\b", title):
        row["retracted"] = True
    return row


def xml_root(body):
    if b"<!ENTITY" in body:
        raise FetchError("unsafe_xml")
    try:
        return ET.fromstring(body)
    except ET.ParseError:
        raise FetchError("invalid_xml") from None


def decode_json(body):
    try:
        return json.loads(body)
    except ValueError:
        raise FetchError("invalid_json") from None


def parse_pubmed(body, source):
    for article in xml_root(body).findall(".//PubmedArticle"):
        def text(path):
            node = article.find(path)
            return "".join(node.itertext()).strip() if node is not None else ""
        pmid = text("./MedlineCitation/PMID")
        abstract = " ".join(
            (n.get("Label") + ": " if n.get("Label") else "") + "".join(n.itertext())
            for n in article.findall(".//Abstract/AbstractText"))
        ids = {n.get("IdType"): (n.text or "") for n in article.findall("./PubmedData/ArticleIdList/ArticleId")}
        kinds = [n.text or "" for n in article.findall(".//PublicationType")]
        date = article.find('.//PubMedPubDate[@PubStatus="entrez"]')
        published = None
        if date is not None:
            try:
                published = datetime(int(date.findtext("Year")), int(date.findtext("Month")),
                                     int(date.findtext("Day")), tzinfo=timezone.utc).isoformat()
            except (TypeError, ValueError):
                pass
        row = item(source, "pubmed", text(".//ArticleTitle"), f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                   abstract, published, "abstract", pmid=pmid, doi=ids.get("doi"), pmcid=ids.get("pmc"),
                   journal=text(".//Journal/Title"), publication_types=kinds,
                   preprint="Preprint" in kinds, retracted="Retracted Publication" in kinds)
        if row and pmid:
            yield row


def pubmed(source, fetch):
    term = source.get("pubmed_query")
    if not term:
        return []
    body, _ = fetch.get(EUTILS + "esearch.fcgi", {"db": "pubmed", "term": term, "retmode": "json",
                        "sort": "date", "datetype": "edat", "reldate": 7, "retmax": LIMIT,
                        "tool": "newsagent-health"}, api=True)
    ids = decode_json(body).get("esearchresult", {}).get("idlist", [])
    if not ids:
        return []
    body, _ = fetch.get(EUTILS + "efetch.fcgi", {"db": "pubmed", "id": ",".join(ids),
                        "retmode": "xml", "tool": "newsagent-health"}, api=True)
    return list(parse_pubmed(body, source))


def europe_pmc(source, fetch):
    if not source.get("epmc_query"):
        return []
    since = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    body, _ = fetch.get(EPMC + "search", {"query": f"({source['epmc_query']}) AND FIRST_PDATE:[{since} TO {today}]",
                        "format": "json", "resultType": "core", "pageSize": LIMIT,
                        "sort": "P_PDATE_D desc"}, api=True)
    rows = []
    for r in decode_json(body).get("resultList", {}).get("result", []):
        if not r.get("id"):
            continue
        kinds = (r.get("pubTypeList") or {}).get("pubType", [])
        kinds = [kinds] if isinstance(kinds, str) else kinds
        row = item(source, "europe_pmc", r.get("title"),
                   f"https://europepmc.org/article/{r.get('source', 'MED')}/{r['id']}",
                   r.get("abstractText"), r.get("firstPublicationDate"), "abstract", doi=r.get("doi"),
                   pmid=r.get("pmid"), pmcid=r.get("pmcid"), publication_types=kinds,
                   open_access=r.get("isOpenAccess") == "Y", license=r.get("license"),
                   preprint=r.get("source") == "PPR",
                   retracted=any("retracted publication" in str(k).lower() for k in kinds))
        if row:
            rows.append(row)
    return rows


def preprint_api(source, fetch):
    server = source.get("preprint_server")
    if server not in ("medrxiv", "biorxiv"):
        return []
    today = datetime.now(timezone.utc).date()
    since = today - timedelta(days=7)
    body, _ = fetch.get(f"https://api.biorxiv.org/details/{server}/{since}/{today}/0", api=True)
    rows = []
    for r in decode_json(body).get("collection", [])[:LIMIT]:
        doi = r.get("doi")
        row = item(source, "preprint_api", r.get("title"), f"https://doi.org/{doi}" if doi else "",
                   r.get("abstract"), r.get("date"), "abstract", doi=doi, preprint=True)
        if row:
            rows.append(row)
    return rows


def clinical_trials(source, fetch):
    if not source.get("trials_query"):
        return []
    body, _ = fetch.get("https://clinicaltrials.gov/api/v2/studies", {
        "query.term": source["trials_query"], "sort": "LastUpdatePostDate:desc", "pageSize": LIMIT}, api=True)
    rows = []
    for study in decode_json(body).get("studies", []):
        section = study.get("protocolSection", {})
        ident = section.get("identificationModule", {})
        status = section.get("statusModule", {})
        nct = ident.get("nctId")
        row = item(source, "clinical_trials", ident.get("briefTitle"), f"https://clinicaltrials.gov/study/{nct}",
                   "Registry record, not results. Status: " + str(status.get("overallStatus")) + ". "
                   + str(section.get("descriptionModule", {}).get("briefSummary", "")),
                   status.get("lastUpdatePostDateStruct", {}).get("date"),
                   publication_type="clinical_trial")
        if nct and row:
            rows.append(row)
    return rows


def parse_feed(body, source):
    rows = []
    for entry in feedparser.parse(body).entries[:LIMIT]:
        link = entry.get("link", "")
        if link.startswith("http://"):
            link = "https://" + link[7:]
        row = item(source, "rss", entry.get("title"), link, entry.get("summary", ""),
                   entry.get("published") or entry.get("updated"),
                   doi=entry.get("prism_doi") or None)
        if row:
            rows.append(row)
    return rows


def feed_links(source, fetch):
    if source.get("feed_urls"):
        return source["feed_urls"]
    body, final = fetch.get(source["url"])
    soup = BeautifulSoup(body, "html.parser")
    return [urljoin(final, n["href"]) for n in soup.select("link[rel~=alternate][href]")
            if "rss" in n.get("type", "") or "atom" in n.get("type", "")][:2]


def rss(source, fetch):
    rows = []
    for url in feed_links(source, fetch):
        body, _ = fetch.get(url)
        rows.extend(parse_feed(body, source))
    return rows[:LIMIT]


def sitemap(source, fetch):
    """Only dated, recent entries. A plain sitemap tells when a page was last
    changed, not when it was published, so such rows are marked for a check of
    the page itself (health_fulltext.is_recent_story)."""
    host = urlparse(source["url"]).hostname
    urls = list(source.get("sitemap_urls") or [])
    if not urls:
        rules = fetch.robots_for(host)
        urls = list((rules.site_maps() if rules else None) or [f"https://{host}/sitemap.xml"])
    queue, rows = [(u, 0) for u in urls[:3]], []
    prefix = urlparse(source["url"]).path.rstrip("/")
    while queue and len(rows) < LIMIT:
        url, depth = queue.pop(0)
        body, _ = fetch.get(url)
        root = xml_root(body)
        nodes = [(n.findtext("{*}loc", "").strip(), n.findtext(".//{*}publication_date") or
                  n.findtext("{*}lastmod"), n.findtext(".//{*}title"),
                  bool(n.findtext(".//{*}publication_date"))) for n in root]
        if root.tag.endswith("sitemapindex"):
            if depth == 0:
                nodes.sort(key=lambda n: n[1] or "", reverse=True)
                queue.extend((n[0], 1) for n in nodes[:2] if n[0])
            continue
        nodes.sort(key=lambda n: n[1] or "", reverse=True)
        for loc, modified, title, dated in nodes:
            parsed = urlparse(loc)
            if not modified or not fresh(modified) or parsed.hostname != host or not parsed.path.startswith(prefix):
                continue
            slug = parsed.path.rstrip("/").rsplit("/", 1)[-1].replace("-", " ")
            if not title and len(slug.split()) < 2:
                continue  # a section such as /fr/environnement, not a story
            row = item(source, "sitemap", title or slug, loc, "", modified, date_proven=dated)
            if row:
                rows.append(row)
            if len(rows) >= LIMIT:
                break
    return rows


def html_listing(source, fetch):
    body, final = fetch.get(source["url"])
    soup = BeautifulSoup(body, "html.parser")
    rows, seen = [], set()
    for anchor in soup.select("main a[href], article a[href], h2 a[href], h3 a[href]"):
        link = urljoin(final, anchor["href"]).split("#")[0]
        title = clean(anchor.get_text(" "))
        parsed = urlparse(link)
        # Article-like: same host, deep path, headline-length anchor.
        if (parsed.hostname != urlparse(final).hostname or parsed.path.strip("/").count("/") < 1
                or len(title.split()) < 5 or link in seen):
            continue
        seen.add(link)
        row = item(source, "html", title, link)
        if row:
            rows.append(row)
    return rows[:LIMIT]


ADAPTERS = {"pubmed": pubmed, "europe_pmc": europe_pmc, "preprint_api": preprint_api,
            "clinical_trials": clinical_trials, "rss": rss, "sitemap": sitemap, "html": html_listing}


def discover(source, fetch):
    """Return (rows, method, errors). The first method yielding rows wins."""
    errors = []
    for method in source.get("methods", []):
        adapter = ADAPTERS.get(method)
        if not adapter:
            continue
        try:
            rows = adapter(source, fetch)
        except FetchError as exc:
            errors.append(f"{method}:{exc}")
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            errors.append(f"{method}:{type(exc).__name__}")
        else:
            if rows:
                return rows, method, errors
            errors.append(f"{method}:empty")
    return [], None, errors
