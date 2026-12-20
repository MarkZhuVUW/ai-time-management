from datetime import datetime
from pathlib import Path
import tempfile
import unittest

from rad.risk import Rejected
from rad.strategy_runner import StrategyRunner
from rad.strategy_store import StrategyStore
from rad.us_calendar import NY


class PaperBroker:
    paper = True
    strategy_execution_enabled = True

    def __init__(self, clock):
        self.clock = clock
        self.rows = []
        self.trades = []
        self.contracts = {}
        self.positions = {}
        self.fail_submission = False

    def ready(self):
        return None

    def orders(self):
        return list(self.rows)

    def strategy_trades(self):
        if any(fill["conid"] not in self.contracts for fill in self.trades):
            raise Rejected("trade contract is not loaded")
        return list(self.trades)

    def snapshot(self):
        return {
            "positions": dict(self.positions),
            "open_orders": [row for row in self.rows if row["active"]],
            "cash": {"USD": {"settled": "1000", "fx_nzd": "1.5"}},
            "max_order_nzd": "1500",
        }

    def strategy_contract(self, symbol, currency):
        self.contracts["100"] = {
            "conid": "100", "symbol": symbol, "currency": currency,
            "listing_exchange": "NASDAQ.NMS",
        }
        return {
            "conid": "100", "symbol": symbol, "currency": currency,
            "listing_exchange": "NASDAQ.NMS",
        }

    def quote(self, conid):
        return {"ask": "10"}

    def submit_strategy_order(self, order):
        if self.fail_submission:
            raise Rejected("synthetic transport failure")
        self.rows.append({
            "id": "123", "status": "Submitted", "active": True, "ref": order["order_ref"],
            "symbol": order["symbol"], "side": order["side"], "quantity": str(order["quantity"]),
        })
        return [{"order_id": "123", "order_status": "Submitted"}]

    def cancel_strategy_order(self, order_id):
        return {"msg": "Request was submitted"}


class StrategyRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = StrategyStore(Path(self.temp.name) / "strategies.sqlite3")
        self.scope = "paper-owner"
        self.strategy = self.store.create(
            self.scope, {"name": "Test", "symbol": "TEST", "allocated_capital": "1000"}
        )
        self.store.set_global_halt(self.scope, False, "RESUME PAPER STRATEGIES")
        self.store.transition_strategy(self.scope, self.strategy["id"], "ENABLE")
        self.now = datetime(2026, 3, 2, 15, 32, tzinfo=NY).timestamp()
        self.broker = PaperBroker(lambda: self.now)
        self.runner = StrategyRunner(self.store, self.broker, self.scope, clock=lambda: self.now)

    def test_submits_one_bounded_paper_entry_and_reconciles_it(self):
        self.runner.run_once()
        order = self.store.order_history(self.scope, self.strategy["id"])[0]
        self.assertEqual(order["status"], "ACCEPTED")
        self.assertEqual(order["side"], "BUY")
        self.assertLessEqual(order["quantity"] * 10.5, 1000)
        self.assertEqual(len(self.broker.rows), 1)

        self.runner.run_once()
        self.assertEqual(len(self.broker.rows), 1)

    def test_uncertain_submission_is_halted_and_never_blindly_retried(self):
        self.broker.fail_submission = True
        with self.assertRaises(Rejected):
            self.runner.run_once()
        order = self.store.order_history(self.scope, self.strategy["id"])[0]
        self.assertEqual(order["status"], "SUBMISSION_UNKNOWN")
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])

        restarted = StrategyRunner(
            self.store, self.broker, self.scope, clock=lambda: self.now
        )
        self.assertFalse(restarted.reconcile())
        self.assertEqual(len(self.broker.rows), 0)

    def test_malformed_broker_state_persists_global_halt(self):
        self.broker.rows = [None]
        with self.assertRaises(AttributeError):
            self.runner.reconcile()
        self.assertTrue(self.store.control_state(self.scope)["global_halt"])

    def test_restart_revalidates_contracts_for_persisted_orders_before_fills(self):
        intent = self.store.begin_order(
            self.scope, self.strategy["id"], "2026-03-02", "ENTRY", "100",
            "NASDAQ.NMS", 2,
        )
        self.store.update_order(self.scope, intent["order"]["order_ref"], "ACCEPTED", "123")
        self.assertFalse(self.runner.reconcile())
        self.assertIn("100", self.broker.contracts)

    def test_last_supported_market_day_cannot_open_an_unexitable_position(self):
        self.now = datetime(2028, 12, 29, 15, 32, tzinfo=NY).timestamp()
        self.runner.run_once()
        self.assertEqual(self.broker.rows, [])
        self.assertEqual(self.store.order_history(self.scope, self.strategy["id"]), [])
