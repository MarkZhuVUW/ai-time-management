"""Official SDK request-shape tests, entirely synthetic."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from rad.tws import Session, TWSReader, failure, settled_currency_cash, manual_currency_cash, settlement_from_account_stream
from rad.tenant import BoundBroker
from rad.risk import Rejected
from rad.manual_trade import normalize
from test_tws_strategy import make_reader, contract
from test_manual_trade import raw


class ManualBrokerTests(unittest.TestCase):
    def test_whatif_callback_does_not_create_pending_broker_order(self):
        reader,session,client=make_reader(manual_enabled=True)
        info=reader.manual_contract("TEST")
        ticket=normalize(raw())
        calls=[]
        def place(oid,c,o):
            calls.append((oid,c,o))
            self.assertTrue(o.whatIf)
            self.assertTrue(o.includeOvernight)
            self.assertTrue(o.outsideRth)
            state=SimpleNamespace(commissionAndFees=1.1,maxCommissionAndFees=2.0,
                                  commissionAndFeesCurrency="USD",initMarginChange="15",marginCurrency="NZD",
                                  rejectReason="",warningText="")
            session.openOrder(oid,c,o,state)
            session.orderStatus(oid,"Submitted",0,10,0,1,0,0,73,"",0)
        with patch.object(client,"placeOrder",side_effect=place):
            result=reader.manual_whatif(ticket,info)
        self.assertEqual(result["commission"],"1.1")
        self.assertEqual(result["maximum"],"2.0")
        oid,c,o=calls[0]
        self.assertNotIn(oid,session.order_state)
        self.assertNotIn(oid,session.manual_previews)
        self.assertEqual(c.conId,100)
        self.assertEqual(o.orderType,"LMT")
        self.assertEqual(o.lmtPrice,20.0)
        self.assertFalse(reader.execution_enabled("PAPER")) # does not enable quant strategy writes
        with self.assertRaises(Rejected):reader.submit_strategy_order({})

    def test_whatif_verified_margin_fields_and_unset_sentinel(self):
        from ibapi.order_state import OrderState
        reader,session,client=make_reader("U123",manual_enabled=True)
        info=reader.manual_contract("TEST")
        state=OrderState();state.marginCurrency="NZD"
        state.commissionAndFees=1.0;state.commissionAndFeesCurrency="USD"
        for prefix,values in (("initMargin",("100","40","140")),("maintMargin",("80","30","110")),
                              ("equityWithLoan",("1000","-1","999"))):
            for kind,value in zip(("Before","Change","After"),values):
                setattr(state,prefix+kind,value);setattr(state,prefix+kind+"OutsideRTH",float(value))
        def place(oid,c,o):session.openOrder(oid,c,o,state)
        with patch.object(client,"placeOrder",side_effect=place):
            result=reader.manual_whatif(normalize(raw()),info)
            self.assertEqual(result["margin"]["currency"],"NZD")
            self.assertEqual(result["margin"]["initial_margin"]["after"],"140")
            self.assertEqual(result["margin"]["outside_rth"]["maintenance_margin"]["after"],"110.0")
            state.initMarginAfterOutsideRTH=1.7976931348623157e308
            self.assertIsNone(reader.manual_whatif(normalize(raw()),info)["margin"]["outside_rth"])
            state.marginCurrency=""
            self.assertIsNone(reader.manual_whatif(normalize(raw()),info)["margin"])
        self.assertFalse(client.placed);self.assertFalse(client.cancelled)

    def test_whatif_hard_guard_blocks_nonpreview_ticket_before_broker_call(self):
        reader,session,client=make_reader(manual_enabled=True)
        info=reader.manual_contract("TEST")
        with patch.object(reader,"_manual_ticket",return_value=(object(),SimpleNamespace(whatIf=False))),self.assertRaises(Rejected):
            reader.manual_whatif(normalize(raw()),info)
        self.assertEqual(client.placed,[])

    def test_whatif_waits_for_priced_callback_not_preliminary_state(self):
        reader,session,client=make_reader(manual_enabled=True)
        info=reader.manual_contract("TEST")
        def place(oid,c,o):
            session.openOrder(oid,c,o,SimpleNamespace(commissionAndFees=0,commissionAndFeesCurrency=""))
            self.assertFalse(session.manual_previews[oid]["event"].is_set())
            session.openOrder(oid,c,o,SimpleNamespace(commissionAndFees=1,commissionAndFeesCurrency="NZD"))
        with patch.object(client,"placeOrder",side_effect=place):
            result=reader.manual_whatif(normalize(raw()),info)
        self.assertEqual(result["currency"],"NZD")
        self.assertEqual(result["commission"],"1")

    def test_whatif_accepts_explicit_upper_bound_only_with_verified_currency(self):
        from ibapi.order_state import OrderState
        reader,session,client=make_reader("U123",manual_enabled=True)
        info=reader.manual_contract("TEST")
        state=OrderState()
        state.minCommissionAndFees=1.0
        state.maxCommissionAndFees=2.5
        state.commissionAndFeesCurrency="NZD"
        def place(oid,c,o):
            self.assertIs(o.whatIf,True)
            session.openOrder(oid,c,o,state)
        with patch.object(client,"placeOrder",side_effect=place):
            result=reader.manual_whatif(normalize(raw()),info)
        self.assertEqual(result["commission"],"2.5")
        self.assertEqual(result["maximum"],"2.5")
        self.assertEqual(result["currency"],"NZD")
        self.assertEqual(result["fee_source"],"broker_upper_bound")
        self.assertFalse(session.order_state)
        self.assertFalse(client.placed)
        self.assertFalse(client.cancelled)

    def test_whatif_protobuf_upper_bound_and_incomplete_trailing_state(self):
        from ibapi.protobuf.OrderState_pb2 import OrderState as OrderStateProto
        from ibapi.decoder_utils import decodeOrderState
        state=decodeOrderState(OrderStateProto(maxCommissionAndFees=2.5,commissionAndFeesCurrency="USD"))
        blank=decodeOrderState(OrderStateProto())
        reader,session,client=make_reader("U123",manual_enabled=True)
        info=reader.manual_contract("TEST")
        def place(oid,c,o):
            self.assertIs(o.whatIf,True)
            session.openOrder(oid,c,o,state)
            session.openOrder(oid,c,o,blank)
        with patch.object(client,"placeOrder",side_effect=place):
            result=reader.manual_whatif(normalize(raw()),info)
        self.assertEqual(result["commission"],"2.5")
        self.assertEqual(result["fee_source"],"broker_upper_bound")
        self.assertFalse(session.order_state)

    def test_whatif_cannot_clear_earlier_warning_or_rejection(self):
        reader,session,client=make_reader("U123",manual_enabled=True)
        info=reader.manual_contract("TEST")
        priced=SimpleNamespace(commissionAndFees=1,commissionAndFeesCurrency="USD")
        def warning_then_price(oid,c,o):
            session.openOrder(oid,c,o,SimpleNamespace(warningText="Broker warning"))
            session.openOrder(oid,c,o,priced)
        with patch.object(client,"placeOrder",side_effect=warning_then_price):
            result=reader.manual_whatif(normalize(raw()),info)
        self.assertTrue(result["warning"])
        def reject_then_price(oid,c,o):
            session.openOrder(oid,c,o,SimpleNamespace(status="Rejected",rejectReason="Price rejected"))
            session.openOrder(oid,c,o,priced)
        with patch.object(client,"placeOrder",side_effect=reject_then_price),self.assertRaises(Rejected) as exc:
            reader.manual_whatif(normalize(raw()),info)
        self.assertEqual(exc.exception.code,"manual_preview_broker_price")
        self.assertFalse(client.placed)
        self.assertFalse(client.cancelled)

    def test_whatif_upper_bound_invalid_and_wrong_currency_never_prices(self):
        from ibapi.order_state import OrderState
        reader,session,client=make_reader("U123",manual_enabled=True)
        info=reader.manual_contract("TEST")
        cases=[
            {"maxCommissionAndFees":2.5,"marginCurrency":"USD"},
            {"maxCommissionAndFees":2.5,"commissionAndFeesCurrency":"USD","minCommissionAndFees":3.0},
            {"maxCommissionAndFees":0,"commissionAndFeesCurrency":"USD"},
            {"maxCommissionAndFees":2.5,"commissionAndFeesCurrency":"USD","commissionAndFees":-1},
            {"maxCommissionAndFees":2.5,"commissionCurrency":"USD"},
        ]
        for fields in cases:
            state=OrderState()
            for k,v in fields.items():setattr(state,k,v)
            def place(oid,c,o):
                self.assertIs(o.whatIf,True)
                session.openOrder(oid,c,o,state)
                self.assertFalse(session.manual_previews[oid]["event"].is_set())
            with patch.object(client,"placeOrder",side_effect=place),patch.object(reader,"_wait_event",side_effect=failure("broker_callback_timeout","missing")),self.assertRaises(Rejected) as exc:
                reader.manual_whatif(normalize(raw()),info)
            self.assertEqual(exc.exception.code,"manual_preview_fee_missing")
        self.assertFalse(client.placed)
        self.assertFalse(client.cancelled)

    def test_whatif_shape_logging_contains_categories_only(self):
        from ibapi.order_state import OrderState
        reader,session,client=make_reader("U123",manual_enabled=True)
        info=reader.manual_contract("TEST")
        state=OrderState()
        state.commissionAndFeesCurrency="SECRET USD"
        state.maxCommissionAndFees=2.5
        state.initMarginChange="1234.56"
        state.warningText="PRIVATE WARNING TEXT"
        def place(oid,c,o):session.openOrder(oid,c,o,state)
        with patch("rad.tws.event") as log,patch.object(client,"placeOrder",side_effect=place),patch.object(reader,"_wait_event",side_effect=failure("broker_callback_timeout","missing")),self.assertRaises(Rejected):
            reader.manual_whatif(normalize(raw()),info)
        shape=[c.kwargs for c in log.call_args_list if c.kwargs.get("stage")=="whatif_fee_shape"]
        self.assertTrue(shape)
        self.assertEqual(shape[0]["outcome"],"point_missing_min_missing_max_present_ccy_invalid")
        self.assertEqual(shape[0]["code"],"margin_present_warning_present_status_other")
        self.assertNotIn("1234.56",str(shape))
        self.assertNotIn("SECRET",str(shape))
        self.assertNotIn("WARNING TEXT",str(shape))

    def test_whatif_broker_price_rejection_is_typed(self):
        reader,session,client=make_reader(manual_enabled=True)
        info=reader.manual_contract("TEST")
        def place(oid,c,o):
            session.openOrder(oid,c,o,SimpleNamespace(status="Rejected",rejectReason="Limit price rejected",
                commissionAndFees=0,commissionAndFeesCurrency=""))
        with patch.object(client,"placeOrder",side_effect=place),self.assertRaises(Rejected) as exc:
            reader.manual_whatif(normalize(raw()),info)
        self.assertEqual(exc.exception.code,"manual_preview_broker_price")

    def test_manual_submit_only_exact_contract_and_explicit_reference(self):
        reader,session,client=make_reader(manual_enabled=True)
        info=reader.manual_contract("TEST")
        order=normalize(raw(session="EXTENDED"))
        ref="rad-manual-"+"1"*32
        with self.assertRaises(Rejected):
            reader.manual_submit(order,info,"bad")
        with self.assertRaises(Rejected):
            reader.manual_submit(order,{**info,"conid":"999"},ref)
        self.assertEqual(client.placed,[])
        result=reader.manual_submit(order,info,ref)
        self.assertEqual(result["status"],"Submitted")
        _,c,o=client.placed[0]
        self.assertFalse(o.whatIf)
        self.assertTrue(o.outsideRth)
        self.assertEqual(o.orderRef,ref)
        self.assertEqual(o.account,"DU123")

    def test_default_off_and_identity_fail_closed(self):
        reader,session,client=make_reader()
        with self.assertRaises(Rejected):reader.manual_contract("TEST")
        with self.assertRaises(Rejected):reader.manual_submit({},{},"bad")
        bound=BoundBroker(reader,SimpleNamespace())
        with self.assertRaises(Rejected):bound.manual_submit({},{},"bad")
        reader.manual_enabled=True
        with self.assertRaises(Rejected):bound.manual_submit({},{},"bad")
        self.assertEqual(client.placed,[])

    def test_whatif_failure_and_wrong_account_do_not_approve(self):
        reader,session,client=make_reader(manual_enabled=True)
        info=reader.manual_contract("TEST")
        order=normalize(raw())
        def wrong(oid,c,o):
            o.account="DU999"
            session.openOrder(oid,c,o,SimpleNamespace(commissionAndFees=1,commissionAndFeesCurrency="USD"))
        with patch.object(client,"placeOrder",side_effect=wrong),self.assertRaises(Rejected):
            reader.manual_whatif(order,info)
        def rejected(oid,c,o):
            session.error(oid,0,321,"Read-only API")
        with patch.object(client,"placeOrder",side_effect=rejected),self.assertRaises(Rejected) as exc:
            reader.manual_whatif(order,info)
        self.assertEqual(exc.exception.code,"gateway_api_read_only")
        self.assertFalse(session.order_state)

    def test_settlement_dated_values_do_not_count_future_cash(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        now=datetime(2026,12,22,15,tzinfo=ZoneInfo("America/New_York")).timestamp()
        ledger={("SettledCashByDate","USD"):"20261222:100;20261224:130"}
        self.assertEqual(str(settled_currency_cash(ledger,"USD",now)),"100")
        ledger[("SettledCash","USD")]="80"
        self.assertEqual(str(settled_currency_cash(ledger,"USD",now)),"80")
        del ledger[("SettledCash","USD")]
        ledger[("SettledCashByDate","USD")]="20261224:130"
        self.assertIsNone(settled_currency_cash(ledger,"USD",now))
        ledger[("SettledCashByDate","USD")]="20261222:-10;20261224:130"
        self.assertEqual(str(settled_currency_cash(ledger,"USD",now)),"-10")
        for malformed in ("bad","20261222:100;20261222:200","20261322:1","20261222:NaN"):
            ledger[("SettledCashByDate","USD")]=malformed
            self.assertIsNone(settled_currency_cash(ledger,"USD",now))

    def test_paper_missing_settlement_uses_only_native_simulated_cash(self):
        now=1797981800
        self.assertEqual(manual_currency_cash({},"NZD","500",now,True),(500,"paper_cash_balance"))
        self.assertEqual(manual_currency_cash({},"NZD","500",now,False),(0,"unverified"))
        self.assertEqual(manual_currency_cash({("SettledCash","NZD"):"0"},"NZD","500",now,True),(0,"broker_settled"))
        self.assertEqual(manual_currency_cash({("SettledCashByDate","NZD"):"malformed"},"NZD","500",now,True),(0,"unverified"))
        self.assertEqual(manual_currency_cash({},"NZD","-10",now,True),(-10,"paper_cash_balance"))

    def test_live_cash_fallback_requires_independent_selected_account_settlement(self):
        reader,session,client=make_reader("U123",manual_enabled=True)
        session.values.pop(("SettledCash","USD"))
        session.values[("GrossPositionValue","NZD")]="200"
        client.account_values=session.values.copy()
        session.positions_downloaded_at=reader.clock()
        def request(req,account,model,ledger):
            self.assertEqual(account,"U123");self.assertTrue(ledger)
            for key,value in (("CashBalance","4000"),("SettledCash","3000"),("ExchangeRate","2")):
                session.accountUpdateMulti(req,account,"",key,value,"USD")
            session.accountUpdateMultiEnd(req)
        client.reqAccountUpdatesMulti=Mock(side_effect=request)
        client.cancelAccountUpdatesMulti=Mock()
        snapshot=reader.manual_snapshot()
        self.assertEqual(snapshot["cash"]["USD"]["settled"],"3000")
        self.assertEqual(snapshot["cash"]["USD"]["balance"],"4000")
        self.assertEqual(snapshot["cash"]["USD"]["settled_source"],"broker_account_currency_ledger")
        client.cancelAccountUpdatesMulti.assert_called_once()
        def wrong(req,account,model,ledger):
            session.accountUpdateMulti(req,"U987","","SettledCash","9000","USD")
        client.reqAccountUpdatesMulti.side_effect=wrong
        snapshot=reader.manual_snapshot()
        self.assertEqual(snapshot["cash"]["USD"]["settled"],"0")
        self.assertEqual(snapshot["cash"]["USD"]["settled_source"],"unverified")
        def missing(req,account,model,ledger):
            session.accountUpdateMulti(req,account,"","CashBalance","9000","USD")
            session.accountUpdateMultiEnd(req)
        client.reqAccountUpdatesMulti.side_effect=missing
        snapshot=reader.manual_snapshot()
        self.assertEqual(snapshot["cash"]["USD"]["settled"],"0")
        self.assertEqual(snapshot["cash"]["USD"]["settled_source"],"unverified")
        self.assertEqual(client.placed,[])

    def test_verified_margin_preserves_native_trade_date_balance_without_settlement(self):
        reader,session,client=make_reader("U123",manual_enabled=True)
        session.values.pop(("SettledCash","USD"))
        session.values[("TradingType-S","")]="MARGIN"
        session.values[("GrossPositionValue","NZD")]="200"
        session.values[("CashBalance","NZD")]="1000"
        client.account_values=session.values.copy()
        session.positions_downloaded_at=reader.clock()
        client.reqAccountUpdatesMulti=Mock()
        data=reader.manual_snapshot()
        self.assertTrue(data["margin_account"])
        self.assertEqual(data["cash"]["USD"]["balance_source"],"broker_native_balance")
        self.assertIsNone(data["cash"]["USD"]["settled"])
        self.assertEqual(data["cash"]["USD"]["settled_source"],"unverified")
        # Already verified native USD and NZD require no settlement-only call.
        client.reqAccountUpdatesMulti.assert_not_called()
        self.assertFalse(client.placed)

    def test_mixed_prefix_dated_settlement_is_native_not_base_aggregate(self):
        now=1797981800
        stream={("SettledCashByDate","USD"):"20261222:100;20261224:130",
                ("SettledCash","USD"):"9000",
                ("$LEDGER-CashBalance","USD"):"150"}
        ledger={("CashBalance","USD"):"150"}
        self.assertEqual(settlement_from_account_stream(stream,ledger,True,"USD",now),100)
        ledger[("SettledCash","USD")]="80"
        self.assertEqual(settlement_from_account_stream(stream,ledger,True,"USD",now),80)
        stream[("SettledCashByDate","USD")]="invalid"
        self.assertIsNone(settlement_from_account_stream(stream,ledger,True,"USD",now))
        stream.pop(("SettledCashByDate","USD"))
        ledger.pop(("SettledCash","USD"))
        self.assertIsNone(settlement_from_account_stream(stream,ledger,True,"USD",now))
        stream[("SettledCashByDate-S","USD")]="20261222:60"
        stream[("SettledCashByDate-C","USD")]="20261222:99999"
        self.assertEqual(settlement_from_account_stream(stream,ledger,True,"USD",now),60)

    def test_live_native_summary_fallback_and_identity(self):
        reader,session,client=make_reader("U123",manual_enabled=True)
        session.values.pop(("SettledCash","USD"))
        session.values[("GrossPositionValue","NZD")]="200"
        client.account_values=session.values.copy()
        session.positions_downloaded_at=reader.clock()
        def incomplete(req,account,model,ledger):
            session.accountUpdateMulti(req,account,"","CashBalance","4000","USD")
            session.accountUpdateMultiEnd(req)
        client.reqAccountUpdatesMulti=Mock(side_effect=incomplete)
        client.cancelAccountUpdatesMulti=Mock()
        def summary(req,group,tags):
            self.assertEqual((group,tags),("All","$LEDGER:ALL"))
            session.accountSummary(req,"U999","SettledCash","999999","USD")
            session.accountSummary(req,"U123","SettledCash","900000","BASE")
            session.accountSummary(req,"U123","$LEDGER-SettledCash","2300","USD")
            session.accountSummaryEnd(req)
        client.reqAccountSummary=Mock(side_effect=summary)
        client.cancelAccountSummary=Mock()
        result=reader.manual_snapshot()["cash"]["USD"]
        self.assertEqual(result["settled"],"2300")
        self.assertEqual(result["settled_source"],"broker_account_currency_ledger")
        client.cancelAccountSummary.assert_called_once()
        def conflict(req,group,tags):
            session.accountSummary(req,"U123","SettledCash","100","USD")
            session.accountSummary(req,"U123","$LEDGER-SettledCash","200","USD")
            session.accountSummaryEnd(req)
        client.reqAccountSummary.side_effect=conflict
        self.assertEqual(reader.manual_snapshot()["cash"]["USD"]["settled_source"],"unverified")
        def only_base(req,group,tags):
            session.accountSummary(req,"U123","SettledCash","9999","BASE")
            session.accountSummary(req,"U999","SettledCash","9999","USD")
            session.accountSummaryEnd(req)
        client.reqAccountSummary.side_effect=only_base
        self.assertEqual(reader.manual_snapshot()["cash"]["USD"]["settled_source"],"unverified")
        self.assertFalse(client.placed)

    def test_account_ready_false_rejects_cash_snapshot(self):
        reader,session,client=make_reader("U123",manual_enabled=True)
        session.values[("accountReady","")]="false"
        session.values[("GrossPositionValue","NZD")]="200"
        client.account_values=session.values.copy()
        session.positions_downloaded_at=reader.clock()
        with self.assertRaises(Rejected) as err:reader.manual_snapshot()
        self.assertEqual(err.exception.code,"account_download_timeout")
        self.assertFalse(client.placed)

    def test_manual_snapshot_requires_complete_gross_and_settlement_data(self):
        reader,session,client=make_reader(manual_enabled=True)
        session.values[("GrossPositionValue","NZD")]="200"
        session.values[("TradingType-S","")]="CASH"
        client.account_values=session.values.copy()
        session.positions_downloaded_at=reader.clock()
        data=reader.manual_snapshot()
        self.assertTrue(data["authenticated"])
        self.assertEqual(data["nav_nzd"],"10000")
        self.assertEqual(data["gross_nzd"],"200")
        self.assertTrue(data["cash_account"])
        self.assertFalse(data["margin_account"])
        self.assertEqual(data["cash"]["USD"]["balance_source"],"broker_native_balance")
        self.assertEqual(len(data["orders"]),2)
        for value,expected in (("MARGIN",True),("PORTFOLIO MARGIN",True),("INDIVIDUAL",True),("UNKNOWN",True),("CASH ACCOUNT",False)):
            session.values[("TradingType-S","")]=value
            client.account_values=session.values.copy()
            data=reader.manual_snapshot()
            self.assertFalse(data["cash_account"])
            self.assertIs(data["margin_account"],expected)

    def test_paper_margin_capability_fallback_is_scoped_to_verified_paper_socket(self):
        for account in ("DU123","DUR456","U123"):
            reader,session,client=make_reader(account,manual_enabled=True)
            session.values[("GrossPositionValue","NZD")]="200"
            session.values[("TradingType-S","")]="UNKNOWN"
            session.positions_downloaded_at=reader.clock()
            client.account_values=session.values.copy()
            data=reader.manual_snapshot()
            expected=account!="U123"
            self.assertEqual(data["margin_account"],expected)
            self.assertEqual(data["margin_capability_source"],"paper_simulator_policy" if expected else "unverified")
            self.assertFalse(client.placed)
        reader,session,client=make_reader("DU123",manual_enabled=True)
        session.values[("GrossPositionValue","NZD")]="200"
        session.positions_downloaded_at=reader.clock()
        for values in ([("", "CASH")],[("", "UNKNOWN"),("NZD","MARGIN")],[("","CASH ONLY")]):
            session.values={key:v for key,v in session.values.items() if key[0]!="TradingType-S"}
            session.values.update({("TradingType-S",ccy):v for ccy,v in values})
            client.account_values=session.values.copy()
            data=reader.manual_snapshot()
            self.assertFalse(data["margin_account"])
            self.assertEqual(data["margin_capability_source"],"unverified")
        # A wrong-port Paper session must not inherit simulator capability.
        session.values.pop(("TradingType-S",""))
        client.account_values=session.values.copy()
        reader.port=reader.live_port
        self.assertFalse(reader.manual_snapshot()["margin_account"])
        # Wrong selected mode is rejected before any new access.
        reader.port=reader.paper_port;reader.login_paper=False
        with self.assertRaises(Rejected):reader.manual_snapshot()
        self.assertFalse(client.placed)

    def test_live_margin_fallback_requires_current_exact_flex_capability_and_no_native_cash_conflict(self):
        reader,session,client=make_reader("U123",manual_enabled=True)
        session.values[("GrossPositionValue","NZD")]="200"
        session.values[("TradingType-S","")]="UNKNOWN"
        session.positions_downloaded_at=reader.clock()
        client.account_values=session.values.copy()
        reader.margin_capability_provider=Mock(return_value="margin")
        data=reader.manual_snapshot()
        self.assertTrue(data["margin_account"])
        self.assertEqual(data["margin_capability_source"],"fresh_flex_account_info")
        reader.margin_capability_provider.assert_called_once_with("U123")
        reader.margin_capability_provider.reset_mock()
        session.values[("TradingType-S","")]="CASH"
        client.account_values=session.values.copy()
        data=reader.manual_snapshot()
        self.assertFalse(data["margin_account"]);self.assertTrue(data["cash_account"])
        reader.margin_capability_provider.assert_not_called()
        session.values[("TradingType-S","")]="UNKNOWN"
        client.account_values=session.values.copy()
        reader.margin_capability_provider.return_value="unverified"
        self.assertFalse(reader.manual_snapshot()["margin_account"])
        # Different Live socket/mode or account callback can never borrow.
        reader.margin_capability_provider.reset_mock()
        reader.port=reader.paper_port
        self.assertFalse(reader.manual_snapshot()["margin_account"])
        reader.margin_capability_provider.assert_not_called()
        reader.port=reader.live_port
        session.accounts=["U999"]
        with self.assertRaises(Rejected):reader.manual_snapshot()
        self.assertFalse(client.placed)

    def test_manual_cancel_checks_matching_fresh_broker_reference(self):
        reader,session,client=make_reader(manual_enabled=True)
        ref="rad-manual-"+"a"*32
        def open_orders():
            row=SimpleNamespace(orderId=501,orderRef=ref,action="BUY",totalQuantity=1,
                                account="DU123",orderType="LMT",lmtPrice=20)
            session.openOrder(501,contract(),row,SimpleNamespace(status="Submitted"))
            session.openOrderEnd()
        with patch.object(client,"reqAllOpenOrders",side_effect=open_orders):
            with self.assertRaises(Rejected):reader.manual_cancel("501","rad-strat-"+("b"*40))
            with self.assertRaises(Rejected):reader.manual_cancel("502",ref)
            self.assertEqual(reader.manual_cancel("501",ref)["status"],"Cancel requested; broker confirmation pending")
        self.assertEqual(client.cancelled,[501])

    def test_contract_lookup_and_market_quote_validate_real_listing_and_session(self):
        reader,session,client=make_reader(manual_enabled=True)
        with self.assertRaises(Rejected):reader.manual_contract("BAD SYMBOL")
        client.primary="LSE"
        with self.assertRaises(Rejected):reader.manual_contract("TEST")
        client.primary="NYSE"
        info=reader.manual_contract("TEST")
        self.assertEqual(reader.manual_contract("TEST"),info)
        with patch("rad.tws.us_market_session",return_value="Closed"),self.assertRaises(Rejected):
            reader.manual_quote(info)
        with patch("rad.tws.us_market_session",return_value="Regular"):
            self.assertEqual(reader.manual_quote(info)["ask"],"101.0")
        with patch("rad.tws.us_market_session",return_value="Regular"),self.assertRaises(Rejected):
            reader.manual_quote({**info,"conid":"999"})

    def test_manual_market_preview_labels_fresh_delayed_broker_quotes(self):
        reader,session,client=make_reader(manual_enabled=True)
        info=reader.manual_contract("TEST")
        def delayed(req_id,*args):
            session.marketDataType(req_id,3)
            session.tickPrice(req_id,66,99,SimpleNamespace())
            session.tickPrice(req_id,67,101,SimpleNamespace())
        with patch.object(client,"reqMktData",side_effect=delayed):
            with patch("rad.tws.us_market_session",return_value="Regular"):
                quote=reader.manual_quote(info)
            self.assertEqual(quote["quote_source"],"delayed")
            with self.assertRaises(Rejected):reader._quote_contract(info,info["primary"])

    def test_manual_read_only_repair_only_authenticated_paper_preview(self):
        broker=Mock(account="DU123",paper=True,manual_enabled=True)
        bridge=Mock();bridge.configure_paper_api.return_value=True
        broker.history_identity.return_value="DU123"
        broker.configure_paper_api.return_value=True
        denial=failure("gateway_api_read_only","read only")
        broker.manual_whatif.side_effect=[denial,{"commission":"1"}]
        bound=BoundBroker(broker,bridge);bound.account="DU123";bound.submitted=bound.verified_session=True
        self.assertEqual(bound.manual_whatif({},{}),{"commission":"1"})
        broker.configure_paper_api.assert_called_once_with(bridge.configure_paper_api)
        broker.account=bound.account="U123";broker.paper=False;broker.history_identity.return_value="U123"
        broker.manual_whatif.side_effect=denial
        with self.assertRaises(Rejected):bound.manual_whatif({},{})
        self.assertEqual(broker.configure_paper_api.call_count,1)

    def test_manual_ticket_regular_market_and_invalid_type_routing(self):
        reader,session,client=make_reader(manual_enabled=True)
        info=reader.manual_contract("TEST")
        mkt=normalize(raw(type="MKT",session="REGULAR",price=None))
        _,ticket=reader._manual_ticket(mkt,info,"rad-manual-"+"a"*32,True)
        self.assertEqual(ticket.orderType,"MKT");self.assertFalse(ticket.outsideRth)
        with self.assertRaises(Rejected):reader._manual_ticket({**mkt,"symbol":"OTHER"},info,"rad-manual-"+"a"*32,True)
        with self.assertRaises(Rejected):reader._manual_ticket(mkt,info,"bad",True)
