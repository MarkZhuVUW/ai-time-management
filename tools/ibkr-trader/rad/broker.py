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
from .account_identity import valid_account_id, paper_account_id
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
STRATEGY_LISTING_EXCHANGES = {"NASDAQ.NMS"}


class UnconfiguredBroker:
    """A deployable empty shell, with no broker transport or fabricated account."""
    configured = False
    account = None
    paper = False
    strategy_execution_enabled = False
    contracts = {}

    def execution_enabled(self, mode):
        return False

    def unavailable(self, *args, **kwargs):
        raise Rejected("尚未配置券商账户；账户数据和交易不可用")

    request = ready = snapshot = search = quote = orders = unavailable
    whatif = submit = reply = cancel = unavailable


class Broker:
    def __init__(self, request, account, contracts, max_order_nzd="10000", clock=time.time,
                 strategy_execution_enabled=False):
        if not valid_account_id(account):
            raise Rejected("请在私有配置中指定单一账户")
        if type(strategy_execution_enabled) is not bool:
            raise Rejected("策略执行开关无效")
        if strategy_execution_enabled and not paper_account_id(account):
            raise Rejected("策略执行仅允许 Paper Trading 账户")
        self.request, self.account, self.contracts = request, account, contracts
        self.max_order = str(positive(max_order_nzd))
        self.clock = clock
        self.strategy_execution_enabled = strategy_execution_enabled

    @property
    def paper(self):
        return paper_account_id(self.account)

    def execution_enabled(self, mode):
        # The Web API runtime remains Paper-only; live execution is only
        # available through the attended Gateway (TWS) path with its own
        # private opt-in.
        return mode == "PAPER" and self.paper and self.strategy_execution_enabled is True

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
                try:broker_avg_cost=str(positive(row.get("avgCost"))) if row.get("assetClass")=="STK" or row.get("secType")=="STK" else None
                except Rejected:broker_avg_cost=None
                holdings.append({"conid": key, "symbol": row.get("contractDesc", key), "currency": ccy,"broker_avg_cost":broker_avg_cost,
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

    def strategy_contract(self, symbol, currency):
        if not self.strategy_execution_enabled or not self.paper:
            raise Rejected("Paper 策略合约核实尚未启用")
        if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
            raise Rejected("策略币种无效")
        matches = [item for item in self.search(symbol) if item["currency"] == currency]
        if len(matches) != 1:
            raise Rejected("策略证券未能唯一匹配")
        conid = matches[0]["conid"]
        rows = self.request("GET", "/iserver/secdef/info?" + urlencode({"conid": conid, "sectype": "STK"}))
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise Rejected("策略证券详情无法唯一核实")
        row = rows[0]
        resolved_conid = str(row.get("conid", row.get("con_id", "")))
        resolved_symbol = row.get("ticker", row.get("symbol"))
        security_type = row.get("secType", row.get("instrument_type"))
        listing_exchange = row.get("listingExchange", row.get("listing_exchange"))
        if (resolved_conid != conid or resolved_symbol != symbol or security_type != "STK"
                or row.get("currency") != currency or listing_exchange not in STRATEGY_LISTING_EXCHANGES):
            raise Rejected("目前仅支持已核实的 Nasdaq NMS 普通股")
        return {
            "conid": conid,
            "symbol": symbol,
            "currency": currency,
            "exchange": matches[0]["exchange"],
            "listing_exchange": listing_exchange,
            "sec_type": "STK",
        }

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

    def strategy_ticket(self, order):
        if not self.strategy_execution_enabled or not self.paper:
            raise Rejected("Paper 策略执行尚未启用")
        if not isinstance(order, dict) or set(order) != {
            "order_ref", "conid", "symbol", "currency", "listing_exchange",
            "side", "order_type", "tif", "quantity"
        }:
            raise Rejected("策略订单字段无效")
        conid = order["conid"]
        if not isinstance(conid, str) or not re.fullmatch(r"\d{1,15}", conid) or conid not in self.contracts:
            raise Rejected("策略证券尚未核实")
        contract = self.contracts[conid]
        if (contract.get("sec_type") != "STK" or contract.get("symbol") != order["symbol"]
                or contract.get("currency") != order["currency"]
                or order["listing_exchange"] not in STRATEGY_LISTING_EXCHANGES):
            raise Rejected("策略订单合约、代码或币种不匹配")
        if not isinstance(order["order_ref"], str) or not re.fullmatch(
            r"rad-strat-[a-f0-9]{40}", order["order_ref"]
        ):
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
        return {
            "acctId": self.account,
            "conid": int(conid),
            "secType": "STK",
            "orderType": order["order_type"],
            "side": order["side"],
            "tif": order["tif"],
            "quantity": int(quantity),
            "cOID": order["order_ref"],
            "outsideRTH": False,
            "listingExchange": order["listing_exchange"],
        }

    def submit_strategy_order(self, order):
        ticket = self.strategy_ticket(order)
        return self.request(
            "POST", f"/iserver/account/{self.account}/orders", {"orders": [ticket]}
        )

    def cancel_strategy_order(self, order_id):
        if (not self.strategy_execution_enabled or not self.paper
                or not isinstance(order_id, str) or not re.fullmatch(r"\d{1,20}", order_id)):
            raise Rejected("Paper 策略订单编号无效")
        return self.request("DELETE", f"/iserver/account/{self.account}/order/{order_id}")

    def strategy_trades(self):
        if not self.strategy_execution_enabled or not self.paper:
            raise Rejected("Paper 策略成交读取尚未启用")
        rows = self.request("GET", "/iserver/account/trades?days=7")
        if not isinstance(rows, list) or len(rows) > 10_000:
            raise Rejected("券商成交窗口无效")
        result = []
        for row in rows:
            if not isinstance(row, dict):
                raise Rejected("券商成交记录无效")
            account = row.get("account")
            account_code = row.get("accountCode", account)
            if account != self.account or account_code != self.account:
                raise Rejected("券商成交账户不匹配")
            ref = row.get("order_ref")
            if not isinstance(ref, str) or not ref.startswith("rad-strat-"):
                continue
            conid = str(row.get("conid", ""))
            contract = self.contracts.get(conid)
            side = {"B": "BUY", "S": "SELL"}.get(row.get("side"))
            if (not re.fullmatch(r"rad-strat-[a-f0-9]{40}", ref) or contract is None
                    or row.get("sec_type") != "STK" or str(row.get("symbol")) != contract.get("symbol")
                    or side is None):
                raise Rejected("券商策略成交与已核实合约不匹配")
            execution_id = row.get("execution_id")
            if not isinstance(execution_id, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", execution_id):
                raise Rejected("券商成交编号无效")
            size = positive(row.get("size"))
            if size != size.to_integral_value() or size > 1_000_000:
                raise Rejected("策略成交数量无效")
            executed_at = number(row.get("trade_time_r")) / 1000
            if executed_at <= 0 or executed_at > self.clock() + 60:
                raise Rejected("策略成交时间无效")
            commission = number(row.get("commission"))
            if commission < 0:
                raise Rejected("策略成交费用无效")
            result.append({
                "execution_id": execution_id,
                "order_ref": ref,
                "conid": conid,
                "side": side,
                "quantity": int(size),
                "price": str(positive(row.get("price"))),
                "commission": str(commission),
                "currency": contract["currency"],
                "executed_at": str(executed_at),
            })
        return result

    def cancel(self, oid):
        return self.request("DELETE", f"/iserver/account/{self.account}/order/{oid}")

    def reply(self, reply_id, confirmed):
        return self.request("POST", f"/iserver/reply/{reply_id}", {"confirmed": confirmed})

