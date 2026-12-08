"""Real Git storage tests against isolated local repositories; no live API."""
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography.fernet import Fernet
import json_state as js


class GitJsonStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.remote = self.base / "remote.git"
        self.repo = self.base / "checkout"
        self.repo.mkdir()
        subprocess.run(["git", "init", "--bare", str(self.remote)], check=True, capture_output=True)
        self.git("init", "-b", "main")
        self.git("config", "user.name", "CI test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("remote", "add", "origin", str(self.remote))
        (self.repo / "publication_state.json").write_text(json.dumps({"pending_items": [{"id": "old", "content": "private-story-marker"}]}))
        (self.repo / "seen_urls.json").write_text(json.dumps(["seen-old"]))
        self.git("add", ".")
        self.git("commit", "-m", "legacy test fixture")
        self.git("push", "origin", "main")
        self.main = self.git("rev-parse", "HEAD").strip()
        self.key = Fernet.generate_key()
        self.clock = datetime.now(timezone.utc)

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], stderr=subprocess.PIPE).decode()

    def remote_git(self, *args):
        return subprocess.check_output(["git", "--git-dir", str(self.remote), *args], stderr=subprocess.PIPE)

    def open(self, bootstrap=False, key=None):
        return js.GitJsonState(key or self.key, bootstrap=bootstrap, root=self.repo, now=lambda: self.clock)

    def test_explicit_bootstrap_and_encrypted_roundtrip(self):
        with self.assertRaises(js.CheckpointError):
            self.open()
        first = self.open(True)
        first.state["pending_items"][0]["content"] = "new-private-story-marker"
        first.seen.add("seen-new")
        first.checkpoint()
        first.release()
        names = self.remote_git("ls-tree", "--name-only", js.STATE_REF).decode().splitlines()
        self.assertEqual(set(names), {"control.enc", "state.enc", "seen.enc",
                                       "previous-control.enc", "previous-state.enc", "previous-seen.enc"})
        for name in names:
            blob = self.remote_git("show", js.STATE_REF + ":" + name)
            self.assertNotIn(b"private-story-marker", blob)
            self.assertNotIn(b"seen-new", blob)
        self.assertEqual(self.remote_git("rev-parse", "refs/heads/main").decode().strip(), self.main)
        self.assertEqual(self.remote_git("rev-list", "--count", js.STATE_REF).strip(), b"1")
        reopened = self.open()
        self.assertEqual(reopened.seen, {"seen-old", "seen-new"})
        self.assertEqual(reopened.state["pending_items"][0]["content"], "new-private-story-marker")
        reopened.release()
        self.assertEqual(json.loads((self.repo / "seen_urls.json").read_text()), ["seen-old"])

    def test_lease_prevents_second_worker_and_expired_owner(self):
        first = self.open(True)
        with self.assertRaises(js.LeaseBusy):
            self.open()
        self.clock += timedelta(seconds=js.LEASE_SECONDS + 1)
        second = self.open()
        with self.assertRaises(js.CheckpointError):
            first.durable_checkpoint()
        second.release()

    def test_wrong_key_fails_without_overwrite(self):
        first = self.open(True)
        first.release()
        ref = self.remote_git("rev-parse", js.STATE_REF)
        with self.assertRaises(js.CheckpointError):
            self.open(key=Fernet.generate_key())
        self.assertEqual(self.remote_git("rev-parse", js.STATE_REF), ref)

    def test_stale_compare_and_swap_fails_closed(self):
        first = self.open(True)
        old = first.head
        first.durable_checkpoint()
        current = first.head
        self.assertNotEqual(old, current)
        first.head = old  # simulate stale writer's local view
        with self.assertRaises(js.CheckpointError):
            first.durable_checkpoint()
        self.assertEqual(self.remote_git("rev-parse", js.STATE_REF).decode().strip(), current)
        with self.assertRaises(js.CheckpointError):
            first.checkpoint()

    def test_legacy_inflight_migration_blocked(self):
        (self.repo / "publication_state.json").write_text(json.dumps({"pending_items": [{"id": "old", "progress": {"stage": "delivery_failed"}}]}))
        with self.assertRaises(js.CheckpointError):
            self.open(True)
        result = subprocess.run(["git", "--git-dir", str(self.remote), "show-ref", "--verify", js.STATE_REF], capture_output=True)
        self.assertNotEqual(result.returncode, 0)

    def test_unchanged_payloads_reuse_encrypted_blobs(self):
        first = self.open(True)
        old = first.parts.copy()
        first.durable_checkpoint()
        self.assertEqual(first.parts["state"], old["state"])
        self.assertEqual(first.parts["seen"], old["seen"])
        self.assertNotEqual(first.parts["control"], old["control"])
        first.release()


if __name__ == "__main__":
    unittest.main()
