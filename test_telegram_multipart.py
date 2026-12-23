import html
import re
import unittest

from main import split_long_telegram_article


class TelegramMultipartTests(unittest.TestCase):
    def test_long_article_is_split_into_three_or_more_complete_messages(self):
        body = ("ئەمە دەقێکی هەواڵە. زانیارییەکان بە تەواوی دەمێننەوە. "
                "بەشی دواتر ڕووداوەکە ڕوون دەکاتەوە.\n\n") * 180
        source = "سەرچاوە: تۆڕی هەواڵ & وێبسایت"
        parts = split_long_telegram_article("ناونیشانی هەواڵ & زانیاری", body, source)

        self.assertIsNotNone(parts)
        self.assertGreaterEqual(len(parts), 3)
        self.assertTrue(all(len(part) <= 4000 for part in parts))
        self.assertIn(html.escape(source), parts[-1])
        self.assertTrue(all(html.escape(source) not in part for part in parts[:-1]))

        recovered = []
        for part in parts:
            text = re.sub(r"^<b>.*?</b>\n\n", "", part, count=1, flags=re.DOTALL)
            if part is parts[-1] and source:
                text = text[:-len("\n\n" + html.escape(source))]
            recovered.append(html.unescape(text))
        self.assertEqual("".join(recovered), body)

    def test_emoji_heavy_text_respects_utf16_limit(self):
        body = "🚨" * 5200
        parts = split_long_telegram_article("هەواڵی گرنگ", body, "سەرچاوە")
        self.assertIsNotNone(parts)
        self.assertTrue(all(len(part.encode("utf-16-le")) // 2 <= 4000 for part in parts))
        recovered = []
        for part in parts:
            text = re.sub(r"^<b>.*?</b>\\n\\n", "", part, count=1, flags=re.DOTALL)
            if part is parts[-1]:
                text = text[:-len("\\n\\nسەرچاوە")]
            recovered.append(html.unescape(text))
        self.assertEqual("".join(recovered), body)

    def test_very_long_unbroken_text_is_split_without_loss(self):
        body = "ک" * 12500
        parts = split_long_telegram_article("هەواڵ", body, "سەرچاوە")
        self.assertIsNotNone(parts)
        self.assertGreaterEqual(len(parts), 4)
        self.assertTrue(all(len(part) <= 4000 for part in parts))
        recovered = []
        for part in parts:
            text = re.sub(r"^<b>.*?</b>\n\n", "", part, count=1, flags=re.DOTALL)
            if part is parts[-1]:
                text = text[:-len("\n\nسەرچاوە")]
            recovered.append(html.unescape(text))
        self.assertEqual("".join(recovered), body)


if __name__ == "__main__":
    unittest.main()
