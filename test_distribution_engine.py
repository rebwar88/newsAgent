import copy
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from threading import Barrier
from unittest.mock import Mock, patch

import distribution_engine as de
import distribution_transports as dt
import main
import run_and_report

NOW = datetime.now(timezone.utc)


def article(ident="test-1"):
    return {"id": ident, "source": "Test", "source_name": "Test",
            "source_type": "website", "prepared_method": "source",
            "fetched_at": NOW.isoformat(), "content": "raw source body",
            "image": "https://example.org/a.jpg"}


def prepared(size=1500):
    return {"title": "هەواڵی تاقیکردنەوە", "body": ("هەواڵی تاقیکردنەوە لە کوردستان. " * (size // 30 + 1))[:size]}


class DistributionTests(unittest.TestCase):
    def setUp(self):
        self.state = {}
        self.saves = []
        self.save = lambda: self.saves.append(copy.deepcopy(self.state))

    def add(self, ident="test-1", urgent=False, destinations=de.DESTINATIONS, now=NOW):
        self.assertTrue(de.enqueue(self.state, article(ident), prepared(), destinations, self.save, now=now, urgent=urgent))
        return de.queue(self.state)[ident]

    def test_checkpoint_before_network(self):
        self.add()
        def sender(job, progress):
            self.assertEqual(self.saves[-1]["distribution_outbox"]["test-1"]["targets"]["pna"]["status"], "sending")
            return "delivered", "ok", 0
        self.assertTrue(de.dispatch_one(self.state, "test-1", "pna", sender, self.save, now=NOW))

    def test_batch_claims_all_routes_before_any_send(self):
        self.add()
        barrier = Barrier(3, timeout=5)
        def send(status):
            def sender(job, progress):
                initial = self.saves[0]["distribution_outbox"]["test-1"]["targets"]
                # The first durable batch checkpoint is after enqueue, before sends.
                self.assertEqual({k: v["status"] for k, v in self.saves[1]["distribution_outbox"]["test-1"]["targets"].items()},
                                 {k: "sending" for k in de.DESTINATIONS})
                barrier.wait()
                return status, "test", 0
            return sender
        counts = de.drain_batch(self.state, {"telegram": send("uncertain"), "pna": send("delivered"),
                                            "wordpress": send("delivered")}, self.save, seconds=8)
        self.assertEqual(counts, {"telegram": 0, "pna": 1, "wordpress": 1})
        self.assertEqual(len(self.saves), 3)  # enqueue, claim, outcomes
        self.assertEqual(de.summaries(self.state)["telegram"], {"uncertain": 1})

    def test_failure_reason_summary_is_grouped_by_agent_and_destination(self):
        item = article("failed-1")
        item["agent_key"] = "health"
        de.enqueue(self.state, item, prepared(), ("pna", "wordpress"), self.save, now=NOW)
        job = de.queue(self.state)["failed-1"]
        job["targets"]["pna"].update(status="uncertain", reason="http_422_items_0_agent_key")
        job["targets"]["wordpress"].update(status="retry", reason="rate_limited")
        self.assertEqual(
            de.agent_failure_summaries(self.state),
            {"health": {
                "pna": {"uncertain": {"http_422_items_0_agent_key": 1}},
                "wordpress": {"retry": {"rate_limited": 1}},
            }},
        )

    def test_per_agent_delivery_totals_survive_outbox_compaction(self):
        item = article("health-1")
        item["agent_key"] = "health"
        de.enqueue(self.state, item, prepared(), ("pna", "telegram"), self.save, now=NOW)
        de.drain_batch(
            self.state,
            {"pna": lambda *_: ("delivered", "api_acknowledged", 0)},
            self.save,
            seconds=8,
        )
        totals = de.agent_delivery_totals(self.state)
        self.assertEqual(totals["health"]["pna"]["delivered"], 1)
        self.assertEqual(
            de.agent_pending_summaries(self.state),
            {"health": {"telegram": {"queued": 1}}},
        )
        de.dispatch_one(
            self.state, "health-1", "telegram",
            lambda *_: ("delivered", "telegram_acknowledged", 0),
            self.save, now=NOW,
        )
        self.assertEqual(de.agent_delivery_totals(self.state)["health"]["telegram"]["delivered"], 1)
        self.assertEqual(de.compact(self.state, self.save, {"health-1"}), 1)
        self.assertEqual(de.agent_delivery_totals(self.state)["health"]["pna"]["delivered"], 1)

    def test_collection_agent_tagging_preserves_explicit_identity(self):
        rows = [{"id": "one"}, {"id": "two", "agent_key": "health"}]
        self.assertIs(main.tag_agent_items(rows, "telegram"), rows)
        self.assertEqual([row["agent_key"] for row in rows], ["telegram", "health"])

    def test_batch_checkpoint_failure_prevents_all_network(self):
        self.add()
        sender = Mock()
        with self.assertRaises(RuntimeError):
            de.drain_batch(self.state, {d: sender for d in de.DESTINATIONS},
                           Mock(side_effect=RuntimeError("Git CAS unavailable")))
        sender.assert_not_called()

    def test_batch_rate_limit_releases_unattempted_claims(self):
        self.add()
        self.add("test-2")
        blocked = Mock(return_value=("retry", "rate_limited", 120))
        done = Mock(return_value=("delivered", "ok", 0))
        counts = de.drain_batch(self.state, {"telegram": blocked, "pna": done}, self.save, seconds=8)
        self.assertEqual(counts, {"telegram": 0, "pna": 2})
        blocked.assert_called_once()
        self.assertEqual(de.queue(self.state)["test-2"]["targets"]["telegram"]["status"], "queued")
        self.assertEqual(de.queue(self.state)["test-2"]["targets"]["telegram"]["attempts"], 0)

    def test_batch_partial_checkpoint_is_durable_before_second_part(self):
        self.add()
        def sender(job, progress):
            job["article"]["telegram_delivery"] = {"signature": "example", "sent": 1}
            progress()
            self.assertEqual(self.saves[-1]["distribution_outbox"]["test-1"]["article"]["telegram_delivery"]["sent"], 1)
            return "retry", "rate_limited", 60
        de.drain_batch(self.state, {"telegram": sender}, self.save, seconds=8)
        self.assertEqual(len(self.saves), 4)
        self.assertEqual(de.queue(self.state)["test-1"]["targets"]["telegram"]["status"], "retry")

    def test_checkpoint_failure_never_sends(self):
        self.add()
        sender = Mock()
        with self.assertRaises(RuntimeError):
            de.dispatch_one(self.state, "test-1", "telegram", sender, Mock(side_effect=RuntimeError("db unavailable")), now=NOW)
        sender.assert_not_called()

    def test_three_parallel_lanes_and_failure_isolation(self):
        self.add()
        barrier = Barrier(3, timeout=5)
        def sender(status):
            def run(job, progress):
                barrier.wait()
                return status, "test", 0
            return run
        counts = de.drain(self.state, {"telegram": sender("uncertain"), "pna": sender("delivered"),
                                      "wordpress": sender("delivered")}, self.save, seconds=8)
        self.assertEqual(counts, {"telegram": 0, "pna": 1, "wordpress": 1})
        self.assertEqual(de.summaries(self.state)["telegram"], {"uncertain": 1})
        self.assertEqual(de.eligible(self.state, "telegram"), [])
        self.assertEqual(de.compact(self.state, self.save, {"test-1"}), 0)

    def test_rate_limit_pauses_only_one_route(self):
        self.add()
        self.add("test-2")
        de.dispatch_one(self.state, "test-1", "telegram", lambda *_: ("retry", "rate_limited", 120), self.save, now=NOW)
        self.assertEqual(de.eligible(self.state, "telegram"), [])
        self.assertEqual(len(de.eligible(self.state, "pna")), 2)
        next_at = datetime.fromisoformat(de.queue(self.state)["test-1"]["targets"]["telegram"]["next_at"])
        self.assertGreaterEqual(next_at, NOW + timedelta(seconds=119))

    def test_crash_recovery_and_no_blind_retries(self):
        job = self.add()
        job["targets"]["telegram"]["status"] = "sending"
        de.recover(self.state, self.save)
        self.assertEqual(job["targets"]["telegram"]["status"], "uncertain")
        sender = Mock()
        self.assertFalse(de.dispatch_one(self.state, "test-1", "telegram", sender, self.save))
        sender.assert_not_called()

    def test_pna_retries_ambiguous_results_and_others_do_not(self):
        self.add()
        ambiguous = lambda *_: ("uncertain", "ConnectionError", 0)
        de.drain_batch(self.state, {d: ambiguous for d in de.DESTINATIONS}, self.save, seconds=8)
        targets = de.queue(self.state)["test-1"]["targets"]
        self.assertEqual({d: t["status"] for d, t in targets.items()},
                         {"telegram": "uncertain", "pna": "retry", "wordpress": "uncertain"})

    def test_connection_loss_stops_the_pna_lane_until_later(self):
        self.add()
        self.add("test-2")
        sender = Mock(return_value=("uncertain", "ConnectionError", 0))
        de.drain_batch(self.state, {"pna": sender}, self.save, seconds=8)
        sender.assert_called_once()
        self.assertEqual(de.queue(self.state)["test-2"]["targets"]["pna"]["status"], "queued")

    def test_recovery_releases_only_stuck_pna_stories(self):
        job = self.add()
        for target in job["targets"].values():
            target.update(status="uncertain", attempts=1)
        de.recover(self.state, self.save)
        self.assertEqual({d: t["status"] for d, t in job["targets"].items()},
                         {"telegram": "uncertain", "pna": "retry", "wordpress": "uncertain"})
        self.assertEqual(len(de.eligible(self.state, "pna")), 1)

    def test_priority_orders_the_queue_until_a_story_waited_long(self):
        for ident, priority, age in (("health", 2, 10), ("news", 1, 5), ("government", 0, 1), ("old", 2, 50)):
            de.enqueue(self.state, article(ident), prepared(), de.DESTINATIONS, self.save,
                       now=NOW - timedelta(minutes=age), priority=priority)
        self.assertEqual([i for i, _ in de.eligible(self.state, "telegram", NOW)],
                         ["old", "government", "news", "health"])

    def test_one_unsendable_story_does_not_stop_telegram(self):
        self.add()
        self.add("test-2", now=NOW + timedelta(milliseconds=1))
        sender = Mock(side_effect=[("manual_review", "article_exceeds_two_messages", 0), ("delivered", "ok", 0)])
        self.assertEqual(de.drain_batch(self.state, {"telegram": sender}, self.save, seconds=8), {"telegram": 1})

    def test_only_an_unopened_connection_is_safe_to_repeat(self):
        from urllib3.exceptions import MaxRetryError, NewConnectionError, ProtocolError
        job = self.add()
        refused = dt.requests.ConnectionError(MaxRetryError(None, "/", NewConnectionError(None, "refused")))
        dropped = dt.requests.ConnectionError(ProtocolError("Connection aborted."))
        with patch.object(dt.requests, "post", side_effect=[refused, dropped]):
            self.assertEqual(dt.send_json("wordpress", job, "https://example.org/x", "k")[0], "retry")
            self.assertEqual(dt.send_json("wordpress", job, "https://example.org/x", "k")[0], "uncertain")

    def test_urgent_priority_and_receipts(self):
        self.add("ordinary")
        self.add("urgent", urgent=True, now=NOW + timedelta(seconds=1))
        self.assertEqual(de.eligible(self.state, "pna", NOW + timedelta(seconds=2))[0][0], "urgent")
        self.assertFalse(de.enqueue(self.state, article("ordinary"), prepared(), de.DESTINATIONS, self.save))
        for dest in de.DESTINATIONS:
            de.dispatch_one(self.state, "ordinary", dest, lambda *_: ("delivered", "ok", 0), self.save)
        self.assertEqual(de.compact(self.state, self.save, set()), 0)
        self.assertEqual(de.compact(self.state, self.save, {"ordinary"}), 1)
        self.assertEqual(self.state["distribution_receipts"][0]["id"], "ordinary")
        self.assertNotIn("prepared", self.state["distribution_receipts"][0])

    def test_full_body_for_non_telegram_destinations(self):
        self.add()
        job = de.queue(self.state)["test-1"]
        job["prepared"] = prepared(12000)
        job["article"]["agent_key"] = "international"
        self.assertEqual(dt.pna_payload(job)["items"][0]["content"], job["prepared"]["body"])
        self.assertEqual(dt.pna_payload(job)["items"][0]["agent_key"], "international")
        self.assertEqual(dt.wordpress_payload(job)["body"], job["prepared"]["body"])
        self.assertNotIn("content", job["article"])

    def test_json_acknowledgments_and_timeout(self):
        job = self.add()
        endpoint = "https://example.org/ingest"
        with patch.object(dt.requests, "post") as post:
            post.return_value = Mock(status_code=200, headers={}, json=Mock(return_value={"accepted": 1}))
            self.assertEqual(dt.send_json("pna", job, endpoint, "secret")[0], "delivered")
            self.assertEqual(post.call_args.kwargs["headers"]["Idempotency-Key"], "test-1")
            self.assertFalse(post.call_args.kwargs["allow_redirects"])
            post.return_value.json.return_value = {}
            self.assertEqual(dt.send_json("wordpress", job, endpoint, "secret")[0], "uncertain")
            post.return_value.json.return_value = {"success": True, "post_id": 10}
            self.assertEqual(dt.send_json("wordpress", job, endpoint, "secret")[0], "delivered")
            post.return_value.status_code = 422
            post.return_value.json.return_value = {
                "message": "The given data was invalid.",
                "errors": {"items.0.agent_key": ["The agent key field is invalid."]},
            }
            rejected = dt.send_json("pna", job, endpoint, "secret")
            self.assertEqual(rejected[:2], ("manual_review", "http_422_items_0_agent_key"))
            post.side_effect = dt.requests.ReadTimeout()
            self.assertEqual(dt.send_json("pna", job, endpoint, "secret")[0], "uncertain")
            post.side_effect = dt.requests.ConnectTimeout()
            self.assertEqual(dt.send_json("wordpress", job, endpoint, "secret")[0], "retry")

    def test_telegram_long_story_resumes_only_second_part(self):
        job = self.add()
        job["prepared"] = prepared(5500)
        calls, statuses = [], iter(["ok", "rate_limited", "ok"])
        def post(method, data, files=None, timeout=40, result_meta=None):
            calls.append((method, data))
            status = next(statuses)
            if status == "ok":
                result_meta["message_ids"] = [len(calls)]
            else:
                result_meta["retry_after"] = 60
            return status
        with patch.multiple(main, TELEGRAM_BOT_TOKEN="fake", TELEGRAM_CHAT_ID="fake"), patch.object(main, "post_telegram", side_effect=post):
            first = main.independent_telegram_sender(job, self.save)
            self.assertEqual(first[0], "retry")
            self.assertEqual(job["article"]["telegram_delivery"]["sent"], 1)
            second = main.independent_telegram_sender(job, self.save)
        self.assertEqual(second[0], "delivered")
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[1][1]["text"], calls[2][1]["text"])
        self.assertNotEqual(calls[0][1]["text"], calls[2][1]["text"])

    def test_telegram_media_caption_not_sent_twice(self):
        job = self.add()
        calls, statuses = [], iter(["ok", "rate_limited", "ok"])
        def post(method, data, files=None, timeout=40, result_meta=None):
            calls.append(method)
            status = next(statuses)
            if status == "ok":
                result_meta["message_ids"] = [len(calls)]
            else:
                result_meta["retry_after"] = 60
            return status
        with patch.multiple(main, TELEGRAM_BOT_TOKEN="fake", TELEGRAM_CHAT_ID="fake"), patch.object(main, "post_telegram", side_effect=post), patch.object(main, "download_image", return_value=(b"fake", "image/jpeg")):
            self.assertEqual(main.independent_telegram_sender(job, self.save)[0], "retry")
            self.assertTrue(job["article"]["telegram_media_sent"])
            self.assertEqual(main.independent_telegram_sender(job, self.save)[0], "delivered")
        self.assertEqual(calls, ["sendPhoto", "sendMessage", "sendMessage"])

    def test_private_summary_excludes_article_data(self):
        log = ('Found 12 new items.\n'
               'DISTRIBUTION_COUNTS {"telegram": 1, "pna": 2}\n'
               'DISTRIBUTION_RESULT pna delivered agent=health reason=api_acknowledged\n'
               'DISTRIBUTION_RESULT pna manual_review agent=health reason=http_422_items_0_agent_key\n'
               'DISTRIBUTION_AGENT_DELIVERED {"health": {"pna": {"delivered": 3}}}\n'
               'secret title and postgres://password\nDuplicate of an already published story\n')
        result = run_and_report.private_summary(log)
        self.assertIn("Found 12", result)
        self.assertIn("DISTRIBUTION_COUNTS", result)
        self.assertIn("DISTRIBUTION_RESULT pna delivered agent=health", result)
        self.assertIn("reason=http_422_items_0_agent_key", result)
        self.assertIn("DISTRIBUTION_AGENT_DELIVERED", result)
        self.assertNotIn("password", result)
        self.assertNotIn("Duplicate", result)

    def test_main_preparation_enqueues_without_live_sends(self):
        item = article()
        item["title"] = "هەواڵی عێراق و کوردستان"
        item["content"] = "هەواڵی تاقیکردنەوەی عێراق و کوردستان. " * 60
        store = Mock()
        store.state = {}
        store.seen = set()
        checked = prepared()
        deliveries = []

        def drain_with_test_senders(state, seen_ids, seconds=60, max_per_destination=None):
            senders = {
                dest: (lambda job, progress, route=dest:
                       (deliveries.append((route, job["article"]["id"], job["article"].get("agent_key"))) or "delivered",
                        "mock_ack", 0))
                for dest in de.DESTINATIONS
            }
            counts = de.drain_batch(
                state, senders, store.durable_checkpoint,
                max_per_destination=max_per_destination or 10, seconds=seconds,
            )
            de.compact(state, store.durable_checkpoint, seen_ids)
            return counts

        with patch.multiple(main, PRIVATE_STORE=store, INDEPENDENT_DISTRIBUTION=True,
                            PUBLISH_ENABLED=True, AGGREGATOR_SYNC_ONLY=False, TELEGRAM_CHANNELS=[]), \
                patch.object(main, "fetch_krg_finance", return_value=[]), \
                patch.object(main, "fetch_telegram_public_channel", return_value=[]), \
                patch.object(main, "fetch_rss_news", return_value=[item]), \
                patch.object(main, "fetch_international_news", return_value=[]), \
                patch.object(main, "fetch_kurdish_news", return_value=[]), \
                patch.object(main, "collect_configured_agent", return_value=[]), \
                patch.object(main, "fetch_facebook_via_apify", return_value=[]), \
                patch.object(main, "gemini_slot_available", return_value=False), \
                patch.object(main, "rewrite_with_openrouter", return_value=checked), \
                patch.object(main, "validate_ai_news", return_value=checked), \
                patch.object(main.editorial, "assess_relevance", return_value={"regional_match": True, "topics": ["iraq"]}), \
                patch.object(main.editorial, "find_duplicate", return_value=None), \
                patch.object(main.editorial, "remember"), \
                patch.object(main, "run_distribution", side_effect=drain_with_test_senders) as drain, \
                patch.object(main, "send_to_telegram") as telegram, \
                patch.object(main, "send_news_to_dashboard") as wordpress, \
                patch.object(main, "sync_pending_aggregator_news") as pna:
            # Exercise collection -> preparation -> durable outbox -> all three
            # independent delivery lanes, with network senders replaced by ACK stubs.
            with patch.dict(os.environ, {"NEWS_TRANSLATION_ONLY": "false"}):
                main.run_agent()
            # Start of the round, after the quick sources, and at the end.
            self.assertEqual(drain.call_count, 3)
            self.assertEqual(drain.call_args_list[1].kwargs["max_per_destination"]["telegram"], 0)
            telegram.assert_not_called()
            wordpress.assert_not_called()
            pna.assert_not_called()
        self.assertEqual(store.state["pending_items"], [])
        self.assertEqual(store.seen, {"test-1"})
        self.assertEqual(set(deliveries), {(dest, "test-1", "news_collection") for dest in de.DESTINATIONS})
        self.assertEqual(store.state["distribution_outbox"], {})
        receipt = store.state["distribution_receipts"][-1]
        self.assertEqual({k: v["status"] for k, v in receipt["targets"].items()},
                         {dest: "delivered" for dest in de.DESTINATIONS})

    def test_private_mode_no_json_key_fails_closed(self):
        with patch.multiple(main, PUBLISH_ENABLED=True, AGGREGATOR_SYNC_ONLY=False, INDEPENDENT_DISTRIBUTION=True), patch.dict(os.environ, {"NEWSAGENT_JSON_KEY": ""}), patch.object(main, "run_agent") as run:
            with self.assertRaises(RuntimeError):
                main.main()
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
