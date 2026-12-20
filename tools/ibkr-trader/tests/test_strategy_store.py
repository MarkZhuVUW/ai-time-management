from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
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

    def test_refuses_symlink_database(self):
        with patch("rad.strategy_store.Path.is_symlink", return_value=True):
            with self.assertRaises(Rejected):
                StrategyStore(self.path)


if __name__ == "__main__":
    unittest.main()
