"""Non-executing SGOV release acceptance on an authenticated owner Live lease.

One fixed bounded WhatIf case per call; no new login, submit token, journal
mutation, real order, cancellation, or native API settings change. The
underlying TWSReader asserts the SDK whatIf flag before the broker request.
"""
import json
import re
from pathlib import Path
from .account_identity import valid_account_id, paper_account_id
from .eventlog import event
from .history_import import atomic_json
from .manual_trade import normalize, assess
from .risk import Rejected, positive
from .live_api_approval import claim_live_api_approval, pending_live_api_approval, CONFIRMATION

# Reviewed diagnostic inputs only; not trading recommendations.
CASES = (
    ("REGULAR", "DAY", "BUY", 1, "90"),
    ("REGULAR", "DAY", "BUY", 1, "95"),
    ("REGULAR", "DAY", "BUY", 1, "99"),
    ("EXTENDED", "DAY", "BUY", 1, "95"),
    ("ALL_DAY", "DAY", "BUY", 1, "95"),
    ("REGULAR", "GTC", "BUY", 1, "95"),
    ("EXTENDED", "GTC", "BUY", 1, "95"),
) + tuple(("REGULAR", "DAY", "BUY", q, "95") for q in (2,3,4,5)) + (
    ("REGULAR", "DAY", "SELL", 1, "105"),
    ("EXTENDED", "DAY", "SELL", 1, "105"),
    ("ALL_DAY", "DAY", "SELL", 1, "105"),
    ("REGULAR", "GTC", "SELL", 1, "105"),
    ("EXTENDED", "GTC", "SELL", 1, "105"),
    ("REGULAR", "DAY", "SELL", 5, "105"),
)
SOURCES = {"broker_settled", "broker_account_currency_ledger"}
FATAL = {"gateway_api_read_only", "broker_login_required", "broker_identity_changed",
         "manual_preview_identity", "broker_disconnected", "account_not_authorized",
         "reauth_required", "handshake_timeout", "broker_session_recovering",
         "broker_upstream_unavailable", "broker_account_unverified"}

def category(exc):
    code=getattr(exc,"code","unavailable")
    return code if isinstance(code,str) and re.fullmatch(r"[a-z0-9_]{1,64}",code) else "unavailable"

class LiveDryRun:
    def __init__(self, revision, state, clock, approval=None):
        if not re.fullmatch(r"[a-f0-9]{40}",revision):
            raise ValueError("Invalid release identity")
        self.revision, self.state, self.clock = revision, Path(state), clock
        self.attempted=False
        self.finished=False
        self.identity=None
        self.info=None
        self.rows=[]
        self.approval=Path(approval) if approval is not None else None
        self.force_retry=False

    @property
    def ongoing(self):
        return self.attempted and not self.finished

    def _report(self, stage, outcome, code):
        # Only enum-like categories go to logs. The private receipt contains
        # fixed test inputs, commission estimates and Boolean risk results,
        # never account IDs, current cash or holdings.
        event("manual_live_dryrun",revision=self.revision,stage=stage,
              outcome=outcome,code=code)
        atomic_json(self.state,{"revision":self.revision,"stage":stage,
                                "outcome":outcome,"code":code,
                                "case_count":len(CASES),"cases":self.rows})

    def _finish(self, stage, outcome, code):
        self.finished=True
        self._report(stage,outcome,code)

    def _same_identity(self,bound):
        if bound.paper is not False or bound.history_identity()!=self.identity:
            raise Rejected("Live identity changed")

    def apply_permission(self,bound):
        """Consume a separate exact-account owner grant before dashboard reads.

        A current verified identity, not a saved account alone or a dashboard
        timeout, is required. Failed/uncertain native actions are not retried.
        """
        if bound.paper is not False or self.approval is None:return None
        identity=bound.history_identity()
        if not isinstance(identity,str) or re.fullmatch(r"U[0-9]+",identity) is None:
            pinned=getattr(bound,"account",None)
            if not pending_live_api_approval(self.approval,self.revision,pinned,self.clock()):
                return None
            try:
                identity=bound.live_permission_identity(CONFIRMATION,connect=True)
            except Exception:
                return None  # ordinary bounded read-only connection/backoff; grant stays
            if identity!=pinned:return None
        if not claim_live_api_approval(self.approval,self.revision,identity,self.clock()):
            return None
        self._report("permission","started","owner_grant_claimed")
        try:
            if (bound.live_permission_identity(CONFIRMATION)!=identity or bound.paper is not False
                    or bound.configure_live_manual_api(CONFIRMATION) is not True
                    or bound.live_permission_identity(CONFIRMATION)!=identity or bound.paper is not False
                    or bound.live_permission_state(CONFIRMATION)!="enabled"):
                self._finish("permission","blocked","live_native_enable_failed");return False
        except Exception as exc:
            self._finish("permission","blocked",category(exc));return False
        self.finished=False;self.attempted=False;self.force_retry=True
        self.identity=None;self.info=None;self.rows=[]
        self._report("permission","verified","manual_api_enabled")
        return True

    def run(self, bound, dashboard):
        if bound.paper is not False:return
        identity=bound.history_identity()
        if (not valid_account_id(identity) or paper_account_id(identity)
                or dashboard.get("authenticated") is not True):
            return
        if self.apply_permission(bound) is False:return
        if self.finished:return
        if not self.attempted:
            if self.state.exists() and not self.force_retry:
                if self.state.is_symlink() or self.state.stat().st_mode & 0o077:
                    raise RuntimeError("Unsafe dry-run receipt")
                if json.loads(self.state.read_text()).get("revision")==self.revision:
                    # Do not blindly replay a prior in-progress acceptance.
                    self.attempted=True
                    self.finished=True
                    return
            self.attempted=True
            self.force_retry=False
            self.identity=identity
            stage="dashboard"
            self._report(stage,"started","authenticated_live")
            try:
                self._same_identity(bound)
                positive(dashboard["nav_nzd"])
                if not isinstance(dashboard["cash"],dict) or not dashboard["cash"]:
                    raise Rejected("Live cash unavailable")
                if not isinstance(dashboard["holdings"],list):
                    raise Rejected("Live holdings unavailable")
                stage="history"
                history=bound.recent_trade_history()
                self._same_identity(bound)
                if history.get("status")!="ready" or not isinstance(history.get("rows"),list):
                    raise Rejected("Live recent execution history unavailable")
                stage="contract"
                info=bound.manual_contract("SGOV")
                if (info.get("symbol")!="SGOV" or info.get("currency")!="USD"
                        or not str(info.get("conid","")).isdigit()):
                    raise Rejected("SGOV contract was not verified")
                self.info=info
            except Exception as exc:
                self._finish(stage,"blocked",category(exc));return
        try:
            self._same_identity(bound)
        except Rejected:
            self._finish("identity","blocked","live_identity_changed");return
        session,tif,side,quantity,price=CASES[len(self.rows)]
        row={"session":session,"tif":tif,"side":side,"quantity":quantity,"limit_usd":price}
        order=normalize({"symbol":"SGOV","side":side,"quantity":quantity,
                         "type":"LMT","price":price,"session":session,"tif":tif})
        stage="whatif"
        try:
            fee=bound.manual_whatif(order,self.info)  # explicitly non-executing
            self._same_identity(bound)
            stage="settlement"
            snapshot=bound.manual_snapshot()
            self._same_identity(bound)
            stage="risk"
            result=assess(order,self.info,snapshot,fee,None,self.clock())
            settled=(result.get("settled_cash_source") in SOURCES and result.get("fee_cash_source") in SOURCES)
            verified_borrowing=result.get("borrowing_evidence")=="verified"
            if not (settled or verified_borrowing):
                row.update(status="blocked",code="native_settlement_unverified")
            else:
                row.update(status="verified",code="preview_allowed" if result["allowed"] else "risk_correctly_blocked",
                           fee=result["estimated_fee"],fee_currency=result["fee_currency"],fee_source=result["fee_source"],
                           allowed=result["allowed"],would_use_leverage=result["would_use_leverage"],
                           financing=result["financing"],margin_evidence=result["margin_evidence"],
                           margin_credit=result["margin_credit"],account_capability=result["account_capability"],
                           borrowing_evidence=result["borrowing_evidence"])
        except Exception as exc:
            code=category(exc)
            row.update(status="blocked",code=code)
            self.rows.append(row)
            if code in FATAL:
                self._finish(stage,"blocked",code);return
        else:
            self.rows.append(row)
        if len(self.rows)==len(CASES):
            verified=all(r["status"]=="verified" for r in self.rows)
            self._finish("matrix","verified" if verified else "blocked",
                         "all_cases_verified" if verified else "some_cases_unverified")
        else:
            self._report("matrix","in_progress","case_completed")
