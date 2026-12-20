"""Conservative Paper strategy windows for the published US market calendar."""
from datetime import date, datetime, time, timedelta

from .risk import Rejected, number
from .us_calendar import NY, US_EARLY_CLOSE, trading_day

CALENDAR_START = date(2026, 1, 1)
# The public trading calendar is currently confirmed only through 2028.
# Do not arm orders using projected dates from the valuation calendar.
CALENDAR_END = date(2028, 12, 31)
ENTRY_WINDOW_MINUTES = 10
ENTRY_BUFFER_MINUTES = 10
EXIT_WINDOW_START = time(9, 0)
EXIT_WINDOW_END = time(9, 10)


def _supported_day(day):
    if not isinstance(day, date) or day < CALENDAR_START or day > CALENDAR_END:
        raise Rejected("交易日历超出已核实范围")


def next_trading_day(day):
    _supported_day(day)
    candidate = day + timedelta(days=1)
    while candidate <= CALENDAR_END:
        if trading_day(candidate):
            return candidate
        candidate += timedelta(days=1)
    raise Rejected("交易日历超出已核实范围")


def strategy_days(config):
    """Return configured entry weekdays without entries held across a weekend."""
    weekdays = {"MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY"}
    if (not isinstance(config, dict) or not isinstance(config.get("trading_days"), list)
            or type(config.get("hold_over_weekend")) is not bool
            or any(not isinstance(day, str) or day not in weekdays for day in config["trading_days"])):
        raise Rejected("策略交易日配置无效")
    allowed = set(config["trading_days"])
    result = []
    for day_name in ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY"):
        if day_name not in allowed:
            continue
        if day_name == "FRIDAY" and not config["hold_over_weekend"]:
            continue
        result.append(day_name)
    return result


def order_window(action, day):
    """Return the safe scheduled interval before known exchange cutoffs."""
    _supported_day(day)
    if not trading_day(day):
        return None
    if action == "ENTRY":
        if day.strftime("%Y%m%d") in US_EARLY_CLOSE:
            return None
        deadline = datetime.combine(day, time(15, 50), NY) - timedelta(minutes=ENTRY_BUFFER_MINUTES)
        start = deadline - timedelta(minutes=ENTRY_WINDOW_MINUTES)
        return start, deadline
    if action == "EXIT":
        return (
            datetime.combine(day, EXIT_WINDOW_START, NY),
            datetime.combine(day, EXIT_WINDOW_END, NY),
        )
    raise Rejected("策略订单阶段无效")


def window_state(action, day, now):
    """Fail closed on missed windows rather than submitting late or retrying."""
    try:
        current = datetime.fromtimestamp(float(number(now)), NY)
    except (OverflowError, OSError, ValueError):
        raise Rejected("策略调度时间无效") from None
    window = order_window(action, day)
    if window is None:
        return "CLOSED"
    start, deadline = window
    if current < start:
        return "WAIT"
    if current >= deadline:
        return "MISSED"
    return "READY"


def next_exit_day(entry_day):
    return next_trading_day(entry_day)


def entry_exit_day(entry_day, hold_over_weekend):
    """Also catch Thursday entries before a Friday holiday."""
    exit_day = next_exit_day(entry_day)
    if not hold_over_weekend and exit_day.isocalendar()[:2] != entry_day.isocalendar()[:2]:
        raise Rejected("下一次开盘跨周，策略禁止周末持仓")
    return exit_day
