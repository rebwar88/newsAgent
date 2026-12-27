"""Persian and Gregorian months in Persian news. Most phrases are real ones from 2026-12-27."""
from datetime import datetime, timezone
import re
import unittest
from unittest.mock import Mock, patch

import main
import persian_dates as pd

NOW = datetime(2026, 12, 27, 16, tzinfo=timezone.utc)


def shown(text):
    """The text as it reads when the translator leaves everything but the dates."""
    protected, dates = pd.protect(text, NOW)
    return pd.restore(protected, dates)


class CalendarTests(unittest.TestCase):
    def test_known_days(self):
        for solar, day in {(1405, 10, 6): (2026, 12, 27), (1405, 1, 1): (2026, 3, 21), (1404, 1, 1): (2025, 3, 21),
                           (1403, 12, 30): (2025, 3, 20), (1357, 11, 22): (1979, 2, 11), (1382, 10, 5): (2003, 12, 26),
                           (1399, 12, 30): (2021, 3, 20), (1401, 6, 25): (2022, 9, 16), (1408, 12, 30): (2030, 3, 20)}.items():
            with self.subTest(solar=solar):
                self.assertEqual(pd.to_gregorian(*solar).timetuple()[:3], day)

    def test_days_that_do_not_exist(self):
        for solar in ((1405, 10, 31), (1405, 12, 30), (1405, 13, 1), (1405, 1, 0)):
            with self.subTest(solar=solar):
                self.assertIsNone(pd.to_gregorian(*solar))

    def test_every_month_has_its_own_names(self):
        for number, (solar, kurdish) in enumerate(zip(
                "فروردین اردیبهشت خرداد تیر مرداد شهریور مهر آبان آذر دی بهمن اسفند".split(), pd.KURDISH_SOLAR), 1):
            with self.subTest(month=solar):
                day = pd.to_gregorian(1405, number, 5)
                self.assertEqual(shown(f"روز ۵ {solar} ۱۴۰۵ بود"),
                                 f"روز {day.day}ی {pd.KURDISH[day.month - 1]}ی {day.year} بود")
                self.assertEqual(shown(f"در {solar}‌ماه ۱۴۰۴ بود"), f"در {kurdish}ی 1404ی هەتاوی بود")
        for number, name in enumerate("ژانویه فوریه مارس آوریل مه ژوئن ژوئیه اوت سپتامبر اکتبر نوامبر دسامبر".split()):
            with self.subTest(month=name):
                self.assertEqual(shown(f"روز ۲۷ {name} گفت"), f"روز 27ی {pd.KURDISH[number]} گفت")


class PhraseTests(unittest.TestCase):
    def test_dates(self):
        for source, expected in {
            "روز یکشنبه ۶ دی در مراسم": "روز یکشنبه 27ی کانوونی یەکەم در مراسم",
            "یک‌شنبه ششم دی اعلام کرد": "یک‌شنبه 27ی کانوونی یەکەم اعلام کرد",
            "عصر امروز یکشنبه ششم دی‌ماه ۱۴۰۵ تا": "عصر امروز یکشنبه 27ی کانوونی یەکەمی 2026 تا",
            "شنبه ۲۶ دسامبر (۵ دی) به وقت محلی": "شنبه 26ی کانوونی یەکەم به وقت محلی",
            "شنبه پنجم دی (۲۶ دسامبر) گفت": "شنبه 26ی کانوونی یەکەم گفت",
            "پنجشنبه، سوم دی و ۲۴ دسامبر، در": "پنجشنبه، 24ی کانوونی یەکەم، در",
            "۸ و ۹ ژانویه (۱۸ و ۱۹ دی‌ماه) زیر": "8ی کانوونی دووەم و 9ی کانوونی دووەم زیر",
            "از ۲۶ دی‌ماه تا ۸ بهمن‌ماه در": "از 16ی کانوونی دووەم تا 28ی کانوونی دووەم در",
            "از ۱۹ به ۲۶ دی تغییر کرد": "از 9ی کانوونی دووەم به 16ی کانوونی دووەم تغییر کرد",
            "از اول تا پنجم دی ماه، ۱۲۳۳ مورد": "از 22ی کانوونی یەکەم تا 26ی کانوونی یەکەم، ۱۲۳۳ مورد",
            "تا پنجم دی\u200c افزایش": "تا 26ی کانوونی یەکەم\u200c افزایش",
            "تا بیست و پنجم دی ادامه": "تا 15ی کانوونی دووەم ادامه",
            "این تصادف ۲۳ آبان در محور": "این تصادف 14ی تشرینی دووەم در محور",
            "متولد ۵ دی ۱۳۸۳ بود": "متولد 25ی کانوونی یەکەمی 2004 بود",
            "در تاریخ ۱۴۰۵/۱۰/۰۶ امضا شد": "در تاریخ 27ی کانوونی یەکەمی 2026 امضا شد",
            "اعتبار تا 30 دی ثبت": "اعتبار تا 20ی کانوونی دووەم ثبت",
            "روز ۴ تیر اعلام شد": "روز 25ی حوزەیران اعلام شد",
        }.items():
            with self.subTest(source=source):
                self.assertEqual(shown(source), expected)

    def test_month_without_a_day(self):
        for source, expected in {
            "اعتراضات دی‌ماه ۱۴۰۴ است": "اعتراضات بەفرانباری 1404ی هەتاوی است",
            "تا پایان دی‌ماه امتحانات": "تا پایان بەفرانبار امتحانات",
            "ابوعیسی در آبان ۱۴۰۴، پس": "ابوعیسی در گەڵاڕێزانی 1404ی هەتاوی، پس",
            "تا نیمه آذر به حدود": "تا نیمه سەرماوەز به حدود",
            "در هفته اول دی گفت": "در هفته اول بەفرانبار گفت",
            "نوجوانانی که در اعتراضات دی و بهمن بودند": "نوجوانانی که در اعتراضات بەفرانبار و ڕێبەندان بودند",
            "در نوامبر ۲۰۲۵ گفت": "در تشرینی دووەمی 2025 گفت",
            "تا ژانویه ادامه دارد": "تا کانوونی دووەم ادامه دارد",
        }.items():
            with self.subTest(source=source):
                self.assertEqual(shown(source), expected)

    def test_a_different_published_date_is_not_hidden(self):
        self.assertEqual(shown("یک‌شنبه ۶ دی (۷ دسامبر) گفت"), "یک‌شنبه 27ی کانوونی یەکەم (7ی کانوونی یەکەم) گفت")

    def test_words_that_only_look_like_a_month_stay(self):
        for text in ("بانک مهر ایران تندیس گرفت", "به خبرنگار مهر اعلام کرد", "از مهر ۱۵۹ نفر جان باختند",
                     "او با ۳ تیر کشته شد", "رضا شهریور در نورآباد", "کوهنوردان در بهمن گرفتار شدند",
                     "توپ به اوت رفت و جاده در مه بود", "۳۱ دی وجود ندارد گفت", "نسبت ۱۲۳۴/۵ است و ۵۰ درصد",
                     "أعلنت الوزارة يوم 27 مارس قرارها", "The ministry said on December 27", "۳ تیراندازی در شهر گزارش شد"):
            with self.subTest(text=text):
                self.assertEqual(pd.protect(text, NOW), (text, []))

    def test_solar_year_is_the_one_nearest_to_today(self):
        # 30 Esfand exists in 1403 only; the first days of January still belong to Dey of the running year.
        self.assertEqual(pd.restore(*pd.protect("روز ۱۱ دی گفت", datetime(2027, 1, 2, tzinfo=timezone.utc))),
                         "روز 1ی کانوونی دووەم گفت")


class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.protected, self.dates = pd.protect("روز ۶ دی گفت که از ۲ بهمن آغاز می‌شود", NOW)

    def test_translator_may_turn_the_numbers_round_or_use_other_digits(self):
        self.assertEqual(pd.restore("لە [12/27] وتی لە [٢٢/١] دەست پێدەکات", self.dates),
                         "لە 27ی کانوونی یەکەم وتی لە 22ی کانوونی دووەم دەست پێدەکات")

    def test_lost_date_is_noticed(self):
        self.assertIsNone(pd.restore("لە [12/27] وتی دەست پێدەکات", self.dates))

    def test_mirrored_days_in_one_text_are_not_mixed_up(self):
        protected, dates = pd.protect("از ۴ مه تا ۵ آوریل گفت", NOW)
        self.assertEqual(pd.restore(protected, dates), "از 4ی ئایار تا 5ی نیسان گفت")


class TranslationTests(unittest.TestCase):
    SOURCE = "محمد اسلامی، رئیس سازمان انرژی اتمی ایران، روز یکشنبه ۶ دی در مراسمی گفت."

    def answer(self, *texts):
        return [Mock(ok=True, status_code=200, json=Mock(return_value=[[[text]]])) for text in texts]

    def test_date_never_reaches_the_translator_as_a_month_name(self):
        with patch.object(main.requests, "post", side_effect=self.answer(
                "محەممەد ئیسلامی، سەرۆکی ڕێکخراوی وزەی ئەتۆمی ئێران، ڕۆژی یەکشەممە [12/27] لە ڕێوڕەسمێکدا وتی.")) as post:
            result = main.translate_to_sorani(self.SOURCE)
        self.assertNotRegex(post.call_args.kwargs["data"]["q"], "دی(?!\\w)|دسامبر")
        self.assertIn("یەکشەممە 27ی کانوونی یەکەم لە", result)

    def test_lost_date_is_asked_again_as_plain_numbers(self):
        with patch.object(main.requests, "post", side_effect=self.answer(
                "محەممەد ئیسلامی، سەرۆکی ڕێکخراوی وزەی ئەتۆمی ئێران، ڕۆژی یەکشەممە لە ڕێوڕەسمێکدا وتی.",
                "محەممەد ئیسلامی، سەرۆکی ڕێکخراوی وزەی ئەتۆمی ئێران، ڕۆژی یەکشەممە 27/12/2026 لە ڕێوڕەسمێکدا وتی.")) as post:
            result = main.translate_to_sorani(self.SOURCE)
        self.assertIn("27/12/2026", post.call_args.kwargs["data"]["q"])
        self.assertIn("27/12/2026", result)

    def test_failed_translation_stays_failed(self):
        with patch.object(main.requests, "post", return_value=Mock(ok=False, status_code=500)), \
             patch.object(main.time, "sleep"), patch.object(main.microsoft_translator, "translate", return_value=(None, "")):
            self.assertIsNone(main.translate_to_sorani(self.SOURCE))

    def test_january_is_not_shown_as_the_number_one(self):
        for source in ("أعلنت الوزارة يوم 27 يناير قرارها", "أعلنت يوم 27 كانون الثاني", "The ministry said on January 27"):
            with self.subTest(source=source):
                self.assertEqual(main.restore_months(source, "ڕۆژی 27ی 1 وەزارەت، لە ٢٧ی ١ و 27ی 12"),
                                 "ڕۆژی 27ی کانوونی دووەم وەزارەت، لە ٢٧ی کانوونی دووەم و 27ی 12")
        self.assertEqual(main.restore_months("27 of 1", "27ی 1"), "27ی 1")


if __name__ == "__main__":
    unittest.main()
