from datetime import date
import unittest
from zoneinfo import ZoneInfo

from rad.risk import Rejected
from rad.strategy_calendar import next_exit_day, order_window, strategy_days, window_state


NY = ZoneInfo("America/New_York")


class StrategyCalendarTests(unittest.TestCase):
    def test_entry_windows_use_conservative_cutoffs_and_skip_early_close(self):
        regular_start, regular_deadline = order_window("ENTRY", date(2026, 12, 21))
        self.assertEqual((regular_start.hour, regular_start.minute), (15, 30))
        self.assertEqual((regular_deadline.hour, regular_deadline.minute), (15, 40))

        self.assertIsNone(order_window("ENTRY", date(2026, 12, 24)))

    def test_exit_windows_and_scheduler_fail_closed_around_dst_and_deadline(self):
        day = date(2026, 3, 9)
        start, deadline = order_window("EXIT", day)
        self.assertEqual((start.hour, start.minute), (9, 0))
        self.assertEqual(start.utcoffset().total_seconds(), -4 * 60 * 60)
        self.assertEqual((deadline.hour, deadline.minute), (9, 10))
        self.assertEqual(window_state("EXIT", day, start.timestamp() - 1), "WAIT")
        self.assertEqual(window_state("EXIT", day, start.timestamp()), "READY")
        self.assertEqual(window_state("EXIT", day, deadline.timestamp()), "MISSED")

    def test_holidays_weekends_and_calendar_horizon_do_not_schedule_orders(self):
        self.assertIsNone(order_window("ENTRY", date(2026, 12, 25)))
        self.assertIsNone(order_window("ENTRY", date(2026, 12, 26)))
        self.assertEqual(next_exit_day(date(2026, 11, 25)), date(2026, 11, 27))
        with self.assertRaises(Rejected):
            order_window("ENTRY", date(2029, 1, 2))
        with self.assertRaises(Rejected):
            next_exit_day(date(2028, 12, 29))

    def test_weekend_entry_policy_does_not_change_configured_weekdays(self):
        config = {
            "trading_days": ["MONDAY", "FRIDAY"],
            "hold_over_weekend": False,
        }
        self.assertEqual(strategy_days(config), ["MONDAY"])
        config["hold_over_weekend"] = True
        self.assertEqual(strategy_days(config), ["MONDAY", "FRIDAY"])
        with self.assertRaises(Rejected):
            strategy_days({"trading_days": ["SATURDAY"], "hold_over_weekend": True})


if __name__ == "__main__":
    unittest.main()
