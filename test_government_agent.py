import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch, Mock

import government_agent as gov

NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
PAGE = "https://www.facebook.com/TestOfficialAgency"
REGISTRY = json.dumps([{"url": PAGE, "name": "Official test agency"}])

class GovernmentTests(unittest.TestCase):
    def setUp(self):
        builtins = patch.object(gov, "load_builtin_sources", return_value=[])
        builtins.start()
        self.addCleanup(builtins.stop)
        env = patch.dict(os.environ, {"GOVERNMENT_AGENT_ENABLED":"true",
            "GOVERNMENT_APIFY_AUTHORIZED":"true","GOVERNMENT_APIFY_TOKEN":"fixture-government",
            "GOVERNMENT_FACEBOOK_PAGES":REGISTRY,"GOVERNMENT_APIFY_INTERVAL_MINUTES":"120"})
        env.start()
        self.addCleanup(env.stop)
        settings = patch.multiple(gov.media, APIFY_TOKEN="fixture-media",
                                  FACEBOOK_PAGE_URLS=["https://www.facebook.com/MediaFixture"])
        settings.start()
        self.addCleanup(settings.stop)

    def row(self, **updates):
        item = {"input_url": PAGE, "postId":"official-1",
                "url":PAGE+"/posts/official-1", "published_at":NOW.isoformat(),
                "text":"بيان رسمي: قرارات مجلس الوزراء بشأن الموازنة العامة ورواتب الموظفين في العراق.",
                "source_name":"untrusted display name"}
        item.update(updates)
        return item

    def test_disabled_or_unauthorized_no_request(self):
        for key in ("GOVERNMENT_AGENT_ENABLED", "GOVERNMENT_APIFY_AUTHORIZED"):
            with patch.dict(os.environ,{key:"false"}), patch.object(gov.requests,"post") as request:
                self.assertEqual(gov.fetch_government_news(set(),{},Mock(),NOW),[])
                request.assert_not_called()

    def test_no_fallback_if_missing_or_shared_token(self):
        for token in ("", "fixture-media"):
            with patch.dict(os.environ,{"GOVERNMENT_APIFY_TOKEN":token}), patch.object(gov.requests,"post") as request:
                self.assertEqual(gov.fetch_government_news(set(),{},Mock(),NOW),[])
                request.assert_not_called()

    def test_reject_media_overlap_and_non_facebook(self):
        for page in ("https://www.facebook.com/MediaFixture","https://facebook.com.example.com/Agency"):
            with patch.dict(os.environ,{"GOVERNMENT_FACEBOOK_PAGES":json.dumps([{"url":page,"name":"test"}])}), patch.object(gov.requests,"post") as request:
                self.assertEqual(gov.fetch_government_news(set(),{},Mock(),NOW),[])
                request.assert_not_called()

    def test_separate_key_store_budget_and_intake(self):
        state={"last_apify_at":NOW.isoformat(),"apify_filtered_cursor":7}
        response=Mock(ok=True,status_code=200)
        response.json.return_value=[self.row(),self.row(),self.row(postId="old",published_at=(NOW-timedelta(days=3)).isoformat()),
            self.row(postId="foreign",input_url="https://www.facebook.com/OtherAgency"),
            self.row(postId="courtesy",text="بيان تهنئة بمناسبة عيد الميلاد مع أطيب التمنيات لجميع المواطنين")]
        called=[]
        def checkpoint():
            called.append(state["government_apify_budget"]["month_cents"])
        with patch.object(gov.requests,"post",return_value=response) as request:
            result=gov.fetch_government_news(set(),state,checkpoint,NOW)
            self.assertEqual(len(result),1)
            self.assertEqual(result[0]["source_name"],"Official test agency")
            self.assertTrue(result[0]["government_official"])
            self.assertEqual(result[0]["source_type"],"facebook")
            self.assertEqual(result[0]["id"],"fb:official-1")
            self.assertEqual(called,[1,.6])  # reserved, then five returned posts
            self.assertEqual(request.call_args.kwargs["headers"]["Authorization"],"Bearer fixture-government")
            self.assertEqual(request.call_args.kwargs["json"]["monitorStoreName"],gov.STORE_NAME)
            self.assertFalse(request.call_args.kwargs["json"]["monitorMode"])
            self.assertEqual(state["pending_items"][0]["id"],"fb:official-1")
            self.assertEqual(request.call_args.kwargs["params"]["maxTotalChargeUsd"],.01)
            self.assertEqual(state["apify_filtered_cursor"],7)
            self.assertEqual(state["government_apify_health"]["unseen"],1)
            self.assertEqual(gov.fetch_government_news(set(),state,checkpoint,NOW+timedelta(minutes=5)),[])
            request.assert_called_once()

    def test_budget_limit(self):
        for field in ("month_cents","day_cents"):
            ledger={"month":"2026-12","day":"2026-12-09","month_cents":0,"day_cents":0}
            ledger[field]=gov.MONTHLY_CENTS if field=="month_cents" else gov.DAILY_CENTS
            with patch.object(gov.requests,"post") as request:
                state={"government_apify_budget":ledger}
                self.assertEqual(gov.fetch_government_news(set(),state,Mock(),NOW),[])
                request.assert_not_called()
                self.assertEqual(state["government_apify_health"]["status"],"budget_limit")

    def test_error_keeps_the_full_reservation(self):
        state={}
        with patch.object(gov.requests,"post",side_effect=gov.requests.ConnectionError("lost")):
            self.assertEqual(gov.fetch_government_news(set(),state,Mock(),NOW),[])
        self.assertEqual(state["government_apify_budget"]["day_cents"],gov.MAX_CENTS)

    def test_rotation_leaves_budget_for_the_fixed_pages(self):
        rows=[{"url":"https://www.facebook.com/FixedPage","name":"Fixed","priority":"always"}]
        spent=gov.rotation_limit(NOW+timedelta(hours=3))
        state={"government_apify_budget":{"month":"2026-12","day":"2026-12-09","month_cents":spent,"day_cents":spent}}
        response=Mock(status_code=200)
        response.json.return_value=[]
        with patch.object(gov,"load_builtin_sources",return_value=rows), patch.object(gov.requests,"post",return_value=response) as request:
            for minutes in range(0,181,15):
                gov.fetch_government_news(set(),state,Mock(),NOW+timedelta(minutes=minutes))
        batches=[c.kwargs["json"]["startUrls"] for c in request.call_args_list]
        self.assertEqual(len(batches),13)  # every 15 minutes
        self.assertTrue(all(b==["https://www.facebook.com/FixedPage"] for b in batches))

    def test_rotation_may_use_what_the_priority_pages_left(self):
        midnight = NOW.replace(hour=0)
        self.assertEqual(gov.rotation_limit(midnight), gov.DAILY_CENTS-gov.FAST_RESERVE_CENTS)
        self.assertGreater(gov.rotation_limit(NOW), gov.rotation_limit(midnight))
        self.assertLess(gov.rotation_limit(midnight+timedelta(hours=23,minutes=59)), gov.DAILY_CENTS)

    def test_one_intake_reads_the_priority_pages_and_the_rotation(self):
        import government_standalone
        rows=[{"url":"https://www.facebook.com/FixedPage","name":"Fixed","priority":"always"}]
        response=Mock(status_code=200)
        response.json.return_value=[]
        store=Mock(seen=set(), state={"pending_items":[]})
        with patch.object(gov,"load_builtin_sources",return_value=rows), patch.object(gov.requests,"post",return_value=response) as request,\
             patch.object(government_standalone,"process_review_queue"):
            government_standalone.collect(store)
            self.assertEqual([c.kwargs["json"]["startUrls"] for c in request.call_args_list],
                             [["https://www.facebook.com/FixedPage"],[PAGE]])
            government_standalone.collect(store)
            self.assertEqual(request.call_count,2)  # both lanes wait for their next turn

    def test_checkpoint_failure_blocks_request(self):
        with patch.object(gov.requests,"post") as request:
            with self.assertRaises(RuntimeError):
                gov.fetch_government_news(set(),{},Mock(side_effect=RuntimeError("disk failed")),NOW)
            request.assert_not_called()

    def test_http_error_no_retry_and_no_secret_log(self):
        state={}
        response=Mock(ok=False,status_code=403)
        response.json.return_value={"error":{"type":"forbidden","message":"fixture-government"}}
        with patch.object(gov.requests,"post",return_value=response) as request:
            self.assertEqual(gov.fetch_government_news(set(),state,Mock(),NOW),[])
            self.assertEqual(state["government_apify_health"]["http_status"],403)
            self.assertNotIn("fixture-government",str(state))
            self.assertEqual(gov.fetch_government_news(set(),state,Mock(),NOW+timedelta(minutes=5)),[])
            request.assert_called_once()

    def test_seen_ids_are_shared(self):
        response=Mock(ok=True,status_code=200)
        response.json.return_value=[self.row()]
        with patch.object(gov.requests,"post",return_value=response):
            self.assertEqual(gov.fetch_government_news({"fb:official-1"},{},Mock(),NOW),[])

    def test_saturated_batch_recovered_with_durable_skip(self):
        state={}
        first=Mock(status_code=200)
        first.json.return_value=[self.row(postId="p"+str(i)) for i in range(8)]
        second=Mock(status_code=200)
        second.json.return_value=[self.row(postId="p8")]
        snapshots=[]
        def checkpoint():
            snapshots.append(json.loads(json.dumps(state)))
        with patch.object(gov.requests,"post",side_effect=[first,second]) as request:
            self.assertEqual(len(gov.fetch_government_news(set(),state,checkpoint,NOW)),8)
            self.assertTrue(state["government_apify_health"]["saturated"])
            self.assertEqual(len(snapshots[-1]["pending_items"]),8)
            self.assertEqual(len(snapshots[-1]["government_page_state"]["page:testofficialagency"]["recent_ids"]),8)
            result=gov.fetch_government_news(set(),state,checkpoint,NOW+timedelta(minutes=120))
            self.assertEqual(len(result),1)
            self.assertEqual(request.call_args.kwargs["params"]["maxItems"],8)
            self.assertEqual(set(request.call_args.kwargs["json"]["skipPostIds"]),{"p"+str(i) for i in range(8)})
            self.assertEqual(request.call_args.kwargs["json"]["startDate"],"24 hours")
            self.assertEqual(len(state["pending_items"]),9)
            self.assertEqual(state["government_apify_budget"]["month_cents"],1.08)

    def test_text_needs_no_approval_and_image_without_text_waits(self):
        state={}
        response=Mock(status_code=200)
        response.json.return_value=[self.row(postId="image",text="",image="https://scontent.example.com/notice.jpg",type="photo"),
            self.row(postId="caption",text="اجتماع الوزير مع وفد من المحافظة لبحث المشاريع",image="https://scontent.example.com/meeting.jpg"),
            self.row(postId="unknown",text="This unfamiliar official wording is sent without editorial review.")]
        with patch.object(gov.requests,"post",return_value=response):
            self.assertEqual({i["id"] for i in gov.fetch_government_news(set(),state,Mock(),NOW)},{"fb:caption","fb:unknown"})
        self.assertEqual(set(state["government_review_queue"]),{"fb:image"})
        self.assertEqual(state["government_review_queue"]["fb:image"]["image"],"https://scontent.example.com/notice.jpg")
        self.assertEqual(state["government_apify_health"]["review_pending"],1)

    def test_waiting_posts_are_released_once_if_recent_and_readable(self):
        def waiting(uid,hours,text="اجتماع الوزير مع وفد من المحافظة لبحث المشاريع"):
            return {"id":uid,"content":text,"review_status":"needs_text_review","ocr_text":"unverified","ocr_attempts":1,
                    "source_published_at":(NOW-timedelta(hours=hours)).isoformat()}
        rows=[waiting("new",2),waiting("day",20),waiting("old",60),waiting("image",2,""),waiting("seen",2)]
        state={"pending_items":[],"government_review_queue":{r["id"]:r for r in rows}}
        counts=gov.release_waiting(state,{"seen"},NOW)
        self.assertEqual([i["id"] for i in state["pending_items"]],["new","day"])
        self.assertTrue(all("review_status" not in i and "ocr_text" not in i for i in state["pending_items"]))
        self.assertEqual(set(state["government_review_queue"]),{"old","image"})
        self.assertEqual((counts["released"],counts["too_old"],counts["image_only"]),(2,1,1))
        self.assertEqual(gov.release_waiting(state,{"seen"},NOW)["released"],0)

    def test_empty_response_does_not_certify_page_coverage(self):
        response=Mock(status_code=200)
        response.json.return_value=[]
        state={}
        with patch.object(gov.requests,"post",return_value=response):
            gov.fetch_government_news(set(),state,Mock(),NOW)
        self.assertTrue(state["government_page_state"]["page:testofficialagency"]["needs_recovery"])
        self.assertEqual(state["government_apify_health"]["confirmed_returning_pages"],0)
        self.assertEqual(state["government_apify_health"]["recovery_pages"],1)

    def test_review_backpressure_prevents_new_paid_call(self):
        state={"government_review_queue":{str(i):{} for i in range(gov.MAX_REVIEW)}}
        with patch.object(gov.requests,"post") as request:
            self.assertEqual(gov.fetch_government_news(set(),state,Mock(),NOW),[])
            request.assert_not_called()
        self.assertEqual(state["government_apify_health"]["status"],"review_queue_full")


    def test_direct_channels_are_bounded_and_identity_checked(self):
        state={}
        seen=set()
        def fetch(channel,seen_ids):
            return [{"id":channel,"link":"https://t.me/"+channel+"/123","content":"بيان رسمي: قرار مجلس الوزراء بشأن الموازنة العامة في العراق."},
                    {"id":"foreign","link":"https://t.me/fake/999","content":"بيان رسمي: قرار مجلس الوزراء بشأن الموازنة العامة في العراق."}]
        call=Mock(side_effect=fetch)
        first=gov.fetch_direct_government(seen,state,call)
        second=gov.fetch_direct_government(seen,state,call)
        self.assertEqual(len(first),2)
        self.assertEqual(len(second),2)
        self.assertEqual(call.call_count,4)
        self.assertEqual(state["government_direct_cursor"],0)
        self.assertTrue(all(i["government_official"] for i in first+second))
        self.assertEqual({i["id"] for i in first+second},{c for c,_ in gov.DIRECT_CHANNELS})


class BuiltinRegistryTests(unittest.TestCase):
    def test_prime_minister_post_needs_no_statement_keyword(self):
        now = datetime.now(timezone.utc)
        raw = {"post_id":"1","url":"https://www.facebook.com/alifalihalzaidy/posts/1","time":now.isoformat(),
               "text":"استقبلنا اليوم في بغداد وفداً من رجال الأعمال وبحثنا دعم الاستثمار في البلاد"}
        source = {"url":"https://www.facebook.com/alifalihalzaidy","name":"PM","finance_priority":False}
        self.assertEqual(gov.safe_post(raw,"page:alifalihalzaidy",source,now)[0], "news")

    def test_fixed_pages_have_their_own_check_and_the_rest_rotate(self):
        with patch.dict(os.environ, {"GOVERNMENT_FACEBOOK_PAGES":""}), patch.object(gov.media, "FACEBOOK_PAGE_URLS", []):
            sources = gov.registry()
        now, pages, cursor, seen = datetime.now(timezone.utc), {}, 0, set()
        fixed = gov.fixed_pages(sources)
        self.assertEqual(set(fixed), {"page:"+name for name in (
            "alifalihalzaidy", "iraqipmo", "iraqgovspox", "masrourbarzani", "kurdistan", "mof.gov.iq", "mof.krg",
            "iraq.ministry.of.education", "moe.krg.official", "ministry.of.interior.iraq", "krg.moi.official",
            "mod.mil.iq", "krg.mopa.official", "secmedcell", "iraqicts", "krscpress", "inss.iq", "inis.gov.iq")})
        for turn in range(4):
            batch, cursor = gov.choose_batch(sources, pages, now + timedelta(minutes=120*turn), cursor)
            self.assertEqual(len(batch), 10)
            self.assertEqual(len(set(batch)), 10)
            self.assertFalse(set(batch) & set(fixed))
            for key in batch:
                pages.setdefault(key, {})["last_attempt"] = (now + timedelta(minutes=120*turn)).isoformat()
            seen.update(batch)
        self.assertEqual(seen | set(fixed), set(sources))

    def test_no_manual_variable_required(self):
        with patch.dict(os.environ, {"GOVERNMENT_FACEBOOK_PAGES":""}), patch.object(gov.media, "FACEBOOK_PAGE_URLS", []):
            result = gov.registry()
        self.assertEqual(len(result), 48)
        self.assertTrue(result["page:alifalihalzaidy"]["always"])
        self.assertTrue(result["page:iraqipmo"]["always"])
        self.assertIn("page:kurdistan", result)
        self.assertIn("page:mofa.iq", result)
        self.assertTrue(result["page:mof.krg"]["finance_priority"])
        self.assertTrue(result["page:mof.gov.iq"]["finance_priority"])
        self.assertIn("page:krg.mop.oficial", result)
        self.assertIn("page:krg.molsa.official", result)
        self.assertIn("page:molsa.iraq.molsa", result)
        self.assertIn("page:alsadaaaaaaaa", result)
        self.assertNotIn("page:moh.gov.iq", result)
        self.assertTrue(all(row.get("evidence") for row in gov.load_builtin_sources()))

    def test_optional_variable_cannot_replace_builtin_identity(self):
        extra = json.dumps([{"url":"https://www.facebook.com/MOFA.IQ", "name":"Replacement"},
                            {"url":"https://www.facebook.com/ExtraFixture", "name":"Extra"}])
        with patch.dict(os.environ, {"GOVERNMENT_FACEBOOK_PAGES":extra}), patch.object(gov.media, "FACEBOOK_PAGE_URLS", []):
            result = gov.registry()
        self.assertEqual(len(result), 49)
        self.assertNotEqual(result["page:mofa.iq"]["name"], "Replacement")

if __name__=="__main__":
    unittest.main()
