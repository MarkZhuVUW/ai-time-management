"""One non-executing release probe on an already authenticated owner Live lease.

No new login, order token, journal mutation, submission, cancellation or broker
settings change. The only order-shaped API operation is the shared WhatIf
preview (TWSReader explicitly asserts its whatIf flag before dispatch).
"""
import re
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from .account_identity import valid_account_id, paper_account_id
from .eventlog import event
from .history_import import atomic_json
from .manual_trade import normalize, assess
from .risk import Rejected, positive, number

class LiveDryRun:
    def __init__(self, revision, state, clock):
        if not re.fullmatch(r"[a-f0-9]{40}",revision):
            raise ValueError("Invalid release identity")
        self.revision, self.state, self.clock = revision, Path(state), clock
        self.attempted=False

    def _report(self, stage, outcome, code):
        # Fixed categories only: never emit account, contract, cash, fee, price,
        # execution identifiers, credentials, or response payloads.
        event("manual_live_dryrun",revision=self.revision,stage=stage,
              outcome=outcome,code=code)
        atomic_json(self.state,{"revision":self.revision,"stage":stage,
                                "outcome":outcome,"code":code})

    def run(self, bound, dashboard):
        if self.attempted or bound.paper is not False:
            return
        identity=bound.history_identity()
        if (not valid_account_id(identity) or paper_account_id(identity)
                or dashboard.get("authenticated") is not True):
            return
        if self.state.exists():
            import json
            if self.state.is_symlink() or self.state.stat().st_mode & 0o077:
                raise RuntimeError("Unsafe dry-run receipt")
            if json.loads(self.state.read_text()).get("revision")==self.revision:
                self.attempted=True
                return
        # A verified live resident and authenticated data are required before
        # recording an attempt. Do not initiate login or alter Gateway settings.
        self.attempted=True
        stage="dashboard"
        self._report(stage,"started","authenticated_live")
        def same_identity():
            if bound.paper is not False or bound.history_identity()!=identity:
                raise Rejected("Live identity changed")
        try:
            same_identity()
            positive(dashboard["nav_nzd"])
            if not isinstance(dashboard["cash"],dict) or not dashboard["cash"]:
                raise Rejected("Live cash unavailable")
            holdings=dashboard["holdings"]
            if not isinstance(holdings,list):
                raise Rejected("Live holdings unavailable")
            stage="history"
            history=bound.recent_trade_history()
            same_identity()
            if history.get("status")!="ready" or not isinstance(history.get("rows"),list):
                raise Rejected("Live recent execution history unavailable")
            stage="contract"
            order=None
            for held in holdings:
                if (held.get("currency")!="USD" or not held.get("market_price")
                        or not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}",str(held.get("symbol","")))):
                    continue
                try:
                    if number(held["quantity"])<1:continue
                    price=positive(held["market_price"]).quantize(Decimal(".01"),rounding=ROUND_HALF_UP)
                    if price<Decimal(".01"):continue
                    order=normalize({"symbol":held["symbol"],"side":"SELL","quantity":1,
                                     "type":"LMT","price":str(price),"session":"REGULAR","tif":"DAY"})
                except (Rejected,KeyError):continue
                info=bound.manual_contract(order["symbol"])
                if str(info["conid"])!=str(held["conid"]) or info.get("currency")!="USD":
                    order=None;continue
                break
            if order is None:
                self._report(stage,"blocked","no_verified_long_us_stock");return
            same_identity()
            stage="whatif"
            fee=bound.manual_whatif(order,info)  # never submit an order
            same_identity()
            stage="settlement"
            snapshot=bound.manual_snapshot()
            same_identity()
            stage="risk"
            result=assess(order,info,snapshot,fee,None,self.clock())
            # A blocked risk decision with verified broker cash is also valid
            # behavior. Incomplete settlement or fee evidence is not a pass.
            sources={"broker_settled","broker_account_currency_ledger"}
            if (result.get("settled_cash_source") not in sources
                    or result.get("fee_cash_source") not in sources):
                self._report(stage,"blocked","native_settlement_unverified");return
            self._report(stage,"verified","preview_allowed" if result["allowed"] else "risk_correctly_blocked")
        except Exception as exc:
            code=getattr(exc,"code","unavailable")
            if not isinstance(code,str) or not re.fullmatch(r"[a-z0-9_]{1,64}",code):
                code="unavailable"
            self._report(stage,"blocked",code)
