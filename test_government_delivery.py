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

    def test_hashtags(self):
        body = gd.alert(self.row, datetime.now(timezone.utc))
        self.assertTrue(body.startswith("#ڕاگەیەندراوی_حکومی #حکومەتی_عێراق\n"))
        self.assertIn(self.row["link"], body)
        self.run_alert(set(),[{"message_id":11,"chat":{"id":123}}])
        self.assertEqual(self.store.state["government_receipts"][self.row["id"]]["government_region"],"Iraq")

    def test_backfill(self):
        from government_tags import classify, filtered
        krg = dict(government_official=True,source_page="https://www.facebook.com/MOF.KRG",topics=["official-finance"])
        other = dict(government_official=False)
        state = {"pending_items":[other], "government_review_queue":{"a":krg,"b":self.row},
                 "government_overlap":{"c":dict(government_official=True,link="https://gov.krd/mofe/activities/")}}
        for _ in range(2):
            self.assertEqual(classify(state),{"KRG":2,"Iraq":1,"other":0})
        self.assertEqual(krg["topics"],["official-finance","official-government"])
        self.assertEqual(krg["tags"],["ڕاگەیەندراوی_حکومی","حکومەتی_هەرێم"])
        self.assertNotIn("tags",other)
        self.assertEqual(list(filtered(state,"Iraq")["government_review_queue"]),["b"])
        self.assertEqual(list(filtered(state,"KRG")["government_review_queue"]),["a"])
        self.assertEqual(len(filtered(state,"all")["government_review_queue"]),2)
