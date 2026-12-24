import unittest
from unittest.mock import Mock,patch
from datetime import datetime,timedelta,timezone
import government_ocr as ocr
import government_agent as gov

NOW=datetime(2026,12,9,13,tzinfo=timezone.utc)
IMG="https://scontent.example.fbcdn.net/notice.jpg"
ROW={"id":"fb:1","link":"https://www.facebook.com/MOF.KRG/posts/1",
     "content":"","source_name":"Finance","source_published_at":NOW.isoformat(),
     "image":IMG,"images":[IMG],"government_official":True,"finance_priority":True,
     "review_status":"needs_text_review","fetched_at":NOW.isoformat()}

class OCRTests(unittest.TestCase):
    def test_url_allowlist(self):
        self.assertTrue(ocr.allowed_image(IMG))
        for url in ("http://scontent.fbcdn.net/x","https://fbcdn.net.evil.test/x",
                    "https://127.0.0.1/x","https://user@fbcdn.net/x","https://fbcdn.net:444/x"):
            self.assertFalse(ocr.allowed_image(url))

    def test_tsv_text_and_confidence(self):
        tsv="level\tpage_num\tblock_num\tpar_num\tline_num\tconf\ttext\n5\t1\t1\t1\t1\t90\tSalary\n5\t1\t1\t1\t1\t80\t12345\n"
        self.assertEqual(ocr.parse_tsv(tsv),("Salary 12345",85.0))

    def test_ocr_never_auto_publishes_and_editor_approval(self):
        state={"government_review_queue":{"fb:1":dict(ROW)}}
        checkpoint=Mock()
        with patch.object(ocr.shutil,"which",return_value="/usr/bin/tesseract"):
            ocr.process_review_queue(state,checkpoint,NOW,extract=Mock(return_value=("Recognized notice 12345",96.0)))
        self.assertEqual(checkpoint.call_count,2)
        self.assertEqual(state["government_review_queue"]["fb:1"]["review_status"],"ocr_needs_editor")
        self.assertNotIn("pending_items",state)
        with self.assertRaises(ValueError):
            ocr.review_decision(state,set(),"fb:1","approve","")
        text="Verified corrected official notice about the salary transfer."
        ocr.review_decision(state,set(),"fb:1","approve",text)
        self.assertEqual(state["pending_items"][0]["content"],text)
        self.assertTrue(state["pending_items"][0]["editor_verified_ocr"])
        self.assertEqual(state["government_review_queue"],{})

    def test_retry_and_multiple_pages(self):
        state={"government_review_queue":{"fb:1":{**ROW,"images":[IMG,IMG+"?page=2"]}}}
        with patch.object(ocr.shutil,"which",return_value="tesseract"):
            fail=Mock(side_effect=TimeoutError)
            ocr.process_review_queue(state,Mock(),NOW,extract=fail)
            ocr.process_review_queue(state,Mock(),NOW+timedelta(minutes=5),extract=fail)
            fail.assert_called_once()
            ok=Mock(return_value=("Extracted",80.0))
            ocr.process_review_queue(state,Mock(),NOW+timedelta(hours=7),extract=ok)
            self.assertEqual(state["government_review_queue"]["fb:1"]["review_status"],"ocr_partial")
            ocr.process_review_queue(state,Mock(),NOW+timedelta(hours=7,minutes=5),extract=ok)
            self.assertEqual(state["government_review_queue"]["fb:1"]["review_status"],"ocr_needs_editor")
            self.assertEqual(len(state["government_review_queue"]["fb:1"]["ocr_pages"]),2)

    def test_reject_records_seen(self):
        state={"government_review_queue":{"fb:1":dict(ROW)}}
        seen=set()
        ocr.review_decision(state,seen,"fb:1","reject")
        self.assertEqual(seen,{"fb:1"})
        self.assertEqual(state["government_review_queue"],{})

    def test_short_caption_is_news_and_image_alone_goes_to_review(self):
        raw={"postId":"1","url":ROW["link"],"published_at":NOW.isoformat(),
             "message":"بيان رسمي بشأن رواتب الموظفين في كردستان العراق","image":IMG}
        status,item=gov.safe_post(raw,"page:mof.krg",{"name":"Finance","url":"https://www.facebook.com/MOF.KRG","finance_priority":True},NOW)
        self.assertEqual(status,"news")
        self.assertEqual(item["image"],IMG)
        self.assertEqual(gov.safe_post({**raw,"message":""},"page:mof.krg",{"name":"Finance","url":"https://www.facebook.com/MOF.KRG","finance_priority":True},NOW)[0],"review")

if __name__=="__main__":
    unittest.main()
