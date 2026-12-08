import json
import unittest
from datetime import datetime, timezone
from email.utils import format_datetime
import feedparser
import international_sources as ins
import international_article_text as ia


class InternationalCollectionTests(unittest.TestCase):
    def test_discovery_short_title_not_publishable(self):
        now = datetime.now(timezone.utc)
        spec = next(s for s in ins.SOURCES if s["name"] == "Reuters")
        entry = feedparser.FeedParserDict(title="Iraq approves new budget",
            link="https://news.google.com/rss/articles/test",
            source=feedparser.FeedParserDict(href="https://www.reuters.com"),
            published_parsed=now.utctimetuple())
        result = ins._item(entry, spec, now)
        self.assertIsNotNone(result)
        self.assertFalse(ia.can_read_full_article(result))
        self.assertFalse(ia.has_complete_international_evidence(result))

    def test_structured_body_and_paywall(self):
        article = {"@type": ["NewsArticle", "Article"], "articleBody": "A substantial factual report from Iraq. " * 40}
        html = lambda record: "<script type='application/ld+json'>" + json.dumps(record) + "</script>"
        self.assertIsNotNone(ia.full_story_text(html(article)))
        self.assertIsNone(ia.full_story_text(html(dict(article, isAccessibleForFree=False))))
        self.assertIsNone(ia.full_story_text(html(dict(article, articleBody="Short headline"))))

    def test_incomplete_first_selector(self):
        p = "This is a substantial paragraph of original factual news evidence about Iraq and diplomatic affairs. "
        html = "<article><div class='article-body'><p>Only a small incomplete excerpt about the news.</p></div>"
        html += "<div class='rich-text'>" + "".join("<p>" + p * 4 + str(i) + "</p>" for i in range(4)) + "</div></article>"
        self.assertGreater(len(ia.full_story_text(html).split()), 125)

    def test_reject_unknown_publication_date(self):
        spec = next(s for s in ins.SOURCES if s["name"] == "Al Jazeera English")
        self.assertIsNone(ins._item({"title": "New report on Iraq", "link": "https://www.aljazeera.com/news/report"}, spec, datetime.now(timezone.utc)))


if __name__ == "__main__":
    unittest.main()
