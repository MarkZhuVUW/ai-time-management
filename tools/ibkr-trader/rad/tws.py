"""IB Gateway client: read-only portfolio plus a restricted strategy path.

Portfolio/account reads never write. The only order calls are the strategy
MOC-entry / MOO-exit tickets, and they stay disabled unless the matching
Paper or Live private-config opt-in was explicitly enabled for the logged-in
account. The official SDK is installed separately; credentials stay in the
Gateway GUI. Account and quote values are held in memory only.
"""
import copy
import logging
import re
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo
from .account_identity import valid_account_id, paper_account_id
from .risk import Rejected, number, positive
from .eventlog import event
from .manual_monitor import verified_perm_id
from .us_calendar import NY, US_EARLY_CLOSE, US_HOLIDAYS, previous_trading_day, regular_end, trading_day

def broker_submission_time(value):
    """Only broker submitTime, not a completion, modify or observation time.

    IBKR 10.53 adds submitTime. Older SDKs do not expose it. Accept an
    explicit timezone or the documented TWS UTC YYYYMMDD-HH:mm:ss form.
    """
    if not isinstance(value,str) or len(value)>80:return None
    value=value.strip()
    try:
        if re.fullmatch(r"\d{8}-\d{2}:\d{2}:\d{2}",value):
            date=datetime.strptime(value,"%Y%m%d-%H:%M:%S").replace(tzinfo=timezone.utc)
        elif re.fullmatch(r"\d{8} +\d{2}:\d{2}:\d{2} (?:UTC|GMT)",value):
            date=datetime.strptime(value.rsplit(" ",1)[0],"%Y%m%d %H:%M:%S").replace(tzinfo=timezone.utc)
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:?\d{2})",value):
            date=datetime.fromisoformat(value.replace("Z","+00:00"))
        else:return None
        stamp=date.timestamp()
        return stamp if stamp>0 else None
    except (ValueError,OverflowError,OSError):return None


RECOVERY_GRACE_SECONDS = 60
# Give Gateway time to retire our fixed API client before the next probe.
SDK_RELEASE_SECONDS = 2
CLIENT_CONFLICT_RETRY_SECONDS = 30
HANDSHAKE_BUDGET_SECONDS = 30
HANDSHAKE_RETRY_SECONDS = 1
ATTENDED_UPSTREAM_RETRY_SECONDS = 2
ATTENDED_RECOVERY_GRACE_SECONDS = 3
US_ORDER_LISTINGS = frozenset({"NASDAQ","ISLAND","NYSE","ARCA","AMEX","NYSEAMERICAN","BATS","IEX"})
ORDER_LISTING_CACHE_TTL = 3600
ORDER_LISTING_FAILURE_TTL = 30
ORDER_LISTING_MAX_LOOKUPS = 4
ORDER_LISTING_TIME_BUDGET = 2.0

# IBKR's Dec 6 2026 schedule: SMART extended hours; EARLY ATS bridge.
def us_market_session(now):
    local=datetime.fromtimestamp(now,NY)
    day=local.date()
    minute=local.hour*60+local.minute
    tomorrow=day+timedelta(days=1)
    if minute>=20*60 or not trading_day(day):
        early_start=18*60 if day.weekday()==6 else 20*60
        if minute>=early_start and trading_day(tomorrow):
            return "Early" if minute<21*60 else "Overnight"
        return "Closed"
    if day.strftime("%Y%m%d") in US_EARLY_CLOSE and minute>=17*60:return "Closed"
    if minute<240:return "Overnight"
    if minute<570:return "Pre-market"
    if minute<regular_end(day)*60:return "Regular"
    return "After-hours"

def _broker_fee_field(raw):
    # The official SDK OrderState defaults to the UNSET_DOUBLE sentinel.
    # Missing values are distinct from malformed/negative broker values.
    if raw is None or raw=="" or (type(raw) is float and raw==sys.float_info.max):
        return None,"missing"
    try:
        parsed=number(raw)
        if parsed>=0:return parsed,"present"
    except Rejected:pass
    return None,"invalid"


def _preview_margin_details(state):
    """Explicit IBKR OrderState fields, no guessed currency or unset values."""
    currency=getattr(state,"marginCurrency",None)
    if not isinstance(currency,str) or not re.fullmatch(r"[A-Z]{3}",currency):return None
    def rows(suffix=""):
        out={}
        for key,prefix in (("initial_margin","initMargin"),("maintenance_margin","maintMargin"),("equity_with_loan","equityWithLoan")):
            try:
                current,change,after=(number(getattr(state,prefix+phase+suffix,None)) for phase in ("Before","Change","After"))
            except Rejected:return None
            if abs(after-current-change)>Decimal(".03") or (key!="equity_with_loan" and min(current,after)<0):return None
            out[key]={"current":str(current),"change":str(change),"after":str(after)}
        return out
    main=rows()
    if main is None:return None
    return {"currency":currency,**main,"outside_rth":rows("OutsideRTH")}

def _preview_fee_details(state):
    """Return only a vendor-supplied point estimate or documented upper bound.

    Never infer commission currency from contract/margin/base currency. A
    point estimate missing from the OrderState may be replaced conservatively
    only by its explicit nonzero maxCommissionAndFees in the same fee currency.
    """
    fee,point_kind=_broker_fee_field(getattr(state,"commissionAndFees",None))
    minimum,min_kind=_broker_fee_field(getattr(state,"minCommissionAndFees",None))
    maximum,max_kind=_broker_fee_field(getattr(state,"maxCommissionAndFees",None))
    currency=getattr(state,"commissionAndFeesCurrency",None)
    currency_kind=("present" if isinstance(currency,str) and re.fullmatch(r"[A-Z]{3}",currency)
                   else "missing" if currency is None or currency=="" else "invalid")
    shape=f"point_{point_kind}_min_{min_kind}_max_{max_kind}_ccy_{currency_kind}"
    try:
        number(getattr(state,"initMarginChange",None))
        margin_kind="present"
    except Rejected:
        margin_kind="missing"
    warning_kind="present" if getattr(state,"warningText","") else "missing"
    status=getattr(state,"status","") or ""
    status_kind=status.lower() if status in {"PendingSubmit","PreSubmitted","Submitted","Inactive","Rejected","Cancelled","ApiCancelled","Filled"} else "other"
    log_code=f"margin_{margin_kind}_warning_{warning_kind}_status_{status_kind}"
    details=None
    if currency_kind=="present" and point_kind=="present" and max_kind!="invalid" and min_kind!="invalid":
        if (maximum is None or maximum>=fee) and (minimum is None or minimum<=fee):
            details={"commission":str(fee),"maximum":str(maximum) if maximum is not None else None,
                     "currency":currency,"fee_source":"broker_estimate"}
    elif (currency_kind=="present" and point_kind=="missing" and max_kind=="present"
            and maximum>0 and min_kind!="invalid" and (minimum is None or minimum<=maximum)):
        details={"commission":str(maximum),"maximum":str(maximum),
                 "currency":currency,"fee_source":"broker_upper_bound"}
    return details,shape,log_code


def broker_order_session(contract, order):
    """Return a known US stock/ETF order session only from broker routing flags."""
    primary=getattr(contract,"primaryExchange",None)
    exchange=getattr(contract,"exchange",None)
    us=US_ORDER_LISTINGS
    manual=bool(re.fullmatch(r"rad-manual-[a-f0-9]{32}",str(getattr(order,"orderRef",""))))
    if (getattr(contract,"secType",None)!="STK" or getattr(contract,"currency",None)!="USD"
            or not (primary in us or exchange in us or (manual and exchange=="SMART"))):
        return None
    outside=getattr(order,"outsideRth",None)
    early=getattr(order,"includeEarly",False)
    overnight=getattr(order,"includeOvernight",False)
    if type(outside) is not bool or type(early) is not bool or type(overnight) is not bool:
        return None
    if early or overnight:
        return "ALL_DAY" if outside and exchange=="SMART" else None
    if exchange in {"EARLY","OVERNIGHT"}:
        return None
    return "EXTENDED" if outside else "REGULAR"


def order_session_window(row, now):
    """Calendar-based eligibility, not a guarantee of exchange execution."""
    phase=us_market_session(now)
    if row.get("observed") is not True:
        eligibility="unknown"
    elif not row.get("active") or row.get("status") in {"Rejected","Filled","Cancelled","Canceled","ApiCancelled","Inactive"}:
        eligibility="ended"
    elif row.get("session") not in {"REGULAR","EXTENDED","ALL_DAY"}:
        eligibility="unknown"
    elif phase=="Regular" or (phase in {"Pre-market","After-hours"} and row["session"]!="REGULAR") or (
            phase in {"Early","Overnight"} and row["session"]=="ALL_DAY"):
        eligibility="open"
    else:
        eligibility="closed"
    return {"market_session":phase,"session_eligibility":eligibility}


def session_key(stamp):
    local=datetime.fromtimestamp(stamp,NY)
    phase=us_market_session(stamp)
    day=local.date()
    if phase=="Overnight" and local.hour<4:day-=timedelta(days=1)
    return phase,day.strftime("%Y%m%d")

def last_regular_day(now):
    local=datetime.fromtimestamp(now,NY)
    day=local.date()
    if trading_day(day) and local.hour>=regular_end(day):return day
    return previous_trading_day(day)

def quote_session_details(now, last, received, kind, daily, intraday, broker_close=None, trade_time=None):
    """Keep RTH and outside-hours observations on their own bases.

    A receipt clock is not a trade clock. During a closure retain the last
    verified after-hours trade/bar from the last actual regular trading day,
    never a fresh receipt of an unqualified mark.
    """
    phase,session_day=session_key(now)
    completed=last_regular_day(now)
    close_day=completed.strftime("%Y%m%d")
    regular=daily.get(close_day)
    prior=daily.get(previous_trading_day(completed).strftime("%Y%m%d"))
    out={"regular_price":regular,"regular_change_percent":None,"extended_price":None,
         "regular_reference":prior if regular is not None else None,"change_timestamp":None,
         "change_time_kind":None,"extended_change_percent":None,"extended_session":None,
         "extended_source":None,"regular_source":"RTH close" if regular is not None else None,
         "quote_phase":phase}
    def pct(price,reference):
        return str((positive(price)/positive(reference)-1)*100) if price is not None and reference is not None else None
    out["regular_change_percent"]=pct(regular,prior)
    # Match the exact session (including its trading date) rather than just
    # the session name, which repeats on successive trading days.
    target=("After-hours",close_day) if phase=="Closed" else (phase,session_day)
    candidate=None;stamp=None;source=None;stamp_kind=None
    if last is not None and received is not None and 0<=now-received and kind in (1,2,3,4):
        if trade_time is not None and 0<trade_time<=now and session_key(trade_time)==target:
            candidate=last;stamp=trade_time;stamp_kind="trade"
            if phase=="Closed" or kind in (2,4):source="Last trade"
            elif kind==1 and now-trade_time<=60 and now-received<=60:source="Streaming"
            elif kind==3 and now-trade_time<=21*60 and now-received<=60:source="Delayed"
            else:source="Last trade"
        elif trade_time is None and phase!="Closed" and kind in (1,3) and now-received<=60:
            # An un-timestamped callback may be from the preceding phase.
            # Only use it sufficiently far from a session boundary.
            lag=60 if kind==1 else 20*60
            if session_key(received)==target and session_key(received-lag)==target:
                candidate=last;stamp=received;stamp_kind="received";source="Streaming" if kind==1 else "Delayed"
    # Prefer newer completed trade bars over old/delayed quotes. Bar time is
    # the beginning of the minute; don't relabel a history response as live.
    usable=[(int(t),p) for t,p in intraday.items()
            if t.isdigit() and int(t)+60<=now and session_key(int(t))==target]
    if usable:
        bar_time,bar_price=max(usable)
        comparison=stamp-(900 if source=="Delayed" and stamp_kind=="received" else 0) if stamp is not None else None
        if comparison is None or (source!="Streaming" and bar_time>comparison):
            candidate=bar_price;stamp=bar_time;stamp_kind="bar";source="Historical"
    if candidate is not None:out.update(change_timestamp=stamp,change_time_kind=stamp_kind)
    if phase=="Regular":
        # IBKR's adjusted prior-close tick takes precedence over daily history.
        reference=broker_close or regular
        out.update(regular_price=candidate,regular_reference=reference,
                   regular_change_percent=pct(candidate,reference),regular_source=source)
    else:
        out["extended_session"]="After-hours" if phase=="Closed" and candidate is not None else phase
        if candidate is not None:
            out.update(extended_price=candidate,extended_change_percent=pct(candidate,regular),extended_source=source)
    return out

def apply_session_mark(details, price, reference, source, observed, now):
    """Use a current broker valuation when a session trade isn't real-time.

    A broker mark is not an exchange trade. During closure preserve the
    final verified after-hours print; a fallback mark is explicitly labelled.
    """
    if not details or price is None or observed is None or not source.startswith("IBKR"):
        return
    phase=details["quote_phase"]
    fresh=0<=now-observed<=60 and session_key(observed)==session_key(now)
    if phase=="Closed":
        if details.get("extended_price") is not None:return
        regular=details.get("regular_price")
        change=str((positive(price)/positive(regular)-1)*100) if regular is not None else None
        details.update(extended_price=price,extended_change_percent=change,extended_source="Last mark",
                       extended_session=phase,change_timestamp=observed,change_time_kind="mark")
        return
    if not fresh:return
    field="regular" if phase=="Regular" else "extended"
    if details.get(field+"_source")=="Streaming":return
    # Compare observation time rather than the arrival of a delayed tick.
    stamp=details.get("change_timestamp")
    if details.get(field+"_source")=="Delayed" and details.get("change_time_kind")=="received" and stamp is not None:
        stamp-=900
    if details.get(field+"_price") is not None and stamp is not None and observed<stamp:return
    change=str((positive(price)/positive(reference)-1)*100) if reference is not None else None
    details.update({field+"_price":price,field+"_change_percent":change,field+"_source":"IBKR mark",
                    "change_timestamp":observed,"change_time_kind":"mark"})
    if field=="extended":details["extended_session"]=phase

def us_stock(contract):
    return getattr(contract,"secType",None)=="STK" and contract.currency=="USD"

def daily_pnl_date(now, received, contract):
    """Only assign a broker daily reset value to an unambiguous US trading day.

    Overnight/early session reset boundaries are instrument specific. Exclude
    those observations rather than adding them to the wrong statement date.
    """
    if not us_stock(contract) or received is None or not 0<=now-received<=60:
        return None
    local=datetime.fromtimestamp(now,ZoneInfo("America/New_York"))
    observed=datetime.fromtimestamp(received,ZoneInfo("America/New_York"))
    if local.date()!=observed.date() or not trading_day(local.date()):
        return None
    minute=local.hour*60+local.minute
    observation_minute=observed.hour*60+observed.minute
    if not 240<=observation_minute<=minute<19*60+50 or us_market_session(now)=="Closed":
        return None
    return local.date().isoformat()


def reconciled_position_value(pnl, quantity, local_cost, fx, now):
    """Return a local-currency mark only for the same open stock position.

    Both P&L fields must refer to the same quantity and cost. Their ratio
    cancels a common FX conversion. Reject unrecognised or mixed units.
    """
    if "valuation" not in pnl or not 0<=now-pnl["received"]<=10:
        return None
    size,market,unrealized=pnl["valuation"]
    basis=market-unrealized
    if quantity<=0 or size!=quantity or basis<=0 or market<=0:
        return None
    if abs(basis-local_cost)<=number("0.02"):
        return market
    if fx is not None:
        converted=local_cost*positive(fx)
        # IBKR's FX callbacks can trail the position stream. Small differences
        # are acceptable only when both amounts reconcile in base currency.
        if abs(basis-converted)<=max(number("0.02"),converted*number("0.0005")):
            return local_cost*market/basis
    return None

def settled_currency_cash(ledger,currency,now):
    """Read only settled native currency cash; never include future dates.

    Current IBKR Gateway can report SettledCashByDate as cumulative
    YYYYMMDD:value records. The legacy SettledCash is still supported.
    Where both are supplied, use the more conservative verified amount.
    """
    legacy=ledger.get(("SettledCash",currency))
    estimates=[]
    if legacy is not None:
        try:estimates.append(number(legacy))
        except Rejected:return None
    for dated_tag in ("SettledCashByDate","SettledCashByDate-S"):
        dated=ledger.get((dated_tag,currency))
        if dated is None:continue
        try:
            if not isinstance(dated,str) or len(dated)>4000:raise ValueError()
            today=datetime.fromtimestamp(now,NY).date()
            seen={}
            for item in dated.split(";"):
                date,value=item.split(":",1)
                if not re.fullmatch(r"[0-9]{8}",date):raise ValueError()
                day=datetime.strptime(date,"%Y%m%d").date()
                if day in seen:raise ValueError()
                seen[day]=number(value)
            eligible=[day for day in seen if day<=today]
            if eligible:estimates.append(seen[max(eligible)])
            elif not estimates:return None
        except (ValueError,Rejected,TypeError):
            # A malformed settlement feed is not evidence of available cash.
            return None
    return min(estimates) if estimates else None


def settlement_from_account_stream(values,ledger,prefixed,currency,now):
    """Dated native settlement can arrive unprefixed alongside prefixed cash.

    Per IBKR docs, SettledCashByDate is currency-specific; an unprefixed
    legacy SettledCash may instead be the account aggregate and is excluded
    when the currency ledger is prefixed.
    """
    selected=settled_currency_cash(ledger,currency,now)
    dated_tags=("SettledCashByDate","SettledCashByDate-S")
    if not prefixed:return selected
    native={ (tag,currency):values[(tag,currency)] for tag in dated_tags if (tag,currency) in values }
    if not native:return selected
    unprefixed=settled_currency_cash(native,currency,now)
    if unprefixed is None:return None
    if any((tag,currency) in ledger for tag in ("SettledCash",*dated_tags)):
        return min(selected,unprefixed) if selected is not None else None
    return unprefixed


def manual_currency_cash(ledger,currency,value,now,paper):
    """Paper's simulator may omit all settlement tags; it never clears trades.
    Use actual *native Paper cash only*, explicitly labelled. Live always
    requires real settlement data; an explicit zero or malformed value is
    never replaced by the balance, even in Paper.
    """
    settled=settled_currency_cash(ledger,currency,now)
    if settled is not None:return settled,"broker_settled"
    missing=all((tag,currency) not in ledger for tag in ("SettledCash","SettledCashByDate","SettledCashByDate-S"))
    if paper is True and missing:return number(value),"paper_cash_balance"
    return number(0),"unverified"


def failure(code,message):
    error=Rejected(message)
    error.code=code
    return error


SUMMARY_TAGS = "NetLiquidation,GrossPositionValue,Leverage"

def account_metric(summary, values, tag, currencies):
    # Exact account-wide tags only; never use segment or currency-ledger totals.
    # Leverage is dimensionless (the SDK can return an empty currency).
    for source in (values, summary):
        candidates=[]
        for currency in currencies:
            if (tag,currency) not in source:
                continue
            try:
                value=number(source[(tag,currency)])
            except Rejected:
                continue
            if value>=0:candidates.append(value)
        if candidates and all(value==candidates[0] for value in candidates):
            return candidates[0]
    return None

def account_leverage(summary, values, nav):
    if nav<=0:return None
    direct=account_metric(summary,values,"Leverage",("","NZD","BASE"))
    if direct is not None:return str(direct)
    gross=account_metric(summary,values,"GrossPositionValue",("NZD",))
    return str(gross/nav) if gross is not None else None


CALLBACKS = ("nextValidId", "managedAccounts", "connectionClosed", "error", "accountSummary",
             "accountSummaryEnd", "accountUpdateMulti", "accountUpdateMultiEnd", "updateAccountValue", "updatePortfolio", "accountDownloadEnd",
             "marketDataType", "tickPrice", "tickString", "currentTime", "pnlSingle", "pnl", "historicalData", "historicalDataEnd",
             "openOrder", "openOrderEnd", "orderStatus", "completedOrder", "completedOrdersEnd",
             "execDetails", "execDetailsEnd", "commissionAndFeesReport",
             "contractDetails", "contractDetailsEnd")


class Session:
    def __init__(self, clock=time.time, timeout=10):
        self.clock, self.timeout = clock, timeout
        self.client = None
        self.handshake, self.managed, self.summary_end, self.account_end = [threading.Event() for _ in range(4)]
        self.mutex = threading.RLock()
        self.accounts, self.values, self.positions, self.summary, self.quotes = [], {}, {}, {}, {}
        self.selected = None
        self.market_data_mode_pending = False
        self.dead = False
        self.upstream_down = False
        self.upstream_since = None
        self.market_data_down = False
        self.quote_callbacks = 0
        self.last_snapshot_signature = None
        self.heartbeat_sent = None
        self.heartbeat_reply = None
        self.heartbeat_timeout = 3
        self.client_id_conflict = False
        self.client_conflict_at = [None]
        self.subscribed_account = None
        # Positions completeness: a full account download is staged and
        # swapped in atomically on accountDownloadEnd, and re-downloaded
        # periodically. A partial initial download (or a subscription that
        # silently stops delivering some positions) must never leave
        # positions permanently missing, and a failed refresh must never
        # replace a complete snapshot with a partial one.
        self.staging_positions = None
        self.staging_values = None
        self.positions_downloaded_at = None
        self.positions_refresh_attempt_at = None
        self.summary_requested = False
        self.last_account_update = None
        self.nav_time = None
        self.summary_id = 73101
        self.quote_sequence = 73200
        self.pnl_requests = {}
        self.account_pnl = None  # IBKR account Daily P&L, verbatim
        self.history_requests = {}
        self.history_cache = {}
        self.history_attempts = {}
        # Only the latest timestamped after-hours trade per held security.
        # Survives feed-mode changes, not account/session changes.
        self.after_hours_trades = {}
        # Restricted strategy order path state (in memory only).
        self.next_order_id = None
        self.order_state = {}
        self.amend_watch = {}
        self.open_orders_end = threading.Event()
        self.completed_orders_end = threading.Event()
        self.order_window_pending = False
        self.order_window_generation = 0
        self.order_window_error = None
        self.manual_api_evidence = "unverified"
        self.contract_requests = {}
        self.order_listing_cache = {}
        self.manual_previews = {}
        self.currency_ledger_requests = {}
        self.preview_order_ids = set()
        self.execution_requests = {}
        self.commissions = {}

    def nextValidId(self, order_id):
        with self.mutex:
            if isinstance(order_id, int) and order_id > 0:
                self.next_order_id = max(self.next_order_id or 0, order_id)
        self.handshake.set()
        event('sdk_connected',stage='next_valid_id')

    def managedAccounts(self, accounts):
        self.accounts = [a for a in accounts.split(",") if a]
        self.managed.set()
        event('account_authorized',account_count=len(self.accounts))

    def connectionClosed(self):
        self.dead = True
        event('sdk_closed')
        for completion in (self.handshake, self.managed, self.summary_end, self.account_end):
            completion.set()

    def error(self, req_id, error_time, code, text, advanced=""):
        # Broker error text can include account details. Never return or log it.
        event('sdk_error',code=int(code),stage='broker_callback')
        if code in (1100,2110):
            # Upstream connectivity loss is not a local Gateway logout.
            # Keep the transport alive to receive IBKR's recovery notification.
            if not self.upstream_down:self.upstream_since=self.clock()
            self.upstream_down = True
            # wait() checks connected() every 150 ms. Do not manufacture
            # identity or subscription completion while the link is down.
        elif code in (1101,1102):
            # Re-establish a fresh subscription after IBKR restores connectivity.
            if self.upstream_down:
                self.connectionClosed()
                self.upstream_down=False
                self.upstream_since=None
        elif code in (326, 502, 504, 1300, 2100, 2101):
            # Local heartbeat can succeed even after upstream connection fails.
            if code==326:
                self.client_id_conflict=True
                if self.client_conflict_at[0] is None:
                    self.client_conflict_at[0]=self.clock()
            self.connectionClosed()
        with self.mutex:
            # Only a scoped, order-specific modification rejection is actionable.
            # A disconnect, timeout, or a warning is never consent to replace.
            if req_id in self.amend_watch:
                self.amend_watch[req_id].add(int(code))
            # In Read-Only mode Gateway can reject the order-window read
            # with 321 and omit the end markers. This is a permission error,
            # not a lost broker session; wake the waiter without publishing
            # partial/cached orders as a complete reconciliation.
            if code == 321 and re.search(r"read[\s-]*only", str(text), re.I) and self.order_window_pending:
                self.manual_api_evidence = "read_only"
                self.order_window_error = "gateway_api_read_only"
                self.open_orders_end.set()
                self.completed_orders_end.set()
            if code == 2103:
                self.market_data_down=True
                for quote in self.quotes.values():
                    quote["farm_disconnected"]=True
            elif code == 2104:
                self.market_data_down=False
                # Fresh ticks must arrive before old prices are labelled live.

            if req_id in self.quotes:
                self.quotes[req_id]["error"] = int(code)
            if self.account_pnl and self.account_pnl.get("req_id") == req_id:
                self.account_pnl.pop("amount", None)
                self.account_pnl.pop("received", None)
            if req_id in self.pnl_requests:
                self.pnl_requests[req_id].pop("amount", None)
                self.pnl_requests[req_id].pop("valuation", None)
                self.pnl_requests[req_id].pop("received", None)
            if req_id in self.history_requests and code in (162,165,166,200,354,366,420,10167,10168,10197):
                self.history_requests.pop(req_id, None)
            for requests in (self.contract_requests, self.execution_requests, self.manual_previews, self.currency_ledger_requests):
                if req_id in requests:
                    requests[req_id]["error"] = ("gateway_api_read_only"
                        if requests is self.manual_previews and code==321 and re.search(r"read[\s-]*only",str(text),re.I)
                        else int(code))
                    if requests[req_id]["error"] == "gateway_api_read_only":
                        self.manual_api_evidence = "read_only"
                    requests[req_id]["event"].set()

    def accountSummary(self, req_id, account, tag, value, currency):
        with self.mutex:
            request=self.currency_ledger_requests.get(req_id)
            if request is not None and request.get("source")=="summary":
                # $LEDGER:ALL returns native currencies, not a combined
                # account-level SettledCash tag. Ignore other accounts.
                if account==request["account"]:
                    self._record_currency_ledger(request,tag,value,currency)
                return
        if req_id == self.summary_id and account == self.selected:
            with self.mutex:
                self.summary[(tag, currency)] = value
                self.last_account_update = self.clock()
                # fetch() prefers the account stream. A fallback summary must
                # never re-date an older value from that stream.
                if (tag, currency) == ("NetLiquidation", "NZD") and (tag, currency) not in self.values:
                    self.nav_time = self.last_account_update

    def accountSummaryEnd(self, req_id):
        with self.mutex:
            request=self.currency_ledger_requests.get(req_id)
            if request is not None and request.get("source")=="summary":
                request["event"].set()
                return
        if req_id == self.summary_id:
            self.summary_end.set()
            event('account_summary_end',summary_count=len(self.summary))

    def accountUpdateMulti(self,req_id,account,model,key,value,currency):
        with self.mutex:
            request=self.currency_ledger_requests.get(req_id)
            if request is None or request.get("source")=="summary":return
            if account!=request["account"] or model:
                request["error"]="identity_mismatch"
                request["event"].set()
                return
            self._record_currency_ledger(request,key,value,currency)

    @staticmethod
    def _record_currency_ledger(request,key,value,currency):
        if key.lower()=="accountready" and str(value).strip().lower()=="false":
            request["error"]="account_resetting"
            request["event"].set()
            return
        if re.fullmatch(r"[A-Z]{3}",currency or "") and currency!="BASE":
            key=key.removeprefix("$LEDGER-")
            if key in {"CashBalance","TotalCashBalance","SettledCash","SettledCashByDate","SettledCashByDate-S","ExchangeRate"}:
                pair=(key,currency)
                if pair in request["rows"] and request["rows"][pair]!=value:
                    request["error"]="conflicting_ledger"
                    request["event"].set()
                else:request["rows"][pair]=value

    def accountUpdateMultiEnd(self,req_id):
        with self.mutex:
            request=self.currency_ledger_requests.get(req_id)
            if request is not None and request.get("source")!="summary":request["event"].set()

    def updateAccountValue(self, key, value, currency, account):
        if account == self.selected:
            with self.mutex:
                if self.dead or self.upstream_down:
                    return
                target = self.staging_values if self.staging_values is not None else self.values
                target[(key, currency)] = value
                self.last_account_update = self.clock()
                if key == "NetLiquidation" and currency == "NZD" and self.staging_values is None: self.nav_time = self.last_account_update

    def updatePortfolio(self, contract, quantity, price, value, cost, unrealized, realized, account):
        if account == self.selected:
            with self.mutex:
                if self.dead or self.upstream_down:
                    return
                target = self.staging_positions if self.staging_positions is not None else self.positions
                target[str(contract.conId)] = {"contract": contract, "quantity": str(quantity),
                    "price": str(price), "value": str(value), "cost": str(cost), "unrealized": str(unrealized), "received": self.clock()}
                self.last_account_update = self.clock()

    def accountDownloadEnd(self, account):
        if account == self.selected:
            with self.mutex:
                if self.dead or self.upstream_down:
                    return
                self.last_account_update = self.clock()
                if self.staging_positions is not None:
                    # Only a completed download replaces the live snapshot.
                    self.positions = self.staging_positions
                    self.staging_positions = None
                if self.staging_values is not None:
                    self.values = self.staging_values
                    self.staging_values = None
                    self.nav_time = self.last_account_update if ("NetLiquidation", "NZD") in self.values else None
                self.positions_downloaded_at = self.clock()
                self.account_end.set()
                event('account_download_end',cash_count=sum(k[0] in ('CashBalance','TotalCashBalance','$LEDGER-CashBalance','$LEDGER-TotalCashBalance') and k[1]!='BASE' for k in self.values),position_count=len(self.positions))

    def marketDataType(self, req_id, kind):
        with self.mutex:
            if req_id in self.quotes:
                quote = self.quotes[req_id]
                if quote.get("kind") is not None and quote["kind"] != kind:
                    for tick in (1,2,4,9,66,67,68,75): quote.pop(tick,None)
                    quote.pop("times",None)
                    quote.pop("trade_times",None)
                quote["kind"] = kind

    def tickPrice(self, req_id, tick_type, price, attributes):
        with self.mutex:
            if req_id in self.quotes and tick_type in (1, 2, 4, 9, 66, 67, 68, 75):
                if number(price) > 0:
                    self.quote_callbacks+=1
                    if tick_type in (4,68):
                        self.quotes[req_id].pop("farm_disconnected",None)
                    self.quotes[req_id][tick_type] = str(price)
                    self.quotes[req_id].setdefault("times",{})[tick_type] = self.clock()
                    self.quotes[req_id]["received"] = self.clock()
                    self.quotes[req_id].pop("error", None)

    def tickString(self, req_id, tick_type, value):
        tick={45:4,88:68}.get(tick_type)
        if tick is None:return
        with self.mutex:
            quote=self.quotes.get(req_id)
            if quote is None:return
            now=self.clock()
            if not re.fullmatch(r"[0-9]{1,11}",str(value)) or not 0<int(value)<=now:return
            quote.setdefault("trade_times",{})[tick]=(int(value),now)

    def pnlSingle(self, req_id, pos, dailyPnL, unrealizedPnL, realizedPnL, value):
        # Portfolio-window Daily P&L is in account base currency. Reject the
        # SDK unset-double sentinel and stale or unknown request IDs.
        with self.mutex:
            row = self.pnl_requests.get(req_id)
            if row is None:return
            # The daily reset can leave Daily P&L unset while the valuation
            # is valid. Never reuse an older field with a newer receipt time.
            row["received"]=self.clock()
            try:
                row["size"]=number(pos)
                row["amount"]=str(number(dailyPnL))
            except Rejected:row.pop("amount",None)
            try:row["valuation"]=(number(pos),positive(value),number(unrealizedPnL))
            except Rejected:row.pop("valuation",None)

    def pnl(self, req_id, dailyPnL, unrealizedPnL, realizedPnL):
        # IBKR account-level Daily P&L in base currency, displayed verbatim.
        with self.mutex:
            if not self.account_pnl or self.account_pnl.get("req_id") != req_id:
                return
            try:
                self.account_pnl = {**self.account_pnl,
                                    "amount": str(number(dailyPnL)),
                                    "received": self.clock()}
            except Rejected:
                self.account_pnl.pop("amount", None)

    def subscribe_account_pnl(self, account):
        if not callable(getattr(self.client, "reqPnL", None)):
            return
        with self.mutex:
            current = self.account_pnl
            if current and current.get("account") == account:
                return
            if current:
                try:self.client.cancelPnL(current["req_id"])
                except Exception:pass
            req_id = self.quote_sequence; self.quote_sequence += 1
            self.account_pnl = {"req_id": req_id, "account": account, "requested": self.clock()}
            try:
                self.client.reqPnL(req_id, account, "")
            except Exception as exc:
                event("sdk_error", stage="account_pnl_subscribe", error_type=type(exc).__name__)

    def account_daily_pnl(self, account):
        # Keep the last IBKR-reported value (with its timestamp) instead of
        # dropping to a local estimate between callbacks; the UI marks it
        # stale. A value from a previous account/session is never reused.
        with self.mutex:
            row = self.account_pnl
            if not row or row.get("account") != account or "amount" not in row:
                return None, None
            if self.clock() - row["received"] > 4 * 86400:
                return None, None
            return row["amount"], row["received"]

    def cancel_daily_pnl(self, req_id):
        self.pnl_requests.pop(req_id, None)
        try:self.client.cancelPnLSingle(req_id)
        except Exception as exc:
            event("sdk_error",stage="pnl_cancel",error_type=type(exc).__name__)

    def subscribe_daily_pnl(self, account, positions):
        # Optional, nonblocking, read-only; separate from settled Flex MTM.
        if not callable(getattr(self.client, "reqPnLSingle", None)):return
        present = {str(p["contract"].conId) for p in positions.values()
                   if number(p["quantity"]) != 0 and getattr(p["contract"], "secType", None) == "STK"}
        now=self.clock()
        with self.mutex:
            retried=False
            for req_id, row in list(self.pnl_requests.items()):
                if row["account"] != account or row["conid"] not in present:
                    self.cancel_daily_pnl(req_id)
                elif (not retried and now-row.get("received",row["requested"])>=120
                      and us_market_session(now)!="Closed"):
                    # An initial request failure or silent subscription must not
                    # pin a holding to account-window prices until next login.
                    self.cancel_daily_pnl(req_id)
                    retried=True
            known = {p["conid"] for p in self.pnl_requests.values()}
            for conid in sorted(present - known):
                if len(self.pnl_requests) >= 40:break
                req_id = self.quote_sequence
                self.quote_sequence += 1
                self.pnl_requests[req_id] = {"account": account, "conid": conid, "requested":now}
                try:self.client.reqPnLSingle(req_id, account, "", int(conid))
                except Exception as exc:
                    event("sdk_error",stage="pnl_subscribe",error_type=type(exc).__name__)

    def daily_pnl_values(self, account):
        with self.mutex:
            now = self.clock()
            return {row["conid"]:copy.deepcopy(row) for row in self.pnl_requests.values()
                    if row["account"] == account and ("amount" in row or "valuation" in row)
                    and 0 <= now-row["received"] <= 60}

    def _order_key(self,order_id,perm_id):
        # API orderId is client/session-specific, while permId is the Host
        # order identifier. Completed-order downloads may use orderId=0.
        # Preserve distinct Host IDs and enrich the same callback record.
        if perm_id:
            for key,row in self.order_state.items():
                if row.get("perm_id")==perm_id:return key
            current=self.order_state.get(int(order_id))
            if int(order_id)==0 or (current and current.get("perm_id") not in (None,perm_id)):
                return ("perm",perm_id)
        return int(order_id)

    def _record_order(self, order_id, contract, order, state):
        with self.mutex:
            perm_id=verified_perm_id(getattr(order,"permId",None))
            key=self._order_key(order_id,perm_id)
            row = self.order_state.setdefault(key,{})
            incoming_ref=getattr(order,"orderRef","") or ""
            incoming_account=getattr(order,"account","") or ""
            if row.get("ref") and incoming_ref and row["ref"]!=incoming_ref:
                if perm_id and row.get("perm_id")==perm_id:
                    # A Host ID with contradictory reference is not a
                    # valid reconciliation observation, even if order IDs
                    # happen to be identical.
                    row["identity_conflict"]=True
                    row=self.order_state.setdefault(("conflict",int(order_id),incoming_ref),{})
                    row["identity_conflict"]=True
                else:
                    # API ID reused without established Host identity.
                    # Never attach the previous order's permId to this row.
                    row={}
                    self.order_state[key]=row
            if not incoming_ref and perm_id and row.get("perm_id")==perm_id and incoming_account==row.get("account"):
                incoming_ref=row.get("ref","")
            if perm_id:row["perm_id"]=perm_id
            order_object=contract_object=None
            if (getattr(order,"clientId",None)==73
                    and getattr(order,"orderType","") in {"LMT","MKT"}
                    and re.fullmatch(r"rad-manual-[a-f0-9]{32}",incoming_ref)):
                try:
                    order_object,contract_object=copy.deepcopy(order),copy.deepcopy(contract)
                except Exception:
                    # A non-copyable SDK callback must not break order monitoring.
                    order_object=contract_object=None
            row.update({
                "id": str(int(order_id)),
                "ref": incoming_ref,
                "symbol": getattr(contract, "symbol", "") or "",
                "conid": str(getattr(contract, "conId", "") or ""),
                "side": getattr(order, "action", "") or "",
                "quantity": str(getattr(order, "totalQuantity", "") or ""),
                "account": getattr(order, "account", "") or "",
                "currency": getattr(contract, "currency", "") or "",
                "type": getattr(order, "orderType", "") or "",
                "price": str(getattr(order, "lmtPrice", "") or "") if getattr(order, "orderType", "") == "LMT" else "",
                "status": getattr(state, "status", "") or row.get("status", ""),
                "client_id": getattr(order,"clientId",None) if type(getattr(order,"clientId",None)) is int else None,
                "order_object":order_object,
                "contract_object":contract_object,
                "session": broker_order_session(contract,order),
                # Retain only the broker's own route/permission flags. An
                # external order callback can omit primaryExchange entirely.
                # Listing metadata may be enriched for display independently.
                "_session_contract": {
                    "secType":getattr(contract,"secType",None),
                    "currency":getattr(contract,"currency",None),
                    "primaryExchange":getattr(contract,"primaryExchange",None),
                    "exchange":getattr(contract,"exchange",None),
                },
                "_session_order": {
                    "outsideRth":getattr(order,"outsideRth",None),
                    "includeEarly":getattr(order,"includeEarly",False),
                    "includeOvernight":getattr(order,"includeOvernight",False),
                    "orderRef":incoming_ref,
                },
                "tif": getattr(order,"tif",None) if getattr(order,"tif",None) in {"DAY","GTC","GTD","IOC","FOK","OPG","AUC","DTC"} else None,
            })
            # Submission time is immutable. Missing older-SDK callbacks do
            # not erase an observed value; contradictory values are unknown.
            submit_time=broker_submission_time(getattr(state,"submitTime",None))
            if submit_time is not None and not row.get("_submission_time_conflict"):
                if row.get("submitted_at") not in (None,submit_time):
                    row.pop("submitted_at",None);row["_submission_time_conflict"]=True
                else:row["submitted_at"]=submit_time
            if self.order_window_pending:
                row["observed_generation"]=self.order_window_generation
                row["_session_generation"]=self.order_window_generation
            # Completed orders can include filledQuantity while status-only
            # callbacks arrive separately. Missing quantity remains unknown;
            # reserve as zero filled for pre-trade cash checks, but never
            # present that fallback as a confirmed execution count.
            try:
                qty=number(getattr(order,"filledQuantity",None))
                if qty<0 or qty>number(row["quantity"]):raise Rejected("Invalid fill count")
                if qty>=number(row.get("filled","0")):
                    row["filled"]=str(qty)
                    row["filled_verified"]=True
                    if self.order_window_pending:row["_fill_generation"]=self.order_window_generation
            except Rejected:pass
            row.setdefault("filled", "0")
            row.setdefault("filled_verified",False)

    def openOrder(self, order_id, contract, order, state):
        with self.mutex:
            preview = self.manual_previews.get(order_id)
            if preview is not None:
                if (getattr(order, "whatIf", False) is True
                        and getattr(order, "account", None) == preview["account"]
                        and str(getattr(contract,"conId", "")) == preview["conid"]):
                    details,shape,log_code=_preview_fee_details(state)
                    previous=preview["state"]
                    previous_details=_preview_fee_details(previous)[0] if previous is not None else None
                    event("manual_preview_check",stage="whatif_fee_shape",outcome=shape,code=log_code)
                    reject=getattr(state,"rejectReason","") or ""
                    status=getattr(state,"status","") or ""
                    preview["warning_seen"]=bool(preview.get("warning_seen") or getattr(state,"warningText",""))
                    if preview.get("rejected_seen"):
                        return
                    if reject or status in {"Rejected","Inactive","Cancelled","ApiCancelled"}:
                        preview["rejected_seen"]=True
                        preview["state"]=state
                        event("manual_preview_check",stage="whatif_callback",outcome="broker_rejected")
                        preview["event"].set()
                    elif details is not None:
                        preview["state"]=state
                        preview["event"].set()
                    else:
                        # A trailing incomplete callback must not overwrite a
                        # previously verified priced response; a warning or
                        # rejection must always fail closed instead.
                        if previous_details is None or getattr(state,"warningText",""):
                            preview["state"]=state
                        # IBKR can first send a preliminary OrderState with
                        # no currency or commission; wait for the priced
                        # callback instead of treating a placeholder as a fee.
                        event("manual_preview_check",stage="whatif_callback",outcome="awaiting_fee")
                else:
                    preview["error"] = "identity_mismatch"
                    preview["event"].set()
                return
            if order_id in self.preview_order_ids:
                return
        self._record_order(order_id, contract, order, state)

    def openOrderEnd(self):
        self.open_orders_end.set()

    def completedOrder(self, contract, order, state):
        self._record_order(getattr(order, "orderId", 0), contract, order, state)

    def completedOrdersEnd(self):
        self.completed_orders_end.set()

    def orderStatus(self, order_id, status, filled, remaining, avg_fill_price, perm_id,
                    parent_id, last_fill_price, client_id, why_held, mkt_cap_price):
        with self.mutex:
            if order_id in self.preview_order_ids:
                return
            host_id=verified_perm_id(perm_id)
            row = self.order_state.setdefault(self._order_key(order_id,host_id), {"id": str(int(order_id))})
            if host_id:row["perm_id"]=host_id
            row["id"]=str(int(order_id))
            row["status"] = status
            if self.order_window_pending:
                row["observed_generation"]=self.order_window_generation
            try:
                qty=number(filled)
                if qty<0 or qty<number(row.get("filled","0")):raise Rejected("Invalid fill count")
                row["filled"]=str(qty)
                row["filled_verified"]=True
                if self.order_window_pending:row["_fill_generation"]=self.order_window_generation
            except Rejected:
                row.setdefault("filled","0")
                row["filled_verified"]=False

    def execDetails(self, req_id, contract, execution):
        with self.mutex:
            request = self.execution_requests.get(req_id)
            if request is not None:
                request["rows"].append((contract, execution))

    def execDetailsEnd(self, req_id):
        with self.mutex:
            request = self.execution_requests.get(req_id)
            if request is not None:
                request["event"].set()

    def commissionAndFeesReport(self, report):
        with self.mutex:
            exec_id = getattr(report, "execId", "")
            if exec_id:
                self.commissions[exec_id] = {
                    "commission": getattr(report, "commissionAndFees", None),
                    "currency": getattr(report, "currency", ""),
                }

    def contractDetails(self, req_id, details):
        with self.mutex:
            request = self.contract_requests.get(req_id)
            if request is not None:
                max_rows=request.get("max_rows")
                if max_rows is not None and len(request["rows"])>=max_rows:
                    request["overflow"]=True
                else:
                    request["rows"].append(getattr(details, "contract", details))

    def contractDetailsEnd(self, req_id):
        with self.mutex:
            request = self.contract_requests.get(req_id)
            if request is not None:
                request["event"].set()

    def historicalData(self, req_id, bar):
        with self.mutex:
            req=self.history_requests.get(req_id)
            if req is None:return
            try:
                date=str(bar.date)
                if req["kind"]=="daily":
                    datetime.strptime(date,"%Y%m%d")
                    # A daily bar requested during RTH is a partial observation.
                    # Never let the clock turning 16:00 promote it into a close.
                    requested=datetime.fromtimestamp(req["requested"],ZoneInfo("America/New_York"))
                    day=requested.strftime("%Y%m%d")
                    if date>day or (date==day and requested.hour<regular_end(requested.date())):return
                elif not date.isdigit() or int(date)>self.clock():
                    return
                req["bars"][date]=str(positive(bar.close))
            except (Rejected,ValueError,AttributeError):return

    def historicalDataEnd(self, req_id, start, end):
        with self.mutex:
            req=self.history_requests.pop(req_id,None)
            if req is not None and req["bars"]:
                self.history_cache[(req["conid"],req["kind"])]=req["bars"]

    def request_quote_history(self, positions):
        # Daily RTH bars are the independent close reference. All-hours
        # one-minute trades are a bounded fallback, never a real-time quote.
        if not callable(getattr(self.client,"reqHistoricalData",None)):return
        now=self.clock()
        market=us_market_session(now)
        present={conid:p for conid,p in positions.items()
                 if us_stock(p["contract"]) and number(p["quantity"])!=0}
        with self.mutex:
            for req_id,req in list(self.history_requests.items()):
                if req["conid"] not in present or now-req["requested"]>60:
                    self.history_requests.pop(req_id,None)
                    try:self.client.cancelHistoricalData(req_id)
                    except Exception as exc:event("sdk_error",stage="history_cancel",error_type=type(exc).__name__)
            for store in (self.history_cache,self.history_attempts):
                for key in list(store):
                    if key[0] not in present:store.pop(key,None)
            if len(self.history_requests)>=4:return
            if self.history_attempts and now-max(self.history_attempts.values())<1:return
            for conid,position in present.items():
                quote=next((q for q in self.quotes.values() if q["conid"]==conid),{})
                recent=max((quote.get("times",{}).get(t,0) for t in (4,68)),default=0)
                missing=(not recent or now-recent>60 or quote.get("kind")!=1
                         or quote.get("error") or quote.get("farm_disconnected"))
                for kind in ("daily","intraday"):
                    if kind=="intraday" and market!="Closed" and not missing:continue
                    key=(conid,kind)
                    # Refresh quickly when the new regular session has closed but its daily bar has not arrived.
                    last_day=last_regular_day(now)
                    needs_close=last_day.strftime("%Y%m%d") not in self.history_cache.get(key,{})
                    # Closed-market data do not need to be continuously re-requested.
                    # Allow the final session to settle and retry at a bounded rate.
                    interval=900 if market=="Closed" or (kind=="daily" and not needs_close) else 120
                    if key in self.history_attempts and now-self.history_attempts[key]<interval:continue
                    if any(q["conid"]==conid and q["kind"]==kind for q in self.history_requests.values()):continue
                    self.history_attempts[key]=now
                    req_id=self.quote_sequence;self.quote_sequence+=1
                    self.history_requests[req_id]={"conid":conid,"kind":kind,"requested":now,"bars":{}}
                    c=copy.deepcopy(position["contract"]);c.exchange=("EARLY" if market=="Early" else "SMART") if kind=="intraday" else "SMART"
                    end=""
                    if market=="Closed" and kind=="intraday":
                        # Anchor the query on the last trading date, not a weekend
                        # day whose trailing 24 hours may contain no transactions.
                        hour=17 if last_day.strftime("%Y%m%d") in US_EARLY_CLOSE else 20
                        end=datetime.combine(last_day,datetime.min.time(),NY).replace(hour=hour).astimezone(timezone.utc).strftime("%Y%m%d %H:%M:%S UTC")
                    try:self.client.reqHistoricalData(req_id,c,end,"7 D" if kind=="daily" else "1 D","1 day" if kind=="daily" else "1 min","TRADES",1 if kind=="daily" else 0,1 if kind=="daily" else 2,False,[])
                    except Exception as exc:
                        self.history_requests.pop(req_id,None)
                        event("sdk_error",stage="quote_history",error_type=type(exc).__name__)
                    return

    def quote_history_values(self):
        with self.mutex:return copy.deepcopy(self.history_cache)

    def currentTime(self,unused):
        with self.mutex:
            if self.heartbeat_sent is not None:
                self.heartbeat_reply=self.clock()
                self.heartbeat_sent=None

    def connected(self):
        with self.mutex:
            expired=self.heartbeat_sent is not None and self.clock()-self.heartbeat_sent>=self.heartbeat_timeout
            return self.client is not None and self.client.isConnected() and not self.dead and not self.upstream_down and not expired

    def heartbeat(self):
        # At most one outstanding read-only request. No dependency on quotes
        # or account values changing; closed markets are not disconnections.
        if not self.connected():
            raise failure("broker_disconnected","IBKR 已断开连接，请重新登录")
        with self.mutex:
            if self.heartbeat_sent is not None or (self.heartbeat_reply is not None and self.clock()-self.heartbeat_reply<1):
                return
            self.heartbeat_sent=self.clock()
        try:
            self.client.reqCurrentTime()
        except Exception:
            self.connectionClosed()
            raise failure("broker_disconnected","IBKR 已断开连接，请重新登录") from None
        if not self.connected():
            raise failure("broker_disconnected","IBKR 已断开连接，请重新登录")

    def wait(self, event, stage="连接", deadline=None):
        started=time.monotonic()
        # Disconnect/upstream failure may arrive before the expected callback.
        # Stop waiting immediately instead of wasting the full handshake timeout.
        deadline=min(deadline,started+self.timeout) if deadline is not None else started+self.timeout
        while not event.is_set() and self.connected():
            remaining=deadline-time.monotonic()
            if remaining<=0:break
            event.wait(min(.15,remaining))
        ready=event.is_set() and self.connected()
        code={"API 握手":"handshake_timeout","账户授权":"account_auth_timeout","账户及持仓下载":"account_download_timeout","净值下载":"summary_timeout"}.get(stage,"connection_timeout")
        from .eventlog import event as emit
        emit("sdk_wait" if ready else "sdk_timeout",stage=code,connected=self.connected(),duration_ms=int((time.monotonic()-started)*1000))
        if not ready:
            if self.upstream_down:
                raise failure("broker_upstream_unavailable","IBKR 服务器连接已断开连接，Gateway 正在自动恢复")
            raise failure(code,"IBKR " + stage + "未完成或连接失效")

    def refresh_positions(self, account):
        """Re-download the full portfolio into staging; swap on completion.

        reqAccountUpdates is a change subscription: if the initial download
        was partial, or the subscription silently stops delivering some
        positions, missing positions would never reappear. When the
        broker's GrossPositionValue disagrees with the sum of known
        position values, a full re-download self-heals that. On any
        failure retain the previous complete snapshot but invalidate the
        failed download and socket. A late, untagged accountDownloadEnd
        must never be counted as the next refresh. Returns True only on
        a completed download.
        """
        with self.mutex:
            previous_count = len(self.positions)
            self.staging_positions = {}
            self.staging_values = {}
            self.account_end.clear()
        try:
            event('positions_refresh',stage='start',position_count=previous_count)
            self.client.reqAccountUpdates(False, account)
            self.client.reqAccountUpdates(True, account)
            self.wait(self.account_end, "账户及持仓下载")
            if self.dead or self.upstream_down:
                raise failure("broker_upstream_unavailable", "IBKR 服务器连接已断开连接，Gateway 正在自动恢复")
            with self.mutex:
                refreshed = self.staging_positions is None and self.staging_values is None
            if not refreshed:
                raise failure("account_download_timeout", "账户及持仓下载未完成")
            event('positions_refresh',stage='complete',position_count=len(self.positions))
            return True
        except Exception:
            with self.mutex:
                # Never let a partial refresh replace a complete snapshot.
                self.staging_positions = None
                self.staging_values = None
                self.positions_downloaded_at = None
                # An untagged late callback cannot authorize another refresh.
                # Freeze the failed socket before allowing callbacks again.
                retire = not self.upstream_down
                if retire:
                    self.connectionClosed()
            event('positions_refresh',stage='failed_retained',position_count=len(self.positions))
            # Keep Gateway's upstream recovery grace intact.
            if retire:
                try:
                    self.client.disconnect()
                except Exception:
                    pass
            return False

    def fetch(self, account):
        # reqAccountUpdates and reqAccountSummary are subscriptions, not
        # request/response polling. Keep the completed initial download alive.
        if self.subscribed_account != account:
            if self.subscribed_account is not None:
                with self.mutex:
                    for req_id in list(self.pnl_requests):self.cancel_daily_pnl(req_id)
                self.client.reqAccountUpdates(False, self.subscribed_account)
                if self.summary_requested:
                    self.client.cancelAccountSummary(self.summary_id)
                self.summary_requested = False
                self.summary_id += 1
            self.selected = account
            with self.mutex:
                self.summary, self.values, self.positions = {}, {}, {}
                self.staging_positions = {}
                self.positions_downloaded_at = None
                self.after_hours_trades.clear()
                self.last_account_update = None
                self.nav_time = None
                self.summary_end.clear()
                self.account_end.clear()
            try:
                event('account_subscription',stage='initial_download')
                self.client.reqAccountUpdates(True, account)
                self.wait(self.account_end, "账户及持仓下载")
                # The selected account's aggregate NetLiquidation is already
                # delivered by updateAccountValue. Do not require a second
                # subscription when the first one contains an explicit NZD NAV.
                with self.mutex:
                    nav = self.values.get(("NetLiquidation","NZD"))
                if nav is None:
                    event("account_subscription",stage="summary_fallback")
                    self.summary_requested = True
                    self.client.reqAccountSummary(self.summary_id, "All", SUMMARY_TAGS)
                    self.wait(self.summary_end, "净值下载")
                else:
                    event("account_subscription",stage="nav_from_account_updates")
                    # Request missing official leverage data without delaying
                    # the first verified NAV or waiting for summaryEnd.
                    with self.mutex:
                        missing_leverage=account_leverage({},self.values,number(nav)) is None
                    if missing_leverage:
                        self.summary_requested=True
                        self.client.reqAccountSummary(self.summary_id,"All",SUMMARY_TAGS)
                self.subscribed_account = account
            except Exception:
                # A late callback must never satisfy the next request. Discard
                # this client, its subscriptions and partial state on failure.
                with self.mutex:
                    self.staging_positions = None
                self.connectionClosed()
                self.client.disconnect()
                raise
        self.heartbeat()
        with self.mutex:
            summary = self.summary.copy()
            # Exact unsuffixed account-wide tag only, not segment or per-currency NAV.
            if ("NetLiquidation","NZD") in self.values:
                summary = {k:v for k,v in summary.items() if k[0] != "NetLiquidation"}
                summary[("NetLiquidation","NZD")] = self.values[("NetLiquidation","NZD")]
            # Copy times with the corresponding values under the same lock.
            return copy.deepcopy((summary, self.values, self.positions, self.nav_time, self.last_account_update))

    def subscribe(self, positions):
        present = {str(p["contract"].conId) for p in positions.values() if number(p["quantity"]) != 0}
        now=self.clock()
        market=us_market_session(now)
        def venue(position):
            contract=position["contract"]
            return ("EARLY" if market=="Early" else "SMART") if us_stock(contract) else contract.exchange or "SMART"
        with self.mutex:
            for conid in set(self.after_hours_trades)-present:self.after_hours_trades.pop(conid,None)
            for req_id, quote in list(self.quotes.items()):
                conid=quote["conid"]
                # Retry failed or empty feeds at a bounded rate; do not reset Gateway.
                latest=max((quote.get("times",{}).get(t,0) for t in (4,68)),default=0)
                failed=quote.get("error") or quote.get("farm_disconnected") or not any(t in quote for t in (4,68)) or now-latest>180
                retry=market!="Closed" and failed and now-quote.get("requested",now)>=120
                if conid not in present or quote.get("venue")!=venue(positions[conid]) or retry:
                    self.client.cancelMktData(req_id)
                    del self.quotes[req_id]
            known = {q["conid"] for q in self.quotes.values()}
            for conid, position in positions.items():
                if conid in known or conid not in present or len(self.quotes) >= 40:
                    continue
                req_id = self.quote_sequence
                self.quote_sequence += 1
                exchange=venue(position)
                self.quotes[req_id] = {"conid": conid, "kind": None, "farm_disconnected": self.market_data_down,"venue":exchange,"requested":now}
                contract = copy.deepcopy(position["contract"])
                contract.exchange=exchange
                try:
                    self.client.reqMktData(req_id, contract, "", False, False, [])
                except Exception as exc:
                    self.quotes[req_id]["error"] = -1
                    event("sdk_error",stage="quote_subscribe",error_type=type(exc).__name__)

    def after_hours_quote(self,conid,last,received,kind,trade_time,now):
        """Retain an observed print through Friday close and frozen-mode switches."""
        with self.mutex:
            if last is not None and trade_time is not None and session_key(trade_time)[0]=="After-hours":
                old=self.after_hours_trades.get(conid)
                if old is None or trade_time>=old[0]:
                    self.after_hours_trades[conid]=(trade_time,last,received,kind)
            cached=self.after_hours_trades.get(conid)
            if us_market_session(now)=="Closed" and cached is not None:
                stamp,price,receipt,feed=cached
                if session_key(stamp)==("After-hours",last_regular_day(now).strftime("%Y%m%d")):
                    if trade_time is None or trade_time<=stamp or session_key(trade_time)!=session_key(stamp):
                        return price,receipt,feed,stamp
            return last,received,kind,trade_time

    def quote_values(self):
        with self.mutex:
            return {q["conid"]: copy.deepcopy(q) for q in self.quotes.values()}


def sdk_session(port, clock=time.time):
    try:
        from ibapi.client import EClient
        from ibapi.wrapper import EWrapper
    except ImportError:
        raise Rejected("服务器尚未安装官方券商读取组件") from None
    logger = logging.getLogger("ibapi")
    logger.setLevel(logging.CRITICAL)
    logger.propagate = False
    if not logger.handlers:
        logger.addHandler(logging.NullHandler())
    session = Session(clock)
    wrapper = EWrapper()
    for name in CALLBACKS:
        setattr(wrapper, name, getattr(session, name))
    session.client = EClient(wrapper)
    try:
        event("sdk_connect",stage="socket_connect",client_id=73)
        session.client.connect("127.0.0.1", port, 73)
        event("sdk_connect",stage="socket_returned",connected=session.client.isConnected())
        def reader_loop():
            try:session.client.run()
            except Exception as exc:
                event("sdk_thread_failed",error_type=type(exc).__name__)
            finally:session.connectionClosed()
        threading.Thread(target=reader_loop, daemon=True).start()
        # Do not tear down a live socket just because Gateway's first
        # callbacks arrive late (notably after mobile authorization).
        # The reader owns the bounded pending handshake across HTTP probes.
        if session.client_id_conflict:
            raise failure("broker_disconnected","IBKR 客户端连接仍被占用，稍后自动重试")
        # 2110 can arrive before the reader thread yields to this caller.
        # The same bounded upstream grace applies on either side of return.
        if session.dead or not session.client.isConnected():
            if session.upstream_down:
                raise failure("broker_upstream_unavailable","IBKR 服务器连接已断开连接，Gateway 正在自动恢复")
            raise failure("handshake_timeout","IBKR API 握手未完成或连接失效")
        session.market_data_mode_pending=True
        return session
    except Rejected as error:
        session.client.disconnect()
        if session.client_id_conflict:
            error=failure("broker_disconnected","IBKR 客户端连接仍被占用，稍后自动重试")
        error.client_conflict_at=session.client_conflict_at
        raise error from None
    except Exception:
        session.client.disconnect()
        event("sdk_connect",stage="connect_failed")
        error=(failure("broker_disconnected","IBKR 客户端连接仍被占用，稍后自动重试")
               if session.client_id_conflict else failure("sdk_connect_failed","IBKR API 建立连接失败"))
        error.client_conflict_at=session.client_conflict_at
        raise error from None


class TWSReader:
    configured = True
    contracts = {}

    def __init__(self, account=None, port=4001, factory=sdk_session, clock=time.time, tenant=False,
                 paper_port=None, paper_execution_enabled=False, live_execution_enabled=False,
                 max_order_nzd="10000", manual_enabled=False):
        if account is not None and not valid_account_id(account):
            raise Rejected("读取账户配置无效")
        if type(port) is not int or (port not in range(4001,4200) if tenant else port not in (4001,4002)):
            raise Rejected("仅允许本机 IB Gateway 标准端口")
        if paper_port is None:
            # IB Gateway defaults: live API 4001, paper API 4002.
            paper_port = 4002 if port == 4001 else port + 1
        if type(paper_port) is not int or paper_port not in range(4001, 4200) or paper_port == port:
            raise Rejected("Paper Gateway 端口无效")
        if (type(paper_execution_enabled) is not bool or type(live_execution_enabled) is not bool
                or type(manual_enabled) is not bool):
            raise Rejected("策略执行开关无效")
        self.account, self.factory, self.clock = account, factory, clock
        self.live_port, self.paper_port = port, paper_port
        self.login_paper = None
        self.port = paper_port if account and paper_account_id(account) else port
        self.paper_execution_enabled = paper_execution_enabled
        self.live_execution_enabled = live_execution_enabled
        self.manual_enabled = manual_enabled
        self.margin_capability_provider = None
        self._manual_contracts = {}
        self.max_order = str(positive(max_order_nzd))
        self._strategy_contracts = {}
        self._orders_cache = (0.0, None)
        self.session = None
        # Monotonic in this runtime: a new SDK socket is not permission evidence.
        self._sdk_generation = 0
        self.handshake_started = None
        self.retry_at = 0
        self.retry_code = None
        self._retry_conflict_at = None
        self.lock = threading.RLock()

    @property
    def paper(self):
        return paper_account_id(self.account)

    def set_login_mode(self, paper):
        """Select the Gateway API port for the attended login mode.

        Only before a session/account exists; the verified account prefix
        must later match this choice or login verification fails closed.
        """
        if type(paper) is not bool:
            raise Rejected("登录模式无效")
        with self.lock:
            if self.account is not None:
                raise Rejected("已连接账户不能切换登录模式")
            if self.session is not None:
                # A pre-login probe may hold a socket on the other mode's
                # port; drop it so the next connect uses the chosen mode.
                try:
                    self.session.client.disconnect()
                except Exception:
                    pass
                self.session = None
                self.handshake_started = None
                self.retry_at = 0
                self.retry_code = None
            next_port=self.paper_port if paper else self.live_port
            if self.port!=next_port:
                self._retry_conflict_at=None
                self.retry_at=0
                self.retry_code=None
            self.login_paper = paper
            self.port = next_port

    def execution_enabled(self, mode):
        if not self.account:
            return False
        if mode == "PAPER":
            return self.paper and self.paper_execution_enabled is True
        if mode == "LIVE":
            return not self.paper and self.live_execution_enabled is True
        return False

    def _require_execution(self):
        mode = "PAPER" if self.paper else "LIVE"
        if not self.execution_enabled(mode):
            raise Rejected("策略执行尚未在私有配置中启用")
        return mode

    def _require_manual(self):
        if self.manual_enabled is not True or not self.account:
            raise Rejected("Manual trading is not enabled")
        self.ready()
        if self.history_identity() != self.account:
            raise Rejected("Broker account identity is unavailable")

    def _require_order_access(self):
        if self.manual_enabled:
            self._require_manual()
        else:
            self._require_execution()

    def ready(self, attended=False):
        # Background reads and foreground authentication share client 73.
        with self.lock:
            return self._ready(attended)

    def _apply_retired_conflict(self):
        # Keep only a timestamp marker from the immediately retired socket.
        # Consume it once, extend to the existing conflict deadline, and
        # discard it before a distinct connection attempt.
        marker=self._retry_conflict_at
        if marker is not None and marker[0] is not None:
            self.retry_code="broker_disconnected"
            self.retry_at=max(self.retry_at,marker[0]+CLIENT_CONFLICT_RETRY_SECONDS)
            self._retry_conflict_at=None
            return True
        return False

    def _defer_reconnect(self,code,delay):
        self._retire_sdk()
        self.retry_code=code
        self.retry_at=self.clock()+delay
        self._apply_retired_conflict()
        raise failure(self.retry_code,"IBKR 已断开连接，正在尝试恢复")

    def _ready(self, attended):
        # The first attended authentication must not inherit the long outage
        # backoff of a previously verified account. Never reset Gateway here.
        fresh_login=attended and self.account is None
        if self.session is None or not self.session.connected():
            now=self.clock()
            if self.session is not None:
                if self.session.client_id_conflict:
                    self._defer_reconnect("broker_disconnected",CLIENT_CONFLICT_RETRY_SECONDS)
                if self.session.upstream_down:
                    # Give the Gateway time to restore its upstream link.
                    # Re-probe the local SDK after a bounded interval if no
                    # recovery callback arrives. Never restart Gateway or replay credentials.
                    grace=ATTENDED_RECOVERY_GRACE_SECONDS if fresh_login else RECOVERY_GRACE_SECONDS
                    if (not self.session.dead and self.session.client.isConnected()
                            and (self.session.upstream_since is None or now-self.session.upstream_since<grace)):
                        raise failure("broker_upstream_unavailable","IBKR 已断开连接，服务器正在自动恢复")
                    self._defer_reconnect("broker_upstream_unavailable",SDK_RELEASE_SECONDS)
                self._defer_reconnect("broker_disconnected",SDK_RELEASE_SECONDS)
            self._apply_retired_conflict()
            if now<self.retry_at:
                raise failure(self.retry_code or "broker_upstream_unavailable","IBKR API 连接正在自动恢复")
            # Old callbacks cannot invalidate a fresh, separately verified
            # SDK. The prior marker is no longer relevant after this attempt.
            self._retry_conflict_at=None
            try:
                self.session = self.factory(self.port, self.clock)
                self._sdk_generation += 1
                self._orders_cache = (0.0, None)
                self.handshake_started=self.clock()
                self.retry_at=0;self.retry_code=None
            except Rejected as exc:
                self._retry_conflict_at=getattr(exc,"client_conflict_at",None)
                code=getattr(exc,"code",None)
                if code=="broker_disconnected":
                    # Synchronous 326 from sdk_session, before ownership passed to us.
                    self.retry_code=code
                    self.retry_at=self.clock()+CLIENT_CONFLICT_RETRY_SECONDS
                elif code in {"broker_upstream_unavailable","sdk_connect_failed","handshake_timeout","account_auth_timeout"}:
                    self.retry_code=code
                    delay=(ATTENDED_UPSTREAM_RETRY_SECONDS if fresh_login else 30) if code=="broker_upstream_unavailable" else HANDSHAKE_RETRY_SECONDS
                    self.retry_at=self.clock()+delay
                    event("sdk_retry",code=code,delay_seconds=delay)
                if self._apply_retired_conflict() and code!="broker_disconnected":
                    raise failure("broker_disconnected","IBKR 已断开连接，正在尝试恢复") from None
                raise
        if self.session.client_id_conflict:
            self._defer_reconnect("broker_disconnected",CLIENT_CONFLICT_RETRY_SECONDS)
        if self.session.upstream_down:
            raise failure("broker_upstream_unavailable","IBKR 已断开连接，服务器正在自动恢复")
        # A connected socket is not yet an authenticated IBKR session.
        # Keep it across requests until both official callbacks have arrived.
        # This is non-blocking and leaves the callback reader thread running.
        if not (self.session.handshake.is_set() and self.session.managed.is_set()):
            code="handshake_timeout" if not self.session.handshake.is_set() else "account_auth_timeout"
            message="IBKR API 握手未完成或连接失效" if code=="handshake_timeout" else "IBKR 账户授权未完成或连接失效"
            elapsed=self.clock()-self.handshake_started
            if elapsed>=HANDSHAKE_BUDGET_SECONDS:
                self._retire_sdk()
                self.retry_at=self.clock()+HANDSHAKE_RETRY_SECONDS
                self.retry_code=code
                self._apply_retired_conflict()
                event("sdk_timeout",stage=code,duration_ms=int(elapsed*1000))
                if self.retry_code=="broker_disconnected":
                    raise failure(self.retry_code,"IBKR 已断开连接，正在尝试恢复")
            raise failure(code,message)
        if not self.session.connected():
            raise failure("broker_disconnected","IBKR 已断开连接，正在尝试恢复")
        if self.handshake_started is not None:
            event("sdk_wait",stage="identity_callbacks",duration_ms=int((self.clock()-self.handshake_started)*1000),connected=True)
            self.handshake_started=None
        if self.session.market_data_mode_pending:
            # Request streaming data (live where entitled, otherwise delayed).
            # Frozen closing prices must not stand in for intraday changes.
            self.session.client.reqMarketDataType(3)
            self.session.market_data_mode_pending=False
        accounts = self.session.accounts
        if self.account is None:
            if len(accounts) != 1 or not valid_account_id(accounts[0]):
                event("account_selection_failed",account_count=len(accounts),code="account_selection")
                raise failure("account_selection","网关账户无法唯一识别，请指定只读账户")
            self.account = accounts[0]
        if self.account not in accounts:
            event("account_selection_failed",code="account_not_authorized")
            raise failure("account_not_authorized","网关当前未授权目标账户")
        if self.login_paper is not None and self.paper is not self.login_paper:
            event("account_selection_failed",code="account_mode_mismatch")
            raise failure("account_mode_mismatch","登录账户与所选 Paper/Live 模式不匹配")

    def close(self):
        with self.lock:
            if self.session is not None:self.session.client.disconnect()
            self.session=None
            self.handshake_started=None
            self.retry_at=0;self.retry_code=None
            self._retry_conflict_at=None
            self.account=None
            self.login_paper=None
            self.port=self.live_port
            self._strategy_contracts={}
            self._manual_contracts={}
            self._orders_cache=(0.0,None)

    def history_identity(self):
        with self.lock:
            if self.session is not None and self.session.connected() and self.session.handshake.is_set() and self.session.managed.is_set() and self.account in self.session.accounts:
                return self.account
            return None

    def authenticate(self):
        # Managed-account callback and API handshake prove the live broker
        # session without waiting for the first complete account download.
        with self.lock:
            self.ready(attended=True)
            return self.history_identity()

    def snapshot(self):
        with self.lock:
            self.ready()
            summary, values, positions, nav_time, account_time = self.session.fetch(self.account)
            # Positions completeness guard: if the broker's gross position
            # value disagrees with the sum of known position values, some
            # positions are missing from the subscription. Re-download the
            # full portfolio once (throttled) instead of silently showing
            # a partial list.
            gross = account_metric(summary, values, "GrossPositionValue", ("NZD",))
            if gross is not None and gross != 0:
                broker_sum, complete = number(0), True
                for row in positions.values():
                    if number(row["quantity"]) == 0:
                        continue
                    ccy = row["contract"].currency
                    fx = "1" if ccy == "NZD" else values.get(("ExchangeRate", ccy)) or values.get(("$LEDGER-ExchangeRate", ccy))
                    if fx is None:
                        complete = False
                        break
                    broker_sum += abs(number(row["value"])) * positive(fx)
                last_attempt = self.session.positions_refresh_attempt_at
                # Only a shortfall means missing positions; a surplus is a
                # fresher mark than the gross aggregate, not incompleteness.
                if complete and gross - broker_sum > max(number(2), abs(gross) * number("0.02")) \
                        and (last_attempt is None or self.clock() - last_attempt > 60):
                    self.session.positions_refresh_attempt_at = self.clock()
                    event("positions_incomplete", position_count=len(positions))
                    if self.session.refresh_positions(self.account):
                        summary, values, positions, nav_time, account_time = self.session.fetch(self.account)
                    else:
                        raise failure("account_download_timeout", "账户现金/持仓刷新失败，正在恢复 IBKR 连接")
            navs = [(ccy, value) for (tag, ccy), value in summary.items() if tag == "NetLiquidation"]
            if len(navs) != 1 or navs[0][0] != "NZD":
                event("nav_missing",summary_count=len(navs),code="nav_currency_or_missing")
                raise failure("nav_currency_or_missing","账户基币必须为 NZD，券商未返回唯一 NZD 净值")
            nav = number(navs[0][1])
            # Current Gateway versions can prefix currency ledger keys with
            # $LEDGER-. Do not mix aggregate fields with currency-level data.
            prefixed = any(tag.startswith("$LEDGER-") for tag, _ in values)
            ledger = {(tag.removeprefix("$LEDGER-"), ccy): value
                      for (tag, ccy), value in values.items()
                      if tag.startswith("$LEDGER-") == prefixed}
            cash = {}
            for tag in ("CashBalance", "TotalCashBalance"):
                for (key, ccy), value in ledger.items():
                    if key != tag or ccy == "BASE" or ccy in cash:
                        continue
                    if not re.fullmatch(r"[A-Z]{3}", ccy):
                        continue
                    fx = "1" if ccy == "NZD" else ledger.get(("ExchangeRate", ccy))
                    settled = settled_currency_cash(ledger,ccy,self.clock())
                    cash[ccy] = {"balance": str(number(value)), "settled": str(settled) if settled is not None else None,
                                 "fx_nzd": str(positive(fx)) if fx is not None else None}
            total_cash = values.get(("TotalCashValue", "NZD"))
            cash_total_nzd = str(number(total_cash)) if total_cash is not None else None
            if cash_total_nzd is None and cash and all(row["fx_nzd"] is not None for row in cash.values()):
                cash_total_nzd = str(sum(number(row["balance"])*number(row["fx_nzd"]) for row in cash.values()))
            if not cash and cash_total_nzd is None:
                # Missing cash must not hide verified NAV/holdings or trigger
                # re-authentication. Unknown is distinct from a zero balance.
                event("cash_missing",code="cash_missing")
            self.session.subscribe(positions)
            self.session.subscribe_daily_pnl(self.account, positions)
            self.session.subscribe_account_pnl(self.account)
            account_daily, account_daily_at = self.session.account_daily_pnl(self.account)
            self.session.request_quote_history(positions)
            daily_pnl=self.session.daily_pnl_values(self.account)
            quote_history=self.session.quote_history_values()
            quotes, holdings = self.session.quote_values(), []
            marked_total, marked_complete, live_count = number(0), True, 0
            delayed_count, last_count, quote_time = 0, 0, None
            pnl_count, mark_time = 0, None
            now=self.clock()
            for conid, row in positions.items():
                quantity, contract = number(row["quantity"]), row["contract"]
                if quantity == 0:
                    continue
                fx = "1" if contract.currency == "NZD" else ledger.get(("ExchangeRate", contract.currency))
                value = number(row["value"]) * positive(fx) if fx is not None else None
                quote = quotes.get(conid, {})
                times = quote.get("times", {})
                kind=quote.get("kind")
                tick=4 if kind in (1,2) else 68 if kind in (3,4) else None
                received=times.get(tick)
                valid=received is not None and now>=received and not quote.get("error") and not quote.get("farm_disconnected")
                last=quote.get(tick) if valid else None
                trade_time,time_received=quote.get("trade_times",{}).get(tick,(None,None))
                # TickString and TickPrice arrive separately. Do not attach
                # a prior trade's timestamp to an unrelated new price.
                if not valid or time_received is None or abs(time_received-received)>2:
                    trade_time=None
                fresh=valid and now-received<=60 and (trade_time is None or 0<=now-trade_time<=(21*60 if kind==3 else 60))
                realtime=kind==1 and fresh
                delayed=kind==3 and fresh
                status="实时行情" if realtime else "延迟行情" if delayed else "收盘行情" if last is not None and kind in (2,4) else "最近成交价" if last is not None else "券商市值"
                session_last=last
                if last is not None and not fresh and row.get("received",0)>(trade_time or received) and value is not None:
                    last=None
                    status="券商市值"
                if last is not None:quote_time=max(quote_time or received,received)
                close_tick=9 if kind in (1,2) else 75 if kind in (3,4) else None
                close=quote.get(close_tick) if not quote.get("error") and not quote.get("farm_disconnected") else None
                if close is not None and us_stock(contract):
                    zone=ZoneInfo("America/New_York")
                    if datetime.fromtimestamp(times[close_tick],zone).date()!=datetime.fromtimestamp(now,zone).date():
                        close=None
                is_stock=getattr(contract,"secType",None)=="STK"
                session_details={}
                if us_stock(contract):
                    observed=self.session.after_hours_quote(conid,session_last,received,kind,trade_time,now)
                    session_details=quote_session_details(now,*observed[:3],quote_history.get((conid,"daily"),{}),
                        quote_history.get((conid,"intraday"),{}),close,observed[3])

                # Value and cost return use the same selected valuation. A
                # genuinely live session trade takes priority over the broker
                # mark; delayed trades cannot override a newer reconciled mark.
                day_pnl=daily_pnl.get(conid,{})
                if day_pnl.get("size")!=quantity:
                    day_pnl={}  # a changed position must not inherit the prior quantity's P&L
                cost_basis_local=marked_value_local=unrealized=None
                position_value=None
                if quantity>0 and is_stock:
                    try:
                        cost=quantity*positive(row.get("cost"))
                        cost_basis_local=str(cost)
                        position_value=reconciled_position_value(day_pnl,quantity,cost,fx,now)
                    except Rejected:pass
                if fx is not None and is_stock and row.get("unrealized") is not None:
                    try:unrealized=str(number(row["unrealized"])*positive(fx))
                    except Rejected:pass
                local_value=number(row["value"])
                market_price=None
                try:
                    market_price=str(positive(row.get("price")))
                    if is_stock and quantity>0 and local_value>0:
                        market_price=str(local_value/quantity)
                except Rejected:pass
                source="IBKR portfolio"
                mark_received=row.get("received")
                live_mark=delayed_mark=False
                active_trade=(session_details.get("regular_source")=="Streaming" and session_details.get("quote_phase")=="Regular"
                              or session_details.get("extended_source")=="Streaming")
                if position_value is not None and not active_trade:
                    source="IBKR P&L"
                    local_value=position_value
                    market_price=str(local_value/quantity)
                    mark_received=day_pnl["received"]
                    if fx is not None:
                        unrealized=str((local_value-cost)*positive(fx))
                        pnl_count+=1
                elif is_stock and last is not None and not (kind in (2,3,4) and row.get("received",0)>(trade_time or (received-900 if kind==3 else received))):
                    local_value=quantity*positive(last)
                    market_price=last
                    mark_received=received
                    live_mark=bool(realtime and fx is not None)
                    delayed_mark=bool(delayed and fx is not None)
                    source="Streaming" if realtime else "Delayed" if delayed else "Frozen" if kind in (2,4) else "Last trade"
                    if fx is not None:
                        live_count+=int(live_mark)
                        delayed_count+=int(delayed_mark)
                        last_count+=int(not live_mark and not delayed_mark)
                phase=session_details.get("quote_phase")
                field="regular" if phase=="Regular" else "extended"
                bar_stamp=session_details.get("change_timestamp")
                if (is_stock and session_details.get(field+"_source")=="Historical" and bar_stamp is not None
                        and source!="IBKR P&L" and not live_mark):
                    mark_asof=(trade_time or (received-900 if kind==3 else received)) if source in ("Delayed","Frozen","Last trade") else mark_received
                    if mark_asof is None or bar_stamp>mark_asof:
                        if delayed_mark:delayed_count-=1
                        elif source in ("Frozen","Last trade") and fx is not None:last_count-=1
                        market_price=session_details[field+"_price"]
                        local_value=quantity*positive(market_price)
                        mark_received=bar_stamp
                        source="Historical"
                        delayed_mark=False
                change=None
                phase=session_details.get("quote_phase")
                reference=close
                if phase=="Regular":
                    reference=session_details.get("regular_reference")
                elif phase in ("Pre-market","After-hours","Overnight","Early"):
                    reference=session_details.get("regular_price")
                elif phase=="Closed":
                    reference=session_details.get("regular_reference")
                    regular=session_details.get("regular_price")
                    if market_price is not None and regular is not None and number(market_price)!=number(regular):
                        reference=regular
                if is_stock and market_price is not None and reference is not None:
                    try:change=str((positive(market_price)/positive(reference)-1)*100)
                    except Rejected:pass
                # The selected position mark also drives the displayed session
                # change when no better entitled real-time trade is available.
                apply_session_mark(session_details,market_price,reference,source,mark_received,now)
                if cost_basis_local is not None and fx is not None:
                    unrealized=str((local_value-number(cost_basis_local))*positive(fx))
                if (source=="IBKR P&L" or live_mark or delayed_mark) and mark_received is not None:
                    mark_time=max(mark_time or mark_received,mark_received)
                if cost_basis_local is not None:
                    marked_value_local=str(local_value)
                marked=local_value*positive(fx) if fx is not None else None
                if marked is None:marked_complete=False
                else:marked_total+=marked
                try:broker_avg_cost=str(positive(row.get("cost"))) if is_stock else None
                except Rejected:broker_avg_cost=None
                holdings.append({**session_details,"broker_avg_cost":broker_avg_cost,"return_source":source,"return_timestamp":mark_received,
                    "cost_basis_local":cost_basis_local,"marked_value_local":marked_value_local,"daily_pnl_nzd":day_pnl.get("amount"),"daily_pnl_timestamp":day_pnl.get("received") if "amount" in day_pnl else None,
                    "daily_pnl_date":daily_pnl_date(now,day_pnl.get("received"),contract) if "amount" in day_pnl else None,
                    "market_price":market_price,"change_percent":change,"unrealized_pnl_nzd":unrealized,"conid": conid, "symbol": contract.localSymbol or contract.symbol,
                    "currency": contract.currency, "quantity": str(quantity),
                    "value_nzd": str(value) if value is not None else None,
                    "last_price": last, "quote_status": status, "marked_value_nzd": str(marked) if marked is not None else None,
                    "live_mark":live_mark,"delayed_mark":delayed_mark})
            # Preserve official NAV for history/accounting. A separate indicative
            # estimate moves with streaming stock marks between broker NAV callbacks.
            gross=account_metric(summary,values,"GrossPositionValue",("NZD",))
            all_long_stocks=bool(holdings) and all(number(p["quantity"])>0 and getattr(positions[p["conid"]]["contract"],"secType",None)=="STK" for p in holdings)
            estimated_nav=None
            if marked_complete and all_long_stocks and gross is not None and gross>0 and (live_count or delayed_count or pnl_count):
                candidate=nav+marked_total-gross
                if candidate>0:estimated_nav=str(candidate)
            signature=(str(nav),str(marked_total) if marked_complete else None)
            changed=self.session.last_snapshot_signature is not None and signature!=self.session.last_snapshot_signature
            self.session.last_snapshot_signature=signature
            event("account_snapshot",outcome="ready",cash_count=len(cash),position_count=len(holdings),
                  pnl_count=sum(p.get("unrealized_pnl_nzd") is not None for p in holdings),
                  live_count=live_count,delayed_count=delayed_count,last_count=last_count,
                  quote_callbacks=self.session.quote_callbacks,value_changed=changed,
                  market_data_down=self.session.market_data_down)
            return {"authenticated": True, "timestamp": str(account_time if account_time is not None else self.clock()), "cash": cash,
                    "cash_total_nzd": cash_total_nzd, "holdings": holdings, "nav_nzd": str(nav), "leverage": account_leverage(summary,values,nav),
                    "estimated_nav_nzd":estimated_nav,"market_session":us_market_session(now),
                    "pnl_mark_count":pnl_count,"mark_timestamp":mark_time,
                    "daily_pnl_nzd":account_daily,"daily_pnl_timestamp":account_daily_at,
                    "nav_timestamp": str(nav_time) if nav_time is not None else None,
                    "positions_value_nzd": str(marked_total) if marked_complete else None, "live_mark_count":live_count,
                    "delayed_mark_count":delayed_count,"last_mark_count":last_count,"market_data_down":self.session.market_data_down,"quote_timestamp":str(quote_time) if quote_time is not None else None,
                    "source": "IBKR Gateway 只读推送；净值以券商为准，股票市值优先使用券商持仓估值，再使用可用成交价及券商汇率",
                    "quotes_partial": len(quotes) < len(holdings)}

    # --- Restricted strategy order path (default-off, per-mode opt-in) ---

    @staticmethod
    def _sdk_object(module, name):
        try:
            import importlib
            return getattr(importlib.import_module(module), name)()
        except Exception:
            from types import SimpleNamespace
            return SimpleNamespace()

    def _wait_event(self, event, timeout=10):
        deadline = time.monotonic() + timeout
        while not event.is_set():
            if self.session is None or not self.session.connected():
                raise failure("broker_disconnected", "IBKR 已断开连接，请重新登录")
            if time.monotonic() >= deadline:
                raise failure("broker_callback_timeout", "券商请求超时，未确认结果")
            event.wait(0.05)

    def strategy_contract(self, symbol, currency):
        with self.lock:
            self._require_execution()
            if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", symbol):
                raise Rejected("策略证券代码无效")
            if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
                raise Rejected("策略币种无效")
            cached = self._strategy_contracts.get((symbol, currency))
            if cached is not None:
                return dict(cached)
            self.ready()
            contract = self._sdk_object("ibapi.contract", "Contract")
            contract.symbol, contract.secType = symbol, "STK"
            contract.currency, contract.exchange = currency, "SMART"
            # The official API recommends the primary listing exchange to
            # disambiguate same-symbol contracts (NASDAQ is the requested venue).
            contract.primaryExchange = "NASDAQ"
            req_id = self.session.quote_sequence
            self.session.quote_sequence += 1
            request = {"event": threading.Event(), "rows": [], "error": None}
            self.session.contract_requests[req_id] = request
            try:
                self.session.client.reqContractDetails(req_id, contract)
                self._wait_event(request["event"])
            finally:
                self.session.contract_requests.pop(req_id, None)
            matches = []
            for row in request["rows"]:
                if (getattr(row, "secType", None) == "STK"
                        and getattr(row, "currency", None) == currency
                        and symbol in (getattr(row, "symbol", None), getattr(row, "localSymbol", None))
                        and (getattr(row, "primaryExchange", None) == "NASDAQ"
                             or (getattr(row, "primaryExchange", None) == "ISLAND"
                                 and getattr(row, "tradingClass", None) == "NMS"))
                        and isinstance(getattr(row, "conId", None), int) and row.conId > 0):
                    matches.append(row)
            if len(matches) != 1:
                raise Rejected("目前仅支持已核实的 Nasdaq NMS 普通股")
            row = matches[0]
            resolved = {
                "conid": str(row.conId), "symbol": symbol, "currency": currency,
                "exchange": "SMART", "listing_exchange": "NASDAQ.NMS", "sec_type": "STK",
            }
            self._strategy_contracts[(symbol, currency)] = resolved
            return dict(resolved)

    def quote(self, conid):
        with self.lock:
            self._require_execution()
            contract_info = next(
                (row for row in self._strategy_contracts.values() if row["conid"] == str(conid)), None)
            if contract_info is None:
                raise Rejected("证券不在已核实列表")
            return self._quote_contract(contract_info, "NASDAQ")

    def _quote_contract(self, contract_info, primary, *, allow_delayed=False):
        with self.lock:
            self.ready()
            conid = contract_info["conid"]
            contract = self._sdk_object("ibapi.contract", "Contract")
            contract.conId = int(conid)
            contract.symbol, contract.secType = contract_info["symbol"], "STK"
            contract.currency, contract.exchange = contract_info["currency"], "SMART"
            contract.primaryExchange = primary
            req_id = self.session.quote_sequence
            self.session.quote_sequence += 1
            with self.session.mutex:
                self.session.quotes[req_id] = {
                    "conid": str(conid), "kind": None, "requested": self.clock(),
                    "venue": "SMART", "farm_disconnected": self.session.market_data_down,
                }
            set_type = getattr(self.session.client, "reqMarketDataType", None)
            try:
                # Attended market preview may display an explicitly delayed
                # indicative quote; strategy sizing remains live-only.
                if callable(set_type):
                    set_type(3 if allow_delayed else 1)
                self.session.client.reqMktData(req_id, contract, "", False, False, [])
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    with self.session.mutex:
                        quote = dict(self.session.quotes.get(req_id, {}))
                    kind=quote.get("kind")
                    if kind in (2,4) or (not allow_delayed and (kind==3 or (
                            (quote.get(66) or quote.get(67)) and not (quote.get(1) and quote.get(2))))):
                        raise Rejected("Market quote is frozen or not permitted for this order")
                    if quote.get("farm_disconnected") or quote.get("error"):
                        raise Rejected("Market data unavailable; order preview blocked")
                    keys=(66,67) if allow_delayed and kind==3 else (1,2)
                    bid, ask = (quote.get(k) for k in keys)
                    if bid and ask and number(ask) >= number(bid) > 0:
                        ticks = quote.get("times", {})
                        now = self.clock()
                        if any(key not in ticks or not 0 <= now - ticks[key] <= 15 for key in keys):
                            raise Rejected("Broker bid/ask receipt time could not be verified")
                        stamp = min(ticks[k] for k in keys)
                        result={"bid":str(positive(bid)),"ask":str(positive(ask)),"timestamp":str(stamp)}
                        if allow_delayed:result["quote_source"]="delayed" if keys==(66,67) else "real_time"
                        return result
                    if self.session is None or not self.session.connected():
                        raise failure("broker_disconnected", "IBKR 已断开连接，请重新登录")
                    time.sleep(0.05)
                raise Rejected("报价准备中")
            finally:
                try:
                    self.session.client.cancelMktData(req_id)
                except Exception:
                    pass
                if callable(set_type):
                    try:
                        set_type(3)
                    except Exception:
                        pass
                with self.session.mutex:
                    self.session.quotes.pop(req_id, None)

    _TERMINAL_ORDER_STATES = {"Filled", "Cancelled", "Canceled", "Inactive", "ApiCancelled"}

    def _order_listing(self, session, conid, symbol, budget):
        """Read-only exact conId reference lookup, never a market-data request.

        Session-scoped cache; an expired or ambiguous contract is never used.
        Limit the aggregate broker delay and number of requests per order window.
        """
        now=self.clock()
        key=(conid,symbol)
        cached=session.order_listing_cache.get(key)
        if cached is not None:
            stamp,primary=cached
            ttl=ORDER_LISTING_CACHE_TTL if primary else ORDER_LISTING_FAILURE_TTL
            if 0<=now-stamp<ttl:return primary
            session.order_listing_cache.pop(key,None)
        remaining=budget["deadline"]-time.monotonic()
        if budget["lookups"]>=ORDER_LISTING_MAX_LOOKUPS or remaining<=0:return None
        if session is not self.session or self.history_identity()!=self.account:return None
        if not callable(getattr(session.client,"reqContractDetails",None)):return None
        budget["lookups"]+=1
        contract=self._sdk_object("ibapi.contract","Contract")
        contract.conId=int(conid)
        contract.symbol=symbol
        contract.secType,contract.currency,contract.exchange="STK","USD","SMART"
        with session.mutex:
            req_id=session.quote_sequence;session.quote_sequence+=1
            request={"event":threading.Event(),"rows":[],"error":None,"max_rows":2,"overflow":False}
            session.contract_requests[req_id]=request
        primary=None
        try:
            session.client.reqContractDetails(req_id,contract)
            remaining=budget["deadline"]-time.monotonic()
            if remaining>0:
                self._wait_event(request["event"],timeout=remaining)
                with session.mutex:
                    rows=list(request["rows"])
                    complete=not request["error"] and not request["overflow"]
                if complete and rows and session is self.session and self.history_identity()==self.account:
                    # Even exact-ID requests must receive exact, internally
                    # consistent contract identity and verified US listing.
                    listings=set()
                    for row in rows:
                        if (type(getattr(row,"conId",None)) is not int
                                or str(row.conId)!=conid or getattr(row,"secType",None)!="STK"
                                or getattr(row,"currency",None)!="USD"
                                or symbol not in (getattr(row,"symbol",None),getattr(row,"localSymbol",None))
                                or getattr(row,"primaryExchange",None) not in US_ORDER_LISTINGS):
                            listings.clear()
                            break
                        listings.add(row.primaryExchange)
                    if len(listings)==1:primary=next(iter(listings))
        except Exception:
            # Metadata enrichment must not block order reconciliation/display.
            # No account or instrument payload is logged.
            event("manual_preview_check",stage="order_listing",outcome="unavailable")
        finally:
            with session.mutex:session.contract_requests.pop(req_id,None)
        if session is self.session and self.history_identity()==self.account:
            cache=session.order_listing_cache
            if len(cache)>=128 and key not in cache:cache.pop(next(iter(cache)))
            cache[key]=(self.clock(),primary)
            return primary
        return None

    def _display_order_session(self, row, session, budget):
        if row.get("session") is not None:return row["session"]
        from types import SimpleNamespace
        evidence=row.get("_session_contract") or {}
        flags=row.get("_session_order") or {}
        if not evidence or not flags:return None
        # Enrich only active/current external SMART or unspecified-route
        # stock callbacks. The lookup cannot change order route or flags.
        if (evidence.get("secType")!="STK" or evidence.get("currency")!="USD"
                or evidence.get("primaryExchange") not in (None,"")
                or evidence.get("exchange") not in (None,"","SMART",*US_ORDER_LISTINGS)
                or type(flags.get("outsideRth")) is not bool
                or type(flags.get("includeEarly")) is not bool
                or type(flags.get("includeOvernight")) is not bool):
            return None
        if (flags["includeEarly"] or flags["includeOvernight"]) and (
                not flags["outsideRth"] or evidence.get("exchange")!="SMART"):
            # Never manufacture the SMART route required by an all-day
            # order from a metadata request's requested/callback exchange.
            return None
        conid,symbol=row.get("conid",""),row.get("symbol","")
        if not re.fullmatch(r"[1-9][0-9]{0,14}",conid) or not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}",symbol):
            return None
        primary=self._order_listing(session,conid,symbol,budget)
        if primary is None:return None
        return broker_order_session(SimpleNamespace(**{**evidence,"primaryExchange":primary}),SimpleNamespace(**flags))

    def orders(self, force=False, *, enrich_session=False):
        with self.lock:
            self._require_order_access()
            cached_at, cached = self._orders_cache
            if not force and cached is not None and self.clock() - cached_at < 5:
                return copy.deepcopy(cached)
            self.ready()
            session = self.session
            with session.mutex:
                session.open_orders_end.clear()
                session.completed_orders_end.clear()
                session.order_window_error = None
                session.manual_api_evidence = "unverified"
                session.order_window_pending = True
                session.order_window_generation += 1
                generation=session.order_window_generation
            try:
                def check_permission():
                    with session.mutex:
                        if session.order_window_error == "gateway_api_read_only":
                            raise failure("gateway_api_read_only", "IB Gateway API 为只读模式，无法核对订单；全局停止保持启用")
                session.client.reqAllOpenOrders()
                self._wait_event(session.open_orders_end)
                check_permission()
                session.client.reqCompletedOrders(False)
                self._wait_event(session.completed_orders_end)
                check_permission()
            finally:
                with session.mutex:
                    session.order_window_pending = False
            output = []
            with session.mutex:
                rows = [dict(row) for row in session.order_state.values()]
            listing_budget={"deadline":time.monotonic()+ORDER_LISTING_TIME_BUDGET,"lookups":0}
            for row in rows:
                if force and not row.get("account") and row.get("status") not in self._TERMINAL_ORDER_STATES and row.get("status"):
                    raise Rejected("Broker order account identity is unknown")
                if row.get("account") and row["account"] != self.account:
                    if str(row.get("ref", "")).startswith("rad-strat-"):
                        raise Rejected("策略订单账户不匹配")
                    continue
                if not row.get("id", "").isdigit() or not row.get("status"):
                    continue
                observed=row.get("observed_generation")==generation and not row.get("identity_conflict")
                active=row["status"] not in self._TERMINAL_ORDER_STATES
                display_session=row.get("session")
                if enrich_session and active:
                    # A status-only callback can prove an order still exists
                    # but cannot prove that its previous route flags are fresh.
                    if not observed or row.get("_session_generation")!=generation:
                        display_session=None
                    elif display_session is None and row.get("account")==self.account:
                        try:
                            display_session=self._display_order_session(row,session,listing_budget)
                        except Exception as exc:
                            event("sdk_error",stage="order_listing",error_type=type(exc).__name__)
                output.append({
                    "id": row["id"], "status": row["status"],"perm_id":row.get("perm_id"),
                    "active": active,
                    "symbol": row.get("symbol", ""), "side": row.get("side", ""),
                    "quantity": row.get("quantity", ""), "filled": row.get("filled", "0"),
                    "filled_verified":row.get("filled_verified",False),
                    "observed": observed,
                    "price": row.get("price", ""), "ref": row.get("ref", ""),
                    "type": row.get("type", ""), "currency": row.get("currency", ""),
                    "session": display_session, "tif": row.get("tif"),
                    "submitted_at":row.get("submitted_at") if not row.get("identity_conflict") else None,
                    "terms_observed":row.get("_session_generation")==generation,
                    "modifiable": bool(observed and row.get("_session_generation")==generation
                        and row.get("_fill_generation")==generation
                        and row.get("client_id")==getattr(session.client,"clientId",None)==73
                        and row.get("order_object") is not None and row.get("contract_object") is not None
                        and row.get("account")==self.account),
                    "conid": row.get("conid", ""),
                })
            if self.history_identity()==self.account and session is self.session:
                with session.mutex:
                    session.manual_api_evidence = "enabled"
            self._orders_cache = (self.clock(), copy.deepcopy(output))
            return output

    def _retire_sdk(self):
        """Close only the local SDK, retaining the verified account and mode."""
        previous = self.session
        self.session = None
        self.handshake_started = None
        self.retry_at = 0
        self.retry_code = None
        self._orders_cache = (0.0, None)
        if previous is not None:
            self._retry_conflict_at=previous.client_conflict_at
            previous.connectionClosed()
            previous.client.disconnect()

    def _reconnect_pinned_sdk(self, *, fetch_account=True):
        # A native settings save or retired socket may leave client ID 73
        # temporarily occupied. Retry only the read-only local handshake,
        # with a shared deadline; an account mismatch must never be retried.
        deadline = time.monotonic() + 12
        transient = {"handshake_timeout", "account_auth_timeout",
                     "sdk_connect_failed", "broker_disconnected"}
        for attempt in range(4):
            self._retire_sdk()
            try:
                self.session = self.factory(self.port, self.clock)
                self._sdk_generation += 1
                self.handshake_started = self.clock()
                self.session.wait(self.session.handshake, "API 握手", deadline)
                self.session.wait(self.session.managed, "账户授权", deadline)
                self.ready()
                if fetch_account:self.session.fetch(self.account)
                return
            except Rejected as error:
                # Do not disrupt a Gateway recovering its upstream link.
                if getattr(error, "code", None) == "broker_upstream_unavailable":
                    raise
                self._retire_sdk()
                if (getattr(error, "code", None) not in transient
                        or attempt == 3 or time.monotonic() >= deadline):
                    raise
                time.sleep(min(1.25, max(0, deadline-time.monotonic())))
            except Exception:
                self._retire_sdk()
                raise

    def configure_paper_api(self, configure):
        """Rebind the same Paper account after a native API setting change."""
        with self.lock:
            if (not (self.execution_enabled("PAPER") or (self.manual_enabled is True and self.paper))
                    or self.port != self.paper_port):
                return False
            self.ready()
            if self.history_identity() != self.account:
                return False
            # Gateway may invalidate account subscriptions when saving its
            # settings. Close our local socket before the native action;
            # never allow a concurrent read to connect until it finishes.
            self._retire_sdk()
            if configure() is not True:
                return False
            self._reconnect_pinned_sdk()
            return True

    def manual_api_generation(self):
        """Only return a generation for the currently verified SDK identity."""
        with self.lock:
            if not self.account or self.history_identity()!=self.account:
                return None
            return self._sdk_generation

    def manual_api_state(self):
        with self.lock:
            if not self.account or self.history_identity()!=self.account:
                return "unverified"
            session=self.session
            with session.mutex:
                return session.manual_api_evidence

    def configure_live_manual_api(self, configure, confirmation):
        """Only an explicit owner-authorized Live native API setting change.
        Never places a trade, and verifies the result through fresh order reads.
        """
        with self.lock:
            if (confirmation!="ENABLE LIVE MANUAL API" or self.manual_enabled is not True
                    or self.paper or self.port!=self.live_port or self.login_paper is True
                    or not isinstance(self.account,str) or re.fullmatch(r"U[0-9]+",self.account) is None):
                return False
            self.ready()
            account=self.account
            if self.history_identity()!=account:return False
            self._retire_sdk()
            if configure(account) is not True:return False
            self._reconnect_pinned_sdk(fetch_account=False)
            if self.history_identity()!=account:return False
            self.manual_orders_snapshot()
            return self.history_identity()==account and self.manual_api_state()=="enabled"

    def strategy_snapshot(self):
        with self.lock:
            self._require_execution()
            return self._cash_order_snapshot()

    def manual_orders_snapshot(self):
        """Fresh read-only order download, independent of settlement cash."""
        with self.lock:
            identity=self.history_identity()
            if not identity:raise Rejected("Verify the IBKR account first")
            rows=self.orders(force=True,enrich_session=True)
            if self.history_identity()!=identity:raise Rejected("Broker order account identity changed")
            return {"authenticated":True,"timestamp":str(self.clock()),"orders":rows}

    def manual_snapshot(self):
        with self.lock:
            self._require_manual()
            return self._cash_order_snapshot(force_orders=True)

    def _verified_live_currency_ledger(self,source="multi"):
        """Read selected account native-currency ledger; never infer settled cash.

        The documented $LEDGER:ALL AccountSummary is a separate fallback
        when the native AccountUpdatesMulti stream omits settlement tags.
        """
        self._require_manual()
        if self.paper or self.history_identity()!=self.account:
            raise Rejected("Live currency ledger identity not verified")
        session=self.session
        if source=="summary":
            fetch=getattr(session.client,"reqAccountSummary",None)
            cancel=getattr(session.client,"cancelAccountSummary",None)
        else:
            fetch=getattr(session.client,"reqAccountUpdatesMulti",None)
            cancel=getattr(session.client,"cancelAccountUpdatesMulti",None)
        if not callable(fetch) or not callable(cancel):return {}
        req_id=session.quote_sequence;session.quote_sequence+=1
        request={"account":self.account,"rows":{},"error":None,"event":threading.Event(),"source":source}
        with session.mutex:session.currency_ledger_requests[req_id]=request
        try:
            if source=="summary":fetch(req_id,"All","$LEDGER:ALL")
            else:fetch(req_id,self.account,"",True)
            self._wait_event(request["event"],timeout=4)
            if request["error"] or self.session is not session or self.history_identity()!=self.account:
                raise failure("manual_currency_ledger_unverified","Live currency ledger could not be verified")
            rows=dict(request["rows"])
            # Report presence/validity only, never currencies or amounts.
            tags={tag for tag,_ in rows}
            has_settled=any(settled_currency_cash(rows,ccy,self.clock()) is not None for _,ccy in rows)
            event("manual_preview_check",stage="live_currency_ledger",outcome=source+"_"+
                  ("verified_settlement" if has_settled else
                   "unusable_settlement" if tags&{"SettledCash","SettledCashByDate","SettledCashByDate-S"} else
                   "balance_only" if tags&{"CashBalance","TotalCashBalance"} else "empty"))
            return rows
        except (Rejected,OSError):
            event("manual_preview_check",stage="live_currency_ledger",outcome=source+"_unavailable")
            return {}
        finally:
            try:cancel(req_id)
            except Exception:pass
            with session.mutex:session.currency_ledger_requests.pop(req_id,None)

    def _cash_order_snapshot(self, force_orders=False):
        with self.lock:
            self.ready()
            # A freshly authenticated SDK may not yet have its first account
            # subscription. Complete it before attempting a re-download.
            if self.session.subscribed_account != self.account:
                self.session.fetch(self.account)
            downloaded = self.session.positions_downloaded_at
            if downloaded is None or not 0 <= self.clock() - downloaded <= 15:
                if not self.session.refresh_positions(self.account):
                    # Do not replay Resume or any order. Only retry the
                    # read on a fresh local API socket with the same account
                    # and Paper/Live pin; never restart Gateway or re-login.
                    if self.session.upstream_down:
                        raise failure("broker_upstream_unavailable", "账户现金/持仓无法刷新核实，策略订单已阻止")
                    try:
                        self._reconnect_pinned_sdk()
                    except Exception:
                        # Preserve the normal bounded recovery flow, never
                        # authorize strategy activity using the old snapshot.
                        raise failure("account_download_timeout", "账户现金/持仓无法刷新核实，策略订单已阻止") from None
            downloaded = self.session.positions_downloaded_at
            if downloaded is None or not 0 <= self.clock() - downloaded <= 15 or not self.session.connected():
                raise failure("account_download_timeout", "账户现金/持仓无法刷新核实，策略订单已阻止")
            summary, values, positions, nav_time, account_time = self.session.fetch(self.account)
            if any(str(value).strip().lower()=="false" for (tag,_),value in values.items()
                   if tag.lower()=="accountready"):
                raise failure("account_download_timeout","IBKR account data is resetting; refresh before trading")
            # AccountType describes structure; TradingType-S is the native
            # account capability. Missing or conflicting values remain unknown.
            types={str(v).strip().upper() for (tag,_),v in values.items() if tag=="TradingType-S"}
            margin_types={"MARGIN","REG T MARGIN","REG-T MARGIN","REGTMARGIN","PORTFOLIO MARGIN","PORTFOLIOMARGIN"}
            native_capability=len(types)==1 and next(iter(types)) in margin_types
            # Official IBKR FAQ: Paper/free-trial accounts are Margin and
            # cannot be downgraded. This is evidence ONLY for the current
            # authenticated Paper socket/account, not for a linked Live
            # account. Explicit cash or conflicting type tags prevail.
            # https://www.interactivebrokers.com/support/faq/articles/configure-account-type-31754181
            paper_capability=(force_orders and self.paper is True and self.port==self.paper_port
                              and self.login_paper is not False and paper_account_id(self.account)
                              and self.history_identity()==self.account and len(types)<=1
                              and not any("CASH" in value for value in types))
            # Live fallback comes only from the account-bound current official
            # Flex download, never from Paper's policy or archived/uploaded XML.
            flex_category="unverified"
            if (force_orders and not native_capability and not self.paper and self.port==self.live_port
                    and self.login_paper is not True and isinstance(self.account,str)
                    and re.fullmatch(r"U[0-9]+",self.account) is not None
                    and self.history_identity()==self.account and len(types)<=1
                    and not any("CASH" in value for value in types)
                    and callable(self.margin_capability_provider)):
                try:flex_category=self.margin_capability_provider(self.account)
                except Exception:
                    event("manual_preview_check",stage="live_margin_capability",outcome="unverified")
            flex_margin=flex_category=="margin"
            native_margin=force_orders and (native_capability or paper_capability or flex_margin)
            margin_capability_source=("native_account_type" if native_capability else
                                      "paper_simulator_policy" if paper_capability else
                                      "fresh_flex_account_info" if flex_margin else "unverified")
            prefixed = any(tag.startswith("$LEDGER-") for tag, _ in values)
            ledger = {(tag.removeprefix("$LEDGER-"), ccy): value
                      for (tag, ccy), value in values.items()
                      if tag.startswith("$LEDGER-") == prefixed}
            cash = {}
            for tag in (("CashBalance",) if native_margin else ("CashBalance","TotalCashBalance")):
                for (key, ccy), value in ledger.items():
                    if key != tag or ccy == "BASE" or ccy in cash:
                        continue
                    if not re.fullmatch(r"[A-Z]{3}", ccy):
                        continue
                    fx = "1" if ccy == "NZD" else ledger.get(("ExchangeRate", ccy))
                    settled=settlement_from_account_stream(values,ledger,prefixed,ccy,self.clock())
                    source="broker_settled" if settled is not None else "unverified"
                    if (force_orders and settled is None and self.paper is True
                            and self.port==self.paper_port and paper_account_id(self.account)
                            and not (prefixed and any((tag,ccy) in values for tag in ("SettledCashByDate","SettledCashByDate-S")))):
                        settled,source=manual_currency_cash(ledger,ccy,value,self.clock(),True)
                    cash[ccy] = {
                        "balance": str(number(value)),
                        "balance_source":"broker_native_balance" if tag=="CashBalance" else "broker_total_cash_balance",
                        "settled": str(settled) if settled is not None else None if native_margin else "0",
                        "settled_source":source,
                        "fx_nzd": str(positive(fx)) if fx is not None else None,
                    }
            if force_orders and not self.paper:
                event("manual_preview_check",stage="settlement_stream",outcome=
                    ("prefixed" if prefixed else "unprefixed")+"_"+(
                    "verified" if cash and all(row.get("settled_source")=="broker_settled" for row in cash.values())
                    else "partial" if any(row.get("settled_source")=="broker_settled" for row in cash.values())
                    else "unverified"))
            # Verified Margin accounts can use native trade-date cash.
            # Avoid the expensive settlement-only fallback when both the
            # trading currency and base fee currency are already evidenced.
            needs_ledger=("USD" not in cash or ("NZD" not in cash if native_margin else
                          any(row.get("settled_source")=="unverified" for row in cash.values())))
            if force_orders and not self.paper and needs_ledger:
                for source in ("multi","summary"):
                    if source=="summary" and "USD" in cash and (
                            "NZD" in cash if native_margin else all(row.get("settled_source")!="unverified" for row in cash.values())):
                        break
                    extra=self._verified_live_currency_ledger(source)
                    for ccy in {ccy for _,ccy in extra}:
                        verified=settled_currency_cash(extra,ccy,self.clock())
                        old=cash.get(ccy,{})
                        # A separately verified native balance from this
                        # complete snapshot may accompany a settlement-only
                        # response. Never substitute the balance for settlement.
                        exact_balance=extra.get(("CashBalance",ccy))
                        native_balance=exact_balance if exact_balance is not None else None if native_margin else extra.get(("TotalCashBalance",ccy))
                        balance=native_balance if native_balance is not None else old.get("balance")
                        if balance is None:continue
                        if verified is None and not (native_margin and native_balance is not None):continue
                        value=number(balance)
                        if "balance" in old:value=min(value,number(old["balance"]))
                        if old.get("settled_source") in {"broker_settled","broker_account_currency_ledger"}:
                            prior=number(old["settled"])
                            verified=min(verified,prior) if verified is not None else prior
                        fx="1" if ccy=="NZD" else extra.get(("ExchangeRate",ccy),old.get("fx_nzd"))
                        if fx is not None and old.get("fx_nzd") is not None:
                            fx=max(positive(fx),positive(old["fx_nzd"]))
                        cash[ccy]={"balance":str(value),
                                   "balance_source":"broker_native_balance" if exact_balance is not None else
                                       old.get("balance_source","broker_total_cash_balance"),
                                   "settled":str(verified) if verified is not None else None,
                                   "settled_source":"broker_account_currency_ledger" if verified is not None else "unverified",
                                   "fx_nzd":str(positive(fx)) if fx is not None else None}
            if not cash:
                raise failure("account_download_timeout", "账户现金数据未完整返回，交易已阻止")
            orders = self.orders(force=True) if force_orders else self.orders()
            # A slow order download must not re-date the earlier cash and
            # positions snapshot. Resume and risk checks require freshness.
            if not self.session.connected() or not 0 <= self.clock() - downloaded <= 15:
                raise failure("account_download_timeout", "账户现金/持仓数据已过期，策略订单已阻止")
            result = {
                "authenticated": True, "timestamp": str(downloaded), "cash": cash,
                "positions": {conid: str(number(row["quantity"]))
                              for conid, row in positions.items() if number(row["quantity"]) != 0},
                "orders": orders,
                "open_orders": [row for row in orders if row["active"]],
                "max_order_nzd": self.max_order,
            }
            if force_orders:
                nav = account_metric(summary, values, "NetLiquidation", ("NZD",))
                gross = account_metric(summary, values, "GrossPositionValue", ("NZD",))
                if gross is None and not result["positions"]:
                    gross=number(0)
                result["nav_nzd"] = str(nav) if nav is not None else None
                result["gross_nzd"] = str(gross) if gross is not None else None
                result["cash_account"] = types == {"CASH"} or flex_category=="cash"
                result["margin_account"] = native_margin
                result["margin_capability_source"] = margin_capability_source
                result["paper"]=self.paper
            return result

    @staticmethod
    def _execution_time(value):
        text = str(value).strip()
        for fmt in ("%Y%m%d  %H:%M:%S", "%Y%m%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
            try:
                parsed = datetime.strptime(text[:17].strip(), fmt)
                return parsed.replace(tzinfo=NY).timestamp()
            except ValueError:
                continue
        raise Rejected("券商成交时间无效")

    def recent_trade_history(self):
        from .recent_trades import read_recent
        return read_recent(self)

    def strategy_trades(self):
        with self.lock:
            self._require_execution()
            self.ready()
            session = self.session
            req_id = session.quote_sequence
            session.quote_sequence += 1
            request = {"event": threading.Event(), "rows": [], "error": None}
            session.execution_requests[req_id] = request
            try:
                exec_filter = self._sdk_object("ibapi.execution", "ExecutionFilter")
                exec_filter.acctCode = self.account
                session.client.reqExecutions(req_id, exec_filter)
                self._wait_event(request["event"])
                rows = list(request["rows"])
            finally:
                session.execution_requests.pop(req_id, None)
            selected = []
            for contract, execution in rows:
                ref = getattr(execution, "orderRef", "") or ""
                if not ref.startswith("rad-strat-"):
                    continue
                if getattr(execution, "acctNumber", None) != self.account:
                    raise Rejected("券商成交账户不匹配")
                if not re.fullmatch(r"rad-strat-[a-f0-9]{40}", ref):
                    raise Rejected("券商策略成交编号无效")
                selected.append((contract, execution))
            # Commission reports arrive separately; never fabricate a fee.
            deadline = time.monotonic() + 8
            while selected and time.monotonic() < deadline:
                with session.mutex:
                    missing = [getattr(e, "execId", "") for _, e in selected
                               if getattr(e, "execId", "") not in session.commissions]
                if not missing:
                    break
                time.sleep(0.05)
            result = []
            for contract, execution in selected:
                exec_id = getattr(execution, "execId", "")
                if not isinstance(exec_id, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", exec_id):
                    raise Rejected("券商成交编号无效")
                with session.mutex:
                    commission = session.commissions.get(exec_id)
                if commission is None or commission["commission"] is None:
                    raise Rejected("券商成交费用尚未确认")
                fee = number(commission["commission"])
                if fee < 0:
                    raise Rejected("券商成交费用无效")
                side = {"BOT": "BUY", "SLD": "SELL"}.get(getattr(execution, "side", None))
                if side is None or getattr(contract, "secType", None) != "STK":
                    raise Rejected("券商策略成交与已核实合约不匹配")
                size = positive(getattr(execution, "shares", None))
                if size != size.to_integral_value() or size > 1_000_000:
                    raise Rejected("策略成交数量无效")
                executed_at = self._execution_time(getattr(execution, "time", ""))
                if executed_at <= 0 or executed_at > self.clock() + 60:
                    raise Rejected("策略成交时间无效")
                currency = getattr(contract, "currency", "")
                if not re.fullmatch(r"[A-Z]{3}", currency or ""):
                    raise Rejected("策略成交币种无效")
                if commission["currency"] and commission["currency"] != currency:
                    raise Rejected("券商成交费用币种不匹配")
                result.append({
                    "execution_id": exec_id,
                    "order_ref": execution.orderRef,
                    "conid": str(contract.conId),
                    "side": side,
                    "quantity": int(size),
                    "price": str(positive(getattr(execution, "price", None))),
                    "commission": str(fee),
                    "currency": currency,
                    "executed_at": str(executed_at),
                })
            return result

    def manual_contract(self, symbol):
        with self.lock:
            self._require_manual()
            if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", symbol):
                raise Rejected("Invalid US stock ticker")
            if symbol in self._manual_contracts:
                return dict(self._manual_contracts[symbol])
            contract = self._sdk_object("ibapi.contract", "Contract")
            contract.symbol, contract.secType, contract.currency, contract.exchange = symbol,"STK","USD","SMART"
            session=self.session
            req_id=session.quote_sequence
            session.quote_sequence+=1
            request={"event":threading.Event(),"rows":[],"error":None}
            session.contract_requests[req_id]=request
            try:
                session.client.reqContractDetails(req_id,contract)
                self._wait_event(request["event"])
            finally:
                session.contract_requests.pop(req_id,None)
            if request["error"]:
                raise Rejected("IBKR contract lookup rejected")
            us_primary={"NASDAQ","ISLAND","NYSE","ARCA","AMEX","NYSEAMERICAN","BATS","IEX"}
            candidates={}
            for row in request["rows"]:
                primary=getattr(row,"primaryExchange",None)
                conid=getattr(row,"conId",None)
                if (getattr(row,"secType",None)=="STK" and getattr(row,"currency",None)=="USD"
                        and symbol in (getattr(row,"symbol",None),getattr(row,"localSymbol",None))
                        and primary in us_primary and type(conid) is int and conid>0):
                    candidates[conid]={"conid":str(conid),"symbol":symbol,"currency":"USD","primary":primary}
            if len(candidates)!=1:
                raise Rejected("Ticker is not uniquely verified as a US listed stock or ETF")
            resolved=next(iter(candidates.values()))
            self._manual_contracts[symbol]=resolved
            return dict(resolved)

    def _validate_manual_contract(self, info):
        if not isinstance(info,dict) or self._manual_contracts.get(info.get("symbol"))!=info:
            raise Rejected("Order contract not verified")
        return info

    def manual_quote(self, info):
        with self.lock:
            self._require_manual()
            self._validate_manual_contract(info)
            if us_market_session(self.clock())!="Regular":
                raise Rejected("Market order requires an open regular trading session")
            return self._quote_contract(info,info["primary"],allow_delayed=True)

    def _manual_ticket(self, order, info, reference, whatif):
        from .manual_trade import normalize
        raw=normalize(order)
        if raw!=order or order["symbol"]!=info["symbol"]:
            raise Rejected("Order or contract changed")
        self._validate_manual_contract(info)
        if not re.fullmatch(r"rad-manual-[a-f0-9]{32}",reference):
            raise Rejected("Invalid manual order reference")
        contract=self._sdk_object("ibapi.contract","Contract")
        contract.conId=int(info["conid"])
        contract.symbol,contract.secType,contract.currency,contract.exchange=info["symbol"],"STK","USD","SMART"
        contract.primaryExchange=info["primary"]
        ticket=self._sdk_object("ibapi.order","Order")
        ticket.account=self.account
        ticket.action,ticket.orderType,ticket.totalQuantity,ticket.tif=order["side"],order["type"],order["quantity"],order["tif"]
        ticket.orderRef=reference
        ticket.outsideRth=order["session"]!="REGULAR"
        if order["type"]=="LMT":
            ticket.lmtPrice=float(positive(order["price"]))
        if order["session"]=="ALL_DAY":
            # 10.50.2 SDK uses the older field. IBKR documents automatic
            # OVERNIGHT -> EARLY translation for <=10.52.01.
            if hasattr(ticket,"includeEarly"):
                ticket.includeEarly=True
            elif hasattr(ticket,"includeOvernight"):
                ticket.includeOvernight=True
            else:
                raise Rejected("Installed broker SDK cannot route 24-hour orders")
        ticket.whatIf=whatif
        ticket.transmit=True
        return contract,ticket

    def manual_whatif(self,order,info):
        import secrets
        with self.lock:
            self._require_manual()
            contract,ticket=self._manual_ticket(order,info,"rad-manual-"+secrets.token_hex(16),True)
            if getattr(ticket,"whatIf",None) is not True:
                raise Rejected("Broker preview must be WhatIf; no order was transmitted")
            session=self.session
            with session.mutex:
                if session.next_order_id is None or len(session.preview_order_ids)>=10000:
                    raise Rejected("Broker preview identifier not ready; reconnect")
                order_id=session.next_order_id
                session.next_order_id+=1
                request={"account":self.account,"conid":info["conid"],"state":None,"error":None,"event":threading.Event()}
                session.manual_previews[order_id]=request
                session.preview_order_ids.add(order_id)
            try:
                session.client.placeOrder(order_id,contract,ticket)
                try:
                    self._wait_event(request["event"])
                except Rejected as exc:
                    if getattr(exc,"code",None)=="broker_callback_timeout" and request["state"] is not None:
                        raise failure("manual_preview_fee_missing","IBKR preview did not return verified commission/fee evidence; try a realistic limit or check IBKR") from None
                    raise
            finally:
                with session.mutex:session.manual_previews.pop(order_id,None)
            state=request["state"]
            if request["error"]=="gateway_api_read_only":
                raise failure("gateway_api_read_only","IBKR Gateway API is read-only; enable manual trading in official Gateway API settings")
            if request["error"] == "identity_mismatch":
                raise failure("manual_preview_identity", "IBKR preview identity did not match")
            if request["error"] or state is None:
                raise failure("manual_preview_rejected", "IBKR did not return a valid commission and margin preview")
            reason=getattr(state,"rejectReason","") or ""
            if reason or (getattr(state,"status","") or "") in {"Rejected","Inactive","Cancelled","ApiCancelled"}:
                # Categorize only, never log private broker reject text.
                category=("price" if re.search(r"price|limit",reason,re.I) else
                          "permissions" if re.search(r"permission|eligible|restricted",reason,re.I) else
                          "cash" if re.search(r"fund|cash|margin",reason,re.I) else "other")
                event("manual_preview_check",stage="broker_reject",outcome=category)
                raise failure("manual_preview_broker_"+category,"IBKR rejected the preview; check the order details or broker permissions")
            details,shape,log_code=_preview_fee_details(state)
            if details is None:
                event("manual_preview_check",stage="whatif_fee_shape",outcome=shape,code=log_code)
                raise failure("manual_preview_fee_missing","IBKR did not return a valid commission estimate or upper bound")
            impact=getattr(state,"initMarginChange",None)
            try:impact=str(number(impact))
            except Rejected:impact=None
            currency=details["currency"]
            currency_kind=("order_currency" if currency==info["currency"] else "verified_iso_currency"
                           if isinstance(currency,str) and re.fullmatch(r"[A-Z]{3}",currency) else "currency_missing")
            event("manual_preview_check",stage="whatif_currency",outcome=currency_kind)
            if self.history_identity()==self.account and session is self.session and currency_kind!="currency_missing":
                with session.mutex: session.manual_api_evidence="enabled"
            return {**details,
                    "margin_impact":impact,"margin_currency":getattr(state,"marginCurrency",""),
                    "margin":_preview_margin_details(state),
                    "rejected":bool(getattr(state,"rejectReason","")),
                    "warning":bool(request.get("warning_seen") or getattr(state,"warningText",""))}

    def manual_submit(self,order,info,reference):
        with self.lock:
            self._require_manual()
            contract,ticket=self._manual_ticket(order,info,reference,False)
            session=self.session
            with session.mutex:
                if session.next_order_id is None:
                    raise Rejected("Broker order ID unavailable")
                order_id=session.next_order_id
                session.next_order_id+=1
                session.order_state[order_id]={"id":str(order_id),"ref":reference,"symbol":info["symbol"],
                    "conid":info["conid"],"side":order["side"],"quantity":str(order["quantity"]),
                    "currency":info["currency"],"type":order["type"],"price":order["price"],
                    "account":self.account,"status":"","filled":"0"}
            self._orders_cache=(0.0,None)
            session.client.placeOrder(order_id,contract,ticket)
            deadline=time.monotonic()+10
            while time.monotonic()<deadline:
                with session.mutex:
                    row=dict(session.order_state.get(order_id,{}))
                if row.get("status") in {"Submitted","PreSubmitted","Filled"} and row.get("ref")==reference:
                    result={"order_id":str(order_id),"status":row["status"]}
                    if row.get("perm_id"):result["perm_id"]=row["perm_id"]
                    return result
                if row.get("status") in self._TERMINAL_ORDER_STATES or not session.connected():
                    break
                time.sleep(.05)
            raise Rejected("Broker acknowledgement uncertain")

    def manual_amend(self,original,order,info):
        from .manual_trade import unique_original,normalize,same_terms
        with self.lock:
            self._require_manual()
            if (normalize(order)!=order or same_terms(original,order)
                    or any(order.get(k)!=original.get(k) for k in ("symbol","side","session"))):
                raise Rejected("Edit must preserve symbol, side and trading session")
            self._validate_manual_contract(info)
            if str(info["conid"])!=str(original.get("conid")):
                raise Rejected("Original order contract changed")
            unique_original(self.orders(force=True),original)
            session=self.session;oid=int(original["id"])
            with session.mutex:
                key=session._order_key(oid,verified_perm_id(original["perm_id"]))
                cached=session.order_state.get(key)
                if (not cached or cached.get("ref")!=original["ref"] or cached.get("id")!=original["id"]
                        or cached.get("perm_id")!=original["perm_id"] or cached.get("identity_conflict")
                        or cached.get("status") not in {"Submitted","PreSubmitted"}
                        or cached.get("filled_verified") is not True or number(cached["filled"])!=0
                        or not same_terms(cached,original) or not session.connected() or session.upstream_down):
                    raise Rejected("Broker order ownership unverified")
                ticket=copy.deepcopy(cached.get("order_object"))
                contract=copy.deepcopy(cached.get("contract_object"))
                if (ticket is None or contract is None or getattr(ticket,"clientId",None)!=73
                        or getattr(ticket,"account",None)!=self.account
                        or getattr(ticket,"orderRef",None)!=original["ref"]
                        or getattr(ticket,"whatIf",None) is not False
                        or getattr(ticket,"orderId",None)!=oid or session.client.clientId!=73
                        or verified_perm_id(getattr(ticket,"permId",None))!=original["perm_id"]
                        or getattr(ticket,"action",None)!=original["side"]
                        or getattr(ticket,"orderType",None)!=original["type"]
                        or getattr(ticket,"tif",None)!=original["tif"]
                        or broker_order_session(contract,ticket)!=original["session"]
                        or getattr(contract,"symbol",None)!=original["symbol"]
                        or str(getattr(contract,"conId",None))!=str(info["conid"])
                        or number(getattr(ticket,"totalQuantity",None))!=number(original["quantity"])
                        or (original["type"]=="LMT" and number(getattr(ticket,"lmtPrice",None))!=number(original["price"]))):
                    raise Rejected("Original broker ticket is unverified")
                ticket.totalQuantity=order["quantity"]
                ticket.orderType=order["type"]
                ticket.tif=order["tif"]
                if order["type"]=="LMT":
                    ticket.lmtPrice=float(positive(order["price"]))
                else:
                    from ibapi.const import UNSET_DOUBLE
                    ticket.lmtPrice=UNSET_DOUBLE
                ticket.transmit=True
                self._orders_cache=(0.0,None)
                # Do not leave a callback gap between final checks and dispatch.
                session.amend_watch[oid]=set()
                try:
                    session.client.placeOrder(oid,contract,ticket)
                except Exception:
                    session.amend_watch.pop(oid,None)
                    raise
            try:
                until=time.monotonic()+10
                while time.monotonic()<until:
                    with session.mutex:
                        row=dict(session.order_state.get(key,{}))
                        errors=set(session.amend_watch[oid])
                    if (not session.connected() or session.upstream_down or row.get("identity_conflict")
                            or row.get("client_id")!=73 or row.get("account")!=self.account
                            or any(row.get(k)!=original[k] for k in ("id","ref","perm_id","symbol","conid","side","currency"))):
                        break
                    if errors:
                        if not errors.issubset({105,111,134,329}):break
                        if (same_terms(row,original) and row.get("status") in {"Submitted","PreSubmitted"}
                                and row.get("filled_verified") and number(row["filled"])==0):
                            return {"order_id":original["id"],"amend_rejected":True}
                        break
                    if same_terms(row,order) and row.get("status") in {"Submitted","PreSubmitted","Filled"}:
                        return {"order_id":original["id"],"status":"Edit acknowledged by broker"}
                    if row.get("status") in self._TERMINAL_ORDER_STATES:break
                    time.sleep(.05)
            finally:
                with session.mutex:session.amend_watch.pop(oid,None)
            raise Rejected("Broker edit acknowledgement uncertain")

    def manual_cancel(self,order_id,reference,perm_id=None,original=None):
        with self.lock:
            self._require_manual()
            if (not isinstance(order_id,str) or not re.fullmatch(r"[1-9][0-9]{0,19}",order_id)
                    or not re.fullmatch(r"rad-manual-[a-f0-9]{32}",reference)):
                raise Rejected("Invalid manual order")
            if perm_id is not None and not verified_perm_id(perm_id):
                raise Rejected("Invalid broker Host order ID")
            fresh=self.orders(force=True)
            if original is not None:
                from .manual_trade import unique_original
                unique_original(fresh,original)
            rows=[r for r in fresh if r["active"] and r.get("observed") is not False and r["id"]==order_id and r["ref"]==reference
                  and (perm_id is None or r.get("perm_id")==verified_perm_id(perm_id))]
            if len(rows)!=1:
                raise Rejected("The broker order is no longer active")
            cancel=self._sdk_object("ibapi.order_cancel","OrderCancel")
            self._orders_cache=(0.0,None)
            session=self.session
            with session.mutex:
                if original is not None:
                    from .manual_monitor import same_terms
                    row=session.order_state.get(session._order_key(int(order_id),verified_perm_id(perm_id)),{})
                    if (original["id"]!=order_id or original["ref"]!=reference or original["perm_id"]!=perm_id
                            or row.get("account")!=self.account or row.get("client_id")!=73 or session.client.clientId!=73
                            or row.get("_session_generation")!=session.order_window_generation
                            or row.get("_fill_generation")!=session.order_window_generation
                            or row.get("filled_verified") is not True or number(row["filled"])!=0
                            or row.get("status") not in {"Submitted","PreSubmitted"}
                            or any(row.get(k)!=original[k] for k in ("id","ref","perm_id","symbol","conid","side","currency"))
                            or row.get("identity_conflict") or session.upstream_down or not session.connected()
                            or not same_terms(row,original)):
                        raise Rejected("Original order changed before cancellation")
                session.client.cancelOrder(int(order_id),cancel)
            return {"status":"Cancel requested; broker confirmation pending"}

    def submit_strategy_order(self, order):
        with self.lock:
            self._require_execution()
            if not isinstance(order, dict) or set(order) != {
                "order_ref", "conid", "symbol", "currency", "listing_exchange",
                "side", "order_type", "tif", "quantity",
            }:
                raise Rejected("策略订单字段无效")
            contract_info = self._strategy_contracts.get((order["symbol"], order["currency"]))
            if (contract_info is None or contract_info["conid"] != order["conid"]
                    or order["listing_exchange"] != "NASDAQ.NMS"):
                raise Rejected("策略证券尚未核实")
            if not isinstance(order["order_ref"], str) or not re.fullmatch(
                    r"rad-strat-[a-f0-9]{40}", order["order_ref"]):
                raise Rejected("策略订单幂等编号无效")
            valid = (
                (order["side"], order["order_type"], order["tif"]) == ("BUY", "MOC", "DAY")
                or (order["side"], order["order_type"], order["tif"]) == ("SELL", "MKT", "OPG")
            )
            if not valid:
                raise Rejected("隔夜策略只允许 MOC 入场和 MOO 出场")
            quantity = positive(order["quantity"])
            if quantity != quantity.to_integral_value() or quantity > 1_000_000:
                raise Rejected("策略订单数量无效")
            self.ready()
            session = self.session
            with session.mutex:
                if session.next_order_id is None:
                    raise Rejected("券商订单编号尚未就绪")
                order_id = session.next_order_id
                session.next_order_id += 1
                session.order_state[order_id] = {
                    "id": str(order_id), "ref": order["order_ref"],
                    "symbol": order["symbol"], "conid": order["conid"],
                    "side": order["side"], "quantity": str(int(quantity)),
                    "account": self.account, "status": "", "filled": "0",
                }
            contract = self._sdk_object("ibapi.contract", "Contract")
            contract.conId = int(order["conid"])
            contract.symbol, contract.secType = order["symbol"], "STK"
            contract.currency, contract.exchange = order["currency"], "SMART"
            contract.primaryExchange = "NASDAQ"
            ticket = self._sdk_object("ibapi.order", "Order")
            ticket.action = order["side"]
            ticket.orderType = order["order_type"]
            ticket.tif = order["tif"]
            ticket.totalQuantity = int(quantity)
            ticket.orderRef = order["order_ref"]
            ticket.account = self.account
            ticket.outsideRth = False
            ticket.transmit = True
            self._orders_cache = (0.0, None)
            session.client.placeOrder(order_id, contract, ticket)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                with session.mutex:
                    status = session.order_state.get(order_id, {}).get("status", "")
                if status in {"Submitted", "PreSubmitted"}:
                    return [{"order_id": str(order_id), "order_status": status}]
                if status == "Filled":
                    return [{"order_id": str(order_id), "order_status": "Submitted"}]
                if status in {"Cancelled", "Canceled", "Inactive", "ApiCancelled"}:
                    raise Rejected("券商未接受策略订单")
                if not session.connected():
                    raise failure("broker_disconnected", "IBKR 已断开连接，请重新登录")
                time.sleep(0.05)
            raise Rejected("券商未确认策略订单；已停止自动重试")

    def cancel_strategy_order(self, order_id):
        with self.lock:
            self._require_execution()
            if not isinstance(order_id, str) or not re.fullmatch(r"\d{1,20}", order_id):
                raise Rejected("策略订单编号无效")
            self.ready()
            self._orders_cache = (0.0, None)
            cancel = self._sdk_object("ibapi.order_cancel", "OrderCancel")
            self.session.client.cancelOrder(int(order_id), cancel)
            return {"state": "cancel_requested"}

    def diagnostics(self):
        try:
            with self.lock:
                self.ready()
            return {"provider": "ibkr_tws_read_only", "code": "broker_session_ready", "session_ready": True,
                    "read_only": True, "trading_verified": False}
        except Rejected:
            return {"provider": "ibkr_tws_read_only", "code": "gateway_unavailable", "session_ready": False,
                    "read_only": True, "trading_verified": False}
