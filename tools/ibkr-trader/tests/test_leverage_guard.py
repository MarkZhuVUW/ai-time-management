"""Pre-trade leverage/cash guard: no strategy order may use margin.

Mocked broker responses drive the real runner/store code paths for both
PAPER and LIVE modes.
"""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from rad.risk import Rejected
from rad.strategy_runner import StrategyRunner
from rad.strategy_store import StrategyStore
from rad.us_calendar import NY


class GuardBroker:
    def __init__(self, clock, paper=True):
        self.clock = clock
        self.paper = paper
        self.account = "DU123" if paper else "U123"
        self.rows = []
        self.trades = []
        self.contracts = {}
        self.positions = {}
        self.cancelled = []
        self.submitted = []
        # Margin account: buying power far exceeds cash; guard must ignore it.
        self.cash = {"USD": {"settled": "1000", "balance": "1000", "fx_nzd": "1",
                             "buying_power": "4000"}}
        self.max_order_nzd = "100000"
        self.ask = "10"
        self.snapshot_timestamp = None
        self.quote_timestamp = None

    def execution_enabled(self, mode):
        return True

    def ready(self):
        return None

    def orders(self):
        return list(self.rows)

    def strategy_trades(self):
        return list(self.trades)

    def snapshot(self):
        return {"timestamp": str(self.snapshot_timestamp if self.snapshot_timestamp is not None else self.clock()),
                "positions": dict(self.positions),
                "open_orders": [r for r in self.rows if r["active"]],
                "cash": self.cash, "max_order_nzd": self.max_order_nzd}

    def strategy_contract(self, symbol, currency):
        contract = {"conid": "100", "symbol": symbol, "currency": currency,
                    "listing_exchange": "NASDAQ.NMS"}
        self.contracts["100"] = contract
        return dict(contract)

    def quote(self, conid):
        return {"ask": self.ask, "bid": self.ask,
                "timestamp": str(self.quote_timestamp if self.quote_timestamp is not None else self.clock())}

    def submit_strategy_order(self, order):
        self.submitted.append(order)
        self.rows.append({"id": "123", "status": "Submitted", "active": True,
                          "ref": order["order_ref"], "symbol": order["symbol"],
                          "side": order["side"], "quantity": str(order["quantity"])})
        return [{"order_id": "123", "order_status": "Submitted"}]

    def cancel_strategy_order(self, order_id):
        self.cancelled.append(order_id)
        return {"msg": "Request was submitted"}


class LeverageGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = StrategyStore(Path(self.temp.name) / "s.sqlite3")
        self.now = datetime(2026, 3, 2, 15, 32, tzinfo=NY).timestamp()

    def make(self, paper=True, allocated="1000"):
        scope = "DU123" if paper else "U123"
        mode = "PAPER" if paper else "LIVE"
        strategy = self.store.create(scope, {"name": "T", "symbol": "TEST",
                                             "allocated_capital": allocated}, mode=mode)
        other = self.store.create(scope, {"name": "T2", "symbol": "TEST",
                                          "allocated_capital": allocated}, mode=mode)
        self.store.set_global_halt(scope, False, f"RESUME {mode} STRATEGIES", mode=mode)
        self.store.transition_strategy(scope, strategy["id"], "ENABLE")
        self.store.transition_strategy(scope, other["id"], "ENABLE")
        broker = GuardBroker(lambda: self.now, paper=paper)
        runner = StrategyRunner(self.store, broker, scope, clock=lambda: self.now, mode=mode)
        return scope, mode, strategy, other, broker, runner

    def assert_terminated(self, scope, broker):
        control = self.store.control_state(scope)
        self.assertTrue(control["global_halt"])
        self.assertTrue(control.get("alert"))
        self.assertTrue(all(s["status"] in {"HALTED", "DISABLED"} for s in self.store.list(scope)))
        events = [row["event"] for row in self.store.audit_history(scope)]
        self.assertIn("LEVERAGE_LIMIT_TERMINATED", events)

    def test_order_exactly_at_cash_limit_allowed(self):
        scope, mode, strategy, other, broker, runner = self.make()
        self.store.transition_strategy(scope, other["id"], "DISABLE")
        # quantity sized by runner so estimated cost incl. reserve <= cash.
        runner.run_once()
        self.assertEqual(len(broker.submitted), 1)
        qty = broker.submitted[0]["quantity"]
        self.assertLessEqual(qty * 10 * 1.05 + 1 + qty * 0.01, 1000)

    def test_one_cent_over_limit_terminates_all(self):
        for paper in (True, False):
            with self.subTest(paper=paper):
                self.setUp()
                scope, mode, strategy, other, broker, runner = self.make(paper=paper)
                contract = broker.strategy_contract("TEST", "USD")
                # 96 shares: 96*10*1.05 + 1 + 0.96 = 1009.96 > 1000 cash.
                with self.assertRaises(Rejected):
                    runner._submit(strategy, datetime(2026, 3, 2).date(), "ENTRY", contract, 96)
                self.assertEqual(broker.submitted, [])
                self.assert_terminated(scope, broker)

    def test_each_independent_cap_allows_exact_cost_and_rejects_one_cent_over(self):
        # Single share at ask 10 costs 11.51 including gap and commission
        # reserve. Each cap is the only binding one in its own scenario.
        for paper in (True, False):
            for limit in ("settled", "balance", "allocation", "nzd_order_cap"):
                for exact in (True, False):
                    with self.subTest(paper=paper, limit=limit, exact=exact):
                        self.setUp()
                        boundary = "11.51" if exact else "11.50"
                        scope, mode, strategy, other, broker, runner = self.make(
                            paper=paper, allocated=boundary if limit=="allocation" else "1000")
                        if limit in ("settled", "balance"):
                            broker.cash["USD"][limit] = boundary
                        elif limit == "nzd_order_cap":
                            broker.cash["USD"]["fx_nzd"] = "2"
                            broker.max_order_nzd = "23.02" if exact else "23.00"
                        contract = broker.strategy_contract("TEST", "USD")
                        if exact:
                            runner._submit(strategy, datetime(2026, 3, 2).date(), "ENTRY", contract, 1)
                            self.assertEqual(len(broker.submitted), 1)
                            self.assertFalse(self.store.control_state(scope)["global_halt"])
                        else:
                            with self.assertRaises(Rejected):
                                runner._submit(strategy, datetime(2026, 3, 2).date(), "ENTRY", contract, 1)
                            self.assertEqual(broker.submitted, [])
                            self.assert_terminated(scope, broker)

    def test_cross_currency_reservation_uses_positive_verified_fx_and_price(self):
        for fx, estimate in (("3", "10"), ("-3", "10"), ("0", "10"), ("3", None)):
            with self.subTest(fx=fx, estimate=estimate):
                self.setUp()
                scope, mode, strategy, other, broker, runner = self.make()
                third = self.store.create(scope, {"name": "Other currency", "symbol": "OTHER",
                                                  "currency": "EUR", "allocated_capital": "1000"}, mode=mode)
                self.store.transition_strategy(scope, third["id"], "ENABLE")
                broker.cash["USD"]["fx_nzd"] = "2"
                broker.cash["EUR"] = {"settled": "1000", "balance": "1000", "fx_nzd": fx}
                self.store.begin_order(scope, third["id"], "2026-03-02", "ENTRY",
                                       "200", "NASDAQ.NMS", 60, mode=mode, estimated_price=estimate)
                contract = broker.strategy_contract("TEST", "USD")
                # Valid FX converts the pending EUR reserve to >947 USD;
                # five additional shares then exceed the real cash limit.
                # Invalid FX or a missing independent price cannot reserve
                # negative or fabricated cash to get around the cap.
                with self.assertRaises(Rejected):
                    runner._submit(strategy, datetime(2026, 3, 2).date(), "ENTRY", contract, 5)
                self.assertEqual(broker.submitted, [])
                if fx == "3" and estimate:
                    self.assert_terminated(scope, broker)

    def test_margin_buying_power_never_used(self):
        scope, mode, strategy, other, broker, runner = self.make()
        contract = broker.strategy_contract("TEST", "USD")
        # Within 4000 buying power, beyond 1000 cash: must terminate, not submit.
        with self.assertRaises(Rejected):
            runner._submit(strategy, datetime(2026, 3, 2).date(), "ENTRY", contract, 200)
        self.assertEqual(broker.submitted, [])
        self.assert_terminated(scope, broker)

    def test_pending_orders_reserve_cash(self):
        scope, mode, strategy, other, broker, runner = self.make()
        contract = broker.strategy_contract("TEST", "USD")
        # Existing pending entry for the other strategy reserves most cash.
        intent = self.store.begin_order(scope, other["id"], "2026-03-02", "ENTRY",
                                        "100", "NASDAQ.NMS", 90, mode=mode)
        self.store.update_order(scope, intent["order"]["order_ref"], "ACCEPTED", "999")
        broker.rows.append({"id": "999", "status": "Submitted", "active": True,
                            "ref": intent["order"]["order_ref"], "symbol": "TEST",
                            "side": "BUY", "quantity": "90"})
        with self.assertRaises(Rejected):
            runner._submit(strategy, datetime(2026, 3, 2).date(), "ENTRY", contract, 10)
        self.assertEqual(broker.submitted, [])
        self.assert_terminated(scope, broker)
        self.assertIn("999", broker.cancelled)

    def test_stale_or_missing_cash_data_blocks_without_submit(self):
        for mutate in (
            lambda b: setattr(b, "snapshot_timestamp", self.now - 3600),
            lambda b: setattr(b, "quote_timestamp", self.now - 3600),
            lambda b: b.cash.update({"USD": {"fx_nzd": "1"}}),
            lambda b: b.cash.clear(),
        ):
            with self.subTest(mutate=mutate):
                self.setUp()
                scope, mode, strategy, other, broker, runner = self.make()
                mutate(broker)
                contract = broker.strategy_contract("TEST", "USD")
                with self.assertRaises(Rejected):
                    runner._submit(strategy, datetime(2026, 3, 2).date(), "ENTRY", contract, 1)
                self.assertEqual(broker.submitted, [])

    def test_sell_exceeding_position_blocked_and_terminates(self):
        scope, mode, strategy, other, broker, runner = self.make()
        contract = broker.strategy_contract("TEST", "USD")
        with self.assertRaises(Rejected):
            runner._submit(strategy, datetime(2026, 3, 2).date(), "EXIT", contract, 5)
        self.assertEqual(broker.submitted, [])
        self.assert_terminated(scope, broker)

    def test_explicit_start_in_each_mode_preserves_stopped_peer_and_cap(self):
        for paper in (True, False):
            with self.subTest(paper=paper):
                scope, mode, strategy, peer, broker, runner = self.make(paper=paper)
                runner.set_global_halt(True)
                runner.transition_strategy(strategy["id"], "START")
                statuses = {r["id"]:r["status"] for r in self.store.list(scope)}
                self.assertEqual(statuses, {strategy["id"]:"ENABLED",peer["id"]:"HALTED"})
                self.assertEqual(broker.submitted, [])
                contract = broker.strategy_contract("TEST","USD")
                with self.assertRaises(Rejected):
                    runner._submit(strategy, datetime(2026,3,2).date(), "ENTRY", contract, 200)
                self.assert_terminated(scope, broker)
                self.assertEqual(broker.submitted, [])

    def test_resume_requires_confirmation_phrase(self):
        scope, mode, strategy, other, broker, runner = self.make()
        contract = broker.strategy_contract("TEST", "USD")
        with self.assertRaises(Rejected):
            runner._submit(strategy, datetime(2026, 3, 2).date(), "ENTRY", contract, 200)
        with self.assertRaises(Rejected):
            self.store.set_global_halt(scope, False, "yes", mode=mode)
        self.assertTrue(self.store.control_state(scope)["global_halt"])
        state = self.store.set_global_halt(scope, False, "RESUME PAPER STRATEGIES", mode=mode)
        self.assertFalse(state["global_halt"])
        self.assertFalse(state.get("alert"))
        # Strategies stay stopped (HALTED/DISABLED) until owner resumes; HALTED keeps open positions exit-eligible.
        self.assertTrue(all(s["status"] in {"HALTED", "DISABLED"} for s in self.store.list(scope)))


if __name__ == "__main__":
    unittest.main()
