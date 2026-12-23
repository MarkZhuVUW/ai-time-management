"""Optional, read-only Paper diagnostic around the existing credentialed harness.
Print fixed blocker classifications, never account data or raw broker messages.
The original acceptance still prohibits all submit/cancel methods.
"""
import json
import re
from unittest.mock import patch
from paper_credentialed_browser import main
from rad.manual_trade import ManualTrade
from rad.tws import Session, TWSReader, _preview_margin_details
from rad.account_identity import paper_account_id
from rad.risk import number, positive, ceil_cent, Rejected

ORIGINAL_PREVIEW = ManualTrade.preview
ORIGINAL_OPEN_ORDER = Session.openOrder
ORIGINAL_SNAPSHOT = TWSReader.manual_snapshot

BLOCKERS = (
    ("No verified ", "settlement_currency_missing"),
    ("IBKR has not provided verified", "required_native_cash_missing"),
    ("Commission conversion FX", "commission_fx_unverified"),
    ("A native currency cash balance", "native_cash_unverified"),
    ("An open buy order has unverified FX", "pending_buy_fx_unverified"),
    ("An open order commission", "pending_fee_fx_unverified"),
    ("An open order has an unverified fill", "pending_fill_unverified"),
    ("IBKR margin, credit or maintenance cushion", "margin_credit_unverified_or_insufficient"),
    ("Borrowing requires a verified margin account", "margin_account_required"),
    ("Projected leverage or FX", "leverage_or_fx_unverified"),
    ("Broker settlement data or margin credit", "settlement_or_credit_unverified"),
    ("Borrowing or margin credit cannot be verified", "margin_or_borrowing_evidence_missing"),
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


def enum(value, allowed):
    return value if isinstance(value,str) and value in allowed else "unverified"


def matrix_presence(matrix):
    keys=("initial_margin","maintenance_margin","equity_with_loan","available_funds","excess_liquidity")
    if not isinstance(matrix,dict):matrix={}
    return {key:isinstance(matrix.get(key),dict) and all(
        matrix[key].get(field) is not None for field in ("current","change","after")) for key in keys}


def summarize(result, scenario):
    labels = sorted(set(next((label for prefix, label in BLOCKERS if message.startswith(prefix)),
                             "other_blocker") for message in result["blockers"]))
    margin=result.get("margin")
    print(json.dumps({"paper_order_diagnostic": scenario, "allowed": result["allowed"],
                      "would_use_leverage": result["would_use_leverage"], "blockers": labels,
                      "verified_fee": bool(result.get("fee_currency")),
                      "settlement_cash_verified": result.get("cash_available") is not None,
                      "financing":enum(result.get("financing"),{"cash","margin","unverified"}),
                      "margin_credit":enum(result.get("margin_credit"),{"approved","insufficient","unverified"}),
                      "margin_evidence":enum(result.get("margin_evidence"),{"verified","unverified"}),
                      "borrowing_evidence":enum(result.get("borrowing_evidence"),{"verified","unverified"}),
                      "matrix_fields":matrix_presence(margin),
                      "outside_rth_fields":matrix_presence(margin.get("outside_rth") if isinstance(margin,dict) else None)}), flush=True)


def snapshot(self):
    # Do not run a second broker read; inspect only the same result which the
    # credentialed preview already uses. Never print account IDs or cash values.
    if self.paper is not True or not paper_account_id(self.account):
        raise RuntimeError("Diagnostic account is not Paper")
    result=ORIGINAL_SNAPSHOT(self)
    cash=result.get("cash_account") is True
    margin=result.get("margin_account") is True
    category="cash" if cash and not margin else "margin" if margin and not cash else "unknown"
    # Presence of the exact account capability tag is useful to distinguish
    # missing broker evidence from an unsupported value. No raw value is logged.
    with self.lock:
        session=self.session
        if session is None:present=False;conflict=False
        else:
            with session.mutex:
                types={str(v).strip().upper() for (tag,_),v in session.values.items() if tag=="TradingType-S"}
                present=bool(types);conflict=len(types)>1
    source=result.get("margin_capability_source")
    if source not in {"native_account_type","paper_simulator_policy","unverified"}:source="unverified"
    print(json.dumps({"paper_native_capability":category,"capability_source":source,
                      "trading_type_present":present,"trading_type_conflict":conflict}),flush=True)
    return result


def raw_margin_shape(state):
    # Treat IBKR's undefined max-double placeholders as absent; do not emit
    # literal callback fields, currency codes, account IDs or amounts.
    def numeric(prefix, phase, suffix):
        try:number(getattr(state,prefix+phase+suffix,None));return True
        except Rejected:return False
    def fields(suffix):
        return {name:{phase.lower():numeric(prefix,phase,suffix) for phase in ("Before","Change","After")}
                for name,prefix in (("initial_margin","initMargin"),("maintenance_margin","maintMargin"),("equity_with_loan","equityWithLoan"))}
    matrix=_preview_margin_details(state)
    currency=getattr(state,"marginCurrency",None)
    return {"margin_currency_present":isinstance(currency,str) and re.fullmatch(r"[A-Z]{3}",currency) is not None,
            "regular_fields":fields(""),"outside_rth_fields":fields("OutsideRTH"),
            "regular_matrix_valid":matrix is not None,
            "outside_rth_matrix_valid":isinstance(matrix,dict) and matrix.get("outside_rth") is not None}


def preview(self, raw):
    result = ORIGINAL_PREVIEW(self, raw)
    if result.get("paper") is not True or self.broker.paper is not True:
        raise RuntimeError("Diagnostic account is not Paper")
    summarize(result, "baseline_" + result["order"]["session"].lower())
    if raw["session"] == "REGULAR":
        # Lower-notional alternative; WhatIf cannot execute. A fresh broker
        # ask avoids stale-price warnings when the regular market is open.
        # This uses the same free/non-regulatory quote path as the ticket;
        # never enables market data subscriptions or pays for snapshots.
        price="100";price_source="static_fallback"
        try:
            contract=self.broker.manual_contract("SGOV")
            quote=self.broker.manual_quote(contract)
            price=str(ceil_cent(positive(quote["ask"])))
            price_source=enum(quote.get("quote_source"),{"real_time","delayed"})
        except (Rejected,KeyError,TypeError,ValueError):pass
        print(json.dumps({"paper_small_limit_price_source":price_source}),flush=True)
        try:
            small = ORIGINAL_PREVIEW(self, {**raw, "symbol": "SGOV", "price": price})
            summarize(small, "small_regular_limit")
        except Exception as exc:
            print(json.dumps({"paper_order_diagnostic": "small_regular_limit",
                              "outcome": "preview_unavailable", "error_type": type(exc).__name__}), flush=True)
    return result


def open_order(self, order_id, contract, order, state):
    if order_id in self.manual_previews and getattr(order, "whatIf", False) is True:
        if not paper_account_id(self.manual_previews[order_id].get("account")):
            raise RuntimeError("Diagnostic account is not Paper")
        print(json.dumps({"paper_whatif_margin_shape":raw_margin_shape(state)}),flush=True)
        warning = getattr(state, "warningText", "") or ""
        if warning:
            tests = (("session",r"outside regular|outside trading|market open|trading session|held until"),
                     ("price",r"price|limit"), ("permissions",r"permission|restrict|eligib"),
                     ("cash",r"cash|margin|fund"), ("market_data",r"market data|quote"))
            label = next((name for name, pattern in tests if re.search(pattern, warning,re.I)), "other")
            print(json.dumps({"paper_broker_warning_category": label}), flush=True)
    return ORIGINAL_OPEN_ORDER(self, order_id, contract, order, state)


if __name__ == "__main__":
    with patch.object(ManualTrade, "preview", preview), patch.object(Session, "openOrder", open_order), \
         patch.object(TWSReader,"manual_snapshot",snapshot):
        main()
