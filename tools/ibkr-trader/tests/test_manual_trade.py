import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from types import SimpleNamespace
from rad.manual_trade import ManualTrade, ManualJournal, normalize, assess
from rad.risk import Rejected


def raw(**changes):
    return {"symbol":"TEST","side":"BUY","quantity":"10","type":"LMT","price":"20",
            "session":"ALL_DAY","tif":"DAY",**changes}


class ManualTradeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.now=1000
        self.info={"symbol":"TEST","currency":"USD","conid":"101","primary":"NASDAQ"}
        self.fee={"commission":"1","maximum":"2","currency":"USD","margin_impact":"40"}
        self.snapshot={"authenticated":True,"timestamp":"1000","cash":{"USD":{"settled":"500","balance":"500","fx_nzd":"1.6"}},
                       "positions":{"101":"10"},"orders":[],"open_orders":[],"nav_nzd":"1000","gross_nzd":"500","cash_account":False}
        self.broker=Mock(paper=True)
        self.broker.manual_contract.return_value=self.info
        self.broker.manual_whatif.return_value=self.fee
        self.broker.manual_snapshot.return_value=self.snapshot
        self.broker.manual_quote.return_value={"bid":"20","ask":"20","timestamp":"1000"}
        self.broker.manual_submit.return_value={"order_id":"123","status":"Submitted"}
        self.journal=ManualJournal(Path(self.tmp.name)/"manual.json")
        self.service=ManualTrade(self.broker,self.journal,lambda:self.now)

    def test_preview_real_fee_leverage_and_explicit_submit_once(self):
        p=self.service.preview(raw())
        self.assertTrue(p["allowed"]);self.assertFalse(p["would_use_leverage"])
        self.assertEqual(p["estimated_fee"],"1");self.assertEqual(p["notional"],"200.00")
        self.broker.manual_submit.assert_not_called()
        # Wrong mode cannot submit even to the simulated broker; new preview required.
        with self.assertRaises(Rejected):self.service.submit(p["token"],"SUBMIT LIVE ORDER")
        p=self.service.preview(raw())
        a=self.service.submit(p["token"],"SUBMIT PAPER ORDER")
        self.assertEqual(a["state"],"accepted")
        self.assertEqual(self.service.submit(p["token"],"SUBMIT PAPER ORDER"),a)
        self.broker.manual_submit.assert_called_once()
        self.assertFalse(self.service.preview(raw())["allowed"])  # broker has not confirmed order in list yet

    def margin_evidence(self):
        rows={"initial_margin":{"current":"100","change":"100","after":"200"},
              "maintenance_margin":{"current":"80","change":"80","after":"160"},
              "equity_with_loan":{"current":"1000","change":"-2","after":"998"}}
        self.snapshot.update(margin_account=True,cash_account=False)
        self.fee["margin"]={"currency":"NZD",**rows,"outside_rth":{k:dict(v) for k,v in rows.items()}}

    def test_verified_margin_projects_native_currency_loan_and_requires_exact_confirmation(self):
        self.margin_evidence()
        self.snapshot["cash"]["USD"].update(balance="100",settled="0",settled_source="unverified",
                                          balance_source="broker_native_balance")
        self.snapshot["cash"]["NZD"]={"balance":"1000","settled":"1000","fx_nzd":"1"}
        p=self.service.preview(raw())
        self.assertTrue(p["allowed"]);self.assertTrue(p["would_use_leverage"])
        self.assertEqual(p["financing"],"margin");self.assertEqual(p["margin_evidence"],"verified");self.assertEqual(p["margin_credit"],"approved")
        self.assertEqual(p["borrowing"]["currencies"],[{"currency":"USD","current_loan":"0.00","pending_loan":"0.00",
                                                        "after_loan":"103.00","additional_loan":"103.00"}])
        self.assertEqual(p["borrowing"]["after_nzd"],"164.80")
        self.assertEqual(p["margin"]["available_funds"]["after"],"798")
        self.assertEqual(p["margin"]["excess_liquidity"]["after"],"835.200")
        self.assertEqual(p["margin"]["maintenance_cushion_basis"],"conservative_nav_or_equity")
        self.assertIsNone(p["cash_available"]);self.assertEqual(p["settled_cash_source"],"unverified")
        self.broker.manual_submit.assert_not_called()
        with self.assertRaises(Rejected):self.service.submit(p["token"],"SUBMIT LIVE ORDER")
        p=self.service.preview(raw());self.service.submit(p["token"],"SUBMIT PAPER ORDER")
        self.broker.manual_submit.assert_called_once()

    def test_margin_loan_multi_currency_and_pending_order_commitments(self):
        self.margin_evidence()
        self.snapshot["cash"]["USD"].update(balance="-10",settled="-10")
        self.snapshot["cash"]["NZD"]={"balance":"1","settled":"1","fx_nzd":"1"}
        self.fee["currency"]="NZD"
        self.snapshot["open_orders"]=[{"side":"BUY","type":"LMT","quantity":"5","filled":"0","filled_verified":True,
                                      "currency":"USD","price":"20","conid":"123"}]
        p=self.service.preview(raw())
        self.assertTrue(p["allowed"])
        loans={r["currency"]:r for r in p["borrowing"]["currencies"]}
        self.assertEqual(loans["USD"]["current_loan"],"10.00")
        self.assertEqual(loans["USD"]["pending_loan"],"112.00")
        self.assertEqual(loans["USD"]["after_loan"],"312.00")
        self.assertEqual(loans["USD"]["additional_loan"],"200.00")
        self.assertEqual(loans["NZD"]["pending_loan"],"1.60")
        self.assertEqual(loans["NZD"]["after_loan"],"5.80")
        self.assertEqual(p["borrowing"]["after_nzd"],"505.00")
        self.assertEqual(p["borrowing"]["additional_nzd"],"324.20")
        # No netting against another currency and no actual broker dispatch.
        self.broker.manual_submit.assert_not_called()

    def test_margin_advisory_or_confirmed_blocker(self):
        self.margin_evidence()
        self.snapshot["cash"]["USD"].update(balance="100",settled="100")
        for reason in ("unknown_account","cash_account","missing_matrix","unknown_margin_currency","missing_outside","negative_cushion","inconsistent","warning","rejected"):
            with self.subTest(reason=reason):
                self.margin_evidence();self.fee.pop("warning",None);self.fee.pop("rejected",None)
                if reason=="unknown_account":self.snapshot["margin_account"]=False
                elif reason=="cash_account":self.snapshot["cash_account"]=True
                elif reason=="missing_matrix":del self.fee["margin"]
                elif reason=="unknown_margin_currency":self.fee["margin"]["currency"]="AUD"
                elif reason=="missing_outside":self.fee["margin"]["outside_rth"]=None
                elif reason=="negative_cushion":self.fee["margin"]["initial_margin"]={"current":"100","change":"1000","after":"1100"}
                elif reason=="inconsistent":self.fee["margin"]["initial_margin"]["after"]="1"
                else:self.fee[reason]=True
                p=self.service.preview(raw())
                allowed=reason not in {"cash_account","negative_cushion","warning","rejected"}
                self.assertEqual(p["allowed"],allowed);self.assertEqual(bool(p["token"]),allowed)
                self.assertEqual(p["margin_credit"],"insufficient" if reason=="negative_cushion" else "unverified")
                if reason=="negative_cushion":self.assertIsNotNone(p["margin"])
        self.broker.manual_submit.assert_not_called()

    def test_live_unknown_capability_is_advisory_with_verified_native_balances(self):
        self.snapshot.update(paper=False,margin_account=False,cash_account=False)
        self.broker.paper=False
        self.snapshot["cash"]["USD"].update(balance="100",settled="100")
        for missing in (False,True):
            if missing:self.snapshot["cash"]["USD"].update(settled_source="unverified",balance_source="broker_native_balance")
            result=self.service.preview(raw())
            self.assertTrue(result["allowed"]);self.assertTrue(result["token"])
            self.assertEqual(result["account_capability"],"unknown");self.assertEqual(result["margin_credit"],"unverified")
            self.assertEqual(result["borrowing_evidence"],"verified")
        self.broker.manual_submit.assert_not_called()

    def test_advisory_margin_permits_only_explicit_mock_submission(self):
        self.margin_evidence();self.snapshot["cash"]["USD"].update(balance="100",settled="100")
        del self.fee["margin"]
        p=self.service.preview(raw())
        self.assertTrue(p["allowed"]);self.assertTrue(p["would_use_leverage"])
        self.assertEqual(p["margin_credit"],"unverified")
        self.broker.manual_submit.assert_not_called()
        self.assertEqual(self.service.submit(p["token"],"SUBMIT PAPER ORDER")["state"],"accepted")
        self.broker.manual_submit.assert_called_once()

    def test_margin_worse_borrowing_on_recheck_requires_new_preview(self):
        self.margin_evidence();self.snapshot["cash"]["USD"].update(balance="100",settled="100")
        p=self.service.preview(raw());self.assertTrue(p["allowed"])
        self.snapshot["cash"]["USD"].update(balance="90",settled="90")
        with self.assertRaises(Rejected):self.service.submit(p["token"],"SUBMIT PAPER ORDER")
        self.broker.manual_submit.assert_not_called()

    def test_margin_market_requires_real_time_price_and_no_short(self):
        self.margin_evidence();self.snapshot["cash"]["USD"].update(balance="100",settled="100")
        market=raw(type="MKT",price=None,session="REGULAR")
        self.assertTrue(self.service.preview(market)["allowed"])
        self.broker.manual_quote.return_value["quote_source"]="delayed"
        self.assertFalse(self.service.preview(market)["allowed"])
        self.assertFalse(self.service.preview(raw(side="SELL",quantity="11"))["allowed"])
        self.snapshot["open_orders"]=[{"side":"SELL","quantity":"5","filled":"0","type":"LMT","currency":"USD","conid":"101"}]
        self.assertFalse(self.service.preview(raw(side="SELL",quantity="6"))["allowed"])
        self.broker.manual_submit.assert_not_called()

    def test_native_debt_shown_when_unrelated_currency_fx_missing(self):
        self.margin_evidence();self.snapshot["cash"]["USD"].update(balance="100",settled="100")
        self.snapshot["cash"]["AUD"]={"balance":"-50","settled":"-50","fx_nzd":None}
        p=self.service.preview(raw())
        self.assertTrue(p["allowed"]);self.assertIsNone(p["borrowing"]["after_nzd"])
        self.assertEqual(next(r for r in p["borrowing"]["currencies"] if r["currency"]=="AUD")["after_loan"],"50.00")

    def test_acknowledgement_persists_host_order_id_privately(self):
        self.broker.manual_submit.return_value={"order_id":"123","status":"Submitted","perm_id":"456"}
        preview=self.service.preview(raw())
        result=self.service.submit(preview["token"],"SUBMIT PAPER ORDER")
        self.assertEqual(result,{"state":"accepted","order_id":"123","status":"Submitted"})
        saved=ManualJournal(self.journal.path).data["requests"][preview["token"]]
        self.assertEqual(saved["perm_id"],"456")
        self.assertNotIn("perm_id",result)
        self.assertEqual(self.service.submit(preview["token"],"SUBMIT PAPER ORDER"),result)
        self.broker.manual_submit.assert_called_once()

    def test_inconsistent_leverage_result_never_issues_submit_token(self):
        # Even an internally inconsistent risk adapter cannot grant a token
        # for a leveraged or unknown order.
        for flag in (True,None):
            with patch("rad.manual_trade.assess",return_value={"allowed":True,"would_use_leverage":flag,"blockers":[]}):
                p=self.service.preview(raw())
                self.assertFalse(p["allowed"])
                self.assertIsNone(p["token"])
        self.broker.manual_submit.assert_not_called()

    def test_cash_and_gross_leverage_are_independent(self):
        self.snapshot["cash_account"]=True
        self.snapshot["cash"]["USD"].update(settled="100",balance="100")
        p=self.service.preview(raw())
        self.assertFalse(p["allowed"]);self.assertTrue(p["would_use_leverage"]);self.assertIsNone(p["token"])
        self.snapshot["cash"]["USD"].update(settled="1000",balance="1000")
        self.snapshot["gross_nzd"]="900"
        p=self.service.preview(raw())
        self.assertFalse(p["allowed"]);self.assertTrue(p["would_use_leverage"])
        self.broker.manual_submit.assert_not_called()

    def test_upper_bound_is_labeled_and_conservative_cash_and_leverage_stay_in_force(self):
        self.snapshot["cash_account"]=True
        self.fee.update(commission="5",maximum="5",fee_source="broker_upper_bound")
        p=self.service.preview(raw())
        self.assertTrue(p["allowed"])
        self.assertEqual(p["fee_source"],"broker_upper_bound")
        self.assertEqual(p["estimated_fee"],"5")
        self.assertGreaterEqual(float(p["fee_reserve"]),5.0)
        self.snapshot["cash"]["USD"].update(settled="204",balance="204")
        p=self.service.preview(raw())
        self.assertFalse(p["allowed"])
        self.assertTrue(p["would_use_leverage"])
        self.assertIsNone(p["token"])
        self.fee["maximum"]="4"
        with self.assertRaises(Rejected):self.service.preview(raw())
        self.fee["maximum"]=None
        with self.assertRaises(Rejected):self.service.preview(raw())
        self.broker.manual_submit.assert_not_called()

    def test_pending_buy_reservation_and_short_sell_blocked(self):
        self.snapshot["cash_account"]=True
        self.snapshot["open_orders"]=[{"side":"BUY","quantity":"19","filled":"0","type":"LMT","currency":"USD","price":"20","conid":"123"}]
        self.assertFalse(self.service.preview(raw())["allowed"])
        self.snapshot["open_orders"]=[{"side":"SELL","quantity":"4","filled":"1","type":"LMT","currency":"USD","price":"20","conid":"101"}]
        self.assertFalse(self.service.preview(raw(side="SELL",quantity="8"))["allowed"])
        self.assertTrue(self.service.preview(raw(side="SELL",quantity="7"))["allowed"])
        self.assertFalse(self.service.preview(raw(side="SELL",quantity="11"))["allowed"])

    def test_market_buy_requires_cash_account_and_live_quote_extended_limit(self):
        market=raw(type="MKT",price=None,session="REGULAR")
        self.assertTrue(self.service.preview(market)["allowed"])
        self.snapshot["cash_account"]=True
        self.assertTrue(self.service.preview(market)["allowed"])
        with self.assertRaises(Rejected):self.service.preview({**market,"session":"EXTENDED"})
        with self.assertRaises(Rejected):self.service.preview(raw(tif="GTC"))
        self.broker.manual_quote.return_value["timestamp"]="900"
        with self.assertRaises(Rejected):self.service.preview(market)

    def test_delayed_market_quote_is_indicative_and_never_relaxes_leverage(self):
        self.broker.manual_quote.return_value={"bid":"20","ask":"20","timestamp":"1000","quote_source":"delayed"}
        market=raw(type="MKT",price=None,session="REGULAR")
        p=self.service.preview(market)
        self.assertEqual(p["price_source"],"delayed")
        self.assertFalse(p["allowed"])
        sell=self.service.preview({**market,"side":"SELL"})
        self.assertEqual(sell["price_source"],"delayed")
        self.assertTrue(sell["allowed"])
        self.broker.manual_submit.assert_not_called()

    def test_changed_cash_mode_expiry_and_fee_are_rechecked(self):
        p=self.service.preview(raw())
        self.snapshot["cash"]["USD"].update(settled="1",balance="1")
        with self.assertRaises(Rejected):self.service.submit(p["token"],"SUBMIT PAPER ORDER")
        self.snapshot["cash"]["USD"].update(settled="500",balance="500")
        p=self.service.preview(raw())
        self.fee["maximum"]="6"
        with self.assertRaises(Rejected):self.service.submit(p["token"],"SUBMIT PAPER ORDER")
        self.fee["maximum"]="2";p=self.service.preview(raw())
        self.now+=31
        with self.assertRaises(Rejected):self.service.submit(p["token"],"SUBMIT PAPER ORDER")
        self.broker.manual_submit.assert_not_called()

    def test_unknown_submission_persists_fence_and_never_replays(self):
        p=self.service.preview(raw());self.broker.manual_submit.side_effect=OSError()
        with self.assertRaises(Rejected):self.service.submit(p["token"],"SUBMIT PAPER ORDER")
        restarted=ManualTrade(self.broker,ManualJournal(self.journal.path),lambda:self.now)
        self.assertFalse(restarted.preview(raw())["allowed"])
        self.assertEqual(restarted.submit(p["token"],"SUBMIT PAPER ORDER")["state"],"unknown")
        self.broker.manual_submit.assert_called_once()

    def test_invalid_session_price_and_duration_are_not_coerced(self):
        for invalid in ({},{"symbol":"TEST","side":"BUY"},raw(session="UNKNOWN"),
                        raw(tif="UNKNOWN"),raw(type="MKT",session="REGULAR",price="1"),
                        raw(type="MKT",session="ALL_DAY",price=None),raw(quantity="1000001")):
            with self.subTest(invalid=invalid),self.assertRaises(Rejected):normalize(invalid)

    def test_missing_settlement_currency_is_blocked_with_actual_fees(self):
        self.snapshot["cash"]={"NZD":{"settled":"500","balance":"500","fx_nzd":"1"}}
        p=self.service.preview(raw())
        self.assertFalse(p["allowed"]);self.assertTrue(p["would_use_leverage"])
        self.assertEqual(p["estimated_fee"],"1");self.assertIsNone(p["projected_leverage"])
        self.assertIsNone(p["cash_available"])

    def test_unverified_explicit_settlement_is_not_zero_or_confirmed_leverage(self):
        self.snapshot["cash"]["USD"].update(settled="0",settled_source="unverified")
        for side in ("BUY","SELL"):
            p=self.service.preview(raw(side=side))
            self.assertFalse(p["allowed"])
            self.assertEqual(p["leverage_evidence"],"unverified")
            self.assertIsNone(p["cash_available"])
            self.assertIsNone(p["token"])

    def test_preview_rejects_unverified_account_currency_fees_and_quote(self):
        self.snapshot["authenticated"]=False
        with self.assertRaises(Rejected):self.service.preview(raw())
        self.snapshot["authenticated"]=True
        self.fee["currency"]=""
        with self.assertRaises(Rejected):self.service.preview(raw())
        self.fee["currency"]="USD";self.fee["commission"]="-1"
        with self.assertRaises(Rejected):self.service.preview(raw())
        self.fee["commission"]="1";self.fee["maximum"]=None
        self.assertEqual(self.service.preview(raw())["estimated_fee"],"1")
        self.broker.manual_quote.return_value.update(bid="30",ask="20")
        with self.assertRaises(Rejected):self.service.preview(raw(type="MKT",price=None,session="REGULAR"))

    def test_pending_order_missing_attributes_and_other_currency_debt(self):
        self.snapshot["cash_account"]=True
        base={"side":"BUY","quantity":"5","filled":"0","currency":"USD","conid":"101","type":"LMT","price":"20"}
        for change in ({"type":"MKT"},{"currency":"AUD"},{"price":None},{"side":"UNKNOWN"}):
            self.snapshot["open_orders"]=[{**base,**change}]
            self.assertFalse(self.service.preview(raw())["allowed"])
        self.snapshot["open_orders"]=[{**base,"side":"SELL","conid":""}]
        self.assertFalse(self.service.preview(raw(side="SELL"))["allowed"])
        self.snapshot["open_orders"]=[{**base,"filled":"5"}]
        self.assertTrue(self.service.preview(raw())["allowed"])
        self.snapshot["cash"]["AUD"]={"settled":"-1","balance":"-1","fx_nzd":"1"}
        self.assertTrue(self.service.preview(raw())["would_use_leverage"])
        self.snapshot["cash"]["AUD"].update(settled="1",balance="1")
        self.snapshot["open_orders"]=[{**base,"currency":"AUD"}]
        self.assertFalse(self.service.preview(raw())["allowed"])

    def test_broker_warning_and_reject_block_submit_and_gross_balance_checks(self):
        self.snapshot["cash_account"]=True
        self.fee["warning"]=True
        self.assertFalse(self.service.preview(raw())["allowed"])
        self.fee["warning"]=False;self.fee["rejected"]=True
        self.assertFalse(self.service.preview(raw())["allowed"])
        self.fee["rejected"]=False
        self.snapshot["gross_nzd"]="-1"
        with self.assertRaises(Rejected):self.service.preview(raw())
        self.snapshot["gross_nzd"]="0";self.snapshot["nav_nzd"]="1"
        with self.assertRaises(Rejected):self.service.preview(raw())
        self.snapshot["nav_nzd"]="1000"
        self.snapshot["cash"]["USD"].update(settled="1",balance="1")
        self.assertFalse(self.service.preview(raw(side="SELL",price="0.01",quantity="1"))["allowed"])
        self.assertTrue(self.service.preview(raw(side="SELL",price="20",quantity="1"))["allowed"])

    def test_reconcile_reference_and_cancel_only_matching_manual_order(self):
        p=self.service.preview(raw());result=self.service.submit(p["token"],"SUBMIT PAPER ORDER")
        with self.assertRaises(Rejected):self.service.cancel("123","CANCEL LIVE ORDER")
        with self.assertRaises(Rejected):self.service.cancel("abc","CANCEL PAPER ORDER")
        with self.assertRaises(Rejected):self.service.cancel("123","CANCEL PAPER ORDER")
        ref=self.broker.manual_submit.call_args.args[2]
        row={"id":"123","status":"Submitted","ref":ref,"active":True,"side":"BUY","filled":"0",
             "quantity":"10","currency":"USD","type":"LMT","price":"20","conid":"101"}
        self.snapshot["orders"]=[row];self.snapshot["open_orders"]=[row]
        self.assertTrue(self.service.preview(raw(quantity="1"))["allowed"])
        self.assertTrue(self.journal.data["requests"][p["token"]]["reconciled"])
        self.broker.manual_cancel.return_value={"status":"Cancel requested"}
        self.assertEqual(self.service.cancel("123","CANCEL PAPER ORDER"),{"status":"Cancel requested"})
        self.broker.manual_cancel.assert_called_once_with("123",ref)

    def test_journal_private_state_and_invalid_token_returns_no_dispatch(self):
        with self.assertRaises(Rejected):self.service.submit("bad","SUBMIT PAPER ORDER")
        p=self.service.preview(raw())
        self.broker.paper=False
        with self.assertRaises(Rejected):self.service.submit(p["token"],"SUBMIT LIVE ORDER")
        invalid=Path(self.tmp.name)/"bad.json";invalid.write_text('{"requests":[]}');invalid.chmod(0o600)
        with self.assertRaises(Rejected):ManualJournal(invalid)
        invalid.chmod(0o644)
        with self.assertRaises(Rejected):ManualJournal(invalid)

    def test_market_price_change_and_preview_timeout_fence(self):
        self.snapshot["cash_account"]=True
        m=raw(type="MKT",price=None,session="REGULAR",quantity="1")
        p=self.service.preview(m)
        self.broker.manual_quote.return_value["ask"]="21"
        with self.assertRaises(Rejected):self.service.submit(p["token"],"SUBMIT PAPER ORDER")
        m={**m,"side":"SELL"};p=self.service.preview(m)
        self.broker.manual_quote.return_value["bid"]="19"
        with self.assertRaises(Rejected):self.service.submit(p["token"],"SUBMIT PAPER ORDER")
        p=self.service.preview(raw(quantity="1"))
        def clock_jump(*args):
            self.now=1035
            self.snapshot["timestamp"]="1035"
            return self.fee
        self.broker.manual_whatif.side_effect=clock_jump
        with self.assertRaises(Rejected):self.service.submit(p["token"],"SUBMIT PAPER ORDER")
        self.broker.manual_submit.assert_not_called()

    def test_invalid_fields_and_stale_data_fail_closed(self):
        for change in ({"quantity":True},{"quantity":"1.1"},{"price":"0"},{"symbol":"?"},{"side":"SHORT"}):
            with self.subTest(change=change),self.assertRaises(Rejected):normalize(raw(**change))
        self.snapshot["timestamp"]="900"
        with self.assertRaises(Rejected):self.service.preview(raw())
        self.broker.manual_submit.assert_not_called()

    def test_base_currency_commission_keeps_separate_cash_and_leverage(self):
        self.snapshot["cash_account"]=True
        self.fee["currency"]="NZD"
        self.snapshot["cash"]["NZD"]={"settled":"100","balance":"100","fx_nzd":"1"}
        p=self.service.preview(raw())
        self.assertTrue(p["allowed"])
        self.assertEqual(p["fee_currency"],"NZD")
        self.assertEqual(p["estimated_fee"],"1")
        self.assertEqual(p["cash_after_estimate"],"300")
        self.assertEqual(p["fee_reserve"],"4.20")
        self.assertEqual(p["projected_leverage"],"0.8235")
        self.snapshot["cash"]["NZD"].update(settled="1",balance="1")
        p=self.service.preview(raw())
        self.assertFalse(p["allowed"]);self.assertTrue(p["would_use_leverage"])
        self.assertIn("Insufficient NZD settled cash for commission",p["blockers"])
        self.assertFalse(self.service.preview(raw(side="SELL"))["allowed"])
        del self.snapshot["cash"]["NZD"]
        p=self.service.preview(raw())
        self.assertFalse(p["allowed"]);self.assertEqual(p["estimated_fee"],"1")
        self.assertIsNone(p["fee_reserve"])

    def test_preview_currency_change_requires_new_confirmation(self):
        p=self.service.preview(raw())
        self.snapshot["cash"]["NZD"]={"settled":"100","balance":"100","fx_nzd":"1"}
        self.fee["currency"]="NZD"
        with self.assertRaises(Rejected):self.service.submit(p["token"],"SUBMIT PAPER ORDER")
        self.broker.manual_submit.assert_not_called()


    def _existing_edit(self):
        self.broker.manual_submit.return_value={"order_id":"123","status":"Submitted","perm_id":"456"}
        issued=self.service.preview(raw())
        self.service.submit(issued["token"],"SUBMIT PAPER ORDER")
        row={"id":"123","ref":"rad-manual-"+issued["token"],"perm_id":"456","conid":"101","symbol":"TEST",
             "currency":"USD","side":"BUY","type":"LMT","session":"ALL_DAY","tif":"DAY","status":"Submitted",
             "quantity":"10","price":"20","filled":"0","filled_verified":True,"modifiable":True,"observed":True,"active":True}
        self.snapshot["orders"]=[row];self.snapshot["open_orders"]=[row]
        self.broker.manual_orders_snapshot.return_value=self.snapshot
        return issued["token"],row

    def test_replacement_requires_verified_original_cancelled_zero_fill(self):
        key,row=self._existing_edit()
        first=self.service.monitor()["orders"][0]
        self.assertTrue(first["editable"]);self.assertTrue(first["replaceable"])
        self.assertNotIn("replacement_status",first)
        self.broker.manual_cancel.return_value={"status":"Cancel requested"}
        self.service.cancel("123","CANCEL PAPER ORDER")
        pending=self.service.monitor()["orders"][0]
        self.assertFalse(pending["replaceable"]);self.assertNotIn("replacement_status",pending)
        row.update(active=False,status="Cancelled");self.snapshot["open_orders"]=[]
        confirmed=self.service.monitor()["orders"][0]
        self.assertEqual((confirmed["replacement_for"],confirmed["replacement_status"]),("123","ready"))
        # This same receipt cannot seed a draft when the current broker row
        # has lost its verified fill count, conflicts, or is duplicated.
        row["filled_verified"]=False
        self.assertEqual(self.service.monitor()["orders"][0]["replacement_status"],"closed")
        row["filled_verified"]=True;row["filled"]="1"
        self.assertEqual(self.service.monitor()["orders"][0]["replacement_status"],"closed")
        row["filled"]="0";row["perm_id"]="789"
        self.assertNotIn("replacement_status",self.service.monitor()["orders"][0])
        row["perm_id"]="456";self.snapshot["orders"]=[row,dict(row)]
        for item in self.service.monitor()["orders"]:self.assertNotIn("replacement_status",item)
        self.broker.manual_cancel.assert_called_once();self.broker.manual_submit.assert_called_once()
        self.broker.manual_amend.assert_not_called()

    def test_unfilled_market_edit_requires_verified_unfilled_order(self):
        _,row=self._existing_edit()
        row.update(type="MKT",price="",session="REGULAR")
        projected=self.service.monitor()["orders"][0]
        self.assertTrue(projected["replaceable"]);self.assertTrue(projected["editable"])
        row["filled"]="1"
        self.assertFalse(self.service.monitor()["orders"][0]["editable"])
        self.assertFalse(self.service.monitor()["orders"][0]["replaceable"])
        self.broker.manual_cancel.assert_not_called()

    def edit_ticket(self,**changes):
        return {"order_id":"123","quantity":"10","price":"20","type":"LMT","session":"REGULAR","tif":"GTC",**changes}

    def test_duration_unknown_survives_restart_and_requires_every_field(self):
        key,row=self._existing_edit()
        row["session"]="REGULAR"
        p=self.service.preview_amend(self.edit_ticket())
        self.assertEqual(p["original"]["tif"],"DAY")
        self.broker.manual_amend.side_effect=TimeoutError()
        with self.assertRaisesRegex(Rejected,"unknown"):
            self.service.amend(p["token"],"AMEND PAPER ORDER")
        restarted=ManualTrade(self.broker,ManualJournal(self.journal.path),lambda:self.now)
        for mismatch in ({"tif":"DAY"},{"price":"21"},{"session":"EXTENDED"},{"quantity":"9"},
                         {"type":"MKT","price":None},{"terms_observed":False},{"perm_id":"457"}):
            self.snapshot["orders"]=[dict(row,tif="GTC")|mismatch]
            self.assertEqual(restarted.monitor()["monitor"]["unresolved"],1)
            self.assertTrue(restarted.journal.data["requests"][key]["amend_pending"])
            self.assertFalse(restarted.preview(raw())["allowed"])
            with self.assertRaises(Rejected):restarted.cancel("123","CANCEL PAPER ORDER")
        row["tif"]="GTC"
        self.snapshot["orders"]=[row]
        self.assertEqual(restarted.monitor()["monitor"]["unresolved"],0)
        self.assertFalse(restarted.journal.data["requests"][key]["amend_pending"])
        self.assertEqual(self.broker.manual_amend.call_count,1)
        self.broker.manual_cancel.assert_not_called()

    def test_verified_refusal_needs_fresh_zero_fill_then_separate_confirmation(self):
        key,row=self._existing_edit();row["session"]="REGULAR"
        self.broker.manual_amend.return_value={"order_id":"123","amend_rejected":True}
        def decline():
            token=self.service.preview_amend(self.edit_ticket())["token"]
            result=self.service.amend(token,"AMEND PAPER ORDER")
            with self.assertRaises(Rejected):self.service.amend(token,"AMEND PAPER ORDER")
            return result["replacement_token"]
        permit=decline()
        with self.assertRaises(Rejected):self.service.cancel("123","CANCEL LIVE ORDER",permit)
        row["filled"]="1"
        with self.assertRaises(Rejected):self.service.cancel("123","CANCEL PAPER ORDER",permit)
        row["filled"]="0"
        with self.assertRaises(Rejected):self.service.cancel("123","CANCEL PAPER ORDER",permit)
        self.broker.manual_cancel.assert_not_called()
        permit=decline()
        self.service.cancel("123","CANCEL PAPER ORDER",permit)
        self.broker.manual_cancel.assert_called_once()
        self.broker.manual_submit.assert_called_once()

    def test_refusal_with_changed_identity_or_fill_never_unlocks_replacement(self):
        key,row=self._existing_edit();row["session"]="REGULAR"
        token=self.service.preview_amend(self.edit_ticket())["token"]
        def reject(*args):
            row["filled"]="1"
            return {"order_id":"123","amend_rejected":True}
        self.broker.manual_amend.side_effect=reject
        with self.assertRaisesRegex(Rejected,"unknown"):self.service.amend(token,"AMEND PAPER ORDER")
        self.assertTrue(self.journal.data["requests"][key]["amend_pending"])
        self.assertFalse(self.service.replacements)
        self.broker.manual_cancel.assert_not_called()

    def test_type_edits_require_quote_and_reject_races_without_dispatch(self):
        _,row=self._existing_edit();row["session"]="REGULAR"
        ticket=self.edit_ticket(type="MKT",price=None)
        for invalid in ({"session":"EXTENDED"},{"session":"ALL_DAY"},{"price":"20"},{"tif":"IOC"},{"side":"SELL"}):
            with self.assertRaises(Rejected):self.service.preview_amend(ticket|invalid)
        pending=self.service.preview_amend(ticket)
        self.broker.manual_quote.return_value["ask"]="21"
        with self.assertRaises(Rejected):self.service.amend(pending["token"],"AMEND PAPER ORDER")
        self.broker.manual_quote.return_value["ask"]="20"
        for change in ({"filled":"1"},{"filled_verified":False},{"perm_id":"457"},{"modifiable":False},
                       {"type":"MKT","price":None},{"tif":"GTC"},{"status":"PendingCancel"}):
            p=self.service.preview_amend(ticket)
            self.snapshot["open_orders"]=[row|change]
            with self.assertRaises(Rejected):self.service.amend(p["token"],"AMEND PAPER ORDER")
            self.snapshot["open_orders"]=[row]
        self.broker.manual_amend.assert_not_called()
        self.broker.manual_cancel.assert_not_called()
        self.broker.manual_submit.assert_called_once()

    def test_double_confirmation_dispatches_once_and_market_has_no_price(self):
        import concurrent.futures
        key,row=self._existing_edit();row["session"]="REGULAR"
        token=self.service.preview_amend(self.edit_ticket(type="MKT",price=None))["token"]
        self.broker.manual_amend.return_value={"order_id":"123","status":"Edit acknowledged"}
        def confirm():
            try:return self.service.amend(token,"AMEND PAPER ORDER")["status"]
            except Rejected:return "blocked"
        with concurrent.futures.ThreadPoolExecutor(2) as executor:
            self.assertCountEqual(list(executor.map(lambda _:confirm(),range(2))),["blocked","Edit acknowledged"])
        self.assertEqual(self.service.monitor()["monitor"]["unresolved"],1)
        row.update(type="MKT",price="",tif="GTC")
        self.assertEqual(self.service.monitor()["monitor"]["unresolved"],0)
        self.assertIsNone(self.journal.data["requests"][key]["terms"]["price"])
        self.broker.manual_amend.assert_called_once()
        self.broker.manual_cancel.assert_not_called()

    def test_margin_amend_excludes_original_then_blocks_worsened_loan(self):
        key,row=self._existing_edit()
        self.margin_evidence();self.snapshot["cash"]["USD"].update(balance="100",settled="100")
        p=self.service.preview_amend({"order_id":"123","quantity":"15","price":"20"})
        self.assertTrue(p["allowed"])
        self.assertEqual(p["borrowing"]["currencies"][0]["pending_loan"],"0.00")
        self.assertEqual(p["borrowing"]["currencies"][0]["after_loan"],"204.00")
        self.snapshot["cash"]["USD"].update(balance="90",settled="90")
        with self.assertRaises(Rejected):self.service.amend(p["token"],"AMEND PAPER ORDER")
        self.broker.manual_amend.assert_not_called()

    def test_amend_excludes_only_original_pending_reservation_and_cannot_replay(self):
        key,row=self._existing_edit()
        p=self.service.preview_amend({"order_id":"123","quantity":"15","price":"20"})
        self.assertTrue(p["allowed"])
        self.assertTrue(p["amend"])
        self.broker.manual_amend.assert_not_called()
        self.broker.manual_amend.return_value={"order_id":"123","status":"Edit acknowledged"}
        self.service.amend(p["token"],"AMEND PAPER ORDER")
        self.broker.manual_amend.assert_called_once()
        self.broker.manual_submit.assert_called_once()
        self.assertTrue(self.journal.data["requests"][key]["amend_pending"])
        self.assertEqual(self.service.monitor()["monitor"]["unresolved"],1)
        with self.assertRaises(Rejected):self.service.amend(p["token"],"AMEND PAPER ORDER")
        row["quantity"]="15"
        self.service.monitor()
        self.assertFalse(self.journal.data["requests"][key]["amend_pending"])
        self.assertEqual(self.journal.data["requests"][key]["quantity"],"15")

    def test_amend_refuses_partially_filled_foreign_or_changed_order_and_new_submit_endpoint(self):
        key,row=self._existing_edit()
        for field,val in (("filled","1"),("modifiable",False),("observed",False),("perm_id",None)):
            prior=row[field];row[field]=val
            with self.assertRaises(Rejected):self.service.preview_amend({"order_id":"123","quantity":"1","price":"19"})
            row[field]=prior
        p=self.service.preview_amend({"order_id":"123","quantity":"1","price":"19"})
        with self.assertRaises(Rejected):self.service.submit(p["token"],"SUBMIT PAPER ORDER")
        p=self.service.preview_amend({"order_id":"123","quantity":"1","price":"19"})
        row["price"]="21"
        with self.assertRaises(Rejected):self.service.amend(p["token"],"AMEND PAPER ORDER")
        self.broker.manual_amend.assert_not_called()
        self.broker.manual_submit.assert_called_once()

if __name__ == "__main__":
    unittest.main()
