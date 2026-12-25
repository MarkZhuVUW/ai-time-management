import json
import unittest
from app_log_review import audit, audit_window, summarize, journal_category, LOG_DAYS, UNITS, ferry_file_review
from run_app_log_review import validate_unit, validate_wealth, validate_ferry

class ReviewTests(unittest.TestCase):
    def test_redacted_rad_and_legacy_logs(self):
        entries=[
            {"MESSAGE":'RAD_EVENT '+json.dumps({"event":"http_response","status":409,"code":"handshake_timeout","request_id":"private-id"}),"__REALTIME_TIMESTAMP":"1798202290000000"},
            {"MESSAGE":'RAD_EVENT '+json.dumps({"event":"sdk_error","code":2104,"detail":"private token"}),"__REALTIME_TIMESTAMP":"1798202291000000"},
            {"MESSAGE":'RAD_EVENT '+json.dumps({"event":"sdk_error","code":502}),"__REALTIME_TIMESTAMP":"1798202292000000"},
            {"MESSAGE":'1.2.3.4 - - [date] "GET /private?token=abc HTTP/1.1" 503 -'},
            {"MESSAGE":"ValueError: private bank amount"},
            {"MESSAGE":"private fatal text","PRIORITY":"3"},
        ]
        result=summarize([json.dumps(e) for e in entries])
        self.assertEqual(result["rows"],6)
        self.assertEqual(sum(e["count"] for e in result["groups"]),6)
        self.assertTrue(any(e["event"]=="broker_info" and e["code"]==2104 for e in result["groups"]))
        self.assertTrue(any(e["event"]=="http_status" and e["status"]==503 for e in result["groups"]))
        raw=json.dumps(result)
        for secret in ("private-id","private token","1.2.3.4","token=abc","private bank amount","private fatal"):
            self.assertNotIn(secret,raw)
    def test_untrusted_fields_and_bounds(self):
        self.assertEqual(journal_category({"MESSAGE":'RAD_EVENT '+json.dumps({"event":"http_response","status":503,"code":"secret_123","outcome":"secret"})}),("http_response",503,None,None))
        result=summarize(["bad","{}","{}"],limit=2)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["rows"],2)
        self.assertEqual(result["invalid"],1)
        with self.assertRaises(ValueError):
            audit("unauthorized")
    def test_runner_revalidates_all_remote_categories(self):
        unit={"unit":"rad-trader.service","available":True,"truncated":False,"rows":1,
              "invalid":0,"oldest":None,"latest":None,"raw":"private credential",
              "groups":[{"event":"sdk_error","status":None,"code":"private token","outcome":None,"count":1}]}
        with self.assertRaises(ValueError):
            validate_unit(unit,"rad-trader.service")
        unit["groups"]=[{"event":"broker_callback","status":None,"code":502,"outcome":None,"count":1,"raw":"private credential"}]
        self.assertNotIn("private credential",json.dumps(validate_unit(unit,"rad-trader.service")))
        self.assertIsNone(validate_wealth(None))
        with self.assertRaises(ValueError):
            validate_wealth({"days":["private"],"groups":[],"invalid":0,"unavailable":0})
    def test_review_window_is_bounded_to_last_15_days(self):
        now=1798203448
        start=now-15*86400
        self.assertEqual(LOG_DAYS,15)
        self.assertEqual(audit_window(now),(start,now))
        self.assertEqual(audit_window(now,until=now-10),(start,now-10))
        self.assertEqual(audit_window(now,start+1,now-1),(start+1,now-1))
        self.assertEqual(audit_window(now+5,start,now,skew=60),(start,now))
        for bounds in ((start-1,now),(now,now),(start,now+1),(False,now),(start,True)):
            with self.assertRaises(ValueError):
                audit_window(now,*bounds)
        self.assertIn("ferry-express.service",UNITS["edge"])
        with self.assertRaises(ValueError):
            validate_wealth({"days":["2026-12-01"]*16,"groups":[],"invalid":0,"unavailable":0})

    def test_ferry_private_logs_are_windowed_bounded_and_redacted(self):
        import tempfile
        import gzip
        from datetime import datetime, timezone
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            state=Path(directory)
            old=datetime(2026,12,24,12,tzinfo=timezone.utc)
            now=datetime(2026,12,25,12,tzinfo=timezone.utc)
            def record(stamp,event="feed_failed",reason="http_error"):
                return json.dumps({"at":stamp.isoformat(),"component":"ferry_proxy","event":event,"level":"WARN",
                                   "feed":"tripupdates","status":503,"reason":reason,"raw":"private payload"})+"\n"
            with gzip.open(state/"2026-12-24.jsonl.gz","wt") as output:
                output.write(record(old))
            (state/"2026-12-25.jsonl").write_text(record(now)+record(now,reason="private credential"))
            result=ferry_file_review(int(now.timestamp())-30,int(now.timestamp())+30,state)
            self.assertEqual(result["rows"],2)
            self.assertEqual(result["days"],["2026-12-25"])
            self.assertNotIn("private",json.dumps(validate_ferry(result)))
            self.assertEqual(sum(row["count"] for row in result["groups"]),2)
            result["groups"][0]["reason"]="private"
            with self.assertRaises(ValueError):
                validate_ferry(result)

    def test_status_only_when_appropriate(self):
        self.assertIsNone(journal_category({"MESSAGE":'RAD_EVENT {"event":"http_response","status":200}'}))
        self.assertIsNone(journal_category({"MESSAGE":"normal forecast","PRIORITY":"6"}))
        self.assertEqual(journal_category({"MESSAGE":'{"component":"wealth","level":"ERROR","kind":"diagnostic_write_failed","secret":"secret"}'}),("wealth_journal",None,"diagnostic_write_failed",None))

if __name__=="__main__":
    unittest.main()
