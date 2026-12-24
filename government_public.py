"""Best-effort public, dated, page-attributed posts. Never treat login screens as empty feeds."""
import json
import re
from datetime import datetime, timezone
from urllib.parse import urlparse
import requests
from bs4 import BeautifulSoup
import live_signals
from government_agent import registry, page_key, safe_post, MAX_REVIEW


def posts(node):
    if isinstance(node, list):
        for child in node:
            yield from posts(child)
    elif isinstance(node, dict):
        if node.get("@type") == "SocialMediaPosting":
            yield node
        for key in ("@graph","mainEntity","itemListElement","item","hasPart"):
            yield from posts(node.get(key))


def parse_page(data,key,source,now):
    soup = BeautifulSoup(data,"html.parser")
    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            nodes = json.loads(tag.string or "")
        except (ValueError,RecursionError):
            continue
        for row in posts(nodes):
            author = row.get("author")
            if not isinstance(author,dict) or not isinstance(author.get("url"),str) or page_key(author["url"])!=key:
                continue
            url = row.get("url")
            if not isinstance(url,str):
                continue
            path = urlparse(url).path
            match = re.fullmatch(r"/([A-Za-z0-9.]+)/posts/([A-Za-z0-9_-]{1,150})/?",path)
            if not match or key.split(":",1)[1] != match[1].lower():
                continue
            date = row.get("datePublished")
            if not isinstance(date,str) or not re.search(r"(Z|[+-]\d\d:\d\d)$",date):
                continue
            result = safe_post({"time":date,"post_id":match[2],"url":url,
                "message":row.get("articleBody") or row.get("text") or ""},key,source,now)
            if result:
                yield result


def scan(store, count=5):
    sources = list(registry().items())
    state = store.state
    cursor = state.get("public_fb_cursor",0)
    pending = state["pending_items"]
    review = state.setdefault("government_review_queue",{})
    known = store.seen.union(review, (x["id"] for x in pending))
    found = added = 0
    for offset in range(min(count,len(sources))):
        key, source = sources[(cursor+offset)%len(sources)]
        with live_signals.checking(source.get("name") or key, "government") as check:
            try:
                with requests.get(source["url"],timeout=(3,6),stream=True,allow_redirects=False) as res:
                    if res.status_code!=200:
                        print("GOV_FB",key,"http",res.status_code)
                        check.fail(f"http_{res.status_code}")
                        continue
                    data = res.raw.read(2000001,decode_content=True)
                    if len(data)>2000000:
                        print("GOV_FB",key,"oversize")
                        check.fail("page_too_large")
                        continue
                rows=list(parse_page(data,key,source,datetime.now(timezone.utc)))
            except Exception as exc:
                print("GOV_FB",key,type(exc).__name__)
                check.fail(type(exc).__name__)
                continue
            print("GOV_FB",key,"attributed_recent" if rows else "coverage_unknown",len(rows))
            for kind,item in rows:
                found += 1
                uid = item["id"]
                if uid in known or kind=="filtered":
                    continue
                if kind=="news" and len(pending)<1992:
                    pending.append(item)
                    check.received([item])
                elif len(review)<MAX_REVIEW:
                    review[uid]={**item,"review_status":"needs_text_review"}
                else:
                    raise RuntimeError("Government review full")
                known.add(uid)
                added += 1
    state["public_fb_cursor"]=(cursor+count)%len(sources)
    store.durable_checkpoint()
    print("GOV_FB_PUBLIC attributed",found,"added",added)
