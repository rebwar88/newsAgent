import os
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch
import government_delivery as gd


@patch.dict(os.environ, {"TELEGRAM_CHAT_ID":"123"})
class Delivery(unittest.TestCase):
    def setUp(self):
        self.row = dict(id="gov-tg:mofiraq/5850",link="https://t.me/mofiraq/5850",
          source_name="Finance",source_published_at=datetime.now(timezone.utc).isoformat(),
          government_official=True)
        self.store = Mock(state={"pending_items":[self.row]},seen=set())
        self.api = [{"id":1},{"id":123,"type":"channel"},{"can_post_messages":True}]

    def run_alert(self, ids, replies, live=True):
        with patch.object(gd,"published_or_queued",return_value=ids), patch.object(
            gd,"telegram",side_effect=self.api+replies) as call:
            gd.deliver(self.store,live)
            return call.call_count

    def test_prior(self):
        self.assertEqual(self.run_alert({"4c260e709d351f66dd80bce2f9d7f6a1"},[]),3)
        self.assertIn(self.row["id"],self.store.state["government_overlap"])

    def test_receipt(self):
        self.assertEqual(self.run_alert(set(),[],False),3)
        self.assertEqual(self.run_alert(set(),[{"message_id":9,"chat":{"id":123}}]),4)
        self.assertEqual(self.run_alert(set(),[]),3)
        self.assertIn(self.row["id"],self.store.seen)

    def test_unknown(self):
        with self.assertRaises(RuntimeError):
            self.run_alert(set(),[None])
        self.assertEqual(self.run_alert(set(),[]),3)

    def test_rejected(self):
        with self.assertRaises(RuntimeError):
            self.run_alert(set(),[False])
        self.assertFalse(self.store.state["government_receipts"])

    def test_source(self):
        self.row["link"]="https://t.me/example/1"
        self.assertEqual(self.run_alert(set(),[]),3)
