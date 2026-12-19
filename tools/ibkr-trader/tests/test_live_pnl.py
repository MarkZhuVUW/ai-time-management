import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo
from rad.history_import import atomic_json
from rad.live_pnl import LivePnlStore,rows_for_day
from rad.risk import Rejected

def stamp(day,hour=17):
    return datetime(2026,12,day,hour,tzinfo=ZoneInfo("America/New_York")).timestamp()

class LivePnlTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now=stamp(18)
        self.root=Path(self.tmp.name)/"private"
        self.store=LivePnlStore(self.root,atomic_json,lambda:self.now)

    def snapshot(self,amount="12",day="2026-12-18"):
        return {"authenticated":True,"holdings":[{"conid":"1","symbol":"TEST","daily_pnl_nzd":amount,
            "daily_pnl_date":day,"daily_pnl_timestamp":self.now}]}

    def test_persists_across_close_restart_and_is_replaced_by_statement(self):
        self.store.record("U123",self.snapshot())
        path=self.store.path("U123")
        self.assertEqual(path.stat().st_mode&0o777,0o600)
        self.assertEqual(self.root.stat().st_mode&0o777,0o700)
        self.store.record("U123",self.snapshot("15"))
        self.assertEqual(self.store.pending("U123",[])[0]["rows"][0]["amount"],"12")
        self.now+=31
        self.store.record("U123",self.snapshot("15"))
        self.now=stamp(19)
        restarted=LivePnlStore(self.root,atomic_json,lambda:self.now)
        result=restarted.pending("U123",[])
        self.assertEqual(result[0]["rows"][0]["amount"],"15")
        self.assertEqual(restarted.pending("U456",[]),[])
        # Empty section isn't evidence of settled P&L.
        self.assertEqual(restarted.pending("U123",[{"date":"2026-12-18","rows":[]}]),result)
        self.assertEqual(restarted.pending("U123",[{"start":"2026-12-17","date":"2026-12-19","rows":[{"symbol":"TEST"}]}]),[])
        self.assertFalse(path.exists())

    def test_rejects_stale_unverified_wrong_date_and_invalid_rows(self):
        snap=self.snapshot();snap["authenticated"]=False
        self.store.record("U123",snap)
        self.assertFalse(self.root.exists())
        with self.assertRaises(Rejected):self.store.record("../bad",self.snapshot())
        base=self.snapshot()["holdings"][0]
        rows,at=rows_for_day([base,base,{**base,"daily_pnl_timestamp":self.now-61},
            {**base,"daily_pnl_timestamp":self.now+1},{**base,"daily_pnl_date":"2026-12-17"},
            {**base,"conid":"0"},{**base,"conid":"2","symbol":""},
            {**base,"conid":"3","daily_pnl_nzd":"NaN"},{"daily_pnl_date":"2026-12-18"}],
            "2026-12-18",self.now)
        self.assertEqual(rows,[{"conid":"1","symbol":"TEST","amount":"12"}])
        self.assertEqual(at,self.now)
        self.store.record("U123",self.snapshot(day="2026-12-17"))
        self.assertEqual(self.store.pending("U123",[]),[])
        self.now+=31
        snap=self.snapshot();snap["holdings"].append({**base,"conid":"5","daily_pnl_nzd":None})
        self.store.record("U123",snap)
        self.assertEqual(self.store.pending("U123",[])[0]["missing"],1)

    def test_expiration_and_invalid_cache_fail_closed(self):
        self.store.record("U123",self.snapshot())
        path=self.store.path("U123")
        self.now+=31*86400
        self.assertEqual(self.store.pending("U123",[]),[])
        self.assertFalse(path.exists())
        self.now=stamp(18)
        atomic_json(path,{"invalid":True})
        self.assertEqual(self.store.pending("U123",[]),[])
        atomic_json(path,[{"date":"2026-12-18","as_of":self.now,"missing":0,
                          "rows":[{"conid":"bad","symbol":"TEST","amount":"1"}]}])
        self.assertEqual(self.store.pending("U123",[]),[])
        path.chmod(0o644)
        self.assertEqual(self.store.pending("U123",[]),[])
        path.unlink()
        path.symlink_to(self.root/"missing")
        self.now+=31
        with self.assertRaises(Rejected):self.store.record("U123",self.snapshot())
        path.unlink()

    def test_prune_failure_does_not_restore_settled_rows(self):
        self.store.record("U123",self.snapshot())
        with patch.object(Path,"unlink",side_effect=OSError()):
            self.assertEqual(self.store.pending("U123",[{"date":"2026-12-18","rows":[1]}]),[])
