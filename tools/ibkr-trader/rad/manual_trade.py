"""Attended stock order tickets; no scheduler or implicit broker writes."""
import re
import secrets
import threading
import time
from decimal import Decimal

from .risk import Rejected, number, positive, ceil_cent
from .eventlog import event
from .manual_monitor import ACKNOWLEDGED, reconcile, unresolved, requires_monitor, verified_perm_id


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


def editable_order(row):
    """Only a broker-owned, freshly observed, entirely unfilled limit order."""
    try:
        return (row.get("modifiable") is True and row.get("observed") is True
                and row.get("active") is True and row.get("status") in {"Submitted","PreSubmitted"}
                and row.get("type")=="LMT" and row.get("session") in {"REGULAR","EXTENDED","ALL_DAY"}
                and row.get("tif") in {"DAY","GTC"} and row.get("currency")=="USD"
                and row.get("side") in {"BUY","SELL"} and verified_perm_id(row.get("perm_id")) is not None
                and re.fullmatch(r"[1-9][0-9]{0,19}",str(row.get("id",""))) is not None
                and re.fullmatch(r"rad-manual-[a-f0-9]{32}",str(row.get("ref",""))) is not None
                and row.get("filled_verified") is True and number(row.get("filled"))==0
                and positive(row.get("quantity"))==number(row["quantity"]).to_integral_value()
                and positive(row.get("price"))>0)
    except (Rejected,KeyError,TypeError):return False


def same_edit_order(row, original):
    try:
        return (editable_order(row) and all(str(row.get(k))==str(original.get(k))
                 for k in ("id","ref","perm_id","conid","symbol","currency","side","type","session","tif"))
                and all(number(row.get(k))==number(original.get(k)) for k in ("quantity","price")))
    except Rejected:return False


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


def assess(order, contract, snapshot, fee, quote, now):
    """Compute cash and projected gross leverage; fail closed on missing data.

    Preview may show a blocked ticket so the user can adjust it. Only a valid,
    freshly rechecked ticket can reach the explicit user submission endpoint.
    """
    if snapshot.get("authenticated") is not True:
        raise Rejected("Broker account not authenticated")
    _fresh(snapshot["timestamp"], now)
    qty = number(order["quantity"])
    ccy = contract["currency"]
    ledger = snapshot["cash"]
    fee_ccy=fee.get("currency")
    if not isinstance(fee_ccy,str) or not re.fullmatch(r"[A-Z]{3}",fee_ccy):
        raise Rejected("Broker commission currency is not verified for this order")
    if order["type"] == "MKT":
        _fresh(quote["timestamp"], now)
        bid, ask = positive(quote["bid"]), positive(quote["ask"])
        if ask < bid:
            raise Rejected("Broker quote is inconsistent")
        price = ask if order["side"] == "BUY" else bid
    else:
        price = positive(order["price"])
    price_source=quote.get("quote_source","real_time") if order["type"]=="MKT" else "limit"
    if price_source not in {"real_time","delayed","limit"}:
        raise Rejected("Broker quote source is not verified")
    notional = qty * price
    # IBKR WhatIf may quote fees in the account base currency while a stock
    # settles in USD. Keep the original quoted currency; verify both
    # ledgers and never silently assume a currency conversion or borrowing.
    missing=[currency for currency in dict.fromkeys((ccy,fee_ccy))
             if currency not in ledger or ledger[currency].get("settled_source")=="unverified"]
    if missing:
        estimate,_=_fee_reserve(fee,Decimal(0))
        return {"allowed":False,"blockers":[f"IBKR has not provided verified {currency} settled cash; refresh before submitting" for currency in missing],
                "currency":ccy,"fee_currency":fee_ccy,"estimated_price":str(price),"price_source":price_source,"notional":str(ceil_cent(notional)),
                "estimated_fee":str(estimate),"fee_source":fee.get("fee_source","broker_estimate"),"fee_reserve":None,"cash_available":None,
                "cash_after_estimate":None,"available_shares":None,"projected_leverage":None,
                "settled_cash_source":None,"fee_cash_source":None,
                "margin_impact":fee.get("margin_impact"),"margin_currency":fee.get("margin_currency"),
                "would_use_leverage":True,"leverage_evidence":"unverified"}
    fx = positive(ledger[ccy]["fx_nzd"])
    fee_fx=positive(ledger[fee_ccy]["fx_nzd"])
    estimate,reserve=_fee_reserve(fee,notional*fx/fee_fx)
    cash = _cash(ledger[ccy])
    reserves = {}
    reserved_shares = Decimal(0)
    pending_gross = Decimal(0)
    blockers = []
    for active in snapshot.get("open_orders", []):
        remaining = number(active["quantity"]) - number(active["filled"])
        if remaining <= 0:
            continue
        if active.get("side") == "BUY":
            if active.get("type") != "LMT" or not active.get("currency") or not active.get("price"):
                blockers.append("An open buy order has an unbounded or unknown cost")
                continue
            other = ledger.get(active["currency"])
            if other is None:
                blockers.append("An open buy order has unverified settlement currency")
                continue
            cost = remaining * positive(active["price"])
            pending_gross += cost * positive(other["fx_nzd"])
            reserve_for_order=ceil_cent(cost + max(cost * Decimal(".01") + 1, Decimal(1)))
            reserves[active["currency"]]=reserves.get(active["currency"],Decimal(0))+reserve_for_order
            # Another outstanding buy's exact fee currency is not known;
            # reserve an additional converted fee buffer if different.
            if active["currency"]!=fee_ccy:
                extra=ceil_cent(max(cost*positive(other["fx_nzd"])/fee_fx*Decimal(".01")+1,Decimal(1)))
                reserves[fee_ccy]=reserves.get(fee_ccy,Decimal(0))+extra
        elif active.get("side") == "SELL":
            if not str(active.get("conid","")).isdigit():
                if order["side"]=="SELL":blockers.append("An open sell has an unverified contract")
            elif str(active.get("conid")) == str(contract["conid"]):
                reserved_shares += remaining
        else:
            blockers.append("An open order has unverified side")
    same_fee_currency=fee_ccy==ccy
    order_fee=reserve if same_fee_currency else Decimal(0)
    debit = notional + order_fee if order["side"] == "BUY" else order_fee
    available = cash - reserves.get(ccy,Decimal(0))
    fee_available=_cash(ledger[fee_ccy])-reserves.get(fee_ccy,Decimal(0))
    fee_shortfall=not same_fee_currency and fee_available<reserve
    positions = snapshot["positions"]
    held = number(positions.get(str(contract["conid"]), "0"))
    nav = positive(snapshot["nav_nzd"])
    gross = number(snapshot["gross_nzd"])
    if gross < 0:
        raise Rejected("Broker gross position value is unavailable")
    denominator = nav - reserve * fee_fx
    if denominator <= 0:
        raise Rejected("Equity after fees is unavailable")
    sign = 1 if order["side"] == "BUY" else -1
    leverage = max(Decimal(0), gross + pending_gross + sign * notional * fx) / denominator
    negative_cash=any(_cash(row) < 0 for row in ledger.values())
    pending_shortfall=any(total>_cash(ledger[currency]) for currency,total in reserves.items())
    if fee_shortfall:
        blockers.append(f"Insufficient {fee_ccy} settled cash for commission")
    if order["side"] == "BUY":
        if pending_shortfall:
            blockers.append("Existing buy orders exceed verified cash")
        if negative_cash:
            blockers.append("Existing negative currency cash balance")
        if available < ceil_cent(debit):
            blockers.append("Insufficient settled cash; this order would use borrowed funds")
        if leverage > 1:
            blockers.append("Projected leverage exceeds 1.00×")
        # Unbounded market buys on a margin/unknown account cannot promise
        # no borrowing. Only broker-confirmed cash accounts qualify.
        if order["type"] == "MKT" and snapshot.get("cash_account") is not True:
            blockers.append("Market buy requires a verified cash-only account; choose Limit to cap the price")
    else:
        if qty > held - reserved_shares or held <= 0:
            blockers.append("Sell quantity exceeds available long shares (short selling is disabled)")
        if same_fee_currency and available < reserve and (order["type"]=="MKT" or notional < reserve):
            blockers.append("Insufficient cash for commissions; use a funded limit sell")
    if fee.get("rejected"):
        blockers.append("IBKR did not accept the order preview")
    if fee.get("warning"):
        blockers.append("IBKR raised an order warning; review it in IBKR")
    return {"allowed": not blockers, "blockers": list(dict.fromkeys(blockers)), "currency": ccy,
            "estimated_price": str(price), "price_source":price_source, "notional": str(ceil_cent(notional)),
            "estimated_fee": str(estimate), "fee_source":fee.get("fee_source","broker_estimate"), "fee_currency":fee_ccy, "fee_reserve": str(reserve),
            "cash_available": str(available),
            "settled_cash_source":ledger[ccy].get("settled_source","broker_settled"),
            "fee_cash_source":ledger[fee_ccy].get("settled_source","broker_settled"),
            "cash_after_estimate": str(available - notional - order_fee if order["side"] == "BUY"
                                       else available + notional - order_fee),
            "available_shares": str(max(Decimal(0), held-reserved_shares)),
            "projected_leverage": str(leverage.quantize(Decimal(".0001"))),
            "margin_impact": fee.get("margin_impact"), "margin_currency":fee.get("margin_currency"),
            "would_use_leverage": bool(fee_shortfall or (order["side"] == "BUY" and
                (available < ceil_cent(debit) or leverage > 1 or negative_cash or pending_shortfall)))}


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
                refs={record.get("ref") for record in self.journal.data["requests"].values() if not record.get("terminal")}
                orders=[{**row,"cancel_pending":row.get("ref") in pending,
                         "amend_pending":row.get("ref") in edit_pending,
                         "editable":editable_order(row) and row.get("ref") in refs and row.get("ref") not in pending|edit_pending}
                        for row in snapshot["orders"]]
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
                rows=[r for r in snapshot.get("open_orders",[]) if same_edit_order(r,original)]
                if len(rows)!=1 or str(contract["conid"])!=str(original["conid"]):
                    raise Rejected("Original order changed; refresh and preview again")
                risk_snapshot={**snapshot,"open_orders":[r for r in snapshot["open_orders"] if r is not rows[0]]}
            result = assess(order, contract, risk_snapshot, fee, quote, self.clock())
            # Defense in depth: a leveraged or indeterminate preview can
            # never mint a submit token, even if a risk result is inconsistent.
            if result.get("would_use_leverage") is not False:
                result["allowed"]=False
                if not result.get("blockers"):
                    result["blockers"]=["Borrowed funds or leverage cannot be ruled out"]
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
            if not isinstance(raw,dict) or set(raw)!={"order_id","quantity","price"}:
                raise Rejected("Invalid edit fields")
            snapshot=self.broker.manual_orders_snapshot()
            self._reconcile(snapshot)
            rows=[r for r in snapshot["orders"] if str(r.get("id"))==raw["order_id"] and editable_order(r)]
            if len(rows)!=1:raise Rejected("This order is not editable in RadTrader")
            original={k:rows[0][k] for k in ("id","ref","perm_id","conid","symbol","currency","side","type","session","tif","quantity","price")}
            record=self.journal.data["requests"].get(original["ref"].removeprefix("rad-manual-"))
            if not record or record.get("cancel_pending") or record.get("amend_pending") or record.get("terminal"):
                raise Rejected("Order identity or previous action is not verified")
            order=normalize({**{k:original[k] for k in ("symbol","side","type","session","tif")},
                             "quantity":raw["quantity"],"price":raw["price"]})
            if number(order["quantity"])==number(original["quantity"]) and number(order["price"])==number(original["price"]):
                raise Rejected("Change quantity or limit price")
            result,contract=self._checks(order,original)
            self.previews={k:v for k,v in self.previews.items() if v["expires"]>=self.clock()}
            if len(self.previews)>=20:self.previews.pop(next(iter(self.previews)))
            token=secrets.token_hex(16) if result["allowed"] else None
            if token:self.previews[token]={"order":order,"contract":contract,"result":result,"amend":original,
                                         "expires":self.clock()+30,"paper":self.broker.paper}
            return {**result,"order":order,"token":token,"paper":self.broker.paper,"amend":True}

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
            if (not result["allowed"] or contract!=preview["contract"] or result["fee_currency"]!=preview["result"]["fee_currency"]
                    or number(result["fee_reserve"])>number(preview["result"]["fee_reserve"]) or preview["expires"]<self.clock()):
                raise Rejected("Broker or cash state changed; preview again")
            # Persist before transport. The monitor must confirm the exact
            # amended quantity and price; no automatic replays after ambiguity.
            record=self.journal.data["requests"][key]
            self.journal.put(key,{**record,"amend_pending":True,
                "amend_quantity":str(preview["order"]["quantity"]),"amend_price":str(preview["order"]["price"]),
                "amend_prior_price":str(original["price"]),"reconciled":False})
            try:
                response=self.broker.manual_amend(original,preview["order"],contract)
                if not isinstance(response,dict) or response.get("order_id")!=original["id"]:
                    raise Rejected("Unconfirmed edit")
            except Exception:
                event("manual_order_monitor",stage="amend",outcome="unknown")
                raise Rejected("Edit result unknown. Check IBKR Orders; do not repeat.") from None
            event("manual_order_monitor",stage="amend",outcome="acknowledged")
            return {"status":response.get("status","Edit submitted; awaiting broker confirmation")}

    def cancel(self, order_id, confirmation):
        with self.lock:
            if confirmation != ("CANCEL PAPER ORDER" if self.broker.paper else "CANCEL LIVE ORDER"):
                raise Rejected("Confirm the exact account mode")
            if not isinstance(order_id,str) or not re.fullmatch(r"[1-9][0-9]{0,19}",order_id):
                raise Rejected("Invalid order ID")
            snapshot=self.broker.manual_snapshot()
            matches=[r for r in snapshot["open_orders"] if r.get("id")==order_id and r.get("observed") is not False and re.fullmatch(r"rad-manual-[a-f0-9]{32}",str(r.get("ref","")))]
            if len(matches)!=1:
                raise Rejected("No matching active RadTrader manual order")
            row=matches[0]
            requests=self.journal.data["requests"]
            key=row["ref"].removeprefix("rad-manual-")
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
            if not result["allowed"] or contract != preview["contract"]:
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
