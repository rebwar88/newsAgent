"""Short source alerts for the standalone government inbox only."""
import hashlib
import json
import os
import re
from pathlib import Path
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import requests
from government_tags import tag


def telegram(method, payload):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    try:
        response = requests.post("https://api.telegram.org/bot"+token+"/"+method,
            json=payload, timeout=(5,15), allow_redirects=False)
        obj = response.json()
        if isinstance(obj,dict) and obj.get("ok") is True and response.status_code == 200:
            return obj.get("result")
        if isinstance(obj,dict) and obj.get("ok") is False and 400 <= response.status_code < 500:
            return False
    except (requests.RequestException, ValueError):
        pass
    return None


def published_or_queued():
    # Read-only compatibility with the original collector. Seen is not proof of delivery.
    ids = set(json.loads(Path("seen_urls.json").read_text()))
    state = json.loads(Path("publication_state.json").read_text())
    ids.update(x["id"] for x in state.get("pending_items", []))
    ids.update(x["id"] for x in state.get("recent_articles", []) if x.get("id"))
    return ids


def legacy_id(item):
    if item["id"].startswith("gov-tg:"):
        ref = urlparse(item["link"]).path.strip("/")
        return hashlib.md5(ref.encode(), usedforsecurity=False).hexdigest()
    return item["id"]


def alert(item, now):
    url = item["link"]
    parsed = urlparse(url)
    if parsed.scheme != "https" or not item.get("government_official"):
        return
    if parsed.netloc == "t.me":
        if not re.fullmatch(r"/(IraqiPmo|cabinetmedia|iqmofa|educationiq|mofiraq)/[0-9]+",parsed.path,re.I):
            return
    elif parsed.netloc == "gov.krd":
        if not parsed.path.startswith("/mofe/"):
            return
    elif parsed.netloc not in ("facebook.com","www.facebook.com","m.facebook.com"):
        return
    published = datetime.fromisoformat(item["source_published_at"])
    if item.get("source_date_precision") == "day":
        if not 0 <= (now.astimezone(timezone(timedelta(hours=3))).date()-published.date()).days <= 1:
            return
    elif published.tzinfo is None or not timedelta(0) <= now-published <= timedelta(hours=48):
        return
    title = item.get("title","") if parsed.netloc=="gov.krd" else ""
    hashtags = " ".join("#"+label for label in tag(item))
    return hashtags+"\n"+item["source_name"]+"\n"+(title[:300]+"\n" if title else "")+url


def deliver(store, live=False):
    chat = os.environ["TELEGRAM_CHAT_ID"]
    identity = telegram("getMe", {})
    target = telegram("getChat", {"chat_id":chat})
    if not identity or not target:
        raise RuntimeError("Government Telegram identity or destination unavailable")
    member = telegram("getChatMember", {"chat_id":chat,"user_id":identity["id"]})
    if target.get("type") == "channel" and not (member and member.get("can_post_messages")):
        raise RuntimeError("Channel posting rights not confirmed")
    print("GOV_TELEGRAM destination checked",target.get("type"))
    other = published_or_queued()
    pending = store.state["pending_items"]
    receipts = store.state.setdefault("government_receipts",{})
    now = datetime.now(timezone.utc)
    counts = dict(overlap=0, held=0, sent=0, eligible=0)
    for item in pending[:]:
        uid = item["id"]
        if uid in receipts:
            counts["held"] += 1
            continue
        if legacy_id(item) in other:
            counts["overlap"] += 1
            if live:
                store.state.setdefault("government_overlap",{})[uid] = item
                store.seen.add(uid)
                pending.remove(item)
            continue
        body = alert(item, now)
        if not body:
            counts["held"] += 1
            continue
        counts["eligible"] += 1
        if not live or counts["sent"] >= 5:
            continue
        receipts[uid] = {"status":"unconfirmed","at":now.isoformat(),
                         "topics":item["topics"],"tags":item["tags"],
                         "government_region":item.get("government_region")}
        store.durable_checkpoint()
        result = telegram("sendMessage", {"chat_id":chat, "text":body,
                          "link_preview_options":{"is_disabled":True}})
        if result is False:
            del receipts[uid]
            store.durable_checkpoint()
            raise RuntimeError("Telegram rejected alert; retry next run")
        if not isinstance(result,dict) or not result.get("message_id") or result.get("chat",{}).get("id") != target["id"]:
            raise RuntimeError("Delivery uncertain; held for manual reconciliation")
        receipts[uid].update(status="confirmed",message_id=result["message_id"])
        store.seen.add(uid)
        pending.remove(item)
        store.durable_checkpoint()
        counts["sent"] += 1
    print("GOV_DELIVERY",json.dumps(counts),"live",live)
    if live:
        store.durable_checkpoint()
