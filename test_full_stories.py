import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup

import agent_config
import full_stories
import main
from kurdish_sources import _article_text

NOW = datetime(2026, 12, 26, 20, 0, tzinfo=timezone.utc)
FULL = "The minister said the talks in Baghdad will go on tomorrow. " * 20


def lead(**fields):
    return {"id": "a", "source_type": "website", "content": "Only the opening.",
            "fetched_at": NOW.isoformat(), "full_story_url": "https://www.example.org/1", **fields}


class FullStoryTests(unittest.TestCase):
    def test_lead_is_replaced_by_the_full_story(self):
        item = lead()
        with patch.object(full_stories, "read_article", return_value=FULL):
            self.assertEqual(full_stories.complete([item], now=NOW), set())
        self.assertEqual(item["content"], "Only the opening.\n\n" + FULL)
        self.assertNotIn("full_story_url", item)

    def test_opening_already_on_the_page_is_not_repeated(self):
        item = lead(content="The minister  said the talks in Baghdad will go on tomorrow.")
        with patch.object(full_stories, "read_article", return_value=FULL):
            full_stories.complete([item], now=NOW)
        self.assertEqual(item["content"], FULL)

    def test_unread_page_waits_and_then_sends_the_lead(self):
        item = lead()
        with patch.object(full_stories, "read_article", side_effect=ValueError):
            self.assertEqual(full_stories.complete([item], now=NOW), {"a"})
            self.assertEqual(full_stories.complete([item], now=NOW + timedelta(minutes=21)), set())
        self.assertEqual(item["content"], "Only the opening.")
        self.assertNotIn("full_story_url", item)

    def test_channel_post_never_waits(self):
        item = lead(source_type="telegram")
        with patch.object(full_stories, "read_article", return_value=""):
            self.assertEqual(full_stories.complete([item], now=NOW), set())

    def test_page_reads_are_bounded_and_the_rest_wait(self):
        rows = [lead(id=str(n)) for n in range(full_stories.MAX_PAGES_PER_WAVE + 3)]
        with patch.object(full_stories, "read_article", return_value=FULL) as read:
            waiting = full_stories.complete(rows, now=NOW)
        self.assertEqual((read.call_count, len(waiting)), (full_stories.MAX_PAGES_PER_WAVE, 3))

    def test_article_is_read_from_the_page(self):
        body = "".join(f"<p>Paragraph {n} tells one more fact about the Baghdad talks.</p>" for n in range(12))
        page = BeautifulSoup(f"<h1>Talks resume in Baghdad</h1><article>{body}{body}</article>", "html.parser")
        with patch.object(full_stories, "_read_html", return_value=page) as read:
            text = full_stories.read_article("https://www.example.org/1")
        read.assert_called_once_with("https://www.example.org/1", "example.org")
        self.assertEqual(len(text.split("\n\n")), 12)

    def test_story_keeps_its_links_and_short_lines(self):
        page = BeautifulSoup("""<article><p class="article-summary">The opening.</p><div class="article-body"><p>Said <a href="/x">the
            ministry</a> today.</p><p>Short.</p><figure><figcaption>Photo</figcaption></figure></div></article>
            <article><div class="article-body"><p>{{::article.body}}</p></div></article>""", "html.parser")
        with patch.object(full_stories, "_read_html", return_value=page):
            self.assertEqual(full_stories.read_article("https://www.skynewsarabia.com/world/1"),
                             "Said the ministry today.\n\nShort.")

    def test_anf_story_is_read_beyond_its_opening(self):
        opening, rest = "The opening sentence of the story. " * 5, "What the organisations reported next. " * 5
        page = BeautifulSoup(f"""<h1>A headline of the story</h1><section id="page-article"><article><div class="post-content">
            <p>{opening}</p></div></article><article><div class="entry-content"><p>{rest}</p></div></article></section>""", "html.parser")
        _, body = _article_text(page, strict=True, host="sorani.anf-news.com")
        self.assertEqual(body, opening.strip() + "\n\n" + rest.strip())

    def test_only_links_to_the_channels_own_site_are_followed(self):
        post = BeautifulSoup('<div><a href="https://other.org/1">x</a><a href="https://example.org/">home</a>'
                             '<a href="https://example.org/2">more</a></div>', "html.parser")
        self.assertEqual(full_stories.article_link(post, "example.org"), "https://example.org/2")
        self.assertEqual(full_stories.article_link(post, None), "")

    def test_feed_marks_leads_and_keeps_full_entries(self):
        feed = f"""<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><title>Example</title>
            <item><title>Lead only</title><link>https://example.org/1</link><description>Opening.</description></item>
            <item><title>Whole story</title><link>https://example.org/2</link><description>Opening.</description>
            <content:encoded>{FULL}</content:encoded></item></channel></rss>""".encode()
        with patch.object(main.requests, "get", return_value=Mock(content=feed)):
            short, whole = main.fetch_rss_news(set(), ["https://example.org/feed"])
        self.assertEqual(short["full_story_url"], "https://example.org/1")
        self.assertNotIn("full_story_url", whole)
        self.assertEqual(whole["content"], FULL.strip())

    def test_channel_site_setting(self):
        agent = {"key": "telegram", "sources": [{"type": "telegram", "channel": "Example", "site": "example.org"}]}
        parsed = agent_config.parse_agent(agent)
        self.assertEqual(agent_config.article_sites({"telegram": parsed}), {"Example": "example.org"})
        agent["sources"][0]["site"] = "https://example.org/"
        with self.assertRaises(agent_config.ConfigError):
            agent_config.parse_agent(agent)


if __name__ == "__main__":
    unittest.main()
