import json
import unittest
from app_log_review import audit, audit_window, summarize, journal_category, LOG_DAYS, UNITS, ferry_file_review, service_state, gateway_listener_state
from run_app_log_review import validate_unit, validate_wealth, validate_ferry, validate_service_state, validate_gateway_listener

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
    def test_wealth_budget_alert_diagnostics_preserve_fixed_categories(self):
        groups = [{"level": level, "operation": "budget_alert", "status": status,
                   "kind": kind, "count": 1, "raw": "private data"}
                  for level, status, kind in (("WARN", 503, None), ("INFO", 200, None),
                                              ("INFO", 204, None), ("ERROR", None, "timeout"))]
        snapshot = {"days": ["2026-12-27"], "groups": groups, "invalid": 0, "unavailable": 0}
        safe = validate_wealth(snapshot)
        self.assertEqual(safe["groups"], [{k: v for k, v in row.items() if k != "raw"} for row in groups])
        self.assertNotIn("private data", json.dumps(safe))
        groups[0]["operation"] = "unrecognized"
        with self.assertRaises(ValueError):
            validate_wealth(snapshot)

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
            self.assertTrue(all(row["first"]==row["last"]==result["oldest"] for row in result["groups"]))
            result["groups"][0]["reason"]="private"
            with self.assertRaises(ValueError):
                validate_ferry(result)

    def test_event_spans_are_per_category_and_independent_of_row_order(self):
        def line(stamp,code):
            return json.dumps({"MESSAGE":"RAD_EVENT "+json.dumps({"event":"sdk_error","code":code,
                "detail":"forged first and sensitive data"}),"__REALTIME_TIMESTAMP":stamp})
        result=summarize([line("1798202292000000",502),line("1798202300000000",2104),
                          line("1798202290000000",502),line(None,502)])
        row=next(row for row in result["groups"] if row["code"]==502)
        self.assertEqual(row["count"],3)
        self.assertEqual(row["first"],result["oldest"])
        self.assertEqual(row["last"],"2026-12-25T12:38:12+00:00")
        self.assertLess(row["last"],result["latest"])
        unit={**result,"unit":"rad-trader.service","available":True}
        self.assertNotIn("sensitive",json.dumps(validate_unit(unit,"rad-trader.service")))
        row["last"]="2026-12-26T00:00:00+00:00"
        with self.assertRaises(ValueError):
            validate_unit(unit,"rad-trader.service")

    def test_service_state_is_read_only_fixed_and_revalidated(self):
        from unittest.mock import patch
        from subprocess import CompletedProcess
        with patch("app_log_review.subprocess.run",return_value=CompletedProcess([],0,
                b"ActiveState=active\nSubState=running\nResult=success\nExecStart=private\n",b"")) as run:
            self.assertEqual(service_state("rad-gateway-app.service"),
                {"ActiveState":"active","SubState":"running","Result":"success"})
            cmd=run.call_args.args[0]
            self.assertEqual(cmd[:2],["systemctl","show"])
            self.assertEqual(cmd[-1],"rad-gateway-app.service")
            self.assertNotIn("ExecStart",str(cmd))
            with self.assertRaises(ValueError):
                service_state("unrelated.service")
        with patch("app_log_review.subprocess.run",return_value=CompletedProcess([],0,
                b"ActiveState=private\nSubState=failed\nResult=exit-code\n",b"")):
            self.assertIsNone(service_state("rad-gateway-app.service")["ActiveState"])
        with self.assertRaises(ValueError):
            validate_service_state({"ActiveState":"private","SubState":"running"})
        self.assertEqual(validate_service_state({"ActiveState":"failed","SubState":"failed","Result":"exit-code","raw":"private"}),
            {"ActiveState":"failed","SubState":"failed","Result":"exit-code"})

    def test_gateway_listener_is_fixed_read_only_and_redacted(self):
        from unittest.mock import patch
        from subprocess import CompletedProcess, TimeoutExpired
        for stdout,returncode,expected in ((b"",0,"not_listening"),
               (b"LISTEN 0 50 127.0.0.1:4001 0.0.0.0:*\n",0,"listening"),
               (b"LISTEN 0 50 [::]:4001 [::]:*\n",0,"listening"),
               (b"LISTEN 0 50 127.0.0.1:9999 0.0.0.0:*\n",0,None),
               (b"private diagnostic",0,None),(b"",1,None),(b"a"*8193,0,None)):
            with patch("app_log_review.subprocess.run",return_value=CompletedProcess([],returncode,stdout,b"private")) as run:
                self.assertEqual(gateway_listener_state(),expected)
                run.assert_called_once_with(["ss","-H","-ltn","sport = :4001"],capture_output=True,timeout=5)
                self.assertEqual(validate_gateway_listener(expected),expected)
        with patch("app_log_review.subprocess.run",side_effect=TimeoutExpired("ss",5)):
            self.assertIsNone(gateway_listener_state())
        for value in (True,42,"private address",{"raw":"private"}):
            with self.assertRaises(ValueError):
                validate_gateway_listener(value)

    def test_native_login_and_restart_only_allow_fixed_statuses(self):
        def event(name,**kwargs):
            return json.dumps({"MESSAGE":"RAD_EVENT "+json.dumps({"event":name,"account":"private",**kwargs})})
        rows=[event("bridge_status",state="login_ready"),event("bridge_status",stage="session_restart",state="session_restart_ready"),
              event("bridge_status",stage="session_restart",outcome="verified"),event("bridge_status",stage="session_restart",outcome="unverified"),
              event("resident_reauth",outcome="required"),event("bridge_status",state="private"),
              event("bridge_status",stage="live_api_settings",state="live_api_ready"),event("bridge_status",stage="session_restart",state="session_restart_pending")]
        result=summarize(rows); self.assertEqual(sum(x["count"] for x in result["groups"]),5)
        unit={**result,"unit":"rad-trader.service","available":True}
        safe=validate_unit(unit,"rad-trader.service")
        self.assertNotIn("private",json.dumps(safe))
        self.assertEqual({(x["event"],x["code"],x["outcome"]) for x in safe["groups"]},
            {("native_login_state","login_ready",None),("native_restart_state","session_restart_ready",None),
             ("native_restart_state","verified",None),("native_restart_state","unverified",None),("resident_reauth",None,"required")})
        unit["groups"][0]["code"]="private"
        with self.assertRaises(ValueError):validate_unit(unit,"rad-trader.service")

    def test_systemd_lifecycle_accepts_only_fixed_pid_unit_and_ids(self):
        entry={"_PID":"1","UNIT":"rad-gateway-app.service","MESSAGE_ID":"5eb03494b6584870a536b337290809b3","MESSAGE":"private process details"}
        self.assertEqual(journal_category(entry),("unit_lifecycle",None,"restart_scheduled",None))
        for invalid in ({"_PID":"123"},{"UNIT":"unknown.service"},{"MESSAGE_ID":"private"}):
            self.assertIsNone(journal_category({**entry,**invalid}))
        result=summarize([json.dumps(entry)]);unit={**result,"unit":"rad-gateway-app.service","available":True}
        self.assertNotIn("private",json.dumps(validate_unit(unit,"rad-gateway-app.service")))
        unit["groups"][0]["code"]="private"
        with self.assertRaises(ValueError):validate_unit(unit,"rad-gateway-app.service")

    def test_status_only_when_appropriate(self):
        self.assertIsNone(journal_category({"MESSAGE":'RAD_EVENT {"event":"http_response","status":200}'}))
        self.assertIsNone(journal_category({"MESSAGE":"normal forecast","PRIORITY":"6"}))
        self.assertEqual(journal_category({"MESSAGE":'{"component":"wealth","level":"ERROR","kind":"diagnostic_write_failed","secret":"secret"}'}),("wealth_journal",None,"diagnostic_write_failed",None))

if __name__=="__main__":
    unittest.main()
