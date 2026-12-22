"""Optional, read-only Paper diagnostic around the existing credentialed harness.
Print fixed blocker classifications, never account data or raw broker messages.
The original acceptance still prohibits all submit/cancel methods.
"""
import json
import re
from unittest.mock import patch
from paper_credentialed_browser import main
from rad.manual_trade import ManualTrade
from rad.tws import Session

ORIGINAL_PREVIEW = ManualTrade.preview
ORIGINAL_OPEN_ORDER = Session.openOrder

BLOCKERS = (
    ("No verified ", "settlement_currency_missing"),
    ("Insufficient settled cash", "settled_cash_insufficient"),
    ("Insufficient cash for commissions", "commission_cash_insufficient"),
    ("Insufficient ", "fee_currency_cash_insufficient"),
    ("Existing negative", "negative_cash"),
    ("Existing buy orders", "pending_buy_cash"),
    ("An open buy", "pending_buy_unknown"),
    ("An open sell", "pending_sell_unknown"),
    ("An open order", "pending_order_unknown"),
    ("Projected leverage exceeds", "leverage_limit"),
    ("Market buy requires", "cash_account_required"),
    ("Sell quantity exceeds", "short_sale_block"),
    ("IBKR raised an order warning", "broker_warning"),
    ("IBKR did not accept", "broker_rejected"),
    ("Previous submission", "unreconciled_order"),
)


def summarize(result, scenario):
    labels = sorted(set(next((label for prefix, label in BLOCKERS if message.startswith(prefix)),
                             "other_blocker") for message in result["blockers"]))
    print(json.dumps({"paper_order_diagnostic": scenario, "allowed": result["allowed"],
                      "would_use_leverage": result["would_use_leverage"], "blockers": labels,
                      "verified_fee": bool(result.get("fee_currency")),
                      "settlement_cash_verified": result.get("cash_available") is not None}), flush=True)


def preview(self, raw):
    result = ORIGINAL_PREVIEW(self, raw)
    if result.get("paper") is not True or self.broker.paper is not True:
        raise RuntimeError("Diagnostic account is not Paper")
    summarize(result, "baseline_" + result["order"]["session"].lower())
    if raw["session"] == "REGULAR":
        # Stable-price, lower-notional alternative; WhatIf is non-executing.
        try:
            small = ORIGINAL_PREVIEW(self, {**raw, "symbol": "SGOV", "price": "100"})
            summarize(small, "small_regular_limit")
        except Exception as exc:
            print(json.dumps({"paper_order_diagnostic": "small_regular_limit",
                              "outcome": "preview_unavailable", "error_type": type(exc).__name__}), flush=True)
    return result


def open_order(self, order_id, contract, order, state):
    if order_id in self.manual_previews and getattr(order, "whatIf", False) is True:
        warning = getattr(state, "warningText", "") or ""
        if warning:
            tests = (("session",r"outside regular|outside trading|market open|trading session|held until"),
                     ("price",r"price|limit"), ("permissions",r"permission|restrict|eligib"),
                     ("cash",r"cash|margin|fund"), ("market_data",r"market data|quote"))
            label = next((name for name, pattern in tests if re.search(pattern, warning,re.I)), "other")
            print(json.dumps({"paper_broker_warning_category": label}), flush=True)
    return ORIGINAL_OPEN_ORDER(self, order_id, contract, order, state)


if __name__ == "__main__":
    with patch.object(ManualTrade, "preview", preview), patch.object(Session, "openOrder", open_order):
        main()
