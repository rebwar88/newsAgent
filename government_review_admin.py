"""Private newsroom review administration. Run under the shared publication lease."""
import io
import json
import os
import requests
from json_state import GitJsonState
from government_ocr import review_decision

def list_private(state):
    token=os.getenv("TELEGRAM_BOT_TOKEN","")
    chat=os.getenv("TELEGRAM_LOG_CHAT_ID","")
    if not token or not chat or chat==os.getenv("TELEGRAM_CHAT_ID",""):
        raise RuntimeError("distinct private log chat required")
    rows=list(state.get("government_review_queue",{}).values())
    rows.sort(key=lambda x:(not x.get("finance_priority"),x.get("fetched_at","")))
    # Do not send raw text to public CI logs/artifacts. A restricted log group is required.
    report=json.dumps(rows[:20],ensure_ascii=False,indent=2).encode("utf-8")
    try:
        r=requests.post("https://api.telegram.org/bot"+token+"/sendDocument",
            data={"chat_id":chat,"caption":"Government notices for editorial review (up to 20; OCR is unverified)."},
            files={"document":("government-review.json",io.BytesIO(report),"application/json")},
            timeout=20,allow_redirects=False)
        if not r.ok or r.json().get("ok") is not True:
            raise RuntimeError("private review delivery rejected")
    except (requests.RequestException,ValueError):
        raise RuntimeError("private review delivery failed") from None
    print("Government review report delivered; pending:",len(rows))

def main():
    if os.getenv("INDEPENDENT_DISTRIBUTION_ENABLED","").lower()!="true":
        raise RuntimeError("Encrypted mode required")
    store=GitJsonState(os.getenv("NEWSAGENT_JSON_KEY",""),bootstrap=False)
    try:
        action=os.getenv("GOV_REVIEW_ACTION","list")
        if action=="list":
            list_private(store.state)
        else:
            review_decision(store.state,store.seen,os.getenv("GOV_REVIEW_ID",""),action,os.getenv("GOV_REVIEW_TEXT",""))
            store.durable_checkpoint()
            print("Government editorial decision saved.")
        store.release()
    finally:
        store.close()
if __name__=="__main__":
    main()
