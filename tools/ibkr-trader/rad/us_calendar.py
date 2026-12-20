"""Published NYSE calendar data shared by read-only valuation and strategies.

Source: https://www.nyse.com/trade/hours-calendars
"""
from datetime import timedelta
from zoneinfo import ZoneInfo

US_HOLIDAYS = frozenset("""
20260101 20260119 20260216 20260403 20260525 20260619 20260703 20260907 20261126 20261225
20270101 20270118 20270215 20270326 20270531 20270618 20270705 20270906 20271125 20271224
20280117 20280221 20280414 20280529 20280619 20280704 20280904 20281123 20281225
""".split())
US_EARLY_CLOSE = frozenset("20261127 20261224 20271126 20280703 20281124".split())
NY = ZoneInfo("America/New_York")


def trading_day(day):
    return day.weekday() < 5 and day.strftime("%Y%m%d") not in US_HOLIDAYS


def regular_end(day):
    return 13 if day.strftime("%Y%m%d") in US_EARLY_CLOSE else 16


def previous_trading_day(day):
    day -= timedelta(days=1)
    while not trading_day(day):
        day -= timedelta(days=1)
    return day
