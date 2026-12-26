"""Major events outside the region (major events only). Most headlines are real ones from 2026-12-26."""
from datetime import datetime, timedelta, timezone
import unittest

import editorial
import international_sources as intl
import main

NOW = datetime(2026, 12, 26, 8, tzinfo=timezone.utc)

MAJOR = {
    "#عاجل | هيئة الطوارئ الأوكرانية: مقتل شخص وإصابة 13 جراء هجوم روسي على العاصمة كييف": "war:ukraine",
    "دوای کۆتاییهاتنی ئاگربەست، هێرشەکانی سەر کیێڤ دەستیپێکردەوە": "truce:ukraine",
    "🔴 تەنیا چەند کاتژمێرێک دوای کۆتاییهاتنی ئاگربەستی کریسمس، روسیا هێرشی موشەکی کردە سەر کیێڤی پایتەختی ئۆکرانیا": "truce:ukraine",
    "عقب انتهاء الهدنة الأولى.. روسيا تشن ضربة على أوكرانيا بأسلحة عالية الدقة": "truce:ukraine",
    "رانش زمین در اکوادور ۱۷ کشته داشت": "disaster:17",
    "مأساة في البرازيل.. 13 قتيلاً و8 مصابين بحريق دار للمسنين": "disaster:13",
    "آتش‌سوزی در یک خانه سالمندان در برزیل ۱۳ کشته و ۸ مجروح بر جای گذاشت": "disaster:13",
    "Death toll in Peru rises to 73 after mudslide triggered by heavy rains": "disaster:73",
    "هجوم بوكو حرام.. ارتفاع حصيلة قتلى الجيش التشادي إلى 56": "war:sahel",
    "زلزال بقوة 7.1 درجات يضرب اليابان": "disaster:earthquake",
    "بوومەلەرزەیەکی بەهێزی ٧.٤ پلەیی لە فلیپین": "disaster:earthquake",
    "Magnitude 7 earthquake hits Chile": "disaster:earthquake",
    "Tsunami warning issued after quake off Chile": "disaster:tsunami",
    "Military coup reported in Madagascar": "upheaval:",
}
MINOR = (
    "زلزال يضرب اليابان", "Earthquake injures 7 in Chile", "Magnitude 4.8 earthquake shakes Chile", "البنك المركزي الأوروبي يرفع الفائدة",
    "Canadian PM Mark Carney on AI: We deserve a seat at the table for several reasons",
    "Do you think that Trump's friendship with Putin is standing in the way of a ceasefire in Ukraine?",
    "ئیلۆن مەسک: لە 2027 ژیریى دەستکرد توانای مرۆڤ تێدەپەڕێنێت",
    "بەرمیلێک نەوتی خاوی برێنت بە نزیكەی 91 دۆلارە", "عاصفة قوية تضرب الولايات المتحدة وتربك آلاف الرحلات الجوية",
    "گزارش یورنیوز از سالروز زلزله بم؛ جلوه‌ ای از همبستگی جهانی", "رصد سفينة حربية أميركية قبالة سواحل كوبا",
    "تصاویر دیده نشده از لحظات پس از زلزله بم در سال ۱۳۸۲ زمین‌لرزه‌ای به بزرگی ۶.۶ ریشتر",
    "أوروبا تودع الغاز المسال الروسي وموسكو تبحث عن أسواق بديلة", "رافينيا على موعد مع رقم تاريخي بقميص برشلونة",
    "French superstar Wembanyama scores 41 to blast Spurs past Knicks", "Snow closes roads in Canada",
    "چگونه یک خانه امن برای زلزله داشته باشیم", "بارش سنگین برف در کشمیرِ هند قربانی گرفت",
    "Chinese workers killed time while 41 films ran", "البنك المركزي: تقرير مالي عن ضربات السوق",
    "نزیکەی هەشت ملیۆن کەس لە ئەمریکا نەخۆشیی ئاڵزهایمەریان هەیە",
)


class WorldEventTests(unittest.TestCase):
    def test_major_events_are_named(self):
        for title, key in MAJOR.items():
            with self.subTest(title=title):
                self.assertEqual(editorial.world_event(title, NOW), key)

    def test_other_world_news_stays_out(self):
        for title in MINOR:
            with self.subTest(title=title):
                self.assertEqual(editorial.world_event(title, NOW), "")

    def test_international_desk_lets_major_events_in(self):
        self.assertTrue(intl.is_relevant("Russian missiles strike Kyiv", ""))
        self.assertFalse(intl.is_relevant("Canada opens a new museum", "Fighting continued in Ukraine after an attack."))

    def test_same_event_is_taken_once_an_hour(self):
        state = {}
        self.assertTrue(main.world_event_is_new(state, "war:ukraine", NOW))
        self.assertFalse(main.world_event_is_new(state, "war:ukraine", NOW + timedelta(minutes=59)))
        self.assertTrue(main.world_event_is_new(state, "disaster:17", NOW + timedelta(minutes=59)))
        self.assertTrue(main.world_event_is_new(state, "war:ukraine", NOW + timedelta(minutes=60)))

    def test_region_goes_before_the_world(self):
        world = {"id": "w", "source": "a", "topics": ["world"]}
        region = {"id": "r", "source": "b", "topics": ["iraq"]}
        self.assertEqual(main.choose_pending([world, region], {}, set())["id"], "r")
        self.assertEqual(main.choose_pending([world], {}, set())["id"], "w")

    def test_iraqi_provinces_and_other_spellings_are_regional(self):
        for title in ("وفاة شقيقتين في كركوك بسبب غاز مدفأة", "نزاع عشائري يؤدي الى استنفار أمنى في المثنى",
                      "هێرشکرایەوە سەر کەشتییەکی نەوتهەڵگر لە بەندەری بەسڕە", "خلال 24 ساعة.. الإطاحة بمتهمين في بابل"):
            with self.subTest(title=title):
                self.assertTrue(editorial.assess_relevance(title)["regional_match"])


if __name__ == "__main__":
    unittest.main()
