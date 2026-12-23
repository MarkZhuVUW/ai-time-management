"""Paper/Live login mode and restricted TWS strategy order path tests.

Synthetic fakes only: no Gateway, account or order ever leaves the process.
"""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from rad.gateway_login import GatewayLogin, response
from rad.risk import Rejected
from rad.strategy_runner import StrategyRunner
from rad.strategy_store import StrategyStore
from rad.tenant import BoundBroker
from rad.tws import Session, TWSReader

REF = "rad-strat-" + "a" * 40
ORDER = {
    "order_ref": REF, "conid": "100", "symbol": "TEST", "currency": "USD",
    "listing_exchange": "NASDAQ.NMS", "side": "BUY", "order_type": "MOC",
    "tif": "DAY", "quantity": 2,
}


def contract(con_id=100, symbol="TEST", primary="NASDAQ", currency="USD"):
    return SimpleNamespace(conId=con_id, symbol=symbol, localSymbol=symbol,
                           secType="STK", currency=currency, exchange="SMART",
                           primaryExchange=primary)


class FakeClient:
    def __init__(self, session, account):
        self.session, self.account = session, account
        self.placed = []
        self.cancelled = []
        self.primary = "NASDAQ"
        self.commission = True

    def isConnected(self):
        return True

    def disconnect(self):
        pass

    def reqCurrentTime(self):
        self.session.currentTime(0)

    def reqContractDetails(self, req_id, requested):
        details = SimpleNamespace(contract=contract(primary=self.primary))
        self.session.contractDetails(req_id, details)
        self.session.contractDetailsEnd(req_id)

    def reqMktData(self, req_id, requested, *args):
        attrs = SimpleNamespace()
        self.session.tickPrice(req_id, 1, 99.0, attrs)
        self.session.tickPrice(req_id, 2, 101.0, attrs)

    def cancelMktData(self, req_id):
        pass

    def reqMarketDataType(self, kind):
        self.market_data_type = kind

    def reqAccountUpdates(self, subscribe, account):
        if subscribe:
            self.session.selected = account
            for (tag,currency),value in self.account_values.items():
                self.session.updateAccountValue(tag,value,currency,account)
            self.session.accountDownloadEnd(account)

    def reqAllOpenOrders(self):
        order = SimpleNamespace(orderId=501, orderRef=REF, action="BUY",
                                totalQuantity=2, account=self.account)
        self.session.openOrder(501, contract(), order, SimpleNamespace(status="Submitted"))
        self.session.orderStatus(501, "Submitted", 0, 2, 0, 1, 0, 0, 73, "", 0)
        self.session.openOrderEnd()

    def reqCompletedOrders(self, api_only):
        order = SimpleNamespace(orderId=502, orderRef="rad-strat-" + "b" * 40,
                                action="SELL", totalQuantity=2, account=self.account)
        self.session.completedOrder(contract(), order, SimpleNamespace(status="Filled"))
        self.session.orderStatus(502, "Filled", 2, 0, 10, 2, 0, 10, 73, "", 0)
        self.session.completedOrdersEnd()

    def reqExecutions(self, req_id, exec_filter):
        execution = SimpleNamespace(
            execId="exec-1", orderRef=REF, acctNumber=self.account, side="BOT",
            shares=2, price=10.0, time="20260302  15:59:00")
        self.session.execDetails(req_id, contract(), execution)
        if self.commission:
            self.session.commissionAndFeesReport(SimpleNamespace(
                execId="exec-1", commissionAndFees=1.0, currency="USD"))
        self.session.execDetailsEnd(req_id)

    def placeOrder(self, order_id, requested_contract, order):
        self.placed.append((order_id, requested_contract, order))
        # A different broker Host order gets its own permanent identifier.
        self.session.orderStatus(order_id, "Submitted", 0, order.totalQuantity,
                                 0, order_id+10000, 0, 0, 73, "", 0)

    def cancelOrder(self, order_id, cancel):
        self.cancelled.append(order_id)


def make_reader(account="DU123", **flags):
    session = Session()
    client = FakeClient(session, account)
    session.client = client
    session.handshake.set()
    session.managed.set()
    session.accounts = [account]
    session.next_order_id = 900
    session.subscribed_account = account
    session.values = {
        ("NetLiquidation", "NZD"): "10000",
        ("CashBalance", "USD"): "5000",
        ("SettledCash", "USD"): "5000",
        ("ExchangeRate", "USD"): "2",
        ("CashBalance", "NZD"): "1000",
        ("SettledCash", "NZD"): "1000",
    }
    client.account_values = session.values.copy()
    reader = TWSReader(account=account, factory=lambda port, clock: session, **flags)
    reader.session = session
    return reader, session, client


class TwsStrategyPathTests(unittest.TestCase):
    def test_execution_default_off_for_both_modes(self):
        for account in ("DU123", "U123"):
            reader, _, client = make_reader(account)
            with self.subTest(account=account):
                self.assertFalse(reader.execution_enabled("PAPER"))
                self.assertFalse(reader.execution_enabled("LIVE"))
                for call in (lambda: reader.strategy_contract("TEST", "USD"),
                             lambda: reader.orders(),
                             lambda: reader.strategy_trades(),
                             lambda: reader.submit_strategy_order(ORDER),
                             lambda: reader.cancel_strategy_order("501")):
                    with self.assertRaises(Rejected):
                        call()
                self.assertEqual(client.placed, [])
                self.assertEqual(client.cancelled, [])

    def test_opt_in_is_per_mode_and_account_bound(self):
        paper_reader, _, _ = make_reader("DU123", paper_execution_enabled=True)
        self.assertTrue(paper_reader.execution_enabled("PAPER"))
        self.assertFalse(paper_reader.execution_enabled("LIVE"))
        live_reader, _, client = make_reader("U123", paper_execution_enabled=True)
        self.assertFalse(live_reader.execution_enabled("LIVE"))
        with self.assertRaises(Rejected):
            live_reader.submit_strategy_order(ORDER)
        self.assertEqual(client.placed, [])
        live_reader2, _, _ = make_reader("U123", live_execution_enabled=True)
        self.assertTrue(live_reader2.execution_enabled("LIVE"))
        self.assertFalse(live_reader2.execution_enabled("PAPER"))
        paper_reader2, _, client2 = make_reader("DU123", live_execution_enabled=True)
        self.assertFalse(paper_reader2.execution_enabled("PAPER"))
        with self.assertRaises(Rejected):
            paper_reader2.submit_strategy_order(ORDER)
        self.assertEqual(client2.placed, [])

    def test_contract_quote_orders_trades_submit_cancel(self):
        reader, _, client = make_reader("U123", live_execution_enabled=True)
        resolved = reader.strategy_contract("TEST", "USD")
        self.assertEqual(resolved["listing_exchange"], "NASDAQ.NMS")
        self.assertEqual(reader.quote("100")["ask"], "101.0")
        orders = {row["id"]: row for row in reader.orders()}
        self.assertTrue(orders["501"]["active"])
        self.assertEqual(orders["502"]["status"], "Filled")
        self.assertEqual(orders["502"]["filled"], "2")
        trades = reader.strategy_trades()
        self.assertEqual(trades[0]["side"], "BUY")
        self.assertEqual(trades[0]["commission"], "1.0")
        result = reader.submit_strategy_order(ORDER)
        self.assertEqual(result, [{"order_id": "900", "order_status": "Submitted"}])
        order_id, placed_contract, ticket = client.placed[0]
        self.assertEqual(order_id, 900)
        self.assertEqual((ticket.action, ticket.orderType, ticket.tif), ("BUY", "MOC", "DAY"))
        self.assertEqual(ticket.orderRef, REF)
        self.assertEqual(ticket.account, "U123")
        self.assertFalse(ticket.outsideRth)
        self.assertEqual(placed_contract.primaryExchange, "NASDAQ")
        exit_order = {**ORDER, "side": "SELL", "order_type": "MKT", "tif": "OPG"}
        reader.submit_strategy_order(exit_order)
        self.assertEqual(client.placed[1][0], 901)
        reader.cancel_strategy_order("501")
        self.assertEqual(client.cancelled, [501])
        snapshot = reader.strategy_snapshot()
        self.assertEqual(snapshot["cash"]["USD"]["settled"], "5000")
        self.assertEqual(snapshot["max_order_nzd"], "10000")

    def test_aged_snapshot_after_refresh_timeout_reconciles_fresh_pinned_sdk(self):
        reader, old, old_client = make_reader(paper_execution_enabled=True)
        fresh_reader, fresh, fresh_client = make_reader(paper_execution_enabled=True)
        old.timeout=.01
        old.selected=reader.account
        old.positions_downloaded_at=100
        now=lambda:120
        old.clock=fresh.clock=reader.clock=now
        old_client.reqAccountUpdates=lambda *args: None
        fresh.subscribed_account=None
        fresh_client.account_values[("CashBalance","USD")]="120"
        fresh_client.account_values[("SettledCash","USD")]="110"
        fresh_client.account_values[("Leverage","")]="1"
        reader.factory=Mock(return_value=fresh)
        reader._orders_cache=(120,[{"id":"999","active":True}])
        snapshot=reader.strategy_snapshot()
        reader.factory.assert_called_once_with(reader.paper_port,now)
        self.assertFalse(old.connected())
        self.assertEqual(snapshot["cash"]["USD"]["settled"],"110")
        self.assertEqual(snapshot["cash"]["USD"]["balance"],"120")
        self.assertNotEqual(snapshot["orders"],[{"id":"999","active":True}])
        self.assertEqual(fresh.positions_downloaded_at,120)
        self.assertEqual(old_client.placed+fresh_client.placed,[])
        self.assertEqual(old_client.cancelled+fresh_client.cancelled,[])

    def test_native_paper_toggle_retires_socket_before_config_and_retries_client_id(self):
        reader, old, old_client = make_reader(paper_execution_enabled=True)
        _, conflict, conflict_client = make_reader(paper_execution_enabled=True)
        _, fresh, fresh_client = make_reader(paper_execution_enabled=True)
        conflict.handshake.clear()
        conflict.error(0, 0, 326, "client id occupied")
        fresh.subscribed_account=None
        fresh_client.account_values[("Leverage","")]="1"
        reader.factory=Mock(side_effect=[conflict,fresh])
        reader._orders_cache=(reader.clock(),[{"id":"999"}])
        def configure():
            self.assertFalse(old.connected())
            self.assertIsNone(reader.session)
            return True
        with patch("rad.tws.time.sleep"):
            self.assertTrue(reader.configure_paper_api(configure))
        self.assertEqual(reader.factory.call_count,2)
        self.assertIs(reader.session,fresh)
        self.assertEqual(reader.history_identity(),"DU123")
        self.assertIsNotNone(fresh.positions_downloaded_at)
        self.assertEqual(reader._orders_cache,(0.0,None))
        self.assertFalse(old_client.placed+conflict_client.placed+fresh_client.placed)

    def test_live_native_permission_requires_explicit_consent_and_fresh_read(self):
        reader,old,old_client=make_reader("U123",manual_enabled=True)
        _,fresh,fresh_client=make_reader("U123",manual_enabled=True)
        reader.factory=Mock(return_value=fresh)
        configure=Mock(return_value=True)
        self.assertFalse(reader.configure_live_manual_api(configure,""))
        configure.assert_not_called()
        self.assertEqual(reader.manual_api_state(),"unverified")
        with patch.object(old_client,"reqAllOpenOrders",side_effect=lambda:old.error(-1,0,321,"API is Read-Only")):
            with self.assertRaises(Rejected):
                reader.manual_orders_snapshot()
        self.assertEqual(reader.manual_api_state(),"read_only")
        self.assertTrue(reader.configure_live_manual_api(configure,"ENABLE LIVE MANUAL API"))
        configure.assert_called_once_with("U123")
        self.assertFalse(old.connected())
        self.assertEqual(reader.manual_api_state(),"enabled")
        fresh.connectionClosed()
        self.assertEqual(reader.manual_api_state(),"unverified")
        self.assertEqual(old_client.placed+fresh_client.placed,[])
        self.assertEqual(old_client.cancelled+fresh_client.cancelled,[])

    def test_live_configuration_never_touches_paper_port_or_other_account(self):
        configure=Mock(return_value=True)
        for reader in (make_reader("DU123",manual_enabled=True)[0],
                       make_reader("U123",manual_enabled=False)[0]):
            self.assertFalse(reader.configure_live_manual_api(configure,"ENABLE LIVE MANUAL API"))
        reader,_,_=make_reader("U123",manual_enabled=True)
        reader.port=reader.paper_port
        self.assertFalse(reader.configure_live_manual_api(configure,"ENABLE LIVE MANUAL API"))
        configure.assert_not_called()
        reader.port=reader.live_port
        _,other,_=make_reader("U999",manual_enabled=True)
        reader.factory=Mock(return_value=other)
        with self.assertRaises(Rejected):
            reader.configure_live_manual_api(configure,"ENABLE LIVE MANUAL API")
        self.assertEqual(reader.manual_api_state(),"unverified")

    def test_native_configuration_never_changes_live_or_accepts_other_identity(self):
        live, old, _ = make_reader("U123",live_execution_enabled=True)
        configure=Mock(return_value=True)
        self.assertFalse(live.configure_paper_api(configure))
        configure.assert_not_called()
        self.assertTrue(old.connected())
        paper, old, _ = make_reader(paper_execution_enabled=True)
        _, other, _ = make_reader("DU456",paper_execution_enabled=True)
        paper.factory=Mock(return_value=other)
        with self.assertRaises(Rejected):
            paper.configure_paper_api(configure)
        paper.factory.assert_called_once()
        self.assertEqual(paper.account,"DU123")
        self.assertIsNone(paper.session)
        self.assertFalse(other.connected())

    def test_native_configuration_failure_preserves_account_but_not_old_socket(self):
        reader, old, _ = make_reader(paper_execution_enabled=True)
        reader.factory=Mock()
        self.assertFalse(reader.configure_paper_api(lambda:False))
        self.assertFalse(old.connected())
        self.assertEqual(reader.account,"DU123")
        self.assertIsNone(reader.session)
        reader.factory.assert_not_called()

    def test_snapshot_keeps_original_cash_timestamp_and_rejects_slow_order_download(self):
        reader, session, client = make_reader(paper_execution_enabled=True)
        now=[100]
        session.clock=reader.clock=lambda:now[0]
        session.selected=reader.account
        session.positions_downloaded_at=90
        self.assertEqual(reader.strategy_snapshot()["timestamp"],"90")
        def slow_orders():
            now[0]=106
            return []
        reader.orders=slow_orders
        with self.assertRaisesRegex(Rejected,"数据已过期"):
            reader.strategy_snapshot()
        self.assertFalse(client.placed)

    def test_complete_snapshot_missing_cash_ledger_blocks_reconciliation(self):
        reader, session, client = make_reader(paper_execution_enabled=True)
        session.selected=reader.account
        client.account_values={("NetLiquidation","NZD"):"10000"}
        with self.assertRaisesRegex(Rejected,"现金数据未完整返回"):
            reader.strategy_snapshot()
        self.assertFalse(client.placed)

    def test_refresh_reconnect_never_accepts_different_account(self):
        reader, old, old_client = make_reader(paper_execution_enabled=True)
        _, other, other_client = make_reader("DU456",paper_execution_enabled=True)
        old.timeout=.01
        old.selected=reader.account
        old_client.reqAccountUpdates=lambda *args:None
        reader.factory=Mock(return_value=other)
        with self.assertRaisesRegex(Rejected,"无法刷新核实"):
            reader.strategy_snapshot()
        self.assertEqual(reader.account,"DU123")
        self.assertEqual(old_client.placed+other_client.placed,[])

    def test_confirmed_island_nms_alias_and_explicit_primary_exchange(self):
        reader, session, client = make_reader(paper_execution_enabled=True)
        def details(req_id, requested):
            self.assertEqual(requested.primaryExchange, "NASDAQ")
            row = contract(primary="ISLAND")
            row.tradingClass = "NMS"
            session.contractDetails(req_id, SimpleNamespace(contract=row))
            session.contractDetailsEnd(req_id)
        with patch.object(client, "reqContractDetails", side_effect=details):
            self.assertEqual(reader.strategy_contract("TEST", "USD")["listing_exchange"], "NASDAQ.NMS")
        reader2, _, client2 = make_reader(paper_execution_enabled=True)
        client2.primary = "ISLAND"
        with self.assertRaises(Rejected):
            reader2.strategy_contract("TEST", "USD")

    def test_read_only_order_window_rejection_is_not_a_disconnect_or_empty_result(self):
        reader, session, client = make_reader(paper_execution_enabled=True)
        # A real Gateway 321 read-only denial does not emit normal end markers.
        with patch.object(client, "reqAllOpenOrders", side_effect=lambda:session.error(
            -1, 0, 321, "The API interface is currently in Read-Only mode.")), \
             patch.object(client, "reqCompletedOrders"):
            with self.assertRaises(Rejected) as caught:
                reader.orders()
        self.assertEqual(caught.exception.code, "gateway_api_read_only")
        self.assertTrue(session.connected())
        self.assertFalse(session.order_window_pending)
        self.assertIsNone(reader._orders_cache[1])
        # The first half can be available while the second is blocked. Do
        # not represent a partially returned order window as complete.
        with patch.object(client, "reqCompletedOrders", side_effect=lambda _:session.error(
            -1, 0, 321, "The API interface is currently in Read-Only mode.")):
            with self.assertRaises(Rejected) as caught:
                reader.orders()
        self.assertEqual(caught.exception.code, "gateway_api_read_only")
        self.assertIsNone(reader._orders_cache[1])
        self.assertFalse(session.order_window_pending)
        # After native Paper permission is corrected, a fresh completed read
        # works without a reconnect or a request to clear the global halt.
        result = reader.orders()
        self.assertEqual({row["id"] for row in result}, {"501", "502"})
        self.assertFalse(session.order_window_pending)

    def test_order_shape_and_contract_negatives(self):
        reader, _, client = make_reader("DU123", paper_execution_enabled=True)
        client.primary = "NYSE"
        with self.assertRaises(Rejected):
            reader.strategy_contract("TEST", "USD")
        client.primary = "NASDAQ"
        reader.strategy_contract("TEST", "USD")
        for bad in ({**ORDER, "order_type": "LMT"}, {**ORDER, "side": "SELL"},
                    {**ORDER, "quantity": 0}, {**ORDER, "order_ref": "x"},
                    {**ORDER, "conid": "999"}, {**ORDER, "listing_exchange": "NYSE"}):
            with self.subTest(bad=bad), self.assertRaises(Rejected):
                reader.submit_strategy_order(bad)
        self.assertEqual(client.placed, [])
        with self.assertRaises(Rejected):
            reader.cancel_strategy_order("abc")

    def test_missing_commission_fails_closed(self):
        reader, _, client = make_reader("DU123", paper_execution_enabled=True)
        client.commission = False
        with patch("rad.tws.time.sleep", return_value=None), \
                patch("rad.tws.time.monotonic", side_effect=[0, 0, 100]):
            with self.assertRaises(Rejected):
                reader.strategy_trades()

    def test_login_mode_selects_port_and_identity_must_match(self):
        reader, session, _ = make_reader(None)
        reader.account = None
        session.accounts = ["DU123"]
        reader.set_login_mode(True)
        self.assertEqual(reader.port, 4002)
        reader.ready()
        self.assertEqual(reader.account, "DU123")
        self.assertTrue(reader.paper)

        reader2, session2, _ = make_reader(None)
        reader2.account = None
        session2.accounts = ["U123"]
        reader2.set_login_mode(True)
        with self.assertRaises(Rejected):
            reader2.ready()
        reader3, session3, _ = make_reader(None)
        reader3.account = None
        session3.accounts = ["DU123"]
        reader3.set_login_mode(False)
        self.assertEqual(reader3.port, 4001)
        with self.assertRaises(Rejected):
            reader3.ready()
        with self.assertRaises(Rejected):
            reader3.set_login_mode("paper")


class LoginModeRoutingTests(unittest.TestCase):
    BODY = {"attempt_id": "a" * 36, "username": "synthetic-user", "password": "synthetic-pass"}

    def test_gateway_login_paper_command_and_validation(self):
        login = GatewayLogin(clock=lambda: 1000)
        with patch.object(login, "exchange",
                          side_effect=[response("login_ready"), response("awaiting_confirmation")]) as call:
            login.login({**self.BODY, "paper": True})
        self.assertEqual(call.call_args.args[0], "LOGIN_PAPER")
        login2 = GatewayLogin(clock=lambda: 1000)
        with patch.object(login2, "exchange",
                          side_effect=[response("login_ready"), response("awaiting_confirmation")]) as call:
            login2.login({**self.BODY, "paper": False})
        self.assertEqual(call.call_args.args[0], "LOGIN")
        with patch.object(login2, "exchange") as call:
            with self.assertRaises(Rejected):
                login2.login({**self.BODY, "paper": "yes"})
            call.assert_not_called()

    def test_dur_paper_identity_connects_without_phone_confirmation(self):
        # Synthetic account only: a completed paper SDK handshake must be
        # accepted independently of whether IBKR required an IB Key prompt.
        reader, session, client = make_reader(None)
        session.accounts = ["DUR901"]
        bridge = Mock()
        bridge.status.return_value = response("window_starting")
        bridge.login.return_value = response("awaiting_confirmation")
        bound = BoundBroker(reader, bridge)
        bound.resident = True
        pending=bound.login({**self.BODY, "paper": True})
        self.assertIs(pending["broker_paper"], True)
        self.assertEqual(reader.port, 4002)
        self.assertEqual(bound.verify_login(), {"identity_verified": True})
        self.assertEqual(bound.account, "DUR901")
        self.assertEqual(bound.mode, "PAPER")
        self.assertFalse(bound.execution_enabled("PAPER"))
        self.assertFalse(bound.execution_enabled("LIVE"))
        self.assertEqual(client.placed, [])
        for wrong in ("U901", "DURx", "DUR", "DUr901"):
            other, other_session, _ = make_reader(None)
            other_session.accounts = [wrong]
            other.set_login_mode(True)
            with self.subTest(account=wrong), self.assertRaises(Rejected):
                other.ready()
        other, other_session, _ = make_reader(None)
        other_session.accounts = ["DUR901"]
        other.set_login_mode(False)
        with self.assertRaises(Rejected):
            other.ready()

    def test_bound_broker_paper_login_and_identity_mismatch(self):
        reader, session, _ = make_reader(None, paper_execution_enabled=True)
        reader.account = None
        session.accounts = ["DU123"]
        bridge = Mock()
        bridge.status.return_value = response("login_ready")
        bridge.login.return_value = response("awaiting_confirmation")
        bound = BoundBroker(reader, bridge)
        bound.login({**self.BODY, "paper": True})
        self.assertEqual(reader.port, 4002)
        self.assertEqual(bound.verify_login(), {"identity_verified": True})
        self.assertEqual(bound.mode, "PAPER")
        self.assertTrue(bound.execution_enabled("PAPER"))
        self.assertFalse(bound.execution_enabled("LIVE"))
        self.assertEqual(bound.strategy_contract("TEST", "USD")["conid"], "100")

        reader2, session2, _ = make_reader(None)
        reader2.account = None
        session2.accounts = ["U123"]
        bound2 = BoundBroker(reader2, bridge)
        bound2.login({**self.BODY, "paper": True})
        with self.assertRaises(Rejected):
            bound2.verify_login()


class ModeStoreRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = StrategyStore(Path(self.tmp.name) / "strategies.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def test_live_store_scope_phrase_and_order_mode(self):
        strategy = self.store.create(
            "U123", {"name": "Live", "symbol": "TEST", "trading_mode": "LIVE"}, mode="LIVE")
        self.assertEqual(strategy["trading_mode"], "LIVE")
        self.assertEqual(strategy["status"], "DISABLED")
        with self.assertRaises(Rejected):
            self.store.create("U123", {"name": "Paper", "symbol": "TEST",
                                       "trading_mode": "PAPER"}, mode="LIVE")
        with self.assertRaises(Rejected):
            self.store.create("DU123", {"name": "Live", "symbol": "TEST",
                                        "trading_mode": "LIVE"}, mode="PAPER")
        self.assertTrue(self.store.control_state("U123")["global_halt"])
        with self.assertRaises(Rejected):
            self.store.set_global_halt("U123", False, "RESUME PAPER STRATEGIES", mode="LIVE")
        self.store.set_global_halt("U123", False, "RESUME LIVE STRATEGIES", mode="LIVE")
        self.store.transition_strategy("U123", strategy["id"], "ENABLE")
        with self.assertRaises(Rejected):
            self.store.begin_order("U123", strategy["id"], "2026-03-02", "ENTRY",
                                   "100", "NASDAQ.NMS", 2, mode="PAPER")
        intent = self.store.begin_order("U123", strategy["id"], "2026-03-02", "ENTRY",
                                        "100", "NASDAQ.NMS", 2, mode="LIVE")
        self.assertTrue(intent["created"])

    def test_runner_mode_binding_and_halt(self):
        broker = SimpleNamespace(
            account="U123", paper=False,
            execution_enabled=lambda mode: mode == "LIVE",
            ready=lambda: None, orders=lambda: [], strategy_trades=lambda: [],
            strategy_snapshot=lambda: {"positions": {}, "open_orders": [], "cash": {}},
            strategy_contract=lambda symbol, currency: {
                "conid": "100", "symbol": symbol, "currency": currency,
                "listing_exchange": "NASDAQ.NMS"},
        )
        with self.assertRaises(Rejected):
            StrategyRunner(self.store, broker, "U123", mode="PAPER")
        runner = StrategyRunner(self.store, broker, "U123", mode="LIVE")
        self.assertTrue(self.store.control_state("U123")["global_halt"])
        with self.assertRaises(Rejected):
            runner.set_global_halt(False, "RESUME PAPER STRATEGIES")
        state = runner.set_global_halt(False, "RESUME LIVE STRATEGIES")
        self.assertFalse(state["global_halt"])
        state = runner.set_global_halt(True)
        self.assertTrue(state["global_halt"])
        broker_off = SimpleNamespace(
            account="U123", paper=False, execution_enabled=lambda mode: False)
        with self.assertRaises(Rejected):
            StrategyRunner(self.store, broker_off, "U123", mode="LIVE")


if __name__ == "__main__":
    unittest.main()


class EnsureRunnerTests(unittest.TestCase):
    def test_ensure_runner_default_off_and_opt_in(self):
        from types import SimpleNamespace as NS
        from rad.server import App, execution_flags
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = StrategyStore(Path(tmp.name) / "s.sqlite3")
        broker = NS(account="U123", paper=False,
                    execution_enabled=lambda mode: False)
        app = App(NS(broker=broker), "password", "https://private.example",
                  strategy_store=store)
        self.assertIsNone(app.ensure_strategy_runner())
        self.assertIsNone(app.strategy_runner)
        broker.execution_enabled = lambda mode: mode == "LIVE"
        broker.ready = lambda: None
        broker.orders = lambda: []
        broker.strategy_trades = lambda: []
        broker.strategy_snapshot = lambda: {"positions": {}, "open_orders": [], "cash": {}}
        runner = app.ensure_strategy_runner()
        self.assertIsNotNone(runner)
        self.assertEqual((runner.scope, runner.mode), ("U123", "LIVE"))
        self.assertIs(app.ensure_strategy_runner(), runner)
        runner.stop()
        broker.account = "DU123"
        broker.paper = True
        broker.execution_enabled = lambda mode: mode == "PAPER"
        runner2 = app.ensure_strategy_runner()
        self.assertEqual((runner2.scope, runner2.mode), ("DU123", "PAPER"))
        runner2.stop()
        self.assertEqual(execution_flags({}), (False, False))
        self.assertEqual(execution_flags({"strategy_execution_enabled": True,
                                          "live_strategy_execution_enabled": True}),
                         (True, True))
        with self.assertRaises(Rejected):
            execution_flags({"live_strategy_execution_enabled": "yes"})

    def test_bound_broker_delegation_requires_verified_session(self):
        reader, session, _ = make_reader("DU123", paper_execution_enabled=True)
        bridge = Mock()
        bound = BoundBroker(reader, bridge)
        self.assertFalse(bound.execution_enabled("PAPER"))
        for call in (bound.ready, bound.orders, bound.strategy_trades,
                     bound.strategy_snapshot,
                     lambda: bound.strategy_contract("TEST", "USD"),
                     lambda: bound.quote("100"),
                     lambda: bound.submit_strategy_order(ORDER),
                     lambda: bound.cancel_strategy_order("501")):
            with self.assertRaises(Rejected):
                call()
        bound.account = "DU123"
        bound.verified_session = True
        bound.submitted = True
        self.assertTrue(bound.execution_enabled("PAPER"))
        self.assertEqual(bound.orders()[0]["id"], "501")
        bound.account = "DU999"
        with self.assertRaises(Rejected):
            bound.orders()

    def test_submit_rejected_status_and_quote_timeout(self):
        reader, session, client = make_reader("DU123", paper_execution_enabled=True)
        reader.strategy_contract("TEST", "USD")
        client.placeOrder = lambda order_id, contract, order: session.orderStatus(
            order_id, "Inactive", 0, 2, 0, 1, 0, 0, 73, "", 0)
        with self.assertRaises(Rejected):
            reader.submit_strategy_order(ORDER)
        client.reqMktData = lambda *args: None
        with patch("rad.tws.time.monotonic", side_effect=[0, 0, 100]):
            with self.assertRaises(Rejected):
                reader.quote("100")
        with self.assertRaises(Rejected):
            reader.quote("999")
