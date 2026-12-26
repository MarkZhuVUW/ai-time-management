"""Conservative read-only reconciliation of attended manual orders.

No broker dispatch, automatic retries, or inference from an absent order.
The private journal retains durable idempotency fences across restarts.
"""
import re
from .risk import Rejected, number

TERMINAL={"Filled","Cancelled","Canceled","ApiCancelled","Rejected"}
ACKNOWLEDGED={"Submitted","PreSubmitted","PendingCancel"}|TERMINAL
MAX_TRACKED=200

def verified_perm_id(value):
    """IBKR Host order identifier (int64); zero and SDK unset are not IDs."""
    if isinstance(value,bool) or not re.fullmatch(r"[1-9][0-9]{0,18}",str(value or "")):return None
    return str(value) if int(value)<2**63-1 else None

def unresolved(record):
    return not record.get("terminal") or record.get("cancel_pending") is True

def requires_monitor(record):
    return unresolved(record) or bool(record.get("monitor_issue"))

def order_terms(order):
    return {field:order[field] for field in ("type","session","tif","quantity","price")}

def same_terms(row, expected):
    """Compare the whole edit, including the intentional absence of a market price."""
    try:
        if any(not expected[k] or row.get(k)!=expected[k] for k in ("type","session","tif")):
            return False
        if number(row["quantity"])!=number(expected["quantity"]):return False
        if expected["type"]=="MKT":
            return row.get("price") in (None,"") and expected["price"] in (None,"")
        return expected["type"]=="LMT" and number(row["price"])==number(expected["price"])
    except (Rejected,KeyError,TypeError):
        return False

def _match(record, rows):
    matches=[row for row in rows if row.get("ref")==record.get("ref") and row.get("observed") is not False]
    if not matches:return None,"not_observed"
    if len(matches)!=1:return None,"duplicate_reference"
    row=matches[0]
    recorded_perm=verified_perm_id(record.get("perm_id"))
    broker_perm=verified_perm_id(row.get("perm_id"))
    order_id=str(row.get("id",""))
    if not order_id.isdigit() or (recorded_perm and recorded_perm!=broker_perm):
        return None,"identity_mismatch"
    if record.get("order_id") and order_id!=record["order_id"] and not (recorded_perm and recorded_perm==broker_perm):
        return None,"identity_mismatch"
    if order_id=="0" and (not broker_perm or row.get("status") not in TERMINAL):
        return None,"identity_mismatch"
    for key in ("side","currency","conid"):
        if record.get(key) is not None and str(row.get(key))!=str(record[key]):
            return None,"identity_mismatch"
    try:
        qty=number(row.get("quantity"))
        status=row.get("status")
        if record.get("amend_pending") and "amend_target" in record:
            # A status-only observation may still contain cached order fields.
            if (not recorded_perm or row.get("observed") is not True or
                    row.get("terms_observed") is False or
                    (status not in TERMINAL and (row.get("modifiable") is not True
                      or order_id!=record.get("order_id")))):
                return None,"amend_pending"
            if same_terms(row,record["amend_target"]):
                record={**record,"quantity":str(qty),"terms":record["amend_target"]}
            elif not same_terms(row,record["terms"]):
                return None,"amend_mismatch"
            elif status not in TERMINAL:
                return None,"amend_pending"
            record={**record,"amend_pending":False}
            record.pop("amend_target")
        elif record.get("amend_pending"):
            # Legacy price/size-only journals predate type and duration edits.
            price=number(row.get("price"))
            target=qty==number(record.get("amend_quantity")) and price==number(record.get("amend_price"))
            original=qty==number(record.get("quantity")) and price==number(record.get("amend_prior_price"))
            if target or (original and status in TERMINAL):
                record={**record,"quantity":str(qty),"amend_pending":False}
                for field in ("amend_quantity","amend_price","amend_prior_price"):record.pop(field,None)
            elif original:
                return None,"amend_pending"
            else:
                return None,"amend_mismatch"
        if record.get("terms") and not same_terms(row,record["terms"]):
            return None,"amend_mismatch"
        if qty<=0 or (record.get("quantity") is not None and qty!=number(record["quantity"])):
            return None,"quantity_mismatch"
        filled=number(row.get("filled")) if row.get("filled_verified") is not False else None
        previous=number(record.get("filled","0"))
        if filled is not None and not previous<=filled<=qty:
            return None,"fill_mismatch"
        if status not in ACKNOWLEDGED:return None,"status_unconfirmed"
        if status=="Filled":
            # Explicit Filled is authoritative even when completion was
            # downloaded after reconnect and no orderStatus count survives.
            if filled is not None and filled!=qty:return None,"fill_mismatch"
            filled=qty
        terminal=status in TERMINAL
        updated={**record,"state":"accepted","order_id":order_id if order_id!="0" else record.get("order_id","0"),
                 "status":status,"reconciled":True,"terminal":terminal,
                 "filled":str(filled if filled is not None else previous),
                 "filled_verified":filled is not None}
        if broker_perm:updated["perm_id"]=broker_perm
        if terminal:updated["cancel_pending"]=False
        elif status=="PendingCancel":updated["cancel_pending"]=True
        issue="cancel_pending" if updated.get("cancel_pending") else (
            "terminal_fill_unverified" if terminal and filled is None else (
            "fill_unverified" if filled is None else None))
        return updated,issue
    except (Rejected,TypeError,ValueError):
        return None,"quantity_mismatch"

def _timestamp(value):
    try:
        if isinstance(value,bool):return None
        stamp=float(value)
        return stamp if 0<stamp<253402300799 else None
    except (TypeError,ValueError,OverflowError):return None


def display_submission_times(records,rows):
    """Source original submission time without inventing times for external orders.

    A journal's time is the original dispatch request only if the original
    submit signature exists. A cancel-created legacy journal row also has
    a time, but that is not a submission and must never be used.
    """
    refs={}
    for row in rows:
        ref=row.get("ref")
        if ref:refs[ref]=refs.get(ref,0)+1
    by_ref={}
    for record in records.values():
        ref=record.get("ref")
        if ref:by_ref.setdefault(ref,[]).append(record)
    unknown={"submitted_at":None,"submitted_time_source":None}
    for row in rows:
        stamp=_timestamp(row.get("submitted_at"))
        if stamp is not None:
            yield {"submitted_at":stamp,"submitted_time_source":"broker"}
            continue
        ref=row.get("ref")
        candidates=by_ref.get(ref,[])
        if row.get("observed") is not True or not re.fullmatch(r"rad-manual-[a-f0-9]{32}",str(ref or "")) or refs.get(ref)!=1 or len(candidates)!=1:
            yield unknown;continue
        record=candidates[0]
        # These fields are persisted only by original manual submit, not
        # cancel recovery. Never infer a timestamp from an order ID.
        if not all(record.get(k) is not None for k in ("conid","currency","side","quantity")) or any(str(record[k])!=str(row.get(k)) for k in ("conid","currency","side")):
            yield unknown;continue
        perm=verified_perm_id(record.get("perm_id"))
        broker_perm=verified_perm_id(row.get("perm_id"))
        if perm and perm!=broker_perm or not perm and (not record.get("order_id") or str(record["order_id"])!=str(row.get("id"))):
            yield unknown;continue
        stamp=_timestamp(record.get("time"))
        yield {"submitted_at":stamp,"submitted_time_source":"rad_request"} if stamp is not None else unknown


def reconcile(records, rows):
    """Return only changed journal rows plus an aggregate privacy-safe status."""
    if not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows):
        raise Rejected("Order snapshot malformed")
    active=[(key,r) for key,r in records.items() if requires_monitor(r)]
    if len(active)>MAX_TRACKED:
        return {},{"state":"attention","unresolved":len(active),"alerts":[{"code":"monitor_limit","count":len(active)}]}
    changed={}; alerts={}; blocked=0
    for key,record in active:
        updated,issue=_match(record,rows)
        if record.get("terminal") and updated is None and issue=="not_observed":
            # Old terminal records may age out of the broker download; the
            # cancellation is still confirmed, but its fill count is not.
            updated=record
            issue=record.get("monitor_issue") or "terminal_fill_unverified"
            if issue!="terminal_fill_unverified":blocked+=1
        elif record.get("terminal") and updated is not None and updated["status"]!=record["status"]:
            updated={**record,"reconciled":False}
            issue="terminal_conflict";blocked+=1
        elif updated is None:
            updated={**record,"reconciled":False}
            blocked+=1
        if issue:alerts[issue]=alerts.get(issue,0)+1
        updated["monitor_issue"]=issue
        if updated!=record:changed[key]=updated
    return changed,{"state":"attention" if alerts else "verified","unresolved":blocked,
                    "alerts":[{"code":code,"count":count} for code,count in sorted(alerts.items())]}
