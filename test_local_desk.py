import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from bs4 import BeautifulSoup

import editorial
import kurdish_sources as ks


def post(channel, text):
    return {"source": f"تێلیگرام (@{channel})", "source_name": "channel title", "title": "", "content": text}


def kept(item):
    return (editorial.assess_relevance(item["title"], item["content"])["regional_match"]
            or editorial.local_desk_match(item))


class LocalNewsTests(unittest.TestCase):
    """Real posts of 2026-12-24 to 27 which the regional check had refused."""

    def test_local_news_is_kept(self):
        for channel, text in (
            ("basnewsmedia", "له‌ هه‌ولێر هه‌فته‌ی دوو جار، به‌نزینی 750 دیناری به‌ تاكسی ده‌درێت"),
            ("basnewsmedia", "هاتوچۆی كۆیه‌: لە جووتسایدی ئیسکان ئۆتۆمبێلێک لە جۆری MG لای دا"),
            ("basnewsmedia", "گەنجێکی خه‌ڵكی سه‌ر به‌ قه‌زای به‌رده‌ڕه‌ش گیانی لەدەست دا"),
            ("basnewsmedia", "📌 ئاگرەکەی ئەمڕۆی پاڵاوگەی بێجی، هێشتا کۆنترۆڵ نەکراوە"),
            ("brakingnews24", "📌 نرخی 100 دۆلار بەرامبەر 168 هەزار و 500 دینارە."),
            ("brakingnews24", "🔴 هەیبەت حەلبووسی: گەندەڵی مەترسییەکەی لە تیرۆر کەمتر نییە.."),
            ("brakingnews24", "زەیدی: ئەم سووپایەی ئێستا تەنیا سووپایەکی نیشتمانییە"),
            ("payam_digital", "کەشناسی هەرێم پێشبینییەکانی کەش و هەوای بڵاوکردەوە"),
            ("XendanWeb", "🔻 سەرۆکی نوێنەرایەتیی هەرێم: بودجە وەک کارتی گوشار بەکاردەهێندرێت"),
            ("baghdadtoday", "القائد العام يوجه برفع الإنذار والاستعداد القتالي إلى أقصى المستويات بعموم البلاد"),
            ("baghdadtoday", "النفط تحدد توجهات جديدة لتطوير المصافي وتعزيز كفاءتها الإنتاجية والتشغيلية"),
            ("baghdadtoday", "أمطار وانخفاض بدرجات الحرارة.. تفاصيل طقس البلاد حتى الخميس"),
            ("RudawArabic", "مخاوف أمنية تعرقل عودة غالبية نازحي العوجة"),
            ("RudawArabic", "النزاهة تعتقل أكثر من 15 متهماً بينهم مسؤول رفيع سابق بشركة نفط الشمال"),
            # Refused in the first live rounds after the change:
            ("utviraq", "جهاز مكافحة الإرهـ..ـاب: المساس بأمن المواطنين خط أحمر"),
            ("utviraq", "تكليف الفريق الركن سعد عريبي قائدا للقوة البحرية واللواء الركن محمد رشيد قائدا للدفاع الجوي"),
            ("media964", "مديرة التقاعد الجديدة تبدأ مهام عملها.. أسيل العبادي تعد بالأفضل"),
            ("Kurdistan24news", "🔴 کەمێک لەمەوبەر بە درۆن هێرش کرایە سەر بارەگای سازمانی خەبات لە تۆپزاوە"),
        ):
            with self.subTest(text=text):
                self.assertTrue(kept(post(channel, text)))
        for title in ("Li dibstanên Qamişloyê darên Serwû çandin", "Li Humsê cenazeyê zilamekî hat dîtin"):
            self.assertTrue(editorial.assess_relevance(title)["regional_match"], title)

    def test_foreign_and_light_posts_stay_out(self):
        for channel, text in (
            ("Kurdistan24news", "● میگێل دیاز کانێل، سەرۆکی کوبا، رایگەیاند وڵاتەکەی خۆی بەدەستەوە نادات"),
            ("Kurdistan24news", "● ڤلادیمیر پووتن، سەرۆکی رووسیا ئامادەییی وڵاتەکەی راگەیاند"),
            ("payam_digital", "ئاندی بێرنهام، سەرۆکوەزیرانی بەریتانیا، ڕایگەیاند کە پێدانی مۆبایل بە منداڵ"),
            ("baghdadtoday", "ليس عدد ساعات النوم وحده.. توقيت النوم وإضاءة الليل يرتبطان بمخاطر على القلب"),
            ("baghdadtoday", "مأساة في البرازيل.. 13 قتيلاً و8 مصابين بحريق دار للمسنين"),
            ("RudawArabic", "باريس سان جيرمان يجهز عرضاً ضخماً لضم نجم يوفنتوس"),
            ("avamediia", "باشترین سەرتاشی 2026، لای تۆ کێیە؟ تاگی بکە و سوپاسی بکە"),
            ("SabrenNewss", "لا تراجع حتى نهاية الطريق السلام على العباس"),
        ):
            with self.subTest(text=text):
                self.assertFalse(kept(post(channel, text)))

    def test_only_local_newsrooms_are_trusted(self):
        text = "وزارة النفط تعلن زيادة الإنتاج"
        self.assertTrue(editorial.local_desk_match(post("baghdadtoday", text)))
        self.assertFalse(editorial.local_desk_match(post("France24_ar", text)))

    def test_configured_sources_exist(self):
        rules = editorial.load_policy()["local_desk"]
        with open("agents.json", encoding="utf-8") as f:
            sources = [s for a in json.load(f)["agents"] for s in a.get("sources", [])]
        known = ({s.get("channel") for s in sources} | {s.get("name") for s in sources}
                 | {spec["name"] for spec in ks.SITES})
        self.assertEqual(set(rules["newsrooms"]) - known, set())


class PageChecksTests(unittest.TestCase):
    SPEC = {"name": "Test", "url": "https://example.com/", "host": "example.com",
            "pattern": r"^/n/\d+$", "query": None}

    def read(self, checks, count=6):
        home = BeautifulSoup("".join(f'<a href="/n/{i}">x</a>' for i in range(count)), "html.parser")
        reads = []

        def page(url, host):
            if url == self.SPEC["url"]:
                return home
            reads.append(url[-1])
            return None
        with patch.object(ks, "_read_html", page):
            ks._read_site(self.SPEC, set(), checks)
        return reads

    def test_pages_without_a_story_do_not_block_the_next(self):
        checks = {}
        self.assertEqual(self.read(checks), ["0", "1", "2"])
        self.assertEqual(self.read(checks), ["3", "4", "5"])

    def test_a_page_is_tried_again_later(self):
        checks = {}
        self.read(checks)
        ks.prune_checks(checks, datetime.now(timezone.utc) + timedelta(minutes=20))
        self.assertEqual(len(checks), 3)
        ks.prune_checks(checks, datetime.now(timezone.utc) + timedelta(minutes=31))
        self.assertEqual(checks, {})


class FirstDateTests(unittest.TestCase):
    def date(self, html):
        return ks._published_at(BeautifulSoup(html, "html.parser"), "pukmedia.com")

    def test_formats(self):
        self.assertEqual(self.date("<title>2027</title><p>ساڵی 2027 مووچە</p><b>06:55 PM - 2026-12-27</b><b>01:00 AM - 2020-01-01</b>").isoformat(),
                         "2026-12-27T18:55:00+03:00")
        self.assertEqual(self.date("<b>12:05 AM - 2026/12/27</b>").isoformat(), "2026-12-27T00:05:00+03:00")
        self.assertEqual(self.date("<li>2026-12-27</li>").isoformat(), "2026-12-27T00:00:00+03:00")
        self.assertIsNone(self.date("<p>لە ساڵی 2017</p>"))

    def test_page_with_two_detail_boxes_gives_the_story(self):
        story = "سەرۆک کۆماری ئێران دەڵێت مووچە لە ساڵی داهاتوودا زیاد دەکرێت. " * 4
        page = BeautifulSoup(f'<div class="detail"><h1>مووچەی ئێران زیاد دەکرێت</h1><div>01:05 PM</div></div>'
                             f'<div class="detail"><img><p>{story}</p></div>', "html.parser")
        self.assertIn("مووچە", ks._article_text(page, True, "gksat.tv")[1])


if __name__ == "__main__":
    unittest.main()
