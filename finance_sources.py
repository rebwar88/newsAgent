"""Fast official finance intake, using only public institutional sources.

No paid API, no account login, no access-control bypass. The official KRG
site publishes date-only metadata; retain that precision rather than invent
a publication time. The existing Telegram collector handles the Iraq channel.
"""
import hashlib
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, unquote, urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup

import live_signals

KRG_LIST = "https://gov.krd/government/entities/mofe/news/"
KRG_NAME = "وەزارەتی دارایی و ئابووری حکومەتی هەرێمی کوردستان"
# Other offices the newsroom puts first; read by the government intake.
KRG_SITES = (
    ("https://gov.krd/government/the-prime-minister/activities/categories/news/", "/government/the-prime-minister/activities/posts/",
     "سەرۆکی حکومەتی هەرێمی کوردستان"),
    ("https://gov.krd/government/entities/moi/news/", "/government/entities/moi/news/posts/",
     "وەزارەتی ناوخۆی حکومەتی هەرێمی کوردستان"),
)
IRAQ_CHANNEL = "mofiraq"
IRAQ_NAME = "وەزارەتی دارایی عێراق"
LOCAL = timezone(timedelta(hours=3))
MONTHS = {"کانوونی دووەم":1,"شوبات":2,"ئازار":3,"نیسان":4,"ئایار":5,"حوزەیران":6,
          "تەمووز":7,"ئاب":8,"ئەیلوول":9,"تشرینی یەکەم":10,"تشرینی دووەم":11,"کانوونی یەکەم":12}
DATE = re.compile(r"^(\d{1,2})\s+("+"|".join(MONTHS)+r")\s+(\d{4})$")
KRG_POSTS = "/government/entities/mofe/news/posts/"
UA = {"User-Agent":"NewsAgent/1.0 (public government news reader)"}


def finance_url(value, posts=KRG_POSTS):
    """The canonical address of one article below `posts`, or None."""
    try:
        p = urlparse(urljoin(KRG_LIST, value))
        path = unquote(p.path)
        if p.scheme != "https" or p.netloc != "gov.krd" or not path.startswith(posts):
            return None
        slug = path[len(posts):].strip("/")
        if not slug or "/" in slug:
            return None
        return urlunparse((p.scheme,p.netloc,quote(posts+slug)+"/","","",""))
    except (TypeError, ValueError):
        return None


def site_date(text):
    # The site writes both "کانوونی" and "کانونی".
    m=DATE.fullmatch(" ".join(text.split()).replace("کانونی","کانوونی"))
    try:
        return datetime(int(m[3]),MONTHS[m[2]],int(m[1]),tzinfo=LOCAL) if m else None
    except ValueError:
        return None


def article_scope(soup):
    """The smallest block that holds a date and a real paragraph, not the page-wide navigation."""
    best=None
    for node in soup.find_all(string=lambda x: x and site_date(x)):
        for parent in node.parents:
            if parent.name in ("nav","footer","header","aside","body","html","[document]"):
                break
            size=sum(len(t) for p in parent.find_all("p") if len(t:=p.get_text(" ",strip=True))>=45)
            if size:
                if best is None or size>best[0]:
                    best=(size,parent)
                break
    return best[1] if best else None


def parse_krg_article(html, url, now, name=KRG_NAME, finance=True):
    soup = BeautifulSoup(html,"html.parser")
    h1 = soup.find("h1")
    meta = soup.find("meta",attrs={"property":"og:title"})
    title = (h1.get_text(" ",strip=True) if h1 else "") or (meta.get("content","").strip() if meta else "")
    scope = article_scope(soup)
    if not title or scope is None:
        return None
    stamps={d for line in scope.stripped_strings if (d:=site_date(line))}
    if len(stamps)!=1:
        return None
    published=stamps.pop()
    # Date only: compare local calendar dates, not invented precise hours.
    if not 0 <= (now.astimezone(LOCAL).date()-published.date()).days <= 1:
        return None
    body=[]
    for p in scope.find_all("p"):
        if p.find_parent(["nav","footer","header","aside"]):
            continue
        text=p.get_text(" ",strip=True)
        if text and text!=title and not site_date(text):
            body.append(text)
    content="\n\n".join(dict.fromkeys(body))
    if len(title)<10 or len(content)<45:
        return None
    image=soup.find("meta",attrs={"property":"og:image"})
    image_url=urljoin(url,image.get("content","")) if image and image.get("content") else ""
    if urlparse(image_url).scheme!="https":
        image_url=""
    return {"id":site_id(url,finance),
            "source":"official:krg-finance" if finance else "official:gov.krd","source_type":"website","source_name":name,
            "source_published_at":published.isoformat(),"source_date_precision":"day",
            "fetched_at":now.isoformat(),"title":title,"content":content,"link":url,
            "image":image_url,"images":[image_url] if image_url else [],"video":"",
            "government_official":True,"finance_priority":finance,
            "collector":"government_finance" if finance else "government_direct"}


def site_id(url, finance):
    return ("gov-finance:" if finance else "gov-site:")+hashlib.sha256(url.encode()).hexdigest()


def fetch_krg_finance(seen, now=None):
    with live_signals.checking("gov.krd") as check:
        rows, error = _read_krg_finance(seen, now)
        check.received(rows)
        if error:
            check.fail(error)
        return rows


def fetch_krg_sites(seen, now=None):
    """The prime minister's and interior ministry's own pages on gov.krd."""
    result=[]
    for listing,posts,name in KRG_SITES:
        with live_signals.checking(name, "government") as check:
            rows,error=_read_krg_finance(seen,now,listing,posts,name,False)
            check.received(rows)
            if error:
                check.fail(error)
            result.extend(rows)
    return result


def _read_krg_finance(seen, now=None, listing=KRG_LIST, posts=KRG_POSTS, name=KRG_NAME, finance=True):
    now=now or datetime.now(timezone.utc)
    result=[]
    error=None
    urls=unseen=()
    try:
        response=requests.get(listing,headers=UA,timeout=(4,6),allow_redirects=False)
        if not 200<=response.status_code<300:
            print("KRG_FINANCE_HTTP",response.status_code)
            return [], f"http_{response.status_code}"
        soup=BeautifulSoup(response.text,"html.parser")
        urls=list(dict.fromkeys(u for a in soup.find_all("a",href=True)
                               if (u:=finance_url(a["href"],posts))))
        # Newest first; old ones are refused by their date.
        unseen=[u for u in urls[:3] if site_id(u,finance) not in seen]
        for u in unseen:
            try:
                detail=requests.get(u,headers=UA,timeout=(4,6),allow_redirects=False)
                if 200<=detail.status_code<300:
                    item=parse_krg_article(detail.text,u,now,name,finance)
                    if item:
                        result.append(item)
            except requests.RequestException:
                continue
    except requests.RequestException as exc:
        error=type(exc).__name__
        print("KRG_FINANCE_ERROR",error)
    print("KRG_SITE",urlparse(listing).path,"links",len(urls),"unseen",len(unseen),"recent",len(result))
    return result, error


def mark_iraq_finance(items):
    """Only called on results of the exact official Telegram channel."""
    result=[]
    for item in items:
        p=urlparse(item.get("link",""))
        if p.scheme=="https" and p.netloc=="t.me" and re.fullmatch(r"/mofiraq/\d+",p.path,re.I):
            item.update(source_name=IRAQ_NAME, government_official=True, finance_priority=True,
                        collector="government_finance")
            result.append(item)
    return result


def priority(item):
    return item.get("government_official") is True and item.get("finance_priority") is True
