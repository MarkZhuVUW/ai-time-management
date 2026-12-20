"""Regression tests from the 2026-12-21 full-project review.

Each test encodes a confirmed bug scenario with mocked dependencies
driving the real store/runner code paths.
"""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from rad.risk import Rejected
from rad.strategy_runner import StrategyRunner
from rad.strategy_store import StrategyStore
from rad.us_calendar import NY

SCOPE = "DU123"


def make_store(test):
    temp = tempfile.TemporaryDirectory()
    test.addCleanup(temp.cleanup)
    return StrategyStore(Path(temp.name) / "private" / "strategies.sqlite3",
                         clock=lambda: 1_700_000_000)


def enabled_strategy(store, symbol="MU", capital="1000"):
    item = store.create(SCOPE, {"name": "S-" + symbol, "symbol": symbol,
                                "allocated_capital": capital})
    store.set_global_halt(SCOPE, False, "RESUME PAPER STRATEGIES")
    store.transition_strategy(SCOPE, item["id"], "ENABLE")
    return item


def entry_order(store, strategy_id, quantity=10, day="2026-12-18"):
    intent = store.begin_order(SCOPE, strategy_id, day, "ENTRY", "100",
                               "NASDAQ.NMS", quantity)
    return intent["order"]


class FillWhileCancelPendingTests(unittest.TestCase):
    def test_full_fill_while_cancel_pending_becomes_filled(self):
        store = make_store(self)
        item = enabled_strategy(store)
        order = entry_order(store, item["id"])
        store.update_order(SCOPE, order["order_ref"], "ACCEPTED", "42")
        store.update_order(SCOPE, order["order_ref"], "CANCEL_PENDING", "42")
        store.record_fill(SCOPE, order["order_ref"], "exec-1", "100", "BUY",
                          10, "10", "1", "USD", 1_700_000_000)
        rows = store.orders_for_scope(SCOPE)
        self.assertEqual(rows[0]["status"], "FILLED")
        self.assertEqual(store.position(SCOPE, item["id"])["quantity"], 10)
        self.assertEqual(store.orders_for_scope(SCOPE, unresolved_only=True), [])

    def test_full_fill_after_cancelled_becomes_filled(self):
        store = make_store(self)
        item = enabled_strategy(store)
        order = entry_order(store, item["id"])
        store.update_order(SCOPE, order["order_ref"], "ACCEPTED", "42")
        store.update_order(SCOPE, order["order_ref"], "CANCELLED", "42")
        store.record_fill(SCOPE, order["order_ref"], "exec-1", "100", "BUY",
                          10, "10", "1", "USD", 1_700_000_000)
        self.assertEqual(store.orders_for_scope(SCOPE)[0]["status"], "FILLED")

    def test_partial_fill_while_cancelled_stays_cancelled(self):
        store = make_store(self)
        item = enabled_strategy(store)
        order = entry_order(store, item["id"])
        store.update_order(SCOPE, order["order_ref"], "ACCEPTED", "42")
        store.update_order(SCOPE, order["order_ref"], "CANCELLED", "42")
        store.record_fill(SCOPE, order["order_ref"], "exec-1", "100", "BUY",
                          4, "10", "1", "USD", 1_700_000_000)
        self.assertEqual(store.orders_for_scope(SCOPE)[0]["status"], "CANCELLED")
        self.assertEqual(store.position(SCOPE, item["id"])["quantity"], 4)


class TerminateAllPositionTests(unittest.TestCase):
    def test_terminate_all_keeps_open_position_exit_eligible(self):
        store = make_store(self)
        item = enabled_strategy(store)
        order = entry_order(store, item["id"])
        store.update_order(SCOPE, order["order_ref"], "ACCEPTED", "42")
        store.record_fill(SCOPE, order["order_ref"], "exec-1", "100", "BUY",
                          10, "10", "1", "USD", 1_700_000_000)
        store.terminate_all(SCOPE, mode="PAPER", reason="cash_limit_exceeded")
        status = store.list(SCOPE)[0]["status"]
        self.assertNotEqual(status, "DISABLED")
        # Exit intent must be accepted so the position is never trapped.
        intent = store.begin_order(SCOPE, item["id"], "2026-12-21", "EXIT",
                                   "100", "NASDAQ.NMS", 10)
        self.assertTrue(intent["created"])

    def test_terminate_all_keeps_never_enabled_strategy_disabled(self):
        store = make_store(self)
        item = store.create(SCOPE, {"name": "Idle", "symbol": "MU"})
        store.terminate_all(SCOPE, mode="PAPER", reason="cash_limit_exceeded")
        self.assertEqual(store.list(SCOPE)[0]["status"], "DISABLED")
        self.assertTrue(store.control_state(SCOPE)["global_halt"])
        self.assertIsNotNone(store.control_state(SCOPE)["alert"])


class WithdrawalCapTests(unittest.TestCase):
    def test_withdrawal_after_loss_capped_at_cash(self):
        store = make_store(self)
        item = enabled_strategy(store)
        order = entry_order(store, item["id"], quantity=10)
        store.update_order(SCOPE, order["order_ref"], "ACCEPTED", "42")
        store.record_fill(SCOPE, order["order_ref"], "exec-1", "100", "BUY",
                          10, "50", "0", "USD", 1_700_000_000)
        exit_order = store.begin_order(SCOPE, item["id"], "2026-12-21",
                                       "EXIT", "100", "NASDAQ.NMS", 10)["order"]
        store.update_order(SCOPE, exit_order["order_ref"], "ACCEPTED", "43")
        store.record_fill(SCOPE, exit_order["order_ref"], "exec-2", "100",
                          "SELL", 10, "40", "0", "USD", 1_700_000_100)
        store.transition_strategy(SCOPE, item["id"], "DISABLE")
        # Cash is now 900 after the loss; withdrawing 1000 must be rejected.
        with self.assertRaises(Rejected):
            store.record_capital_event(SCOPE, item["id"], "WITHDRAWAL", "1000")
        store.record_capital_event(SCOPE, item["id"], "WITHDRAWAL", "900")
        self.assertEqual(str(store.cash_balance(SCOPE, item["id"])), "0")


class NoOpAuditTests(unittest.TestCase):
    def test_same_state_update_order_adds_no_audit_row(self):
        store = make_store(self)
        item = enabled_strategy(store)
        order = entry_order(store, item["id"])
        store.update_order(SCOPE, order["order_ref"], "ACCEPTED", "42")
        before = len(store.audit_history(SCOPE, item["id"]))
        for _ in range(5):
            store.update_order(SCOPE, order["order_ref"], "ACCEPTED", "42")
        self.assertEqual(len(store.audit_history(SCOPE, item["id"])), before)

    def test_order_history_unknown_strategy_rejected(self):
        store = make_store(self)
        with self.assertRaises(Rejected):
            store.order_history(SCOPE, "no-such-strategy")


if __name__ == "__main__":
    unittest.main()


class RunnerReviewTests(unittest.TestCase):
    def setUp(self):
        from tests.test_leverage_guard import GuardBroker
        self.GuardBroker = GuardBroker
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = StrategyStore(Path(self.temp.name) / "s.sqlite3")
        self.now = datetime(2026, 3, 2, 15, 32, tzinfo=NY).timestamp()
        self.scope = SCOPE

    def make_runner(self, strategies=2, cash="10000"):
        items = []
        for index in range(strategies):
            items.append(self.store.create(
                self.scope, {"name": f"T{index}", "symbol": "TEST",
                             "allocated_capital": "1000"}))
        self.store.set_global_halt(self.scope, False, "RESUME PAPER STRATEGIES")
        for item in items:
            self.store.transition_strategy(self.scope, item["id"], "ENABLE")
        broker = self.GuardBroker(lambda: self.now, paper=True)
        broker.cash = {"USD": {"settled": cash, "balance": cash, "fx_nzd": "1"}}
        runner = StrategyRunner(self.store, broker, self.scope,
                                clock=lambda: self.now, mode="PAPER")
        return items, broker, runner

    def test_two_strategies_enter_same_window(self):
        items, broker, runner = self.make_runner()
        runner.run_once()
        self.assertEqual(len(broker.submitted), 2)

    def test_inactive_broker_status_reconciles_terminal(self):
        items, broker, runner = self.make_runner(strategies=1)
        order = entry_order(self.store, items[0]["id"])
        broker.rows = [{"id": "9", "status": "Inactive", "active": False,
                        "ref": order["order_ref"], "symbol": "TEST",
                        "side": "BUY", "quantity": "10", "filled": "0"}]
        self.assertTrue(runner.reconcile())
        self.assertEqual(self.store.orders_for_scope(self.scope)[0]["status"],
                         "REJECTED")

    def test_filled_qty_lag_does_not_halt_immediately(self):
        items, broker, runner = self.make_runner(strategies=1)
        order = entry_order(self.store, items[0]["id"])
        self.store.update_order(self.scope, order["order_ref"], "ACCEPTED", "9")
        broker.rows = [{"id": "9", "status": "Filled", "active": False,
                        "ref": order["order_ref"], "symbol": "TEST",
                        "side": "BUY", "quantity": "10", "filled": "10"}]
        self.assertFalse(runner.reconcile())
        self.assertFalse(self.store.control_state(self.scope)["global_halt"])
        # Execution arrives; next reconcile is healthy.
        broker.trades = [{"order_ref": order["order_ref"], "execution_id": "e1",
                          "conid": "100", "side": "BUY", "quantity": "10",
                          "price": "10", "commission": "1", "currency": "USD",
                          "executed_at": self.now}]
        broker.positions = {"100": "10"}
        self.assertTrue(runner.reconcile())

    def test_post_fill_cash_breach_terminates_all(self):
        items, broker, runner = self.make_runner(strategies=1)
        order = entry_order(self.store, items[0]["id"], quantity=95)
        self.store.update_order(self.scope, order["order_ref"], "ACCEPTED", "9")
        # Gap fill far beyond allocation: cash goes negative.
        self.store.record_fill(self.scope, order["order_ref"], "e1", "100",
                               "BUY", 95, "20", "1", "USD", self.now)
        broker.rows = [{"id": "9", "status": "Filled", "active": False,
                        "ref": order["order_ref"], "symbol": "TEST",
                        "side": "BUY", "quantity": "95", "filled": "95"}]
        broker.positions = {"100": "95"}
        runner.reconcile()
        control = self.store.control_state(self.scope)
        self.assertTrue(control["global_halt"])
        self.assertTrue(control.get("alert"))
        # Position remains exit-eligible.
        intent = self.store.begin_order(self.scope, items[0]["id"],
                                        "2026-03-03", "EXIT", "100",
                                        "NASDAQ.NMS", 95)
        self.assertTrue(intent["created"])


class DelayedQuoteTests(unittest.TestCase):
    def test_delayed_ticks_block_strategy_quote(self):
        from tests.test_tws_strategy import make_reader
        reader, session, client = make_reader("DU123", paper_execution_enabled=True)
        reader.strategy_contract("TEST", "USD")

        def delayed(req_id, requested, *args):
            attrs = type("A", (), {})()
            session.marketDataType(req_id, 3)
            session.tickPrice(req_id, 66, 99.0, attrs)
            session.tickPrice(req_id, 67, 101.0, attrs)
        client.reqMktData = delayed
        with self.assertRaises(Rejected):
            reader.quote("100")


class PoolLockTests(unittest.TestCase):
    def test_slow_request_does_not_block_logout(self):
        import threading
        from types import SimpleNamespace
        from rad.tenant import Lease, Slot, TenantPool
        closed = []
        broker = SimpleNamespace(account=None, submitted=False,
                                 close=lambda: closed.append(True))
        target = SimpleNamespace(engine=SimpleNamespace(broker=broker))
        slot = Slot(name="a",
                    prepare=lambda: target, release=lambda: None,
                    occupied=True)
        pool = TenantPool([slot])
        now = pool.clock()
        pool.leases["tok"] = Lease(slot, target, "csrf", now, now)
        entered, release = threading.Event(), threading.Event()

        def slow_request():
            with pool.access("tok"):
                entered.set()
                release.wait(30)
        thread = threading.Thread(target=slow_request)
        thread.start()
        self.assertTrue(entered.wait(30))
        # Logout must return immediately; close waits for the request.
        pool.logout("tok")
        self.assertEqual(closed, [])
        release.set()
        thread.join(30)
        self.assertEqual(closed, [True])
