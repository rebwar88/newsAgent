"""Short attributed alerts for agencies whose article text we may not read. Network calls mocked."""
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import Mock, patch

import feedparser
import headline_alerts
import international_sources as intl
import main

NOW = datetime(2026, 12, 27, 16, tzinfo=timezone.utc)
HEADLINE = "Iraq signs border security agreement with Syria after weeks of talks"
SORANI = "عێراق دوای چەند هەفتەیەک لە گفتوگۆ ڕێککەوتنی ئاسایشی سنوور لەگەڵ سووریا واژۆ دەکات"


def spec(name):
    return next(s for s in intl.SOURCES if s["name"] == name)


def entry(title=HEADLINE, hours=0, source="Reuters", href="https://www.reuters.com"):
    return feedparser.FeedParserDict(
        title=f"{title} - {source}", link="https://news.google.com/rss/articles/" + str(abs(hash(title))),
        source=feedparser.FeedParserDict(href=href, title=source),
        published_parsed=(NOW - timedelta(hours=hours)).utctimetuple())


def alert(ident="intl:a", title=HEADLINE, name="Reuters"):
    return {"id": ident, "source": "وێبسایتی نێودەوڵەتی", "source_type": "website", "source_name": name,
            "title": title, "content": title, "link": "https://news.google.com/rss/articles/" + ident[5:],
            "international_source": True, "headline_alert": True, "agent_key": "international",
            "topics": ["iraq"], "fetched_at": datetime.now(timezone.utc).isoformat()}


class DiscoveryTests(unittest.TestCase):
    def collect(self, items, state=None):
        rows = {name: [intl._item(e, spec(name), NOW) for e in found] for name, found in items.items()}
        with patch.object(intl, "_fetch_source", side_effect=lambda s, now, seen: [
                r for r in rows.get(s["name"], []) if r]):
            return intl.fetch_international_news(set(), NOW, {} if state is None else state)

    def test_reuters_headline_becomes_an_alert(self):
        (item,) = self.collect({"Reuters": [entry()]})
        self.assertTrue(item["headline_alert"])
        self.assertEqual((item["source_name"], item["title"]), ("Reuters", HEADLINE))
        self.assertTrue(item["link"].startswith("https://news.google.com/"))

    def test_other_index_only_publishers_stay_out(self):
        found = entry(source="Financial Times", href="https://www.ft.com")
        self.assertEqual(self.collect({"Financial Times": [found]}), [])

    def test_old_headline_is_not_an_alert_and_takes_no_place(self):
        self.assertIsNone(intl._item(entry(hours=4), spec("Reuters"), NOW))
        self.assertIsNotNone(intl._item(entry(hours=2), spec("Reuters"), NOW))

    def test_index_label_that_differs_from_our_name_is_removed(self):
        item = intl._item(entry(source="CNN International", href="https://edition.cnn.com"), spec("CNN"), NOW)
        self.assertEqual(item["title"], HEADLINE)

    def test_newest_headlines_come_first_when_the_index_is_unsorted(self):
        rows = [entry(f"Iraq announces security measure number {n}", hours=h) for n, h in enumerate((2, 2, 2, 2, 0))]
        with patch.object(intl.requests, "get", return_value=Mock(status_code=200, content=b"x")), \
             patch.object(intl.feedparser, "parse", return_value=Mock(entries=rows)):
            found = intl._fetch_feed_url(spec("Reuters"), "https://news.google.com/rss", NOW, set())
        self.assertEqual(found[0]["title"], "Iraq announces security measure number 4")

    def test_waiting_alert_is_not_collected_again(self):
        (item,) = self.collect({"Reuters": [entry()]})
        self.assertEqual(self.collect({"Reuters": [entry()]}, intl.international_snapshot(
            {"pending_items": [item]})), [])

    def test_alert_feeds_ask_the_index_for_recent_hours(self):
        self.assertIn("reuters.com%2Fworld%2Fmiddle-east+when%3A6h", spec("Reuters")["feed"])
        for feed in (spec("Reuters")["fallback_feed"], spec("CNN")["feed"]):
            self.assertIn("when%3A6h", feed)

    def test_afp_fact_check_pages_are_not_news_alerts(self):
        found = entry(source="AFP Fact Check", href="https://factcheck.afp.com")
        self.assertEqual(self.collect({"AFP": [found]}), [])


class PreparationTests(unittest.TestCase):
    def prepare(self, items, state=None, translation=SORANI):
        state = state if state is not None else {}
        state["pending_items"] = list(items)
        sent = []
        def enqueue(state, item, prepared, destinations, checkpoint, **_):
            sent.append((item, prepared, tuple(destinations)))
            checkpoint()
            return True
        with patch.object(main, "INDEPENDENT_DISTRIBUTION", True), \
             patch.object(main, "PRIVATE_STORE", Mock()), \
             patch.object(main, "save_publication_state"), patch.object(main, "save_seen_ids"), \
             patch.object(main, "translate_to_sorani", side_effect=lambda text: translation), \
             patch.object(main.distribution, "enqueue", side_effect=enqueue):
            main.prepare_pending(state, set(), state["pending_items"], main.PreparationRun(main.time.monotonic()))
        return sent, state

    def test_alert_names_the_agency_and_goes_to_pna_only(self):
        ((item, prepared, destinations),), _ = self.prepare([alert()])
        self.assertEqual(destinations, ("pna",))
        self.assertEqual(prepared["title"], "ڕۆیتەرز: " + SORANI)
        self.assertIn(SORANI, prepared["body"])
        self.assertIn("ڕۆیتەرز", prepared["body"])
        self.assertIn("تەنها ناونیشان", prepared["body"])

    def test_untranslated_alert_is_held(self):
        sent, state = self.prepare([alert()], translation=HEADLINE)
        self.assertEqual(sent, [])
        self.assertEqual(len(state["pending_items"]), 1)

    def test_same_headline_from_a_second_agency_is_left_out(self):
        sent, _ = self.prepare([alert(), alert("intl:b", name="CNN")])
        self.assertEqual(len(sent), 1)

    def test_story_that_already_arrived_in_full_gets_no_alert(self):
        state = {}
        main.editorial.remember(state, main.editorial.fingerprint(
            SORANI + "\nوەزارەتی ناوخۆ ڕایگەیاند کە لایەنەکان لەسەر هەموو خاڵەکان ڕێککەوتوون.", "final"), "final", SORANI)
        sent, state = self.prepare([alert()], state)
        self.assertEqual((sent, state["pending_items"]), ([], []))

    def test_alert_never_blocks_the_full_story(self):
        _, state = self.prepare([alert()])
        full = {**alert("tg1"), "source_type": "telegram", "title": "", "content": SORANI + ". " + SORANI}
        full.pop("international_source"), full.pop("headline_alert")
        sent, _ = self.prepare([full], state)
        self.assertEqual(len(sent), 1)
        self.assertIn("telegram", sent[0][2])

    def test_full_stories_are_prepared_before_alerts(self):
        full = {"id": "x", "source": "وێبسایت", "content": "دەق", "topics": ["iraq"]}
        self.assertEqual(main.choose_pending([alert(), full], {}, set())["id"], "x")

    def test_without_separate_delivery_queues_an_alert_never_reaches_telegram(self):
        state = {"pending_items": [alert()]}
        with patch.object(main, "INDEPENDENT_DISTRIBUTION", False), \
             patch.object(main, "save_publication_state"), patch.object(main, "save_seen_ids"), \
             patch.object(main, "translate_to_sorani", return_value=SORANI), \
             patch.object(main, "sync_pending_aggregator_news"), \
             patch.object(main, "send_news_to_dashboard") as dashboard, \
             patch.object(main, "send_to_telegram", return_value=True) as telegram:
            main.prepare_pending(state, set(), state["pending_items"], main.PreparationRun(main.time.monotonic()))
        telegram.assert_not_called()
        dashboard.assert_not_called()

    def test_unknown_publisher_keeps_its_own_name(self):
        self.assertEqual(headline_alerts.compose("Example", "ناونیشان")["title"], "Example: ناونیشان")


if __name__ == "__main__":
    unittest.main()
