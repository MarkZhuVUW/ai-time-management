"""Owner-only, read-only Akahu expense feed. Never serve this behind public ingress."""
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen, HTTPRedirectHandler, build_opener
from zoneinfo import ZoneInfo

NZ = ZoneInfo("Pacific/Auckland")
BASE = "https://api.akahu.io/v1/"
CURRENCIES = {"NZD", "AUD", "USD", "CNY"}
TRANSFER = re.compile(r"^(?:internal |inter-account )?transfers?$|^credit card (?:payments?|repayments?)$|^(?:savings|investment) transfers?$", re.I)
CARD_PAYMENT = re.compile(r"credit card (?:payment|repayment)|card repayment|payment received|thank you for (?:your )?payment", re.I)
BROKER = re.compile(r"\b(?:ibkr|interactive\s+brokers?|moomoo|futu(?:\s+securities)?)\b", re.I)
SALARY = re.compile(r"\b(?:salary|salaries|wages?|payroll)\b", re.I)
RENT = re.compile(r"\b(?:rent|rental income)\b", re.I)
LOAN = re.compile(r"\b(?:mortgage|home loan|loan repayments?)\b", re.I)
FINANCING = re.compile(r"\b(?:loan\s+(?:drawdowns?|draw[ -]downs?|advances?|disbursements?|settlements?)|mortgage\s+(?:drawdowns?|advances?|settlements?)|refinanc(?:e|ed|ing))\b", re.I)
TAX = re.compile(r"\b(?:tax(?:es)?|rates|ird)\b", re.I)
REFUND = re.compile(r"\b(?:refund(?:ed)?|reversal|returned purchase|chargeback)\b", re.I)


class FeedError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise FeedError("Unexpected upstream redirect")


def date_range(year):
    begin = datetime(year, 1, 1, tzinfo=NZ)
    end = datetime(year + 1, 1, 1, tzinfo=NZ)
    return {"start": (begin - timedelta(milliseconds=1)).isoformat(timespec="milliseconds"),
            "end": (end - timedelta(milliseconds=1)).isoformat(timespec="milliseconds")}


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


def reference_in_text(text, refs):
    # Complete exact loan/account reference only, with optional bank formatting.
    # Do not interpret arbitrary digit strings or partial account numbers as loans.
    return any(re.search(r"(?<![0-9-])(?<![0-9][ -])" + r"[ -]?".join(ref) + r"(?![0-9-]|[ -][0-9])", text) for ref in refs)


def is_loan_account(account):
    return safe_text(account.get("type")).upper() == "LOAN" or bool((account.get("meta") or {}).get("loan_details"))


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
    if record["transfer"] or record["type"] in ("CREDIT CARD", "ATM") or CARD_PAYMENT.search(record["description"]):
        return "transfer_in" if credit else "transfer_out"
    if credit:
        if SALARY.search(hint):
            return "salary"
        if RENT.search(hint):
            return "rent"
        return "other_in"
    if record["type"] == "LOAN" or LOAN.search(hint):
        return "loan"
    if record["type"] == "TAX" or TAX.search(category):
        return "tax"
    if category == "未分类":
        return "unknown_out"
    return "spend"


def normalized_expenses(accounts, transactions, year, mortgage_refs=()):
    ids = {a["_id"]: a for a in accounts if isinstance(a, dict) and isinstance(a.get("_id"), str)}
    if len(ids) != len(accounts):
        raise FeedError("Invalid or duplicate connected account")
    def identifiers(account):
        return {n for field in ("formatted_account","account_number") if (n := account_number(account.get(field)))}
    mortgage_refs = set(mortgage_refs)
    numbers = set().union(*(identifiers(a) for a in accounts))
    loan_numbers = set(mortgage_refs).union(*(identifiers(a) for a in accounts if is_loan_account(a)))
    # Only match card repayments with an opposite-sign entry on another connected
    # account. Do not infer transfers between unrelated purchases of equal value.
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
        if int(day[:4]) != year:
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
        hint = " ".join((name, group, description, merchant))
        financing = bool(FINANCING.search(hint)) or (a>0 and kind=="LOAN" and not REFUND.search(description))
        ref_match = a < 0 and not loan_ledger and (other in mortgage_refs or any(reference_in_text(field, mortgage_refs) for field in match_fields))
        mortgage = a < 0 and not loan_ledger and (
            ref_match or kind == "LOAN" or bool(LOAN.search(hint)) or other in loan_numbers or
            any(reference_in_text(field,loan_numbers) for field in match_fields))
        internal = kind == "TRANSFER" or bool(other and other in numbers) or name.lower() in {"internal transfer", "internal transfers", "inter-account transfer", "inter-account transfers"}
        # A known mortgage repayment is an observable cash outflow on the
        # cash-account side. The receiving loan ledger side is excluded.
        if mortgage:
            internal = False
        broker = bool(BROKER.search(description + " " + merchant)) and not internal and not mortgage
        transfer = (internal or bool(TRANSFER.fullmatch(name))) and not mortgage
        records.append(dict(id=t["_id"], migrated=t.get("_migrated"), account=t["_account"], day=day,
                            amount=a, currency=currency, category=name, group=group,
                            merchant=merchant, description=description, type=kind, transfer=transfer, internal=internal, broker=broker, mortgage=mortgage, financing=financing, loan_ledger=loan_ledger, ref_match=ref_match))
    # Dedup migration irrespective of source order, while retaining the new record.
    migrated = {r["migrated"] for r in records if isinstance(r["migrated"], str)}
    records = [r for r in records if r["id"] not in migrated]
    # Match a clearly identified drawdown to a single same-account mortgage
    # payout by exact amount/currency within three days. Never match arbitrary
    # expenditures, split payouts or ambiguous equal-valued repayments.
    draws = [r for r in records if r["financing"] and r["amount"] > 0 and not r["loan_ledger"]]
    payouts = [r for r in records if r["mortgage"] and r["amount"] < 0 and not r["financing"]]
    pairs = {}
    def same_draw(p, d):
        return p["account"] == d["account"] and p["amount"] == -d["amount"] and p["currency"] == d["currency"] and abs((datetime.fromisoformat(p["day"])-datetime.fromisoformat(d["day"])).days)<=3
    for d in draws:
        options = [p for p in payouts if same_draw(p,d)]
        if len(options)==1:
            pairs.setdefault(options[0]["id"],[]).append(d["id"])
    for p in payouts:
        if len(pairs.get(p["id"],[]))==1:
            p["financing"] = True

    positives = {}
    for r in records:
        if r["amount"] > 0 and not (r["broker"] or r["financing"] or r["loan_ledger"]) and (r["transfer"] or CARD_PAYMENT.search(r["description"]) or r["type"] == "CREDIT CARD"):
            positives.setdefault((r["amount"], r["currency"]), []).append(r)
    matched = set()
    for r in records:
        if r["amount"] >= 0 or r["transfer"] or r["broker"] or r["mortgage"] or r["financing"] or r["loan_ledger"]:
            continue
        candidates = [p for p in positives.get((-r["amount"], r["currency"]), [])
                      if p["account"] != r["account"] and p["id"] not in matched and
                      abs((datetime.fromisoformat(p["day"]) - datetime.fromisoformat(r["day"])).days) <= 3]
        if len(candidates) == 1 and (r["type"] == "CREDIT CARD" or CARD_PAYMENT.search(r["description"])):
            r["transfer"] = True
            r["internal"] = True
            matched.add(candidates[0]["id"])
    expenses, excluded, excluded_financing = [], 0, 0
    cash = {}
    for r in records:
        if r["financing"] or r["loan_ledger"]:
            excluded_financing += 1
            continue
        if r["internal"] or r["id"] in matched:
            if r["amount"] < 0:
                excluded += 1
            continue
        refund = r["amount"] > 0 and bool(REFUND.search(r["description"])) and r["category"] != "未分类"
        # Aggregate by date/currency/category only. No account identifiers,
        # descriptions, payees or individual income details in the pie feed.
        if r["amount"]:
            category = cash_category(r, refund)
            key = (r["day"], r["currency"], category)
            cash[key] = cash.get(key, Decimal(0)) + r["amount"]
        if r["transfer"] or r["broker"]:
            if r["amount"] < 0:
                excluded += 1
            continue
        if r["amount"] >= 0 and not refund:
            continue
        expenses.append({"date": r["day"], "category": "房贷及贷款还款" if r["mortgage"] else r["category"], "group": r["group"],
                         "merchant": "房贷还款" if r["mortgage"] else r["merchant"], "amount": float(-r["amount"]),
                         "currency": r["currency"], "refund": refund})
    cash_flows = [{"date": day, "currency": currency, "category": category, "amount": float(value)}
                  for (day, currency, category), value in sorted(cash.items()) if value]
    expenses.sort(key=lambda row: (row["date"], row["merchant"], row["amount"]), reverse=True)
    transaction_accounts = [a for a in accounts if "TRANSACTIONS" in (a.get("attributes") or [])]
    refreshed = [(a.get("refreshed") or {}).get("transactions") for a in transaction_accounts]
    stamps = sorted(s for s in refreshed if isinstance(s, str) and s)
    first = min((r["day"] for r in records), default=None)
    return {"items": expenses, "cashFlows": cash_flows, "accounts": len(accounts), "transactionAccounts": len(transaction_accounts),
            "unsupportedAccounts": len(unsupported), "inactiveAccounts": sum(a.get("status") == "INACTIVE" for a in accounts),
            "unreadyAccounts": len(refreshed) - len(stamps), "oldestRefresh": stamps[0] if stamps else None,
            "firstDate": first, "excludedTransfers": excluded, "excludedFinancing": excluded_financing,
            "matchedMortgageReferences": sum(r["ref_match"] for r in records),
            "excludedLoanDrawdowns": sum(r["financing"] and r["amount"]>0 and not r["loan_ledger"] for r in records)}


class Akahu:
    def __init__(self, app, user, opener=None, mortgage_refs=()):
        if not app or not user:
            raise FeedError("Akahu not configured")
        self.headers = {"X-Akahu-Id": app, "Authorization": "Bearer " + user, "Accept": "application/json"}
        self.opener = opener or build_opener(NoRedirect())
        self.mortgage_refs = mortgage_refs

    def get(self, name, query=None):
        try:
            request = Request(BASE + name + ("?" + urlencode(query) if query else ""), headers=self.headers)
            with self.opener.open(request, timeout=15) as response:
                raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise FeedError("Upstream page too large")
            data = json.loads(raw)
            if not isinstance(data, dict) or data.get("success") is not True:
                raise FeedError("Invalid Akahu response")
            return data
        except HTTPError as exc:
            raise FeedError("Akahu authentication or permissions" if exc.code in (401, 403) else "Akahu unavailable") from None
        except (OSError, ValueError):
            raise FeedError("Akahu unavailable") from None

    def report(self, year):
        accounts = self.get("accounts").get("items")
        if not isinstance(accounts, list):
            raise FeedError("Invalid Akahu accounts")
        query = date_range(year)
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
        summary = normalized_expenses(accounts, transactions, year, getattr(self,"mortgage_refs",()))
        summary.update(year=year, fetchedAt=datetime.now(NZ).isoformat(timespec="seconds"))
        return summary


class Reports:
    """Memory-only cache. Failed refreshes never masquerade as current data."""
    def __init__(self, client, ttl=300, clock=time.monotonic):
        self.client, self.ttl, self.clock = client, ttl, clock
        self.cache, self.lock = {}, threading.Lock()

    def year(self, year):
        with self.lock:
            previous = self.cache.get(year)
            if previous and self.clock() - previous[0] < self.ttl:
                return previous[1]
            report = self.client.report(year)
            self.cache = {**self.cache, year: (self.clock(), report)}
            return report


def handler_for(reports, site, origin):
    from http.server import SimpleHTTPRequestHandler
    from functools import partial
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            # Never log transaction details, URLs, tokens or raw upstream errors.
            pass

        def end_headers(self):
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            super().end_headers()

        def _json(self, status, value):
            payload = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "private, no-store, max-age=0")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            u = urlsplit(self.path)
            if u.path != "/api/expenses":
                return super().do_GET()
            # Same-origin UI only, no CORS, no cross-site requests. The reverse
            # proxy MUST independently enforce owner-only private access.
            if self.headers.get("Origin") not in (None, origin) or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin"):
                return self._json(403, {"error": "denied"})
            query = parse_qs(u.query)
            values = query.get("year", [])
            now = datetime.now(NZ).year
            if set(query) != {"year"} or len(values) != 1 or not re.fullmatch(r"\d{4}", values[0]) or not now - 15 <= int(values[0]) <= now:
                return self._json(400, {"error": "invalid year"})
            try:
                return self._json(200, reports.year(int(values[0])))
            except (FeedError, ValueError, TypeError, AttributeError):
                return self._json(503, {"error": "交易数据暂不可用，请检查 Akahu 连接后重试"})

        def do_HEAD(self):
            if urlsplit(self.path).path.startswith("/api/"):
                return self._json(405, {"error": "method"})
            return super().do_HEAD()

        def list_directory(self, path):
            self.send_error(404)
            return None

    return partial(Handler, directory=str(site))


if __name__ == "__main__":
    origin = os.environ["WEALTH_PRIVATE_ORIGIN"]
    if not origin.startswith("https://") or urlsplit(origin).path not in ("", "/"):
        raise SystemExit("Require HTTPS origin")
    site = Path(os.environ["WEALTH_SITE"]).resolve(strict=True)
    if not (site / "release.json").is_file():
        raise SystemExit("Require staged Wealth site")
    client = Akahu(os.environ["AKAHU_APP_TOKEN"], os.environ["AKAHU_USER_TOKEN"], mortgage_refs=configured_refs(os.environ.get("AKAHU_MORTGAGE_REFS","")))
    ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("WEALTH_PORT", "8098"))),
                        handler_for(Reports(client), site, origin)).serve_forever()
