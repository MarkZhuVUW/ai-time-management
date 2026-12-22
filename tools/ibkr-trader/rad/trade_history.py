"""Read broker-confirmed executions from the existing private Flex archive.

No synthetic executions, no broker requests, and no account identifiers in
the response. Coverage describes statements with execution-level evidence.
"""
import gzip
import hashlib
import re
import threading
import xml.etree.ElementTree as ET
from datetime import date, timedelta, datetime
from decimal import Decimal
from .risk import Rejected, number, positive

EMPTY = {"rows": [], "coverage": [], "confirmed_through": None,
         "complete_since_inception": False, "cost_basis": {},
         "status": "not_available"}

def _date(raw):
    value = str(raw or "").replace("-", "")[:8]
    return datetime.strptime(value, "%Y%m%d").date()

def _row(item, account, start, end):
    if item.get("accountId") != account:
        raise Rejected("Trade account mismatch")
    ident = item.get("tradeID") or item.get("ibExecID") or item.get("transactionID")
    symbol, conid, asset, currency = (item.get(k) for k in ("symbol", "conid", "assetCategory", "currency"))
    if not ident or len(ident)>128 or not symbol or len(symbol)>80 or not asset or not re.fullmatch(r"[A-Z]{3}",currency or ""):
        raise Rejected("Incomplete execution")
    timestamp = item.get("dateTime") or item.get("tradeDate")
    trade_day = _date(timestamp)
    if not start <= trade_day <= end:
        raise Rejected("Execution outside statement")
    # Flex timestamp is broker-local; do not invent a timezone or execution time.
    match = re.fullmatch(r"\d{4}-?\d{2}-?\d{2}[; T](\d{2}):?(\d{2}):?(\d{2})",timestamp)
    time = ":".join(match.groups()) if match else None
    if time: datetime.strptime(time,"%H:%M:%S")
    qty, price = number(item.get("quantity")), positive(item.get("tradePrice"))
    side = item.get("buySell","").upper()
    if side not in ("BUY","SELL") or qty==0 or (qty>0)!=(side=="BUY"):
        raise Rejected("Invalid execution quantity")
    def optional(name):
        return str(number(item.get(name))) if item.get(name) not in (None,"") else None
    commission, proceeds, taxes = optional("ibCommission"), optional("proceeds"), optional("taxes")
    net_cash = optional("netCash")
    fee_currency = item.get("ibCommissionCurrency")
    cost_ok = (asset=="STK" and bool(re.fullmatch(r"[1-9][0-9]{0,15}",conid or "")) and
               commission is not None and fee_currency==currency and proceeds is not None and
               ((number(proceeds)<0)==(side=="BUY")) and
               abs(number(proceeds) + qty*price) <= Decimal("0.05"))
    # NetCash is IBKR proceeds + tax + commission. Prefer it, and verify
    # the arithmetic when all components are present.
    if cost_ok:
        expected = number(proceeds)+number(commission)+(number(taxes) if taxes is not None else Decimal(0))
        if net_cash is None and taxes is None: cost_ok=False
        elif net_cash is not None and taxes is not None and abs(number(net_cash)-expected)>Decimal("0.02"):
            cost_ok=False
        elif net_cash is None: net_cash=str(expected)
    if item.get("origTradeID") not in (None,"","0") or item.get("originalTradeID") not in (None,"","0"):
        cost_ok=False
    row = {"date": trade_day.isoformat(), "time":time, "symbol":symbol,
           "conid":conid,"asset":asset,"currency":currency,"side":side,
           "quantity":str(abs(qty)),"price":str(price),"commission":commission,
           "commission_currency":fee_currency,"proceeds":proceeds,"net_cash":net_cash,
           "cost_eligible":cost_ok,
           "execution_fingerprint":hashlib.sha256(item.get("ibExecID").encode()).hexdigest() if item.get("ibExecID") else None}
    return ident,row

def _merge_spans(spans):
    merged=[]
    for start,end in sorted(spans):
        if merged and start<=merged[-1][1]+timedelta(days=1):
            merged[-1]=(merged[-1][0],max(merged[-1][1],end))
        else: merged.append((start,end))
    return merged

def _costs(rows, complete, through, unsafe, affected):
    if not complete or unsafe:return {}
    grouped={}
    for row in rows:
        if row["asset"]=="STK":
            grouped.setdefault(row["conid"],[]).append(row)
    result={}
    for conid, executions in grouped.items():
        if conid in affected:continue
        qty=Decimal(0); invested=Decimal(0); currency=None; valid=True
        # An unknown intraday ordering prevents claiming the start of
        # an open cycle when both buys and sells occur that day.
        days={}
        for row in executions:days.setdefault(row["date"],[]).append(row)
        if any(any(r["time"] is None for r in day) and len({r["side"] for r in day})>1 for day in days.values()):
            continue
        if any(len({r["side"] for r in day if r["time"]==t})>1 for day in days.values() for t in {r["time"] for r in day}):
            continue
        for row in sorted(executions,key=lambda r:(r["date"],r["time"] or "")):
            if not row["cost_eligible"] or currency not in (None,row["currency"]):
                valid=False;break
            currency=row["currency"]
            qty+=number(row["quantity"])*(1 if row["side"]=="BUY" else -1)
            invested-=number(row["net_cash"])
            if qty<0:valid=False;break
            if qty==0:invested=Decimal(0)
        if valid and qty>0:
            result[conid]={"quantity":str(qty),"currency":currency,
                           "effective_cost":str(invested/qty),"confirmed_through":through}
    return result

def read_statements(documents, account, account_opened):
    """Return all unique verifiable execution rows, not summary/order duplicates."""
    by_id={}; conflicted=set(); spans=[]; unsafe=False; affected=set(); incomplete=False
    for raw in documents:
        try:
            if len(raw)>4_000_000 or b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():raise ValueError()
            root=ET.fromstring(raw)
            if root.tag!="FlexQueryResponse":raise ValueError()
            for statement in root.findall("./FlexStatements/FlexStatement"):
                if statement.get("accountId")!=account:raise ValueError()
                first,last=_date(statement.get("fromDate")),_date(statement.get("toDate"))
                if first>last:raise ValueError()
                section=statement.find("Trades")
                if section is None:continue
                # Cash transfers and unrelated corporate actions do not alter
                # a given stock's trade basis. Suppress only affected conids;
                # a security event with unidentified stock scope is uncertain.
                for path in ("./CorporateActions/CorporateAction","./Transfers/Transfer"):
                    for action in statement.findall(path):
                        category=(action.get("assetCategory") or "").upper()
                        kind=(action.get("type") or "").upper().strip()
                        if category=="CASH" or (not category and kind in {"CASH","CASH TRANSFER"}):
                            continue
                        if category and category!="STK":continue
                        conids={action.get(key) for key in ("conid","fromConid","toConid","newConid","oldConid")}
                        conids={key for key in conids if re.fullmatch(r"[1-9][0-9]{0,15}",key or "")}
                        if conids:affected.update(conids)
                        else:unsafe=True
                verified=True; has_execution=False; has_summary=False
                for item in section:
                    level=item.get("levelOfDetail","").upper()
                    if item.tag!="Trade" or level not in ("EXECUTION","EXECUTIONS"):
                        has_summary=True;continue
                    has_execution=True
                    try: ident,row=_row(item,account,first,last)
                    except (Rejected,ValueError,TypeError):
                        verified=False;continue
                    if ident in by_id:
                        old=by_id[ident]
                        if {k:v for k,v in old.items() if k!="execution_fingerprint"}!={k:v for k,v in row.items() if k!="execution_fingerprint"} or (old.get("execution_fingerprint") and row.get("execution_fingerprint") and old["execution_fingerprint"]!=row["execution_fingerprint"]):
                            conflicted.add(ident);verified=False
                        elif row.get("execution_fingerprint"):by_id[ident]=row
                    else:by_id[ident]=row
                if verified and (has_execution or not has_summary):spans.append((first,last))
                else:incomplete=True
        except (ValueError,ET.ParseError,TypeError):incomplete=True
    for ident in conflicted:by_id.pop(ident,None)
    rows=sorted(by_id.values(),key=lambda r:(r["date"],r["time"] or "",r["symbol"]),reverse=True)
    merged=_merge_spans(spans)
    coverage=[{"start":a.isoformat(),"end":b.isoformat()} for a,b in merged]
    through=coverage[-1]["end"] if coverage else None
    opened=_date(account_opened) if account_opened else None
    complete=bool(opened and len(merged)==1 and merged[0][0]<=opened and not incomplete and not conflicted)
    return {"rows":rows,"coverage":coverage,"confirmed_through":through,
            "complete_since_inception":complete,
            "cost_basis":_costs(rows,complete,through,unsafe,affected),
            "status":"complete" if complete else "partial" if rows or coverage else "not_available"}

class ArchiveTradeHistory:
    def __init__(self, store):
        self.store=store
        self._cache={}
        self._lock=threading.RLock()

    def read(self, account, account_opened):
        if not account:return dict(EMPTY)
        with self._lock:
            root=self.store.archive_dir(account)
            files=sorted(root.glob("*.xml.gz"))
            fingerprint=(account_opened,tuple((p.name,meta.st_mtime_ns,meta.st_size,meta.st_mode,meta.st_ino)
                for p in files for meta in (p.lstat(),)))
            cached=self._cache.get(account)
            if cached and cached[0]==fingerprint:return cached[1]
            failed=False
            def documents():
                nonlocal failed
                for p in files:
                    try:
                        if p.is_symlink() or p.stat().st_mode&0o077 or not re.fullmatch(r"[a-f0-9]{64}\.xml\.gz",p.name):raise ValueError()
                        with gzip.open(p,"rb") as f:raw=f.read(4_000_001)
                        if len(raw)>4_000_000 or hashlib.sha256(raw).hexdigest()!=p.name[:64]:raise ValueError()
                        yield raw
                    except (OSError,EOFError,ValueError):failed=True
            result=read_statements(documents(),account,account_opened)
            if failed:
                result.update(complete_since_inception=False,cost_basis={},status="partial")
            # Bounded account cache; no additional private disk copy.
            if len(self._cache)>=8:self._cache.clear()
            self._cache[account]=(fingerprint,result)
            return result
