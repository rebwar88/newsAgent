import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import health_agent
import health_bridge
import health_discovery as discovery
import health_review
import health_state
import health_translate
import health_validate
from health_editorial import annotate
from health_fulltext import enrich, retraction_status
from health_net import FetchError, Fetcher, public_https

NOW = datetime.now(timezone.utc)
SOURCE = {"url": "https://example.org/news", "group": "official", "enabled": True,
          "methods": ["rss", "html"], "interval_minutes": 60}
TITLE = "Trial of a new vaccine reports results in adults"
ABSTRACT = "In 120 adults the vaccine reduced infections by 35 percent over twelve weeks of follow up. " * 4
RSS = f"""<rss version="2.0"><channel><item><title>{TITLE}</title><link>https://example.org/news/a</link>
<description>{ABSTRACT}</description></item></channel></rss>""".encode()


class Fake:
    def __init__(self, pages):
        self.pages = pages

    def get(self, url, params=None, api=False):
        for key, value in self.pages.items():
            if key in url:
                if isinstance(value, Exception):
                    raise value
                return value, url
        raise FetchError("http_404")

    def robots_for(self, host):
        return False


def row(**extra):
    base = discovery.item(SOURCE, "rss", TITLE, "https://example.org/news/a", ABSTRACT)
    base.update(extra)
    return base


class Response:
    def __init__(self, status=200, body=b"", headers=None, data=None):
        self.status_code, self.body, self.headers, self.data = status, body, headers or {}, data

    def iter_content(self, size):
        yield self.body

    def close(self):
        pass

    def json(self):
        return self.data


class Session:
    def __init__(self, *responses):
        self.responses, self.urls = list(responses), []

    def get(self, url, **kwargs):
        self.urls.append(url)
        return self.responses.pop(0)


class NetworkTests(unittest.TestCase):
    def fetcher(self, *responses, guard=lambda u: u.startswith("https://")):
        return Fetcher(Session(*responses), sleep=lambda s: None, guard=guard, delay=0)

    def test_private_and_plain_http_rejected(self):
        for url in ("http://example.org", "https://127.0.0.1/x", "https://169.254.169.254/", "https://10.0.0.1"):
            self.assertFalse(public_https(url), url)

    def test_retries_then_succeeds(self):
        fetch = self.fetcher(Response(503), Response(200, b"ok"))
        self.assertEqual(fetch.get("https://a.org/x", api=True)[0], b"ok")

    def test_redirect_is_revalidated(self):
        fetch = self.fetcher(Response(302, headers={"Location": "http://10.0.0.1/"}))
        with self.assertRaisesRegex(FetchError, "unsafe_url"):
            fetch.get("https://a.org/x", api=True)

    def test_robots_disallow_and_unverifiable(self):
        for first in (Response(200, b"User-agent: *\nDisallow: /"), Response(403)):
            with self.assertRaisesRegex(FetchError, "robots_disallowed"):
                self.fetcher(first).get("https://a.org/x")


class DiscoveryTests(unittest.TestCase):
    def test_fallback_to_html(self):
        page = b'<main><a href="/news/2026/item">Health ministry announces a new measles campaign</a></main>'
        rows, method, errors = discovery.discover(dict(SOURCE, feed_urls=["https://example.org/feed"]),
                                                  Fake({"feed": FetchError("http_500"), "news": page}))
        self.assertEqual((method, len(rows), errors), ("html", 1, ["rss:http_500"]))

    def test_rss(self):
        rows = discovery.parse_feed(RSS, SOURCE)
        self.assertEqual(rows[0]["content_level"], "summary")

    def test_pubmed_abstract_and_retraction(self):
        xml = f"""<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>1</PMID><Article><ArticleTitle>{TITLE}</ArticleTitle>
        <Abstract><AbstractText Label="RESULTS">{ABSTRACT}</AbstractText></Abstract>
        <PublicationTypeList><PublicationType>Retracted Publication</PublicationType></PublicationTypeList></Article></MedlineCitation>
        <PubmedData><ArticleIdList><ArticleId IdType="doi">10.1/X</ArticleId></ArticleIdList></PubmedData></PubmedArticle></PubmedArticleSet>""".encode()
        got = next(discovery.parse_pubmed(xml, SOURCE))
        self.assertEqual((got["content_level"], got["retracted"], got["doi"]), ("abstract", True, "10.1/X"))

    def test_entity_xml_rejected(self):
        with self.assertRaises(FetchError):
            discovery.xml_root(b'<!DOCTYPE a [<!ENTITY x "y">]><a/>')

    def test_old_items_skipped(self):
        self.assertIsNone(discovery.item(SOURCE, "rss", TITLE, "https://example.org/a", "x", "2001-01-01"))

    def test_event_pages_are_not_news(self):
        for path in ("event/yale-gim-weekly-meeting-16/", "en/Events/open-day", "calendar/2026/12"):
            self.assertIsNone(discovery.item(SOURCE, "html", TITLE, "https://example.org/" + path))
        self.assertTrue(discovery.item(SOURCE, "html", TITLE, "https://example.org/news/adverse-events-study"))

    def test_site_pages_are_not_news(self):
        for path in ("au/terms-and-conditions", "us/community-standards", "africa/privacy-policy/",
                     "us/republishing-guidelines", "au/republishing-and-media", "us/resources-for-media",
                     "who-we-are/privacy-and-terms", "news/contact-us", "about-us/facts-figures",
                     "about/leadership.html", ""):
            self.assertIsNone(discovery.item(SOURCE, "sitemap", TITLE, "https://example.org/" + path), path)
        for path in ("the-privacy-policy-that-changed-health-apps-292234", "about-us/news/new-measles-campaign",
                     "about/2026/new-measles-campaign", "news/contact-tracing-study-ends",
                     "overdose-prevention/about-naloxone.html", "community/measles-outbreak-grows"):
            self.assertTrue(discovery.item(SOURCE, "sitemap", TITLE, "https://example.org/" + path), path)

    def test_sitemap_section_page_is_not_news(self):
        xml = f"""<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
        <url><loc>https://example.org/news/environnement</loc><lastmod>{NOW.date()}</lastmod></url>
        <url><loc>https://example.org/news/terms-and-conditions</loc><lastmod>{NOW.date()}</lastmod></url>
        <url><loc>https://example.org/news/new-measles-campaign-begins</loc><lastmod>{NOW.date()}</lastmod></url></urlset>""".encode()
        source = dict(SOURCE, sitemap_urls=["https://example.org/sitemap.xml"])
        self.assertEqual([r["link"] for r in discovery.sitemap(source, Fake({"sitemap": xml}))],
                         ["https://example.org/news/new-measles-campaign-begins"])

    def test_sitemap_needs_recent_date(self):
        xml = f"""<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
        <url><loc>https://example.org/news/new-measles-campaign-begins</loc><lastmod>{NOW.date()}</lastmod></url>
        <url><loc>https://example.org/news/undated-page-about-something</loc></url></urlset>""".encode()
        source = dict(SOURCE, sitemap_urls=["https://example.org/sitemap.xml"])
        self.assertEqual(len(discovery.sitemap(source, Fake({"sitemap": xml}))), 1)


class FullTextTests(unittest.TestCase):
    def test_pmc_full_text_and_license(self):
        xml = ('<article><front><license href="https://creativecommons.org/licenses/by/4.0/"/></front><body><p>'
               + "word " * 400 + "</p></body></article>").encode()
        got = enrich(row(pmcid="PMC12", content_level="abstract"), Fake({"fullTextXML": xml}))
        self.assertEqual((got["content_level"], got["rights"]), ("full_text", "open_license"))

    def test_paywall_stays_summary(self):
        got = enrich(row(), Fake({"news/a": b'{"isAccessibleForFree": false}'}))
        self.assertEqual(got["content_level"], "summary")

    def sitemap_row(self, page, path="lab/research/project-hope"):
        found = row(discovery_method="sitemap", content="", content_level="headline", date_proven=False,
                    link="https://example.org/" + path, source_published_at=NOW.isoformat())
        return enrich(found, Fake({"example.org": page.encode()}))

    def test_changed_page_without_publication_date_is_not_news(self):
        body = "<article>" + "<p>" + "The lab studies child health in many places. " * 12 + "</p></article>"
        old = '<meta property="article:published_time" content="2019-02-01T00:00:00Z">'
        for page in (body, old + body):
            got = self.sitemap_row(page)
            self.assertEqual((got.get("not_news"), got["content"]), (True, ""))
        # A news address stands in for a missing date, never for an old one.
        self.assertFalse(self.sitemap_row(body, "news/2026/measles-campaign-begins").get("not_news"))
        self.assertTrue(self.sitemap_row(old + body, "news/measles-campaign-begins").get("not_news"))

    def test_changed_page_with_recent_publication_date_is_news(self):
        day = (NOW - timedelta(days=2)).isoformat()
        body = "<article>" + "<p>" + "The lab studies child health in many places. " * 12 + "</p></article>"
        for head in (f'<meta property="article:published_time" content="{day}">',
                     f'<script type="application/ld+json">{{"@type":"NewsArticle","datePublished":"{day}"}}</script>'):
            got = self.sitemap_row(head + body)
            self.assertFalse(got.get("not_news"))
            self.assertEqual(got["source_published_at"], day)

    def test_page_that_is_not_news_never_reaches_newsagent(self):
        state = {}
        ident = health_state.add_item(state, row(discovery_method="sitemap", content="", date_proven=False,
                                                 link="https://example.org/lab/project-hope"), NOW)
        store = type("Store", (), {"state": state})()
        health_agent.enrich_pending(store, Fake({"project-hope": b"<p>About</p>"}), float("inf"), 5)
        self.assertEqual(state["health_items"][ident]["review_status"], "rejected")
        self.assertEqual(health_bridge.candidates(state, set(), []), [])

    def test_retraction_fails_closed(self):
        self.assertIsNone(retraction_status(row(doi="10.1/x"), Fake({})))
        body = json.dumps({"message": {"updated-by": [{"type": "retraction"}]}}).encode()
        self.assertTrue(retraction_status(row(doi="10.1/x"), Fake({"crossref": body})))


class StateTests(unittest.TestCase):
    def test_doi_and_url_dedup_and_retraction_propagates(self):
        state = {}
        first = health_state.add_item(state, row(doi="10.1/ABC"), NOW)
        again = row(doi="https://doi.org/10.1/abc", link="https://other.org/b", retracted=True)
        self.assertIsNone(health_state.add_item(state, again, NOW))
        self.assertEqual(state["health_items"][first]["review_status"], "blocked_retracted")
        self.assertIsNone(health_state.add_item(state, row(link="https://www.example.org/news/a/?utm_source=x"), NOW))

    def test_backoff_and_schedule(self):
        state = {}
        for _ in range(6):
            health_state.record(state, SOURCE, NOW, 0, None, ["rss:http_500"])
        self.assertEqual(state["health_sources"][SOURCE["url"]]["status"], "failing")
        self.assertEqual(health_state.due_sources(state, [SOURCE], NOW + timedelta(hours=2)), [])
        self.assertTrue(health_state.due_sources(state, [SOURCE], NOW + timedelta(hours=25)))

    def test_unenriched_items_are_reportable(self):
        state = {}
        health_state.add_item(state, row(), NOW)
        self.assertEqual(health_agent.summary(state)["items"], {"pending": 1})

    def test_state_stays_within_size_budget_and_keeps_approved(self):
        state = {"health_items": {str(i): {"content": "x" * 60000, "fetched_at": f"{i:04}",
                 "review_status": "approved" if i == 0 else "pending"} for i in range(400)}}
        health_state.prune(state)
        self.assertLess(len(json.dumps(state)), health_state.MAX_STATE_BYTES + 100000)
        self.assertIn("0", state["health_items"])

    def test_disabled_never_due(self):
        self.assertEqual(health_state.due_sources({}, [dict(SOURCE, enabled=False)], NOW), [])


class TranslationTests(unittest.TestCase):
    def data(self, body_number="٣٥"):
        return {"title": "ڤاکسینێکی نوێ لە تاقیکردنەوەدا ئەنجامی باشی هەبوو",
                "body": f"توێژینەوەیەک دەڵێت ڤاکسینەکە تووشبوونی بە ڕێژەی {body_number} لەسەد کەم کردووەتەوە لە ١٢٠ کەسی پێگەیشتوودا.",
                "study_type": "trial", "limitations": "none reported"}

    def item(self):
        return annotate(row(content_level="abstract", doi="10.1/x", preprint=True))

    def test_draft_has_notices_and_attribution(self):
        draft, flags = health_translate.check(self.data(), self.item())
        for needle in ("Abstract", "Preprint", "10.1/x", "https://example.org/news/a"):
            self.assertIn(needle, draft["body"])
        self.assertFalse([f for f in flags if f.startswith("numbers")])

    def test_invented_number_flagged(self):
        _, flags = health_translate.check(self.data("٩٠"), self.item())
        self.assertIn("numbers_not_in_source:90", flags)

    def test_untranslated_rejected(self):
        self.assertIsNone(health_translate.check(
            {"title": TITLE, "body": ABSTRACT, "limitations": "x"}, self.item())[0])

    def test_quota(self):
        with self.assertRaises(health_translate.QuotaExceeded):
            health_translate.translate(self.item(), "k", post=lambda *a, **k: Response(429))


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = health_state.LocalStore(Path(self.tmp.name) / "s.json")

    def run_to_draft(self):
        source = dict(SOURCE, feed_urls=["https://example.org/feed"])
        self.assertEqual(health_agent.collect(self.store, [source], Fake({"feed": RSS}), now=NOW), 1)
        data = TranslationTests().data()
        self.assertEqual(health_agent.draft(self.store, "k", translator=lambda r, k: health_translate.check(data, r),
                                            sleep=lambda s: None), 1)
        return next(iter(self.store.state["health_items"]))

    def publish(self, outcome="delivered", enabled=True):
        calls = []
        def sender(*args):
            calls.append(args)
            return outcome, "x", 0
        counts = health_review.publish(self.store, Fake({}), "https://pna.example", "t", NOW, enabled, sender=sender)
        return counts, calls

    def test_nothing_sent_without_approval(self):
        self.run_to_draft()
        self.assertEqual(self.publish()[1], [])

    def test_approval_flags_and_single_delivery(self):
        ident = self.run_to_draft()
        with self.assertRaises(ValueError):
            health_review.approve(self.store.state, ident, "editor", NOW)
        health_review.approve(self.store.state, ident, "editor", NOW, acknowledge_flags=True)
        self.assertEqual(self.publish(enabled=False)[1], [])
        self.assertEqual(self.publish()[0]["delivered"], 1)
        self.assertEqual(self.publish()[1], [])

    def test_edit_after_approval_and_uncertain_delivery(self):
        ident = self.run_to_draft()
        health_review.approve(self.store.state, ident, "editor", NOW, True)
        self.store.state["health_items"][ident]["draft"]["title"] += " !"
        self.assertEqual(self.publish()[1], [])
        health_review.approve(self.store.state, ident, "editor", NOW, True)
        self.publish("uncertain")
        self.assertEqual(self.publish()[1], [])

    def test_payload_matches_pna_contract(self):
        from distribution_transports import pna_payload
        ident = self.run_to_draft()
        health_review.approve(self.store.state, ident, "editor", NOW, True)
        sent = pna_payload(health_review.job_for(self.store.state["health_items"][ident]))["items"][0]
        self.assertEqual(sent["id"], "health:" + ident)
        self.assertTrue(sent["content"])

    def test_disabled_by_default(self):
        with patch.dict("os.environ", {}, clear=True), patch("health_agent.health_state.open_store") as opened:
            health_agent.main(["run"])
            opened.assert_not_called()

    def test_encrypted_state_round_trip(self):
        import subprocess
        from cryptography.fernet import Fernet
        subprocess.run(["git", "init", "-q", self.tmp.name], check=True)
        subprocess.run(["git", "-C", self.tmp.name, "remote", "add", "origin", self.tmp.name], check=True)
        from government_standalone import isolated_storage
        module = isolated_storage()
        module.STATE_BRANCH, module.STATE_REF = health_state.BRANCH, "refs/heads/" + health_state.BRANCH
        key = Fernet.generate_key()
        store = module.GitJsonState(key, bootstrap=True, root=self.tmp.name)
        health_state.add_item(store.state, row(), NOW)
        store.release()
        again = module.GitJsonState(key, root=self.tmp.name)
        self.assertEqual(len(again.state["health_items"]), 1)
        again.release()


class RegistryTests(unittest.TestCase):
    def test_registry(self):
        sources = health_agent.load_sources()
        urls = [s["url"] for s in sources]
        self.assertEqual((len(urls), len(set(urls))), (126, 126))
        for s in sources:
            self.assertTrue(s["url"].startswith("https://"))
            self.assertFalse(set(s["methods"]) - set(discovery.ADAPTERS))
            self.assertTrue(s["methods"] or s.get("role") == "enrichment")

    def test_apply_enables_only_working(self):
        config = {"sources": [dict(SOURCE, enabled=False), dict(SOURCE, url="https://b.org", enabled=True)]}
        health_validate.apply(config, [{"url": SOURCE["url"], "result": "working", "method": "rss"},
                                       {"url": "https://b.org", "result": "failed"}], "d")
        self.assertEqual([s["enabled"] for s in config["sources"]], [True, False])


if __name__ == "__main__":
    unittest.main()


class HealthBridgeTests(unittest.TestCase):
    def test_raw_and_dedup(self):
        from health_bridge import candidates
        row = dict(id="one", title="Source title", content="Source body", source_name="Journal",
                   link="https://example.org/article", enriched=True, review_status="pending")
        snapshot = {"health_items": {"one": row}}
        items = candidates(snapshot, set(), [])
        self.assertEqual(items[0]["category"], "health")
        self.assertNotIn("prepared_text", items[0])
        self.assertEqual(candidates(snapshot, {"health:one"}, []), [])
        row["retracted"] = True
        self.assertEqual(candidates(snapshot, set(), []), [])
