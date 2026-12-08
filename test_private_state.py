import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from private_state import PrivateStateStore


@unittest.skipUnless(os.getenv("NEWSAGENT_TEST_DATABASE_URL"), "ephemeral PostgreSQL not configured")
class PrivateStateTests(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.conninfo import conninfo_to_dict
        self.dsn = os.environ["NEWSAGENT_TEST_DATABASE_URL"]
        settings = conninfo_to_dict(self.dsn)
        # Never run destructive fixture cleanup against an actual deployment.
        self.assertIn(settings.get("host"), ("localhost", "127.0.0.1"))
        self.assertEqual(settings.get("dbname"), "newsagent_test")
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute("DROP TABLE IF EXISTS newsagent_checkpoint")
        self.tmp = tempfile.TemporaryDirectory()
        self.old_cwd = os.getcwd()
        os.chdir(self.tmp.name)
        Path("publication_state.json").write_text(json.dumps({"pending_items": [{"id": "queued"}]}))
        Path("seen_urls.json").write_text(json.dumps(["existing"]))

    def tearDown(self):
        os.chdir(self.old_cwd)
        self.tmp.cleanup()

    def test_bootstrap_is_explicit(self):
        with patch.dict(os.environ, {"NEWSAGENT_DB_BOOTSTRAP": "false"}):
            with self.assertRaises(RuntimeError):
                PrivateStateStore(self.dsn)

    def test_reopen_checkpoint_and_exclusive_lock(self):
        with patch.dict(os.environ, {"NEWSAGENT_DB_BOOTSTRAP": "true"}):
            store = PrivateStateStore(self.dsn)
            try:
                self.assertEqual(store.seen, {"existing"})
                self.assertEqual(store.state["pending_items"][0]["id"], "queued")
                store.seen.add("new")
                store.state["pending_items"] = []
                store.checkpoint()
                with self.assertRaises(RuntimeError):
                    PrivateStateStore(self.dsn)
            finally:
                store.close()
        with patch.dict(os.environ, {"NEWSAGENT_DB_BOOTSTRAP": "false"}):
            reopened = PrivateStateStore(self.dsn)
            try:
                self.assertEqual(reopened.seen, {"existing", "new"})
                self.assertEqual(reopened.state["pending_items"], [])
                self.assertEqual(json.loads(Path("seen_urls.json").read_text()), ["existing"])
            finally:
                reopened.close()

    def test_legacy_unconfirmed_delivery_blocks_bootstrap(self):
        Path("publication_state.json").write_text(json.dumps({"pending_items": [{"id": "old", "progress": {"stage": "delivery_failed"}}]}))
        with patch.dict(os.environ, {"NEWSAGENT_DB_BOOTSTRAP": "true"}):
            with self.assertRaises(RuntimeError):
                PrivateStateStore(self.dsn)


if __name__ == "__main__":
    unittest.main()
