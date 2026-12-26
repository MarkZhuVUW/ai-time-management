"""Attended stock order tickets; no scheduler or implicit broker writes."""
import re
import secrets
import threading
import time
from decimal import Decimal
from collections import Counter

from .risk import Rejected, number, positive, ceil_cent
from .eventlog import event
from .manual_monitor import ACKNOWLEDGED, reconcile, unresolved, requires_monitor, verified_perm_id, display_submission_times
from .manual_monitor import order_terms, same_terms


def normalize(raw):
    if not isinstance(raw, dict) or set(raw) != {"symbol", "side", "quantity", "type", "price", "session", "tif"}:
        raise Rejected("Invalid order fields")
    symbol = raw["symbol"].strip().upper() if isinstance(raw["symbol"], str) else ""
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", symbol):
        raise Rejected("Enter a valid US stock ticker")
    if raw["side"] not in ("BUY", "SELL") or raw["type"] not in ("MKT", "LMT"):
        raise Rejected("Invalid order side or type")
    if raw["session"] not in ("REGULAR", "EXTENDED", "ALL_DAY") or raw["tif"] not in ("DAY", "GTC"):
        raise Rejected("Invalid trading session or duration")
    if raw["type"] == "MKT" and raw["session"] != "REGULAR":
        raise Rejected("Outside regular hours, select Limit")
    if raw["session"] == "ALL_DAY" and raw["tif"] != "DAY":
        raise Rejected("24-hour orders use DAY")
    quantity = positive(raw["quantity"])
    if quantity != quantity.to_integral_value() or quantity > 1_000_000:
        raise Rejected("Enter a positive whole share quantity")
    price = None
    if raw["type"] == "LMT":
        price = str(positive(raw["price"]))
    elif raw["price"] not in (None, ""):
        raise Rejected("Market orders do not have a limit price")
    return {"symbol": symbol, "side": raw["side"], "quantity": int(quantity), "type": raw["type"],
            "price": price, "session": raw["session"], "tif": raw["tif"]}


def _fresh(stamp, now):
    if not 0 <= number(now) - number(stamp) <= 15:
        raise Rejected("Broker data expired; preview again")


def replaceable_order(row):
    """A freshly observed, entirely unfilled supported stock order."""
    try:
        return (row.get("modifiable") is True and row.get("observed") is True
                and row.get("active") is True and row.get("status") in {"Submitted","PreSubmitted"}
                and row.get("type") in {"LMT","MKT"} and row.get("session") in {"REGULAR","EXTENDED","ALL_DAY"}
                and row.get("tif") in {"DAY","GTC"} and row.get("currency")=="USD"
                and row.get("side") in {"BUY","SELL"} and verified_perm_id(row.get("perm_id")) is not None
                and re.fullmatch(r"[1-9][0-9]{0,19}",str(row.get("id",""))) is not None
                and re.fullmatch(r"rad-manual-[a-f0-9]{32}",str(row.get("ref",""))) is not None
                and row.get("filled_verified") is True and number(row.get("filled"))==0
                and positive(row.get("quantity"))==number(row["quantity"]).to_integral_value()
                and (positive(row.get("price"))>0 if row["type"]=="LMT" else row["session"]=="REGULAR" and row.get("price") in (None,""))
                and (row["session"]!="ALL_DAY" or row["tif"]=="DAY"))
    except (Rejected,KeyError,TypeError):return False

def editable_order(row):
    return replaceable_order(row)

def replacement_receipt(row, record):
    """Expose only an exact, journal-reconciled terminal cancellation receipt.

    A cancelled order without a verified zero fill count must never seed a new
    full-size order. Completed downloads can use order id 0; the permanent
    broker id and original journal id must still identify the same order.
    """
    if not record or not record.get("terminal") or record.get("status")!=row.get("status") or row.get("observed") is not True or row.get("active") is not False:return {}
    if record.get("status") not in {"Cancelled","Canceled","ApiCancelled","Filled","Rejected"}:return {}
    perm=verified_perm_id(record.get("perm_id"))
    if not perm or perm!=verified_perm_id(row.get("perm_id")) or not record.get("order_id"):return {}
    if any(record.get(k) is None or str(record[k])!=str(row.get(k)) for k in ("ref","conid","currency","side")):return {}
    try:
        if number(record.get("quantity"))!=number(row.get("quantity")):return {}
        ready=(record["status"] in {"Cancelled","Canceled","ApiCancelled"} and record.get("reconciled") is True
               and not record.get("monitor_issue") and not record.get("cancel_pending") and not record.get("amend_pending")
               and record.get("filled_verified") is True and row.get("filled_verified") is True
               and number(record.get("filled"))==number(row.get("filled"))==0)
    except Rejected:return {}
    return {"replacement_for":record["order_id"],"replacement_status":"ready" if ready else "closed"}


def same_edit_order(row, original):
    try:
        return (editable_order(row) and all(str(row.get(k))==str(original.get(k))
                 for k in ("id","ref","perm_id","conid","symbol","currency","side","type","session","tif"))
                and same_terms(row,original))
    except Rejected:return False

def unique_original(rows,original):
    candidates=[r for r in rows if r.get("id")==original["id"] or r.get("ref")==original["ref"]
                or verified_perm_id(r.get("perm_id"))==original["perm_id"]]
    if len(candidates)!=1 or not same_edit_order(candidates[0],original):
        raise Rejected("Original order changed; check IBKR Orders")
    return candidates[0]


def _cash(row):
    return min(number(row["balance"]), number(row["settled"]))


def _fee_reserve(fee, notional):
    # The quoted commission is an estimate, not a fill guarantee. Reserve
    # at least the reported upper bound plus a conservative buffer.
    estimate = number(fee["commission"])
    maximum = number(fee.get("maximum") if fee.get("maximum") is not None else estimate)
    source=fee.get("fee_source","broker_estimate")
    if (estimate < 0 or maximum < estimate or source not in {"broker_estimate","broker_upper_bound"}
            or (source=="broker_upper_bound" and (fee.get("maximum") is None or estimate!=maximum or maximum<=0))):
        raise Rejected("Broker fee estimate unavailable")
    return estimate, ceil_cent(max(maximum, estimate + 1, notional * Decimal(".01") + 1))


def _fx(row):
    try:return positive(row.get("fx_nzd"))
    except (Rejected,AttributeError):return None


def _margin_matrix(fee, current_nav=None, after_nav=None):
    raw=fee.get("margin")
    if not isinstance(raw,dict) or not re.fullmatch(r"[A-Z]{3}",str(raw.get("currency",""))):return None
    def matrix(data):
        if not isinstance(data,dict):return None
        out={}
        for key in ("initial_margin","maintenance_margin","equity_with_loan"):
            try:values={k:number(data[key][k]) for k in ("current","change","after")}
            except (Rejected,TypeError,KeyError):return None
            if abs(values["after"]-values["current"]-values["change"])>Decimal(".03"):return None
            if key!="equity_with_loan" and min(values["current"],values["after"])<0:return None
            out[key]=values
        out["available_funds"]={k:out["equity_with_loan"][k]-out["initial_margin"][k] for k in ("current","change","after")}
        # Securities and commodity segments use different equity definitions.
        # For the estimated liquidation cushion use the lower of WhatIf
        # equity-with-loan and estimated NAV after our conservative fee.
        equity=out["equity_with_loan"]
        current=min(equity["current"],current_nav) if current_nav is not None else equity["current"]
        after=min(equity["after"],after_nav) if after_nav is not None else equity["after"]
        cushion_before=current-out["maintenance_margin"]["current"]
        cushion_after=after-out["maintenance_margin"]["after"]
        out["excess_liquidity"]={"current":cushion_before,"change":cushion_after-cushion_before,"after":cushion_after}
        return {key:{k:str(v) for k,v in values.items()} for key,values in out.items()}
    normal=matrix(raw)
    if normal is None:return None
    return {"currency":raw["currency"],**normal,"outside_rth":matrix(raw.get("outside_rth")),
            "maintenance_cushion_basis":"conservative_nav_or_equity" if current_nav is not None and after_nav is not None else "equity_only"}


def _borrowing(ledger, reserves, deltas):
    """Native trade-date cash debit, never offset by cash in another currency."""
    rows=[];totals={key:Decimal(0) for key in ("current_nzd","pending_nzd","after_nzd","additional_nzd")}
    keys=("current_loan","pending_loan","after_loan","additional_loan")
    for ccy,row in sorted(ledger.items()):
        current=number(row["balance"])
        pending=current-reserves.get(ccy,Decimal(0))
        after=pending+deltas.get(ccy,Decimal(0))
        amounts=(max(Decimal(0),-current),max(Decimal(0),-pending),max(Decimal(0),-after),
                 max(Decimal(0),max(Decimal(0),-after)-max(Decimal(0),-pending)))
        if not any(amounts) and ccy not in deltas and ccy not in reserves:continue
        rows.append({"currency":ccy,**{key:str(ceil_cent(value)) for key,value in zip(keys,amounts)}})
        rate=_fx(row)
        for key,value in zip(totals,amounts):
            if value and rate is None:totals[key]=None
            elif totals[key] is not None and value:totals[key]+=value*rate
    return {"currencies":rows,**{key:str(ceil_cent(v)) if v is not None else None for key,v in totals.items()}}


def _margin_credit(margin, order, ledger, commitments_nzd):
    if margin is None or margin.get("maintenance_cushion_basis")!="conservative_nav_or_equity" or commitments_nzd is None:return None
    rate=Decimal(1) if margin["currency"]=="NZD" else _fx(ledger.get(margin["currency"]))
    if rate is None:return None
    matrices=[margin]
    outside=margin.get("outside_rth")
    if outside is not None:matrices.append(outside)
    missing_outside=outside is None and order["session"]!="REGULAR"
    # WhatIf is account-wide and may already include outstanding orders.
    # Conservatively reserve full pending buy outlay against both cushions;
    # never opt into leverage using an unknown pending order commitment.
    reserve=commitments_nzd/rate
    for data in matrices:
        for key in ("available_funds","excess_liquidity"):
            if number(data[key]["after"])<=reserve:return False
    return None if missing_outside else True


def assess(order, contract, snapshot, fee, quote, now):
    """Attended order preview; cash-only or broker-certified margin evidence."""
    if snapshot.get("authenticated") is not True:
        raise Rejected("Broker account not authenticated")
    _fresh(snapshot["timestamp"], now)
    qty=number(order["quantity"]);ccy=contract["currency"];ledger=snapshot["cash"]
    fee_ccy=fee.get("currency")
    if not isinstance(fee_ccy,str) or not re.fullmatch(r"[A-Z]{3}",fee_ccy):
        raise Rejected("Broker commission currency is not verified for this order")
    if order["type"]=="MKT":
        _fresh(quote["timestamp"],now)
        bid,ask=positive(quote["bid"]),positive(quote["ask"])
        if ask<bid:raise Rejected("Broker quote is inconsistent")
        price=ask if order["side"]=="BUY" else bid
    else:price=positive(order["price"])
    price_source=quote.get("quote_source","real_time") if order["type"]=="MKT" else "limit"
    if price_source not in {"real_time","delayed","limit"}:raise Rejected("Broker quote source is not verified")
    notional=qty*price
    known_margin=snapshot.get("margin_account") is True and snapshot.get("cash_account") is not True
    known_cash=snapshot.get("cash_account") is True
    capability="cash" if known_cash else "margin" if known_margin else "unknown"
    margin=_margin_matrix(fee)
    base={"currency":ccy,"fee_currency":fee_ccy,"estimated_price":str(price),"price_source":price_source,
          "notional":str(ceil_cent(notional)),"estimated_fee":str(_fee_reserve(fee,Decimal(0))[0]),
          "fee_source":fee.get("fee_source","broker_estimate"),"margin_impact":fee.get("margin_impact"),
          "margin_currency":margin["currency"] if margin else fee.get("margin_currency"),
          "margin":margin,"margin_evidence":"unverified","margin_credit":"unverified","financing":"unverified",
          "account_capability":capability,"borrowing":None,"borrowing_evidence":"unverified","fee_reserve":None,"cash_available":None,
          "cash_after_estimate":None,"available_shares":None,"projected_leverage":None,
          "settled_cash_source":None,"fee_cash_source":None,"would_use_leverage":True,"leverage_evidence":"unverified"}

    def settled_verified(row):
        return row.get("settled_source")!="unverified" and row.get("settled") is not None

    required=list(dict.fromkeys((ccy,fee_ccy)))
    missing=[]
    for currency in required:
        row=ledger.get(currency)
        if not row or row.get("balance") is None:
            missing.append(currency);continue
        if not settled_verified(row) and not (not known_cash and row.get("balance_source")=="broker_native_balance"):
            missing.append(currency)
    if missing:
        reasons=[f"IBKR has not provided verified {currency} cash evidence; refresh before submitting" for currency in missing]
        return {**base,"allowed":False,"blockers":reasons}
    # Verified native trade-date balances estimate debt, never claim settled cash.
    # Known cash accounts retain strict settled-cash eligibility.
    def eligible_cash(row):
        if settled_verified(row):return _cash(row)
        return number(row["balance"]) if not known_cash and row.get("balance_source")=="broker_native_balance" else None

    fx,fee_fx=_fx(ledger[ccy]),_fx(ledger[fee_ccy])
    if ccy!=fee_ccy and (fx is None or fee_fx is None):
        return {**base,"allowed":False,"blockers":["Commission conversion FX is unverified"]}
    estimate,reserve=_fee_reserve(fee,notional if ccy==fee_ccy else notional*fx/fee_fx)
    cash=eligible_cash(ledger[ccy]);reserves={};reserved_shares=Decimal(0)
    pending_gross=Decimal(0);commitments_nzd=Decimal(0);blockers=[]
    complete_commitments=True
    for active in snapshot.get("open_orders",[]):
        total=positive(active["quantity"])
        # A status-only callback may lack a verified fill count. Reserving
        # the whole quantity is conservative for both cash and long shares.
        filled=Decimal(0) if active.get("filled_verified") is False else number(active["filled"])
        if not 0<=filled<=total:
            blockers.append("An open order has an unverified fill quantity");complete_commitments=False;continue
        remaining=total-filled
        if remaining<=0:continue
        if active.get("side")=="BUY":
            if active.get("type")!="LMT" or not active.get("currency") or not active.get("price"):
                blockers.append("An open buy order has an unbounded or unknown cost");complete_commitments=False;continue
            currency=active["currency"];other=ledger.get(currency)
            if other is None or eligible_cash(other) is None:
                blockers.append("An open buy order has unverified settlement currency");complete_commitments=False;continue
            cost=remaining*positive(active["price"]);other_fx=_fx(other)
            reservation=ceil_cent(cost+max(cost*Decimal(".01")+1,Decimal(1)))
            reserves[currency]=reserves.get(currency,Decimal(0))+reservation
            if other_fx is None:
                blockers.append("An open buy order has unverified FX");complete_commitments=False
            else:
                pending_gross+=cost*other_fx;commitments_nzd+=reservation*other_fx
            if currency!=fee_ccy:
                if other_fx is None or fee_fx is None:
                    blockers.append("An open order commission has unverified FX");complete_commitments=False
                else:
                    extra=ceil_cent(max(cost*other_fx/fee_fx*Decimal(".01")+1,Decimal(1)))
                    reserves[fee_ccy]=reserves.get(fee_ccy,Decimal(0))+extra;commitments_nzd+=extra*fee_fx
        elif active.get("side")=="SELL":
            if not str(active.get("conid","")).isdigit():
                if order["side"]=="SELL":blockers.append("An open sell has an unverified contract")
            elif str(active.get("conid"))==str(contract["conid"]):reserved_shares+=remaining
        else:blockers.append("An open order has unverified side");complete_commitments=False

    same_fee_currency=fee_ccy==ccy
    order_fee=reserve if same_fee_currency else Decimal(0)
    debit=notional+order_fee if order["side"]=="BUY" else order_fee
    available=cash-reserves.get(ccy,Decimal(0))
    fee_available=eligible_cash(ledger[fee_ccy])-reserves.get(fee_ccy,Decimal(0))
    fee_shortfall=not same_fee_currency and fee_available<reserve
    held=number(snapshot["positions"].get(str(contract["conid"]),"0"))
    nav=positive(snapshot["nav_nzd"]);gross=number(snapshot["gross_nzd"])
    if gross<0:raise Rejected("Broker gross position value is unavailable")
    sign=1 if order["side"]=="BUY" else -1
    leverage=None
    if fx is not None and fee_fx is not None and complete_commitments:
        denominator=nav-reserve*fee_fx
        if denominator<=0:raise Rejected("Equity after fees is unavailable")
        leverage=max(Decimal(0),gross+pending_gross+sign*notional*fx)/denominator
        if margin is not None:
            margin_fx=Decimal(1) if margin["currency"]=="NZD" else _fx(ledger.get(margin["currency"]))
            if margin_fx is not None:margin=_margin_matrix(fee,nav/margin_fx,denominator/margin_fx)
    balances_complete=all(
        row.get("balance") is not None and (settled_verified(row) or not known_cash and row.get("balance_source")=="broker_native_balance")
        for row in ledger.values())
    if not balances_complete:blockers.append("A native currency cash balance is unverified")
    deltas={ccy:-sign*notional}
    deltas[fee_ccy]=deltas.get(fee_ccy,Decimal(0))-reserve
    borrowing=_borrowing(ledger,reserves,deltas) if balances_complete and complete_commitments else None
    after_debt=bool(borrowing and any(number(row["after_loan"])>0 for row in borrowing["currencies"]))
    new_debt=bool(borrowing and any(number(row["additional_loan"])>0 for row in borrowing["currencies"]))
    negative_cash=any(eligible_cash(row) is not None and eligible_cash(row)<0 for row in ledger.values())
    pending_shortfall=any(total>eligible_cash(ledger[currency]) for currency,total in reserves.items())
    would_use_leverage=bool(fee_shortfall or after_debt or new_debt or leverage is None or (leverage>1 and order["side"]=="BUY") or
                           (order["side"]=="BUY" and (available<ceil_cent(debit) or negative_cash or pending_shortfall)))
    # Optional margin matrices are advisory. Only actual broker warnings,
    # rejection, known cash-account borrowing and insufficient verified credit
    # block otherwise valid attended orders. IBKR makes the final decision.
    credit=None
    if (margin is not None and not fee.get("rejected") and not fee.get("warning")
            and complete_commitments and leverage is not None and borrowing is not None):
        credit=_margin_credit(margin,order,ledger,commitments_nzd)
    margin_verified=credit is True and known_margin
    margin_credit="approved" if credit is True and known_margin else "insufficient" if credit is False else "unverified"
    if would_use_leverage and known_cash:
        if fee_shortfall:blockers.append(f"Insufficient {fee_ccy} settled cash for commission")
        if order["side"]=="BUY":
            if pending_shortfall:blockers.append("Existing buy orders exceed verified cash")
            if negative_cash:blockers.append("Existing negative currency cash balance")
            if available<ceil_cent(debit):blockers.append("Insufficient settled cash; this order would use borrowed funds")
            if leverage is not None and leverage>1:blockers.append("Projected leverage exceeds 1.00×")
        blockers.append("A verified cash account cannot borrow")
    if would_use_leverage and credit is False:
        blockers.append("IBKR estimated margin credit is insufficient")
    if leverage is None:blockers.append("Projected leverage or FX is unverified")
    if order["side"]=="BUY" and order["type"]=="MKT":
        if snapshot.get("cash_account") is not True and price_source!="real_time":
            blockers.append("Market buy requires a verified cash account or real-time quote; choose Limit to cap the price")
    if order["side"]=="SELL":
        if qty>held-reserved_shares or held<=0:
            blockers.append("Sell quantity exceeds available long shares (short selling is disabled)")
        if known_cash and same_fee_currency and available<reserve and (order["type"]=="MKT" or notional<reserve):
            blockers.append("Insufficient cash for commissions; use a funded limit sell")
    if fee.get("rejected"):blockers.append("IBKR did not accept the order preview")
    if fee.get("warning"):blockers.append("IBKR raised an order warning; review it in IBKR")
    unsettled=any(not settled_verified(ledger[currency]) for currency in required)
    financing="margin" if margin_verified and (would_use_leverage or unsettled) else "cash" if not would_use_leverage and not unsettled else "unverified"
    return {**base,"allowed":not blockers,"blockers":list(dict.fromkeys(blockers)),
            "estimated_fee":str(estimate),"fee_reserve":str(reserve),
            "cash_available":str(available) if settled_verified(ledger[ccy]) else None,
            "settled_cash_source":ledger[ccy].get("settled_source","broker_settled"),
            "fee_cash_source":ledger[fee_ccy].get("settled_source","broker_settled"),
            "cash_after_estimate":str(available-sign*notional-order_fee) if settled_verified(ledger[ccy]) else None,
            "available_shares":str(max(Decimal(0),held-reserved_shares)),
            "projected_leverage":str(leverage.quantize(Decimal(".0001"))) if leverage is not None else None,
            "would_use_leverage":would_use_leverage,"leverage_evidence":"verified" if leverage is not None and borrowing is not None else "unverified",
            "financing":financing,"margin":margin,"margin_evidence":"verified" if margin_verified else "unverified",
            "margin_credit":margin_credit,
            "borrowing":borrowing,"borrowing_evidence":"verified" if borrowing is not None else "unverified"}


def _no_new_borrowing(result, original):
    """Fresh recheck cannot increase any currency debt beyond the preview."""
    if result.get("would_use_leverage") and not original.get("would_use_leverage"):return False
    if result.get("borrowing") is None or original.get("borrowing") is None:return False
    before={r["currency"]:r for r in original["borrowing"]["currencies"]}
    for row in result["borrowing"]["currencies"]:
        prior=before.get(row["currency"],{})
        for key in ("after_loan","additional_loan"):
            if number(row[key])>number(prior.get(key,0)):return False
    return True


class ManualJournal:
    """Private atomic order fence; no automatic replay or scheduled execution."""
    def __init__(self,path):
        from pathlib import Path
        import json
        self.path=Path(path)
        self.data={"requests":{}}
        if self.path.exists():
            if self.path.is_symlink() or self.path.stat().st_mode & 0o077:
                raise Rejected("Unsafe manual order state file")
            self.data=json.loads(self.path.read_text())
            if not isinstance(self.data.get("requests"),dict):
                raise Rejected("Invalid manual order state")
    def put(self,key,value):
        self.put_many({key:value})

    def put_many(self,values):
        if not values:return
        from .history_import import atomic_json
        data={"requests":{**self.data["requests"],**{key:dict(value) for key,value in values.items()}}}
        atomic_json(self.path,data)
        self.data=data


class ManualTrade:
    """One-use preview, exact owner confirmation, durable order fence.

    No worker or timer calls submit. Only the authenticated HTTP action does.
    """
    def __init__(self, broker, journal, clock=time.time):
        self.broker, self.journal, self.clock = broker, journal, clock
        self.lock = threading.RLock()
        self.previews = {}
        self.replacements = {}
        self.monitor_last_attempt=None
        self.monitor_state=None

    def _record_monitor_state(self, state):
        if self.monitor_state!=state:
            event("manual_order_monitor",stage="snapshot",outcome=state)
            self.monitor_state=state

    def _reconcile(self,snapshot):
        if snapshot.get("authenticated") is not True:
            raise Rejected("Broker account not authenticated")
        _fresh(snapshot["timestamp"],self.clock())
        changes,summary=reconcile(self.journal.data["requests"],snapshot.get("orders"))
        self.journal.put_many(changes)
        for record in changes.values():
            event("manual_order_monitor",stage="reconciliation",outcome=record.get("monitor_issue") or "confirmed",
                  state=record["status"] if record.get("status") in ACKNOWLEDGED else "unknown")
        self._record_monitor_state(summary["state"])
        return {**summary,"checked_at":self.clock()}

    def monitor(self):
        """Read broker orders and persist confirmed observations only."""
        with self.lock:
            self.monitor_last_attempt=self.clock()
            try:
                lookup=getattr(self.broker,"manual_orders_snapshot",None)
                snapshot=lookup() if callable(lookup) else self.broker.manual_snapshot()
                summary=self._reconcile(snapshot)
                pending={record["ref"] for record in self.journal.data["requests"].values() if record.get("cancel_pending") and record.get("ref")}
                edit_pending={record["ref"] for record in self.journal.data["requests"].values() if record.get("amend_pending") and record.get("ref")}
                records={record.get("ref"):record for record in self.journal.data["requests"].values() if record.get("ref")}
                refs={ref for ref,record in records.items() if not record.get("terminal")}
                submission_times=display_submission_times(self.journal.data["requests"],snapshot["orders"])
                counts=Counter(row.get("ref") for row in snapshot["orders"])
                orders=[]
                for row,submission in zip(snapshot["orders"],submission_times):
                    ref=row.get("ref");record=records.get(ref,{})
                    eligible=ref in refs and ref not in pending|edit_pending
                    replacement=(eligible and counts[ref]==1 and record.get("reconciled") is True and not record.get("monitor_issue")
                                 and verified_perm_id(record.get("perm_id"))==verified_perm_id(row.get("perm_id"))
                                 and replaceable_order(row))
                    orders.append({**row,**submission,"cancel_pending":ref in pending,"amend_pending":ref in edit_pending,
                                   "editable":replacement,"replaceable":replacement,
                                   **(replacement_receipt(row,record) if counts[ref]==1 else {})})
                return {"orders":orders,"monitor":summary,"paper":self.broker.paper}
            except Exception:
                self._record_monitor_state("unavailable")
                count=sum(unresolved(record) for record in self.journal.data["requests"].values())
                return {"orders":[],"monitor":{"state":"unavailable","unresolved":count,
                        "alerts":[{"code":"broker_unavailable","count":count}],"checked_at":None},"paper":self.broker.paper}

    def background_monitor(self):
        # Resident maintenance invokes this on an existing verified session.
        # Throttle and never delay an attended order or trigger login.
        if not self.lock.acquire(blocking=False):return
        try:
            if not any(requires_monitor(r) for r in self.journal.data["requests"].values()):return
            now=self.clock()
            if self.monitor_last_attempt is not None and now-self.monitor_last_attempt<30:return
            self.monitor()
        finally:self.lock.release()

    def note_monitor_unavailable(self):
        if not self.lock.acquire(blocking=False):return
        try:
            if any(requires_monitor(r) for r in self.journal.data["requests"].values()):
                self._record_monitor_state("unavailable")
        finally:self.lock.release()

    def _checks(self, order, original=None):
        stage = "contract"
        try:
            contract = self.broker.manual_contract(order["symbol"])
            stage = "quote"
            quote = self.broker.manual_quote(contract) if order["type"] == "MKT" else None
            stage = "whatif"
            fee = self.broker.manual_whatif(order, contract)
            stage = "snapshot"
            snapshot = self.broker.manual_snapshot()
            stage = "risk"
            risk_snapshot=snapshot
            if original is not None:
                current=unique_original(snapshot.get("open_orders",[]),original)
                unique_original(snapshot.get("orders",[]),original)
                if str(contract["conid"])!=str(original["conid"]):
                    raise Rejected("Original order changed; refresh and preview again")
                risk_snapshot={**snapshot,"open_orders":[r for r in snapshot["open_orders"] if r is not current]}
            result = assess(order, contract, risk_snapshot, fee, quote, self.clock())
            # No token if debt/identity is internally inconsistent. Missing
            # optional margin credit fields alone are not an app-only veto.
            if (result.get("would_use_leverage") is not False or result.get("financing")=="margin") and not (
                type(result.get("would_use_leverage")) is bool
                and result.get("financing") in {"margin","unverified"}
                and result.get("account_capability") in {"margin","unknown"}
                and result.get("borrowing_evidence")=="verified"
                and result.get("margin_credit") in {"approved","unverified"}
                and isinstance(result.get("borrowing"),dict)):
                result["allowed"]=False
                if not result.get("blockers"):
                    result["blockers"]=["Borrowing evidence cannot be verified"]
        except Rejected as exc:
            # Never log broker payloads, prices, account data, or arbitrary messages.
            reasons = {"Broker commission currency is not verified for this order":"fee_currency",
                       "Broker fee estimate unavailable":"fee_range",
                       "金额无效":"invalid_money", "金额超出范围":"money_range",
                       "数值必须大于零":"nonpositive_money",
                       "Broker data expired; preview again":"stale_data",
                       "Broker gross position value is unavailable":"gross_missing"}
            code = getattr(exc, "code", reasons.get(str(exc),"rejected"))
            event("manual_preview_check",stage=stage,outcome="rejected",code=code)
            if not hasattr(exc,"code"):exc.code="manual_"+stage+"_"+code
            raise
        event("manual_preview_check",stage="risk",outcome="allowed" if result["allowed"] else "blocked")
        summary=self._reconcile(snapshot)
        if summary["unresolved"]:
            result["allowed"] = False
            result["blockers"].append("Previous submission is not yet reconciled; check IBKR orders")
        return result, contract

    def preview(self, raw):
        with self.lock:
            order = normalize(raw)
            result, contract = self._checks(order)
            self.previews = {k:v for k,v in self.previews.items() if v["expires"] >= self.clock()}
            if len(self.previews) >= 20:
                self.previews.pop(next(iter(self.previews)))
            token = secrets.token_hex(16) if result["allowed"] else None
            if token:
                self.previews[token] = {"order": order, "contract": contract, "result": result,
                                        "expires": self.clock()+30, "paper": self.broker.paper}
            return {**result, "order": order, "contract": contract, "token": token,
                    "paper": self.broker.paper}

    def preview_amend(self, raw):
        with self.lock:
            fields={"order_id","quantity","price"}
            if not isinstance(raw,dict) or set(raw) not in (fields,fields|{"type","session","tif"}):
                raise Rejected("Invalid edit fields")
            snapshot=self.broker.manual_orders_snapshot()
            rows=[r for r in snapshot["orders"] if str(r.get("id"))==raw["order_id"] and editable_order(r)]
            if len(rows)!=1:raise Rejected("This order is not editable in RadTrader")
            if self._reconcile(snapshot)["unresolved"]:
                raise Rejected("An earlier order action is unresolved")
            original={k:rows[0][k] for k in ("id","ref","perm_id","conid","symbol","currency","side","type","session","tif","quantity","price")}
            unique_original(snapshot["orders"],original)
            record=self.journal.data["requests"].get(original["ref"].removeprefix("rad-manual-"))
            if (not record or record.get("cancel_pending") or record.get("amend_pending") or record.get("terminal")
                    or not record.get("reconciled") or record.get("monitor_issue")
                    or record.get("perm_id")!=original["perm_id"] or record.get("order_id")!=original["id"]):
                raise Rejected("Order identity or previous action is not verified")
            order=normalize({**{k:original[k] for k in ("symbol","side","type","session","tif")},
                             **{k:v for k,v in raw.items() if k!="order_id"}})
            if order["session"]!=original["session"]:
                raise Rejected("Changing the trading session requires separate cancellation and a new preview")
            if same_terms(order,original):
                raise Rejected("Change quantity, price, order type or duration")
            result,contract=self._checks(order,original)
            self.previews={k:v for k,v in self.previews.items() if v["expires"]>=self.clock()}
            if len(self.previews)>=20:self.previews.pop(next(iter(self.previews)))
            token=secrets.token_hex(16) if result["allowed"] else None
            if token:self.previews[token]={"order":order,"contract":contract,"result":result,"amend":original,
                                         "expires":self.clock()+30,"paper":self.broker.paper}
            return {**result,"order":order,"token":token,"paper":self.broker.paper,"amend":True,
                    "original":order_terms(original)}

    def amend(self,token,confirmation):
        with self.lock:
            if not isinstance(token,str) or not re.fullmatch(r"[0-9a-f]{32}",token):
                raise Rejected("Invalid edit preview")
            preview=self.previews.pop(token,None)
            if not preview or "amend" not in preview or preview["expires"]<self.clock() or preview["paper"]!=self.broker.paper:
                raise Rejected("Edit preview expired or account changed")
            if confirmation!=("AMEND PAPER ORDER" if self.broker.paper else "AMEND LIVE ORDER"):
                raise Rejected("Confirm the exact account mode")
            original=preview["amend"];key=original["ref"].removeprefix("rad-manual-")
            record=self.journal.data["requests"].get(key)
            if not record or record.get("terminal") or record.get("amend_pending") or record.get("cancel_pending"):
                raise Rejected("Current order or an earlier action is unresolved")
            result,contract=self._checks(preview["order"],original)
            if (not result["allowed"] or not _no_new_borrowing(result,preview["result"]) or contract!=preview["contract"] or result["fee_currency"]!=preview["result"]["fee_currency"]
                    or number(result["fee_reserve"])>number(preview["result"]["fee_reserve"]) or preview["expires"]<self.clock()):
                raise Rejected("Broker or cash state changed; preview again")
            before,after=number(preview["result"]["notional"]),number(result["notional"])
            if (original["side"]=="BUY" and after>before) or (original["side"]=="SELL" and after<before):
                raise Rejected("Market price moved against this order; preview again")
            # Persist the full transition before any possible transport.
            record=self.journal.data["requests"][key]
            if (not record.get("reconciled") or record.get("monitor_issue") or record.get("terminal")
                    or record.get("perm_id")!=original["perm_id"] or record.get("order_id")!=original["id"]):
                raise Rejected("Original order no longer verified")
            self.replacements={k:v for k,v in self.replacements.items()
                               if v["expires"]>=self.clock() and v["original"]["ref"]!=original["ref"]}
            self.journal.put(key,{**record,"amend_pending":True,"terms":order_terms(original),
                                   "amend_target":order_terms(preview["order"]),"reconciled":False})
            try:
                response=self.broker.manual_amend(original,preview["order"],contract)
                if not isinstance(response,dict) or response.get("order_id")!=original["id"]:
                    raise Rejected("Unconfirmed edit")
                if response.get("amend_rejected") is True:
                    snapshot=self.broker.manual_orders_snapshot()
                    if snapshot.get("authenticated") is not True:raise Rejected("Account unverified")
                    _fresh(snapshot["timestamp"],self.clock())
                    unique_original(snapshot["orders"],original)
                    self.journal.put(key,{**record,"terms":order_terms(original)})
                    replacement=secrets.token_hex(16)
                    self.replacements[replacement]={"original":original,"paper":preview["paper"],"expires":self.clock()+30}
                    return {"status":"IBKR declined the edit. The original is still active and unfilled.",
                            "replacement_token":replacement}
                if response.get("status") not in {"Edit acknowledged by broker","Edit acknowledged"}:
                    raise Rejected("Unconfirmed edit")
            except Exception:
                event("manual_order_monitor",stage="amend",outcome="unknown")
                raise Rejected("Edit result unknown. Check IBKR Orders; do not repeat.") from None
            event("manual_order_monitor",stage="amend",outcome="acknowledged")
            return {"status":response.get("status","Edit submitted; awaiting broker confirmation")}

    def cancel(self, order_id, confirmation, replacement_token=None, session_change=None):
        with self.lock:
            if confirmation != ("CANCEL PAPER ORDER" if self.broker.paper else "CANCEL LIVE ORDER"):
                raise Rejected("Confirm the exact account mode")
            if not isinstance(order_id,str) or not re.fullmatch(r"[1-9][0-9]{0,19}",order_id):
                raise Rejected("Invalid order ID")
            snapshot=self.broker.manual_snapshot()
            original=None
            if session_change is not None:
                candidates=[r for r in snapshot["orders"] if r.get("id")==order_id and editable_order(r)]
                if (len(candidates)!=1 or session_change not in ("REGULAR","EXTENDED","ALL_DAY")
                        or candidates[0]["session"]==session_change):
                    raise Rejected("Trading session or original order changed")
                original=candidates[0]
            if replacement_token is not None:
                permit=self.replacements.pop(replacement_token,None) if isinstance(replacement_token,str) else None
                if (not permit or permit["expires"]<self.clock() or permit["paper"]!=self.broker.paper
                        or permit["original"]["id"]!=order_id):
                    raise Rejected("Replacement permission expired; review the current order")
                original=permit["original"]
            if original is not None:
                unique_original(snapshot["orders"],original)
                unique_original(snapshot["open_orders"],original)
                if self._reconcile(snapshot)["unresolved"]:raise Rejected("Original order not verified")
            matches=[r for r in snapshot["open_orders"] if r.get("id")==order_id and r.get("observed") is not False and re.fullmatch(r"rad-manual-[a-f0-9]{32}",str(r.get("ref","")))]
            if len(matches)!=1:
                raise Rejected("No matching active RadTrader manual order")
            row=matches[0]
            requests=self.journal.data["requests"]
            key=row["ref"].removeprefix("rad-manual-")
            if original is not None and (key not in requests or not requests[key].get("reconciled")
                    or requests[key].get("terminal") or requests[key].get("monitor_issue")):
                raise Rejected("Replacement requires an active verified order")
            record=requests.get(key,{"state":"accepted","ref":row["ref"],"time":self.clock(),"order_id":order_id,"status":row.get("status","Submitted")})
            if record.get("cancel_pending") or record.get("amend_pending"):
                raise Rejected("An order action is already pending; check IBKR Orders")
            if record.get("perm_id") and verified_perm_id(row.get("perm_id"))!=record["perm_id"]:
                raise Rejected("Broker order identity changed; check IBKR Orders")
            if record.get("order_id") and record["order_id"]!=order_id and not (
                    record.get("perm_id") and verified_perm_id(row.get("perm_id"))==record["perm_id"]):
                raise Rejected("Broker order identity changed; check IBKR Orders")
            if any(record.get(field) is not None and str(record[field])!=str(row.get(field))
                   for field in ("conid","currency","side")):
                raise Rejected("Broker order identity changed; check IBKR Orders")
            if record.get("quantity") is not None and number(record["quantity"])!=number(row.get("quantity")):
                raise Rejected("Broker order quantity changed; check IBKR Orders")
            if verified_perm_id(row.get("perm_id")):record={**record,"perm_id":verified_perm_id(row["perm_id"])}
            self.journal.put(key,{**record,"order_id":order_id,"cancel_pending":True})
            event("manual_order_monitor",stage="cancel",outcome="requested")
            try:
                if original is not None:
                    return self.broker.manual_cancel(order_id,row["ref"],record["perm_id"],original)
                return (self.broker.manual_cancel(order_id,row["ref"],record["perm_id"]) if record.get("perm_id")
                        else self.broker.manual_cancel(order_id,row["ref"]))
            except Exception:
                event("manual_order_monitor",stage="cancel",outcome="unknown")
                raise Rejected("Cancellation result unknown. Check IBKR Orders; do not repeat.") from None

    def submit(self, token, confirmation):
        with self.lock:
            if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token):
                raise Rejected("Invalid preview")
            if token in self.journal.data["requests"]:
                previous = self.journal.data["requests"][token]
                return {k:previous[k] for k in ("state","order_id","status") if k in previous}
            preview = self.previews.pop(token, None)
            if not preview or "amend" in preview or preview["expires"] < self.clock() or preview["paper"] != self.broker.paper:
                raise Rejected("Preview expired or account changed")
            if confirmation != ("SUBMIT PAPER ORDER" if preview["paper"] else "SUBMIT LIVE ORDER"):
                raise Rejected("Confirm the exact order and account mode")
            result, contract = self._checks(preview["order"])
            if not result["allowed"] or not _no_new_borrowing(result,preview["result"]) or contract != preview["contract"]:
                raise Rejected("Broker or cash state changed; preview again")
            if (result["fee_currency"]!=preview["result"]["fee_currency"] or
                    number(result["fee_reserve"]) > number(preview["result"]["fee_reserve"])):
                raise Rejected("Commission changed; preview again")
            if preview["order"]["side"]=="BUY" and number(result["notional"]) > number(preview["result"]["notional"]):
                raise Rejected("Price increased; preview again")
            if preview["order"]["side"]=="SELL" and number(result["notional"]) < number(preview["result"]["notional"]):
                raise Rejected("Price decreased; preview again")
            if preview["expires"] < self.clock():
                raise Rejected("Preview expired during recheck")
            ref = "rad-manual-" + token
            record = {"state":"pending","ref":ref,"time":self.clock(),"quantity":str(preview["order"]["quantity"]),
                      "side":preview["order"]["side"],"currency":contract["currency"],"conid":str(contract["conid"])}
            self.journal.put(token, record)
            try:
                response = self.broker.manual_submit(preview["order"], contract, ref)
                if (not isinstance(response, dict) or not str(response.get("order_id","")).isdigit()
                        or response.get("status") not in {"Submitted","PreSubmitted","Filled"}):
                    raise Rejected("Unconfirmed order")
            except Exception:
                self.journal.put(token, {**record,"state":"unknown"})
                event("manual_order_monitor",stage="submit",outcome="unknown")
                raise Rejected("Broker result unknown. Check IBKR Orders; do not re-submit.") from None
            accepted = {**record,"state":"accepted","order_id":str(response["order_id"]),"status":response["status"]}
            perm_id=verified_perm_id(response.get("perm_id"))
            if perm_id:accepted["perm_id"]=perm_id
            self.journal.put(token, accepted)
            event("manual_order_monitor",stage="submit",outcome="acknowledged")
            return {k:accepted[k] for k in ("state","order_id","status")}
