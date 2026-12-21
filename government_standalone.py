"""Dedicated government collector. No general news state or publishing."""
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import patch

from cryptography.fernet import Fernet
from government_agent import fetch_government_news, registry, flag
from government_ocr import process_review_queue, review_decision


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
    status = store.state.get("government_apify_health", {}).get("status")
    if status != "ok":
        raise RuntimeError("Government collection not confirmed; see health status")
    if previous == store.state.get("government_last_apify_at"):
        print("Government cooldown active")
    process_review_queue(store.state, store.durable_checkpoint)
    print("Government inbox size", len(store.state["pending_items"]))


def self_test():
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
            assert post.call_count == 1
            assert store.state["government_apify_budget"]["day_cents"] == 1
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


def main():
    action = os.getenv("GOV_ACTION", "test")
    if action == "test":
        self_test()
        return
    if action == "collect" and not (flag("GOVERNMENT_APIFY_AUTHORIZED") and
            flag("GOVERNMENT_AGENT_ENABLED") and os.getenv("GOVERNMENT_APIFY_TOKEN")):
        raise RuntimeError("Missing government activation or credential")
    key = os.environ["GOVERNMENT_STATE_KEY"]
    store = isolated_storage().GitJsonState(key, bootstrap=action == "collect")
    try:
        if action == "collect":
            collect(store)
        elif action == "list":
            from government_review_admin import list_private
            list_private(store.state)
        elif action == "inbox":
            from government_review_admin import list_private
            items = store.state["pending_items"]
            list_private({"government_review_queue": {row["id"]:row for row in items}})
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
    finally:
        if not store.failed:
            store.release()
        store.close()


if __name__ == "__main__":
    main()
