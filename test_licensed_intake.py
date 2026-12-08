import os
import unittest
from datetime import datetime, timezone
from email.utils import format_datetime
from unittest.mock import patch
import licensed_intake as li


class LicensedIntakeTests(unittest.TestCase):
    def test_disabled_no_network(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(li, "fetch_bytes") as fetch:
            for provider in li.PROVIDERS:
                self.assertEqual(li.check_rss(provider)["status"], "not_configured")
            self.assertEqual(li.check_ap()["status"], "not_configured")
            fetch.assert_not_called()

    def test_no_charge_or_untrusted_rendition(self):
        url = "https://api.ap.org/media/v/content/test123/download?role=nitf"
        def item(**kwargs):
            return {"type": "text", "renditions": {"nitf": {"href": url, **kwargs}}}
        self.assertEqual(li.ap_included_story(item()), url)
        self.assertIsNone(li.ap_included_story(item(priced=True, pricetag="USD:15.00")))
        self.assertIsNone(li.ap_included_story(item(priced="true", pricetag="MeterTick:1")))
        self.assertIsNone(li.ap_included_story(item(pricetag="Unavailable")))
        self.assertIsNone(li.ap_included_story(item(href="https://example.net/download")))
        self.assertIsNone(li.ap_included_story(item(href=url+"&pricetag=USD:15.00")))

    def test_ap_query_only_in_plan(self):
        with patch.dict(os.environ, {"AP_MEDIA_AUTHORIZED":"true","AP_MEDIA_API_KEY":"fake","AP_MEDIA_PRODUCT_ID":"123"}, clear=True):
            with patch.object(li,"fetch_bytes",return_value=(b'{"data":{"items":[]}}',200)) as fetch:
                result = li.check_ap()
                self.assertEqual(result["status"],"ok")
                self.assertEqual(fetch.call_args.kwargs["params"]["in_my_plan"],"true")
                self.assertEqual(result["full_text"],0)

    def test_full_feed_not_summary(self):
        now = datetime.now(timezone.utc)
        words = ("The report contains original factual information about economic developments in Iraq. " * 20)
        stamp = format_datetime(now)
        xml = f"""<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
        <item><title>Iraq government report</title><pubDate>{stamp}</pubDate><description>{words}</description></item>
        <item><title>Iraq new regional report</title><pubDate>{stamp}</pubDate><content:encoded><![CDATA[<p>{words}</p>]]></content:encoded></item>
        </channel></rss>"""
        self.assertEqual(li.assess_rss(xml.encode(),now),{"items":2,"regional":2,"full_text":1})

    def test_origin_validation(self):
        self.assertTrue(li.safe_https("https://api.ap.org/media/v/content/feed","api.ap.org"))
        for url in ("http://api.ap.org/", "https://api.ap.org.evil.test/", "https://user:pass@api.ap.org/", "https://api.ap.org:444/"):
            self.assertFalse(li.safe_https(url,"api.ap.org"))


if __name__ == "__main__":
    unittest.main()
