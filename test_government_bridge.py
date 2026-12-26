import json
import os
import tempfile
import subprocess
import unittest
from datetime import datetime, timezone
from unittest.mock import patch, Mock
from cryptography.fernet import Fernet
import main
import government_bridge as bridge
from government_standalone import isolated_storage, report_new_posts


class Bridge(unittest.TestCase):
    def test_workflow_is_told_only_about_new_posts(self):
        state = {"pending_items": [{"id": "old"}, {"id": "new"}]}
        for before, expected in (({"old"}, "new_posts=true\n"), ({"old", "new", "gone"}, "new_posts=false\n")):
            with tempfile.NamedTemporaryFile("r") as output, patch.dict(os.environ, {"GITHUB_OUTPUT": output.name}):
                report_new_posts(before, state)
                self.assertEqual(output.read(), expected)

    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.item = dict(id="gov-tg:mofiraq/5850", source="Finance", source_type="telegram",
            source_name="Finance", link="https://t.me/mofiraq/5850", content="public statement",
            government_official=True, collector="government_direct", finance_priority=True,
            source_published_at=self.now.isoformat())
        self.state = {"pending_items":[self.item]}
        self.uid = "4c260e709d351f66dd80bce2f9d7f6a1"

    def test_pipeline(self):
        row, = bridge.candidates(self.state,set(),[],self.now)
        self.assertEqual(row["id"],self.uid)
        self.assertIn("#حکومەتی_عێراق",main.publication_credit(row))
        self.assertEqual(bridge.fields(row)["government_region"],"Iraq")
        self.assertEqual(main.merge_pending({},[row,dict(row)],set()),[row])
        self.assertFalse(bridge.candidates(self.state,set(),[row],self.now))
        self.assertFalse(bridge.candidates(self.state,{self.uid},[],self.now))
        store=Mock(state=self.state,seen=set())
        bridge.reconcile(store,set())
        self.assertTrue(self.state["pending_items"])
        bridge.reconcile(store,{self.uid})
        self.assertFalse(self.state["pending_items"])

    def test_review_and_uncertain_held(self):
        for field in ("government_review_queue","government_receipts"):
            state = dict(self.state,**{field:{self.item["id"]:{}}})
            self.assertEqual(bridge.candidates(state,set(),[],self.now),[])

    def test_encrypted_snapshot(self):
        storage=isolated_storage()
        key=Fernet.generate_key()
        with tempfile.TemporaryDirectory() as root:
            subprocess.run(["git","init","-q",root],check=True)
            subprocess.run(["git","-C",root,"remote","add","origin",root],check=True)
            store=storage.GitJsonState(key,bootstrap=True,root=root)
            store.state.update(self.state)
            store.release()
            reader=storage.GitJsonState(key,root=root,read_only=True)
            self.assertEqual(reader.state,self.state)
            self.assertEqual(reader.remote_head(),store.head)
            self.assertTrue(reader.closed)

    def test_legacy_work_is_sealed(self):
        row, = bridge.candidates(self.state,set(),[],self.now)
        state={"pending_items":[row],"dashboard_sync_pending":[{"id":row["id"],"item":row}],
               "aggregator_sync_pending":[row]}
        with patch.dict(os.environ,GOVERNMENT_STATE_KEY=Fernet.generate_key().decode()):
            envelope=bridge.protect(state)
            self.assertNotIn("public statement",json.dumps(envelope))
            self.assertEqual(bridge.protect(envelope,True),state)
