"""Application integration boundary: account-scoped read APIs only."""
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock
from rad.history_import import PrivateHistory
from rad.risk import Rejected
from rad.server import App
from test_trade_history import ACCOUNT,report,trade

LIVE="U8765432"

class TradeScope(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store=PrivateHistory(temp.name)
        # Distinct synthetic brokerage scopes, no private account records.
        self.store.archive(ACCOUNT,report("20260101","20260101",
            trade("a","20260101",2,10,-1,"BUY",ibExecID="private-sim-id")).decode())
        row=trade("a","20260101",2,20,-1,"BUY",accountId=LIVE,symbol="LIVE_MOCK")
        self.store.archive(LIVE,report("20260101","20260101",row,account=LIVE).decode())
        self.broker=NS(history_identity=Mock(return_value=ACCOUNT),
            recent_trade_history=Mock(return_value={"status":"ready","rows":[
                {"date":"2026-01-01","execution_fingerprint":"old"},
                {"date":"2026-01-02","execution_fingerprint":"new","symbol":"SDK_MOCK"}]}))
        self.app=object.__new__(App)
        self.app.engine=NS(broker=self.broker)
        self.app.history_store=self.store
        self.app.history_path=None
        self.app.flex_sync=None
        self.app.benchmark_cache=None

    def test_paper_live_and_logged_out_archive_scope(self):
        paper=self.app.history()
        self.assertTrue(paper["paper"])
        self.assertEqual([row["symbol"] for row in paper["trade_history"]["rows"]],["MOCK"])
        self.assertNotIn("execution_fingerprint",paper["trade_history"]["rows"][0])
        self.assertNotIn("private-sim-id",str(paper))
        self.broker.history_identity.return_value=LIVE
        live=self.app.history()
        self.assertFalse(live["paper"])
        self.assertEqual([row["symbol"] for row in live["trade_history"]["rows"]],["LIVE_MOCK"])
        self.broker.history_identity.return_value=None
        guest=self.app.history()
        self.assertNotIn("trade_history",guest)
        self.assertIsNone(guest["mode"])

    def test_archive_read_error_leaves_performance_history_available(self):
        self.store.trades.read=Mock(side_effect=OSError("private error"))
        result=self.app.history()
        self.assertEqual(result["trade_history"]["status"],"partial")
        self.assertEqual(result["trade_history"]["rows"],[])
        self.assertIn("portfolio",result)
        self.assertNotIn("private error",str(result))

    def test_identity_switch_during_archive_read_fails_closed(self):
        self.broker.history_identity.side_effect=[ACCOUNT,LIVE]
        with self.assertRaises(Rejected):self.app.history()

    def test_recent_cutoff_and_scope_switch_guard(self):
        result=self.app.recent_trade_history()
        self.assertTrue(result["paper"])
        self.assertEqual(result["archive_cutoff"],"2026-01-01")
        self.assertEqual(result["rows"],[{"date":"2026-01-02","symbol":"SDK_MOCK"}])
        self.broker.history_identity.side_effect=[ACCOUNT,LIVE]
        with self.assertRaises(Rejected):self.app.recent_trade_history()

    def test_recent_requires_authenticated_broker_and_supports_no_archive(self):
        self.broker.history_identity.return_value=None
        with self.assertRaises(Rejected):self.app.recent_trade_history()
        self.broker.recent_trade_history.assert_not_called()
        self.broker.history_identity.return_value=ACCOUNT
        self.app.history_store=None
        result=self.app.recent_trade_history()
        self.assertIsNone(result["archive_cutoff"])
        self.assertEqual(len(result["rows"]),2)
        self.broker.recent_trade_history=None
        with self.assertRaises(Rejected):self.app.recent_trade_history()
