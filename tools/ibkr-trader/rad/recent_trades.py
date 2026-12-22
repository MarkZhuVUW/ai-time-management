"""Read recently exposed SDK executions, independently of trading permission."""
import hashlib
import re
import threading
from datetime import datetime
from .risk import Rejected,number,positive

def read_recent(reader):
    """Use the authenticated broker session without enabling order execution."""
    with reader.lock:
        identity=reader.history_identity()
        if not identity:raise Rejected("请先验证 IBKR 账户")
        session=reader.session
        req_id=session.quote_sequence;session.quote_sequence+=1
        request={"event":threading.Event(),"rows":[],"error":None}
        session.execution_requests[req_id]=request
        try:
            query=reader._sdk_object("ibapi.execution","ExecutionFilter")
            query.acctCode=identity
            session.client.reqExecutions(req_id,query)
            reader._wait_event(request["event"])
            if request["error"] is not None:raise Rejected("IBKR 最近成交查询失败")
            if reader.history_identity()!=identity:raise Rejected("IBKR 成交账户发生变化")
            with session.mutex:
                rows=list(request["rows"]);commissions=dict(session.commissions)
        finally:session.execution_requests.pop(req_id,None)
        trades={};conflicts=set();partial=False
        for contract,execution in rows:
            if getattr(execution,"acctNumber",None)!=identity:raise Rejected("IBKR 成交账户不匹配")
            try:
                ident=getattr(execution,"execId",None)
                if not isinstance(ident,str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}",ident):raise ValueError()
                symbol=getattr(contract,"localSymbol","") or getattr(contract,"symbol","")
                currency=getattr(contract,"currency","");asset=getattr(contract,"secType","")
                if not symbol or len(symbol)>80 or not re.fullmatch(r"[A-Z]{3}",currency) or not asset:raise ValueError()
                side={"BOT":"BUY","SLD":"SELL"}[execution.side]
                qty=positive(execution.shares);price=positive(execution.price)
                # TWS shows account/Gateway-local time; preserve the actual
                # date/time text rather than guessing a conversion zone.
                match=re.match(r"^(\d{4})-?(\d{2})-?(\d{2})[ T-]+(\d{2}):(\d{2}):(\d{2})(?:\s+.*)?$",str(execution.time).strip())
                if not match:raise ValueError()
                y,m,d,h,mi,se=match.groups()
                dt=datetime(int(y),int(m),int(d),int(h),int(mi),int(se))
                fee=commissions.get(ident,{})
                commission=None;fee_ccy=fee.get("currency")
                if fee_ccy and re.fullmatch(r"[A-Z]{3}",fee_ccy):
                    try:commission=str(-number(fee.get("commission")))
                    except Rejected:pass
                proceeds=str(qty*price*(1 if side=="SELL" else -1)) if asset=="STK" else None
                row={"date":dt.date().isoformat(),"time":dt.time().isoformat(),"symbol":symbol,
                     "currency":currency,"side":side,"quantity":str(qty),"price":str(price),"asset":asset,
                     "conid":str(getattr(contract,"conId","")),"commission":commission,
                     "execution_fingerprint":hashlib.sha256(ident.encode()).hexdigest(),
                     "commission_currency":fee_ccy,"proceeds":proceeds,"net_cash":None}
                if ident in trades and row!=trades[ident]:conflicts.add(ident);partial=True
                else:trades[ident]=row
            except (ValueError,KeyError,AttributeError,TypeError,Rejected):partial=True
        result=sorted((row for key,row in trades.items() if key not in conflicts),
                      key=lambda row:(row["date"],row["time"]),reverse=True)
        return {"rows":result,"status":"partial" if partial else "ready",
                "queried_at":reader.clock(),"source":"IBKR recent SDK executions"}

def without_archive_duplicates(recent, archive):
    """Confirm with Flex first, query only newer or unmatched available dates.

    Historical and recent IB IDs are compared where provided, and the
    last available archive date excludes uncertain legacy-ID overlap.
    Do not leak execution identifiers into the response.
    """
    rows=archive.get("rows",[])
    covered=archive.get("confirmed_through")
    cutoff=max([r["date"] for r in rows]+([covered] if covered else []),default=None)
    identities={r["execution_fingerprint"] for r in rows if r.get("execution_fingerprint")}
    retained=[{k:v for k,v in row.items() if k!="execution_fingerprint"} for row in recent["rows"]
              if (not cutoff or row["date"]>cutoff) and row.get("execution_fingerprint") not in identities]
    return {**recent,"rows":retained,"archive_cutoff":cutoff}
