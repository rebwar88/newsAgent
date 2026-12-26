"""Dedicated government collector. No general news state or publishing."""
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import tempfile
from unittest.mock import patch

from cryptography.fernet import Fernet
from government_agent import fetch_government_news, registry, release_waiting, flag
from government_tags import classify, filtered
from government_ocr import process_review_queue, review_decision
import live_signals


def isolated_storage():
    # Private module instance so the normal worker's ref and bootstrap never change.
    spec = importlib.util.spec_from_file_location(
        "government_storage", Path(__file__).with_name("json_state.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.STATE_BRANCH = "government-statements-state-v1"
    module.STATE_REF = "refs/heads/" + module.STATE_BRANCH
    module.legacy_snapshot = lambda root: ({"pending_items": []}, [])
    return module


def collect(store):
    if len(store.state["pending_items"]) >= 1992:
        raise RuntimeError("Review government inbox before further intake")
    previous = store.state.get("government_last_apify_at")
    fetch_government_news(store.seen, store.state, store.durable_checkpoint)
    checked = store.state.get("government_apify_health", {})
    if checked.get("status") == "ok" and checked.get("lane") == "fast" and previous != store.state.get("government_last_apify_at"):
        # The other pages take their turn in the same intake.
        fetch_government_news(store.seen, store.state, store.durable_checkpoint)
    status = store.state.get("government_apify_health", {}).get("status")
    if status == "budget_limit":
        # Expected late on a busy day; public and Telegram checks go on and the ledger resets daily.
        print("Government paid collection paused by its budget cap")
    elif status != "ok":
        raise RuntimeError("Government collection not confirmed; see health status")
    if previous == store.state.get("government_last_apify_at"):
        print("Government cooldown active")
    process_review_queue(store.state, store.durable_checkpoint)
    print("Government inbox size", len(store.state["pending_items"]))


def self_test():
    from government_public import parse_page
    import json
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    source = {"url":"https://www.facebook.com/testpage","name":"test","finance_priority":True}
    post = {"@type":"SocialMediaPosting","author":{"url":source["url"]},"url":source["url"]+"/posts/123",
            "datePublished":now.isoformat(),"text":"Official statement with enough public content."}
    def parsed():
        tag = '<script type="application/ld+json">'+json.dumps(post)+'</script>'
        return list(parse_page(tag,"page:testpage",source,now))
    assert parsed()[0][0]=="news"
    post["author"]["url"]="https://www.facebook.com/different"
    assert not parsed()
    storage = isolated_storage()
    assert len(registry()) >= 40
    with tempfile.TemporaryDirectory() as root:
        subprocess.run(["git", "init", "-q", root], check=True)
        subprocess.run(["git", "-C", root, "remote", "add", "origin", root], check=True)
        key = Fernet.generate_key()
        store = storage.GitJsonState(key, bootstrap=True, root=root)
        assert store.state == {"pending_items": []}
        with patch.dict(os.environ, {"GOVERNMENT_AGENT_ENABLED":"true",
                "GOVERNMENT_APIFY_AUTHORIZED":"true", "GOVERNMENT_APIFY_TOKEN":"dummy"}), \
                patch("government_agent.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.json.return_value = []
            collect(store)
            store.release()
            store = storage.GitJsonState(key, root=root)
            collect(store)
            assert post.call_count == 2  # fixed pages, then the rotation
            collect(store)
            assert post.call_count == 2  # both cool down
            assert store.state["government_apify_budget"]["day_cents"] == 0  # empty answers are free
            store.release()
        refs = subprocess.check_output(["git","-C",root,"for-each-ref","--format=%(refname)","refs/heads"])
        assert refs.decode().splitlines() == [storage.STATE_REF]
        try:
            storage.GitJsonState(Fernet.generate_key(), root=root)
        except storage.CheckpointError:
            pass
        else:
            raise AssertionError("wrong key accepted")
    print("Government-only checkpoint, budget and cooldown verified")


def already_posted(item, pending):
    """The same statement is often on the office's Facebook page before it is on its site."""
    def plain(text):
        return re.sub(r"[\W_]+", "", text or "")
    title, body = plain(item["title"]), plain(item["content"])[:80]
    texts = [plain((row.get("title") or "") + (row.get("content") or "")) for row in pending if row["id"] != item["id"]]
    return any((len(title) >= 25 and title in text) or (len(body) >= 60 and body in text) for text in texts)


def direct(store):
    import re
    import requests
    from bs4 import BeautifulSoup
    from datetime import datetime, timezone, timedelta
    from government_agent import DIRECT_CHANNELS, official_statement
    from finance_sources import fetch_krg_finance, fetch_krg_sites, IRAQ_NAME
    from government_delivery import legacy_id

    pending = store.state["pending_items"]
    known = store.seen.union(row["id"] for row in pending)
    now = datetime.now(timezone.utc)
    added = 0
    readable = 0
    for channel, name in (*DIRECT_CHANNELS, ("mofiraq", IRAQ_NAME)):
        with live_signals.checking("@" + channel, "government") as check:
            try:
                res = requests.get("https://t.me/s/" + channel, timeout=(5,12),
                                   headers={"User-Agent":"Mozilla/5.0"}, allow_redirects=False)
                res.raise_for_status()
            except requests.RequestException as exc:
                print("GOV_SOURCE", channel, "unavailable")
                check.fail(type(exc).__name__)
                continue
            rows = BeautifulSoup(res.content, "html.parser", from_encoding="utf-8").select(".tgme_widget_message[data-post]")
            recent = matched = parsed = 0
            for row in rows:
                ref = row["data-post"]
                if not re.fullmatch(re.escape(channel) + r"/[0-9]+", ref, re.I):
                    continue
                try:
                    posted = datetime.fromisoformat(row.select_one("time[datetime]")["datetime"].replace("Z","+00:00"))
                    age = now - posted
                except (ValueError,KeyError,TypeError):
                    continue
                parsed += 1
                if not timedelta(0) <= age <= timedelta(hours=48):
                    continue
                recent += 1
                node = row.select_one(".tgme_widget_message_text")
                body = node.get_text("\n",strip=True) if node else ""
                if len(body)<30 or (channel!="mofiraq" and not official_statement(body)):
                    continue
                matched += 1
                uid = "gov-tg:" + ref.lower()
                if uid in known:
                    continue
                if len(pending)>=1992:
                    raise RuntimeError("Government inbox full")
                pending.append(dict(id=uid, source_name=name, source=name, source_type="telegram",
                    government_official=True, collector="government_direct", finance_priority=channel=="mofiraq",
                    content=body, title="", link="https://t.me/"+ref, fetched_at=now.isoformat(),
                    source_published_at=posted.isoformat()))
                check.received([pending[-1]], ident=legacy_id)
                known.add(uid)
                added += 1
                print("GOV_NEW", "https://t.me/"+ref, posted.isoformat())
            readable += bool(parsed)
            print("GOV_SOURCE", channel, "parsed",parsed,"recent",recent,"matched",matched)
    for item in [*fetch_krg_finance(known,now), *fetch_krg_sites(known,now)]:
        if already_posted(item, pending):
            continue
        if item["id"] not in known and len(pending)<1992:
            pending.append(item)
            known.add(item["id"])
            added += 1
            print("GOV_NEW",item["link"],item["source_published_at"])
    store.durable_checkpoint()
    print("GOV_DIRECT added",added,"readable_channels",readable,"inbox",len(pending))
    if not readable and not added:
        raise RuntimeError("No readable Telegram channels; coverage unknown")


def report_new_posts(before, state):
    """Tell the workflow whether a delivery round is worth starting now."""
    added = {row["id"] for row in state["pending_items"]} - before
    target = os.getenv("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8") as output:
            output.write("new_posts=" + ("true" if added else "false") + "\n")
    return len(added)


def main():
    action = os.getenv("GOV_ACTION", "test")
    if action == "test":
        self_test()
        return
    if action == "collect" and not (flag("GOVERNMENT_APIFY_AUTHORIZED") and
            flag("GOVERNMENT_AGENT_ENABLED") and os.getenv("GOVERNMENT_APIFY_TOKEN")):
        raise RuntimeError("Missing government activation or credential")
    key = os.environ["GOVERNMENT_STATE_KEY"]
    store = isolated_storage().GitJsonState(key, bootstrap=action in ("collect","direct"))
    failed = True
    before = {row["id"] for row in store.state["pending_items"]}
    if action in ("collect", "direct"):
        live_signals.start("government")
        live_signals.set_agent("government")
    try:
        classify(store.state)
        selected = os.getenv("GOV_REGION", "all")
        if action == "collect":
            collect(store)
        elif action == "direct":
            import json
            from datetime import datetime, timezone
            from government_bridge import reconcile
            from government_public import scan
            errors = []
            release_waiting(store.state, store.seen, datetime.now(timezone.utc))
            store.durable_checkpoint()
            for task in (direct, scan):
                try:
                    task(store)
                except Exception as exc:
                    if store.failed:
                        raise
                    errors.append(task.__name__)
                    print("GOV_CHECK_FAILED",task.__name__,type(exc).__name__)
            if not flag("INDEPENDENT_DISTRIBUTION_ENABLED"):
                reconcile(store, set(json.loads(Path("seen_urls.json").read_text())))
            print("Government intake staged for newsAgent; no direct publishing")
            if errors:
                raise RuntimeError("Incomplete government checks: "+",".join(errors))
        elif action == "overlap":
            from government_review_admin import list_private
            list_private(filtered({"government_review_queue":store.state.get("government_overlap",{})}, selected))
        elif action == "list":
            from government_review_admin import list_private
            list_private(filtered(store.state, selected))
        elif action == "inbox":
            from government_review_admin import list_private
            items = store.state["pending_items"]
            list_private(filtered({"government_review_queue": {row["id"]:row for row in items}}, selected))
        elif action == "acknowledge":
            item_id = os.environ["GOV_REVIEW_ID"]
            items = store.state["pending_items"]
            row = next(row for row in items if row["id"] == item_id)
            store.seen.add(item_id)
            items.remove(row)
        elif action in ("approve", "reject"):
            review_decision(store.state, store.seen, os.environ["GOV_REVIEW_ID"],
                            action, os.getenv("GOV_REVIEW_TEXT", ""))
        else:
            raise ValueError("Unknown action")
        failed = False
    finally:
        live_signals.finish(failed=failed)
        if not store.failed:
            print("GOV_TAGS", classify(store.state))
            store.release()
            if action in ("collect", "direct"):
                # Only after release: the posts must be stored before a round reads them.
                report_new_posts(before, store.state)
        store.close()


if __name__ == "__main__":
    main()
