"""Discover public Kurdish-language news links from user-approved publishers.

Read only publicly accessible pages; respect robots directives and site failures.
Articles are inputs for original attributed reporting, not verbatim republication.
"""
import hashlib
import json
import re
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin, urlparse, parse_qs
from urllib.robotparser import RobotFileParser
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from bs4 import BeautifulSoup

SITES = (
    {"name": "KNN", "url": "https://www.knnc.net/", "host": "knnc.net",
     "pattern": r"^/Details\.aspx$", "query": "jimare"},
    {"name": "Xendan", "url": "https://www.xendan.org/", "host": "xendan.org",
     "pattern": r"^/detailnews/\d+/?$", "query": None},
    {"name": "Westga News", "url": "https://westganews.net/", "host": "westganews.net",
     "pattern": r"^/dreja\.aspx$", "query": "jmara"},
    {"name": "Payam TV", "url": "https://peyam.net/Home", "host": "peyam.net",
     "pattern": r"^/Details/\d+/?$", "query": None},
    {"name": "Rudaw", "url": "https://www.rudaw.net/sorani/categories/kurdistan", "host": "rudaw.net",
     "pattern": r"^/sorani/categories/[^/]+/\d+/?$", "query": None, "strict": True},
    {"name": "Kurdistan24", "url": "https://www.kurdistan24.net/ckb", "host": "kurdistan24.net",
     "pattern": r"^/ckb/(?:story|news)/\d+(?:/[^/]+)?/?$", "query": None, "strict": True},
    {"name": "NRT", "url": "https://nrttv.com/", "host": "nrttv.com",
     "pattern": r"^/detail/\d+/?$", "query": None, "strict": True},
    {"name": "Channel8", "url": "https://www.channel8.com/kurdish", "host": "channel8.com",
     "pattern": r"^/kurdish/news/(?:\d+|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/?$", "query": None, "strict": True},
    {"name": "AVA Media", "url": "https://ava.news/news", "host": "ava.news",
     "pattern": r"^/news/\d+/?$", "query": None, "strict": True},
    {"name": "BasNews", "url": "https://www.basnews.com/", "host": "basnews.com",
     "pattern": r"^/so/babat/\d+/?$", "query": None, "strict": True},
    {"name": "Hengaw", "url": "https://hengaw.org/ckb", "host": "hengaw.org",
     "pattern": r"^/ckb/content/[^/]+-\d+/?$", "query": None, "strict": True},
    {"name": "ANHA", "url": "https://hawarnews.com/kr/", "host": "hawarnews.com",
     "pattern": r"^/kr/[a-z0-9]+(?:-[a-z0-9]+){2,}/?$", "query": None, "strict": True, "language": "kmr"},
    {"name": "ANF", "url": "https://sorani.anf-news.com/", "host": "sorani.anf-news.com",
     "pattern": r"^/[^/]+/[^/]+-\d+/?$", "query": None, "strict": True},
)
HEADERS = {"User-Agent": "NewsAgent/1.0 (+public news link discovery; source attribution)"}
TIMEOUT = (4, 9)
MAX_LISTINGS_PER_SITE = 20
MAX_NEW_READS_PER_SITE = 3
MAX_HTML_BYTES = 1_200_000
MAX_ARTICLE_CHARS = 15_000
MIN_ARTICLE_CHARS = 120


def _host_matches(url, hostname):
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and not parsed.username and not parsed.password and parsed.port in (None, 443) and (
        host == hostname or host == "www." + hostname)


@lru_cache(maxsize=64)
def _robots_allowed(hostname, path):
    try:
        r = requests.get("https://" + hostname + "/robots.txt", headers=HEADERS,
                         timeout=TIMEOUT, allow_redirects=False)
        if r.status_code == 404:
            return True
        if r.status_code != 200 or len(r.content) > 400_000:
            return False
        robots = RobotFileParser()
        robots.parse(r.text.splitlines())
        return robots.can_fetch(HEADERS["User-Agent"], "https://" + hostname + path)
    except requests.RequestException:
        return False


def _read_html(url, hostname):
    # Follow only bounded, same-publisher HTTPS redirects, checking robots at every hop.
    for _ in range(4):
        if not _host_matches(url, hostname):
            return None
        parsed = urlparse(url)
        suffix = parsed.path + ("?" + parsed.query if parsed.query else "")
        if not _robots_allowed(parsed.hostname, suffix or "/"):
            print(f"Kurdish source {hostname}: robots disallowed or unavailable.")
            return None
        try:
            with requests.get(url, headers=HEADERS, timeout=TIMEOUT,
                              allow_redirects=False, stream=True) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("Location")
                    if not location:
                        return None
                    url = urljoin(url, location)
                    continue
                if response.status_code != 200:
                    print(f"Kurdish source {hostname}: HTTP {response.status_code}.")
                    return None
                if "text/html" not in response.headers.get("Content-Type", "").lower():
                    return None
                data = bytearray()
                for chunk in response.iter_content(65536):
                    data.extend(chunk)
                    if len(data) > MAX_HTML_BYTES:
                        return None
                soup = BeautifulSoup(bytes(data), "html.parser")
                return soup
        except requests.RequestException as exc:
            print(f"Kurdish source {hostname}: {type(exc).__name__}.")
            return None
    return None


def _article_url(href, spec):
    url = urljoin(spec["url"], href or "")
    if not _host_matches(url, spec["host"]):
        return None
    parsed = urlparse(url)
    if not re.fullmatch(spec["pattern"], parsed.path, re.I):
        return None
    if spec["query"]:
        value = parse_qs(parsed.query).get(spec["query"], [])
        if len(value) != 1 or not value[0].isdigit():
            return None
        # Westga needs its Jor category parameter and legacy '=hewal' parameter.
        # Keep only the known structural parameters and the stable article identifier.
        if spec["host"] == "westganews.net":
            jor = parse_qs(parsed.query).get("Jor", ["2"])[0]
            if not jor.isdigit():
                return None
            return "https://" + parsed.hostname + parsed.path + "?=hewal&Jor=" + jor + "&jmara=" + value[0]
        return "https://" + parsed.hostname + parsed.path + "?" + spec["query"] + "=" + value[0]
    return "https://" + (parsed.hostname or spec["host"]) + parsed.path.rstrip("/")


def _article_records(soup):
    def walk(value):
        if isinstance(value, dict):
            kind = value.get("@type", [])
            if isinstance(kind, str):
                kind = [kind]
            if any(t in ("NewsArticle", "Article", "ReportageNewsArticle") for t in kind):
                yield value
            for entry in value.values():
                if isinstance(entry, (list, dict)):
                    yield from walk(entry)
        elif isinstance(value, list):
            for entry in value:
                yield from walk(entry)
    for node in soup.select("script[type='application/ld+json']"):
        try:
            yield from walk(json.loads(node.string or node.get_text()))
        except (TypeError, ValueError):
            continue


def _meta(soup, *names):
    for name in names:
        node = soup.find("meta", attrs={"property": name}) or soup.find("meta", attrs={"name": name})
        if node and node.get("content"):
            return node["content"].strip()
    return ""


def _article_text(soup, strict=False, host=""):
    records = list(_article_records(soup))
    record = records[0] if records else {}
    title_node = soup.select_one("h1") or soup.select_one("h2.news-title, h2.article-title, article h2")
    if not title_node and strict:
        title_node = soup.select_one("h2")
    title = str(record.get("headline") or _meta(soup, "og:title", "twitter:title")
                or (title_node.get_text(" ", strip=True) if title_node else "")).strip()
    if len(title) < 12:
        return None
    structured = record.get("articleBody")
    if isinstance(structured, str) and MIN_ARTICLE_CHARS <= len(structured.strip()) <= MAX_ARTICLE_CHARS:
        return title, structured.strip()
    # ASP.NET wraps its complete page in a form; removing that form destroys
    # the actual article. Remove inputs and controls instead.
    for node in soup.select("script, style, nav, header, footer, aside, input, button, select, textarea, .related, .share, .advertisement, .social, .newsletter, .comments, .deatil-text-related, .sharethis"):

        node.decompose()
    # Legacy ASP.NET sites often use div/br instead of p tags.
    dedicated = {"knnc.net": ".deatil-text", "westganews.net": ".detail",
                 "peyam.net": ".dreje_rast", "sorani.anf-news.com": "section#page-article"}
    if host in dedicated:
        root = soup.select_one(dedicated[host])
        if root:
            for node in root.select("aside, .sidebar, .post-list, .related, .deatil-text-related, .sharethis, .post-meta, .publish-date"):
                node.decompose()
            for br in root.select("br"):
                br.replace_with("\n")
            if host == "sorani.anf-news.com":
                parts = [p.get_text(" ", strip=True) for p in root.select("p") if not p.find_parent("article")]
                body = "\n\n".join(dict.fromkeys(p for p in parts if len(p) >= 35))
            else:
                parts = [p.get_text("\n", strip=True) for p in root.select("p") if len(p.get_text(strip=True)) >= 35]
                if host == "westganews.net" or not parts:
                    parts = root.get_text("\n", strip=True).splitlines()
                body = "\n\n".join(dict.fromkeys(p.strip() for p in parts
                    if len(p.strip()) >= 35 and p.strip() != title
                    and not re.search(r"جار خوێنراو|هەواڵی پەیوەندیدار|کۆمێنت|^(?:AM|PM):", p.strip(), re.I)))
            if MIN_ARTICLE_CHARS <= len(body) <= MAX_ARTICLE_CHARS:
                return title, body
    selectors = ("[itemprop='articleBody']", "#articleBody", "#newsContent", "#newsText",
                 ".news-detail", ".news-content", ".news-text", ".article-body", ".article-content",
                 ".detail-content", ".content-detail", ".post-content", ".body-content",
                 ".article__body", ".article-detail", ".story-body", ".story-content",
                 ".news-detail-content", ".newsDetail", ".newsContent", ".post-body", "article")
    for selector in selectors:
        for root in soup.select(selector):
            parts = [p.get_text(" ", strip=True) for p in root.select("p")
                     if len(p.get_text(" ", strip=True)) >= 35]
            if not parts:
                parts = [line.strip() for line in root.get_text("\n", strip=True).splitlines()
                         if len(line.strip()) >= 45]
            body = "\n\n".join(dict.fromkeys(p for p in parts if p != title))
            if MIN_ARTICLE_CHARS <= len(body) <= MAX_ARTICLE_CHARS:
                return title, body
    if strict:
        # Some publishers render the body in an unnamed div. Limit extraction
        # to a heading's nearby ancestor, requiring paragraphs and excluding
        # broad layout containers containing other article cards.
        heading = next((node for node in soup.select("h1, h2")
                        if node.get_text(" ", strip=True) == title), None)
        if heading:
            for root in list(heading.parents)[:5]:
                if root.name in ("body", "html", "[document]"):
                    break
                if len(root.select("h1")) > 1 or len(root.select("a[href]")) > 12:
                    continue
                parts = []
                for p in root.select("p"):
                    if p.find_parent(["aside", "nav", "footer"]) or p.select_one("a[href]"):
                        continue
                    value = p.get_text(" ", strip=True)
                    if len(value) >= 45 and value != title:
                        parts.append(value)
                body = "\n\n".join(dict.fromkeys(parts))
                if len(parts) >= 2 and MIN_ARTICLE_CHARS <= len(body) <= MAX_ARTICLE_CHARS:
                    return title, body
        return None
    # Legacy publishers may put the story directly into div/br nodes.
    # Extract only nearby text after the exact article heading, stopping
    # before related stories, view counters or comments.
    heading = next((node for node in soup.select("h1, h2")
                    if node.get_text(" ", strip=True) == title), None)
    if heading:
        for root in list(heading.parents)[:5]:
            if root.name in ("body", "html", "[document]"):
                break
            if len(root.select("h1")) > 1 or len(root.select("a[href]")) > 12:
                continue
            lines = []
            active = False
            for line in root.stripped_strings:
                value = str(line).strip()
                if value == title:
                    active = True
                    continue
                if not active:
                    continue
                if re.search(r"هەواڵی پەیوەندیدار|زۆرترین خوێندراو|کۆمێنت|جار خوێنراو|^(?:AM|PM):", value, re.I):
                    break
                if len(value) >= 45:
                    lines.append(value)
            body = "\n\n".join(dict.fromkeys(lines))
            if len(lines) >= 2 and MIN_ARTICLE_CHARS <= len(body) <= MAX_ARTICLE_CHARS:
                return title, body
    # A limited fallback for older layouts: collect substantial text paragraphs,
    # not navigation, headline listings or the entire homepage.
    parts = [p.get_text(" ", strip=True) for p in soup.select("p")
             if len(p.get_text(" ", strip=True)) >= 55]
    body = "\n\n".join(dict.fromkeys(p for p in parts if p != title))
    if MIN_ARTICLE_CHARS <= len(body) <= MAX_ARTICLE_CHARS:
        return title, body
    return None


def _published_at(soup, host=""):
    # Verified publisher-specific date containers from the live DOM probe.
    zone = timezone(timedelta(hours=3))
    if host == "sorani.anf-news.com":
        node = soup.select_one("li.publish-date")
        if node:
            value = node.get_text(" ", strip=True)
            value = re.sub(r"[\u200c\u200d\u0640]", "", value)
            months = {"کانوونی دووەم": 1, "شوبات": 2, "ئازار": 3, "نیسان": 4, "ئایار": 5,
                      "حوزەیران": 6, "تەمووز": 7, "ئاب": 8, "ئەیلوول": 9,
                      "تشرینی یەکەم": 10, "تشرینی دووەم": 11, "کانوونی یەکەم": 12}
            for month, number in months.items():
                match = re.search(r"(\d{1,2})\s+" + re.escape(month) + r"\s+(\d{4}),?\s+(\d{1,2}):(\d{2})", value)
                if match:
                    try:
                        return datetime(int(match[2]), number, int(match[1]), int(match[3]), int(match[4]), tzinfo=zone)
                    except ValueError:
                        pass
    if host == "westganews.net":
        root = soup.select_one("div.detail")
        if root:
            match = re.search(r"\b(AM|PM):(\d{1,2}):(\d{2}):(\d{1,2})/(\d{1,2})/(\d{4})", root.get_text(" ", strip=True), re.I)
            if match:
                try:
                    return datetime(int(match[6]), int(match[5]), int(match[4]),
                                    int(match[2]) % 12 + (12 if match[1].upper() == "PM" else 0),
                                    int(match[3]), tzinfo=zone)
                except ValueError:
                    pass
    record = next(_article_records(soup), {})
    node = soup.select_one("time[datetime]")
    raw = str(record.get("datePublished") or _meta(soup, "article:published_time",
              "datePublished", "pubdate") or (node.get("datetime") if node else "") or "")
    if raw:
        try:
            stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone(timedelta(hours=3)))
        except ValueError:
            pass
    # Date text close to the first article heading, never infer a date from an old link.
    title = soup.select_one("h1") or soup.select_one("h2")
    if title:
        nearby = list(title.find_all_previous(["time", "h5", "span", "div", "p"], limit=12))
        nearby += list(title.find_all_next(["time", "h5", "span", "div", "p"], limit=35))
        for item in nearby:
            value = item.get_text(" ", strip=True)
            if len(value) > 80:
                continue
            # Common publisher date formats: "Tue Dec 08 2026",
            # "8 December, 2026", "6 kanûn, 2026 15:34".
            for fmt in ("%a %b %d %Y", "%d %B, %Y", "%d %B %Y"):
                try:
                    stamp = datetime.strptime(value, fmt)
                    return stamp.replace(tzinfo=timezone(timedelta(hours=3)))
                except ValueError:
                    pass
            kmr = re.search(r"\b(\d{1,2})\s+(kanûn|şubat|adar|nisan|gulan|hezîran|tîrmeh|tebax|îlon|cotmeh|mijdar),?\s+(\d{4})(?:\s+(\d{1,2}):(\d{2}))?\b", value, re.I)
            if kmr:
                months = {"kanûn": 12, "şubat": 2, "adar": 3, "nisan": 4,
                          "gulan": 5, "hezîran": 6, "tîrmeh": 7, "tebax": 8,
                          "îlon": 9, "cotmeh": 10, "mijdar": 11}
                try:
                    return datetime(int(kmr[3]), months[kmr[2].lower()], int(kmr[1]),
                                    int(kmr[4] or 0), int(kmr[5] or 0),
                                    tzinfo=timezone(timedelta(hours=3)))
                except ValueError:
                    pass
            match = re.search(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b", value)
            if match:
                try:
                    day, month, year = map(int, match.groups())
                    return datetime(year, month, day, tzinfo=timezone(timedelta(hours=3)))
                except ValueError:
                    continue
    return None


def _fetch_site(spec, seen_ids):
    homepage = _read_html(spec["url"], spec["host"])
    if homepage is None:
        print("Kurdish source " + spec["name"] + ": homepage unavailable or disallowed.")
        return []
    candidates = []
    for anchor in homepage.select("a[href]"):
        url = _article_url(anchor.get("href"), spec)
        if url and url not in candidates:
            candidates.append(url)
        if len(candidates) >= MAX_LISTINGS_PER_SITE:
            break
    items = []
    print(f"Kurdish source {spec['name']}: {len(candidates)} candidate URLs.")
    now = datetime.now(timezone.utc)
    reads = 0
    for url in candidates:
        news_id = "kurdish:" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        if news_id in seen_ids:
            continue
        if reads >= MAX_NEW_READS_PER_SITE:
            break
        reads += 1
        page = _read_html(url, spec["host"])
        if page is None:
            continue
        published = _published_at(page, spec["host"])
        if published and (now - published > timedelta(hours=48) or published - now > timedelta(hours=1)):
            print(f"Kurdish source {spec['name']}: old/future article skipped.")
            continue
        if published is None:
            print(f"Kurdish source {spec['name']}: unverified publication date; skipped.")
            continue
        article = _article_text(page, strict=spec.get("strict", False), host=spec["host"])
        if not article:
            print(f"Kurdish source {spec['name']}: article extraction failed.")
            continue
        title, body = article
        items.append({
            "id": news_id, "source": "وێبسایتی کوردی",
            "source_type": "website", "source_name": spec["name"],
            "source_language": spec.get("language", "ckb"),
            "source_published_at": published.isoformat() if published else None,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "title": title, "content": body, "link": url, "image": "",
        })
    print("Kurdish source " + spec["name"] + ": " + str(len(items)) + " complete new reports.")
    return items


def fetch_kurdish_news(seen_ids):
    found = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(_fetch_site, spec, seen_ids): spec for spec in SITES}
        for future in as_completed(futures):
            try:
                found.extend(future.result())
            except Exception as exc:
                print("Kurdish source " + futures[future]["name"] +
                      " failed: " + type(exc).__name__)
    return found
