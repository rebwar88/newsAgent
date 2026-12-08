import unittest
from unittest.mock import patch, MagicMock
from bs4 import BeautifulSoup
import editorial
import kurdish_sources as ks
import international_sources as ins
import international_article_text as ia


class RelevanceTests(unittest.TestCase):
    def test_four_languages(self):
        for title in ("Kurdish delegation meets officials in Paris",
                      "ارتفاع أسعار النفط في العراق",
                      "مذاکرات جدید در تهران",
                      "کەشوهەوای سلێمانیدا دەگۆڕێت",
                      "ڕێکەوتنی بەغداد و هەولێر"):
            with self.subTest(title=title):
                self.assertTrue(editorial.assess_relevance(title)["regional_match"])

    def test_false_positives(self):
        for title in ("Romanian oil prices rose", "Michael Jordan scores",
                      "A company sells gold watches", "Germany's local weather"):
            with self.subTest(title=title):
                self.assertFalse(editorial.assess_relevance(title)["regional_match"])

    def test_local_priority_and_lead(self):
        local = editorial.assess_relevance("Iraq budget negotiations", "Iraq announces talks")
        lead = editorial.assess_relevance("New trade deal", "The agreement involves Iran.")
        self.assertGreater(local["score"], lead["score"])
        self.assertTrue(lead["regional_match"])


class WebsiteTests(unittest.TestCase):
    def test_legacy_div_br(self):
        soup = BeautifulSoup("<h1>هەواڵێکی گرنگ لە سلێمانی</h1><div class='news-content'>"
            + "دەقی هەواڵی سەرەکی کە بە شێوەی تەواو لێرەدا دەنوسرێت. " * 4
            + "<br>" + "وردەکارییەکانی ئەم ڕووداوە لە سلێمانی بڵاو دەکرێنەوە. " * 4
            + "</div>", "html.parser")
        self.assertIsNotNone(ks._article_text(soup))

    def test_jsonld(self):
        import json
        payload = {"@type": "NewsArticle", "headline": "New developments in Iraq",
                   "articleBody": "A substantive report from Iraq. " * 12,
                   "datePublished": "2026-12-08T06:00:00Z"}
        soup = BeautifulSoup("<script type='application/ld+json'>" + json.dumps(payload)
                             + "</script>", "html.parser")
        self.assertEqual(ks._article_text(soup)[0], payload["headline"])
        self.assertIsNotNone(ks._published_at(soup))

    def test_cross_domain_redirect_rejected(self):
        response = MagicMock()
        response.status_code = 302
        response.headers = {"Location": "https://unrelated.example/article"}
        response.__enter__.return_value = response
        with patch.object(ks, "_robots_allowed", return_value=True), \
             patch.object(ks.requests, "get", return_value=response) as get:
            self.assertIsNone(ks._read_html("https://www.knnc.net/", "knnc.net"))
            self.assertEqual(get.call_count, 1)

    def test_no_paywall_or_google_redirect(self):
        self.assertFalse(ia.can_read_full_article({"international_source": True, "link": "https://reuters.com/story"}))
        self.assertFalse(ia.can_read_full_article({"international_source": True, "link": "https://news.google.com/rss/article"}))
        self.assertTrue(ia.can_read_full_article({"international_source": True, "link": "https://www.aljazeera.com/news/story"}))


if __name__ == "__main__":
    unittest.main()
