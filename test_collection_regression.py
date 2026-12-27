import unittest
from unittest.mock import patch, MagicMock
from bs4 import BeautifulSoup
import editorial
import kurdish_sources as ks
import international_sources as ins
import international_article_text as ia
import intake_diagnostics


class IntakeDiagnosticsTests(unittest.TestCase):
    def test_collection_counts_are_grouped_without_article_content(self):
        collectors, sources = {}, {}
        rows = [
            {"id": "one", "agent_key": "health", "source_type": "health",
             "source_name": "Ministry of Health", "title": "PRIVATE TITLE", "content": "PRIVATE BODY"},
            {"id": "two", "source_type": "website",
             "source_name": "Public News Site", "title": "OTHER PRIVATE TITLE"},
        ]
        intake_diagnostics.record_collection(rows, "health_bridge", "health", collectors, sources)
        self.assertEqual(collectors, {"health_bridge": 2})
        self.assertEqual(sources["health:health:Ministry_of_Health"], 1)
        self.assertEqual(sources["health:website:Public_News_Site"], 1)
        self.assertNotIn("PRIVATE", repr((collectors, sources)))

    def test_relevance_counts_are_grouped_by_agent_and_source(self):
        metrics = {"outcomes": {}, "agents": {}, "sources": {}}
        item = {"agent_key": "international", "source_type": "website",
                "source": "https://example.org/private-article?token=secret",
                "title": "PRIVATE TITLE"}
        intake_diagnostics.record_relevance(item, "rejected_no_regional_match", metrics)
        self.assertEqual(metrics["outcomes"]["rejected_no_regional_match"], 1)
        self.assertEqual(metrics["agents"]["international"]["rejected_no_regional_match"], 1)
        self.assertEqual(metrics["sources"]["international:website:unknown"]["rejected_no_regional_match"], 1)
        self.assertNotIn("PRIVATE", repr(metrics))
        self.assertNotIn("example.org", repr(metrics))
        self.assertIn("international:website:unknown", metrics["sources"])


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


    def test_new_publisher_urls(self):
        samples = {
            "Rudaw": "https://www.rudaw.net/sorani/categories/kurdistan/1878203",
            "Kurdistan24": "https://www.kurdistan24.net/ckb/story/958519/example",
            "NRT": "https://nrttv.com/detail/61889",
            "Channel8": "https://www.channel8.com/kurdish/news/274d6816-7128-4f19-a8f5-58a5f63de695",
            "AVA Media": "https://ava.news/news/62198",
            "BasNews": "https://www.basnews.com/so/babat/911233",
            "Hengaw": "https://hengaw.org/ckb/content/news-sentences-2026-11-25-18300",
            "ANHA": "https://hawarnews.com/kr/yekitiya-ezdiyan-ferzkirina-biransa-ola-islami-li-ser-xwendekaren-ezdi-red-kir",
            "ANF": "https://sorani.anf-news.com/کوردستان/example-news-93529",
            "PUKMEDIA": "https://pukmedia.com/KS/Details/215916",
            "KDP.info": "https://kdp.info/ckb/a/117164",
            "KirkukNow": "https://kirkuknow.com/ku/news/71880",
            "Awene": "https://www.awene.com/detail?article=143103",
            "Gali Kurdistan": "https://gksat.tv/KU/Details/174213",
            "Hawlati": "https://hawlati.co/KU/Details/3860",
            "Peregraf": "https://peregraf.com/ku/report/7229",
        }
        self.assertEqual(len(ks.SITES), 20)
        for name, url in samples.items():
            with self.subTest(source=name):
                spec = next(s for s in ks.SITES if s["name"] == name)
                self.assertIsNotNone(ks._article_url(url, spec))
                self.assertIsNone(ks._article_url("https://unrelated.example/news/1", spec))
                self.assertIsNone(ks._article_url(spec["url"], spec))

    def test_strict_parser_rejects_listing(self):
        soup = BeautifulSoup("<h1>Latest headlines only</h1><div><p>" + " unrelated content " * 30
                             + "</p></div>", "html.parser")
        self.assertIsNone(ks._article_text(soup, strict=True))

    def test_no_paywall_or_google_redirect(self):
        self.assertFalse(ia.can_read_full_article({"international_source": True, "link": "https://reuters.com/story"}))
        self.assertFalse(ia.can_read_full_article({"international_source": True, "link": "https://news.google.com/rss/article"}))
        self.assertTrue(ia.can_read_full_article({"international_source": True, "link": "https://www.aljazeera.com/news/story"}))


if __name__ == "__main__":
    unittest.main()
