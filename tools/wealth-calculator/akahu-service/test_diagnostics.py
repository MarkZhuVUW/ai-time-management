import gzip
import io
import json
import tempfile
import unittest
import sqlite3
import threading
from http.server import ThreadingHTTPServer
from urllib.request import urlopen
from contextlib import redirect_stderr
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError, URLError
from expense_service import Akahu, Diagnostics, FeedError, diagnostic_kind, LOG_DAYS, NZ, handler_for, review_diagnostics

class DiagnosticsTests(unittest.TestCase):
    def test_rotation_expiry_and_private_exception(self):
        self.assertEqual(LOG_DAYS,15)
        with tempfile.TemporaryDirectory() as folder:
            now=[datetime(2026,12,25,10,tzinfo=timezone.utc)]
            log=Diagnostics(folder,now=lambda:now[0])
            marker="private account token 123"
            log.record("expenses",503,FeedError(marker,"upstream_timeout"),"a"*16,"GET")
            old=log.root/"events-2026-12-25.jsonl"
            value=json.loads(old.read_text())
            self.assertEqual(value["kind"],"upstream_timeout")
            self.assertEqual(value["request_id"],"a"*16)
            self.assertEqual(value["operation"],"expenses")
            self.assertNotIn(marker,old.read_text())
            now[0]+=timedelta(days=1)
            log.heartbeat()
            self.assertFalse(old.exists())
            zipped=old.with_suffix(".jsonl.gz")
            with gzip.open(zipped,"rt") as f:
                self.assertEqual(json.load(f),value)
            untouched=log.root/"plan-v1.sqlite3"
            untouched.write_text("not a log")
            now[0]+=timedelta(days=LOG_DAYS-2)
            log.heartbeat()
            self.assertTrue(zipped.exists(),"within retention")
            now[0]+=timedelta(days=1)
            log.heartbeat()
            self.assertFalse(zipped.exists(),"expired log")
            self.assertTrue(untouched.exists(),"must not remove business state")
            summary=review_diagnostics(folder,now[0].date())
            self.assertNotIn(marker,json.dumps(summary))
            self.assertEqual(summary["unavailable"],0)
            self.assertEqual(summary["invalid"],0)
            self.assertTrue(summary["days"])
            self.assertFalse(any(g["kind"]=="upstream_timeout" for g in summary["groups"]))


    def test_existing_90_day_archives_pruned_to_15_on_service_start(self):
        with tempfile.TemporaryDirectory() as folder:
            today=datetime(2026,12,25,10,tzinfo=timezone.utc)
            log=Diagnostics(folder,now=lambda:today)
            log.root.mkdir(mode=0o700)
            old=log.root/"events-2026-12-10.jsonl.gz"
            keep=log.root/"events-2026-12-11.jsonl.gz"
            for path in (old,keep):
                with gzip.open(path,"wt") as archive:
                    archive.write('{"level":"WARN","operation":"request","status":400}\n')
            business=log.root/"plan-v1.sqlite3"
            business.write_bytes(b"preserved")
            log.heartbeat()
            self.assertFalse(old.exists())
            self.assertTrue(keep.exists())
            self.assertEqual(business.read_bytes(),b"preserved")
            self.assertEqual(review_diagnostics(folder,today.date())["days"],["2026-12-11","2026-12-25"])

    def test_log_sink_failure_does_not_raise_or_leak(self):
        with tempfile.TemporaryDirectory() as folder, redirect_stderr(io.StringIO()) as err:
            log=Diagnostics(folder,daily_bytes=1)
            log.record("plan",503,ValueError("private password"))
            log.record("plan",503,ValueError("private account"))
            self.assertEqual(err.getvalue().count("daily_log_capacity_reached"),1)
            log.heartbeat()
            self.assertIn('"count": 2',err.getvalue())
            self.assertNotIn("private",err.getvalue())
        with tempfile.TemporaryDirectory() as folder, redirect_stderr(io.StringIO()) as err:
            (Path(folder)/"diagnostics").write_text("not a directory")
            log=Diagnostics(folder)
            log.record("plan",503,ValueError("private account"))
            log.record("plan",503,ValueError("private account"))
            self.assertEqual(err.getvalue().count("diagnostic_write_failed"),1)
            self.assertNotIn("private",err.getvalue())

    def test_actual_http_failures_produce_only_safe_diagnostics(self):
        with tempfile.TemporaryDirectory() as folder:
            reports,plan=Mock(),Mock()
            reports.year.side_effect=FeedError("private upstream token","upstream_timeout")
            plan.read.side_effect=sqlite3.OperationalError("private value")
            log=Diagnostics(folder)
            server=ThreadingHTTPServer(("127.0.0.1",0),handler_for(reports,folder,"https://private.example",plan,log))
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            try:
                for endpoint in ("/api/plan",f"/api/expenses?year={datetime.now(NZ).year}"):
                    with self.assertRaises(HTTPError) as result:
                        urlopen(f"http://127.0.0.1:{server.server_port}"+endpoint,timeout=3)
                    self.assertEqual(result.exception.code,503)
                    result.exception.close()
                reports.year.side_effect=RuntimeError("unhandled private upstream")
                with self.assertRaises(HTTPError) as unexpected:
                    urlopen(f"http://127.0.0.1:{server.server_port}/api/expenses?year={datetime.now(NZ).year}",timeout=3)
                self.assertEqual(unexpected.exception.code,500)
                unexpected.exception.close()
                path=next(log.root.glob("*.jsonl"))
                raw=path.read_text()
                events=[json.loads(line) for line in raw.splitlines()]
                self.assertEqual([(e["operation"],e["status"],e["kind"]) for e in events],
                                 [("plan",503,"sqlite_error"),("expenses",503,"upstream_timeout"),("expenses",500,"unexpected")])
                self.assertEqual(len({e["request_id"] for e in events}),3)
                self.assertNotIn("private",raw)
                self.assertNotIn("/api/",raw)
                summary=review_diagnostics(folder)
                self.assertEqual(sum(e["count"] for e in summary["groups"]),3)
                self.assertTrue(any(e["kind"]=="sqlite_error" for e in summary["groups"]))
                self.assertNotIn("request_id",json.dumps(summary))

            finally:
                server.shutdown();server.server_close();thread.join(timeout=2)

    def test_safe_upstream_error_categories(self):
        for upstream,kind in ((HTTPError("https://private/path",401,"private",{},None),"upstream_auth"),
                              (HTTPError("https://private/path",503,"private",{},None),"upstream_http"),
                              (URLError(TimeoutError("private")),"upstream_timeout"),
                              (OSError("private"),"upstream_io"),
                              (ValueError("private"),"upstream_parse")):
            with self.subTest(kind=kind):
                opener=Mock()
                opener.open.side_effect=upstream
                client=Akahu("synthetic-app","synthetic-user",opener=opener)
                with self.assertRaises(FeedError) as captured:
                    client.get("synthetic")
                self.assertEqual(diagnostic_kind(captured.exception),kind)
                self.assertNotIn("private",str(captured.exception))

if __name__=="__main__":
    unittest.main()
