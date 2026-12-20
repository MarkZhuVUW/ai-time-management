import unittest
from decimal import Decimal

from rad.risk import Rejected
from rad.strategy_accounting import (
    aggregate_performance,
    capital_return,
    ensure_strategy_capacity,
    net_allocated_capital,
    strategy_equity,
    strategy_net_pnl,
    strategy_performance,
    validate_strategy_config,
)


class StrategyAccountingTests(unittest.TestCase):
    def test_config_normalizes_defaults_and_never_enables_live_trading(self):
        config = validate_strategy_config({"name": "  MU overnight ", "symbol": "MU"})
        self.assertEqual(config["name"], "MU overnight")
        self.assertEqual(config["allocated_capital"], "1000")
        self.assertEqual(config["trading_mode"], "PAPER")
        self.assertFalse(config["enabled"])
        self.assertEqual(config["entry_order"], "MOC")
        self.assertEqual(config["exit_order"], "MOO")

    def test_config_accepts_live_mode_but_rejects_unknown_mode(self):
        config = validate_strategy_config(
            {"name": "test", "symbol": "MU", "trading_mode": "LIVE"})
        self.assertEqual(config["trading_mode"], "LIVE")
        self.assertFalse(config["enabled"])

    def test_config_rejects_bad_symbols_orders_margin_and_live_mode(self):
        for changes in (
            {"symbol": "mu"}, {"symbol": "MU;DROP"}, {"entry_order": "LMT"},
            {"exit_order": "MOC"}, {"allow_margin": True}, {"trading_mode": "DEMO"},
            {"enabled": 1}, {"enabled": True}, {"unknown": "value"}, {"allocated_capital": "1.001"},
            {"trading_days": [["MONDAY"]]},
        ):
            with self.subTest(changes=changes), self.assertRaises(Rejected):
                validate_strategy_config({"name": "test", "symbol": "MU", **changes})

    def test_config_rejects_non_object_name_type_exchange_currency_and_days(self):
        with self.assertRaises(Rejected):
            validate_strategy_config("not-a-config")
        for changes in (
            {"name": "  "}, {"name": "x" * 65}, {"name": "bad\x01name"},
            {"type": "INTRADAY"}, {"exchange": "nasdaq"}, {"exchange": 7},
            {"currency": "US"}, {"currency": "usd"}, {"currency": 840},
            {"trading_days": ["MONDAY", "MONDAY"]},
            {"trading_days": ["SATURDAY"]}, {"trading_days": []},
        ):
            with self.subTest(changes=changes), self.assertRaises(Rejected):
                validate_strategy_config({"name": "test", "symbol": "MU", **changes})

    def test_capacity_rejects_malformed_strategy_lists(self):
        with self.assertRaises(Rejected):
            ensure_strategy_capacity("not-a-list")
        with self.assertRaises(Rejected):
            ensure_strategy_capacity([{"status": "DISABLED"}, "not-a-row"])
        with self.assertRaises(Rejected):
            net_allocated_capital("not-events")

    def test_limit_counts_disabled_and_paused_but_not_archived(self):
        strategies = [{"id": str(i), "status": "DISABLED"} for i in range(10)]
        strategies.append({"id": "archived", "status": "ARCHIVED"})
        with self.assertRaises(Rejected):
            ensure_strategy_capacity(strategies)
        self.assertEqual(ensure_strategy_capacity(strategies, replacing_id="0"), 1)
        self.assertEqual(ensure_strategy_capacity(strategies[1:]), 1)

    def test_allocations_withdrawals_and_transfers_define_principal(self):
        events = [
            {"type": "ALLOCATION", "amount": "1000"},
            {"type": "ALLOCATION", "amount": "500"},
            {"type": "WITHDRAWAL", "amount": "100"},
            {"type": "TRANSFER_OUT", "amount": "250"},
        ]
        self.assertEqual(net_allocated_capital(events), Decimal("1150"))
        target = [{"type": "TRANSFER_IN", "amount": "250"}]
        self.assertEqual(net_allocated_capital(events) + net_allocated_capital(target), Decimal("1400"))
        with self.assertRaises(Rejected):
            net_allocated_capital([{"type": "PROFIT", "amount": "100"}])

    def test_equity_and_return_use_capital_once(self):
        self.assertEqual(strategy_equity("950", "150"), Decimal("1100"))
        self.assertEqual(strategy_net_pnl("1100", "1000"), Decimal("100"))
        self.assertEqual(capital_return("100", "1000"), Decimal("10"))
        self.assertIsNone(capital_return("100", "0"))
        self.assertIsNone(capital_return("100", "-1"))
        self.assertEqual(
            strategy_performance("1090", "10", [{"type": "ALLOCATION", "amount": "1000"}])["capital_return"],
            Decimal("10"),
        )
        with self.assertRaises(Rejected):
            strategy_equity("-1", "0")

    def test_combined_return_is_weighted_and_paper_live_are_separate(self):
        rows = [
            {"trading_mode": "PAPER", "currency": "USD", "net_allocated_capital": "1000", "equity": "1100"},
            {"trading_mode": "PAPER", "currency": "USD", "net_allocated_capital": "2000", "equity": "2400"},
            {"trading_mode": "PAPER", "currency": "USD", "net_allocated_capital": "7000", "equity": "6650"},
            {"trading_mode": "LIVE", "currency": "USD", "net_allocated_capital": "100", "equity": "200"},
        ]
        result = aggregate_performance(rows, "PAPER", "USD")
        self.assertEqual(result["net_allocated_capital"], Decimal("10000"))
        self.assertEqual(result["net_pnl"], Decimal("150"))
        self.assertEqual(result["capital_return"], Decimal("1.5"))
        self.assertEqual(result["strategy_count"], 3)
        self.assertEqual(aggregate_performance([], "PAPER", "USD")["capital_return"], None)

    def test_combined_return_rejects_invalid_mode_or_currency(self):
        for mode, currency in (("paper", "USD"), ("PAPER", "US"), ("PAPER", "USD")):
            rows = [{"trading_mode": "MIXED", "currency": "USD", "net_allocated_capital": "1", "equity": "1"}]
            with self.subTest(mode=mode, currency=currency), self.assertRaises(Rejected):
                aggregate_performance(rows, mode, currency)


if __name__ == "__main__":
    unittest.main()
