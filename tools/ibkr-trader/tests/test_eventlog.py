import contextlib
import io
import json
import unittest
from rad.eventlog import event,flush,recent,request_context

class EventLogTests(unittest.TestCase):
    def test_structured_logging_drops_unknown_fields_and_free_text(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            event("sdk_error",code=502,stage="unit_test",password="PRIVATE_SECRET",message="PRIVATE_SECRET",error_type="invalid free text")
            flush()
        row=next(json.loads(line.split("RAD_EVENT ",1)[1]) for line in out.getvalue().splitlines() if '"sdk_error"' in line)
        self.assertEqual(row["code"],502)
        self.assertNotIn("password",row)
        self.assertNotIn("message",row)
        self.assertNotIn("error_type",row)
        self.assertNotIn("PRIVATE_SECRET",str(recent()))

    def test_failed_http_requests_keep_individual_correlation_ids(self):
        with contextlib.redirect_stdout(io.StringIO()):
            for request_id in ("test_error_a","test_error_b"):
                event("http_response",route="unknown_api",status=400,code="invalid_json",request_id=request_id)
        ids={e.get("request_id") for e in recent() if e.get("code")=="invalid_json"}
        self.assertTrue({"test_error_a","test_error_b"}.issubset(ids))

    def test_request_context_scopes_nested_events_and_restores_after_error(self):
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(RuntimeError):
                with request_context('unit_correlation'):
                    event('auth_stage',stage='owner_password',outcome='denied')
                    event('captcha_verify',outcome='rejected',code='timeout-or-duplicate')
                    raise RuntimeError('synthetic')
            event('auth_stage',stage='context_end',outcome='accepted')
        events=recent()
        scoped=[e for e in events if e.get('request_id')=='unit_correlation']
        self.assertEqual([e['event'] for e in scoped],['auth_stage','captcha_verify'])
        self.assertNotIn('request_id',events[-1])

    def test_unavailable_stdout_does_not_break_request(self):
        from unittest.mock import patch
        with patch('builtins.print',side_effect=OSError('sink unavailable')):
            event('auth_stage',stage='test_sink',outcome='accepted')
        self.assertEqual(recent()[-1]['stage'],'test_sink')


    def test_memory_snapshot_records_only_fixed_numeric_fields(self):
        from rad.eventlog import memory_snapshot
        proc={
            "/proc/meminfo":"MemTotal: 1024 kB\nMemAvailable: 64 kB\nSwapFree: 500 kB\nSwapTotal: 1000 kB\nSecret: 99 kB",
            "/proc/self/status":"VmRSS: 128 kB\nVmSwap: 16 kB\nVmData: invalid kB",
        }
        row=memory_snapshot(proc.__getitem__,lambda:256)
        self.assertEqual(row["rss_kib"],128)
        self.assertEqual(row["available_kib"],64)
        self.assertEqual(row["swap_free_kib"],500)
        self.assertEqual(row["peak_rss_kib"],256)
        self.assertEqual(row["process_swap_kib"],16)
        self.assertNotIn("Secret",row)

    def test_portable_logger_does_not_report_unavailable_rss_as_zero(self):
        from unittest.mock import patch
        from rad.eventlog import memory_snapshot
        def missing(path): raise OSError()
        with patch("rad.eventlog.resource", None):
            fields = memory_snapshot(missing)
        self.assertIn("threads", fields)
        self.assertNotIn("peak_rss_kib", fields)

    def test_memory_monitor_survives_unavailable_proc_and_stops(self):
        from unittest.mock import patch
        from rad.eventlog import memory_snapshot,sample_memory,start_memory_monitor
        import threading
        def missing(path):raise OSError()
        self.assertNotIn("rss_kib",memory_snapshot(missing,lambda:42))
        with patch("rad.eventlog.memory_snapshot",return_value={"available_kib":3,"total_kib":100,"rss_kib":16}), contextlib.redirect_stdout(io.StringIO()):
            sample_memory()
        self.assertEqual(recent()[-1]["outcome"],"pressure")
        self.assertEqual(recent()[-1]["rss_kib"],16)
        for fields,outcome in [({"total_kib":100},"partial"),({"total_kib":100,"available_kib":30},"normal")]:
            with patch("rad.eventlog.memory_snapshot",return_value=fields),contextlib.redirect_stdout(io.StringIO()):
                sample_memory()
            self.assertEqual(recent()[-1]["outcome"],outcome)
        with patch("rad.eventlog.memory_snapshot",side_effect=RuntimeError("private")),contextlib.redirect_stdout(io.StringIO()):
            sample_memory()
        self.assertEqual(recent()[-1]["outcome"],"failed")
        stop=threading.Event()
        with patch("rad.eventlog.sample_memory",side_effect=stop.set) as sample:
            thread=start_memory_monitor(interval=60,stop=stop)
            thread.join(1)
            self.assertFalse(thread.is_alive())
            sample.assert_called_once()
