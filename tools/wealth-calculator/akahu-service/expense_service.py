"""Owner-only, read-only Akahu expense feed. Never serve this behind public ingress."""
import json
import gzip
import sys
import traceback
import math
import base64
import hashlib
import sqlite3
import secrets
import unicodedata
import os
import re
import threading
import time
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone, date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen, HTTPRedirectHandler, build_opener
from zoneinfo import ZoneInfo

NZ = ZoneInfo("Pacific/Auckland")
BASE = "https://api.akahu.io/v1/"
CURRENCIES = {"NZD", "AUD", "USD", "CNY"}
TRANSFER = re.compile(r"^(?:internal |inter-account )?transfers?$|^credit card (?:payments?|repayments?)$|^(?:savings|investment) transfers?$", re.I)
UNCLASSIFIED_CATEGORY = re.compile(r"^(?:未分类(?:支出)?|unclassifi(?:ed|able)|uncategori[sz]ed|unknown expense)$", re.I)
# Specific marketplace or explicitly named food-service merchants, not generic
# shopping, bare Uber, or a person-to-person payment note.
DINING_MERCHANT = re.compile(
    r"\b(?:door\s?dash|uber\s+eats|menulog|restaurants?|caf[eé]s?|takeaways?|fast food|"
    r"mc\s?donald(?:['’]?s)?|kfc|burger king|pizza hut|domino['’]?s|carl['’]?s\s*jr|"
    r"nando['’]?s|starbucks|duck island ice crea(?:m)?|jadetown uyghur cuis(?:ine)?|"
    r"oodles cbd|aroha eats|sumo sushi)\b|餐厅|餐馆|外卖|咖啡店", re.I)
DINING_AMBIGUOUS = re.compile(r"\b(?:internet caf[eé]|restaurant equipment|restaurant suppl(?:y|ies)|(?:jadetown uyghur cuis(?:ine)?|oodles cbd|aroha eats|sumo sushi)\s+(?:equipment|suppl(?:y|ies)))\b", re.I)

# Recognize merchant identity, not a payment processor or a generic card label.
# Explicit grocery shops may have the wrong upstream category, not just an
# absent category. Protect verified transfers, refunds and other special flows.
GROCERY_CATEGORY = re.compile(r"^(?:groceries|grocery stores?|supermarkets?|supermarket shopping|超市(?:购物)?|生鲜超市)$", re.I)
GROCERY_MERCHANT = re.compile(
    r"\b(?:foodie asian(?: supermarket)?|yi cart|yi\s?mai mart|pak[\s'’\-]*n[\s'’\-]*save|"
    r"woolworths|countdown|new world|freshchoice|four square|supervalue|"
    r"supermarkets?|grocery stores?)\b|超市", re.I)
GROCERY_AMBIGUOUS = re.compile(
    r"\b(?:fuel|petrol|service station|liquor|bottle store|pharmacy|chemist|hotel|motor inn|"
    r"restaurant|caf[eé]|wholesale equipment|software|gift card|door\s?dash|uber\s+eats)\b", re.I)
PURCHASE_TYPES = {"EFTPOS","CREDIT CARD","DEBIT CARD","DEBIT","PAYMENT"}

# Explicit public business/service names, only for known upstream omissions
# or the specific coarse category they can safely disambiguate. Keep
# unknown transfers and vague payment processors out of this mapping.
KNOWN_PURCHASE_CATEGORIES = (
    (re.compile(r"(?<![a-z])greenlane medical spec(?:ialists?)?\b", re.I), "Medical", frozenset()),
    (re.compile(r"(?<![a-z])(?:efs\s*post|chinz logistics)\b", re.I), "邮寄快递",
        frozenset({"transport services (not elsewhere classified)"})),
    (re.compile(r"(?<![a-z])vtnz\b", re.I), "车辆相关",
        frozenset({"transport services (not elsewhere classified)"})),
    (re.compile(r"(?<![a-z])oyunfor\b", re.I), "游戏", frozenset()),
    (re.compile(r"(?<![a-z])village green seeds?\b", re.I), "园艺用品", frozenset()),
    (re.compile(r"(?<![a-z])wasters recyclin(?:g)?\b", re.I), "家政清洁", frozenset()),
    (re.compile(r"(?<![a-z])(?:auckland duty\s?free|taobao)\b", re.I), "日常购物", frozenset()),
    (re.compile(r"(?<![a-z])tourism holdings\b", re.I), "旅游", frozenset()),
    (re.compile(r"(?<![a-z])(?:apple|itunes)\.com/bill\b", re.I), "数字订阅与软件",
        frozenset({"electronics", "electronic and appliance stores", "computer equipment", "电子产品"})),
)
KNOWN_PURCHASE_AMBIGUOUS = re.compile(
    r"\b(?:transfers?|loan|mortgage|repayments?|refunds?|reversals?|reimbursements?|salary|rent|bond|"
    r"investment|budget|supplies|equipment|gift cards?)\b|转账|退款|贷款|投资", re.I)

def known_purchase_category(name, evidence):
    if any(KNOWN_PURCHASE_AMBIGUOUS.search(value) for value in evidence):
        return None
    candidates = {category for matcher, category, upstream in KNOWN_PURCHASE_CATEGORIES
                  if (UNCLASSIFIED_CATEGORY.fullmatch(name.strip()) or name.strip().casefold() in upstream)
                  and any(matcher.search(value) for value in evidence)}
    return next(iter(candidates)) if len(candidates)==1 else None


WBC_BILL_PAYMENT = re.compile(r"\bWBC\s+(?:INTERNET\s+)?BILL\s+PAYMENT\b", re.I)
# A named trade-service business before the generic Westpac channel marker
# is evidence of an external invoice, not a named bank-account transfer.
TRADE_PREFIX = r"^(?:[0-9]{1,12}\s*)?[A-Za-z][A-Za-z0-9&.'’ -]{1,64}\s+"
TRADE_SUFFIX = r"(?:\s+(?:ltd\.?|limited))?$"
TRADE_BILL_PAYEE = re.compile(
    TRADE_PREFIX +
    r"(?:builders?|plumbers?|electricians?|roofers?|painters?|tilers?|glaziers?|carpenters?|"
    r"building services|electrical services|plumbing services|roofing services)" + TRADE_SUFFIX, re.I)
# Plumbing businesses often trade under a combined plumbing and gas-services
# name. Accept the complete business label (including a shortened bank suffix)
# without treating a standalone gas supplier or plumbing supplies as a repair.
PLUMBING_PAYEE = re.compile(
    TRADE_PREFIX + r"(?:plumbing(?:\s+services|(?:\s*(?:&|and)\s*|\s+)gas"
    r"(?:\s+serv(?:ices?)?|\s*fitting)?)?|plumbers?)" + TRADE_SUFFIX, re.I)
TRADE_BILL_AMBIGUOUS = re.compile(r"\b(?:own|internal|transfer|savings?|loan|mortgage|top[ -]?up|credit card|investment|refund|reversal|budget)\b", re.I)
PLUMBING_AMBIGUOUS = re.compile(
    r"\b(?:investments?|investing|loans?|refunds?|repayments?|my|funds?|supplies|insurance|fees?)\b"
    r"|投资|转账|房贷|贷款|退款|已剔除", re.I)


# A known, user-confirmed business name can occur inside a processor or
# bank statement label. Match the merchant phrase, not the word "plumbing".
# Keep full-name matching for unfamiliar businesses and all financial guards.
KNOWN_PLUMBING_MERCHANT = re.compile(r"(?<![a-z])j\.?\s*g\.?\s*plumbing\b", re.I)
PLUMBING_CONTEXT = re.compile(r"\b(?:for|to)\b", re.I)


def plumbing_label(value):
    if isinstance(value, dict):
        value = value.get("name")
    return " ".join(value.split()) if isinstance(value, str) and len(value)<=512 else ""


def known_plumber(value):
    label = plumbing_label(value)
    return bool(KNOWN_PLUMBING_MERCHANT.search(label)
                and not TRADE_BILL_AMBIGUOUS.search(label)
                and not PLUMBING_AMBIGUOUS.search(label))


def named_plumber(value):
    label = plumbing_label(value)
    return known_plumber(label) or bool(len(label)<=160 and PLUMBING_PAYEE.fullmatch(label)
                and not TRADE_BILL_AMBIGUOUS.search(label)
                and not PLUMBING_AMBIGUOUS.search(label) and not PLUMBING_CONTEXT.search(label))


def plumbing_payee(t):
    meta = t.get("meta") or {}
    return any(named_plumber(source.get(key)) for source in (t,meta) for key in ("payee","payee_name"))


def named_trade_bill(description):
    channel = WBC_BILL_PAYMENT.search(description)
    if not channel:
        return False
    payee=description[:channel.start()].strip()
    return bool(TRADE_BILL_PAYEE.fullmatch(payee) and not TRADE_BILL_AMBIGUOUS.search(payee))

TRANSFER_HINT = re.compile(r"\b(?:transfers?|top[ -]?ups?|add(?:ed)? money|own account|internal movement|between accounts)\b", re.I)
WISE_CREDIT_TOPUP = re.compile(r"^(?:topped\s+up\s+(?:your\s+)?account|added\s+money(?:\s+to\s+(?:your\s+)?account)?|top[ -]?up(?:\s+(?:your\s+)?account)?)$", re.I)
CARD_PAYMENT = re.compile(r"credit card (?:payment|repayment)|card repayment|payment received|thank you for (?:your )?payment|\b(?:amex|american express)\b|westpac\s+platinum|platinum\s+(?:card\s+)?(?:payment|repayment)", re.I)
BROKER = re.compile(r"(?<![a-z])(?:ibkr|ib\s+llc|interactive\s+brokers?|moomoo|futu(?:\s+securities)?|tiger\s*brokers?)\b|老虎(?:证券)?", re.I)
SALARY = re.compile(r"\b(?:salary|salaries|wages?|payroll)\b", re.I)
RENT = re.compile(r"\b(?:rent|rental income)\b|\bairbnb\s+pay\s*ou\s*t\b", re.I)
RENT_BOND = re.compile(r"\b(?:room|flat|rental|tenancy|housing|property)\s+bond\b",re.I)
LOAN = re.compile(r"\b(?:mortgage|home loan|loan repayments?)\b", re.I)
FINANCING = re.compile(r"\b(?:loan\s+(?:drawdowns?|draw[ -]downs?|advances?|disbursements?|settlements?|discharge|payout)|mortgage\s+(?:drawdowns?|advances?|settlements?|discharge|payout)|home\s+loan\s+(?:drawdowns?|advances?|settlements?)|refinanc(?:e|ed|ing)|loan\s+settlement|settlement\s+of\s+(?:loan|mortgage))\b|再融资|转贷|房贷放款", re.I)
TAX = re.compile(r"\b(?:tax(?:es)?|rates|ird)\b", re.I)
PROPERTY_RATES_CATEGORY = re.compile(r"^(?:local\s+government|rates|property rates?|(?:auckland\s+)?council rates?|local authority rates?|municipal rates?)$", re.I)
PROPERTY_RATES_LABEL = re.compile(r"\b(?:property rates?|council rates?|local authority rates?|municipal rates?)\b|地税|市政费", re.I)
CARD_CREDIT = re.compile(r"\b(?:cashback|statement credit|reward(?:s)? credit|rebate)\b",re.I)
REFUND = re.compile(r"\b(?:refund(?:ed)?|reversal|returned purchase|chargeback)\b", re.I)
DRAW_LABEL = re.compile(r"\bloan\s*draw[ -]*dow[ -]*n(?:s)?\b",re.I)
SETTLEMENT_PROCEEDS = re.compile(r"\bsettlement\s+proceeds\b",re.I)
SOLICITOR_BALANCE = re.compile(r"\b(?:law|lawyers?|legal|solicitors?)\b.*\bbalance\b",re.I)
CONTRIBUTION = re.compile(r"\b(?:contribution|repayment|repayments)\b",re.I)
CASH_ADVANCE = re.compile(r"\bcash[ -]+advance\b",re.I)
ADVANCE_COST = re.compile(r"\b(?:interest|fee|fees|charge|charges)\b",re.I)


class FeedError(Exception):
    def __init__(self, message, code="feed_invalid"):
        super().__init__(message)
        self.code = code


# Diagnostic records are independent of the plan/history databases. Only
# fixed operation names, exception categories and this module's line numbers
# are stored, never arguments, URLs, account IDs, financial values or messages.
LOG_DAYS = 15
LOG_DAY_BYTES = 128 * 1024
_LOG_FILE = re.compile(r"^events-(\d{4}-\d{2}-\d{2})\.jsonl(?:\.gz)?$")
_LOG_ROUTES = frozenset({"plan", "expenses", "static", "request", "service", "storage", "budget_alert"})
_LOG_ERRORS = {FeedError: "feed_error", ValueError: "validation", TypeError: "type_error",
               AttributeError: "attribute_error", sqlite3.Error: "sqlite_error",
               OSError: "io_error", TimeoutError: "timeout", ConnectionError: "connection_error"}
_LOG_FEED_CODES = frozenset({"feed_invalid", "upstream_auth", "upstream_http", "upstream_io",
                            "upstream_parse", "upstream_timeout", "upstream_size", "upstream_shape"})

def diagnostic_kind(error):
    if error is None:
        return None
    if isinstance(error, FeedError):
        return error.code if error.code in _LOG_FEED_CODES else "feed_error"
    # Specific OSError subclasses precede the generic classification.
    for typ in (TimeoutError, ConnectionError, sqlite3.Error, ValueError, TypeError, AttributeError, OSError):
        if isinstance(error, typ):
            return _LOG_ERRORS[typ]
    return "unexpected"

class Diagnostics:
    """Private daily JSONL, gzip completed days, retain a rolling 15 UTC calendar days.

    The fixed daily ceiling bounds 15 raw files to 1.875 MiB; if
    exhausted, emit a distinct storage warning to the inherited journal.
    Logging failure must never alter a request result or replay a write.
    """
    def __init__(self, state, now=lambda: datetime.now(timezone.utc), daily_bytes=LOG_DAY_BYTES):
        self.root = Path(state) / "diagnostics"
        self.now = now
        self.daily_bytes = daily_bytes
        self.lock = threading.Lock()
        self.day = None
        self.warning_day = None
        self.warned = set()
        self.dropped = 0

    def _fallback(self, kind, count=None):
        if kind in self.warned:
            return
        self.warned.add(kind)
        try:
            event={"time":self.now().isoformat(timespec="seconds"),"component":"wealth","level":"ERROR","operation":"storage","kind":kind}
            if type(count) is int:
                event["count"]=count
            print(json.dumps(event),file=sys.stderr,flush=True)
        except (OSError, ValueError):
            pass

    def _maintain(self, today):
        self.root.mkdir(mode=0o700, exist_ok=True)
        if not self.root.is_dir() or self.root.is_symlink():
            raise OSError("unsafe diagnostic directory")
        cutoff = today - timedelta(days=LOG_DAYS-1)
        for item in sorted(self.root.iterdir()):
            match = _LOG_FILE.fullmatch(item.name)
            if not match or item.is_symlink() or not item.is_file():
                continue
            try:
                day = date.fromisoformat(match.group(1))
            except ValueError:
                continue
            if day < cutoff:
                item.unlink()
            elif day < today and item.suffix == ".jsonl":
                target = item.with_suffix(".jsonl.gz")
                if target.exists() or target.is_symlink():
                    # Do not overwrite an ambiguous archive; keep the old file.
                    self._fallback("rotation_conflict")
                    continue
                temp = item.with_suffix(".jsonl.gz.next")
                if temp.exists() or temp.is_symlink():
                    self._fallback("rotation_conflict")
                    continue
                try:
                    with item.open("rb") as source, temp.open("xb") as raw:
                        os.chmod(temp, 0o600)
                        with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as archive:
                            while block := source.read(64*1024):
                                archive.write(block)
                    os.replace(temp, target)
                    item.unlink()
                finally:
                    temp.unlink(missing_ok=True)
        self.day = today

    def record(self, operation, status=None, error=None, request_id=None, method=None, level=None):
        if operation not in _LOG_ROUTES:
            operation = "request"
        now = self.now()
        event = {"time":now.isoformat(timespec="seconds"), "component":"wealth",
                 "level":level or ("ERROR" if status is None or status >= 500 else "WARN"),
                 "operation":operation}
        if type(status) is int and 100 <= status <= 599:
            event["status"] = status
        if method in ("GET","PUT","HEAD"):
            event["method"] = method
        if isinstance(request_id,str) and re.fullmatch(r"[a-f0-9]{16}",request_id):
            event["request_id"] = request_id
        if error is not None:
            event["kind"] = diagnostic_kind(error)
            # Traceback frame line numbers local to this code are sufficient for
            # root-cause review without exception text, source lines or paths.
            event["lines"] = [line for frame,line in traceback.walk_tb(error.__traceback__)
                              if Path(frame.f_code.co_filename).name == "expense_service.py"][-6:]
        line = (json.dumps(event,separators=(",",":"))+"\n").encode()
        with self.lock:
            try:
                today = now.date()
                if self.warning_day != today:
                    self.warning_day = today
                    self.warned.clear()
                if self.day != today:
                    self._maintain(today)
                path = self.root / f"events-{today.isoformat()}.jsonl"
                if path.is_symlink():
                    raise OSError("unsafe diagnostic file")
                size = path.stat().st_size if path.exists() else 0
                if size + len(line) > self.daily_bytes:
                    self.dropped+=1
                    self._fallback("daily_log_capacity_reached")
                    return
                fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os,"O_NOFOLLOW",0), 0o600)
                with os.fdopen(fd,"ab") as stream:
                    stream.write(line)
            except OSError:
                self._fallback("diagnostic_write_failed")

    def heartbeat(self):
        with self.lock:
            if self.dropped:
                self.warned.discard("diagnostic_overflow_count")
                self._fallback("diagnostic_overflow_count",self.dropped)
                self.dropped=0
        self.record("service",200,level="INFO")

def maintain_diagnostics(log):
    while True:
        time.sleep(3600)
        log.heartbeat()

def review_diagnostics(state,today=None):
    """Read-only, bounded rollup of retained private diagnostics.

    This command is only for the existing private operator, never an HTTP
    endpoint. The result contains allowlisted categories and counts, not any
    stored raw lines, request IDs or financial values.
    """
    today=today or datetime.now(timezone.utc).date()
    root=Path(state)/"diagnostics"
    cutoff=today-timedelta(days=LOG_DAYS-1)
    counts=Counter()
    seen=set()
    invalid=0
    unavailable=0
    if root.is_symlink() or not root.is_dir():
        return {"days":[],"groups":[],"invalid":0,"unavailable":1}
    try:
        items=sorted(root.iterdir())
    except OSError:
        return {"days":[],"groups":[],"invalid":0,"unavailable":1}
    for item in items:
        match=_LOG_FILE.fullmatch(item.name)
        if not match or item.is_symlink() or not item.is_file():
            continue
        try:
            day=date.fromisoformat(match.group(1))
        except ValueError:
            invalid+=1
            continue
        if not cutoff<=day<=today:
            continue
        if day in seen:
            unavailable+=1
            continue
        try:
            opener=gzip.open if item.suffix==".gz" else open
            with opener(item,"rb") as stream:
                raw=stream.read(LOG_DAY_BYTES+1)
            if len(raw)>LOG_DAY_BYTES:
                unavailable+=1
                continue
            seen.add(day)
            for line in raw.splitlines():
                try:
                    e=json.loads(line)
                    level=e["level"];operation=e["operation"];status=e.get("status");kind=e.get("kind")
                    if (e.get("component")!="wealth" or level not in ("INFO","WARN","ERROR")
                            or operation not in _LOG_ROUTES or (status is not None and
                                (type(status) is not int or not 100<=status<=599))
                            or (kind is not None and kind not in _LOG_FEED_CODES|frozenset(_LOG_ERRORS.values())|{"unexpected"})):
                        raise ValueError("invalid entry")
                    counts[(level,operation,status,kind)]+=1
                except (KeyError,TypeError,ValueError,AttributeError):
                    invalid+=1
        except (OSError,EOFError):
            unavailable+=1
    groups=[{"level":level,"operation":op,"status":status,"kind":kind,"count":count}
            for (level,op,status,kind),count in sorted(counts.items(),key=lambda pair:str(pair[0]))]
    return {"days":[d.isoformat() for d in sorted(seen)],"groups":groups,"invalid":invalid,"unavailable":unavailable}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise FeedError("Unexpected upstream redirect")


def date_bounds(begin, end):
    return {"start": (begin - timedelta(milliseconds=1)).isoformat(timespec="milliseconds"),
            "end": (end - timedelta(milliseconds=1)).isoformat(timespec="milliseconds")}


def date_range(year, padding_days=0):
    begin = datetime(year, 1, 1, tzinfo=NZ) - timedelta(days=padding_days)
    end = datetime(year + 1, 1, 1, tzinfo=NZ) + timedelta(days=padding_days)
    return date_bounds(begin, end)


def account_number(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9 -]+", value):
        return ""
    digits = re.sub(r"[^0-9]", "", value)
    return digits if 12 <= len(digits) <= 22 else ""


def configured_refs(value):
    if not value:
        return set()
    refs = {account_number(token.strip()) for token in value.split(",")}
    if "" in refs or len(refs) > 20:
        raise FeedError("Invalid private loan reference configuration")
    return refs


def configured_rents(value):
    """Optional private, exact payer rules; no real names or amounts in source."""
    if not value:
        return ()
    try:
        raw=json.loads(base64.b64decode(value,validate=True))
        if not isinstance(raw,list) or len(raw)>20:
            raise ValueError()
        rules=[]
        for rule in raw:
            if set(rule)-{"bank","currency","payer","from","bond","category"}:
                raise ValueError()
            bank,currency,payer,start=(rule[k] for k in ("bank","currency","payer","from"))
            if not re.fullmatch(r"[a-z]{2,20}",bank) or currency not in CURRENCIES or not isinstance(payer,str) or not re.fullmatch(r"[0-9a-f]{64}",payer):
                raise ValueError()
            if datetime.fromisoformat(start).date().isoformat()!=start:
                raise ValueError()
            kind=rule.get("category","rent")
            if kind not in {"rent","salary","transfer_in"}: raise ValueError()
            bond=rule.get("bond")
            if bond is not None:
                if kind!="rent": raise ValueError()
                if set(bond)!={"date","total","amount"} or datetime.fromisoformat(bond["date"]).date().isoformat()!=bond["date"] or bond["date"]<start:
                    raise ValueError()
                bond=(bond["date"],money(bond["total"]),money(bond["amount"]))
                if not 0<bond[2]<=bond[1]: raise ValueError()
            rules.append((bank,currency,payer,start,bond,kind))
        if len({r[:3] for r in rules})!=len(rules):
            raise ValueError()
        return tuple(rules)
    except (ValueError,TypeError,KeyError,AttributeError,FeedError):
        raise FeedError("Invalid private rental classification configuration") from None


def rent_rule(record, rules):
    if record["amount"]<=0 or record["loan_ledger"] or record["card"] or record["targets"] or record["broker"] or record["financing"]:
        return None
    payer=hashlib.sha256(unicodedata.normalize("NFKC",record["description"]).strip().casefold().encode()).hexdigest()
    return next((rule for rule in rules if rule[:3]==(record["provider"],record["currency"],payer) and record["day"]>=rule[3]),None)


def reference_in_text(text, refs):
    # Complete exact loan/account reference only, with optional bank formatting.
    # Do not interpret arbitrary digit strings or partial account numbers as loans.
    return any(re.search(r"(?<![0-9-])(?<![0-9][ -])" + r"[ -]?".join(ref) + r"(?![0-9-]|[ -][0-9])", text) for ref in refs)


def is_revolving_transaction_account(account):
    # Westpac Choices Everyday is a combined transaction and revolving
    # credit facility, not an installment loan ledger. Match the verified
    # institution and product, not an arbitrary nickname or loan amount.
    return (provider_key(account)=="westpac" and safe_text(account.get("type")).upper()=="LOAN"
            and bool(re.search(r"\bchoices\s+everyday\b",safe_text(account.get("name")),re.I)))


def is_loan_account(account):
    # A pure installment ledger's mirror repayments and capitalized interest
    # must not double count cash flow. Revolving transaction accounts DO count.
    return not is_revolving_transaction_account(account) and (safe_text(account.get("type")).upper() == "LOAN" or bool((account.get("meta") or {}).get("loan_details")))


def is_credit_card(account):
    return re.sub(r"[^A-Z]","",safe_text(account.get("type")).upper()) == "CREDITCARD"


def card_label(account):
    """Classify only matching issuer + credit-card type; nicknames can be ambiguous."""
    if not is_credit_card(account):
        return ""
    provider = provider_key(account)
    if provider == "amex":
        return "amex"
    if provider == "westpac" and re.search(r"\bplatinum\b",safe_text(account.get("name")),re.I):
        return "platinum"
    return ""


def money(value):
    if isinstance(value, bool):
        raise FeedError("Invalid transaction amount")
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise FeedError("Invalid transaction amount") from exc
    if not result.is_finite() or abs(result) > Decimal("100000000000"):
        raise FeedError("Invalid transaction amount")
    return result


def as_date(value):
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if date.tzinfo is None:
            raise ValueError("missing timezone")
        return date.astimezone(NZ).date().isoformat()
    except (TypeError, AttributeError, ValueError) as exc:
        raise FeedError("Invalid transaction timestamp") from exc


def safe_text(value, default="", limit=160):
    return value[:limit] if isinstance(value, str) and value.strip() else default


def original_text(value):
    """Original statement text, with only account-like digit runs masked."""
    return re.sub(r"(?<![0-9])[0-9][0-9 -]{6,}[0-9](?![0-9])",
                  lambda m: "•••" if len(re.sub(r"[^0-9]","",m.group()))>=8 else m.group(), value)


def cash_category(record, refund=False):
    """High-level bank cash flow, not a claim about taxable income or returns."""
    category = record["category"]
    hint = " ".join((category, record["group"], record["description"], record["merchant"]))
    credit = record["amount"] > 0
    if record["broker"]:
        return ("broker_out" if credit else "invest")
    if record.get("mortgage"):
        return "loan"
    if refund:
        # Refunds reduce the corresponding expense, even when isolated in a period.
        return cash_category({**record, "amount": -record["amount"]})
    if record["transfer"] or record["type"] == "ATM" or CARD_PAYMENT.search(record["description"]):
        return "transfer_in" if credit else "transfer_out"
    if credit:
        if SALARY.search(hint):
            return "salary"
        if RENT_BOND.search(hint):
            return "bond_in"
        if RENT.search(hint):
            return "rent"
        return "other_in"
    if record["type"] == "LOAN" or LOAN.search(hint):
        return "loan"
    # The owner explicitly groups the entire Local Government bank category
    # with council rates. Council property rates are a household cost, not the
    # separate tax bucket. Only explicit property-rate evidence qualifies;
    # ordinary IRD/tax transactions, investments and transfers stay distinct.
    if PROPERTY_RATES_CATEGORY.fullmatch(category.strip()) or PROPERTY_RATES_LABEL.search(" ".join((category,record["description"],record["merchant"]))):
        return "spend"
    if record["type"] == "TAX" or TAX.search(category):
        return "tax"
    if category == "未分类":
        return "unknown_out"
    return "spend"


def provider_key(account):
    name = safe_text((account.get("connection") or {}).get("name")).lower()
    for key, pattern in (("wise",r"\b(?:wise|transferwise)\b"),("anz",r"\banz\b"),("westpac",r"\bwestpac\b"),("amex",r"\b(?:amex|american express)\b"),("asb",r"\basb\b"),("bnz",r"\bbnz\b"),("kiwibank",r"\bkiwibank\b"),("tsb",r"\btsb\b"),("hsbc",r"\bhsbc\b")):
        if re.search(pattern,name):
            return key
    return name.strip()


def mentions_provider(text, provider):
    if not provider or len(provider)<3:
        return False
    if provider=="wise":
        return bool(re.search(r"(?<![a-z])(?:wise|transferwise)\b",text,re.I))
    return bool(re.search(r"(?<![a-z0-9])"+re.escape(provider)+r"(?![a-z0-9])",text,re.I))


def transfer_reference(meta):
    generic={"transfer","payment","internetbanking","topup","ownaccount","banktransfer",
             "wise","transferwise","westpac","anz","amex","americanexpress","asb","bnz","kiwibank","notprovided","none"}
    result=set()
    for field in ("reference","particulars","code"):
        normalized=re.sub(r"[^a-z0-9]","",safe_text(meta.get(field)).lower())
        if len(normalized)>=5 and normalized not in generic:
            result.add(normalized)
    return result


def conversion_key(meta):
    converted=meta.get("conversion")
    if not isinstance(converted,dict) or converted.get("currency") not in CURRENCIES:
        return None
    try:
        amount=abs(money(converted.get("amount")))
        return (converted["currency"],amount) if amount else None
    except FeedError:
        return None


def reconcile_transfers(records):
    """Pair only evidence-backed, mutually unique transfers across own accounts."""
    def eligible(row):
        return (not any(row[k] for k in ("loan_ledger","broker","financing"))
                and row["loan_evidence"] not in ("loan_reference","linked_loan") and not row["ordinary"])
    def keys(row):
        key=(row["currency"],abs(row["amount"]))
        return {key,row["conversion"]} if row["conversion"] else {key}
    def compatible(a,b):
        if a["account"]==b["account"] or abs((datetime.fromisoformat(a["day"])-datetime.fromisoformat(b["day"])).days)>3:
            return False
        exact = a["currency"]==b["currency"] and a["amount"]==-b["amount"]
        converted = a["conversion"]==(b["currency"],abs(b["amount"])) or b["conversion"]==(a["currency"],abs(a["amount"]))
        if not (exact or converted):
            return False
        direct = b["account"] in a["targets"] or a["account"] in b["targets"]
        forward = a["provider"]!=b["provider"] and mentions_provider(a["hint"],b["provider"])
        backward = a["provider"]!=b["provider"] and mentions_provider(b["hint"],a["provider"])
        provider = forward or backward
        reference = bool(a["refs"] & b["refs"])
        both = a["transferish"] and b["transferish"]
        payment_kinds={"PAYMENT","TRANSFER","DIRECT DEBIT","DIRECT CREDIT","CREDIT","DEBIT","STANDING ORDER","CREDIT CARD"}
        payments=all(r["type"] in payment_kinds or r["transferish"] for r in (a,b))
        # Exact account identity is strongest. Otherwise require explicit transfer
        # evidence on both sides, shared payment reference, or the other linked bank
        # named in a transfer-like payment. Cross-currency requires upstream FX.
        return direct or (payments and (both or (reference and (a["transferish"] or b["transferish"])) or
                                        (provider and (a["transferish"] or b["transferish"] or (exact and forward and backward)))))
    positives={}
    for r in records:
        if r["amount"]>0 and eligible(r):
            for key in keys(r):
                positives.setdefault(key,[]).append(r)
    candidates, reverse = {}, {}
    for r in records:
        if r["amount"]>=0 or not eligible(r):
            continue
        matches={p["id"]:p for key in keys(r) for p in positives.get(key,[]) if compatible(r,p)}
        candidates[r["id"]]=matches
        for p_id in matches:
            reverse.setdefault(p_id,[]).append(r["id"])
    matched=[]
    for r in records:
        matches=candidates.get(r["id"],{})
        if len(matches)!=1:
            continue
        p=next(iter(matches.values()))
        if len(reverse[p["id"]])!=1:
            continue
        r["internal"]=r["transfer"]=True
        p["internal"]=p["transfer"]=True
        for leg in (r,p):
            if leg["loan_evidence"]:
                leg["loan_evidence"]="own_transfer"
            leg["mortgage"]=False
        matched.append((r,p))
    return matched


def merchant_key(value):
    """Normalize statement punctuation without guessing similar merchant names."""
    return "".join(c for c in unicodedata.normalize("NFKC",safe_text(value)).casefold() if c.isalnum())


def refund_merchant_key(value):
    # Some debit card charges have a trailing masked card-number annotation
    # that the same merchant's credit omits. Strip that annotation only.
    value=re.sub(r"\s+card\s+number\s*:\s*[0-9xX*\s-]+$","",safe_text(value),flags=re.I)
    return merchant_key(value)


def card_merchant_refunds(records, accounts):
    """Recognise a card credit from a previously charged merchant, even if
    the bank does not use the word refund or the FX amount differs."""
    charges = {}
    for row in records:
        if row["amount"] >= 0 or not is_credit_card(accounts[row["account"]]) or (
                row["transfer"] or row["internal"] or row["broker"] or row["mortgage"] or row["financing"]):
            continue
        for key in {merchant_key(row["description"]),merchant_key(row["merchant"])}-{""}:
            if len(key)>=5:
                charges.setdefault((row["account"],key),[]).append(row)
    refunds = {}
    for row in records:
        # Positive EFTPOS is a card-terminal credit, not a bank deposit.
        # This also covers debit-card refunds posted to ordinary bank accounts.
        # Never reinterpret explicitly identified salary, rent or own transfers.
        if (row["amount"]>0 and row["type"]=="EFTPOS" and
                not (row["transfer"] or row["internal"] or row["broker"] or row["financing"]
                     or row["loan_ledger"] or row.get("rent_rule") or row["targets"]
                     or CARD_PAYMENT.search(row["description"])) and
                cash_category(row)=="other_in"):
            refunds[row["id"]]=(row["category"],row["group"])
            continue
        if row["amount"] <= 0 or not is_credit_card(accounts[row["account"]]) or (
                row["transfer"] or row["internal"] or row["broker"] or row["financing"] or
                CARD_PAYMENT.search(row["description"])):
            continue
        candidates = [charge for key in {merchant_key(row["description"]),merchant_key(row["merchant"])}-{""}
                      for charge in charges.get((row["account"],key),[]) if charge["day"]<=row["day"]]
        if candidates:
            # The credit's own enriched category may differ; use a unique
            # original charge category whenever available.
            categories={(c["category"],c["group"]) for c in candidates if c["category"]!="未分类"}
            refunds[row["id"]]=next(iter(categories)) if len(categories)==1 else (row["category"],row["group"])
        elif CARD_CREDIT.search(row["description"]):
            refunds[row["id"]]=("信用卡返现及抵扣","")
        elif (row["type"]=="CREDIT CARD" and re.search(r"[a-z]{2,}",row["description"],re.I) and
              not re.search(r"\b(?:payment|deposit|transfer|repayment|online banking)\b",row["description"],re.I)):
            # Card merchant credits may refund purchases before the available
            # history. Don't invent a matching purchase or treat a card credit
            # as cash income; retain the original posted credit separately.
            refunds[row["id"]]=(row["category"] if row["category"]!="未分类" else "信用卡退款","")
    return refunds


def is_purchase_refund(row, merchant_refunds):
    return row["amount"] > 0 and not (
        row["transfer"] or row["internal"] or row["broker"] or row["financing"]
        or row["loan_ledger"] or CARD_PAYMENT.search(row["description"])
    ) and (row["id"] in merchant_refunds or bool(REFUND.search(row["description"])))


def reconcile_purchase_refunds(records, merchant_refunds):
    """Exclude refunds from consumption, applying a credit to a charge only
    when the merchant, account, currency and amount evidence is unambiguous.
    Never allocate an unrelated refund by amount alone.
    """
    def keys(row):
        return {k for value in (row["description"],row["merchant"])
                if (k:=refund_merchant_key(REFUND.sub("",value))) and len(k)>=5
                and k not in {"purchase","misc","credit","payment"}}
    charges={}
    for row in records:
        if row["amount"]>=0 or any(row[k] for k in ("transfer","internal","broker","mortgage","financing","loan_ledger")):
            continue
        if CARD_PAYMENT.search(row["description"]) or cash_category(row) not in {"spend","unknown_out"}:
            continue
        for key in keys(row):
            charges.setdefault((row["account"],row["currency"],key),[]).append(row)
    refunds={r["id"] for r in records if is_purchase_refund(r,merchant_refunds)}
    candidates,reverse={},{}
    for row in records:
        if row["id"] not in refunds or CARD_CREDIT.search(row["description"]):
            continue
        possible={charge["id"]:charge for key in keys(row)
                  for charge in charges.get((row["account"],row["currency"],key),[])
                  if charge["day"]<=row["day"]
                  and (datetime.fromisoformat(row["day"])-datetime.fromisoformat(charge["day"])).days<=90
                  and row["amount"]<=-charge["amount"]}
        # Exact amount outranks a larger charge for a potential partial refund.
        exact={k:v for k,v in possible.items() if -v["amount"]==row["amount"]}
        possible=exact or possible
        candidates[row["id"]]=possible
        for charge_id in possible:reverse.setdefault(charge_id,[]).append(row["id"])
    adjusted,category_offsets={},{}
    for row in records:
        possible=candidates.get(row["id"],{})
        if len(possible)==1:
            charge_id,charge=next(iter(possible.items()))
            if len(reverse[charge_id])!=1:continue
            adjusted[charge_id]=row["amount"]
        elif len(possible)>1:
            # A unique original transaction may be unknown, while the
            # *monthly category total* is still unambiguous. Preserve the
            # original charges and show the credit as a negative adjustment
            # rather than inventing which purchase was refunded. Do not
            # allocate across months or competing refunds/categories.
            labels={(charge["category"],charge["group"]) for charge in possible.values()}
            if (len(labels)==1 and all(len(reverse[charge_id])==1 for charge_id in possible)
                    and all(charge["day"][:7]==row["day"][:7] for charge in possible.values())):
                category,group=next(iter(labels))
                if not UNCLASSIFIED_CATEGORY.fullmatch(category.strip()):
                    category_offsets[row["id"]]=(category,group)
    return refunds,adjusted,category_offsets


IBKR_FLOW = re.compile(r"(?<![a-z])(?:ibkr|ib\s+llc|interactive\s+brokers?)\b",re.I)
PENSION_FLOW = re.compile(r"\b(?:kiwi\s*saver|australian\s*super|au super|superannuation)\b",re.I)
NON_CONTRIBUTION = re.compile(r"\b(?:fees?|interest|dividends?|rewards?|bonus|tax(?:es)?|employer|government|loan|mortgage|returns?)\b",re.I)


def goal_flow(row, kind):
    """Only identifiable external cash movements, never simulated payroll or market gains."""
    label = row["description"]+" "+row["merchant"]
    if row["type"] in {"FEE","TAX","INTEREST","ATM","LOAN"} or NON_CONTRIBUTION.search(label) or SALARY.search(label):
        return False
    if row["broker"]:
        return kind in {"invest","broker_out"} and bool(IBKR_FLOW.search(label)) and not re.search(r"\b(?:capital gains?|distributions?)\b",label,re.I)
    if kind not in {"spend","unknown_out","other_in","recurring_in"} or row["targets"] or row["card"]:
        return False
    evidence = label+" "+row["category"]
    direction = r"\b(?:contributions?|deposits?|top[ -]?ups?)\b" if row["amount"]<0 else r"\b(?:withdrawals?|payouts?)\b"
    return bool(PENSION_FLOW.search(evidence) and re.search(direction,evidence,re.I)
                and not re.search(r"\b(?:employer|salary|payroll|rollover|tax|dividends?|capital gains?)\b",evidence,re.I))


def normalized_expenses(accounts, transactions, year, mortgage_refs=(), rent_rules=()):
    ids = {a["_id"]: a for a in accounts if isinstance(a, dict) and isinstance(a.get("_id"), str)}
    if len(ids) != len(accounts):
        raise FeedError("Invalid or duplicate connected account")
    def identifiers(account):
        return {n for field in ("formatted_account","account_number") if (n := account_number(account.get(field)))}
    mortgage_refs = set(mortgage_refs)
    account_refs = {a["_id"]:identifiers(a) for a in accounts}
    providers = {a["_id"]:provider_key(a) for a in accounts}
    loan_accounts = {a["_id"] for a in accounts if is_loan_account(a)}
    # A verified connected transaction account overrides any previously
    # configured mortgage reference (for example a revolving facility).
    mortgage_refs = mortgage_refs.difference(*(account_refs[aid] for aid in ids if aid not in loan_accounts))
    loan_numbers = set(mortgage_refs).union(*(account_refs[aid] for aid in loan_accounts))
    # Keep a small year-boundary window so transfers crossing New Year match
    # before the report is sliced to its selected calendar year.
    records, seen = [], set()
    unsupported = set()
    for t in transactions:
        if not isinstance(t, dict) or not isinstance(t.get("_id"), str) or t.get("_account") not in ids:
            raise FeedError("Invalid or unrecognized transaction")
        if t["_id"] in seen:
            continue
        seen.add(t["_id"])
        account = ids[t["_account"]]
        currency = (account.get("balance") or {}).get("currency") or account.get("currency")
        if currency not in CURRENCIES:
            unsupported.add(t["_account"])
            continue
        day = as_date(t.get("date"))
        if not (datetime(year,1,1)-timedelta(days=3)).date().isoformat() <= day <= (datetime(year+1,1,1)+timedelta(days=2)).date().isoformat():
            continue
        a = money(t.get("amount"))
        name = safe_text((t.get("category") or {}).get("name"), "未分类")
        group = safe_text((((t.get("category") or {}).get("groups") or {}).get("personal_finance") or {}).get("name"))
        description = safe_text(t.get("description"), "未提供商户")
        merchant = safe_text((t.get("merchant") or {}).get("name"), description)
        kind = safe_text(t.get("type")).upper()
        meta = t.get("meta") or {}
        other = account_number(meta.get("other_account"))
        match_fields = (description, merchant, *(safe_text(meta.get(field)) for field in ("particulars","code","reference")))
        loan_ledger = is_loan_account(account)
        card = card_label(account)
        hint = " ".join((name, group, description, merchant))
        financing = bool(FINANCING.search(hint) or DRAW_LABEL.search(hint)) or (a>0 and kind=="LOAN" and not REFUND.search(description))
        targets={aid for aid,refs in account_refs.items() if aid!=t["_account"] and
                 (other in refs or any(reference_in_text(field,refs) for field in match_fields))}
        own_cash_target = bool(targets - loan_accounts) and other not in loan_numbers
        ref_match = a < 0 and not loan_ledger and not own_cash_target and (
            other in mortgage_refs or any(reference_in_text(field, mortgage_refs) for field in match_fields))
        loan_target = other in loan_numbers or any(reference_in_text(field,loan_numbers) for field in match_fields)
        explicit_loan = bool(LOAN.search(description))
        loan_signal = kind == "LOAN" or bool(LOAN.search(hint)) or loan_target
        # A derived Akahu category/type alone is not evidence of a payment to a
        # mortgage. An exact own cash-account destination wins over bank labels.
        # Unidentified loan-like transfers are unresolved until paired or verified.
        mortgage = a < 0 and not loan_ledger and not own_cash_target and (loan_target or explicit_loan)
        loan_evidence = ("loan_reference" if ref_match else "linked_loan" if loan_target else
                         "explicit_loan" if explicit_loan else "unverified") if mortgage else (
                         "own_transfer" if own_cash_target else "unverified" if loan_signal and a < 0 else "")
        internal = kind == "TRANSFER" or bool(targets) or name.lower() in {"internal transfer", "internal transfers", "inter-account transfer", "inter-account transfers"}
        # A verified mortgage repayment is an observable cash outflow on the
        # cash-account side. The receiving loan ledger side is excluded.
        if mortgage:
            internal = False
        broker = bool(BROKER.search(description + " " + merchant)) and not own_cash_target and not mortgage
        if broker:
            internal = False
        # Cash withdrawals/advances move principal to cash, rather than
        # prove a purchase. Keep fees/interest as real expenses and let
        # the reconciliation layer match an observable receiving account.
        cash_access = kind=="ATM" or bool(CASH_ADVANCE.search(description) and not ADVANCE_COST.search(description))
        # Wise balance funding is a transfer, not external income. Akahu may
        # supply the generic positive CREDIT "Topped up account" without bank,
        # transfer category or receiving reference; exclude it even if the
        # corresponding funding debit has not synced yet. Scope to the
        # provider's explicit funding label, never arbitrary incoming credits.
        wise_topup = a > 0 and providers[t["_account"]] == "wise" and bool(WISE_CREDIT_TOPUP.fullmatch(description.strip()))
        # Westpac's generic internet bill-payment label describes the
        # banking channel, not a broadband purchase. Treat the generic
        # outgoing payment as an unresolved bank transfer; known broker,
        # mortgage and financing classifications still take precedence.
        # An explicitly identified household bill remains a real expense.
        property_rate = bool(PROPERTY_RATES_CATEGORY.fullmatch(name.strip()) or
                             PROPERTY_RATES_LABEL.search(" ".join((description, merchant))))
        # A positive match is restricted to an actual outgoing PAYMENT, not
        # TRANSFER, and cannot override an own-account route, mortgage, broker,
        # financing or cash principal. A generic channel label remains excluded.
        external_bill = a<0 and not (internal or targets or mortgage or loan_signal or loan_ledger
                                     or financing or broker or cash_access or property_rate)
        # A full business name can correct an enriched purchase category.
        # Never infer a payee from free-form references or a channel alone.
        plumbing_fields = (WBC_BILL_PAYMENT.split(description,1)[0],
                           merchant if merchant!=description else "", meta.get("particulars"))
        structured_plumber = meta.get("plumbing_payee") is True or plumbing_payee(t)
        known_merchant = any(known_plumber(value) for value in plumbing_fields)
        plumbing_context = " ".join((name,group,*match_fields))
        plumbing_bill = (external_bill and (kind in PURCHASE_TYPES or kind=="DIRECT DEBIT")
                         and (structured_plumber or any(named_plumber(value) for value in plumbing_fields))
                         and (known_merchant or structured_plumber or not PLUMBING_CONTEXT.search(plumbing_context))
                         and not any(pattern.search(plumbing_context) for pattern in (
                             TRADE_BILL_AMBIGUOUS, PLUMBING_AMBIGUOUS, TRANSFER_HINT, CARD_PAYMENT,
                             BROKER, REFUND, TAX, RENT, RENT_BOND, SALARY)))
        trade_bill=(external_bill and kind=="PAYMENT" and providers[t["_account"]]=="westpac"
                    and named_trade_bill(description))
        if trade_bill and UNCLASSIFIED_CATEGORY.fullmatch(name.strip()):
            name="房屋维修"
        wbc_payment = (a < 0 and providers[t["_account"]] == "westpac" and
                       not (property_rate or trade_bill or plumbing_bill) and
                       bool(WBC_BILL_PAYMENT.search(description)) and
                       not re.search(r"\b(?:skinny|broadband|watercare|powershop|electricity|insurance|ird|tax payment)\b",
                                     WBC_BILL_PAYMENT.sub("", description), re.I))
        transfer = (internal or wbc_payment or bool(TRANSFER.fullmatch(name)) or (loan_signal and a < 0) or cash_access or wise_topup) and not mortgage and not broker
        if a<0 and not loan_ledger and name=="未分类" and (kind=="INTEREST" or
                (CASH_ADVANCE.search(description) and ADVANCE_COST.search(description))):
            name="银行费用及利息"
        transferish = transfer or bool(TRANSFER_HINT.search(hint)) or bool(CARD_PAYMENT.search(description))
        ordinary = bool(SALARY.search(hint) or RENT.search(hint) or RENT_BOND.search(hint) or REFUND.search(description)) or kind in {"INTEREST","FEE","TAX","ATM"}
        # An unmatched payment explicitly naming another linked institution is
        # a transfer candidate, not consumption; keep it visible as unresolved.
        provider_transfer=any(mentions_provider(hint,p) for aid,p in providers.items()
                              if aid!=t["_account"] and p!=providers[t["_account"]])
        if provider_transfer and not ordinary and not mortgage and not broker and (transferish or kind in {"PAYMENT","DIRECT CREDIT","DIRECT DEBIT","CREDIT","DEBIT","STANDING ORDER"}):
            transfer=True
        # Explicit property rates may arrive as Tax or as an enriched merchant
        # with generic bank text; keep the original statement label and only
        # normalize the report category. Matched/known transfers still win.
        if a < 0 and property_rate and not (loan_ledger or financing or mortgage or transfer or broker):
            name = "Rates"
        # Confirmed external invoices take precedence over purchase labels.
        purchase_evidence = (description, merchant, safe_text(meta.get("particulars")))
        if plumbing_bill and not (transferish or transfer or ordinary):
            name = "房屋维修"
        elif (a < 0 and kind in PURCHASE_TYPES
                and not (loan_ledger or financing or mortgage or transfer or broker or ordinary or property_rate or cash_access)
                and not CARD_PAYMENT.search(description)
                and (GROCERY_CATEGORY.fullmatch(name.strip()) or (
                    not any(GROCERY_AMBIGUOUS.search(value) for value in purchase_evidence)
                    and any(GROCERY_MERCHANT.search(value) for value in purchase_evidence)))):
            name = "Groceries"
        elif (a < 0 and kind in PURCHASE_TYPES
                and not (loan_ledger or financing or mortgage or transfer or broker or ordinary or property_rate or cash_access or transferish)
                and (known_category := known_purchase_category(name, purchase_evidence)) is not None):
            name = known_category
        elif (a < 0 and not (loan_ledger or financing or mortgage or transfer or broker or ordinary)
                and UNCLASSIFIED_CATEGORY.fullmatch(name.strip())
                and not any(DINING_AMBIGUOUS.search(value) for value in (description, merchant))
                and any(DINING_MERCHANT.search(value) for value in (description, merchant))):
            name = "Dining"
        records.append(dict(id=t["_id"], migrated=t.get("_migrated"), account=t["_account"], day=day,
                            amount=a, currency=currency, category=name, group=group,
                            merchant=merchant, description=description, type=kind, transfer=transfer, internal=internal, broker=broker, mortgage=mortgage, financing=financing, loan_ledger=loan_ledger, ref_match=ref_match, targets=targets, provider=providers[t["_account"]], hint=hint, refs=transfer_reference(meta), conversion=conversion_key(meta), transferish=transferish, ordinary=ordinary, card=card, loan_evidence=loan_evidence, wbc_payment=wbc_payment))
    # Dedup migration irrespective of source order, while retaining the new record.
    migrated = {r["migrated"] for r in records if isinstance(r["migrated"], str)}
    records = [r for r in records if r["id"] not in migrated]
    # The same bank account connected twice must not double every flow:
    # accounts sharing an account number keep one copy of identical rows.
    owner = {}
    for aid, refs in account_refs.items():
        for ref in refs:
            owner.setdefault(ref, aid)
    canonical = {aid: min((owner[ref] for ref in refs), default=aid) for aid, refs in account_refs.items()}
    duplicate_rows = {}
    for r in records:
        key = (canonical[r["account"]], r["day"], r["amount"], r["currency"], r["description"], r["type"])
        duplicate_rows.setdefault(key, {}).setdefault(r["account"], []).append(r)
    # Same-account repeated payments are legitimate. Across two connections to
    # the same account, keep the largest observed multiplicity, independently
    # of API order or which connection currently has the most complete feed.
    records = [r for copies in duplicate_rows.values()
               for r in max(copies.values(), key=len)]
    # An explicitly reversed same-day payment was never a completed cash
    # expense. Match a unique opposite posting on the identical account,
    # currency and original statement text, not a similarly-sized purchase.
    for credit in records:
        if credit["amount"]<=0 or not re.search(r"\breversal\b",credit["description"],re.I):
            continue
        key=merchant_key(credit["description"])
        candidates=[debit for debit in records if debit["account"]==credit["account"] and
                    debit["day"]==credit["day"] and debit["currency"]==credit["currency"] and
                    debit["amount"]==-credit["amount"] and len(merchant_key(debit["description"]))>=5 and
                    merchant_key(debit["description"]) in key]
        if len(candidates)==1:
            debit=candidates[0]
            # Never promote a cancellation into a loan payment or import a
            # second ambiguous credit when the source is already cancelled.
            if not (debit["mortgage"] or debit["financing"] or debit["loan_ledger"] or debit["internal"]):
                for row in (credit,debit):
                    row["internal"]=True
                    row["transfer"]=True

    # A bank may label a transfer "loan drawdown" even in the opposite direction.
    # Only a unique linked installment-ledger CREDIT labelled contribution or
    # repayment proves that this cash debit really paid principal.
    for debit in records:
        if not (debit["mortgage"] and debit["financing"] and debit["amount"]<0 and
                DRAW_LABEL.search(debit["description"])):
            continue
        credits=[credit for credit in records if credit["loan_ledger"] and credit["amount"]==-debit["amount"]
                 and credit["currency"]==debit["currency"] and credit["day"]==debit["day"]
                 and credit["account"] in debit["targets"] and debit["account"] in credit["targets"]
                 and CONTRIBUTION.search(credit["description"])]
        if len(credits)==1:
            debit["financing"]=False

    def close_days(a,b):
        return abs((datetime.fromisoformat(a["day"])-datetime.fromisoformat(b["day"])).days)<=3

    # Refinance settlements may be net of legal fees, rather than exactly
    # equal. Require explicit settlement text, a unique mortgage payout on
    # the same account and highly similar values. Do not match normal savings
    # transfers, salaries or arbitrary credits to a genuine principal payment.
    def comparable(a,b):
        amounts=sorted((abs(a["amount"]),abs(b["amount"])))
        return amounts[1]>0 and amounts[0]>=amounts[1]*Decimal("0.90")

    draws = [r for r in records if r["amount"] > 0 and not r["loan_ledger"] and not r["broker"]
             and (r["financing"] or (SETTLEMENT_PROCEEDS.search(r["description"]) and not r["targets"]) or
                  (r["amount"] >= 5000 and not r["ordinary"] and not (r["internal"] or r["transfer"] or r["targets"])))]
    payouts = [r for r in records if r["mortgage"] and r["amount"] < 0]
    pairs, draw_options = {}, {}
    def same_draw(p,d):
        return p["account"] == d["account"] and p["currency"] == d["currency"] and close_days(p,d) and (
            p["amount"] == -d["amount"] or (SETTLEMENT_PROCEEDS.search(d["description"]) and comparable(p,d)))
    for d in draws:
        options = [p for p in payouts if same_draw(p,d)]
        draw_options[d["id"]] = options
        if len(options)==1:
            pairs.setdefault(options[0]["id"],[]).append(d["id"])
    for p in payouts:
        if len(pairs.get(p["id"],[]))==1:
            p["financing"] = True
            draw = next(r for r in draws if r["id"] == pairs[p["id"]][0])
            draw["financing"] = True

    # Solicitor's net distribution from an explicit outgoing loan drawdown is
    # financing principal, not income. Again require an unambiguous pairing.
    funding=[r for r in records if not r["loan_ledger"] and r["amount"]<0 and r["financing"]
             and DRAW_LABEL.search(r["description"]) and not r["mortgage"]]
    distributions=[r for r in records if not r["loan_ledger"] and r["amount"]>0 and
                   SOLICITOR_BALANCE.search(r["description"]) and not r["targets"]]
    def distribution_match(f,d):
        return f["account"]==d["account"] and f["currency"]==d["currency"] and close_days(f,d) and comparable(f,d)
    for d in distributions:
        options=[f for f in funding if distribution_match(f,d)]
        if len(options)==1 and sum(distribution_match(options[0],other) for other in distributions)==1:
            d["financing"]=True

    # Protect verified external payers from heuristic transfer pairing,
    # while respecting explicit own-account routes and financing exclusions.
    for r in records:
        r["rent_rule"]=rent_rule(r,rent_rules)
        if r["rent_rule"]:
            # Exact verified external payer + no linked-account target takes
            # priority over a bank's generic TRANSFER type/category.
            r["ordinary"]=r["rent_rule"][5]!="transfer_in"
            r["internal"]=False
            r["transfer"]=not r["ordinary"]
    matched_internal = reconcile_transfers(records)
    merchant_refunds = card_merchant_refunds(records, ids)
    positives = {}
    for r in records:
        if r["amount"] > 0 and r["id"] not in merchant_refunds and not (r["broker"] or r["financing"] or r["loan_ledger"]) and (r["transfer"] or CARD_PAYMENT.search(r["description"]) or r["type"] == "CREDIT CARD"):
            positives.setdefault((r["amount"], r["currency"]), []).append(r)
    matched = set()
    for r in records:
        if r["amount"] >= 0 or r["transfer"] or r["broker"] or r["mortgage"] or r["financing"] or r["loan_ledger"]:
            continue
        candidates = [p for p in positives.get((-r["amount"], r["currency"]), [])
                      if p["account"] != r["account"] and p["id"] not in matched and not p["internal"] and
                      abs((datetime.fromisoformat(p["day"]) - datetime.fromisoformat(r["day"])).days) <= 3]
        # Card numbers on bank statements can be masked, so the source
        # debit has no exact account-number match. A same-issuer explicitly
        # labelled card repayment of the exact amount is strong paired evidence.
        masked_card_transfer=bool(re.search(r"\bTO\s+[*xX•]{4,}\d{4}\b.*\bTRANSFER\b",r["description"],re.I))
        def card_payment_evidence(p):
            return (r["type"]=="CREDIT CARD" or CARD_PAYMENT.search(r["description"]) or
                    (masked_card_transfer and is_credit_card(ids[p["account"]]) and
                     p["provider"]==r["provider"] and CARD_PAYMENT.search(p["description"])))
        candidates=[p for p in candidates if card_payment_evidence(p)]
        if len(candidates)==1:
            # An equally plausible second paying debit is not safe to pair.
            positive=candidates[0]
            rivals=[debit for debit in records if debit["id"]!=r["id"] and debit["amount"]<0 and
                    debit["account"]!=positive["account"] and debit["currency"]==positive["currency"] and
                    debit["amount"]==-positive["amount"] and close_days(debit,positive) and
                    not (debit["transfer"] or debit["broker"] or debit["mortgage"] or debit["financing"] or debit["loan_ledger"]) and
                    (debit["type"]=="CREDIT CARD" or CARD_PAYMENT.search(debit["description"]) or
                     (bool(re.search(r"\bTO\s+[*xX•]{4,}\d{4}\b.*\bTRANSFER\b",debit["description"],re.I)) and
                      is_credit_card(ids[positive["account"]]) and debit["provider"]==positive["provider"] and CARD_PAYMENT.search(positive["description"])))]
            if not rivals:
                r["transfer"] = True
                r["internal"] = True
                positive["transfer"]=True
                positive["internal"]=True
                matched.add(positive["id"])
    refund_ids,refund_offsets,refund_categories=reconcile_purchase_refunds(records,merchant_refunds)
    matched_internal = [(a,b) for a,b in matched_internal if int(a["day"][:4])==year or int(b["day"][:4])==year]
    records = [r for r in records if int(r["day"][:4])==year]
    expenses, income, excluded, excluded_financing = [], [], 0, 0
    bond_candidates={}
    for r in records:
        rule=r["rent_rule"]
        if rule and rule[4] and (r["day"],r["amount"])==rule[4][:2] and not (r["internal"] or r["transfer"] or r["id"] in matched):
            bond_candidates[rule]=bond_candidates.get(rule,0)+1
    # Recurring unidentified external credits deserve their own review bucket:
    # never silently label them rental income just because amounts repeat.
    recurring={}
    for r in records:
        if r["amount"]>0 and not (r["internal"] or r["transfer"] or r["card"] or r["loan_ledger"] or r["financing"] or r["broker"] or r["rent_rule"] or r["targets"] or r["id"] in matched or r["id"] in merchant_refunds or REFUND.search(r["description"])) and cash_category(r)=="other_in":
            key=(r["provider"],r["currency"],unicodedata.normalize("NFKC",r["description"]).strip().casefold())
            recurring.setdefault(key,[]).append(r)
    recurring_ids=set()
    for rows in recurring.values():
        days=sorted({datetime.fromisoformat(r["day"]) for r in rows})
        gaps=[(b-a).days for a,b in zip(days,days[1:])]
        if len(days)>=3 and any(sum(lo<=gap<=hi for gap in gaps)>=2 for lo,hi in ((5,9),(12,16),(25,35))):
            recurring_ids.update(r["id"] for r in rows)
    cash = {}
    investments = {}
    ibkr = {}
    for r in records:
        # Detail rows keep the original statement text; we only add a
        # category. Internal transfers and refinance principal stay visible
        # under their own category but never enter income/expense totals.
        label = original_text(r["description"])
        # Private trace fields contain only an enumerated institution and
        # classification evidence, never an account or transaction identifier.
        trace = {"sourceBank": r["provider"]} if r["provider"] in {
            "westpac","anz","wise","amex","asb","bnz","kiwibank","tsb","hsbc"} else {}
        if r["loan_evidence"]:
            trace["loanEvidence"] = r["loan_evidence"]
        if r["financing"] or r["loan_ledger"]:
            excluded_financing += 1
            if not r["loan_ledger"]:
                expenses.append({"date": r["day"], "category": "再融资（已剔除）", "group": r["group"],
                                 "merchant": label, "amount": float(-r["amount"]),
                                 "currency": r["currency"], "refund": False})
            continue
        if r["internal"] or r["id"] in matched:
            if r["amount"] < 0:
                excluded += 1
                expenses.append({"date": r["day"], "category": "内部转账（已剔除）", "group": r["group"],
                                 "merchant": label, "amount": float(-r["amount"]),
                                  "currency": r["currency"], "refund": False, **trace})
            continue
        if r["id"] in refund_categories:
            category,group=refund_categories[r["id"]]
            expenses.append({"date":r["day"],"category":category,"group":group,
                             "merchant":label,"amount":float(-r["amount"]),"currency":r["currency"],
                             "refund":True,"card":r["card"],**trace})
            key=(r["day"],r["currency"],"spend")
            cash[key]=cash.get(key,Decimal(0))+r["amount"]
            continue
        if r["id"] in refund_ids:
            refund_label="信用卡返现及抵扣" if CARD_CREDIT.search(r["description"]) else "退款"
            expenses.append({"date":r["day"],"category":refund_label+"（已剔除）","group":r["group"],
                             "merchant":label,"amount":float(-r["amount"]),"currency":r["currency"],
                             "refund":True,"card":r["card"],**trace})
            continue
        if r["id"] in refund_offsets:
            remainder=r["amount"]+refund_offsets[r["id"]]
            if not remainder:
                expenses.append({"date":r["day"],"category":"已退款支出（已剔除）","group":r["group"],
                                 "merchant":label,"amount":float(-r["amount"]),"currency":r["currency"],
                                 "refund":False,"card":r["card"],**trace})
                continue
            r={**r,"amount":remainder}
        refund=False
        # Aggregate by date/currency/category only. No account identifiers,
        # descriptions, payees or individual income details in the pie feed.
        if r["amount"]:
            category = cash_category(r, refund)
            if category=="other_in" and r["id"] in recurring_ids: category="recurring_in"
            parts=[(category,r["amount"])]
            rule=r["rent_rule"]
            if rule and r["amount"]>0 and not refund and category in ("rent","other_in","bond_in"):
                bond=rule[4]
                if rule[5]=="salary":
                    parts=[("salary",r["amount"])]
                elif bond and (r["day"],r["amount"])==bond[:2]:
                    # Ambiguous duplicate matching must not invent rent/bond splits.
                    if bond_candidates.get(rule)==1:
                        parts=[("rent",r["amount"]-bond[2]),("bond_in",bond[2])]
                else:
                    parts=[("rent",r["amount"])]
            for kind,amount in parts:
                if not amount: continue
                key=(r["day"],r["currency"],kind)
                cash[key]=cash.get(key,Decimal(0))+amount
                # Use the same deduplicated, refund-adjusted rows as cash flow.
                # Investment direction is the inverse of linked bank cash.
                if goal_flow(r,kind):
                    bucket=(r["day"],r["currency"])
                    investments[bucket]=investments.get(bucket,Decimal(0))-amount
                    # goal_flow has already required an explicit IBKR label
                    # for broker rows. Retain the combined feed for old apps.
                    if r["broker"]:
                        ibkr[bucket]=ibkr.get(bucket,Decimal(0))-amount
                if amount>0 and kind in {"salary","rent","other_in","broker_out","bond_in","recurring_in"} and not refund:
                    income.append({"date":r["day"],"category":kind,"merchant":label,
                                   "amount":float(amount),"currency":r["currency"],**({"sourceBank":trace["sourceBank"]} if "sourceBank" in trace else {})})
        if r["broker"]:
            expenses.append({"date": r["day"], "category": "投资", "group": r["group"],
                             "merchant": label, "amount": float(-r["amount"]),
                             "currency": r["currency"], "refund": False})
            continue
        if r["transfer"]:
            if r["amount"] < 0:
                excluded += 1
                expenses.append({"date": r["day"], "category": "银行转账（已剔除）" if r["wbc_payment"] else "内部转账（已剔除）", "group": r["group"],
                                 "merchant": label, "amount": float(-r["amount"]),
                                  "currency": r["currency"], "refund": False, **trace})
            continue
        if r["amount"] >= 0 and not refund:
            continue
        expenses.append({"date": r["day"], "category": "房贷及贷款还款" if r["mortgage"] else r["category"], "group": r["group"],
                         "merchant": label, "amount": float(-r["amount"]),
                         "currency": r["currency"], "refund": refund, "card": r["card"], **trace})
    cash_flows = [{"date": day, "currency": currency, "category": category, "amount": float(value)}
                  for (day, currency, category), value in sorted(cash.items()) if value]
    expenses.sort(key=lambda row: (row["date"], row["merchant"], row["amount"]), reverse=True)
    transaction_accounts = [a for a in accounts if "TRANSACTIONS" in (a.get("attributes") or [])]
    card_accounts = {"amex":0,"platinum":0,"unclassifiedWestpac":0}
    for a in transaction_accounts:
        label=card_label(a)
        if label:
            card_accounts[label]+=1
        elif provider_key(a)=="westpac" and is_credit_card(a):
            card_accounts["unclassifiedWestpac"]+=1
    refreshed = [(a.get("refreshed") or {}).get("transactions") for a in transaction_accounts]
    stamps = sorted(s for s in refreshed if isinstance(s, str) and s)
    first = min((r["day"] for r in records), default=None)
    return { "items": expenses, "incomeItems": sorted(income,key=lambda row:(row["date"],row["merchant"]),reverse=True), "cashFlows": cash_flows, "accounts": len(accounts), "transactionAccounts": len(transaction_accounts),
            "investmentFlows": [{"date":day,"currency":currency,"amount":float(amount)}
                                for (day,currency),amount in sorted(investments.items())],
            "ibkrFlows": [{"date":day,"currency":currency,"amount":float(amount)}
                          for (day,currency),amount in sorted(ibkr.items())],
            "cardAccounts": card_accounts,
            "unsupportedAccounts": len(unsupported), "inactiveAccounts": sum(a.get("status") == "INACTIVE" for a in accounts),
            "unreadyAccounts": len(refreshed) - len(stamps), "oldestRefresh": stamps[0] if stamps else None,
            "firstDate": first, "excludedTransfers": excluded, "excludedFinancing": excluded_financing,
            "matchedMortgageReferences": sum(r["ref_match"] for r in records),
            "excludedLoanDrawdowns": sum(r["financing"] and r["amount"]>0 and not r["loan_ledger"] for r in records),
            "matchedInternalPairs": len(matched_internal),
            "matchedWisePairs": sum("wise" in (a["provider"],b["provider"]) for a,b in matched_internal)}


def project_account(a):
    """Keep only fields the reconciler reads; never persist balances or tokens."""
    return {**{k: a[k] for k in ("_id","name","type","attributes","status","formatted_account","account_number","currency") if k in a},
            "balance": {"currency": (a.get("balance") or {}).get("currency")},
            "connection": {"name": (a.get("connection") or {}).get("name")},
            "meta": {"loan_details": bool((a.get("meta") or {}).get("loan_details"))},
            "refreshed": {"transactions": (a.get("refreshed") or {}).get("transactions")}}


def project_transaction(t):
    category = t.get("category") or {}
    meta = t.get("meta") or {}
    converted = meta.get("conversion")
    if not isinstance(converted, dict):
        converted = {}
    return {**{k: t[k] for k in ("_id","_account","_migrated","date","amount","description","type") if k in t},
            "category": {"name": category.get("name"), "groups": {"personal_finance": {
                "name": ((category.get("groups") or {}).get("personal_finance") or {}).get("name")}}},
            "merchant": {"name": (t.get("merchant") or {}).get("name")},
            "meta": {**{k: meta[k] for k in ("other_account","particulars","code","reference") if k in meta},
                     **({"plumbing_payee": True} if plumbing_payee(t) else {}),
                     "conversion": {k: converted[k] for k in ("currency","amount") if k in converted}}}


def account_signature(accounts):
    stable = [{**{k:v for k,v in a.items() if k != "refreshed"},
               "attributes": sorted(a.get("attributes") or [])} for a in accounts]
    return hashlib.sha256(json.dumps(sorted(stable,key=lambda a:a["_id"]),sort_keys=True).encode()).hexdigest()


def loan_review_payload(accounts, transactions, year, month, mortgage_refs=(), amex_only=False, all_rows=False):
    """Owner-only, narrow trace to audit repayment completeness without IDs."""
    by_id = {a["_id"]:a for a in accounts}
    aliases = {aid:f"A{i+1:02d}" for i,aid in enumerate(sorted(by_id))}
    refs = {aid:{n for field in ("formatted_account","account_number") if (n:=account_number(a.get(field)))}
            for aid,a in by_id.items()}
    loans = {aid for aid,a in by_id.items() if is_loan_account(a)}
    known_banks = {"westpac","anz","wise","amex","asb","bnz","kiwibank","tsb","hsbc"}
    def bank(a):
        key=provider_key(a)
        return key if key in known_banks else "other"
    counts = {aid:0 for aid in by_id}
    # Review aliases remain scoped to this response; no private identifier is
    # included, including matched migration or shared payment references.
    tx_aliases = {rid:f"R{i+1:05d}" for i,rid in enumerate(sorted({t["_id"] for t in transactions if isinstance(t.get("_id"),str)}))}
    ref_aliases={}
    result=[]
    for t in transactions:
        aid=t.get("_account")
        if aid not in by_id:
            raise FeedError("Unrecognized review account")
        day=as_date(t.get("date"))
        if day[:7]!=f"{year}-{month:02d}":
            continue
        counts[aid]+=1
        description=safe_text(t.get("description"))
        name=safe_text((t.get("merchant") or {}).get("name"))
        category=safe_text((t.get("category") or {}).get("name"))
        kind=safe_text(t.get("type")).upper()
        meta=t.get("meta") or {}
        other=account_number(meta.get("other_account"))
        fields=(description,name,*(safe_text(meta.get(k)) for k in ("particulars","code","reference")))
        targets={target for target,numbers in refs.items() if target!=aid and
                 (other in numbers or any(reference_in_text(field,numbers) for field in fields))}
        hint=" ".join((description,name,category))
        loan_hint=bool(LOAN.search(hint) or FINANCING.search(hint) or kind=="LOAN" or targets&loans or
                       other in mortgage_refs or any(reference_in_text(field,mortgage_refs) for field in fields))
        # Include explicitly routed transfers in the implicated banks; their
        # counterpart may be a loan drawdown or transfer to another own account.
        relevant=aid in loans or loan_hint or (bank(by_id[aid]) in ("westpac","anz") and
                  (kind=="TRANSFER" or bool(targets) or TRANSFER_HINT.search(hint)))
        if amex_only:
            relevant=card_label(by_id[aid])=="amex"
        if relevant or all_rows:
            row={"date":day,"account":aliases[aid],"bank":bank(by_id[aid]),
                 "loan":aid in loans,"targets":sorted(aliases[t] for t in targets),
                 "kind":kind,"description":original_text(description),
                 "category":original_text(category),"amount":float(money(t.get("amount"))),
                 "currency":(by_id[aid].get("balance") or {}).get("currency") or by_id[aid].get("currency")}
            if all_rows:
                conversion=conversion_key(meta)
                row.update(record=tx_aliases.get(t.get("_id")),migrated=tx_aliases.get(t.get("_migrated")),
                           card=card_label(by_id[aid]),merchant=original_text(name),
                           group=original_text(safe_text((((t.get("category") or {}).get("groups") or {}).get("personal_finance") or {}).get("name"))),
                           references=sorted(ref_aliases.setdefault(k,f"P{len(ref_aliases)+1:05d}") for k in sorted(transfer_reference(meta))),
                           conversion={"currency":conversion[0],"amount":float(conversion[1])} if conversion else None)
            result.append(row)
    return {"year":year,"month":month,
            "accounts":[{"account":aliases[aid],"bank":bank(a),"name":original_text(safe_text(a.get("name"))),
                         "type":safe_text(a.get("type")),"loan":aid in loans,
                         "transactionAccess":"TRANSACTIONS" in (a.get("attributes") or []),
                         "records":counts[aid]} for aid,a in sorted(by_id.items()) if (all_rows or (card_label(a)=="amex" if amex_only else aid in loans or bank(a) in ("westpac","anz")))],
            "rows":sorted(result,key=lambda r:(r["date"],r["account"],r["amount"]))}


def account_finance_snapshot(accounts):
    """Private, on-request balances and loan metadata, never persisted.

    Current negative balances are liabilities according to Akahu's model.
    Missing optional fields are null, not guessed zero.
    """
    aliases={a["_id"]:f"A{i+1:02d}" for i,a in enumerate(sorted(accounts,key=lambda a:a["_id"]))}
    if len(aliases)!=len(accounts):
        raise FeedError("Duplicate or invalid accounts")
    canonical={}
    rows=[]
    def numeric(value):
        return float(money(value)) if value is not None else None
    for a in sorted(accounts,key=lambda a:a["_id"]):
        balance=a.get("balance") or {}
        refreshed=a.get("refreshed") or {}
        loan=(a.get("meta") or {}).get("loan_details") or {}
        if not isinstance(loan,dict):
            loan={}
        interest=loan.get("interest") or {}
        repay=loan.get("repayment") or {}
        if not isinstance(interest,dict): interest={}
        if not isinstance(repay,dict): repay={}
        ids={n for field in ("formatted_account","account_number") if (n:=account_number(a.get(field)))}
        alias=aliases[a["_id"]]
        duplicate=next((canonical[(n,balance.get("currency"))] for n in sorted(ids) if (n,balance.get("currency")) in canonical),None)
        for n in ids:
            canonical.setdefault((n,balance.get("currency")),alias)
        rows.append({"account":alias,"duplicateOf":duplicate,"institution":original_text(safe_text((a.get("connection") or {}).get("name"))),
                     "product":original_text(safe_text(a.get("name"))),"type":safe_text(a.get("type")),
                     "status":safe_text(a.get("status")),"currency":safe_text(balance.get("currency")) or None,
                     "current":numeric(balance.get("current")),"available":numeric(balance.get("available")),
                     "limit":numeric(balance.get("limit")),"balanceRefreshed":safe_text(refreshed.get("balance")) or None,
                     "loan":{"purpose":safe_text(loan.get("purpose")) or None,"type":safe_text(loan.get("type")) or None,
                             "interestRate":numeric(interest.get("rate")),"interestType":safe_text(interest.get("type")) or None,
                             "interestExpires":safe_text(interest.get("expires_at")) or None,"maturesAt":safe_text(loan.get("matures_at")) or None,
                             "frequency":safe_text(repay.get("frequency")) or None,"nextRepayment":numeric(repay.get("next_amount")),
                             "repaymentDate":safe_text(repay.get("next_date")) or None} if loan else None})
    return {"fetchedAt":datetime.now(NZ).isoformat(timespec="seconds"),"accounts":rows}


class History:
    """Private service-owned SQLite snapshots, outside the served site.

    An exclusive calendar cutoff records which padded dates have been fully
    collected. Snapshots publish atomically only after successful reconciliation.
    """
    def __init__(self, path, scope):
        self.path, self.scope = Path(path), scope
        self.reset = False
        with closing(self.connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS history (year INTEGER PRIMARY KEY, scope TEXT NOT NULL, signature TEXT NOT NULL, snapshot TEXT NOT NULL)")

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.execute("PRAGMA secure_delete=ON")
        return db

    def read(self, year):
        with closing(self.connect()) as db, db:
            row = db.execute("SELECT signature,snapshot FROM history WHERE year=? AND scope=?", (year,self.scope)).fetchone()
        if not row:
            return None
        snapshot = json.loads(row[1])
        return {**snapshot, "signature": row[0]}

    def save(self, year, signature, snapshot):
        self.reset = False
        with closing(self.connect()) as db, db:
            # A changed account set makes all earlier reconciliations suspect.
            changed = db.execute("SELECT 1 FROM history WHERE scope<>? OR signature<>? LIMIT 1", (self.scope,signature)).fetchone()
            if changed:
                db.execute("DELETE FROM history")
                self.reset = True
            db.execute("INSERT OR REPLACE INTO history VALUES (?,?,?,?)",
                       (year,self.scope,signature,json.dumps(snapshot,separators=(",",":"),allow_nan=False)))


class Akahu:
    def __init__(self, app, user, opener=None, mortgage_refs=(), history_path=None, now=lambda: datetime.now(NZ), rent_rules=()):
        if not app or not user:
            raise FeedError("Akahu not configured")
        self.headers = {"X-Akahu-Id": app, "Authorization": "Bearer " + user, "Accept": "application/json"}
        self.opener = opener or build_opener(NoRedirect())
        self.mortgage_refs = mortgage_refs
        self.rent_rules = rent_rules
        self.now = now
        self.history = History(history_path, hashlib.sha256(json.dumps([app,user,sorted(mortgage_refs)]).encode()).hexdigest()) if history_path else None

    def get(self, name, query=None):
        try:
            request = Request(BASE + name + ("?" + urlencode(query) if query else ""), headers=self.headers)
            with self.opener.open(request, timeout=15) as response:
                raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise FeedError("Upstream page too large","upstream_size")
            data = json.loads(raw)
            if not isinstance(data, dict) or data.get("success") is not True:
                raise FeedError("Invalid Akahu response","upstream_shape")
            return data
        except HTTPError as exc:
            raise FeedError("Akahu authentication or permissions" if exc.code in (401, 403) else "Akahu unavailable",
                            "upstream_auth" if exc.code in (401,403) else "upstream_http") from None
        except TimeoutError:
            raise FeedError("Akahu unavailable","upstream_timeout") from None
        except URLError as exc:
            raise FeedError("Akahu unavailable","upstream_timeout" if isinstance(exc.reason,TimeoutError) else "upstream_io") from None
        except OSError:
            raise FeedError("Akahu unavailable","upstream_io") from None
        except ValueError:
            raise FeedError("Akahu unavailable","upstream_parse") from None

    def get_accounts(self):
        accounts = self.get("accounts").get("items")
        if not isinstance(accounts, list):
            raise FeedError("Invalid Akahu accounts")
        return accounts

    def get_transactions(self, query):
        transactions, cursors = [], set()
        for _ in range(500):
            page = self.get("transactions", query)
            if not isinstance(page.get("items"), list):
                raise FeedError("Invalid Akahu items")
            transactions.extend(page["items"])
            cursor = page.get("cursor")
            if not isinstance(cursor, dict) or "next" not in cursor:
                raise FeedError("Invalid Akahu cursor")
            cursor = cursor["next"]
            if cursor is None:
                break
            if not isinstance(cursor, str) or not cursor or cursor in cursors:
                raise FeedError("Invalid Akahu cursor")
            cursors.add(cursor)
            query = {**query, "cursor": cursor}
        else:
            raise FeedError("Akahu range exceeds safe pagination limit")
        return transactions

    def report(self, year):
        # No persistent store is needed by in-memory fixtures/standalone use.
        accounts = self.get_accounts()
        transactions = self.get_transactions(date_range(year,padding_days=3))
        summary = normalized_expenses(accounts, transactions, year, getattr(self,"mortgage_refs",()), getattr(self,"rent_rules",()))
        summary.update(year=year, fetchedAt=datetime.now(NZ).isoformat(timespec="seconds"))
        return summary

    def loan_review(self,year,month,amex_only=False,all_rows=False):
        begin = datetime(year,month,1,tzinfo=NZ)
        end = datetime(year+int(month==12),1 if month==12 else month+1,1,tzinfo=NZ)
        saved = self.history.read(year) if self.history else None
        if saved and saved["cutoff"]>=end.date().isoformat():
            accounts,transactions=saved["accounts"],saved["transactions"]
        else:
            accounts = self.get_accounts()
            transactions = self.get_transactions(date_bounds(begin,end))
        return loan_review_payload(accounts,transactions,year,month,getattr(self,"mortgage_refs",()),amex_only,all_rows)


    def archived_report(self, year, force=False):
        now = self.now()
        begin = datetime(year,1,1,tzinfo=NZ)-timedelta(days=3)
        end = datetime(year+1,1,1,tzinfo=NZ)+timedelta(days=3)
        month_start = now.replace(day=1,hour=0,minute=0,second=0,microsecond=0)
        # Allow three calendar days for delayed bank posting after month-end.
        settled = (month_start-timedelta(days=1)).replace(day=1) if now.day <= 3 else month_start
        boundary = end if now >= end+timedelta(days=3) else min(end,settled)
        saved = None if force else self.history.read(year)
        self.history.reset = False
        if saved and saved["cutoff"] == end.date().isoformat():
            result = normalized_expenses(saved["accounts"], saved["transactions"], year, self.mortgage_refs, self.rent_rules)
            result.update(year=year, fetchedAt=saved["fetchedAt"],cacheMode="archive",
                          historicalThrough=f"{year}-12-31")
            return result
        raw_accounts = self.get_accounts()
        if not all(isinstance(a,dict) and isinstance(a.get("_id"),str) for a in raw_accounts):
            raise FeedError("Invalid Akahu accounts")
        accounts = [project_account(a) for a in raw_accounts]
        if not any("TRANSACTIONS" in (a.get("attributes") or []) for a in accounts):
            raise FeedError("No transaction-capable accounts")
        signature = account_signature(accounts)
        if saved and saved["signature"] != signature:
            saved = None
        cutoff = datetime.fromisoformat(saved["cutoff"]).replace(tzinfo=NZ) if saved else begin
        transactions = saved["transactions"] if saved else []
        fresh = self.get_transactions(date_bounds(cutoff,end))
        # Reconcile across month/year boundaries with the stored original
        # transaction identities; classification remains version-independent.
        account_ids = {a["_id"] for a in accounts}
        if not all(isinstance(t,dict) and isinstance(t.get("_id"),str) and t.get("_account") in account_ids for t in fresh):
            raise FeedError("Invalid or unrecognized transaction")
        transactions = transactions + [project_transaction(t) for t in fresh if cutoff.date().isoformat() <= as_date(t.get("date")) < end.date().isoformat()]
        result = normalized_expenses(accounts, transactions, year, self.mortgage_refs, self.rent_rules)
        stamp = now.isoformat(timespec="seconds")
        # Don't freeze an unsynced active account's history. A later read
        # retries the unsealed period; manual refresh can repair old postings.
        ready = True
        for a in accounts:
            if a.get("status") == "INACTIVE" or "TRANSACTIONS" not in (a.get("attributes") or []):
                continue
            try:
                if datetime.fromisoformat((a.get("refreshed") or {}).get("transactions","").replace("Z","+00:00")) < boundary:
                    ready = False
            except (ValueError, TypeError, AttributeError):
                ready = False
        sealed = max(cutoff,boundary) if ready else cutoff
        archive = [t for t in transactions if as_date(t.get("date")) < sealed.date().isoformat()]
        self.history.save(year,signature,{"cutoff":sealed.date().isoformat(),"accounts":accounts,
                                         "transactions":archive,"fetchedAt":stamp})
        through = min(sealed-timedelta(days=1),datetime(year,12,31,tzinfo=NZ))
        result.update(year=year,fetchedAt=stamp,cacheMode="incremental" if saved and cutoff>begin else "full",
                      historicalThrough=through.date().isoformat() if through.year==year else None)
        return result


class Reports:
    """Short-lived report cache over optional persistent historical snapshots."""
    def __init__(self, client, ttl=300, clock=time.monotonic):
        self.client, self.ttl, self.clock = client, ttl, clock
        self.cache, self.lock = {}, threading.Lock()

    def account_review(self):
        with self.lock:
            return account_finance_snapshot(self.client.get_accounts())

    def loan_review(self,year,month,amex_only=False,all_rows=False):
        with self.lock:
            return self.client.loan_review(year,month,amex_only,all_rows)


    def year(self, year, force=False):
        with self.lock:
            previous = self.cache.get(year)
            if not force and previous and self.clock() - previous[0] < self.ttl:
                return previous[1]
            history = getattr(self.client,"history",None)
            report = self.client.archived_report(year,force) if history else self.client.report(year)
            # Preserve other archived years unless the discovered account set
            # changes. Legacy in-memory fixtures retain force invalidation.
            reset = history.reset if history else force
            self.cache = {**({} if reset else self.cache), year: (self.clock(), report)}
            return report


# Build artifacts use a release-scoped content-addressed module graph.
# A client may still hold the previous HTML (including an installed PWA).
# Serve its exact old asset bytes rather than redirecting individual imports
# to the current release, which could combine incompatible module versions.
_VERSIONED_ASSET = re.compile(r"/assets/([0-9a-f]{12})/([a-zA-Z0-9_.-]+\.(?:mjs|js|css))")


def retained_asset(site, request_path):
    match = _VERSIONED_ASSET.fullmatch(urlsplit(request_path).path)
    if not match:
        return None
    current = Path(site).resolve()
    if current.parent.name != "releases" or not re.fullmatch(r"[0-9a-f]{12}", current.name):
        return None
    version, name = match.groups()
    candidate = current.parent / version / "assets" / version / name
    # Only immutable, regular release assets; never follow a symlink or expose
    # other files in the release parent or the private database/credential dir.
    try:
        if candidate.resolve(strict=True) == candidate and candidate.is_file():
            return candidate
    except OSError:
        pass
    return None


# The owner-only simulator adds a small independent SQLite document to the existing
# private process and systemd StateDirectory. No new service, database host or listener.
PLAN_LIMIT = 64 * 1024
PLAN_FIELDS = set("""stock cash ks ausuper home loan currentAge years start chinaAsset chinaSellYear base
bonus other auuplift gift rate pay freq housegrowth rentIn holdingCost move saleFixed relocate gap nzRent auRent
nzLife auLife return dividendYield inflation ksEmp ksEmployer sellNZ sellAU salePct pensionReturn superDividendYield
rates insurance repair aptPrice aptWait aptDeposit aptRate aptFreq aptPay aptFees aptDutyOverride aptOC aptHolding
aptGrowth auCitizenshipMonths nzBonusBasis investmentTax officialTax hospitalCover auEmployer auLowTax auMedicare
auMLS auContribTax auCap auDivThreshold auDivRate auTaxIndex fx rmbfx usdfx fiRoute fiWorkYears fiYears fiLife""".split())
PLAN_CURRENCIES = {"NZD", "AUD", "RMB", "USD"}
PLAN_VIEW_CHOICES = {"currency": PLAN_CURRENCIES, "baseCurrency": PLAN_CURRENCIES,
                     "fiCurrency": PLAN_CURRENCIES, "theme": {"wuxia", "dark", "light", "system"},
                     "metric": {"total", "stock", "super", "avgDca", "debt", "equity", "china"}}


def finite_amount(value, maximum=10**15):
    return type(value) in (int, float) and abs(value) <= maximum and math.isfinite(value)


def validate_plan_parameters(params):
    if not isinstance(params, dict) or not params or set(params) - PLAN_FIELDS - {"fxAnchor"}:
        raise ValueError("Invalid settings")
    for key, value in params.items():
        if key == "fxAnchor":
            if (not isinstance(value, dict) or set(value) != {"currency", "values"}
                    or value["currency"] not in PLAN_CURRENCIES or not isinstance(value["values"], dict)
                    or set(value["values"]) - PLAN_FIELDS
                    or not all(finite_amount(v) and v >= 0 for v in value["values"].values())):
                raise ValueError("Invalid anchor")
        elif value is not None and not finite_amount(value):
            raise ValueError("Invalid parameter")
    for key, low, high in (("start", 2000, 2100), ("years", 1, 100), ("fiWorkYears", 0, 100),
                           ("fiYears", 1, 100), ("fiRoute", 0, 3)):
        value = params.get(key)
        if value is not None and (type(value) is not int or not low <= value <= high):
            raise ValueError("Invalid year or route")


def validate_plan_views(views):
    if not isinstance(views, dict):
        raise ValueError("Invalid views")
    for key, value in views.items():
        if key in PLAN_VIEW_CHOICES:
            if not isinstance(value, str) or value not in PLAN_VIEW_CHOICES[key]:
                raise ValueError("Invalid display choice")
        elif key == "monthlyTarget":
            if value is not None and not (isinstance(value,dict) and set(value)=={"amount","currency"}
                    and finite_amount(value["amount"]) and value["amount"]>0
                    and isinstance(value["currency"],str) and value["currency"] in PLAN_CURRENCIES):
                raise ValueError("Invalid monthly target")
        elif key in {"real", "fiReal"}:
            if type(value) is not bool:
                raise ValueError("Invalid display toggle")
        elif key in {"snapshotYear", "cashYear", "overviewYear", "detailRoute"}:
            if value is not None and (type(value) is not int or not 0 <= value <= (3 if key == "detailRoute" else 200)):
                raise ValueError("Invalid display year")
        else:
            raise ValueError("Invalid display setting")


def validate_plan_document(settings, actuals):
    if (not isinstance(settings, dict) or set(settings) != {"kind", "version", "parameters", "baseline", "views", "baselineViews"}
            or settings["kind"] != "wealth-calculator-backup" or settings["version"] != 2):
        raise ValueError("Invalid backup")
    validate_plan_parameters(settings["parameters"])
    validate_plan_views(settings["views"])
    if settings["baseline"] is not None:
        validate_plan_parameters(settings["baseline"])
    if settings["baselineViews"] is not None:
        validate_plan_views(settings["baselineViews"])
    # Legacy numeric records are nominal NZD; new entries retain their denomination.
    def valid_actual(value):
        return finite_amount(value) or (isinstance(value, dict) and set(value) == {"amount", "currency"}
                and finite_amount(value["amount"]) and isinstance(value["currency"], str)
                and value["currency"] in PLAN_CURRENCIES)
    if (not isinstance(actuals, dict) or len(actuals) > 301
            or any(not re.fullmatch(r"\d{4}", y) or not 2000 <= int(y) <= 2300 or not valid_actual(v)
                   for y, v in actuals.items())):
        raise ValueError("Invalid roadmap")
    return json.dumps({"settings": settings, "actuals": actuals}, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":"), sort_keys=True)


class PlanStore:
    def __init__(self, path):
        self.path = Path(path)
        with closing(self.connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS plan (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, document TEXT NOT NULL)")
        self.path.chmod(0o600)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.execute("PRAGMA max_page_count=256")
        return db

    def revision(self):
        with closing(self.connect()) as db:
            row = db.execute("SELECT revision FROM plan WHERE id=1").fetchone()
        return row[0] if row else 0

    def read(self):
        with closing(self.connect()) as db:
            row = db.execute("SELECT revision, document FROM plan WHERE id=1").fetchone()
        return {"revision": row[0], **json.loads(row[1])} if row else {"revision": 0, "settings": None, "actuals": {}}

    def write(self, revision, settings, actuals):
        if type(revision) is not int or revision < 0:
            raise ValueError("Invalid revision")
        doc = validate_plan_document(settings, actuals)
        if len(doc.encode()) > PLAN_LIMIT:
            raise ValueError("Plan too large")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT revision, document FROM plan WHERE id=1").fetchone()
            current = row[0] if row else 0
            # Same successful request, even after a lost reply, remains idempotent.
            if row and row[1] == doc:
                return current
            if current != revision:
                return None
            db.execute("INSERT INTO plan VALUES(1, ?, ?) ON CONFLICT(id) DO UPDATE SET revision=excluded.revision, document=excluded.document",
                       (current + 1, doc))
            return current + 1


def handler_for(reports, site, origin, plan=None, diagnostics=None):
    from http.server import SimpleHTTPRequestHandler
    from functools import partial
    # Process-local anti-CSRF challenge, issued only on a permitted no-store
    # plan read; no cookie, token persistence, or public route.
    plan_csrf = secrets.token_urlsafe(32)
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            # Never log transaction details, URLs, tokens or raw upstream errors.
            pass

        def log_error(self, format, *args):
            # http.server handles read timeouts internally. All HTTP status
            # failures are already recorded in send_response.
            if diagnostics is not None and format.startswith("Request timed out"):
                diagnostics.record(self.diagnostic_operation(),error=TimeoutError(),
                                   request_id=getattr(self,"request_id",None),
                                   method=getattr(self,"command",None),level="WARN")

        def translate_path(self, path):
            retained = retained_asset(site, path)
            return str(retained) if retained is not None else super().translate_path(path)

        def diagnostic_operation(self):
            path=getattr(self,"path","").partition("?")[0]
            return {"/api/plan":"plan","/api/expenses":"expenses"}.get(path,"static")

        def handle_one_request(self):
            self.request_id = secrets.token_hex(8)
            self.diagnostic_error = None
            self.response_status = None
            try:
                super().handle_one_request()
            except Exception as error:
                if diagnostics is None:
                    raise
                self.diagnostic_error=error
                # No replay of PUTs. A write may have succeeded before a
                # disconnect. Emit a generic 500 only before any response.
                self.close_connection=True
                if self.response_status is None and not isinstance(error,(ConnectionError,TimeoutError)):
                    try:
                        self._json(500,{"error":"unavailable"})
                        return
                    except Exception:
                        pass
                diagnostics.record(self.diagnostic_operation(),error=error,request_id=self.request_id,
                                   method=getattr(self,"command",None),
                                   level="WARN" if isinstance(error,(ConnectionError,TimeoutError)) else "ERROR")

        def send_response(self, code, message=None):
            self.response_status = code
            if diagnostics is not None and code >= 400:
                diagnostics.record(self.diagnostic_operation(),code,getattr(self,"diagnostic_error",None),
                                   getattr(self,"request_id",None),getattr(self,"command",None),
                                   level="INFO" if code == 409 else None)
            super().send_response(code, message)

        def send_head(self):
            # Mutable shells/manifest/worker must always revalidate against
            # the current publication, even with a previously cached HTML.
            if not _VERSIONED_ASSET.fullmatch(urlsplit(self.path).path):
                if "If-Modified-Since" in self.headers:
                    del self.headers["If-Modified-Since"]
            return super().send_head()

        def end_headers(self):
            path = urlsplit(self.path).path
            if not path.startswith("/api/"):
                immutable = _VERSIONED_ASSET.fullmatch(path) and self.response_status in (200, 304)
                self.send_header("Cache-Control", "private, max-age=31536000, immutable" if immutable
                                 else "private, no-store, max-age=0")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            super().end_headers()

        def _json(self, status, value, *, plan_challenge=False):
            payload = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "private, no-store, max-age=0")
            self.send_header("Content-Length", str(len(payload)))
            if plan_challenge:
                self.send_header("X-Wealth-Plan-CSRF", plan_csrf)
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            u = urlsplit(self.path)
            if u.path == "/api/plan":
                if self.headers.get("Origin") not in (None, origin) or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin"):
                    return self._json(403, {"error": "denied"})
                if u.query:
                    return self._json(400, {"error": "query"})
                if plan is None:
                    return self._json(503, {"error": "unavailable"})
                try:
                    known = self.headers.get("X-Wealth-Plan-Known-Revision")
                    if known is not None:
                        if not re.fullmatch(r"0|[1-9][0-9]{0,15}", known) or int(known) > 9007199254740991:
                            return self._json(400, {"error": "revision"})
                        if plan.revision() == int(known):
                            return self._json(200, {"revision": int(known), "unchanged": True}, plan_challenge=True)
                    return self._json(200, plan.read(), plan_challenge=True)
                except (sqlite3.Error, ValueError) as error:
                    self.diagnostic_error=error
                    return self._json(503, {"error": "unavailable"})
            if u.path != "/api/expenses":
                return super().do_GET()
            # Same-origin UI only, no CORS, no cross-site requests. The reverse
            # proxy MUST independently enforce owner-only private access.
            if self.headers.get("Origin") not in (None, origin) or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin"):
                return self._json(403, {"error": "denied"})
            query = parse_qs(u.query)
            values = query.get("year", [])
            now = datetime.now(NZ).year
            if not set(query) <= {"year","refresh","loan_review","card_review","record_review","account_review"} or len(values) != 1 or not re.fullmatch(r"\d{4}", values[0]) or not now - 15 <= int(values[0]) <= now or ("refresh" in query and query["refresh"] != ["1"]):
                return self._json(400, {"error": "invalid year or refresh"})
            if "account_review" in query and (query.get("account_review")!=["1"] or set(query)!={"year","account_review"}):
                return self._json(400,{"error":"invalid account review"})
            review_keys=set(query)&{"loan_review","card_review","record_review"}
            amex_only="card_review" in review_keys
            all_rows="record_review" in review_keys
            review=query.get(next(iter(review_keys))) if review_keys else None
            if review is not None and ("refresh" in query or len(review_keys)!=1 or len(review)!=1 or not re.fullmatch(r"(?:[1-9]|1[0-2])",review[0])):
                return self._json(400,{"error":"invalid loan review month"})
            try:
                if "account_review" in query:
                    return self._json(200,reports.account_review())
                if review is not None:
                    return self._json(200,reports.loan_review(int(values[0]),int(review[0]),amex_only,all_rows))
                return self._json(200, reports.year(int(values[0]),force="refresh" in query))
            except (FeedError, ValueError, TypeError, AttributeError, sqlite3.Error) as error:
                self.diagnostic_error=error
                return self._json(503, {"error": "交易数据暂不可用，请检查 Akahu 连接后重试"})

        def do_PUT(self):
            if self.path != "/api/plan":
                return self._json(404, {"error": "not found"})
            # A browser must present a process-local CSRF challenge from its
            # authorized same-origin read. Never accept cross-site origins.
            # Mobile WebKit worker PUT may omit Origin or use "null"; require
            # browser-provided same-origin Fetch Metadata AND the challenge
            # in that case. No CORS, form POST, cookies, or public access.
            incoming_origin = self.headers.get("Origin")
            fetch_site = self.headers.get("Sec-Fetch-Site")
            origin_ok = (incoming_origin == origin and fetch_site in (None, "same-origin")
                         or incoming_origin in (None, "null") and fetch_site == "same-origin")
            supplied = self.headers.get("X-Wealth-Plan-CSRF", "")
            if not origin_ok or not supplied.isascii() or len(supplied) != len(plan_csrf) or not secrets.compare_digest(supplied, plan_csrf):
                return self._json(403, {"error": "denied"})
            if self.headers.get_content_type() != "application/json":
                return self._json(415, {"error": "content type"})
            length = self.headers.get("Content-Length", "")
            if not length.isdecimal() or len(length)>6 or not 0 < int(length) <= PLAN_LIMIT:
                return self._json(413, {"error": "size"})
            if plan is None:
                return self._json(503, {"error": "unavailable"})
            try:
                value = json.loads(self.rfile.read(int(length)))
                if not isinstance(value, dict) or set(value) != {"revision", "settings", "actuals"}:
                    raise ValueError("invalid document")
                revision = plan.write(value["revision"], value["settings"], value["actuals"])
                if revision is None:
                    return self._json(409, {"error": "revision conflict"})
                return self._json(200, {"revision": revision})
            except (ValueError, TypeError, OverflowError, RecursionError) as error:
                self.diagnostic_error=error
                return self._json(400, {"error": "invalid plan"})
            except (sqlite3.Error, OSError) as error:
                self.diagnostic_error=error
                return self._json(503, {"error": "unavailable"})

        def do_HEAD(self):
            if urlsplit(self.path).path.startswith("/api/"):
                return self._json(405, {"error": "method"})
            return super().do_HEAD()

        def list_directory(self, path):
            self.send_error(404)
            return None

    return partial(Handler, directory=str(site))


# Compare nominal NZD posted consumption against the saved monthly NZ budget.
def consumption_budget(report, parameters, now=None):
    now = now or datetime.now(NZ)
    today = now.astimezone(NZ).date()
    month = today.isoformat()[:7]
    def number(value):
        return Decimal(str(value)) if finite_amount(value) and value >= 0 else None
    holding = number(parameters.get("holdingCost"))
    if parameters.get("holdingCost") is None:
        costs = [number(parameters.get(k)) for k in ("rates", "insurance", "repair")]
        if all(v is not None for v in costs):
            holding = sum(costs, Decimal(0))
    life = number(parameters.get("nzLife"))
    if (holding is None or life is None or report.get("year") != today.year
            or not isinstance(report.get("cashFlows"), list)
            or not finite_amount(report.get("transactionAccounts")) or report["transactionAccounts"] <= 0
            or any(report.get(k) != 0 for k in ("unsupportedAccounts", "inactiveAccounts", "unreadyAccounts"))):
        return None
    try:
        stamp = datetime.fromisoformat(report["oldestRefresh"].replace("Z", "+00:00"))
        if (stamp.tzinfo is None or now-stamp > timedelta(hours=48)
                or stamp-now > timedelta(minutes=5) or stamp.astimezone(NZ).date().isoformat()[:7] != month):
            return None
    except (ValueError, AttributeError, KeyError, TypeError):
        return None
    total = Decimal(0)
    for row in report["cashFlows"]:
        if not isinstance(row, dict):
            return None
        if row.get("category") not in ("spend", "unknown_out"):
            continue
        try:
            day = date.fromisoformat(row["date"])
            if not finite_amount(row.get("amount")):
                return None
            if day.year != today.year or day.month != today.month or day > today:
                continue
            amount = Decimal(str(row["amount"]))
            currency = row.get("currency")
            if currency != "NZD":
                key = {"AUD":"fx", "USD":"usdfx", "RMB":"rmbfx", "CNY":"rmbfx"}.get(currency)
                rate = number(parameters.get(key))
                if rate is None or rate <= 0:
                    return None
                amount = amount*rate if currency == "AUD" else amount/rate
            total -= amount
        except (ValueError, KeyError, TypeError, ArithmeticError):
            return None
    cent = Decimal("0.01")
    limit = (holding / 12 + life).quantize(cent, rounding=ROUND_HALF_UP)
    spent = total.quantize(cent, rounding=ROUND_HALF_UP)
    return month, limit, spent


# Reuse only the explicitly approved Discord webhook. No transaction names,
# amounts, account information or URLs are included in the notification.
_DISCORD_URL = re.compile(r"https://(?:discord\.com|discordapp\.com)/api/webhooks/[0-9]{1,32}/[A-Za-z0-9._-]{20,256}")
_BUDGET_MESSAGE = "本月消费已超预算，请查看财务自由计算器的现金流。"

def discord_budget_send(webhook, opener=None):
    if not _DISCORD_URL.fullmatch(webhook):
        raise ValueError("Invalid budget notification configuration")
    payload = json.dumps({"content":_BUDGET_MESSAGE,"allowed_mentions":{"parse":[]}}, ensure_ascii=False).encode()
    request = Request(webhook, data=payload, headers={"Content-Type":"application/json","User-Agent":"WealthBudget/1.0"}, method="POST")
    with (opener or build_opener(NoRedirect())).open(request, timeout=12) as response:
        if not 200 <= response.status < 300:
            raise ValueError("Budget notification rejected")


class BudgetAlerts:
    def __init__(self, path, send):
        self.path, self.send = Path(path), send
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS notified (month TEXT PRIMARY KEY)")
        self.path.chmod(0o600)

    def evaluate(self, report, parameters, now=None):
        result = consumption_budget(report, parameters, now)
        if not result or result[2] <= result[1]:
            return False
        month = result[0]
        # Claim durably before sending: never replay a possibly accepted webhook
        # after a timeout or crash. The claim contains only the calendar month.
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("DELETE FROM notified WHERE month < ?", (str(int(month[:4])-1)+month[4:],))
            if not db.execute("INSERT OR IGNORE INTO notified VALUES (?)", (month,)).rowcount:
                return False
        self.send()
        return True


def maintain_budget_alerts(reports, plan, alerts, diagnostics):
    # Wait until the isolated private release health checks have completed.
    time.sleep(300)
    while True:
        try:
            now = datetime.now(NZ)
            settings = plan.read().get("settings")
            if settings and alerts.evaluate(reports.year(now.year), settings["parameters"], now):
                diagnostics.record("budget_alert", status=204, level="INFO")
        except Exception as error:
            diagnostics.record("budget_alert", error=error)
        time.sleep(1800)


def serve(diagnostics):
    origin = os.environ["WEALTH_PRIVATE_ORIGIN"]
    if not origin.startswith("https://") or urlsplit(origin).path not in ("", "/"):
        raise ValueError("Require HTTPS origin")
    site = Path(os.environ["WEALTH_SITE"]).resolve(strict=True)
    if not (site / "release.json").is_file():
        raise ValueError("Require staged Wealth site")
    client = Akahu(os.environ["AKAHU_APP_TOKEN"], os.environ["AKAHU_USER_TOKEN"], mortgage_refs=configured_refs(os.environ.get("AKAHU_MORTGAGE_REFS","")), history_path=Path(os.environ["STATE_DIRECTORY"])/"history-v1.sqlite3", rent_rules=configured_rents(os.environ.get("AKAHU_RENT_RULES","")))
    reports = Reports(client)
    state = Path(os.environ["STATE_DIRECTORY"])
    plan = PlanStore(state/"plan-v1.sqlite3")
    webhook = os.environ.get("WEALTH_BUDGET_DISCORD_URL","")
    if _DISCORD_URL.fullmatch(webhook):
        alerts = BudgetAlerts(state/"budget-alerts-v1.sqlite3", lambda: discord_budget_send(webhook))
        threading.Thread(target=maintain_budget_alerts,args=(reports,plan,alerts,diagnostics),name="wealth-budget",daemon=True).start()
        diagnostics.record("budget_alert",status=200,level="INFO")
    else:
        diagnostics.record("budget_alert",status=503,level="WARN")
    diagnostics.heartbeat()
    threading.Thread(target=maintain_diagnostics,args=(diagnostics,),name="wealth-diagnostics",daemon=True).start()
    class DiagnosticServer(ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            diagnostics.record("request",error=sys.exc_info()[1])
    DiagnosticServer(("127.0.0.1", int(os.environ.get("WEALTH_PORT", "8098"))),
                     handler_for(reports, site, origin, plan,diagnostics)).serve_forever()

if __name__ == "__main__":
    try:
        diagnostics=Diagnostics(os.environ["STATE_DIRECTORY"])
    except KeyError:
        print('{"component":"wealth","level":"ERROR","operation":"service","kind":"state_directory_missing"}',file=sys.stderr,flush=True)
        raise SystemExit(1) from None
    if sys.argv[1:] == ["--review-diagnostics"]:
        print(json.dumps(review_diagnostics(os.environ["STATE_DIRECTORY"]),separators=(",",":")))
        raise SystemExit(0)
    threading.excepthook=lambda args:diagnostics.record("service",error=args.exc_value)
    try:
        serve(diagnostics)
    except Exception as error:
        diagnostics.record("service",error=error)
        raise SystemExit(1) from None
