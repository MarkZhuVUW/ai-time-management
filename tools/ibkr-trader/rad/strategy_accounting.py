"""Deterministic, strategy-isolated configuration and capital calculations."""
import re
from decimal import Decimal

from .risk import Rejected, number, positive

MAX_SAVED_STRATEGIES = 10
WEEKDAYS = ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY")
_SYMBOL = re.compile(r"[A-Z][A-Z0-9.-]{0,14}\Z")
_EXCHANGE = re.compile(r"[A-Z][A-Z0-9.-]{0,15}\Z")
_CURRENCY = re.compile(r"[A-Z]{3}\Z")
_CAPITAL_EVENT_TYPES = {
    "ALLOCATION": Decimal(1),
    "WITHDRAWAL": Decimal(-1),
    "TRANSFER_IN": Decimal(1),
    "TRANSFER_OUT": Decimal(-1),
}


def validate_strategy_config(value):
    """Return a normalized overnight strategy config; never enable it implicitly."""
    if not isinstance(value, dict):
        raise Rejected("策略配置必须为对象")
    defaults = {
        "type": "OVERNIGHT",
        "exchange": "AUTO",
        "currency": "USD",
        "allocated_capital": "1000",
        "entry_order": "MOC",
        "exit_order": "MOO",
        "trading_days": list(WEEKDAYS),
        "reinvest_profits": False,
        "hold_over_weekend": True,
        "allow_margin": False,
        "trading_mode": "PAPER",
        "enabled": False,
    }
    if set(value) - (set(defaults) | {"name", "symbol"}):
        raise Rejected("策略配置包含不支持的字段")
    config = {**defaults, **value}
    name = config.get("name")
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 64 or any(ord(c) < 32 for c in name):
        raise Rejected("策略名称无效")
    symbol = config.get("symbol")
    if not isinstance(symbol, str) or not _SYMBOL.fullmatch(symbol):
        raise Rejected("股票代码无效")
    if config["type"] != "OVERNIGHT":
        raise Rejected("目前仅支持隔夜策略")
    if not isinstance(config["exchange"], str) or not _EXCHANGE.fullmatch(config["exchange"]):
        raise Rejected("交易所无效")
    if not isinstance(config["currency"], str) or not _CURRENCY.fullmatch(config["currency"]):
        raise Rejected("币种无效")
    capital = positive(config["allocated_capital"])
    if capital != capital.quantize(Decimal(".01")):
        raise Rejected("初始资金最多支持两位小数")
    if config["entry_order"] != "MOC" or config["exit_order"] != "MOO":
        raise Rejected("隔夜策略必须使用 MOC 入场和 MOO 出场")
    days = config["trading_days"]
    if not isinstance(days, list) or not days or any(not isinstance(day, str) for day in days):
        raise Rejected("交易日无效")
    if len(set(days)) != len(days) or any(day not in WEEKDAYS for day in days):
        raise Rejected("交易日无效")
    if any(type(config[key]) is not bool for key in ("reinvest_profits", "hold_over_weekend", "allow_margin", "enabled")):
        raise Rejected("策略开关必须为布尔值")
    if config["enabled"]:
        raise Rejected("保存策略不会启动执行；策略目前必须保持关闭")
    if config["allow_margin"]:
        raise Rejected("当前策略版本不支持保证金")
    if config["trading_mode"] != "PAPER":
        raise Rejected("当前策略版本仅支持 Paper Trading")
    return {
        **config,
        "name": name.strip(),
        "symbol": symbol,
        "allocated_capital": str(capital),
        "trading_days": [day for day in WEEKDAYS if day in days],
    }


def ensure_strategy_capacity(strategies, replacing_id=None):
    """Reject creates at 10 saved strategies; archived rows do not consume slots."""
    if not isinstance(strategies, (list, tuple)):
        raise Rejected("策略列表无效")
    if any(not isinstance(item, dict) for item in strategies):
        raise Rejected("策略记录无效")
    saved = [
        item for item in strategies
        if item.get("status") != "ARCHIVED"
        and item.get("id") != replacing_id
    ]
    if len(saved) >= MAX_SAVED_STRATEGIES:
        raise Rejected("最多只能保存 10 个策略")
    return MAX_SAVED_STRATEGIES - len(saved)


def net_allocated_capital(events):
    """Sum capital ledger entries; profits and fees are not capital events."""
    if not isinstance(events, (list, tuple)):
        raise Rejected("资金流水无效")
    total = Decimal(0)
    for event in events:
        if not isinstance(event, dict) or event.get("type") not in _CAPITAL_EVENT_TYPES:
            raise Rejected("资金流水类型无效")
        amount = positive(event.get("amount"))
        total += amount * _CAPITAL_EVENT_TYPES[event["type"]]
    return total


def strategy_equity(cash_balance, position_market_value):
    """Reserved funds remain part of cash; callers must not add them again."""
    cash, position = number(cash_balance), number(position_market_value)
    if cash < 0 or position < 0:
        raise Rejected("当前策略版本不支持负现金或卖空")
    return cash + position


def strategy_net_pnl(equity, allocated_capital):
    """Use equity less net allocated capital; fees must already be in cash."""
    return number(equity) - number(allocated_capital)


def capital_return(net_pnl, allocated_capital):
    capital = number(allocated_capital)
    if capital <= 0:
        return None
    return number(net_pnl) / capital * Decimal(100)


def strategy_performance(cash_balance, position_market_value, capital_events):
    capital = net_allocated_capital(capital_events)
    equity = strategy_equity(cash_balance, position_market_value)
    pnl = strategy_net_pnl(equity, capital)
    return {
        "net_allocated_capital": capital,
        "equity": equity,
        "net_pnl": pnl,
        "capital_return": capital_return(pnl, capital),
    }


def aggregate_performance(strategies, trading_mode, currency):
    """Aggregate one mode/currency only; include paused, disabled and archived rows."""
    if (not isinstance(strategies, (list, tuple)) or trading_mode not in ("PAPER", "LIVE")
            or not isinstance(currency, str) or not _CURRENCY.fullmatch(currency)):
        raise Rejected("汇总币种或交易模式无效")
    selected = []
    for strategy in strategies:
        if not isinstance(strategy, dict):
            raise Rejected("策略记录无效")
        mode = strategy.get("trading_mode")
        item_currency = strategy.get("currency")
        if mode not in ("PAPER", "LIVE") or not isinstance(item_currency, str) or not _CURRENCY.fullmatch(item_currency):
            raise Rejected("策略币种或交易模式无效")
        if mode == trading_mode and item_currency == currency:
            selected.append(strategy)
    capital = sum((number(item["net_allocated_capital"]) for item in selected), Decimal(0))
    equity = sum((number(item["equity"]) for item in selected), Decimal(0))
    pnl = sum((strategy_net_pnl(item["equity"], item["net_allocated_capital"]) for item in selected), Decimal(0))
    return {
        "trading_mode": trading_mode,
        "currency": currency,
        "strategy_count": len(selected),
        "net_allocated_capital": capital,
        "equity": equity,
        "net_pnl": pnl,
        "capital_return": capital_return(pnl, capital),
    }
