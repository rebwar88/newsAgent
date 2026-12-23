from datetime import datetime, timedelta, timezone
import os
import tempfile
import unittest
from unittest.mock import patch, Mock

import main
import run_and_report


class ReliabilityTests(unittest.TestCase):
    def setUp(self):
        # Reliability tests must never fetch live international feeds.
        # The international collector has its own mocked tests and live smoke check.
        patcher = patch.object(main, "fetch_international_news", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_dashboard_sync_payload_uses_first_image_without_name_error(self):
        item = {
            "id": "telegram:123",
            "image": "",
            "images": ["https://cdn.example.org/first.jpg", "https://cdn.example.org/second.jpg"],
        }
        prepared = {"title": "سەردێڕ", "body": "دەقی هەواڵ"}
        response = Mock(status_code=201)
        with patch.object(main, "DASHBOARD_NEWS_API_URL", "https://example.org/wp-json/wm/v1/telegram-news"), \
             patch.object(main, "DASHBOARD_NEWS_API_KEY", "secret"), \
             patch.object(main.requests, "post", return_value=response) as post:
            self.assertTrue(main.send_news_to_dashboard(item, prepared))
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["image_url"], "https://cdn.example.org/first.jpg")
        self.assertEqual(len(payload["media"]), 2)

    def test_dashboard_sync_payload_handles_no_images(self):
        item = {"id": "telegram:124"}
        prepared = {"title": "سەردێڕ", "body": "دەقی هەواڵ"}
        response = Mock(status_code=201)
        with patch.object(main, "DASHBOARD_NEWS_API_URL", "https://example.org/wp-json/wm/v1/telegram-news"), \
             patch.object(main, "DASHBOARD_NEWS_API_KEY", "secret"), \
             patch.object(main.requests, "post", return_value=response) as post:
            self.assertTrue(main.send_news_to_dashboard(item, prepared))
        self.assertEqual(post.call_args.kwargs["json"]["image_url"], "")
        self.assertEqual(post.call_args.kwargs["json"]["media"], [])

    def test_dashboard_sync_keeps_every_album_image_and_video(self):
        item = {
            "image": "https://cdn.example.org/one.jpg",
            "images": [
                "https://cdn.example.org/one.jpg",
                "https://cdn.example.org/two.jpg",
                "https://cdn.example.org/three.jpg",
            ],
            "video": "https://cdn.example.org/news.mp4",
        }
        media = main.dashboard_media_items(item, "هەواڵی تاقیکردنەوە")
        self.assertEqual([entry["type"] for entry in media], ["image", "image", "image", "video"])
        self.assertEqual(len({entry["url"] for entry in media}), 4)
        self.assertTrue(all(entry["alt"] == "هەواڵی تاقیکردنەوە" for entry in media))

    def test_dashboard_sync_ignores_non_https_media(self):
        item = {
            "image": "http://cdn.example.org/one.jpg",
            "images": ["javascript:alert(1)", "https://cdn.example.org/valid.jpg"],
            "video": "http://cdn.example.org/news.mp4",
        }
        media = main.dashboard_media_items(item, "هەواڵی تاقیکردنەوە")
        self.assertEqual(media, [{
            "type": "image",
            "url": "https://cdn.example.org/valid.jpg",
            "alt": "هەواڵی تاقیکردنەوە",
        }])

    def test_openrouter_requires_key(self):
        with patch.object(main, "OPENROUTER_API_KEY", None):
            with patch.object(main.requests, "post") as post:
                self.assertIsNone(main.rewrite_with_openrouter("sample"))
                post.assert_not_called()

    def test_openrouter_success_sorani(self):
        payload = {"choices": [{"message": {"content": '{"title":"هەواڵێکی نوێ لە هەولێر", "body":"ئەمڕۆ لە هەولێر هەواڵێکی نوێ ڕاگەیەندرا. بەرپرسان ڕوونیان کردەوە کە ڕووداوەکە لەژێر چاودێریدایە و وردەکارییەکان دواتر بڵاو دەکرێنەوە."}'}}]}
        with patch.object(main, "OPENROUTER_API_KEY", "test"), patch.object(main, "OPENROUTER_MODELS", ["openrouter/free"]):
            with patch.object(main.requests, "post", return_value=Mock(ok=True, json=lambda: payload)) as post:
                result = main.rewrite_with_openrouter("خبر جدید")
                self.assertIsNotNone(result)
                self.assertIn("هەواڵ", result["title"])
                self.assertEqual(post.call_count, 1)

    def test_openrouter_rejects_untranslated_persian(self):
        payload = {"choices": [{"message": {"content": '{"title":"خبر فوری از تهران", "body":"مقامات امروز اعلام کردند که جلسه مهمی درباره وضعیت منطقه برگزار شده است و جزئیات بیشتری به زودی منتشر خواهد شد."}'}}]}
        with patch.object(main, "OPENROUTER_API_KEY", "test"), patch.object(main, "OPENROUTER_MODELS", ["openrouter/free"]):
            with patch.object(main.requests, "post", return_value=Mock(ok=True, json=lambda: payload)):
                self.assertIsNone(main.rewrite_with_openrouter("خبر جدید"))

    def test_gemini_prepared_article_selected_first(self):
        articles = [
            {"id": "fallback", "source": "a", "content": "text"},
            {"id": "gemini", "source": "b", "content": "text", "prepared_method": "gemini"},
        ]
        self.assertEqual(main.choose_pending(articles, {}, set())["id"], "gemini")

    def test_publishing_disabled_by_default(self):
        with patch.object(main, "PUBLISH_ENABLED", False), patch.object(main, "fetch_rss_news") as fetch:
            main.main()
            fetch.assert_not_called()

    def test_missing_gemini_key_never_returns_raw_news(self):
        with patch.object(main, "GEMINI_API_KEY", None):
            self.assertIsNone(main.rewrite_with_gemini("This is unverified raw source text"))

    def test_failed_telegram_delivery_returns_false(self):
        with patch.object(main, "TELEGRAM_BOT_TOKEN", "dummy"), patch.object(main, "TELEGRAM_CHAT_ID", "dummy"):
            with patch.object(main.requests, "post", return_value=Mock(status_code=200, json=lambda: {"ok": False})):
                self.assertFalse(main.send_to_telegram("News item", "https://example.com"))

    def test_failed_delivery_is_backed_off_without_blocking_other_items(self):
        now = datetime.now(timezone.utc)
        failed = {"id": "failed", "source": "a", "progress": {}}
        other = {"id": "other", "source": "b", "progress": {}}
        state = {"pending_items": [failed, other]}
        delay = main.schedule_delivery_retry(failed, state, now)
        self.assertEqual(delay, 60)
        self.assertEqual(failed["progress"]["delivery_attempts"], 1)
        self.assertGreater(datetime.fromisoformat(failed["progress"]["eligible_at"]), now)
        self.assertEqual(main.choose_pending([failed, other], state, set(), now)["id"], "other")

    def test_delivery_retry_backoff_grows_and_is_bounded(self):
        now = datetime.now(timezone.utc)
        item = {"id": "failed", "progress": {}}
        state = {}
        self.assertEqual([main.schedule_delivery_retry(item, state, now) for _ in range(7)],
                         [60, 120, 300, 600, 1800, 1800, 1800])

    def test_expired_delivery_backoff_makes_item_eligible_again(self):
        now = datetime.now(timezone.utc)
        failed = {"id": "failed", "progress": {"eligible_at": (now - timedelta(seconds=1)).isoformat()}}
        self.assertEqual(main.choose_pending([failed], {}, set(), now)["id"], "failed")

    def test_delivery_failure_is_detected_for_legacy_telegram(self):
        self.assertTrue(run_and_report.has_delivery_failure(
            "Telegram publication failed; keeping item for retry."
        ))
        retry_line = "Telegram publication failed; item retained for retry in 60s. Continuing with other queued stories."
        self.assertTrue(run_and_report.has_delivery_failure(retry_line))
        self.assertIn(retry_line, run_and_report.private_summary(retry_line))
        wordpress_line = "WordPress news sync failed safely (Timeout); queueing retry."
        self.assertIn(wordpress_line, run_and_report.private_summary(wordpress_line))
        self.assertFalse(run_and_report.has_delivery_failure("Completed run. Processed 0 articles."))

    def test_delivery_failure_is_detected_for_independent_destinations(self):
        failed = run_and_report.has_delivery_failure
        line = "DISTRIBUTION_RESULT {} {} agent=health reason=x\n".format
        self.assertTrue(failed(line("wordpress", "uncertain") + line("wordpress", "delivered")))
        self.assertTrue(failed(line("telegram", "manual_review")))
        self.assertTrue(failed(line("pna", "retry")))
        # A retried story is not a failed run while its destination still works.
        self.assertFalse(failed(line("pna", "retry") + line("pna", "delivered")))
        # Stories blocked in earlier runs do not fail a run that delivered normally.
        self.assertFalse(failed('DISTRIBUTION_PENDING {"wordpress":{"uncertain":10}}\n' + line("pna", "delivered")))
        self.assertTrue(failed("AGENT_CONFIG_ERROR agent_9_invalid_agent_key"))

    def test_failed_delivery_not_marked_seen(self):
        item = {"id": "story-1", "source": "test", "content": "This is a long enough test article for rewriting.", "link": ""}
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(main, "SEEN_FILE", os.path.join(folder, "seen.json")), patch.object(main, "PUBLISH_STATE_FILE", os.path.join(folder, "state.json")):
                with patch.object(main, "PUBLISH_ENABLED", True), patch.object(main, "RSS_FEEDS", []):
                    with patch.object(main, "TELEGRAM_CHANNELS", []), patch.object(main, "fetch_rss_news", return_value=[item]):
                        with patch.object(main, "rewrite_with_gemini", return_value="Rewritten news"):
                            with patch.object(main, "send_to_telegram", return_value=False):
                                main.main()
                                self.assertEqual(main.load_seen_ids(), set())

    def test_corrupt_seen_file_blocks_publication(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "seen.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write("not valid json")
            with patch.object(main, "SEEN_FILE", path), patch.object(main, "PUBLISH_STATE_FILE", os.path.join(folder, "state.json")), patch.object(main, "PUBLISH_ENABLED", True):
                with self.assertRaises(RuntimeError):
                    main.main()


    EN = "Iran says it is ready for talks with European countries over its nuclear programme and all related issues today."
    CKB = "ئێران ڕایگەیاند کە ئامادەیە بۆ دانوستان لەگەڵ وڵاتانی ئەوروپا دەربارەی پرۆگرامی ناوکی و هەموو پرسە پەیوەندیدارەکان لە ئەمڕۆدا."

    def _resp(self, text, ok=True):
        return Mock(ok=ok, status_code=200 if ok else 503, json=lambda: [[[text, "src", None, None, 1]], None, "en"])

    def test_english_news_is_translated_when_gemini_unavailable(self):
        with patch.object(main.requests, "post", return_value=self._resp(self.CKB)):
            result = main.translate_without_gemini({"title": "", "content": self.EN})
        self.assertIsNotNone(result)
        self.assertGreaterEqual(len(result["body"]), 60)
        self.assertNotRegex(result["title"] + result["body"], r"[A-Za-z]{4,}")

    def test_translation_service_failure_skips_item(self):
        with patch.object(main.requests, "post", return_value=self._resp("", ok=False)), patch.object(main.time, "sleep"):
            self.assertIsNone(main.translate_without_gemini({"title": "", "content": self.EN}))

    def test_untranslated_output_is_rejected(self):
        with patch.object(main.requests, "post", return_value=self._resp(self.EN)):
            self.assertIsNone(main.translate_without_gemini({"title": "", "content": self.EN}))

    def test_translation_fallback_can_be_disabled(self):
        with patch.object(main, "TRANSLATE_FALLBACK_ENABLED", False), patch.object(main.requests, "post") as post:
            self.assertIsNone(main.translate_without_gemini({"title": "", "content": self.EN}))
            post.assert_not_called()

    def test_english_item_published_via_translation_when_gemini_fails(self):
        item = {"id": "en-1", "source": "test", "title": "", "content": self.EN, "link": ""}
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(main, "SEEN_FILE", os.path.join(folder, "seen.json")), patch.object(main, "PUBLISH_STATE_FILE", os.path.join(folder, "state.json")):
                with patch.object(main, "PUBLISH_ENABLED", True), patch.object(main, "TELEGRAM_CHANNELS", []), \
                     patch.object(main, "fetch_rss_news", return_value=[item]), \
                     patch.object(main, "fetch_krg_finance", return_value=[]), \
                     patch.object(main, "fetch_telegram_public_channel", return_value=[]), \
                     patch.object(main, "fetch_direct_government", return_value=[]), \
                     patch.object(main, "fetch_kurdish_news", return_value=[]), \
                     patch.object(main, "fetch_facebook_via_apify", return_value=[]), \
                     patch.object(main.government_bridge, "receive", return_value=[]), \
                     patch.object(main, "MAX_POSTS_PER_RUN", 1), patch.object(main.time, "sleep"):
                    with patch.object(main, "rewrite_with_gemini", return_value=None), patch.object(main.requests, "post", return_value=self._resp(self.CKB)):
                        with patch.object(main, "send_to_telegram", return_value=True) as send:
                            main.main()
                            send.assert_called_once()
                            self.assertEqual(main.load_seen_ids(), {"en-1"})


    def test_extracts_photo_from_telegram_preview_html(self):
        from bs4 import BeautifulSoup
        html_doc = '<div class="tgme_widget_message"><a class="tgme_widget_message_photo_wrap" style="width:800px;background-image:url(\'https://cdn.example.org/file/a.jpg\')"></a></div>'
        msg = BeautifulSoup(html_doc, "html.parser").find("div")
        self.assertEqual(main.extract_telegram_image(msg), "https://cdn.example.org/file/a.jpg")
        self.assertEqual(main.extract_telegram_image(BeautifulSoup("<div></div>", "html.parser").find("div")), "")

    def _tg_ok(self):
        return Mock(ok=True, status_code=200, json=lambda: {"ok": True})

    def _send_with_image(self, message, post_results):
        image = Mock(ok=True, status_code=200, headers={"Content-Type": "image/jpeg"}, content=b"x" * 5000)
        with patch.object(main, "TELEGRAM_BOT_TOKEN", "t"), patch.object(main, "TELEGRAM_CHAT_ID", "c"):
            with patch.object(main.requests, "get", return_value=image), patch.object(main.requests, "post", side_effect=post_results) as post:
                result = main.send_to_telegram(message, image_url="https://cdn.example.org/a.jpg")
        return result, [c.args[0].rsplit("/", 1)[-1] for c in post.call_args_list]

    def test_long_telegram_article_sends_exactly_two_complete_text_messages(self):
        import html as _html
        title = "هەواڵێکی گرنگ لە عێراق و ئێران"
        body = ("هەواڵی سەرەکی و وردەکارییەکانی سەرچاوە بە تەواوی پارێزراونە. " * 115).strip()
        source = "سەرچاوە: France 24 https://www.france24.com/en/middle-east/iran-report"
        original = {"title": title, "body": body}
        saved = {}
        checkpoints = []
        with patch.object(main, "TELEGRAM_BOT_TOKEN", "test"), patch.object(main, "TELEGRAM_CHAT_ID", "test"):
            with patch.object(main.requests, "post", side_effect=[self._tg_ok(), self._tg_ok()]) as post:
                result = main.send_to_telegram(
                    original, source_label=source, delivery_state=saved,
                    on_part_confirmed=lambda: checkpoints.append(saved["telegram_delivery"]["sent"]))
        self.assertTrue(result)
        self.assertEqual(original["body"], body)
        self.assertEqual(checkpoints, [1, 2])
        self.assertEqual(saved["telegram_delivery"]["sent"], 2)
        self.assertEqual([call.args[0].rsplit("/", 1)[-1] for call in post.call_args_list],
                         ["sendMessage", "sendMessage"])
        parts = [call.kwargs["json"]["text"] for call in post.call_args_list]
        self.assertTrue(all(len(part) <= 4000 for part in parts))
        self.assertTrue(all("parse_mode" in call.kwargs["json"] for call in post.call_args_list))
        self.assertIn("بەشی یەکەم", parts[0])
        self.assertIn("بەشی 2", parts[1])
        self.assertNotIn(source, parts[0])
        self.assertIn(source, _html.unescape(parts[1]))
        self.assertEqual(main.split_long_telegram_article(title, body, source), tuple(parts))

    def test_long_telegram_second_part_retries_without_repeating_first(self):
        body = ("ئێمە زانیارییەکانی ئەو هەواڵە لە بەرپرسانی پەیوەندیدارەوە وەرگرتووە. " * 110)
        msg = {"title": "هەواڵێکی سەرەکی لە ناوچەکە", "body": body}
        expected_parts = main.split_long_telegram_article(msg["title"], body)
        saved = {}
        flood = Mock(ok=False, status_code=429,
                     json=lambda: {"description": "Too Many Requests"})
        with patch.object(main, "TELEGRAM_BOT_TOKEN", "t"), patch.object(main, "TELEGRAM_CHAT_ID", "c"):
            with patch.object(main.requests, "post", side_effect=[self._tg_ok(), flood]) as post:
                self.assertFalse(main.send_to_telegram(msg, delivery_state=saved))
                self.assertEqual(post.call_count, 2)
        self.assertEqual(saved["telegram_delivery"]["sent"], 1)
        with patch.object(main, "TELEGRAM_BOT_TOKEN", "t"), patch.object(main, "TELEGRAM_CHAT_ID", "c"):
            with patch.object(main.requests, "post", side_effect=[self._tg_ok() for _ in expected_parts[1:]]) as post:
                self.assertTrue(main.send_to_telegram(msg, delivery_state=saved))
                self.assertEqual(post.call_count, len(expected_parts) - 1)
                self.assertIn("بەشی 2", post.call_args_list[0].kwargs["json"]["text"])
        self.assertEqual(saved["telegram_delivery"]["sent"], len(expected_parts))

    def test_news_longer_than_two_telegram_limits_is_delivered_in_complete_parts(self):
        message = {"title": "هەواڵێکی درێژ", "body": "دەقی درێژ لە بابەتەکە. " * 700}
        expected_parts = main.split_long_telegram_article(message["title"], message["body"])
        self.assertGreater(len(expected_parts), 2)
        with patch.object(main, "TELEGRAM_BOT_TOKEN", "t"), patch.object(main, "TELEGRAM_CHAT_ID", "c"):
            with patch.object(main.requests, "post", side_effect=[self._tg_ok() for _ in expected_parts]) as post:
                self.assertTrue(main.send_to_telegram(message))
                self.assertEqual(post.call_count, len(expected_parts))
                self.assertTrue(all(len(call.kwargs["json"]["text"]) <= 4000 for call in post.call_args_list))

    def test_prepared_long_body_remains_unchanged_for_other_systems(self):
        body = "ئەو هەواڵە گرنگە بە تەواوی پێویستە لە ئارشیفی گشتی بپارێزرێت. " * 100
        news = {"title": "ڕووداوێکی گرنگ لە عێراق", "body": body}
        with patch.object(main, "TELEGRAM_BOT_TOKEN", "t"), patch.object(main, "TELEGRAM_CHAT_ID", "c"):
            with patch.object(main.requests, "post", side_effect=[self._tg_ok(), self._tg_ok()]):
                self.assertTrue(main.send_to_telegram(news))
        self.assertEqual(news["body"], body)
        self.assertEqual(news["title"], "ڕووداوێکی گرنگ لە عێراق")
        item = {"id": "test:long-1", "source_name": "France 24 Arabic"}
        with patch.object(main, "DASHBOARD_NEWS_API_URL", "https://example.org/wp-json/test"), patch.object(
                main, "DASHBOARD_NEWS_API_KEY", "test-key"), patch.object(
                main.requests, "post", return_value=Mock(status_code=201)) as post:
            self.assertTrue(main.send_news_to_dashboard(item, news))
            sent = post.call_args.kwargs["json"]
        self.assertEqual(sent["body"], body.strip())  # Existing archive behavior normalizes trailing whitespace

    def test_multipart_news_is_kept_and_selected_first_after_retry(self):
        now = datetime.now(timezone.utc)
        old = (now - timedelta(hours=8)).isoformat()
        multipart = {
            "id": "story:incomplete", "source": "test", "content": "Complete news source",
            "telegram_delivery": {"signature": "abc", "sent": 1},
            "progress": {"received_at": old, "stage": "delivery_failed"}
        }
        other = {"id": "story:new", "source": "test", "content": "Different news"}
        state = {"pending_items": [other, multipart]}
        self.assertEqual(main.prune_pending(state, set(), now), 0)
        self.assertEqual(main.choose_pending(state["pending_items"], {}, set())["id"], "story:incomplete")

    def test_short_article_sent_as_photo_with_caption(self):
        result, calls = self._send_with_image({"title": "سەردێڕی تاقیکردنەوە", "body": "دەقی کورت"}, [self._tg_ok()])
        self.assertTrue(result)
        self.assertEqual(calls, ["sendPhoto"])

    def test_long_article_sends_photo_then_text(self):
        result, calls = self._send_with_image({"title": "سەردێڕی تاقیکردنەوە", "body": "ب" * 1500}, [self._tg_ok(), self._tg_ok()])
        self.assertTrue(result)
        self.assertEqual(calls, ["sendPhoto", "sendMessage"])

    def test_rejected_photo_falls_back_to_text(self):
        bad = Mock(ok=False, status_code=400, json=lambda: {"ok": False, "description": "bad image"})
        result, calls = self._send_with_image({"title": "سەردێڕی تاقیکردنەوە", "body": "دەقی کورت"}, [bad, self._tg_ok()])
        self.assertTrue(result)
        self.assertEqual(calls, ["sendPhoto", "sendMessage"])

    def test_non_image_download_is_ignored(self):
        page = Mock(ok=True, status_code=200, headers={"Content-Type": "text/html"}, content=b"x" * 5000)
        with patch.object(main.requests, "get", return_value=page):
            self.assertIsNone(main.download_image("https://example.org/a"))


    def test_extracts_small_video_url(self):
        from bs4 import BeautifulSoup
        msg = BeautifulSoup('<div><video class="tgme_widget_message_video" src="https://cdn.example.org/v.mp4"></video></div>', "html.parser").find("div")
        self.assertEqual(main.extract_telegram_video(msg), "https://cdn.example.org/v.mp4")
        self.assertEqual(main.extract_telegram_video(BeautifulSoup("<div></div>", "html.parser").find("div")), "")

    def test_video_is_uploaded_with_sendvideo(self):
        video = Mock(ok=True, status_code=200, headers={"Content-Type": "video/mp4"}, iter_content=lambda chunk_size: [b"v" * 5000])
        with patch.object(main, "TELEGRAM_BOT_TOKEN", "t"), patch.object(main, "TELEGRAM_CHAT_ID", "c"):
            with patch.object(main.requests, "get", return_value=video), patch.object(main.requests, "post", return_value=self._tg_ok()) as post:
                result = main.send_to_telegram({"title": "سەردێڕی تاقیکردنەوە", "body": "دەقی کورت"}, video_url="https://cdn.example.org/v.mp4")
        self.assertTrue(result)
        self.assertTrue(post.call_args.args[0].endswith("/sendVideo"))

    def test_oversized_video_is_skipped(self):
        big = Mock(ok=True, status_code=200, headers={"Content-Type": "video/mp4"}, iter_content=lambda chunk_size: [b"v" * 30_000_000, b"v" * 30_000_000])
        with patch.object(main.requests, "get", return_value=big):
            self.assertIsNone(main.download_video("https://cdn.example.org/v.mp4"))


    def test_extracts_video_from_telegram_preview_html(self):
        from bs4 import BeautifulSoup
        doc = '<div class="m"><video class="tgme_widget_message_video js-message_video" src="https://cdn.example.org/v.mp4"></video></div>'
        self.assertEqual(main.extract_telegram_video(BeautifulSoup(doc, "html.parser").find("div")), "https://cdn.example.org/v.mp4")
        self.assertEqual(main.extract_telegram_video(BeautifulSoup("<div></div>", "html.parser").find("div")), "")

    def _video_response(self, size=6000, ctype="video/mp4", length=None):
        headers = {"Content-Type": ctype}
        if length is not None:
            headers["Content-Length"] = str(length)
        return Mock(ok=True, status_code=200, headers=headers, iter_content=lambda n: iter([b"v" * size]))

    def test_video_is_sent_with_sendvideo(self):
        with patch.object(main, "TELEGRAM_BOT_TOKEN", "t"), patch.object(main, "TELEGRAM_CHAT_ID", "c"):
            with patch.object(main.requests, "get", return_value=self._video_response()), patch.object(main.requests, "post", side_effect=[self._tg_ok()]) as post:
                result = main.send_to_telegram({"title": "سەردێڕی تاقیکردنەوە", "body": "دەقی کورت"}, video_url="https://cdn.example.org/v.mp4")
        self.assertTrue(result)
        self.assertEqual([c.args[0].rsplit("/", 1)[-1] for c in post.call_args_list], ["sendVideo"])

    def test_oversized_video_falls_back_to_photo(self):
        def fake_get(url, **kwargs):
            if url.endswith(".mp4"):
                return self._video_response(length=60_000_000)
            return Mock(ok=True, status_code=200, headers={"Content-Type": "image/jpeg"}, content=b"x" * 5000)
        with patch.object(main, "TELEGRAM_BOT_TOKEN", "t"), patch.object(main, "TELEGRAM_CHAT_ID", "c"):
            with patch.object(main.requests, "get", side_effect=fake_get), patch.object(main.requests, "post", side_effect=[self._tg_ok()]) as post:
                result = main.send_to_telegram({"title": "سەردێڕی تاقیکردنەوە", "body": "دەقی کورت"}, image_url="https://cdn.example.org/a.jpg", video_url="https://cdn.example.org/v.mp4")
        self.assertTrue(result)
        self.assertEqual([c.args[0].rsplit("/", 1)[-1] for c in post.call_args_list], ["sendPhoto"])

    def test_video_over_limit_without_content_length_is_dropped(self):
        big = Mock(ok=True, status_code=200, headers={"Content-Type": "video/mp4"}, iter_content=lambda n: iter([b"v" * 30_000_000, b"v" * 30_000_000]))
        with patch.object(main.requests, "get", return_value=big):
            self.assertIsNone(main.download_video("https://cdn.example.org/v.mp4"))

    def test_rejected_video_falls_back_to_text(self):
        bad = Mock(ok=False, status_code=400, json=lambda: {"ok": False, "description": "bad video"})
        with patch.object(main, "TELEGRAM_BOT_TOKEN", "t"), patch.object(main, "TELEGRAM_CHAT_ID", "c"):
            with patch.object(main.requests, "get", return_value=self._video_response()), patch.object(main.requests, "post", side_effect=[bad, self._tg_ok()]) as post:
                result = main.send_to_telegram({"title": "سەردێڕی تاقیکردنەوە", "body": "دەقی کورت"}, video_url="https://cdn.example.org/v.mp4")
        self.assertTrue(result)
        self.assertEqual([c.args[0].rsplit("/", 1)[-1] for c in post.call_args_list], ["sendVideo", "sendMessage"])


    @staticmethod
    def _box(kind, payload):
        return (len(payload) + 8).to_bytes(4, "big") + kind + payload

    def _fake_mp4(self, width, height, rotated=False, duration=12, timescale=1000):
        import struct
        mvhd = self._box(b"mvhd", b"\x00\x00\x00\x00" + b"\x00" * 8 + timescale.to_bytes(4, "big") + (duration * timescale).to_bytes(4, "big") + b"\x00" * 80)
        matrix = struct.pack(">9i", 0 if rotated else 0x10000, 0x10000 if rotated else 0, 0, -0x10000 if rotated else 0, 0 if rotated else 0x10000, 0, 0, 0, 0x40000000)
        tkhd = self._box(b"tkhd", b"\x00\x00\x00\x07" + b"\x00" * 20 + b"\x00" * 16 + matrix + (width << 16).to_bytes(4, "big") + (height << 16).to_bytes(4, "big"))
        hdlr = self._box(b"hdlr", b"\x00" * 8 + b"vide" + b"\x00" * 12)
        trak = self._box(b"trak", tkhd + self._box(b"mdia", hdlr))
        return self._box(b"ftyp", b"isom" + b"\x00" * 8) + self._box(b"mdat", b"\x00" * 6000) + self._box(b"moov", mvhd + trak)

    def test_reads_mp4_size_and_duration(self):
        self.assertEqual(main.read_mp4_info(self._fake_mp4(1280, 720)), (1280, 720, 12))

    def test_rotated_mp4_swaps_size(self):
        self.assertEqual(main.read_mp4_info(self._fake_mp4(1920, 1080, rotated=True)), (1080, 1920, 12))

    def test_unreadable_video_has_no_info(self):
        self.assertIsNone(main.read_mp4_info(b"not a video" * 100))

    def test_sendvideo_includes_real_dimensions(self):
        video = Mock(ok=True, status_code=200, headers={"Content-Type": "video/mp4"}, iter_content=lambda n: iter([self._fake_mp4(720, 1280)]))
        with patch.object(main, "TELEGRAM_BOT_TOKEN", "t"), patch.object(main, "TELEGRAM_CHAT_ID", "c"):
            with patch.object(main.requests, "get", return_value=video), patch.object(main.requests, "post", side_effect=[self._tg_ok()]) as post:
                main.send_to_telegram({"title": "سەردێڕی تاقیکردنەوە", "body": "دەقی کورت"}, video_url="https://cdn.example.org/v.mp4")
        sent = post.call_args.kwargs["data"]
        self.assertEqual((sent["width"], sent["height"], sent["duration"]), ("720", "1280", "12"))


    def test_extracts_all_photos_of_an_album(self):
        from bs4 import BeautifulSoup
        doc = "<div>" + "".join(f'<a class="tgme_widget_message_photo_wrap" style="background-image:url(\'https://cdn.example.org/{n}.jpg\')"></a>' for n in "abc") + "</div>"
        urls = main.extract_telegram_images(BeautifulSoup(doc, "html.parser").find("div"))
        self.assertEqual(urls, ["https://cdn.example.org/a.jpg", "https://cdn.example.org/b.jpg", "https://cdn.example.org/c.jpg"])

    def _album_send(self, message, post_results):
        image = Mock(ok=True, status_code=200, headers={"Content-Type": "image/jpeg"}, content=b"x" * 5000)
        urls = [f"https://cdn.example.org/{n}.jpg" for n in "abc"]
        with patch.object(main, "TELEGRAM_BOT_TOKEN", "t"), patch.object(main, "TELEGRAM_CHAT_ID", "c"):
            with patch.object(main.requests, "get", return_value=image), patch.object(main.requests, "post", side_effect=post_results) as post:
                result = main.send_to_telegram(message, image_urls=urls)
        return result, post

    def test_multiple_photos_are_sent_as_one_album(self):
        import json as _json
        result, post = self._album_send({"title": "سەردێڕی تاقیکردنەوە", "body": "دەقی کورت"}, [self._tg_ok()])
        self.assertTrue(result)
        self.assertEqual([c.args[0].rsplit("/", 1)[-1] for c in post.call_args_list], ["sendMediaGroup"])
        sent = post.call_args.kwargs
        media = _json.loads(sent["data"]["media"])
        self.assertEqual(len(media), 3)
        self.assertIn("caption", media[0])
        self.assertNotIn("caption", media[1])
        self.assertEqual(sorted(sent["files"]), ["photo0", "photo1", "photo2"])

    def test_long_article_album_then_text(self):
        result, post = self._album_send({"title": "سەردێڕی تاقیکردنەوە", "body": "ب" * 1500}, [self._tg_ok(), self._tg_ok()])
        self.assertTrue(result)
        self.assertEqual([c.args[0].rsplit("/", 1)[-1] for c in post.call_args_list], ["sendMediaGroup", "sendMessage"])

    def test_rejected_album_falls_back_to_single_photo(self):
        bad = Mock(ok=False, status_code=400, json=lambda: {"ok": False, "description": "bad album"})
        result, post = self._album_send({"title": "سەردێڕی تاقیکردنەوە", "body": "دەقی کورت"}, [bad, self._tg_ok()])
        self.assertTrue(result)
        self.assertEqual([c.args[0].rsplit("/", 1)[-1] for c in post.call_args_list], ["sendMediaGroup", "sendPhoto"])


    def test_apify_posts_become_news_items(self):
        import apify_facebook as af
        now = datetime.now(timezone.utc)
        rows = [
            {"postId": "1", "postUrl": "https://www.facebook.com/Rudaw.net/posts/1", "text": "ئێران ڕایگەیاند کە ئامادەیە بۆ دانوستان لەگەڵ وڵاتانی ئەوروپا", "time": now.isoformat(),
             "media": [{"photo_image": {"uri": "https://scontent.example/a.jpg"}}, {"thumbnail": "https://scontent.example/b.jpg"}], "inputUrl": "https://www.facebook.com/Rudaw.net"},
            {"postId": "2", "text": "کورت", "time": now.isoformat()},
            {"postId": "3", "text": "پۆستێکی کۆن کە زیاتر لە دوازدە کاتژمێر لەمەوپێش بڵاوکراوەتەوە", "time": (now - timedelta(hours=30)).isoformat()},
        ]
        with patch.object(af, "APIFY_TOKEN", "x"), patch.object(af, "APIFY_FILTER_ENABLED", True), patch.object(af.requests, "post", return_value=Mock(ok=True, status_code=201, json=lambda: rows)):
            state = {}
            items = af.fetch_facebook_via_apify(set(), state, now)
        self.assertEqual([i["id"] for i in items], ["fb:1"])
        self.assertEqual(items[0]["images"], ["https://scontent.example/a.jpg", "https://scontent.example/b.jpg"])
        self.assertIn("last_apify_at", state)

    def test_apify_respects_interval_and_missing_token(self):
        import apify_facebook as af
        now = datetime.now(timezone.utc)
        with patch.object(af, "APIFY_TOKEN", ""), patch.object(af.requests, "post") as post:
            self.assertEqual(af.fetch_facebook_via_apify(set(), {}, now), [])
            post.assert_not_called()
        with patch.object(af, "APIFY_TOKEN", "x"), patch.object(af.requests, "post") as post:
            self.assertEqual(af.fetch_facebook_via_apify(set(), {"last_apify_at": (now - timedelta(minutes=5)).isoformat()}, now), [])
            post.assert_not_called()

    def test_apify_failure_still_blocks_immediate_retry(self):
        import apify_facebook as af
        now = datetime.now(timezone.utc)
        state = {}
        with patch.object(af, "APIFY_TOKEN", "x"), patch.object(af, "APIFY_FILTER_ENABLED", True), patch.object(af.requests, "post", return_value=Mock(ok=False, status_code=402)):
            self.assertEqual(af.fetch_facebook_via_apify(set(), state, now), [])
        self.assertFalse(af.apify_slot_available(state, now + timedelta(minutes=5)))


    def test_prune_pending_drops_stale_and_blocked_items(self):
        now = datetime.now(timezone.utc)
        def item(item_id, hours_ago, stage):
            return {"id": item_id, "progress": {"received_at": (now - timedelta(hours=hours_ago)).isoformat(), "stage": stage}}
        state = {"pending_items": [item("old-blocked", 2, "blocked_content"), item("fresh-blocked", 0.2, "blocked_content"),
                                   item("stale", 7, "waiting_turn"), item("fresh", 1, "waiting_turn")]}
        seen = set()
        self.assertEqual(main.prune_pending(state, seen, now), 2)
        self.assertEqual([i["id"] for i in state["pending_items"]], ["fresh-blocked", "fresh"])
        self.assertEqual(seen, {"old-blocked", "stale"})


    def test_publishing_interval_shrinks_as_the_queue_grows(self):
        minutes = lambda n: main.adaptive_interval(n).total_seconds() / 60
        self.assertEqual(minutes(1), 5)
        self.assertEqual(minutes(2), 3)
        self.assertEqual(minutes(4), 2.5)
        self.assertEqual(minutes(5), 2)
        self.assertEqual(minutes(10), 1)
        self.assertEqual(minutes(20), 0.5)
        self.assertAlmostEqual(main.adaptive_interval(60).total_seconds(), 25)
        self.assertEqual(main.MAX_POSTS_PER_RUN, 60)
        self.assertGreaterEqual(minutes(7), minutes(8))


    A = "ئێران ڕایگەیاند کە ئامادەیە بۆ دانوستان لەگەڵ وڵاتانی ئەوروپا دەربارەی پرۆگرامی ناوکی و ٣ پرسی تر لە ئەمڕۆدا"
    A2 = "ئێران ڕایگەیاند کە ئامادەیە بۆ دانوستان لەگەڵ وڵاتانی ئەوروپا دەربارەی پرۆگرامی ناوکی و هەموو پرسەکانی تر ئەمڕۆ"
    GOLD = "نرخی زێڕ لە بازاڕەکانی هەولێر بەرز بووەوە و هەر ئۆنسێک گەیشتە ٢٦٠٠ دۆلار بەپێی ڕاپۆرتەکان"

    def test_near_duplicate_is_detected_and_other_news_is_not(self):
        import editorial
        state = {}
        editorial.remember(state, editorial.fingerprint(self.A, "final"), "final", "t")
        self.assertIsNotNone(editorial.find_duplicate(editorial.fingerprint(self.A, "final"), state, "final"))
        self.assertIsNotNone(editorial.find_duplicate(editorial.fingerprint(self.A2, "final"), state, "final"))
        self.assertIsNone(editorial.find_duplicate(editorial.fingerprint(self.GOLD, "final"), state, "final"))
        self.assertIsNone(editorial.find_duplicate(editorial.fingerprint(self.A, "raw"), state, "raw"))

    def test_duplicate_store_stays_small(self):
        import editorial
        state = {}
        for i in range(400):
            editorial.remember(state, editorial.fingerprint(f"خەبەری ژمارە {i} " + self.A, "final"), "final", "t")
        self.assertLessEqual(len(state["fingerprints"]), editorial.MAX_FINGERPRINTS)

    def test_topics_have_priority_and_unmatched_news_expires(self):
        import editorial
        self.assertIn("gold", editorial.match_topics(self.GOLD))
        self.assertIn("iran_us_war", editorial.match_topics("Iran fires missiles at US base"))
        self.assertEqual(editorial.match_topics("ڕیکلامی بازاڕ"), [])
        items = [{"id": "x", "source": "a", "topics": []}, {"id": "y", "source": "b", "topics": ["gold"]}]
        self.assertEqual(main.choose_pending(items, {}, set())["id"], "y")
        now = datetime.now(timezone.utc)
        old = (now - timedelta(minutes=40)).isoformat()
        state = {"pending_items": [{"id": "x", "topics": [], "progress": {"received_at": old, "stage": "waiting_turn"}},
                                   {"id": "y", "topics": ["gold"], "progress": {"received_at": old, "stage": "waiting_turn"}}]}
        self.assertEqual(main.prune_pending(state, set(), now), 1)
        self.assertEqual([i["id"] for i in state["pending_items"]], ["y"])

    def test_telegram_flood_control_does_not_downgrade_to_text(self):
        image = Mock(ok=True, status_code=200, headers={"Content-Type": "image/jpeg"}, content=b"x" * 5000)
        flood = Mock(ok=False, status_code=429, json=lambda: {"description": "Too Many Requests"})
        with patch.object(main, "TELEGRAM_BOT_TOKEN", "t"), patch.object(main, "TELEGRAM_CHAT_ID", "c"):
            with patch.object(main.requests, "get", return_value=image), patch.object(main.requests, "post", side_effect=[flood]) as post:
                result = main.send_to_telegram({"title": "سەردێڕی تاقیکردنەوە", "body": "دەقی کورت"}, image_url="https://cdn.example.org/a.jpg")
        self.assertFalse(result)
        self.assertEqual(post.call_count, 1)

    def test_openrouter_response_without_choices_tries_next_model(self):
        error_body = Mock(ok=True, status_code=200, json=lambda: {"error": {"message": "provider unavailable"}})
        with patch.object(main, "OPENROUTER_API_KEY", "k"), patch.object(main, "OPENROUTER_MODELS", ["m1", "m2"]):
            with patch.object(main.requests, "post", return_value=error_body) as post:
                self.assertIsNone(main.rewrite_with_openrouter("some news text that is long enough to be a story " * 3))
        self.assertEqual(post.call_count, 2)

    def test_unreachable_translation_service_sets_breaker_flag(self):
        main.TRANSLATE_SERVICE_FAILED = False
        with patch.object(main.requests, "post", side_effect=main.requests.ConnectionError()), patch.object(main.time, "sleep"):
            self.assertIsNone(main.translate_to_sorani("hello world"))
        self.assertTrue(main.TRANSLATE_SERVICE_FAILED)
        main.TRANSLATE_SERVICE_FAILED = False


    def test_openrouter_non_json_reply_is_logged_with_a_snippet(self):
        def bad_json():
            raise ValueError("not json")
        reply = Mock(ok=True, status_code=200, text="<html>Bad gateway</html>", json=bad_json)
        with patch.object(main, "OPENROUTER_API_KEY", "k"), patch.object(main, "OPENROUTER_MODELS", ["m1"]):
            with patch.object(main.requests, "post", return_value=reply), patch("builtins.print") as printed:
                self.assertIsNone(main.rewrite_with_openrouter("some news text that is long enough to be a story " * 3))
        self.assertTrue(any("Bad gateway" in str(c.args[0]) for c in printed.call_args_list))


    def test_openrouter_falls_through_from_paid_to_free_model(self):
        no_credit = Mock(ok=False, status_code=402, text="payment required")
        good = Mock(ok=True, status_code=200, text="", json=lambda: {"choices": [{"message": {"content": "not valid json"}}]})
        with patch.object(main, "OPENROUTER_API_KEY", "k"), patch.object(main, "OPENROUTER_MODELS", ["google/gemini-2.5-flash", "openrouter/free"]):
            with patch.object(main.requests, "post", side_effect=[no_credit, good]) as post:
                main.rewrite_with_openrouter("some news text that is long enough to be a story " * 3)
        self.assertEqual(post.call_count, 2)
        bad_key = Mock(ok=False, status_code=401, text="unauthorized")
        with patch.object(main, "OPENROUTER_API_KEY", "k"), patch.object(main, "OPENROUTER_MODELS", ["a", "b"]):
            with patch.object(main.requests, "post", return_value=bad_key) as post:
                main.rewrite_with_openrouter("some news text that is long enough to be a story " * 3)
        self.assertEqual(post.call_count, 1)


if __name__ == "__main__":
    unittest.main()
