import gzip
import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

with patch.dict(os.environ, {"AT_API_KEY":"synthetic-not-a-real-key"}):
    spec=importlib.util.spec_from_file_location("ferry_proxy",Path(__file__).resolve().parents[1]/"deploy"/"proxy.py")
    proxy=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(proxy)

class ProxyDiagnosticsTests(unittest.TestCase):
    def test_retention_redaction_cap_and_compression(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"2026-12-10.jsonl").write_text("expired")
            (root/"2026-12-11.jsonl").write_text("kept")
            (root/"unrelated.txt").write_text("preserved")
            d=proxy.Diagnostics(root,now=lambda:datetime(2026,12,25,tzinfo=timezone.utc))
            d.DAY_CAP=260
            output=io.StringIO()
            with redirect_stdout(output):
                d.record("feed_failed",feed="tripupdates",reason="http_error",status=503)
                d.record("feed_failed",feed="private-key",reason="sensitive URL")
                for _ in range(3):d.record("feed_failed",feed="tripupdates")
            self.assertFalse((root/"2026-12-10.jsonl").exists())
            self.assertEqual(gzip.decompress((root/"2026-12-11.jsonl.gz").read_bytes()),b"kept")
            self.assertEqual((root/"unrelated.txt").read_text(),"preserved")
            log=(root/"2026-12-25.jsonl").read_text()
            self.assertLessEqual(len(log.encode()),260)
            self.assertNotIn("private-key",log)
            self.assertNotIn("sensitive URL",log)
            self.assertEqual(output.getvalue().count("log_cap_reached"),1)

    def test_failures_and_recovery(self):
        from unittest.mock import Mock
        diag=Mock()
        valid=Mock(); valid.__enter__=Mock(return_value=valid); valid.__exit__=Mock(return_value=False)
        valid.read.return_value=b'{"entity":[],"header":{}}'
        cases=[
            (HTTPError("https://private.invalid",502, "private detail",None,None),"http_error"),
            (URLError(TimeoutError("private detail")),"timeout"),
            (URLError("private detail"),"network_error"),
        ]
        with patch.object(proxy,"DIAG",diag):
            proxy.FAILED.clear()
            for error,reason in cases:
                proxy.CACHE.clear()
                with patch.object(proxy.urllib.request,"urlopen",side_effect=error):
                    self.assertIsNone(proxy.get_feed("tripupdates",30))
                self.assertEqual(diag.record.call_args.kwargs["reason"],reason)
            proxy.CACHE.clear()
            with patch.object(proxy.urllib.request,"urlopen",return_value=valid):
                self.assertEqual(proxy.get_feed("tripupdates",30),{"entity":[],"header":{}})
            diag.record.assert_called_with("feed_recovered",feed="tripupdates")
            self.assertNotIn("private detail",str(diag.record.call_args_list))
        proxy.CACHE.clear()
        proxy.FAILED.clear()

    def test_unavailable_sink_is_nonfatal_and_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"not-a-directory"; path.write_text("untouched")
            d=proxy.Diagnostics(path)
            output=io.StringIO()
            with redirect_stdout(output):
                d.record("heartbeat")
                d.record("heartbeat")
            self.assertEqual(output.getvalue().count("log_sink_failed"),1)
            self.assertEqual(path.read_text(),"untouched")

if __name__=="__main__":
    unittest.main()
