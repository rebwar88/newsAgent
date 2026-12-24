"""Fast official finance intake, using only public institutional sources.

No paid API, no account login, no access-control bypass. The official KRG
site publishes date-only metadata; retain that precision rather than invent
a publication time. The existing Telegram collector handles the Iraq channel.
"""
import hashlib
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup

import live_signals

KRG_LIST = "https://gov.krd/mofe/activities/"
KRG_NAME = "وەزارەتی دارایی و ئابووری حکومەتی هەرێمی کوردستان"
IRAQ_CHANNEL = "mofiraq"
IRAQ_NAME = "وەزارەتی دارایی عێراق"
LOCAL = timezone(timedelta(hours=3))
MONTHS = {"کانوونی دووەم":1,"شوبات":2,"ئازار":3,"نیسان":4,"ئایار":5,"حوزەیران":6,
          "تەمووز":7,"ئاب":8,"ئەیلوول":9,"تشرینی یەکەم":10,"تشرینی دووەم":11,"کانوونی یەکەم":12}
DATE = re.compile(r"^(\d{1,2})\s+("+"|".join(MONTHS)+r")\s+(\d{4})$")
ARTICLE = re.compile(r"^/mofe/activities/news-and-press-releases/(\d{4})/([a-z]+)/[^/]+/?$")
MONTH_EN = ("january","february","march","april","may","june","july","august","september","october","november","december")
UA = {"User-Agent":"NewsAgent/1.0 (public government news reader)"}


def finance_url(value):
    try:
        p = urlparse(urljoin(KRG_LIST, value))
        if p.scheme != "https" or p.netloc != "gov.krd" or not ARTICLE.fullmatch(p.path):
            return None
        return urlunparse((p.scheme,p.netloc,p.path.rstrip("/")+"/","","",""))
    except (TypeError, ValueError):
        return None


def parse_krg_article(html, url, now):
    match = ARTICLE.fullmatch(urlparse(url).path)
    if not match:
        return None
    soup = BeautifulSoup(html,"html.parser")
    h1 = soup.find("h1")
    if not h1:
        return None
    title = h1.get_text(" ",strip=True)
    # Stop at the article container, not the page-wide navigation/footer.
    scope = next((p for p in h1.parents if p.name not in ("body","html","[document]") and
                  p.find("p") and any(DATE.fullmatch(" ".join(x.split())) for x in p.stripped_strings)),None)
    if scope is None:
        return None
    stamps = []
    for line in scope.stripped_strings:
        m=DATE.fullmatch(" ".join(line.split()))
        if m:
            try:
                dt=datetime(int(m[3]),MONTHS[m[2]],int(m[1]),tzinfo=LOCAL)
                if str(dt.year)==match[1] and MONTH_EN[dt.month-1]==match[2]:
                    stamps.append(dt)
            except ValueError:
                continue
    stamps=set(stamps)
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
        if text and text!=title and not DATE.fullmatch(text):
            body.append(text)
    content="\n\n".join(dict.fromkeys(body))
    if len(title)<10 or len(content)<45:
        return None
    image=soup.find("meta",attrs={"property":"og:image"})
    image_url=urljoin(url,image.get("content","")) if image and image.get("content") else ""
    if urlparse(image_url).scheme!="https":
        image_url=""
    return {"id":"gov-finance:"+hashlib.sha256(url.encode()).hexdigest(),
            "source":"official:krg-finance","source_type":"website","source_name":KRG_NAME,
            "source_published_at":published.isoformat(),"source_date_precision":"day",
            "fetched_at":now.isoformat(),"title":title,"content":content,"link":url,
            "image":image_url,"images":[image_url] if image_url else [],"video":"",
            "government_official":True,"finance_priority":True,"collector":"government_finance"}


def fetch_krg_finance(seen, now=None):
    with live_signals.checking("gov.krd") as check:
        rows, error = _read_krg_finance(seen, now)
        check.received(rows)
        if error:
            check.fail(error)
        return rows


def _read_krg_finance(seen, now=None):
    now=now or datetime.now(timezone.utc)
    result=[]
    error=None
    try:
        response=requests.get(KRG_LIST,headers=UA,timeout=(4,6),allow_redirects=False)
        if not 200<=response.status_code<300:
            print("KRG_FINANCE_HTTP",response.status_code)
            return [], f"http_{response.status_code}"
        soup=BeautifulSoup(response.text,"html.parser")
        urls=list(dict.fromkeys(u for a in soup.find_all("a",href=True)
                               if (u:=finance_url(a["href"]))))
        # Avoid old archive pages and limit detail fetches even on a busy day.
        months={(str(d.year),MONTH_EN[d.month-1]) for d in (now.astimezone(LOCAL),now.astimezone(LOCAL)-timedelta(days=1))}
        urls=[u for u in urls if ARTICLE.fullmatch(urlparse(u).path).groups() in months]
        unseen = [u for u in urls if "gov-finance:"+hashlib.sha256(u.encode()).hexdigest() not in seen]
        for u in unseen[:3]:
            try:
                detail=requests.get(u,headers=UA,timeout=(4,6),allow_redirects=False)
                if 200<=detail.status_code<300:
                    item=parse_krg_article(detail.text,u,now)
                    if item:
                        result.append(item)
            except requests.RequestException:
                continue
    except requests.RequestException as exc:
        error=type(exc).__name__
        print("KRG_FINANCE_ERROR",error)
    print("KRG_FINANCE_CANDIDATES",len(result))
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
