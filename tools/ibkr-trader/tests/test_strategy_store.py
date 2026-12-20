from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
