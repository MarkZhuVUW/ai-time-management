"""Account-bound strategy valuations. A quote failure is never a zero mark."""
from datetime import datetime

from .risk import Rejected, number, positive
from .strategy_accounting import strategy_performance
from .us_calendar import NY


def record_valuation(store, scope, strategy_id, broker, clock):
    state = store.financial_state(scope, strategy_id)
    strategy, position = state["strategy"], state["position"]
    quantity = number(position["quantity"])
    if strategy["status"] == "ARCHIVED":
        raise Rejected("已归档策略不可估值")
    as_of, mark = number(clock()), None
    value = number(0)
    if quantity:
        if broker is None:
            raise Rejected("持仓估值不可用；未连接已启用的策略行情")
        contract = broker.strategy_contract(strategy["symbol"], strategy["currency"])
        if (contract.get("conid") != position["conid"]
                or contract.get("symbol") != strategy["symbol"]
                or contract.get("currency") != strategy["currency"]
                or contract.get("listing_exchange") != "NASDAQ.NMS"):
            raise Rejected("策略持仓与已核实证券合约不匹配")
        quote = broker.quote(contract["conid"])
        as_of = positive(quote.get("timestamp"))
        mark = positive(quote.get("bid"))
        if not 0 <= number(clock()) - as_of <= 15 or mark > positive(quote.get("ask")):
            raise Rejected("策略行情已过期或无效")
        value = quantity * mark
    cash = number(state["cash_balance"])
    result = strategy_performance(cash, value, state["capital_events"])
    snapshot = {
        "date": datetime.fromtimestamp(float(as_of), NY).date().isoformat(),
        "as_of": str(as_of), "cash_balance": str(cash),
        "position_market_value": str(value),
        "mark_price": None if mark is None else str(mark),
        **{key: None if val is None else str(val) for key, val in result.items()},
    }
    current = store.record_performance_snapshot(
        scope, strategy_id, snapshot, expected_update=strategy["updated_at"])
    return current, position
