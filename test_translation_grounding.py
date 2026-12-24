import unittest
from unittest.mock import Mock, patch

import main
from translation_grounding import ground, restore_months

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


if __name__ == "__main__":
    unittest.main()
