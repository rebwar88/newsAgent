import unittest
from unittest.mock import Mock, patch

import main
from translation_grounding import correct_terms, ground, restore_months

IRAQ = {"government_region": "Iraq"}


class GroundingTests(unittest.TestCase):
    def test_iraqi_prime_minister_gets_his_country(self):
        self.assertEqual(ground("رئيس مجلس الوزراء السيد علي فالح الزيدي يستقبل السفير البريطاني"),
                         "رئيس مجلس الوزراء العراقي السيد علي فالح الزيدي يستقبل السفير البريطاني")
        self.assertEqual(ground("بيان رئيس الوزراء علي الزيدي"), "بيان رئيس الوزراء العراقي علي الزيدي")

    def test_bare_title_only_in_federal_government_posts(self):
        text = "وأكد السيد رئيس مجلس الوزراء حرص الحكومة"
        self.assertEqual(ground(text), text)
        self.assertEqual(ground(text, {"government_region": "KRG"}), text)
        self.assertEqual(ground(text, IRAQ), "وأكد السيد رئيس مجلس الوزراء العراقي حرص الحكومة")

    def test_other_countries_and_existing_country_untouched(self):
        for text in ("رئيس مجلس الوزراء الكويتي", "رئيس مجلس الوزراء وزير الخارجية القطري",
                     "رئيس مجلس الوزراء العراقي السيد علي فالح الزيدي", "رئيس وزراء بريطانيا",
                     "رئيس مجلس الوزراء في دولة الكويت", "رئيس مجلس الوزراء بدولة قطر"):
            self.assertEqual(ground(text, IRAQ), text)

    def test_months(self):
        self.assertEqual(restore_months("23 كانون الأول 2026", "٢٣ی کانوونی دووەمی ٢٠٢٦"), "٢٣ی کانوونی یەکەمی ٢٠٢٦")
        self.assertEqual(restore_months("15 December", "١٥ی کانوونی دووەم"), "١٥ی کانوونی یەکەم")
        self.assertEqual(restore_months("5 كانون الثاني", "٥ی کانوونی دووەم"), "٥ی کانوونی دووەم")
        both = "٥ی کانوونی دووەم"
        self.assertEqual(restore_months("من كانون الأول إلى كانون الثاني", both), both)
        self.assertEqual(restore_months("15 نوفمبر", "١٥ی ئەم مانگە"), "١٥ی تشرینی دووەم")
        self.assertEqual(restore_months("15 من هذا الشهر", "١٥ی ئەم مانگە"), "١٥ی ئەم مانگە")

    def test_translation_uses_the_month_guard(self):
        response = Mock(ok=True)
        response.json.return_value = [[["٢٣ی کانوونی دووەم"]]]
        with patch.object(main.requests, "post", return_value=response):
            self.assertEqual(main.translate_to_sorani("23 كانون الأول"), "٢٣ی کانوونی یەکەم")

    def test_drones_and_air_raids_are_named_before_translation(self):
        for text, clear in (
                ("بعد استهداف ناقلة نفط بمسيرة", "بعد استهداف ناقلة نفط بطائرة مسيرة"),
                ("هجمات إثيوبية بـ107 مسيّرات", "هجمات إثيوبية بـ107 طائرات مسيرة"),
                ("هجمات بالمسيّرات في القضارف", "هجمات بالطائرات المسيرة في القضارف"),
                ("إيران حصلت على رقاقات لمسيراتها", "إيران حصلت على رقاقات لطائراتها المسيرة"),
                ("135 غارة استهدفت صنعاء", "135 غارة جوية استهدفت صنعاء"),
                ("تجدد الغارات على غزة", "تجدد الغارات الجوية على غزة"),
                ("النزاهة تكشف تفاصيل", "هيئة النزاهة تكشف تفاصيل")):
            self.assertEqual(ground(text), clear)

    def test_clear_or_other_meanings_stay(self):
        for text in ("مسيرة احتجاجية تندد بالهجوم على غزة", "سقوط طائرتين مسيّرتين", "هجوم بطائرات مسيّرة",
                     "قناة المسيرة: قصف على صعدة", "مسيرة طويلة من العمل الفني", "غارة جوية على تعز",
                     "الغارات الجوية على غزة", "معايير النزاهة في الانتخابات", "هيئة النزاهة تكشف تفاصيل"):
            self.assertEqual(ground(text), text)

    def test_known_wrong_results_are_corrected(self):
        for source, wrong, right in (
                ("أنصار حزب الله في بيروت", "لایەنگرانی هەسەدە لە بەیروت", "لایەنگرانی حزبوڵڵا لە بەیروت"),
                ("حزب‌الله: دولت لبنان", "هەسەدە: حکومەتی لوبنان", "حزبوڵڵا: حکومەتی لوبنان"),
                ("كتائب حزب الله تتبنى الهجوم", "کەتایب حزبوڵڵای لوبنان بەرپرسیارێتی", "کەتائیبی حزبوڵڵای عێراق بەرپرسیارێتی"),
                ("في أول ضربة بعد الهدنة", "لە یەکەم مانگرتنی دوای", "لە یەکەم هێرشی دوای"),
                ("طائرة مسيرة استهدفت", "ڕێپێوانێکی هێزەکان", "فڕۆکەیەکی بێفڕۆکەوانی هێزەکان"),
                ("شنبه ۵ دی", "شەممە ٥ی بانەمەڕ", "شەممە ٥ی بەفرانبار"),
                ("طبابة الحشد الشعبي", "پزیشکی هێزەکانی کۆکردنەوەی جەماوەری دەست", "پزیشکی حەشدی شەعبی دەست"),
                ("روز شنبه ۵ دی به نقل از", "ڕۆژی شەممە ٥ی کانوونی دووەم، بە", "ڕۆژی شەممە ٥ی بەفرانبار، بە"),
                ("ومنتسباً بالحشد في بغداد", "ئەندامێکی هێزەکانی کۆکردنەوە لە بەغدا", "ئەندامێکی حەشدی شەعبی لە بەغدا"),
                ("El Nino-linked floods and landslides", "لافاو و زەوی لەرزین", "لافاو و داڕمانی زەوی"),
                ("في الضفة الغربية", "لە کەرتی ڕۆژئاوا", "لە کەناری ڕۆژئاوا"),
                ("معالي وزير الزراعة", "جەنابی جەنابی وەزیری", "بەڕێز وەزیری"),
                ("هجوم للدعم السريع", "هێرشی پشتیوانی خێرا بۆ", "هێرشی هێزەکانی پشتیوانیی خێرا بۆ")):
            self.assertEqual(correct_terms(source, wrong), right)

    def test_results_stay_when_the_source_has_the_other_meaning(self):
        for source, result in (
                ("قوات سوريا الديمقراطية وحزب الله", "هەسەدە و حزبوڵڵا"),
                ("قوات سوريا الديمقراطية تنسحب", "هەسەدە دەکشێتەوە"),
                ("Doctors strike as union talks fail", "مانگرتنی پزیشکان"),
                ("إضراب عام بعد الضربة", "مانگرتنی گشتی"),
                ("Earthquake triggers landslides", "بوومەلەرزە"),
                ("مسيرة احتجاجية", "ڕێپێوانێکی ناڕەزایی"),
                ("۵ اردیبهشت", "٥ی بانەمەڕ"),
                ("الجيش الأميركي في السودان", "سوپای ئەمریکا")):
            self.assertEqual(correct_terms(source, result), result)

    def test_translation_corrects_known_words(self):
        response = Mock(ok=True)
        response.json.return_value = [[["لایەنگرانی هەسەدە"]]]
        with patch.object(main.requests, "post", return_value=response):
            self.assertEqual(main.translate_to_sorani("أنصار حزب الله"), "لایەنگرانی حزبوڵڵا")

    def answers(self, *texts):
        replies = [Mock(ok=True) for _ in texts]
        for reply, text in zip(replies, texts):
            reply.json.return_value = [[[text]]]
        return patch.object(main.requests, "post", side_effect=replies)

    def test_story_after_a_label_is_translated_alone_when_only_the_label_came_back(self):
        story = "وزارة الداخلية تؤكد أن قطعاتها الأمنية ستؤدي واجباتها بكل مهنية وحزم"
        for text in ("العراق: " + story, "العراق:\n" + story):
            with self.answers("عێراق.", "وەزارەتی ناوخۆ جەخت دەکاتەوە کە هێزە ئەمنییەکانی ئەرکەکانیان جێبەجێ دەکەن") as post:
                self.assertEqual(main.translate_to_sorani(text),
                                 "عێراق: وەزارەتی ناوخۆ جەخت دەکاتەوە کە هێزە ئەمنییەکانی ئەرکەکانیان جێبەجێ دەکەن")
            self.assertEqual(post.call_args.kwargs["data"]["q"], story)

    def test_translation_that_stays_too_short_is_not_published(self):
        text = "إيران:\nبحرية الجيش الإيراني تعلن احتراق ناقلة نفط مخالفة ثالثة بعد اصطدامها بلغم بحري"
        with self.answers("ئێران.", "هێزی.") as post:
            self.assertIsNone(main.translate_to_sorani(text))
        self.assertEqual(post.call_count, 2)
        lines = "بحرية الجيش الإيراني تعلن\nاحتراق ناقلة نفط مخالفة ثالثة بعد اصطدامها بلغم بحري"
        with self.answers("هێزی.", "هێزی دەریایی سوپای ئێران سووتانی سێیەم کەشتی ڕاگەیاند") as post:
            self.assertTrue(main.translate_to_sorani(lines).endswith("ڕاگەیاند"))
        self.assertNotIn("\n", post.call_args.kwargs["data"]["q"])


class ArmedGroupNameTests(unittest.TestCase):
    def test_kataib_hezbollah_in_a_headline(self):
        self.assertIn("“کەتائیبی حزبوڵڵای عێراق”", correct_terms(
            'العراق يكلّف قائدين جديدين غداة تهديدات من "كتائب حزب الله"', "دوای هەڕەشەکانی “حزبی کەتایب”"))


if __name__ == "__main__":
    unittest.main()
