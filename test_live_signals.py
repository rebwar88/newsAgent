import copy
import os
import time
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import requests

import distribution_engine
import live_signals
import main

ENV = {"PAYAM_AGGREGATOR_INGEST_URL": "https://news.example.org/api/v1/agent/news",
       "PAYAM_AGGREGATOR_INGEST_TOKEN": "secret"}


class LiveSignalsTest(unittest.TestCase):
    def setUp(self):
        self.sent, self.status = [], 202
        def post(url, json, headers, **_):
            if isinstance(self.status, Exception):
                raise self.status
            if 200 <= self.status < 300:
                self.sent.extend(copy.deepcopy(json["signals"]))
            self.request = url, headers
            return SimpleNamespace(status_code=self.status)
        recorder = live_signals.Recorder.__init__.__defaults__
        self.patches = [patch.dict(os.environ, ENV), patch.object(live_signals, "FLUSH_SECONDS", 30),
                        patch.object(live_signals.Recorder.__init__, "__defaults__", (recorder[0], post))]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        self.addCleanup(live_signals.finish)

    def kinds(self):
        return [row["kind"] for row in self.sent]

    def test_address_is_derived_only_from_a_safe_news_address(self):
        self.assertEqual(live_signals.signal_endpoint(ENV["PAYAM_AGGREGATOR_INGEST_URL"]),
                         "https://news.example.org/api/v1/agent/signals")
        for bad in ("", None, "http://news.example.org/api/v1/agent/news", "https://u:p@x.org/agent/news",
                    "https://x.org/other", "https://x.org:8443/agent/news"):
            self.assertIsNone(live_signals.signal_endpoint(bad), bad)

    def test_nothing_happens_without_configuration(self):
        with patch.dict(os.environ, {"PAYAM_AGGREGATOR_INGEST_TOKEN": ""}):
            live_signals.start("news")
            with live_signals.checking("a", "rss") as check:
                check.received([{"id": "1"}])
            live_signals.finish()
        self.assertEqual(self.sent, [])

    def test_source_check_reports_each_story_once_and_real_failures(self):
        state = {}
        live_signals.start("news", state)
        row = {"id": "1", "title": "  A \n title "}
        for _ in range(2):
            with live_signals.checking("Rudaw", "kurdish") as check:
                check.received([row])
        with self.assertRaises(requests.HTTPError):
            with live_signals.checking("Blocked", "kurdish"):
                raise requests.HTTPError(response=SimpleNamespace(status_code=403))
        live_signals.finish(state)
        self.assertEqual(self.kinds(), ["run_started", "check_started", "received", "check_finished",
                                        "check_started", "check_finished", "check_started", "check_failed",
                                        "run_finished"])
        self.assertEqual(self.sent[2]["title"], "A title")
        self.assertEqual([self.sent[3]["count"], self.sent[5]["count"]], [1, 0])
        self.assertEqual(self.sent[7]["reason"], "http_403")
        self.assertEqual(len({r["uid"] for r in self.sent}), len(self.sent))
        self.assertEqual(self.request[1]["Authorization"], "Bearer secret")
        # The next round remembers the story.
        live_signals.start("news", state)
        self.assertFalse(live_signals._recorder.is_new("1"))

    def test_lost_connection_keeps_signals_for_the_next_round(self):
        state = {}
        self.status = requests.ConnectionError()
        live_signals.start("news", state)
        live_signals.emit("ready", "1", agent="rss")
        started = time.monotonic()
        live_signals.finish(state)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(len(state["live_signal_backlog"]), 3)
        self.status = 202
        live_signals.start("news", state)
        live_signals.finish(state)
        self.assertEqual(self.kinds(), ["run_started", "ready", "run_finished"] + ["run_started", "run_finished"])
        self.assertNotIn("live_signal_backlog", state)

    def test_missing_page_or_refused_batch_never_blocks(self):
        for status in (404, 422):
            self.status, state = status, {}
            live_signals.start("news", state)
            live_signals.finish(state)
            self.assertNotIn("live_signal_backlog", state)

    def test_long_rounds_are_sent_in_bounded_batches(self):
        live_signals.start("news")
        for n in range(live_signals.BATCH * 2):
            live_signals.emit("ready", str(n))
        live_signals.finish()
        self.assertEqual(len(self.sent), live_signals.BATCH * 2 + 2)

    def test_rejection_is_reported_once_and_registry_is_described(self):
        live_signals.start("news", {}, main.AGENTS)
        for _ in range(2):
            main.live_relevance({"id": "9", "agent_key": "telegram", "content": "x"}, False,
                                "rejected_no_regional_match")
        live_signals.finish()
        self.assertEqual(self.kinds(), ["run_started", "rejected", "run_finished"])
        self.assertEqual(self.sent[1]["reason"], "no_regional_match")
        health = next(a for a in self.sent[0]["detail"]["agents"] if a["key"] == "health")
        self.assertEqual(health["destinations"], ["pna"])

    def test_every_delivery_reports_start_and_real_outcome(self):
        state = {}
        article = {"id": "a1", "agent_key": "government", "content": "x"}
        distribution_engine.enqueue(state, article, {"title": "T", "body": "B"},
                                    ("telegram", "pna", "wordpress"), lambda: None)
        answers = {"telegram": ("delivered", "ok", 0), "pna": ("retry", "connection_not_established", 0),
                   "wordpress": ("manual_review", "http_422", 0)}
        live_signals.start("news")
        distribution_engine.drain_batch(
            state, {d: (lambda job, save, a=a: a) for d, a in answers.items()}, lambda: None)
        live_signals.finish()
        seen = {(r["dest"], r["kind"], r.get("reason")) for r in self.sent if r.get("dest")}
        self.assertEqual(seen, {
            ("telegram", "sending", None), ("telegram", "delivered", None),
            ("pna", "sending", None), ("pna", "send_retry", "connection_not_established"),
            ("wordpress", "sending", None), ("wordpress", "send_failed", "http_422")})
        self.assertTrue(all(r["agent"] == "government" and r["item"] == "a1" for r in self.sent if r.get("dest")))

    def test_telegram_channel_and_feed_failures_are_reported(self):
        live_signals.start("news")
        live_signals.set_agent("telegram")
        with patch.object(main.requests, "get", return_value=SimpleNamespace(status_code=502)):
            self.assertEqual(main.fetch_telegram_public_channel("chan", set()), [])
        with patch.object(main.requests, "get", side_effect=requests.Timeout()):
            self.assertEqual(main.fetch_rss_news(set(), ["https://feed.example.org/rss"]), [])
        live_signals.finish()
        self.assertEqual([(r["source"], r["reason"]) for r in self.sent if r["kind"] == "check_failed"],
                         [("@chan", "http_502"), ("feed.example.org", "Timeout")])

    def test_time_is_utc_with_milliseconds(self):
        live_signals.start("news")
        live_signals.finish()
        at = datetime.fromisoformat(self.sent[0]["at"])
        self.assertLess(abs((datetime.now(timezone.utc) - at).total_seconds()), 5)


if __name__ == "__main__":
    unittest.main()
