import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from rad.flex_sync import FlexSync,FlexFailure,retrieve,parse_response,NoRedirect,ranking_missing,ranking_repair_missing,ranking_window,expected_report_date,recent_retry_delay,nav_gap_window,observed_margin_capability
from rad.history_import import PrivateHistory,merge_history,parse_flex
from rad.risk import Rejected
from test_sources import XML

class SyncTests(unittest.TestCase):
    def test_authoritative_capability_requires_current_exact_account_and_customer(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        now=datetime(2026,1,2,19,tzinfo=ZoneInfo("America/New_York")).timestamp()
        xml=XML.replace("20260103","20260102").replace('dateOpened="20260101"','dateOpened="20260101" accountCapabilities="Margin" customerType="Individual"')
        self.assertEqual(observed_margin_capability(xml,"U123",now),{"category":"margin","report_date":"2026-01-02","observed_at":now})
        self.assertEqual(observed_margin_capability(xml.replace('accountCapabilities="Margin"','accountCapabilities="Portfolio Margin"'),"U123",now)["category"],"margin")
        self.assertEqual(observed_margin_capability(xml.replace('accountCapabilities="Margin"','accountCapabilities="Cash"'),"U123",now)["category"],"cash")
        for bad in (xml.replace('customerType="Individual"','customerType="IRA"'),
                    xml.replace('customerType="Individual"',''),xml.replace('accountCapabilities="Margin"',''),
                    xml.replace('accountCapabilities="Margin"','accountCapabilities="Unknown"'),
                    xml.replace('accountCapabilities="Margin"','accountCapabilities="Margin" dateClosed="20260102"'),
                    xml.replace('toDate="20260102"','toDate="20260101"'),
                    xml.replace('AccountInformation accountId="U123"','AccountInformation accountId="U999"')):
            self.assertIsNone(observed_margin_capability(bad,"U123",now))
        self.assertIsNone(observed_margin_capability(xml,"DU123",now))
        self.assertIsNone(observed_margin_capability(xml,"U999",now))

    def test_capability_only_fresh_successful_flex_not_archive_or_stale(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        now=[datetime(2026,1,2,19,tzinfo=ZoneInfo("America/New_York")).timestamp()]
        xml=XML.replace("20260103","20260102").replace('dateOpened="20260101"','dateOpened="20260101" accountCapabilities="Margin" customerType="Individual"')
        with tempfile.TemporaryDirectory() as tmp:
            store=PrivateHistory(Path(tmp)/"history")
            # A local archive, even correct-looking XML, does not establish permission.
            store.write("U123",xml)
            fetch=Mock(return_value=xml)
            sync=FlexSync(Path(tmp)/"config",store,fetch,lambda:now[0])
            sync.configure("U123","synthetic123","12")
            self.assertEqual(sync.capability("U123"),"unverified")
            with patch.object(sync,"backfill"):
                self.assertTrue(sync.run_once())
            self.assertEqual(sync.capability("U123"),"margin")
            self.assertEqual(sync.capability("U999"),"unverified")
            self.assertEqual(sync.capability("DU123"),"unverified")
            self.assertNotIn("accountCapabilities",sync.path.read_text())
            self.assertNotIn("customerType",sync.path.read_text())
            now[0]+=86401
            self.assertEqual(sync.capability("U123"),"unverified")
            now[0]-=86401
            sync.save({**sync.config,"next_due":0})
            # A fresh download for another account must fail identity validation
            # and invalidate the previously approved account evidence.
            fetch.return_value=xml.replace('U123','U999')
            with patch.object(sync,"backfill"):
                self.assertFalse(sync.run_once())
            self.assertEqual(sync.capability("U123"),"unverified")
            sync.save({**sync.config,"next_due":0})
            fetch.return_value=xml.replace('accountCapabilities="Margin"','')
            with patch.object(sync,"backfill"):
                self.assertTrue(sync.run_once())
            self.assertEqual(sync.capability("U123"),"unverified")
            self.assertIsNone(sync.config["margin_capability"])
            sync.disable("U123")
            self.assertEqual(sync.capability("U123"),"unverified")

    def test_success_before_evening_does_not_defer_todays_report_for_six_hours(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        for month,day in ((1,6),(7,7)):
            t=datetime(2026,month,day,17,30,tzinfo=ZoneInfo("America/New_York"))
            previous=t.replace(day=day-1).date().isoformat()
            data={"confirmed_through":previous,"portfolio":[{"date":previous}],
                  "ranking_days":[{"date":previous,"rows":[{"symbol":"TEST"}]}]}
            self.assertEqual(recent_retry_delay(data,t.timestamp()),1800)
            self.assertEqual(recent_retry_delay(data,t.replace(minute=59,second=58).timestamp()),60)
            self.assertEqual(recent_retry_delay(data,t.replace(hour=9).timestamp()),21600)
            self.assertEqual(recent_retry_delay(data,t.replace(hour=18).timestamp()),3600)

    def test_recent_report_freshness_uses_new_york_and_retries_lag(self):
        from datetime import datetime,timezone
        now=datetime(2026,12,10,0,36,tzinfo=timezone.utc).timestamp()
        self.assertEqual(expected_report_date(now),"2026-12-09")
        data={"confirmed_through":"2026-12-08","portfolio":[{"date":"2026-12-08"}],"ranking_days":[{"date":"2026-12-09","rows":[{"symbol":"TEST"}]}]}
        self.assertEqual(recent_retry_delay(data,now),3600)
        data["confirmed_through"]="2026-12-09"
        self.assertEqual(recent_retry_delay(data,now),21600)
        data["portfolio"].append({"date":"2026-12-09"});data["ranking_days"]=[]
        self.assertEqual(recent_retry_delay(data,now),3600)

    def test_gap_scan_ignores_weekends_and_keeps_verified_anchor(self):
        data={"portfolio":[{"date":d} for d in ("2026-12-04","2026-12-07","2026-12-09","2026-12-10")]}
        self.assertEqual(tuple(map(str,nav_gap_window(data))),("2026-12-07","2026-12-09"))
        self.assertIsNone(nav_gap_window(data,"2026-12-08"))
        long={"portfolio":[{"date":"2026-01-01"},{"date":"2026-03-01"}]}
        self.assertEqual(tuple(map(str,nav_gap_window(long))),("2026-01-01","2026-01-30"))

    def test_offline_catchup_uses_overlapping_forward_batches(self):
        from datetime import datetime,timezone
        with tempfile.TemporaryDirectory() as tmp:
            store=PrivateHistory(Path(tmp)/"history")
            initial=store.write("U123",XML)
            now=datetime(2026,12,10,0,36,tzinfo=timezone.utc).timestamp()
            fetch=Mock(return_value=XML)
            sync=FlexSync(Path(tmp)/"config",store,fetch,lambda:now)
            sync.configure("U123","synthetic123","12")
            self.assertTrue(sync.run_once())
            from datetime import date,timedelta
            anchor=date.fromisoformat(initial["confirmed_through"])
            fetch.assert_called_once_with("synthetic123","12",fd=anchor.strftime("%Y%m%d"),td=(anchor+timedelta(days=29)).strftime("%Y%m%d"))
            self.assertEqual(sync.config["next_due"],now+3600)
            self.assertEqual(store.read("U123")["portfolio"],initial["portfolio"])
            self.assertFalse(sync.run_once())

    def test_gap_worker_persists_cursor_and_rate_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            data={"portfolio":[{"date":"2026-12-07"},{"date":"2026-12-09"}]}
            store=Mock();store.read.return_value=data;store.write.return_value=data
            now=[1000];sync=FlexSync(Path(tmp)/"config",store,Mock(return_value=XML),lambda:now[0])
            sync.configure("U123","synthetic123","12")
            sync.save({**sync.config,"status":"ready","next_due":99999})
            self.assertTrue(sync.run_gap_once())
            self.assertEqual(sync.config["gap_cursor"],"2026-12-08")
            sync.fetch.assert_called_once_with("synthetic123","12",fd="20261207",td="20261209")
            now[0]+=61
            self.assertFalse(sync.run_gap_once())
            self.assertIsNone(sync.config["gap_cursor"])
            sync.save({**sync.config,"gap_next_due":0})
            sync.fetch=Mock(side_effect=FlexFailure("flex_1018"))
            self.assertFalse(sync.run_gap_once())
            self.assertEqual(sync.config["gap_next_due"],now[0]+900)
            self.assertEqual(sync.config["ranking_error"],"flex_1018")

    def test_fetch_protocol(self):
        success="<FlexStatementResponse><Status>Success</Status><ReferenceCode>123</ReferenceCode></FlexStatementResponse>"
        pending="<FlexStatementResponse><Status>Fail</Status><ErrorCode>1019</ErrorCode></FlexStatementResponse>"
        fetch=Mock(side_effect=[success,pending,XML])
        sleep=Mock()
        self.assertEqual(retrieve("synthetic123","456",fetch,sleep),XML)
        self.assertEqual(fetch.call_args_list[-1].args,("GetStatement","synthetic123","123"))
        fetch=Mock(side_effect=[success,XML])
        self.assertEqual(retrieve("synthetic123","456",fetch,sleep,period=365),XML)
        self.assertEqual(fetch.call_args_list[0].kwargs,{"p":365})
        with self.assertRaises(ValueError):retrieve("synthetic123","456",fetch,sleep,period=366)
        fetch=Mock(side_effect=[success,XML])
        self.assertEqual(retrieve("synthetic123","456",fetch,sleep,fd="20260101",td="20260103"),XML)
        self.assertEqual(fetch.call_args_list[0].kwargs,{"fd":"20260101","td":"20260103"})
        with self.assertRaises(ValueError):retrieve("synthetic123","456",fetch,sleep,fd="bad",td="20260103")
        sleep.assert_called_once_with(5)
        for response in ("<bad", "<!DOCTYPE x><x/>","<x/>"):
            with self.assertRaises(FlexFailure):retrieve("synthetic123","456",lambda *a:response,sleep)
        with self.assertRaises(FlexFailure):retrieve("synthetic123","456",Mock(side_effect=[success,"<x><ErrorCode>1012</ErrorCode></x>"]),sleep)
        with self.assertRaises(FlexFailure):retrieve("synthetic123","456",Mock(side_effect=[success]+[pending]*6),sleep)
        self.assertIsNone(NoRedirect().redirect_request())
    def test_daily_sync_persistence_and_disable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"config.json"
            store=PrivateHistory(Path(tmp)/"history")
            now=[1000]
            fetch=Mock(return_value=XML)
            sync=FlexSync(path,store,fetch,lambda:now[0])
            self.assertEqual(sync.status("U123")["status"],"not_configured")
            self.assertFalse(sync.run_once())
            for invalid in (("bad","synthetic123","12"),("U123","bad","12"),("U123","synthetic123","bad")):
                with self.assertRaises(Rejected):sync.configure(*invalid)
            sync.configure("U123","synthetic123","12")
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
            self.assertEqual(sync.status("U999")["status"],"not_configured")
            self.assertTrue(sync.run_once())
            self.assertEqual(sync.status("U123")["status"],"ready")
            self.assertEqual(sync.status("U123")["query_id"],"12")
            with self.assertRaises(Rejected):sync.retry("U999")
            with self.assertRaises(Rejected):sync.retry("U123")
            self.assertNotIn("synthetic123",str(sync.status("U123")))
            self.assertFalse(sync.run_once())
            sync=FlexSync(path,store,fetch,lambda:now[0])
            self.assertFalse(sync.run_once())
            now[0]+=86401
            self.assertTrue(sync.run_once())
            self.assertEqual(len(store.read("U123")["portfolio"]),2)
            sync.disable("U999");self.assertTrue(path.exists())
            sync.disable("U123");self.assertFalse(path.exists())
            self.assertEqual(len(store.read("U123")["portfolio"]),2)
    def test_failure_retry_preserves_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=PrivateHistory(Path(tmp)/"history");store.write("U123",XML)
            now=[100]
            fetch=Mock(side_effect=[FlexFailure("flex_1012"),XML.replace("U123","U999"),OSError("secret"),XML])
            sync=FlexSync(Path(tmp)/"config",store,fetch,lambda:now[0])
            sync.configure("U123","synthetic123","12")
            for code in ("flex_1012","report_validation","network_or_storage"):
                self.assertFalse(sync.run_once())
                self.assertEqual(sync.status("U123")["error_code"],code)
                self.assertFalse(sync.run_once())
                self.assertEqual(len(store.read("U123")["portfolio"]),2)
                now[0]+=21601
            self.assertTrue(sync.run_once())
            sync.path.chmod(0o644)
            self.assertEqual(FlexSync(sync.path,store).config,{})
    def test_disabled_while_fetching(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Mock()
            sync=FlexSync(Path(tmp)/"config",store)
            sync.configure("U123","synthetic123","12")
            def fetch(*args,**kwargs):
                self.assertFalse(sync.run_once())
                sync.disable("U123")
                return XML
            sync.fetch=fetch
            self.assertFalse(sync.run_once())
            store.write.assert_not_called()
    def test_upgrade_retries_saved_validation_failure_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"config"
            sync=FlexSync(path,Mock(),clock=lambda:100)
            sync.configure("U123","synthetic123","12")
            sync.save({**sync.config,"schema":1,"status":"failed","error_code":"report_validation","next_due":20000})
            upgraded=FlexSync(path,Mock(),clock=lambda:100)
            self.assertEqual(upgraded.status("U123")["status"],"configured")
            self.assertEqual(upgraded.config["next_due"],0)
            self.assertEqual(upgraded.config["token"],"synthetic123")
            upgraded.save({**upgraded.config,"status":"failed","error_code":"report_validation","next_due":20000})
            self.assertEqual(FlexSync(path,Mock()).config["next_due"],20000)
    def test_upgrade_preserves_archive_cursor_and_rate_limit_deadline(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"config"
            sync=FlexSync(path,Mock(),clock=lambda:100)
            sync.configure("U123","synthetic123","12")
            sync.save({**sync.config,"schema":8,"status":"ready","ranking_error":"flex_1018","ranking_next_due":1000,"next_due":700,"ranking_cursor":"2024-01-01"})
            upgraded=FlexSync(path,Mock(),clock=lambda:100)
            self.assertEqual(upgraded.config["schema"],11)
            self.assertEqual(upgraded.config["next_due"],1000)
            self.assertEqual(upgraded.config["ranking_next_due"],1000)
            self.assertEqual(upgraded.config["ranking_cursor"],"2024-01-01")
            self.assertEqual(upgraded.config["ranking_error"],"flex_1018")
            self.assertFalse(upgraded.run_once())
    def test_twr_archive_replay_does_not_advance_network_retry_fence(self):
        from rad.history_import import PrivateHistory
        with tempfile.TemporaryDirectory() as tmp:
            store=PrivateHistory(Path(tmp)/"history")
            fetch=Mock(side_effect=AssertionError("No network call during local replay"))
            sync=FlexSync(Path(tmp)/"config",store,fetch=fetch,clock=lambda:100)
            sync.configure("U123","synthetic123","12")
            sync.save({**sync.config,"archive_replay_schema":11,"next_due":3000,"ranking_next_due":3000,
                       "status":"ready","ranking_error":"flex_1018"})
            with patch.object(store,"replay_archive",wraps=store.replay_archive) as replay:
                sync.run_work_once()
                replay.assert_called_once_with("U123")
            self.assertEqual(sync.config["archive_replay_schema"],13)
            self.assertEqual(sync.config["next_due"],3000)
            self.assertEqual(sync.config["ranking_next_due"],3000)
            fetch.assert_not_called()
    def test_size_fallback_and_bounded_backfill(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Mock()
            sync=FlexSync(Path(tmp)/"config",store,fetch=Mock(side_effect=[FlexFailure("flex_report_too_large"),XML]))
            cfg={"token":"synthetic123","query":"12","account":"U123"}
            with patch("rad.flex_sync.time.sleep"):
                self.assertEqual(sync.recent_report(cfg),XML)
                self.assertEqual(sync.fetch.call_args_list[0].kwargs,{"period":30})
                self.assertEqual(sync.fetch.call_args_list[1].kwargs,{"period":7})
                sync.fetch=Mock(return_value=XML)
                store.write.return_value={"inception":True,"confirmed_through":"2026-02-03","portfolio":[{"date":"2026-01-01"}]}
                sync.backfill(cfg,0,{"confirmed_through":"2026-02-03","portfolio":[{"date":"2026-02-01"}]})
                self.assertEqual(sync.fetch.call_args.kwargs,{"fd":"20260103","td":"20260201"})
    def test_backfill_crosses_previous_one_year_cutoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Mock();sync=FlexSync(Path(tmp)/"config",store,fetch=Mock(return_value=XML))
            cfg={"token":"synthetic123","query":"12","account":"U123"}
            old={"account_opened":"2025-10-01","confirmed_through":"2026-12-07","portfolio":[{"date":"2025-12-05"}],"inception":False}
            store.write.side_effect=[{**old,"portfolio":[{"date":"2025-11-06"}]},{**old,"portfolio":[{"date":"2025-10-08"}]},{**old,"inception":True,"portfolio":[{"date":"2025-10-01"}]}]
            with patch("rad.flex_sync.time.sleep"):
                sync.backfill(cfg,0,old)
            self.assertEqual([c.kwargs for c in sync.fetch.call_args_list],[{"fd":"20251106","td":"20251205"},{"fd":"20251008","td":"20251106"},{"fd":"20251001","td":"20251008"}])
    def test_opening_boundary_is_rechecked_even_when_first_nav_precedes_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Mock();sync=FlexSync(Path(tmp)/"config",store,fetch=Mock(return_value=XML))
            cfg={"token":"synthetic123","query":"12","account":"U123"}
            old={"account_opened":"2022-03-30","confirmed_through":"2026-12-07","portfolio":[{"date":"2022-03-29"}],"inception":False}
            store.write.return_value={**old,"inception":True}
            with patch("rad.flex_sync.time.sleep"):
                sync.backfill(cfg,0,old)
            self.assertEqual(sync.fetch.call_args.kwargs,{"fd":"20220322","td":"20220406"})
            store.write.return_value=old;sync.fetch.reset_mock()
            with patch("rad.flex_sync.time.sleep"):
                sync.backfill(cfg,0,old)
            self.assertEqual([c.kwargs for c in sync.fetch.call_args_list],[{"fd":"20220322","td":"20220406"},{"fd":"20220330","td":"20220406"},{"fd":"20220329","td":"20220329"},{"fd":"20220330","td":"20220330"}])
    def test_opening_day_fallback_survives_rejected_ranges(self):
        with tempfile.TemporaryDirectory() as tmp:
            old={"account_opened":"2022-03-30","confirmed_through":"2026-12-07","portfolio":[{"date":"2022-03-29"}],"inception":False}
            store=Mock()
            fetch=Mock(side_effect=[FlexFailure("flex_1012"),XML,XML])
            store.write.side_effect=[Rejected("range lacks opening evidence"),{**old,"inception":True}]
            sync=FlexSync(Path(tmp)/"config",store,fetch=fetch)
            with patch("rad.flex_sync.time.sleep"):
                sync.backfill({"token":"synthetic123","query":"12","account":"U123"},0,old)
            self.assertEqual(fetch.call_args.kwargs,{"fd":"20220329","td":"20220329"})
            self.assertEqual(fetch.call_count,3)

    def test_opening_recovery_stops_at_broker_rate_limit_or_cancel(self):
        with tempfile.TemporaryDirectory() as tmp:
            old={"account_opened":"2022-03-30","confirmed_through":"2026-12-07","portfolio":[{"date":"2022-03-29"}],"inception":False}
            cfg={"token":"synthetic123","query":"12","account":"U123"}
            store=Mock()
            fetch=Mock(side_effect=FlexFailure("flex_1018"))
            sync=FlexSync(Path(tmp)/"config",store,fetch=fetch)
            with patch("rad.flex_sync.time.sleep"):
                with self.assertRaises(FlexFailure) as error:sync.backfill(cfg,0,old)
            self.assertEqual(error.exception.code,"flex_1018")
            fetch.assert_called_once()
            store.write.assert_not_called()
            fetch.reset_mock()
            with patch("rad.flex_sync.time.sleep",side_effect=lambda _:setattr(sync,"generation",1)):
                sync.backfill(cfg,0,old)
            fetch.assert_not_called()

    def test_opening_boundary_can_anchor_real_deposits_without_fabrication(self):
        opening=parse_flex(XML,"U123")
        partial={**opening,"inception":False,"confirmed_through":"2026-01-04","portfolio":[{"date":"2026-01-01","value":"100","deposits":"0"},{"date":"2026-01-03","value":"220","deposits":"100"},{"date":"2026-01-04","value":"340","deposits":"200"}]}
        anchored=merge_history(partial,opening)
        self.assertTrue(anchored["inception"])
        self.assertEqual(anchored["portfolio"][-1]["deposits"],"300")
    def test_worker_and_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            sync=FlexSync(Path(tmp)/"config",Mock())
            stop=Mock()
            stop.is_set.return_value=False;stop.wait.return_value=True
            sync.run_once=Mock(side_effect=OSError())
            sync.worker(stop)
            with patch("rad.flex_sync.threading.Thread") as thread:
                self.assertIsInstance(sync.start(),threading.Event)
                thread.return_value.start.assert_called_once()
        old=parse_flex(XML,"U123")
        new={**old,"inception":False,"confirmed_through":"2026-01-04","portfolio":[{"date":"2026-01-03","value":"220","deposits":"0"},{"date":"2026-01-04","value":"340","deposits":"100"}]}
        result=merge_history(old,new)
        self.assertTrue(result["inception"])
        self.assertEqual(result["portfolio"][-1]["deposits"],"300")
        self.assertEqual(merge_history({},old),old)
        with self.assertRaises(Rejected):merge_history(old,{**new,"portfolio":[new["portfolio"][-1]]})
        with self.assertRaises(Rejected):merge_history(old,{**old,"portfolio":[old["portfolio"][0],{**old["portfolio"][1],"deposits":"999"}]})
        with self.assertRaises(Rejected):merge_history(old,{**old,"portfolio":[{**p,"deposits":str(int(p["deposits"])+10)} for p in old["portfolio"]]})
        self.assertTrue(merge_history({**new,"confirmed_through":"2026-01-04"},old)["inception"])

    def test_ranking_archive_resumes_independently_from_nav_inception(self):
        data={"inception":True,"account_opened":"2025-01-01","confirmed_through":"2026-01-31","portfolio":[{"date":"2025-01-01"},{"date":"2025-02-01"},{"date":"2026-01-31"}],"ranking_days":[{"date":"2026-01-31","rows":[{"conid":"1","symbol":"TEST","amount":"0"}]}]}
        self.assertEqual(ranking_missing(data),["2025-01-01","2025-02-01"])
        self.assertEqual(tuple(str(x) for x in ranking_window(data)),("2025-01-03","2025-02-01"))
        with tempfile.TemporaryDirectory() as tmp:
            store=Mock();store.read.return_value=data;store.write.return_value=data
            now=[1000];path=Path(tmp)/"config"
            sync=FlexSync(path,store,Mock(return_value=XML),lambda:now[0])
            sync.configure("U123","synthetic123","12")
            sync.save({**sync.config,"status":"ready","next_due":99999})
            self.assertTrue(sync.run_ranking_once())
            self.assertEqual(sync.fetch.call_args.kwargs,{"fd":"20250103","td":"20250201"})
            self.assertEqual(sync.config["ranking_next_due"],now[0]+60)
            self.assertFalse(sync.run_ranking_once())
            now[0]+=61
            sync=FlexSync(path,store,Mock(side_effect=FlexFailure("flex_1018")),lambda:now[0])
            self.assertFalse(sync.run_ranking_once())
            self.assertEqual(sync.status("U123")["ranking_status"],"rate_limited")
            self.assertEqual(sync.config["ranking_cursor"],"2025-01-02")
            self.assertFalse(sync.run_ranking_once())
            now[0]+=901;sync.fetch=Mock(return_value=XML)
            self.assertTrue(sync.run_ranking_once())
            self.assertEqual(sync.fetch.call_args.kwargs,{"fd":"20250101","td":"20250101"})
            now[0]+=181
            self.assertFalse(sync.run_ranking_once())
            self.assertEqual(sync.status("U123")["ranking_status"],"partial")
            self.assertEqual(sync.status("U123")["ranking_missing_dates"],2)
            # Data absence cannot be marked complete merely because the scan ended.
            self.assertIsNone(sync.config["ranking_cursor"])
            store.read.return_value={**data,"ranking_days":[{"start":"2025-01-01","date":"2026-01-31","rows":[{"conid":"1","symbol":"TEST","amount":"0"}]}]}
            now[0]+=604801
            self.assertEqual(ranking_missing(store.read.return_value),[])
            self.assertEqual(ranking_repair_missing(store.read.return_value),["2026-01-31"])
            self.assertTrue(sync.run_ranking_once())
            self.assertEqual(sync.fetch.call_args.kwargs,{"fd":"20260102","td":"20260131"})
            store.read.return_value["ranking_days"].append({"date":"2026-01-31","rows":[{"conid":"1","symbol":"TEST","amount":"0"}]})
            now[0]+=61
            self.assertFalse(sync.run_ranking_once())
            self.assertEqual(sync.status("U123")["ranking_status"],"complete")

    def test_latest_priority_and_round_robin_repair(self):
        with tempfile.TemporaryDirectory() as tmp:
            sync=FlexSync(Path(tmp)/"config",Mock())
            sync.run_once=Mock(side_effect=[True,False,False,False,False])
            sync.run_ranking_once=Mock(return_value=True)
            sync.run_gap_once=Mock(return_value=True)
            sync.run_inception_once=Mock(return_value=True)
            sync.run_work_once()
            sync.run_ranking_once.assert_not_called()
            for job in (sync.run_ranking_once,sync.run_gap_once,sync.run_inception_once,sync.run_ranking_once):
                sync.run_work_once()
                self.assertTrue(job.called)
            self.assertEqual([sync.run_ranking_once.call_count,sync.run_gap_once.call_count,sync.run_inception_once.call_count],[2,1,1])

    def test_inception_scan_yields_and_honors_rate_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Mock()
            old={"portfolio":[{"date":"2026-01-02"}],"confirmed_through":"2026-01-31","inception":False}
            store.read.return_value=old
            now=[1000]
            sync=FlexSync(Path(tmp)/"config",store,Mock(),lambda:now[0])
            sync.configure("U123","synthetic123","12")
            sync.save({**sync.config,"status":"ready"})
            sync.backfill=Mock()
            self.assertTrue(sync.run_inception_once())
            self.assertEqual(sync.backfill.call_args.kwargs,{"max_batches":1})
            self.assertEqual(sync.config["inception_next_due"],4600)
            self.assertFalse(sync.run_inception_once())
            now[0]=4601
            sync.backfill.side_effect=FlexFailure("flex_1018")
            self.assertFalse(sync.run_inception_once())
            self.assertEqual(sync.config["ranking_error"],"flex_1018")
            self.assertGreaterEqual(sync.config["next_due"],5501)
            self.assertFalse(sync.run_inception_once())

    def test_failed_repair_yields_until_next_tick(self):
        with tempfile.TemporaryDirectory() as tmp:
            sync=FlexSync(Path(tmp)/"config",Mock())
            sync.run_once=Mock(return_value=False)
            def failed():
                sync.config={"ranking_next_due":1060}
                return False
            sync.run_ranking_once=Mock(side_effect=failed)
            sync.run_gap_once=Mock(return_value=True)
            sync.run_inception_once=Mock(return_value=True)
            sync.run_work_once()
            sync.run_gap_once.assert_not_called()
            sync.run_work_once()
            sync.run_gap_once.assert_called_once()

class RankingCoverageTests(unittest.TestCase):
    def test_later_overlap_does_not_discard_annual_report(self):
        data={"inception":True,"portfolio":[{"date":d} for d in ("2025-01-01","2025-06-01","2025-12-31","2026-01-01")],
              "ranking_days":[{"start":"2025-01-01","date":"2025-12-31","rows":[{"symbol":"S"}]},
                              {"start":"2025-12-30","date":"2026-01-01","rows":[{"symbol":"S"}]},
                              {"date":"2026-01-01","rows":[{"symbol":"S"}]}]}
        self.assertEqual(ranking_missing(data),[])
