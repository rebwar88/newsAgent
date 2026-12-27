"""Temporary: which public Kurdish news pages may be read, and how their links look."""
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse
import feedparser, requests
from bs4 import BeautifulSoup
import kurdish_sources as ks
PAGES = """https://shafaq.com/ku https://shafaq.com/rss/ku https://shafaq.com/ku/Kurdistan https://drawmedia.net/ https://drawmedia.net/news/kurdistan
https://pukmedia.com/ https://pukmedia.com/KS https://news.kurdsat.tv/ https://news.kurdsat.tv/ku https://www.kurdsatnews.com/ https://kdp.info/ https://www.kdp.info/
https://kirkuknow.com/ku https://kirkuknow.com/ku/news https://zagrosnews.net/ https://www.awene.com/ https://lvinpress.com/ https://esta.krd/ https://zoomnews.info/ https://gksat.tv/
https://speda.net/ https://rojnews.news/ https://hawlati.co/ https://peregraf.com/ https://gulanmedia.com/ https://www.zagrostv.com/ https://waarmedia.com/ https://964media.com/
https://www.rudaw.net/sorani https://www.rudaw.net/sorani/categories/iraq https://www.rudaw.net/sorani/categories/middleeast https://cihannews.krd/ https://bwarnews.com/ https://www.kurdiu.org/""".split()

def probe(url):
    out, seen = [url], url
    try:
        for _ in range(4):
            u = urlparse(seen)
            if not ks._robots_allowed(u.hostname, u.path or "/"):
                return out + ["robots no", u.hostname]
            r = requests.get(seen, headers=ks.HEADERS, timeout=(5, 12), allow_redirects=False)
            if r.status_code in (301, 302, 303, 307, 308):
                seen = urljoin(seen, r.headers.get("Location", "")); continue
            break
        out += [r.status_code, r.headers.get("Content-Type", "")[:24], len(r.content), "final " + seen]
        if r.status_code != 200: return out
        if "xml" in out[2]:
            f = feedparser.parse(r.content)
            return out + [[(e.get("published"), e.get("link"), len(e.get("summary", ""))) for e in f.entries[:4]]]
        s = BeautifulSoup(r.content, "html.parser"); host = urlparse(seen).hostname
        links = list(dict.fromkeys(urljoin(seen, a["href"]) for a in s.select("a[href]")))
        links = [l for l in links if urlparse(l).hostname == host]
        out.append(("feeds", [l.get("href") for l in s.select("link[type='application/rss+xml']")][:3]))
        shape = Counter(re.sub(r"\d+", "N", urlparse(l).path)[:40] for l in links if re.search(r"\d", l))
        out += [("n", len(links)), shape.most_common(4), [l[:130] for l in links if re.search(r"\d{3,}|/20\d\d/", l)][:5], [l[:80] for l in links[:14]]]
    except Exception as e:
        out.append(type(e).__name__)
    return out
with ThreadPoolExecutor(10) as p:
    for row in p.map(probe, PAGES): print("PROBE", row, flush=True)
