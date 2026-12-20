"""Pure cash policy. All money enters as decimal strings, never binary floats."""
import re
from decimal import Decimal, InvalidOperation, ROUND_CEILING


class Rejected(ValueError):
    pass


def number(value):
    if isinstance(value, bool) or (isinstance(value, str)
            and not re.fullmatch(r"[+-]?(?:[0-9]+(?:[.][0-9]*)?|[.][0-9]+)(?:[eE][+-]?[0-9]+)?", value)):
        raise Rejected("金额无效")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise Rejected("金额无效") from None
    if not result.is_finite() or abs(result) > Decimal("1e15"):
        raise Rejected("金额超出范围")
    return result


def positive(value):
    result = number(value)
    if result <= 0:
        raise Rejected("数值必须大于零")
    return result


def ceil_cent(value):
    return number(value).quantize(Decimal(".01"), rounding=ROUND_CEILING)


def evaluate(order, snapshot, fee, now):
    """Reject unclear state. Native cash and total NZD cash must both cover cost.

    Open orders from ANY client block new orders. This conservative first release
    avoids inventing reservations for unknown order types or unpriced commissions.
    A broker can still change independently after this check; it is not a broker
    level guarantee. An account-level cash account is the strongest final control.
    """
    if not snapshot.get("authenticated"):
        raise Rejected("券商会话未认证")
    if not 0 <= now - number(snapshot["timestamp"]) <= 15:
        raise Rejected("账户数据已过期")
    if snapshot["open_orders"]:
        raise Rejected("已有挂单；请等待成交或撤单后重试")
    if order.get("side") not in ("BUY", "SELL"):
        raise Rejected("请选择买入或卖出")
    qty, price = positive(order["quantity"]), positive(order["price"])
    if qty != qty.to_integral_value() or qty > 1000000:
        raise Rejected("仅支持整数股，数量超出范围")
    if order["tif"] not in ("DAY", "GTC"):
        raise Rejected("有效期无效")
    contract = snapshot["contracts"].get(str(order["conid"]))
    if not contract or contract["sec_type"] != "STK":
        raise Rejected("证券尚未核实")
    ccy = contract["currency"]
    ledger = snapshot["cash"]
    if ccy not in ledger:
        raise Rejected("缺少结算币种现金")
    total_cash = Decimal(0)
    for item in ledger.values():
        cash = min(number(item["settled"]), number(item["balance"]))
        if cash < 0:
            raise Rejected("存在负现金余额，暂停新增交易")
        total_cash += cash * positive(item["fx_nzd"])
    native_cash = min(number(ledger[ccy]["settled"]), number(ledger[ccy]["balance"]))
    fx = positive(ledger[ccy]["fx_nzd"])
    fee = positive(fee)
    notional = qty * price
    debit = notional + fee if order["side"] == "BUY" else fee
    if order["side"] == "SELL" and qty > number(snapshot["positions"].get(str(order["conid"]), "0")):
        raise Rejected("卖出数量超过持仓")
    cost_nzd = ceil_cent(debit * fx)
    if ceil_cent(debit) > native_cash or cost_nzd > total_cash:
        raise Rejected("现金不足：交易会超过现金上限；请先完成换汇及结算")
    if notional * fx > positive(snapshot["max_order_nzd"]):
        raise Rejected("超过单笔 NZD 金额限制")
    return {"currency": ccy, "notional": str(notional), "notional_nzd": str(ceil_cent(notional * fx)),
            "fee_bound": str(fee), "debit": str(ceil_cent(debit)), "debit_nzd": str(cost_nzd),
            "native_cash_after": str(native_cash - ceil_cent(debit)),
            "cash_nzd_after": str(total_cash - cost_nzd), "fx_nzd": str(fx)}
