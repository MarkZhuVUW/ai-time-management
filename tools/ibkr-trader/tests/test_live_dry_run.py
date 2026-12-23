import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from rad.live_dry_run import LiveDryRun, CASES
from rad.risk import Rejected

class LiveDryRunTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"receipt.json"
        self.probe=LiveDryRun("a"*40,self.path,lambda:1000)
        self.broker=Mock(paper=False)
        self.broker.history_identity.return_value="U123"
        self.broker.recent_trade_history.return_value={"status":"ready","rows":[]}
        self.broker.manual_contract.return_value={"conid":"101","currency":"USD","symbol":"SGOV"}
        self.broker.manual_whatif.return_value={"commission":"1","maximum":"1","currency":"USD"}
        self.broker.manual_snapshot.return_value={"authenticated":True,"timestamp":"1000","cash":{
            "USD":{"balance":"250","settled":"250","settled_source":"broker_settled","fx_nzd":"1.6"}},
            "positions":{"101":"5"},"orders":[],"open_orders":[],"nav_nzd":"1000","gross_nzd":"500"}
        self.data={"authenticated":True,"nav_nzd":"1000","cash":{"USD":{}},
                   "holdings":[{"conid":101,"symbol":"SGOV","currency":"USD","quantity":"5","market_price":"20"}]}

    def receipt(self):return json.loads(self.path.read_text())

    def test_read_only_release_probe_once_and_does_not_create_order(self):
        for _ in CASES:self.probe.run(self.broker,self.data)
        self.assertEqual(self.receipt()["outcome"],"verified")
        self.assertEqual(self.receipt()["code"],"all_cases_verified")
        self.assertEqual(self.broker.manual_whatif.call_count,len(CASES))
        rows=self.receipt()["cases"]
        self.assertEqual(len(rows),len(CASES))
        self.assertEqual({r["session"] for r in rows},{"REGULAR","EXTENDED","ALL_DAY"})
        self.assertTrue(any(r["allowed"] for r in rows))
        self.assertTrue(any(r["would_use_leverage"] and not r["allowed"] for r in rows))
        for args,_ in self.broker.manual_whatif.call_args_list:
            self.assertEqual(args[0]["symbol"],"SGOV")
            self.assertIn(args[0]["side"],{"BUY","SELL"})
            self.assertEqual(args[0]["type"],"LMT")
            self.assertLessEqual(args[0]["quantity"],5)
        self.broker.manual_submit.assert_not_called()
        self.broker.manual_cancel.assert_not_called()
        self.probe.run(self.broker,self.data)
        LiveDryRun("a"*40,self.path,lambda:1000).run(self.broker,self.data)
        self.assertEqual(self.broker.manual_whatif.call_count,len(CASES))
        self.assertEqual(set(self.receipt()),{"revision","stage","outcome","code","case_count","cases"})
        self.assertEqual(self.path.stat().st_mode&0o777,0o600)

    def test_paper_or_unverified_never_attempts(self):
        self.broker.paper=True
        self.probe.run(self.broker,self.data)
        self.broker.paper=False
        self.broker.history_identity.return_value="DU123"
        self.probe.run(self.broker,self.data)
        self.broker.history_identity.return_value=None
        self.probe.run(self.broker,self.data)
        self.assertFalse(self.path.exists())
        self.broker.manual_whatif.assert_not_called()

    def test_identity_change_fail_closed_before_preview(self):
        self.broker.history_identity.side_effect=["U123","U123","U999"]
        self.probe.run(self.broker,self.data)
        self.assertEqual(self.receipt()["outcome"],"blocked")
        self.broker.manual_whatif.assert_not_called()

    def test_unverified_cash_is_not_passed_even_after_real_fee(self):
        self.broker.manual_snapshot.return_value["cash"]["USD"]["settled_source"]="unverified"
        for _ in CASES:self.probe.run(self.broker,self.data)
        self.assertEqual(self.receipt()["code"],"some_cases_unverified")
        self.assertEqual(self.receipt()["cases"][0]["code"],"native_settlement_unverified")
        self.broker.manual_submit.assert_not_called()

    def test_explicit_read_only_gateway_rejection_is_not_a_pass(self):
        exc=Rejected("Read-only API");exc.code="gateway_api_read_only"
        self.broker.manual_whatif.side_effect=exc
        self.probe.run(self.broker,self.data)
        self.assertEqual(self.receipt()["stage"],"whatif")
        self.assertEqual(self.receipt()["code"],"gateway_api_read_only")
        self.probe.run(self.broker,self.data)
        self.broker.manual_whatif.assert_called_once()
        self.broker.manual_submit.assert_not_called()

    def test_explicit_grant_can_resume_blocked_matrix_without_real_orders(self):
        from rad.live_api_approval import CONFIRMATION
        marker=self.path.with_name("approval.json")
        self.probe.approval=marker
        exc=Rejected("Read-only API");exc.code="gateway_api_read_only"
        self.broker.manual_whatif.side_effect=exc
        self.probe.run(self.broker,self.data)
        self.assertTrue(self.probe.finished)
        self.broker.manual_whatif.side_effect=None
        self.broker.configure_live_manual_api.return_value=True
        self.broker.manual_api_state.return_value="enabled"
        marker.write_text(json.dumps({"revision":"a"*40,"account":"U123","expires":1100,
                                      "confirmation":CONFIRMATION}));marker.chmod(0o600)
        self.probe.run(self.broker,self.data)
        self.broker.configure_live_manual_api.assert_called_once_with(CONFIRMATION)
        self.assertFalse(marker.exists())
        self.assertEqual(len(self.receipt()["cases"]),1)
        self.broker.manual_submit.assert_not_called()
        self.broker.manual_cancel.assert_not_called()
        self.probe.run(self.broker,self.data)
        self.broker.configure_live_manual_api.assert_called_once()
    def test_rejected_history_cannot_pass(self):
        self.broker.recent_trade_history.return_value={"status":"partial","rows":[]}
        self.probe.run(self.broker,self.data)
        self.assertEqual(self.receipt()["stage"],"history")
        self.broker.manual_whatif.assert_not_called()
