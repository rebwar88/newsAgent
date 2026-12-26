import unittest
from unittest.mock import Mock, patch

import main
from sorani_spelling import join_pieces


class SpellingTests(unittest.TestCase):
    def test_words_in_pieces_are_joined(self):
        for broken, joined in (
                ("وه زاره تی ده ڕه وه ی ئێران", "وەزارەتی دەرەوەی ئێران"),
                ("عێراق : وه زاره تی ناوخۆ جه ختی له سه ر ئه وه کرده وه که یه که ئه منییه کانی",
                 "عێراق : وەزارەتی ناوخۆ جەختی لەسەر ئەوە کردەوە کە یەکە ئەمنییەکانی"),
                ("بڵاویکرده وه ، ئێواره ی هه ینی ،", "بڵاویکردەوە ، ئێوارەی هەینی ،"),
                ("وه‌زاره‌تی ده‌ره‌وه", "وەزارەتی دەرەوە")):
            self.assertEqual(join_pieces(broken), joined)

    def test_normal_text_and_line_breaks_stay(self):
        for text in ("وەزارەتی دەرەوەی ئێران ڕایگەیاند", "شاه و گوناه", "United States", ""):
            self.assertEqual(join_pieces(text), text)
        self.assertEqual(join_pieces("وه زاره تی ده ره وه\n\nله به غدا"), "وەزارەتی دەرەوە\n\nلە بەغدا")

    def test_translation_is_joined_before_words_are_corrected(self):
        reply = Mock(ok=True, status_code=200)
        reply.json.return_value = [[["لایه نگرانی هه سه ده"]]]
        with patch.object(main.requests, "post", return_value=reply):
            self.assertEqual(main.translate_to_sorani("أنصار حزب الله"), "لایەنگرانی حزبوڵڵا")


if __name__ == "__main__":
    unittest.main()
