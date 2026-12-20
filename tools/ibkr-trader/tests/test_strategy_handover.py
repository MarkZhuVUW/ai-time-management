"""Synthetic coverage for the scheduler, valuations and isolated login."""
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from rad.risk import Rejected
from rad.strategy_calendar import entry_exit_day, order_window
from rad.strategy_runner import StrategyRunner
from rad.strategy_store import StrategyStore
from rad.strategy_valuation import record_valuation
from rad.tenant import BoundBroker
from rad.us_calendar import NY
from test_strategy_runner import PaperBroker
from test_tws_strategy import make_reader


class StrategyHandoverTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.now = datetime(2026, 3, 2, 15, 32, tzinfo=NY).timestamp()
        self.store = StrategyStore(Path(root.name) / "strategies.sqlite3", clock=lambda: self.now)
        self.scope = "DU123"
        self.item = self.store.create(self.scope, {"name": "test", "symbol": "TEST"})
        self.sid = self.item["id"]
        self.store.set_global_halt(self.scope, False, "RESUME PAPER STRATEGIES")
        self.store.transition_strategy(self.scope, self.sid, "ENABLE")
        self.broker = PaperBroker(lambda: self.now)
        self.runner = StrategyRunner(self.store, self.broker, self.scope, clock=lambda: self.now)

    def fill(self):
        order = self.store.begin_order(self.scope, self.sid, "2026-03-02", "ENTRY",
                                       "100", "NASDAQ.NMS", 2)["order"]
        self.store.record_fill(self.scope, order["order_ref"], "exec-1", "100", "BUY",
                               2, "10", "1", "USD", str(self.now))
        self.broker.positions = {"100": "2"}

    def test_confirmed_calendar_and_non_friday_weekend(self):
        with self.assertRaises(Rejected):
            order_window("ENTRY", date(2029, 1, 3))
        with self.assertRaises(Rejected):
            entry_exit_day(date(2028, 12, 29), True)
        thursday = date(2026, 4, 2)
        self.assertEqual(entry_exit_day(thursday, True), date(2026, 4, 6))
        with self.assertRaises(Rejected):
            entry_exit_day(thursday, False)
        self.assertEqual(entry_exit_day(date(2026, 11, 25), False), date(2026, 11, 27))

    def test_broker_read_crosses_deadline_or_scheduler_stops(self):
        original = self.broker.quote
        def late(conid):
            self.now = datetime(2026, 3, 2, 15, 40, tzinfo=NY).timestamp()
            return original(conid)
        self.broker.quote = late
        self.runner.run_once()
        self.assertEqual(self.store.order_history(self.scope, self.sid), [])
        self.now -= 60
        self.runner.stop()
        self.runner.run_once()
        self.assertEqual(self.broker.rows, [])

    def test_cash_snapshot_expiring_during_quote_blocks_entry(self):
        original = self.broker.quote
        def slow_quote(conid):
            self.now += self.runner._MAX_DATA_AGE + 1
            return original(conid)
        self.broker.quote = slow_quote
        with self.assertRaisesRegex(Rejected, "账户现金数据已过期"):
            self.runner._pre_trade_check(self.item, "ENTRY", {"conid":"100"}, 1)
        self.assertEqual(self.broker.rows, [])

    def test_clock_crosses_deadline_during_intent_persistence(self):
        begin = self.store.begin_order
        def delayed(*args, **kwargs):
            intent = begin(*args, **kwargs)
            self.now += 600
            return intent
        self.store.begin_order = delayed
        self.runner.run_once()
        self.assertEqual(self.broker.rows, [])
        self.assertEqual(self.store.order_history(self.scope, self.sid)[0]["status"], "REJECTED")
        self.assertEqual(self.store.orders_for_scope(self.scope, unresolved_only=True), [])

    def test_cancel_rejects_reused_broker_id(self):
        self.runner.run_once()
        self.broker.rows[0]["ref"] = "external"
        with self.assertRaises(Rejected):
            self.runner.cancel_strategy_entries()
        with self.assertRaises(Rejected):
            self.runner._terminate_all()
        self.assertEqual(self.broker.cancelled, [])

    def test_active_position_valuation_fees_dedup_and_stale_quotes(self):
        self.fill()
        self.broker.ask = "12"
        def snapshot():
            return record_valuation(self.store, self.scope, self.sid, self.broker, lambda: self.now)[0]
        first = snapshot()
        self.assertEqual(first["equity"], "1003")
        self.assertEqual(first["net_pnl"], "3")
        self.assertAlmostEqual(float(first["capital_return"]), 0.3)
        self.now += 30
        self.broker.ask = "13"
        self.assertEqual(snapshot()["net_pnl"], "5")
        for changes in ({"timestamp": self.now-16}, {"timestamp": self.now+1},
                        {"bid": "20"}, {"bid": "0"}, {"ask": None}):
            self.broker.quote = lambda conid: {"timestamp": self.now, "bid": "10", "ask": "12", **changes}
            with self.subTest(changes=changes), self.assertRaises(Rejected):
                snapshot()
        history = self.store.performance_history(self.scope, self.sid)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["net_pnl"], "5")

    def test_ledger_change_during_mark_does_not_persist_stale_equity(self):
        self.fill()
        def pause_during_read(conid):
            self.now += 2
            self.store.transition_strategy(self.scope, self.sid, "PAUSE")
            return {"bid": "11", "ask": "12", "timestamp": self.now}
        self.broker.quote = pause_during_read
        with self.assertRaises(Rejected):
            record_valuation(self.store, self.scope, self.sid, self.broker, lambda: self.now)
        self.assertEqual(self.store.performance_history(self.scope, self.sid), [])

    def test_close_capture_runs_after_reconciliation_without_orders(self):
        self.fill()
        self.now = datetime(2026, 3, 2, 16, 6, tzinfo=NY).timestamp()
        self.broker.quote = Mock(return_value={"bid": "10", "ask": "11", "timestamp": self.now-60})
        self.runner.run_once()
        self.runner.run_once()
        self.assertEqual(self.broker.quote.call_count, 1)
        self.assertEqual(self.store.performance_history(self.scope, self.sid), [])
        self.now += 301
        self.broker.quote.return_value = {"bid": "11", "ask": "12", "timestamp": self.now}
        self.runner.run_once()
        self.runner.run_once()
        self.assertEqual(self.broker.quote.call_count, 2)
        self.assertEqual(self.broker.rows, [])
        self.assertEqual(self.store.performance_history(self.scope, self.sid)[0]["equity"], "1001")

    def test_displaced_session_rejects_all_strategy_access(self):
        broker = SimpleNamespace(account=self.scope, execution_enabled=lambda mode: True, orders=Mock())
        bound = BoundBroker(broker, Mock())
        bound.account = self.scope
        bound.verified_session = bound.submitted = True
        for field, value in (("lost_since", 0), ("reauth_required", True), ("submitted", False)):
            old = getattr(bound, field)
            setattr(bound, field, value)
            self.assertFalse(bound.execution_enabled("PAPER"))
            with self.assertRaises(Rejected):
                bound.orders()
            setattr(bound, field, old)
        broker.orders.assert_not_called()

    def test_frozen_or_outdated_bid_is_not_a_fresh_two_sided_quote(self):
        reader, session, client = make_reader("DU123", paper_execution_enabled=True)
        reader.strategy_contract("TEST", "USD")
        original = client.reqMktData
        for kind in (1, 2):
            def quote(req_id, *args):
                session.marketDataType(req_id, kind)
                original(req_id, *args)
                if kind == 1:
                    session.quotes[req_id]["times"][1] -= 16
            client.reqMktData = quote
            with self.subTest(kind=kind), self.assertRaises(Rejected):
                reader.quote("100")
