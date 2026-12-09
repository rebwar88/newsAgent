import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch, Mock
import apify_facebook as ap

NOW = datetime(2026, 12, 9, 11, 0, tzinfo=timezone.utc)
PAGES = ["https://www.facebook.com/Rudaw.net", "https://www.facebook.com/avamediatv", "https://www.facebook.com/channel8corp"]

class TopAPIOnlyTests(unittest.TestCase):
    def setUp(self):
        self.settings = patch.multiple(ap, APIFY_TOKEN="test-token", APIFY_FILTER_ENABLED=True,
            FACEBOOK_PAGE_URLS=PAGES, APIFY_PAGE_BATCH_SIZE=3, APIFY_MAX_ITEMS_PER_RUN=5,
            APIFY_MAX_CHARGE_USD=0.05, APIFY_INTERVAL=timedelta(hours=2), APIFY_RESULTS_LIMIT=2)
        self.settings.start()
        self.addCleanup(self.settings.stop)

    def test_disabled_never_uses_legacy(self):
        with patch.object(ap, "APIFY_FILTER_ENABLED", False), patch.object(ap.requests, "post") as call:
            self.assertEqual(ap.fetch_facebook_via_apify(set(), {}, NOW), [])
            call.assert_not_called()

    def test_success_request_and_cooldown(self):
        post = {"postId":"abc", "text":"هەواڵی کوردستان و عێراق " * 4, "published_at":NOW.isoformat(),
                "url":"https://www.facebook.com/Rudaw.net/posts/abc", "source_name":"Rudaw"}
        response = Mock(ok=True)
        response.json.return_value = [post, post, dict(post,postId="old",published_at=(NOW-timedelta(days=1)).isoformat())]
        state = {}
        with patch.object(ap.requests, "post", return_value=response) as call:
            items = ap.fetch_facebook_via_apify(set(), state, NOW)
            self.assertEqual(len(items), 1)
            url = call.call_args.args[0]
            self.assertIn("topapi~facebook-page-posts-scraper", url)
            self.assertNotIn("apify~facebook-posts-scraper", url)
            self.assertEqual(call.call_args.kwargs["params"]["maxTotalChargeUsd"], .05)
            self.assertEqual(call.call_args.kwargs["params"]["maxItems"], 5)
            data = call.call_args.kwargs["json"]
            self.assertTrue(data["monitorMode"])
            self.assertTrue(data["keywordFilter"])
            self.assertFalse(data["includePostDetails"])
            self.assertEqual(data["startUrls"], PAGES)
            self.assertEqual(state["apify_health"]["status"], "ok")
            self.assertEqual(state["apify_health"]["unseen"], 1)
            self.assertEqual(ap.fetch_facebook_via_apify(set(),state,NOW+timedelta(minutes=5)),[])
            self.assertEqual(call.call_count,1)

    def test_403_no_fallback_and_sanitized_reason(self):
        response = Mock(ok=False,status_code=403)
        response.json.return_value = {"error":{"type":"actor-is-not-public","message":"private token must not appear"}}
        state = {}
        with patch.object(ap.requests,"post",return_value=response) as call:
            self.assertEqual(ap.fetch_facebook_via_apify(set(),state,NOW),[])
            self.assertEqual(state["apify_health"]["http_status"],403)
            self.assertEqual(state["apify_health"]["error_type"],"actor-is-not-public")
            self.assertNotIn("private token",str(state))
            self.assertEqual(call.call_count,1)
            self.assertEqual(ap.fetch_facebook_via_apify(set(),state,NOW+timedelta(minutes=5)),[])
            self.assertEqual(call.call_count,1)

    def test_missing_and_future_dates_rejected(self):
        post={"text":"هەواڵی کوردستان " * 5,"postId":"bad"}
        self.assertIsNone(ap.post_to_item(post,PAGES[0],NOW))
        self.assertIsNone(ap.post_to_item(dict(post,time=(NOW+timedelta(hours=1)).isoformat()),PAGES[0],NOW))

if __name__ == "__main__":
    unittest.main()
