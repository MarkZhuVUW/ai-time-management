"""IBKR Web API transport and normalization. Never retries mutations."""
import http.cookiejar
import copy
import json
import re
import secrets
import ssl
import time
from urllib.error import URLError
from urllib.parse import urlencode, urlparse
from urllib.request import build_opener, HTTPSHandler, HTTPCookieProcessor, Request, HTTPRedirectHandler
from .risk import Rejected, number, positive


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Transport:
    def __init__(self, base, ca=None, bearer_file=None):
        url = urlparse(base)
        if url.scheme != "https" or url.username or url.password or url.query or url.fragment:
            raise Rejected("券商地址必须使用 HTTPS")
        if url.hostname not in ("localhost", "127.0.0.1", "::1", "api.ibkr.com"):
            raise Rejected("券商主机不在允许列表")
        self.base = base.rstrip("/")
        self.bearer_file = bearer_file
        self.opener = build_opener(NoRedirect(), HTTPSHandler(context=ssl.create_default_context(cafile=ca)),
                                   HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def __call__(self, method, path, body=None):
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.bearer_file:
            # Private runtime provisioned token only. This does NOT grant OAuth access.
            from pathlib import Path
            token = Path(self.bearer_file).read_text().strip()
            if not token or "\n" in token or "\r" in token:
                raise Rejected("券商令牌无效")
            headers["Authorization"] = "Bearer " + token
        req = Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                      headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=12) as response:
                raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise Rejected("券商响应超出范围")
                value = json.loads(raw)
                if not isinstance(value, (dict, list)):
                    raise Rejected("券商响应格式无效")
                return value
        except (URLError, TimeoutError, OSError, ValueError):
            # Do not echo URLs, tokens, account numbers, broker payloads or exception strings.
            raise Rejected("券商连接失败或会话已失效") from None


TERMINAL = {"Filled", "Cancelled", "Canceled", "Inactive", "ApiCancelled"}


class UnconfiguredBroker:
    """A deployable empty shell, with no broker transport or fabricated account."""
    configured = False
    account = None
    paper = False
    contracts = {}

    def unavailable(self, *args, **kwargs):
        raise Rejected("尚未配置券商账户；账户数据和交易不可用")

    request = ready = snapshot = search = quote = orders = unavailable
    whatif = submit = reply = cancel = unavailable


class Broker:
    def __init__(self, request, account, contracts, max_order_nzd="10000", clock=time.time):
        if not re.fullmatch(r"(?:DU|U)[0-9]+", account):
            raise Rejected("请在私有配置中指定单一账户")
        self.request, self.account, self.contracts = request, account, contracts
        self.max_order = str(positive(max_order_nzd))
        self.clock = clock

    @property
    def paper(self):
        return self.account.startswith("DU")

    def ready(self):
        status = self.request("GET", "/iserver/auth/status")
        if status.get("authenticated") is not True or status.get("connected") is not True or status.get("competing") is True:
            raise Rejected("IBKR 会话未就绪")
        accounts = self.request("GET", "/iserver/accounts")
        if self.account not in accounts.get("accounts", []) or accounts.get("selectedAccount") != self.account:
            raise Rejected("券商账户选择不匹配")
        portfolio = self.request("GET", "/portfolio/accounts")
        matched = [a for a in portfolio if a.get("id") == self.account]
        if len(matched) != 1 or matched[0].get("currency") != "NZD":
            raise Rejected("账户必须以 NZD 为基币")

    def orders(self):
        data = self.request("GET", "/iserver/account/orders")
        if not isinstance(data, dict) or data.get("snapshot") is not True or not isinstance(data.get("orders"), list):
            raise Rejected("券商订单窗口尚未就绪")
        output, ids = [], set()
        for row in data["orders"]:
            account = row.get("acct", row.get("account"))
            if account != self.account or row.get("account", account) != self.account:
                raise Rejected("订单账户不匹配")
            oid = str(row["orderId"])
            if not oid.isdigit() or oid in ids or not row.get("status"):
                raise Rejected("券商订单无法唯一识别")
            ids.add(oid)
            output.append({"id": oid, "status": row["status"], "active": row["status"] not in TERMINAL,
                           "symbol": row.get("ticker", ""), "side": row.get("side", ""),
                           "quantity": str(row.get("totalSize", "")), "filled": str(row.get("filledQuantity", "")),
                           "price": str(row.get("price", "")), "ref": row.get("order_ref", "")})
        return output

    def snapshot(self):
        self.ready()
        ledger = self.request("GET", f"/portfolio/{self.account}/ledger")
        cash, timestamps = {}, []
        for ccy, row in ledger.items():
            if row.get("acctcode") != self.account:
                raise Rejected("现金账户不匹配")
            if not 0 <= self.clock() - float(number(row["timestamp"])) <= 15:
                raise Rejected("券商现金数据已过期")
            timestamps.append(number(row["timestamp"]))
            if ccy == "BASE":
                continue
            if row.get("currency") != ccy or not re.fullmatch(r"[A-Z]{3}", ccy):
                raise Rejected("现金币种不匹配")
            cash[ccy] = {"settled": str(number(row["settledcash"])), "balance": str(number(row["cashbalance"])),
                         "fx_nzd": str(positive(row["exchangerate"]))}
        if "NZD" not in cash or number(cash["NZD"]["fx_nzd"]) != 1 or "BASE" not in ledger:
            raise Rejected("缺少 NZD 现金或基币总额")
        positions, holdings = {}, []
        for page in range(100):
            rows = self.request("GET", f"/portfolio/{self.account}/positions/{page}")
            if not isinstance(rows, list):
                raise Rejected("持仓分页无效")
            for row in rows:
                key = str(row["conid"])
                if row.get("acctId") != self.account or key in positions:
                    raise Rejected("持仓账户或合约冲突")
                positions[key] = str(number(row["position"]))
                ccy = row["currency"]
                fx = positive(cash[ccy]["fx_nzd"]) if ccy in cash else None
                holdings.append({"conid": key, "symbol": row.get("contractDesc", key), "currency": ccy,
                                 "quantity": positions[key], "value_nzd": str(number(row["mktValue"]) * fx) if fx else None})
            if len(rows) < 100:
                break
        else:
            raise Rejected("持仓分页未完整返回")
        orders = self.orders()
        nav = number(ledger["BASE"]["netliquidationvalue"])
        # Sum absolute position values, never net long and short exposures together.
        gross = sum(abs(number(p["value_nzd"])) for p in holdings if p["value_nzd"] is not None)
        return {"authenticated": True, "timestamp": str(min(timestamps)), "cash": cash, "positions": positions,
                "holdings": holdings, "orders": orders, "open_orders": [o for o in orders if o["active"]],
                "contracts": copy.deepcopy(self.contracts), "max_order_nzd": self.max_order, "nav_nzd": str(nav),
                "leverage": str(gross / nav) if nav > 0 and all(p["value_nzd"] is not None for p in holdings) else None}

    def quote(self, conid):
        if str(conid) not in self.contracts:
            raise Rejected("证券不在已核实列表")
        configured = self.contracts[str(conid)]
        info = self.request("GET", f"/iserver/contract/{conid}/info")
        if (str(info.get("con_id")) != str(conid) or info.get("instrument_type") != "STK"
                or info.get("currency") != configured["currency"] or info.get("symbol") != configured["symbol"]
                or configured["exchange"] not in info.get("valid_exchanges", "").split(",")):
            raise Rejected("证券合约、币种或交易所未匹配")
        # Snapshot pre-flight; the UI may retry a read when subscription is warming up.
        rows = self.request("GET", "/iserver/marketdata/snapshot?" + urlencode({"conids": conid, "fields": "31,84,86,6509"}))
        found = [r for r in rows if r and str(r.get("conid")) == str(conid)]
        if len(found) != 1:
            raise Rejected("报价准备中")
        row = found[0]
        if not str(row.get("6509", "")).startswith("R"):
            raise Rejected("没有实时行情权限")
        timestamp = number(row["_updated"]) / 1000
        if not 0 <= self.clock() - float(timestamp) <= 15:
            raise Rejected("行情已过期")
        return {"bid": str(positive(row["84"])), "ask": str(positive(row["86"])), "timestamp": str(timestamp)}

    def search(self, symbol):
        if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,14}", symbol) or len(self.contracts) > 200:
            raise Rejected("证券代码无效或搜索数量超限")
        self.ready()
        rows = self.request("GET", "/iserver/secdef/search?" + urlencode({"symbol": symbol}))
        results = []
        for row in rows[:10]:
            conid = str(row.get("conid", ""))
            if not conid.isdigit():
                continue
            info = self.request("GET", f"/iserver/contract/{conid}/info")
            if (str(info.get("con_id")) != conid or info.get("instrument_type") != "STK"
                    or info.get("symbol") != symbol or not re.fullmatch(r"[A-Z]{3}", info.get("currency", ""))):
                continue
            exchanges = info.get("valid_exchanges", "").split(",")
            exchange = "SMART" if "SMART" in exchanges else info.get("exchange")
            if not exchange or exchange not in exchanges:
                continue
            contract = {"symbol": symbol, "currency": info["currency"], "exchange": exchange, "sec_type": "STK"}
            if conid in self.contracts and self.contracts[conid] != contract:
                raise Rejected("证券合约配置存在冲突")
            self.contracts[conid] = contract
            results.append({"conid": conid, **contract})
        return results

    def ticket(self, order, ref):
        contract = self.contracts[str(order["conid"])]
        return {"acctId": self.account, "conid": int(order["conid"]), "secType": "STK", "orderType": "LMT",
                "side": order["side"], "tif": order["tif"], "quantity": int(positive(order["quantity"])),
                "price": float(positive(order["price"])), "cOID": ref, "outsideRTH": False,
                "listingExchange": contract["exchange"]}

    def whatif(self, order):
        data = self.request("POST", f"/iserver/account/{self.account}/orders/whatif", {"orders": [self.ticket(order, "rad-preview-" + secrets.token_hex(8))]})
        if data.get("error") or data.get("warn"):
            raise Rejected("券商预检有警告，请核实后重试")
        text = data["amount"]["commission"]
        ccy = self.contracts[str(order["conid"])]["currency"]
        match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?) " + re.escape(ccy), text)
        if not match:
            raise Rejected("券商费用无法确认")
        return number(match[1])

    def submit(self, order, ref):
        return self.request("POST", f"/iserver/account/{self.account}/orders", {"orders": [self.ticket(order, ref)]})

    def cancel(self, oid):
        return self.request("DELETE", f"/iserver/account/{self.account}/order/{oid}")

    def reply(self, reply_id, confirmed):
        return self.request("POST", f"/iserver/reply/{reply_id}", {"confirmed": confirmed})

