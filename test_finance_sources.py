import unittest
from datetime import datetime, timezone
from unittest.mock import patch, Mock
import finance_sources as fin
import government_agent as gov
import main
import json

NOW=datetime(2026,12,9,12,tzinfo=timezone.utc)
URL="https://gov.krd/mofe/activities/news-and-press-releases/2026/december/salary/"
TITLE="لیستی مووچەی مانگی کانوونی یەکەم"
BODY="وەزارەتی دارایی و ئابووری ڕایدەگەیەنێت کە لیستی مووچەی فەرمانبەرانی هەرێمی کوردستان ڕەوانەی بەغدا کرا."
HTML=f"<html><header><p>unrelated menu</p></header><main><article><h1>{TITLE}</h1><p>{BODY}</p><time>09 کانوونی یەکەم 2026</time></article></main><footer><p>unrelated footer</p></footer></html>"

class FinanceTests(unittest.TestCase):
    def test_article_complete_date_and_priority(self):
        item=fin.parse_krg_article(HTML,URL,NOW)
        self.assertEqual(item["title"],TITLE)
        self.assertEqual(item["content"],BODY)
        self.assertTrue(fin.priority(item))
        self.assertEqual(item["source_date_precision"],"day")
        self.assertNotIn("00:00",main.publication_credit(item))

    def test_unknown_and_stale_dates(self):
        self.assertIsNone(fin.parse_krg_article(HTML.replace("09 کانوونی","06 کانوونی"),URL,NOW))
        self.assertIsNone(fin.parse_krg_article(HTML.replace("09 کانوونی یەکەم 2026",""),URL,NOW))
        self.assertIsNone(fin.finance_url("https://gov.krd.example.com/mofe/activities/news-and-press-releases/2026/december/salary/"))

    def test_live_shape_listing_fetch_is_bounded(self):
        listing=Mock(status_code=200,text=f'<a href="{URL}">salary</a><a href="{URL}">duplicate</a>')
        detail=Mock(status_code=200,text=HTML)
        with patch.object(fin.requests,"get",side_effect=[listing,detail]) as get:
            result=fin.fetch_krg_finance(set(),NOW)
            self.assertEqual(len(result),1)
            self.assertEqual(get.call_count,2)
        with patch.object(fin.requests,"get",return_value=listing) as get:
            self.assertEqual(fin.fetch_krg_finance({result[0]["id"]},NOW),[])
            get.assert_called_once()

    def test_iraq_source_identity(self):
        result=fin.mark_iraq_finance([{"link":"https://t.me/mofiraq/123"},{"link":"https://t.me/fake/123"}])
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]["source_name"],fin.IRAQ_NAME)
        self.assertTrue(fin.priority(result[0]))

    def test_queue_priority_legacy_and_new(self):
        plain={"id":"normal","title":"ordinary","content":"news","source_name":"ordinary"}
        urgent={"id":"finance","government_official":True,"finance_priority":True,
                "source_published_at":NOW.isoformat(),"title":"مووچە","content":BODY}
        partial={"id":"part","telegram_delivery":{"sent":1}}
        for mode in (True,False):
            with patch.object(main,"INDEPENDENT_DISTRIBUTION",mode):
                self.assertEqual(main.choose_pending([plain,urgent],{},set()),urgent)
                self.assertTrue(main.is_breaking(urgent))
                self.assertEqual(main.choose_pending([plain,urgent,partial],{},set()),partial)

    def test_finance_page_has_its_own_paid_check(self):
        rows=[{"url":"https://www.facebook.com/mof.gov.iq","name":"Finance","priority":"finance"}]
        rows.extend({"url":"https://www.facebook.com/Official"+str(i),"name":"Official"+str(i)} for i in range(6))
        env={"GOVERNMENT_AGENT_ENABLED":"true","GOVERNMENT_APIFY_AUTHORIZED":"true",
             "GOVERNMENT_APIFY_TOKEN":"test-government","GOVERNMENT_FACEBOOK_PAGES":""}
        response=Mock(ok=True,status_code=200);response.json.return_value=[]
        state={}
        with patch.dict("os.environ",env),patch.object(gov,"load_builtin_sources",return_value=rows),\
             patch.object(gov.media,"APIFY_TOKEN","test-media"),patch.object(gov.media,"FACEBOOK_PAGE_URLS",[]),\
             patch.object(gov.requests,"post",return_value=response) as post:
            from datetime import timedelta
            for i in range(4):
                gov.fetch_government_news(set(),state,Mock(),NOW+timedelta(minutes=i*15))
            self.assertEqual(post.call_count,3)
            batches=[c.kwargs["json"]["startUrls"] for c in post.call_args_list]
            # Finance first, then the rotation, then finance again while the rotation waits.
            self.assertEqual([len(x) for x in batches],[1,6,1])
            self.assertEqual(batches[0],[rows[0]["url"]])
            self.assertEqual(len({p for b in batches for p in b}),7)
            self.assertTrue(all(c.kwargs["params"]["maxTotalChargeUsd"]==.01 for c in post.call_args_list))

    def test_both_finance_pages_and_full_rotation(self):
        rows = gov.load_builtin_sources()
        env={"GOVERNMENT_AGENT_ENABLED":"true","GOVERNMENT_APIFY_AUTHORIZED":"true",
             "GOVERNMENT_APIFY_TOKEN":"test-government","GOVERNMENT_FACEBOOK_PAGES":"",
             "GOVERNMENT_APIFY_INTERVAL_MINUTES":"120"}
        response=Mock(ok=True,status_code=200);response.json.return_value=[]
        state={}
        with patch.dict("os.environ",env),patch.object(gov,"load_builtin_sources",return_value=rows),\
             patch.object(gov.media,"APIFY_TOKEN","test-media"),patch.object(gov.media,"FACEBOOK_PAGE_URLS",[]),\
             patch.object(gov.requests,"post",return_value=response) as post:
            from datetime import timedelta
            for i in range(8*4):
                gov.fetch_government_news(set(),state,Mock(),NOW+timedelta(minutes=i*15))
            batches=[c.kwargs["json"]["startUrls"] for c in post.call_args_list]
            fixed=[b for b in batches if len(b)==4]
            rotation=[b for b in batches if len(b)==10]
            # In 8 hours: the fixed pages every 30 minutes and four rotations over the other 38.
            self.assertEqual(len(fixed)+len(rotation),len(batches))
            self.assertGreaterEqual(len(fixed),15)
            self.assertGreaterEqual(len(rotation),4)
            self.assertTrue(all({"https://www.facebook.com/mof.gov.iq","https://www.facebook.com/MOF.KRG"}.issubset(b) for b in fixed))
            self.assertEqual(len({p for b in batches for p in b}),42)
            self.assertTrue(all(c.kwargs["params"]["maxTotalChargeUsd"]==.01 for c in post.call_args_list))
            self.assertTrue(all(c.kwargs["params"]["maxItems"]==8 for c in post.call_args_list))

if __name__=="__main__":
    unittest.main()
