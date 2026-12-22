from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from decimal import Decimal
from unittest.mock import patch

from rad.risk import Rejected
from rad.strategy_store import StrategyStore


def config(index):
    return {"name": "Strategy " + str(index), "symbol": "MU"}


class StrategyStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "private" / "strategies.sqlite3"
        self.store = StrategyStore(self.path, clock=lambda: 100)

    def enable_strategy(self, scope, strategy_id):
        self.store.set_global_halt(scope, False, "RESUME PAPER STRATEGIES")
        self.store.transition_strategy(scope, strategy_id, "ENABLE")

    def test_halt_reason_preserves_first_trigger_and_resets_on_resume(self):
        scope = "synthetic-owner"
        self.assertEqual(self.store.control_state(scope)["halt_reason"], "not_armed")
        self.store.set_global_halt(scope, False, "RESUME PAPER STRATEGIES")
        self.store.clock = lambda: 200
        self.store.set_global_halt(scope, True, reason="reconciliation_error")
        self.store.clock = lambda: 300
        self.store.set_global_halt(scope, True, reason="manual_stop")
        persisted = StrategyStore(self.path).control_state(scope)
        self.assertEqual((persisted["halt_reason"], persisted["halted_at"]), ("reconciliation_error", 200))
        self.assertIsNone(persisted["alert"])
        self.assertEqual(self.store.control_state("another-owner")["halt_reason"], "not_armed")
        self.store.set_global_halt(scope, False, "RESUME PAPER STRATEGIES")
        self.assertIsNone(self.store.control_state(scope)["halt_reason"])
        self.store.clock = lambda: 400
        self.store.terminate_all(scope)
        self.assertEqual(self.store.control_state(scope)["halt_reason"], "leverage_limit")
        self.assertEqual(self.store.control_state(scope)["halted_at"], 400)

    def test_historical_halt_does_not_invent_reason(self):
        scope = "synthetic-legacy"
        self.store.set_global_halt(scope, True)
        with self.store._connection() as connection:
            connection.execute("UPDATE strategy_audit SET details=? WHERE event='GLOBAL_HALT'", ('{"global_halt":true}',))
        self.assertEqual(self.store.control_state(scope)["halt_reason"], "unknown")
        self.assertEqual(self.store.control_state(scope)["halted_at"], 100)

    def test_create_persists_disabled_config_and_initial_capital(self):
        item = self.store.create("synthetic-owner", config(1))
        self.assertEqual(item["status"], "DISABLED")
        self.assertEqual(item["trading_mode"], "PAPER")
        self.assertEqual(
            self.store.capital_events("synthetic-owner", item["id"]),
            [{"type": "ALLOCATION", "amount": "1000"}],
        )
        self.assertEqual(StrategyStore(self.path).list("synthetic-owner"), [item])
        self.assertEqual(self.store.list("another-owner"), [])

    def test_create_limit_is_atomic_under_concurrent_requests(self):
        def create(index):
            try:
                self.store.create("same-owner", config(index))
                return "created"
            except Rejected:
                return "rejected"

        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(create, range(12)))
        self.assertEqual(results.count("created"), 10)
        self.assertEqual(results.count("rejected"), 2)
        self.assertEqual(len(self.store.list("same-owner")), 10)

    def test_archive_preserves_history_and_releases_capacity(self):
        item = self.store.create("owner", config(1))
        self.assertEqual(self.store.archive("owner", item["id"])["status"], "ARCHIVED")
        self.assertEqual(self.store.list("owner"), [])
        self.assertEqual(self.store.list("owner", include_archived=True)[0]["id"], item["id"])
        self.assertEqual(
            self.store.capital_events("owner", item["id"]),
            [{"type": "ALLOCATION", "amount": "1000"}],
        )

    def test_update_and_archive_are_scoped_to_owner(self):
        item = self.store.create("owner-a", config(1))
        with self.assertRaises(Rejected):
            self.store.update("owner-b", item["id"], {"name": "Changed", "symbol": "MU"})
        with self.assertRaises(Rejected):
            self.store.archive("owner-b", item["id"])
        with self.assertRaises(Rejected):
            self.store.update(
                "owner-a", item["id"], {"name": "Changed", "symbol": "MU", "allocated_capital": "1500"}
            )
        updated = self.store.update("owner-a", item["id"], {"name": "Changed", "symbol": "NVDA"})
        self.assertEqual(updated["name"], "Changed")
        self.assertEqual(updated["symbol"], "NVDA")

    def test_capital_events_and_transfers_are_atomic_and_currency_scoped(self):
        source = self.store.create("owner", config(1))
        target = self.store.create("owner", config(2))
        transfer = self.store.record_capital_event(
            "owner", source["id"], "TRANSFER", "125.50", target["id"]
        )
        self.assertEqual(transfer["type"], "TRANSFER")
        source_events = self.store.capital_events("owner", source["id"])
        target_events = self.store.capital_events("owner", target["id"])
        self.assertEqual(source_events[-1]["type"], "TRANSFER_OUT")
        self.assertEqual(target_events[-1]["type"], "TRANSFER_IN")
        self.assertEqual(source_events[-1]["transfer_id"], target_events[-1]["transfer_id"])

        self.store.record_capital_event("owner", source["id"], "WITHDRAWAL", "874.50")
        with self.assertRaises(Rejected):
            self.store.record_capital_event("owner", source["id"], "WITHDRAWAL", "0.01")
        with self.assertRaises(Rejected):
            self.store.record_capital_event("owner", source["id"], "TRANSFER", "1", target["id"])
        with self.assertRaises(Rejected):
            self.store.record_capital_event("other-owner", source["id"], "ALLOCATION", "10")

        euro = self.store.create("owner", {**config(3), "currency": "EUR"})
        with self.assertRaises(Rejected):
            self.store.record_capital_event("owner", source["id"], "TRANSFER", "1", euro["id"])

    def test_capital_changes_require_disabled_flat_strategy_and_cent_precision(self):
        item = self.store.create("owner", config(1))
        with self.assertRaises(Rejected):
            self.store.record_capital_event("owner", item["id"], "ALLOCATION", "0.001")
        with self.assertRaises(Rejected):
            self.store.record_capital_event("owner", item["id"], "MYSTERY", "1")
        with self.assertRaises(Rejected):
            self.store.record_capital_event("owner", item["id"], "ALLOCATION", "10", item["id"])
        with self.assertRaises(Rejected):
            self.store.record_capital_event("owner", item["id"], "TRANSFER", "10")

    def test_refuses_symlink_database(self):
        with patch("rad.strategy_store.Path.is_symlink", return_value=True):
            with self.assertRaises(Rejected):
                StrategyStore(self.path)

    def test_existing_database_is_migrated_for_transfer_pairs(self):
        legacy_path = Path(self.temp.name) / "legacy.sqlite3"
        connection = sqlite3.connect(legacy_path)
        try:
            connection.executescript("""
                CREATE TABLE strategies (
                    id TEXT PRIMARY KEY, scope_hash TEXT NOT NULL, config TEXT NOT NULL,
                    status TEXT NOT NULL, position_quantity TEXT NOT NULL DEFAULT '0',
                    unresolved_orders INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL,
                    updated_at REAL NOT NULL, archived_at REAL
                );
                CREATE TABLE capital_events (
                    id TEXT PRIMARY KEY, strategy_id TEXT NOT NULL REFERENCES strategies(id),
                    scope_hash TEXT NOT NULL, type TEXT NOT NULL, amount TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
            """)
        finally:
            connection.close()
        if os.name == "posix":
            os.chmod(legacy_path, 0o600)
        StrategyStore(legacy_path)
        connection = sqlite3.connect(legacy_path)
        try:
            columns = {row[1] for row in connection.execute("PRAGMA table_info(capital_events)")}
        finally:
            connection.close()
        self.assertIn("transfer_id", columns)

    def test_strategy_order_intent_is_idempotent_and_fills_are_fee_aware(self):
        item = self.store.create("owner", config(1))
        with self.assertRaises(Rejected):
            self.store.begin_order("owner", item["id"], "2026-12-21", "ENTRY", "100", "NASDAQ.NMS", 10)
        self.enable_strategy("owner", item["id"])

        entry = self.store.begin_order("owner", item["id"], "2026-12-21", "ENTRY", "100", "NASDAQ.NMS", 10)
        self.assertTrue(entry["created"])
        self.assertEqual(
            (entry["order"]["side"], entry["order"]["order_type"], entry["order"]["tif"],
             entry["order"]["status"]),
            ("BUY", "MOC", "DAY", "INTENT"),
        )
        self.assertEqual(self.store.begin_order(
            "owner", item["id"], "2026-12-21", "ENTRY", "100", "NASDAQ.NMS", 10
        )["created"], False)
        with self.assertRaises(Rejected):
            self.store.begin_order("owner", item["id"], "2026-12-21", "ENTRY", "100", "NASDAQ.NMS", 11)
        with self.assertRaises(Rejected):
            self.store.update_order("different-owner", entry["order"]["order_ref"], "ACCEPTED", "123")

        self.store.update_order("owner", entry["order"]["order_ref"], "ACCEPTED", "123")
        first_fill = self.store.record_fill(
            "owner", entry["order"]["order_ref"], "exec-1", "100", "BUY", 4, "100", "1", "USD", 90
        )
        self.assertEqual(first_fill, {
            "duplicate": False, "quantity": 4, "average_cost": "100.25",
            "realized_pnl": "0", "total_fees": "1",
        })
        self.assertTrue(self.store.record_fill(
            "owner", entry["order"]["order_ref"], "exec-1", "100", "BUY", 4, "100", "1", "USD", 90
        )["duplicate"])
        with self.assertRaises(Rejected):
            self.store.record_fill(
                "owner", entry["order"]["order_ref"], "exec-1", "100", "BUY", 4, "101", "1", "USD", 90
            )
        completed_entry = self.store.record_fill(
            "owner", entry["order"]["order_ref"], "exec-2", "100", "BUY", 6, "110", "1", "USD", 91
        )
        self.assertEqual(Decimal(completed_entry["average_cost"]), Decimal("106.2"))
        self.assertEqual(self.store.position("owner", item["id"])["quantity"], 10)
        entry_record = self.store.order_history("owner", item["id"])[0]
        self.assertEqual((entry_record["filled_quantity"], entry_record["average_fill_price"], entry_record["status"]),
                         (10, "106", "FILLED"))
        with self.assertRaises(Rejected):
            self.store.update_order("owner", entry["order"]["order_ref"], "ACCEPTED", "123")

        exit_order = self.store.begin_order("owner", item["id"], "2026-12-22", "EXIT", "100", "NASDAQ.NMS", 10)
        self.assertEqual(
            (exit_order["order"]["side"], exit_order["order"]["order_type"], exit_order["order"]["tif"]),
            ("SELL", "MKT", "OPG"),
        )
        with self.assertRaises(Rejected):
            self.store.begin_order("owner", item["id"], "2026-12-22", "EXIT", "100", "NASDAQ.NMS", 11)
        self.store.update_order("owner", exit_order["order"]["order_ref"], "ACCEPTED", "124")
        closed = self.store.record_fill(
            "owner", exit_order["order"]["order_ref"], "exec-3", "100", "SELL", 10, "120", "1", "USD", 92
        )
        self.assertEqual(closed["quantity"], 0)
        self.assertEqual(Decimal(closed["realized_pnl"]), Decimal("137"))
        self.assertEqual(closed["total_fees"], "3")
        self.assertEqual(self.store.position("owner", item["id"])["average_cost"], "0")

    def test_unknown_order_cannot_be_resubmitted_and_late_cancel_fill_is_recorded_once(self):
        item = self.store.create("owner", config(1))
        self.enable_strategy("owner", item["id"])
        intent = self.store.begin_order("owner", item["id"], "2026-12-21", "ENTRY", "100", "NASDAQ.NMS", 2)
        ref = intent["order"]["order_ref"]
        self.store.update_order("owner", ref, "SUBMISSION_UNKNOWN")
        replay = self.store.begin_order("owner", item["id"], "2026-12-21", "ENTRY", "100", "NASDAQ.NMS", 2)
        self.assertFalse(replay["created"])
        self.assertEqual(replay["order"]["status"], "SUBMISSION_UNKNOWN")
        self.store.update_order("owner", ref, "ACCEPTED", "123")
        self.store.update_order("owner", ref, "CANCEL_PENDING", "123")
        self.store.record_fill("owner", ref, "exec-1", "100", "BUY", 1, "100", "0", "USD", 90)
        self.assertEqual(self.store.order_history("owner", item["id"])[0]["status"], "CANCEL_PENDING")
        self.store.update_order("owner", ref, "CANCELLED", "123")
        self.store.record_fill("owner", ref, "exec-2", "100", "BUY", 1, "101", "0", "USD", 91)
        # Cancel lost the race with execution: fully filled order is FILLED,
        # otherwise reconciliation can never turn healthy again.
        self.assertEqual(self.store.order_history("owner", item["id"])[0]["status"], "FILLED")
        self.assertEqual(self.store.position("owner", item["id"])["quantity"], 2)
        with self.assertRaises(Rejected):
            self.store.record_fill("owner", ref, "exec-3", "100", "SELL", 1, "99", "0", "USD", 92)

    def test_cash_balance_includes_capital_events_and_realized_fees(self):
        item = self.store.create("owner", config(1))
        self.enable_strategy("owner", item["id"])
        order = self.store.begin_order(
            "owner", item["id"], "2026-03-02", "ENTRY", "123", "NASDAQ.NMS", 2
        )["order"]
        self.store.update_order("owner", order["order_ref"], "ACCEPTED", "12345")
        self.store.record_fill(
            "owner", order["order_ref"], "execution-buy", "123", "BUY", 2,
            "100", "1", "USD", "1000",
        )
        self.assertEqual(self.store.cash_balance("owner", item["id"]), "799")
        financial = self.store.financial_state("owner", item["id"])
        self.assertEqual(financial["cash_balance"], "799")
        self.assertEqual(financial["position"]["quantity"], 2)
        self.assertEqual(financial["capital_events"], [{"type": "ALLOCATION", "amount": "1000"}])

    def test_performance_snapshots_are_consistent_deduplicated_and_owner_scoped(self):
        item = self.store.create("owner", config(1))
        snapshot = {
            "date": "2026-03-02", "as_of": "1000", "cash_balance": "1000",
            "position_market_value": "0", "equity": "1000",
            "net_allocated_capital": "1000", "net_pnl": "0",
            "capital_return": "0", "mark_price": None,
        }
        self.store.record_performance_snapshot("owner", item["id"], snapshot)
        updated = {**snapshot, "as_of": "1001", "cash_balance": "990",
                   "equity": "990", "net_pnl": "-10", "capital_return": "-1"}
        self.store.record_performance_snapshot("owner", item["id"], updated)
        self.assertEqual(len(self.store.performance_history("owner", item["id"])), 1)
        with self.assertRaises(Rejected):
            self.store.performance_history("other-owner", item["id"])
        with self.assertRaises(Rejected):
            self.store.record_performance_snapshot(
                "owner", item["id"], {**snapshot, "equity": "999"}
            )

    def test_strategy_lifecycle_global_emergency_stop_and_audit(self):
        item = self.store.create("owner", config(1))
        with self.assertRaises(Rejected):
            self.store.transition_strategy("owner", item["id"], "ENABLE")
        with self.assertRaises(Rejected):
            self.store.set_global_halt("owner", False, "yes")
        self.store.set_global_halt("owner", False, "RESUME PAPER STRATEGIES")
        self.assertEqual(self.store.transition_strategy("owner", item["id"], "ENABLE")["status"], "ENABLED")
        with self.assertRaises(Rejected):
            self.store.archive("owner", item["id"])
        self.assertEqual(self.store.transition_strategy("owner", item["id"], "PAUSE")["status"], "PAUSED")
        with self.assertRaises(Rejected):
            self.store.begin_order("owner", item["id"], "2026-12-21", "ENTRY", "100", "NASDAQ.NMS", 1)
        self.assertEqual(self.store.transition_strategy("owner", item["id"], "RESUME")["status"], "ENABLED")
        intent = self.store.begin_order(
            "owner", item["id"], "2026-12-21", "ENTRY", "100", "NASDAQ.NMS", 1
        )["order"]
        self.store.set_global_halt("owner", True)
        self.assertEqual(self.store.control_state("owner")["global_halt"], True)
        self.assertEqual(self.store.list("owner")[0]["status"], "HALTED")
        with self.assertRaises(Rejected):
            self.store.transition_strategy("owner", item["id"], "RESUME")
        with self.assertRaises(Rejected):
            self.store.begin_order("owner", item["id"], "2026-12-22", "ENTRY", "100", "NASDAQ.NMS", 1)
        self.store.update_order("owner", intent["order_ref"], "ACCEPTED", "123")
        self.store.update_order("owner", intent["order_ref"], "CANCEL_PENDING", "123")
        self.store.update_order("owner", intent["order_ref"], "CANCELLED", "123")
        with self.assertRaises(Rejected):
            self.store.transition_strategy("owner", item["id"], "RESUME")
        self.store.set_global_halt("owner", False, "RESUME PAPER STRATEGIES")
        self.assertEqual(self.store.list("owner")[0]["status"], "HALTED")
        self.assertEqual(self.store.transition_strategy("owner", item["id"], "RESUME")["status"], "ENABLED")
        self.assertEqual(self.store.transition_strategy("owner", item["id"], "DISABLE")["status"], "DISABLED")
        self.assertEqual(self.store.archive("owner", item["id"])["status"], "ARCHIVED")
        audit = self.store.audit_history("owner", item["id"])
        self.assertEqual([event["event"] for event in audit].count("LIFECYCLE"), 5)
        with self.assertRaises(Rejected):
            self.store.audit_history("other-owner", item["id"])


    def test_store_rejects_malformed_scope_orders_fills_and_snapshots(self):
        item = self.store.create("owner", config(1))
        for bad_scope in ("", None, 7, "x" * 257):
            with self.subTest(scope=bad_scope), self.assertRaises(Rejected):
                self.store.list(bad_scope)
        with self.assertRaises(Rejected):
            self.store.set_global_halt("owner", "yes")
        with self.assertRaises(Rejected):
            self.store.transition_strategy("owner", item["id"], "EXPLODE")
        with self.assertRaises(Rejected):
            self.store.transition_strategy("owner", "missing", "DISABLE")
        with self.assertRaises(Rejected):
            self.store.capital_events("owner", "missing")
        with self.assertRaises(Rejected):
            self.store.fill_history("owner", "missing")
        with self.assertRaises(Rejected):
            self.store.order_history("owner", "missing")
        self.assertEqual(self.store.position("owner", "missing")["quantity"], 0)

        self.enable_strategy("owner", item["id"])
        for args in (
            ("owner", item["id"], "2026-13-02", "ENTRY", "100", "NASDAQ.NMS", 1),
            ("owner", item["id"], "2026-03-02", "HOLD", "100", "NASDAQ.NMS", 1),
            ("owner", item["id"], "2026-03-02", "ENTRY", "abc", "NASDAQ.NMS", 1),
            ("owner", item["id"], "2026-03-02", "ENTRY", "100", "NYSE", 1),
            ("owner", item["id"], "2026-03-02", "ENTRY", "100", "NASDAQ.NMS", 0),
            ("owner", item["id"], "2026-03-02", "ENTRY", "100", "NASDAQ.NMS", "1.5"),
            ("owner", "missing", "2026-03-02", "ENTRY", "100", "NASDAQ.NMS", 1),
            ("owner", item["id"], "2026-03-02", "EXIT", "100", "NASDAQ.NMS", 1),
        ):
            with self.subTest(args=args), self.assertRaises(Rejected):
                self.store.begin_order(*args)

        order = self.store.begin_order(
            "owner", item["id"], "2026-03-02", "ENTRY", "100", "NASDAQ.NMS", 2
        )["order"]
        ref = order["order_ref"]
        self.assertIn("created_at", order)
        for args in (
            ("owner", "bad-ref", "ACCEPTED", "123"),
            ("owner", ref, "EXPLODED", "123"),
            ("owner", ref, "ACCEPTED", "not-digits"),
            ("owner", "rad-strat-" + "0" * 40, "ACCEPTED", "123"),
        ):
            with self.subTest(args=args), self.assertRaises(Rejected):
                self.store.update_order(*args)
        self.store.update_order("owner", ref, "ACCEPTED", "123")
        with self.assertRaises(Rejected):
            self.store.update_order("owner", ref, "CANCEL_PENDING", "124")

        fill_args = ("owner", ref, "exec-1", "100", "BUY", 1, "10", "1", "USD", 90)
        for index, bad in (
            (1, "bad-ref"), (2, "bad id!"), (3, "abc"), (4, "HOLD"),
            (5, 0), (6, "0"), (7, "-1"), (8, "US"), (9, 0),
        ):
            args = list(fill_args)
            args[index] = bad
            with self.subTest(args=args), self.assertRaises(Rejected):
                self.store.record_fill(*args)
        with self.assertRaises(Rejected):  # conid/side/currency mismatch
            self.store.record_fill("owner", ref, "exec-2", "200", "BUY", 1, "10", "1", "USD", 90)
        with self.assertRaises(Rejected):  # exceeds order quantity
            self.store.record_fill("owner", ref, "exec-3", "100", "BUY", 3, "10", "1", "USD", 90)
        with self.assertRaises(Rejected):  # unknown order
            self.store.record_fill(
                "owner", "rad-strat-" + "1" * 40, "exec-4", "100", "BUY", 1, "10", "1", "USD", 90)

        snapshot = {
            "date": "2026-03-02", "as_of": "1000", "cash_balance": "1000",
            "position_market_value": "0", "equity": "1000",
            "net_allocated_capital": "1000", "net_pnl": "0",
            "capital_return": "0", "mark_price": None,
        }
        for changes in (
            {"date": "2026-13-02"}, {"as_of": "0"}, {"cash_balance": "-1"},
            {"equity": "1001"}, {"net_pnl": "5"}, {"capital_return": "5"},
            {"mark_price": "-1"}, {"extra": "field"},
        ):
            with self.subTest(changes=changes), self.assertRaises(Rejected):
                self.store.record_performance_snapshot(
                    "owner", item["id"], {**snapshot, **changes})
        with self.assertRaises(Rejected):
            self.store.record_performance_snapshot("owner", "missing", snapshot)

    def test_store_rejects_unsafe_database_permissions(self):
        if os.name != "posix":
            self.skipTest("POSIX permissions only")
        loose = Path(self.temp.name) / "loose.sqlite3"
        loose.touch(mode=0o644)
        os.chmod(loose, 0o644)
        with self.assertRaises(Rejected):
            StrategyStore(loose)


if __name__ == "__main__":
    unittest.main()
