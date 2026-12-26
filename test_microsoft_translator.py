import os
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

import main
import microsoft_translator as microsoft

STORY = "وزارة الداخلية تؤكد أن قطعاتها الأمنية ستؤدي واجباتها بكل مهنية وحزم"
SORANI = "وەزارەتی ناوخۆ جەختی کردەوە کە یەکە ئەمنییەکانی ئەرکەکانیان جێبەجێ دەکەن"


def google(text):
    reply = Mock(ok=True, status_code=200)
    reply.json.return_value = [[[text]]]
    return reply


def azure(text):
    reply = Mock(ok=True, status_code=200)
    reply.json.return_value = [{"translations": [{"text": text, "to": "ku"}]}]
    return reply


def refused(status):
    return Mock(ok=False, status_code=status)


class MicrosoftFallbackTests(unittest.TestCase):
    def setUp(self):
        self.state = {}
        microsoft.start(self.state)
        for patcher in (patch.dict(os.environ, {"AZURE_TRANSLATOR_KEY": "test-key"}),
                        patch.dict(main.TRANSLATE_ERRORS, clear=True),
                        patch.object(main, "TRANSLATE_SERVICE_FAILED", False),
                        patch.object(main.time, "sleep")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(setattr, microsoft, "_usage", None)

    def ask(self, text, *replies):
        # Both modules share one requests module, so the replies are in call order.
        with patch.object(main.requests, "post", side_effect=replies) as post:
            return main.translate_to_sorani(text), post

    def used(self):
        return self.state["microsoft_translator"]["characters"]

    def test_google_alone_is_used_when_it_answers(self):
        result, post = self.ask(STORY, google(SORANI))
        self.assertEqual(result, SORANI)
        self.assertEqual((post.call_count, self.used()), (1, 0))

    def test_refused_story_is_translated_by_microsoft_at_once(self):
        result, post = self.ask(STORY, refused(429), azure(SORANI))
        self.assertEqual(result, SORANI)
        self.assertEqual(post.call_args.args[0], microsoft.ENDPOINT)
        self.assertEqual(post.call_args.kwargs["params"]["to"], "ku")
        self.assertEqual(self.used(), len(STORY))
        self.assertFalse(main.TRANSLATE_SERVICE_FAILED)
        main.time.sleep.assert_not_called()

    def test_incomplete_google_translation_goes_to_microsoft(self):
        result, _ = self.ask(STORY, google("وەزارەت."), azure(SORANI))
        self.assertEqual(result, SORANI)

    def test_incomplete_microsoft_translation_is_not_published(self):
        result, _ = self.ask(STORY, google("وەزارەت."), azure("وەزارەت."))
        self.assertIsNone(result)

    def test_microsoft_is_asked_once_when_google_keeps_refusing(self):
        result, post = self.ask(STORY, refused(429), refused(500), refused(429), refused(429))
        self.assertIsNone(result)
        self.assertEqual(sum(call.args[0] == microsoft.ENDPOINT for call in post.call_args_list), 1)
        self.assertTrue(main.TRANSLATE_SERVICE_FAILED)

    def test_used_up_quota_or_bad_key_stops_it_for_the_round(self):
        for status in (401, 403, 429):
            microsoft.start(self.state)
            with patch.object(microsoft.requests, "post", return_value=refused(status)) as post:
                self.assertEqual(microsoft.translate(STORY), (None, f"microsoft_http_{status}"))
                self.assertEqual(microsoft.translate(STORY), (None, None))
            self.assertEqual(post.call_count, 1)

    def test_nothing_is_sent_without_a_key_or_a_counter(self):
        with patch.object(microsoft.requests, "post") as post:
            with patch.dict(os.environ, {"AZURE_TRANSLATOR_KEY": ""}):
                self.assertEqual(microsoft.translate(STORY), (None, None))
            microsoft._usage = None
            self.assertIsNone(microsoft.translate(STORY)[0])
        post.assert_not_called()

    def test_characters_never_pass_the_free_amount(self):
        self.assertLess(microsoft.MONTHLY_CHARACTERS, 2_000_000)
        last_day = datetime(2027, 1, 31, tzinfo=timezone.utc)
        self.assertTrue(microsoft._reserve(microsoft.MONTHLY_CHARACTERS, last_day))
        self.assertFalse(microsoft._reserve(1, last_day))
        self.assertTrue(microsoft._reserve(1, datetime(2027, 2, 1, tzinfo=timezone.utc)))
        self.assertEqual(self.used(), 1)

    def test_a_bad_day_cannot_use_the_whole_month(self):
        first = datetime(2027, 1, 1, tzinfo=timezone.utc)
        self.assertFalse(microsoft._reserve(100_000, first))
        self.assertTrue(microsoft._reserve(50_000, first))
        with patch.object(microsoft, "MONTHLY_CHARACTERS", 0), \
                patch.object(microsoft.requests, "post") as post:
            self.assertEqual(microsoft.translate(STORY), (None, "microsoft_budget"))
        post.assert_not_called()

    def test_its_known_wrong_words_are_corrected(self):
        self.assertEqual(self.ask("عاجل | مصادر صحية", refused(429), azure("شکاندن | سەرچاوەی تەندروستی"))[0],
                         "بەپەلە | سەرچاوەی تەندروستی")
        self.assertEqual(self.ask("العراق: كتائب حزب الله", refused(429), azure("عێراق: کەتائیب حیزبوڵڵا"))[0],
                         "عێراق: کەتائیبی حزبوڵڵای عێراق")
        self.assertEqual(self.ask("أنصار حزب الله", refused(429), azure("لایەنگرانی حیزبوڵڵا"))[0],
                         "لایەنگرانی حزبوڵڵا")


if __name__ == "__main__":
    unittest.main()
