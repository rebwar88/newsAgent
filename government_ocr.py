"""Bounded, offline OCR of official image notices. Never auto-publish OCR text."""
import csv
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
import requests

MAX_BYTES=6*1024*1024
MAX_PIXELS=16_000_000
MAX_IMAGES=3
MAX_TEXT=12000
RETRY=timedelta(hours=6)

def allowed_image(url):
    try:
        p=urlparse(url)
        host=p.hostname or ""
        return (p.scheme=="https" and p.port in (None,443) and not p.username and not p.password
                and (host=="fbcdn.net" or host.endswith(".fbcdn.net") or host=="fbsbx.com" or host.endswith(".fbsbx.com")))
    except (ValueError,TypeError,AttributeError):
        return False

def read_image(url, path):
    if not allowed_image(url):
        raise ValueError("image host not allowed")
    # No redirects, cookies, auth or environment proxy credentials.
    with requests.Session() as session:
        session.trust_env=False
        with session.get(url,stream=True,timeout=(4,6),allow_redirects=False) as r:
            if r.status_code!=200 or r.headers.get("Content-Type","").split(";")[0].lower() not in ("image/jpeg","image/png","image/webp"):
                raise ValueError("image response rejected")
            size=0
            deadline=time.monotonic()+15
            with path.open("wb") as f:
                for chunk in r.iter_content(65536):
                    size+=len(chunk)
                    if size>MAX_BYTES or time.monotonic()>deadline:
                        raise ValueError("image size or time limit")
                    f.write(chunk)
    # Decode and normalize before invoking Tesseract; reject oversized/decompression bombs.
    from PIL import Image
    Image.MAX_IMAGE_PIXELS=MAX_PIXELS
    with Image.open(path) as im:
        if im.format not in ("JPEG","PNG","WEBP") or im.width*im.height>MAX_PIXELS:
            raise ValueError("image dimensions or format rejected")
        im.thumbnail((2600,2600))
        im.convert("RGB").save(path.with_suffix(".png"),format="PNG")
    return path.with_suffix(".png")

def parse_tsv(value):
    lines={}
    scores=[]
    for row in csv.DictReader(io.StringIO(value),delimiter="\t",quoting=csv.QUOTE_NONE):
        if row.get("level")!="5":
            continue
        word=(row.get("text") or "").strip()
        if not word:
            continue
        conf=float(row["conf"])
        if not 0<=conf<=100:
            continue
        key=tuple(row.get(k,"") for k in ("page_num","block_num","par_num","line_num"))
        lines.setdefault(key,[]).append(word)
        scores.append(conf)
    return "\n".join(" ".join(words) for words in lines.values())[:MAX_TEXT], round(sum(scores)/len(scores),1) if scores else 0.0

def extract_one(url):
    with tempfile.TemporaryDirectory(prefix="gov-ocr-") as tmp:
        path=read_image(url,Path(tmp)/"image.bin")
        proc=subprocess.run(["tesseract",str(path),"stdout","-l","script/Arabic+eng","--oem","1","--psm","6","tsv"],
                            capture_output=True,timeout=22,check=True,env={**os.environ,"OMP_THREAD_LIMIT":"1"})
        if len(proc.stdout)>1_000_000:
            raise ValueError("OCR output limit")
        return parse_tsv(proc.stdout.decode("utf-8",errors="replace"))

def process_review_queue(state,checkpoint,now=None,extract=extract_one):
    """One image per run, resumable across runs; preserve source and original caption."""
    now=now or datetime.now(timezone.utc)
    queue=state.get("government_review_queue",{})
    if not isinstance(queue,dict):
        raise RuntimeError("invalid government review queue")
    if not queue:
        return
    if not shutil.which("tesseract"):
        print("GOVERNMENT_OCR unavailable")
        return
    eligible=[]
    for key,item in queue.items():
        if not isinstance(item,dict) or item.get("review_status") not in ("needs_text_review","ocr_retry","ocr_partial"):
            continue
        images=list(dict.fromkeys(u for u in (item.get("images") or [item.get("image")]) if allowed_image(u)))[:MAX_IMAGES]
        if not images:
            continue
        completed=item.get("ocr_pages",{})
        todo=[(i,u) for i,u in enumerate(images) if str(i) not in completed]
        if not todo:
            continue
        last=item.get("ocr_attempt_at")
        if item.get("review_status")=="ocr_retry" and last and now-datetime.fromisoformat(last)<RETRY:
            continue
        if item.get("ocr_attempts",0)>=6:
            continue
        eligible.append((key,item,todo))
    if not eligible:
        return
    eligible.sort(key=lambda x:(not x[1].get("finance_priority"),x[1].get("fetched_at","")))
    key,item,todo=eligible[0]
    index,url=todo[0]
    item["ocr_attempt_at"]=now.isoformat()
    item["ocr_attempts"]=item.get("ocr_attempts",0)+1
    item["review_status"]="ocr_retry"
    checkpoint()
    try:
        text,confidence=extract(url)
        item.setdefault("ocr_pages",{})[str(index)]={"text":text,"mean_confidence":confidence}
        item["ocr_text"]="\n\n".join(p["text"] for _,p in sorted(item["ocr_pages"].items()))[:MAX_TEXT]
        item["review_status"]="ocr_partial" if len(todo)>1 else "ocr_needs_editor"
        item.pop("ocr_error",None)
    except Exception as exc:
        # Do not log image URLs, raw OCR or third-party exception messages.
        item["ocr_error"]=type(exc).__name__
    checkpoint()
    print("GOVERNMENT_OCR "+json.dumps({"processed":1,"status":item["review_status"],
        "review_pending":len(queue)},ensure_ascii=True))

def review_decision(state,seen,post_id,action,corrected_text=""):
    """Only an explicit editorial decision can promote OCR to the publication queue."""
    queue=state.get("government_review_queue",{})
    item=queue.get(post_id)
    if not isinstance(item,dict):
        raise ValueError("unknown review ID")
    if action=="approve":
        text=corrected_text.strip()
        if not 30<=len(text)<=MAX_TEXT:
            raise ValueError("verified corrected text required (30-12000 characters)")
        # Preserve original metadata; OCR text is never a substitute for editorial verification.
        candidate={k:v for k,v in item.items() if not k.startswith("ocr_") and k!="review_status"}
        candidate.update(content=text,editor_verified_ocr=True,original_caption=item.get("content",""))
        pending=state.setdefault("pending_items",[])
        if post_id not in seen and not any(x.get("id")==post_id for x in pending):
            pending.append(candidate)
    elif action=="reject":
        seen.add(post_id)
    else:
        raise ValueError("invalid review decision")
    del queue[post_id]
