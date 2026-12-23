"""Submission timestamp evidence is read-only and remains separate from reconciliation."""
import unittest
from datetime import datetime,timezone
from rad.tws import broker_submission_time
from rad.manual_monitor import display_submission_times


class ManualOrderTimeTests(unittest.TestCase):
    def test_broker_time_only_when_timezone_verified(self):
        expected=datetime(2026,12,23,1,2,3,tzinfo=timezone.utc).timestamp()
        for value in ("20261223-01:02:03","20261223 01:02:03 UTC","2026-12-23T01:02:03Z","2026-12-23T14:02:03+13:00"):
            self.assertEqual(broker_submission_time(value),expected)
        for value in (None,"",123,"20261223 01:02:03","2026-12-23T01:02:03","20261323-01:02:03"):
            self.assertIsNone(broker_submission_time(value))

    def test_only_original_matched_journal_request_can_supply_time(self):
        ref="rad-manual-"+"a"*32
        row={"id":"7","ref":ref,"perm_id":"8","conid":"100","currency":"USD","side":"BUY","quantity":"1","observed":True}
        original={**row,"order_id":"7","time":4321}
        cancel_only={k:v for k,v in original.items() if k not in {"conid","currency","quantity","side"}}
        unknown={"submitted_at":None,"submitted_time_source":None}
        def check(record,rows):
            return list(display_submission_times({"key":record},rows))
        self.assertEqual(check(original,[row]),[{"submitted_at":4321,"submitted_time_source":"rad_request"}])
        self.assertEqual(check(original,[{**row,"submitted_at":4567}]),[{"submitted_at":4567,"submitted_time_source":"broker"}])
        self.assertEqual(check(original,[{**row,"perm_id":"9"}]),[unknown])
        self.assertEqual(check(original,[row,row]),[unknown,unknown])
        self.assertEqual(check(cancel_only,[row]),[unknown])
        self.assertEqual(check(original,[{**row,"observed":False}]),[unknown])
        self.assertEqual(check({**original,"time":float("nan")},[row]),[unknown])
        self.assertEqual(check(original,[{**row,"ref":"external"}]),[unknown])
