import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup

import agent_config
import distribution_engine as de
import editorial
import kurdish_sources
import main

SPORTS = {"key": "sports", "name": "وەرزشی", "relevance": "all", "priority": 1,
          "destinations": ["pna", "telegram"],
          "sources": [{"type": "rss", "url": "https://example.org/feed"},
                      {"type": "telegram", "channel": "@sport_channel"},
                      {"type": "website", "url": "https://www.example.org/", "pattern": r"^/news/\d+$"}]}


def load(rows):
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "agents.json")
        with open(path, "w", encoding="utf-8") as stream:
            json.dump({"agents": rows}, stream)
        return agent_config.load(path)


class ConfigTests(unittest.TestCase):
    def test_shipped_file_is_valid_and_keeps_health_in_pna(self):
        agents, errors = agent_config.load()
        self.assertEqual(errors, [])
        for key in agent_config.BUILTIN:
            expected = {"pna"} if key == "health" else set(de.DESTINATIONS)
            self.assertEqual(set(agents[key]["destinations"]), expected, key)
        self.assertEqual(len(agent_config.channels(agents["telegram"])), 22)

    def test_shipped_sources_are_listed_once(self):
        agents = agent_config.load()[0]
        channels = [c.lower() for a in agents.values() for c in agent_config.channels(a)]
        feeds = [f for a in agents.values() for f in agent_config.feeds(a)]
        self.assertEqual(len(channels), len(set(channels)))
        self.assertEqual(len(feeds), len(set(feeds)))
        self.assertGreaterEqual(len(agents["international"]["sources"]), 20)

    def test_shipped_economy_agent_covers_all_economy_news(self):
        economy = agent_config.load()[0]["economy"]
        self.assertEqual(economy["relevance"], "all")
        self.assertEqual(agent_config.feeds(economy), ["https://www.shafaq.com/ar/اقتصـاد?rss=1"])
        self.assertEqual({s["host"] for s in agent_config.websites(economy)},
                         {"rudaw.net", "cbi.iq", "mop.gov.iq", "isc.gov.iq", "krso.gov.krd"})

    def test_shipped_sports_agent_sends_all_sports_news_to_pna_only(self):
        sports = agent_config.load()[0]["sports"]
        self.assertIn(sports, agent_config.custom_agents(agent_config.load()[0]))
        self.assertEqual((sports["destinations"], sports["relevance"], sports["priority"]), (("pna",), "all", 4))
        self.assertGreaterEqual(len(sports["sources"]), 40)

    def test_sports_article_links(self):
        sites = {s["host"]: s for s in agent_config.websites(agent_config.load()[0]["sports"])}
        news = "/%D9%83%D8%B1%D8%A9-%D9%82%D8%AF%D9%85/%D8%A3%D8%AE%D8%A8%D8%A7%D8%B1/%D9%81%D9%8A/bltd5c956a2f79190cb"
        for host, path, wanted in (("aljazeera.net", "/sport/2026/12/28/%d8%b5%d9%84", True),
                                   ("aljazeera.net", "/news/2026/12/28/x", False), ("aljazeera.net", "/sport/", False),
                                   ("kooora.com", news, True), ("kooora.com", "/كرة-قدم/أخبار/خبر/blt8811198fcec348ca", True),
                                   ("kooora.com", "/كرة-قدم/4269/blte2aa5beec795b922", False)):
            self.assertEqual(bool(main.kurdish_sources._article_url("https://www." + host + path, sites[host])), wanted, path)

    def test_economy_article_links(self):
        sites = {s["host"]: s for s in agent_config.websites(agent_config.load()[0]["economy"])}
        for host, path, wanted in (("rudaw.net", "/sorani/categories/economic/1879665/some-title", True),
                                   ("rudaw.net", "/sorani/categories/news/1879293/some-title", False),
                                   ("cbi.iq", "/news/view/3435", True), ("cbi.iq", "/news/view/94", False),
                                   ("mop.gov.iq", "/archives/41431", True), ("isc.gov.iq", "/news/3678", True)):
            self.assertEqual(bool(kurdish_sources._article_url(path, sites[host])), wanted, path)

    def test_official_page_layouts_give_title_date_and_text(self):
        body = "<p>" + "دەقی هەواڵی ئابووری لێرەدا دەنووسرێت. " * 6 + "</p>"
        pages = {
            "date in words": "<h1>سەردێڕی هەواڵی ئابووری</h1><div class='date'>December 23, 2026</div>"
                             "<div class='news-content'>" + body + "</div>",
            "site name in h1": "<h1>ناوی فەرمیی وەزارەتەکە</h1><h3 class='single-post-title'>سەردێڕی هەواڵی ئابووری</h3>"
                               "<div>23/12/2026</div><article>" + body + "</article>",
            "no heading": "<title>سەردێڕی هەواڵی ئابووری</title><small>23 December 2026</small>"
                          "<div class='text-justify'>" + body + "</div>",
        }
        for name, html in pages.items():
            title, text = kurdish_sources._article_text(BeautifulSoup(html, "html.parser"))
            self.assertEqual(title, "سەردێڕی هەواڵی ئابووری", name)
            self.assertIn("دەقی هەواڵی ئابووری", text)
            stamp = kurdish_sources._published_at(BeautifulSoup(html, "html.parser"))
            self.assertEqual(stamp.date().isoformat(), "2026-12-23", name)

    def test_new_agent_needs_only_a_config_entry(self):
        agents, errors = load([SPORTS])
        self.assertEqual(errors, [])
        self.assertEqual([a["key"] for a in agent_config.custom_agents(agents)], ["sports"])
        self.assertEqual(agent_config.channels(agents["sports"]), ["sport_channel"])
        self.assertEqual(agent_config.websites(agents["sports"])[0]["host"], "example.org")

    def test_a_bad_agent_is_skipped_and_the_others_continue(self):
        for change in ({"key": "Bad Key"}, {"destinations": ["email"]}, {"destinations": []},
                       {"priority": True}, {"relevance": "some"}, {"enabled": "yes"},
                       {"sources": [{"type": "rss", "url": "http://example.org"}]},
                       {"sources": [{"type": "website", "url": "https://example.org"}]}):
            agents, errors = load([{**SPORTS, **change}])
            self.assertEqual(len(errors), 1, change)
            self.assertEqual(set(agents), set(agent_config.BUILTIN))
        agents, errors = agent_config.load("/missing.json")
        self.assertEqual(errors, ["file_unreadable"])
        self.assertEqual(agents["health"]["destinations"], ("pna",))

    def test_disabled_agent_is_not_collected(self):
        self.assertEqual(agent_config.custom_agents(load([{**SPORTS, "enabled": False}])[0]), [])


class PipelineTests(unittest.TestCase):
    def run_agent(self, rows, agents):
        return self.run_store(rows, agents).state.get("distribution_outbox", {})

    def run_store(self, rows, agents, **replaced):
        store = Mock(state={}, seen=set())
        empty = {name: Mock(return_value=[]) for name in (
            "fetch_krg_finance", "fetch_telegram_public_channel", "fetch_rss_news", "fetch_direct_government",
            "fetch_international_news", "fetch_kurdish_news", "fetch_facebook_via_apify", "fetch_government_news")}
        with patch.multiple(main, PRIVATE_STORE=store, INDEPENDENT_DISTRIBUTION=True, PUBLISH_ENABLED=True,
                            AGGREGATOR_SYNC_ONLY=False, AGENTS=agents, **{"run_distribution": Mock(), **empty, **replaced}), \
                patch.object(main, "collect_configured_agent", return_value=rows), \
                patch.object(main.health_bridge, "receive", return_value=rows if "sports" not in agents else []), \
                patch.dict(os.environ, {"HEALTH_BRIDGE_ENABLED": "true"}):
            main.run_agent()
        return store

    def item(self, **extra):
        body = "یانەکە لە یاری کۆتاییدا سەرکەوتنێکی گەورەی بەدەست هێنا و پلەی یەکەمی مسۆگەر کرد. " * 3
        return {"id": "one", "source": "x", "source_type": "website", "source_name": "x", "link": "https://example.org/1",
                "title": "یانەکە پاڵەوانێتییەکەی بردەوە", "content": body,
                "fetched_at": datetime.now(timezone.utc).isoformat(), **extra}

    def test_configured_agent_reaches_its_destinations_with_its_identity(self):
        job = self.run_agent([self.item()], load([SPORTS])[0])["one"]
        self.assertEqual(job["article"]["agent_key"], "sports")
        self.assertEqual({d: t["status"] for d, t in job["targets"].items()},
                         {"pna": "queued", "telegram": "queued", "wordpress": "disabled"})

    def test_post_whose_first_line_is_an_emoji_or_hashtag_is_not_held(self):
        text = self.item()["content"]
        for lead in ("🔴", "#عاجل", "‼️\n#Breaking"):
            row = self.item(title="", content=lead + "\n" + text, source_type="telegram")
            with patch.object(main, "translate_to_sorani", side_effect=lambda value: value):
                job = self.run_agent([row], load([SPORTS])[0])
            self.assertIn("one", job, lead)
            self.assertTrue(job["one"]["prepared"]["title"].startswith("یانەکە لە یاری کۆتاییدا"), lead)

    def test_headline_the_translator_leaves_unchanged_uses_the_translated_story(self):
        row = self.item(title="واشنتن بوست", content="The club won the final match. " * 6)
        translated = self.item()["content"].strip()
        with patch.object(main, "translate_to_sorani",
                          side_effect=lambda value: value if value == "واشنتن بوست" else translated):
            job = self.run_agent([row], load([SPORTS])[0])
        self.assertTrue(job["one"]["prepared"]["title"].startswith("یانەکە لە یاری کۆتاییدا"))

    def test_untranslated_story_is_still_held(self):
        row = self.item(title="", content="🔴\nThe club won the final match. " * 6)
        with patch.object(main, "translate_to_sorani", side_effect=lambda value: value):
            self.assertEqual(self.run_agent([row], load([SPORTS])[0]), {})

    def test_international_channels_give_only_fresh_regional_stories(self):
        now = datetime.now(timezone.utc)
        def row(ident, text, hours):
            return {"id": ident, "title": "", "content": text,
                    "source_published_at": (now - timedelta(hours=hours)).isoformat()}
        rows = [row("fresh", "غارة إسرائيلية على جنوب لبنان", 1), row("old", "غارة إسرائيلية على جنوب لبنان", 7),
                row("far", "Heavy snow closes roads in northern Canada", 1)]
        with patch.object(main, "collect_configured_agent", return_value=rows):
            kept = main.collect_international_channels(agent_config.load()[0]["international"], set())
        self.assertEqual([item["id"] for item in kept], ["fresh"])

    def test_telegram_footer_is_not_part_of_the_story(self):
        story = "خبر من بغداد\nXi Jinping visits Iraq\nتابعت الحكومة العراقية الملف"
        for footer in ("اقرأ المزيد 👇\nhttps://example.org/1", "للمزيد :\nwww.example.org\nكما يمكنكم متابعتنا ايضا\nX\n|\nفيسبوك\n|\nانستغرام",
                       "تابع حسابنا في تلغرام على\n@enabbaladi", "🔔 اشترك بقناة التيليجرام:\nt.me/televisionsyria",
                       "التفاصيل على الرابط\nhttps://sana.sy/?p=1\nتابعونا على التلغرام\n@isna94"):
            self.assertEqual(main.without_footer_lines(story + "\n" + footer), story, footer)
        self.assertEqual(main.without_footer_lines("Read more about Iraq's budget"), "Read more about Iraq's budget")

    def test_configured_feed_name_is_credited(self):
        feed = b"""<rss><channel><title>Home Page</title><item><title>Talks resume in Baghdad</title>
            <link>https://example.org/1</link><description>Text</description></item></channel></rss>"""
        with patch.object(main.requests, "get", return_value=Mock(content=feed)):
            for names, expected in (({"https://example.org/feed": "Example News"}, "Example News"), ({}, "Home Page")):
                rows = main.fetch_rss_news(set(), ["https://example.org/feed"], names)
                self.assertEqual(rows[0]["source_name"], expected)

    def test_quick_stories_do_not_wait_for_international_pages(self):
        finish = threading.Event()
        drained = []

        def slow_international(seen, state=None):
            self.assertTrue(finish.wait(10), "quick stories waited for the international pages")
            state["last_international_poll_at"] = "2026-12-26T00:00:00+00:00"
            return []

        def distribute(state, seen, **kwargs):
            drained.append((sorted(state.get("distribution_outbox", {})), kwargs.get("max_per_destination")))
            if state.get("distribution_outbox"):
                finish.set()

        agents = {**load([SPORTS])[0], "international": agent_config.load()[0]["international"]}
        store = self.run_store([self.item()], agents, fetch_international_news=slow_international,
                               run_distribution=distribute)
        self.assertEqual(drained[1], (["one"], {"telegram": 0, "pna": 25, "wordpress": 25}))
        self.assertEqual(store.state["last_international_poll_at"], "2026-12-26T00:00:00+00:00")

    def test_stories_are_translated_together_and_each_text_once(self):
        first, second = threading.Event(), threading.Event()
        calls, lock = [], threading.Lock()
        stories = {"The club won the final match. " * 6: "one", "The coach left the team today. " * 6: "two"}

        def translate(text):
            with lock:
                calls.append(text)
                (second if first.is_set() else first).set()
            self.assertTrue(second.wait(10), "stories were translated one after the other")
            topic = "یانەکە" if "club" in text else "ڕاهێنەرەکە"
            return (topic + " لە یاری کۆتاییدا سەرکەوتنێکی گەورەی بەدەست هێنا. " + topic + " ئەمڕۆ ڕۆیشت. ") * 2

        rows = [self.item(id=ident, title="", content=text) for text, ident in stories.items()]
        with patch.object(main, "translate_to_sorani", side_effect=translate), \
                patch.object(main.editorial, "find_duplicate", return_value=None):
            jobs = self.run_agent(rows, load([SPORTS])[0])
        self.assertEqual(set(jobs), {"one", "two"})
        self.assertEqual(len(calls), len(set(calls)))

    def test_run_log_says_why_translation_did_not_answer(self):
        with patch.dict(main.TRANSLATE_ERRORS, clear=True), patch.object(main.time, "sleep"), \
                patch.object(main, "TRANSLATE_SERVICE_FAILED", False), \
                patch.object(main.requests, "post", side_effect=[
                    Mock(ok=False, status_code=429), main.requests.ConnectionError(), Mock(ok=False, status_code=429)]):
            self.assertIsNone(main.translate_to_sorani("text"))
            self.assertEqual(main.TRANSLATE_ERRORS, {"translation_http_429": 2, "translation_connectionerror": 1})

    def test_quick_round_gives_telegram_the_remaining_time(self):
        self.assertEqual([main.final_delivery_seconds(elapsed) for elapsed in (60, 120, 200, 400, 500)],
                         [170, 145, 90, 30, 10])

    def test_failed_translation_is_tried_again_in_the_same_round(self):
        row = self.item(title="", content="The club won the final match. " * 6)
        translated, calls = self.item()["content"].strip(), []

        def translate(text):
            calls.append(text)
            if len(calls) == 1:
                main.TRANSLATE_SERVICE_FAILED = True
                return None
            return translated

        with patch.object(main, "translate_to_sorani", side_effect=translate):
            self.assertIn("one", self.run_agent([row], load([SPORTS])[0]))

    def test_story_the_translator_keeps_failing_on_waits_behind_the_others(self):
        rows = [self.item(id="bad", translation_failures=2), self.item(id="good")]
        self.assertEqual(main.choose_pending(rows, {}, set())["id"], "good")
        self.assertEqual(main.choose_pending(rows, {}, {"good"})["id"], "bad")

    def test_sports_story_goes_only_to_pna(self):
        agents = {k: v for k, v in agent_config.load()[0].items() if k != "economy"}
        with patch.object(main.health_bridge, "receive", return_value=[]):
            job = self.run_agent([self.item(agent_key="sports")], agents)["one"]
        self.assertEqual({d: t["status"] for d, t in job["targets"].items()},
                         {"pna": "queued", "telegram": "disabled", "wordpress": "disabled"})
        self.assertEqual(job["article"]["agent_key"], "sports")

    def test_sports_wait_behind_other_desks(self):
        rows = [self.item(id="s", agent_key="sports", title="عاجل: هدف", topics=["sports"]),
                self.item(id="n", agent_key="telegram", topics=["kurdistan"])]
        self.assertEqual(main.choose_pending(rows, {}, set())["id"], "n")
        self.assertEqual(main.choose_pending(rows, {}, {"n"})["id"], "s")
        self.assertEqual([r["id"] for r in sorted(rows, key=main.waits_last)], ["n", "s"])

    def test_stars_and_european_leagues_lead_the_sports_desk(self):
        sports = agent_config.load()[0]["sports"]
        for title in ("Mbappe scores twice", "Liverpool & Chelsea eye Carreras", "رونالدو: الهدف 1000 أهم",
                      "ڕیاڵ مەدرید یارییەکەی بردەوە", "وبرشلونة يفوز"):
            self.assertTrue(agent_config.leads(sports, title), title)
        for title in ("NBA trade news", "الأهلي يفوز في الدوري المصري", "Osaka returns"):
            self.assertFalse(agent_config.leads(sports, title), title)
        rows = [self.item(id="a", agent_key="sports", title="Cycling news", topics=["sports"], source_name="A"),
                self.item(id="b", agent_key="sports", title="Haaland injured", topics=["sports"], source_name="B")]
        self.assertEqual(main.choose_pending(rows, {}, set())["id"], "b")

    def test_large_desk_takes_only_recent_stories(self):
        now = datetime.now(timezone.utc)
        rows = [self.item(id=str(h), source_published_at=(now - timedelta(hours=h)).isoformat()) for h in (1, 20)]
        with patch.object(main, "fetch_rss_news", return_value=rows), patch.object(main, "fetch_kurdish_news", return_value=[]):
            agent = agent_config.parse_agent({"key": "x", "priority": 3, "sources": [
                {"type": "rss", "url": "https://example.org/feed"}]})
            self.assertEqual([r["id"] for r in main.collect_configured_agent(agent, set())], ["1"])

    def test_story_with_only_a_day_is_kept_that_day(self):
        today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        self.assertFalse(main.too_old({"source_published_at": today.isoformat()}, main.LAST_MAX_AGE))
        self.assertTrue(main.too_old({"source_published_at": (today - timedelta(days=2)).isoformat()}, main.LAST_MAX_AGE))

    def test_iraqi_media_go_to_pna_before_sports(self):
        iraq = agent_config.load()[0]["iraq"]
        self.assertEqual((iraq["destinations"], iraq["relevance"], iraq["priority"]), (("pna",), "regional", 3))
        self.assertGreaterEqual(len(iraq["sources"]), 20)
        rows = [self.item(id="s", agent_key="sports", title="Messi scores", topics=["sports"]),
                self.item(id="i", agent_key="iraq", title="بغداد", topics=["iraq"]),
                self.item(id="n", agent_key="telegram", topics=["kurdistan"])]
        done, order = set(), []
        for _ in rows:
            done.add(main.choose_pending(rows, {}, done)["id"])
            order.append((done - set(order)).pop())
        self.assertEqual(order, ["n", "i", "s"])

    def test_iraqi_article_links(self):
        sites = {s["host"]: s for s in agent_config.websites(agent_config.load()[0]["iraq"])}
        for host, path, wanted in (("shafaq.com", "/ar/أمـن/اعتقال-ر-يس-مجلس-محافظة-بغداد", True),
                                   ("shafaq.com", "/ar/اقتصـاد/سعر-صرف-الدولار-في-بغداد-اليوم", False),
                                   ("newsabah.com", "/newspaper/319181", True), ("mustaqila.com", "/about/", False),
                                   ("nasiriyah.org", "/ar/post/88951/خبر", True)):
            self.assertEqual(bool(main.kurdish_sources._article_url("https://" + host + path, sites[host])), wanted, path)

    def test_large_desks_have_a_time_limit_each(self):
        clock = [1000.0]
        def translate(text):
            clock[0] += 1
            word = "".join("ئبتجدرزسشعغ"[int(d)] for d in str(int(clock[0])))
            return f"وەرگێڕانی کوردیی هەواڵی {word} کە {word * 2} بە تەواوی {word * 3} ئامادە کراوە"
        rows = [self.item(id=key + str(i), agent_key=key, title=f"Story {key} number {i} about something new",
                          content=f"Report {i} of {key}. " * 20, topics=["x"], source_name=f"{key}{i}")
                for key in ("iraq", "sports") for i in range(40)]
        run, state, seen = main.PreparationRun(1000.0), {}, set()
        with patch.object(main.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(main.full_stories, "complete", return_value=set()), \
                patch.object(main, "TRANSLATORS", 1), patch.object(main, "translate_to_sorani", side_effect=translate), \
                patch.object(main, "PRIVATE_STORE", Mock(state=state, seen=seen)), \
                patch.object(main, "INDEPENDENT_DISTRIBUTION", True):
            main.prepare_pending(state, seen, rows, run)
        # Each desk stops soon after its limit, and one cannot use the other's time.
        self.assertEqual(set(run.last_seconds), {"iraq", "sports"})
        for seconds in run.last_seconds.values():
            self.assertTrue(main.LAST_SECONDS <= seconds < main.LAST_SECONDS + 2 * main.TRANSLATE_AHEAD + 2, seconds)
        self.assertTrue(rows)

    def test_live_page_shows_the_configured_source_name(self):
        with patch.object(main.live_signals, "checking") as checking, \
                patch.object(main.requests, "get", side_effect=OSError):
            main.fetch_rss_news(set(), ["https://almadapaper.net/feed/"], {"https://almadapaper.net/feed/": "المدى"})
        checking.assert_called_once_with("المدى")

    def test_live_blog_is_not_a_report(self):
        xml = ("<rss version='2.0'><channel><item><title>live</title><link>https://example.org/live-blog/1</link></item>"
               "<item><title>report</title><link>https://example.org/news/1</link></item></channel></rss>")
        with patch.object(main.requests, "get", return_value=Mock(content=xml.encode())):
            self.assertEqual([r["title"] for r in main.fetch_rss_news(set(), ["https://example.org/feed"])], ["report"])

    def test_health_goes_only_to_pna(self):
        job = self.run_agent([self.item(health_inbox=True, agent_key="health", source_type="health")],
                             agent_config.load()[0])["one"]
        self.assertEqual({d: t["status"] for d, t in job["targets"].items()},
                         {"pna": "queued", "telegram": "disabled", "wordpress": "disabled"})
        self.assertEqual(job["priority"], 2)

    def test_local_public_affairs_are_relevant_without_a_place_name(self):
        for title in ("حکومەتی هەرێم مووچەی مانگی دوازدە دابەش دەکات", "پەرلەمان یاسای نوێی پەسەند کرد",
                      "ئەنجومەنی وەزیران کۆبوونەوەی ئاسایی خۆی ئەنجام دا"):
            self.assertTrue(editorial.assess_relevance(title, title)["regional_match"], title)
        self.assertFalse(editorial.assess_relevance("یانەیەکی ئیسپانی یاریزانێکی کڕی", "")["regional_match"])

    def test_regional_leaders_and_groups_are_relevant_without_a_country_name(self):
        for title in ("الرئيس التركي يلتقي نظيره الروسي", "الجيش السوري يدخل المدينة", "نتنياهو يتوعد بالرد",
                      "الحوثيون يعلنون استهداف سفينة", "Hamas and Hezbollah reject the plan",
                      "Netanyahu addresses parliament", "وزیر خارجه ترکیه وارد شد", "باكستان تعلن وقف النار"):
            self.assertTrue(editorial.assess_relevance(title, title)["regional_match"], title)
        for title in ("زلزال يضرب اليابان", "البنك المركزي الأوروبي يرفع الفائدة", "Snow closes roads in Canada"):
            self.assertFalse(editorial.assess_relevance(title, title)["regional_match"], title)

    def test_new_feed_does_not_publish_its_archive(self):
        def entry(number, age):
            when = (datetime.now(timezone.utc) - age).strftime("%a, %d %b %Y %H:%M:%S +0000")
            return f"<item><title>story {number}</title><link>https://example.org/{number}</link><pubDate>{when}</pubDate></item>"
        xml = "<rss version='2.0'><channel>" + entry(1, timedelta(hours=1)) + entry(2, timedelta(days=9)) + "</channel></rss>"
        with patch.object(main.requests, "get", return_value=Mock(content=xml.encode())):
            rows = main.fetch_rss_news(set(), ["https://example.org/feed"])
        self.assertEqual([r["title"] for r in rows], ["story 1"])


if __name__ == "__main__":
    unittest.main()
