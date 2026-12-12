"""Serialized preview/commit workflow with a durable fence before any broker write."""
import copy
import secrets
import threading
import time
from decimal import Decimal, ROUND_CEILING
from .risk import Rejected, evaluate, positive, number


class Engine:
    def __init__(self, broker, journal, fee_bounds, live_enabled=False, clock=time.time):
        self.broker, self.journal, self.fees = broker, journal, fee_bounds
        self.live_enabled, self.clock = live_enabled, clock
        self.previews = {}
        self.lock = threading.RLock()

    def state(self):
        with self.lock:
            result = self.broker.snapshot()
            result.update({"paper": self.broker.paper, "halted": self.journal.data["halted"],
                           "unresolved": self.journal.unresolved(), "live_enabled": self.live_enabled})
            return result

    def permit(self):
        if not self.broker.paper and not self.live_enabled:
            raise Rejected("实盘尚未启用")
        if self.journal.data["halted"] or self.journal.unresolved():
            raise Rejected("交易已暂停或有待核实提交")

    def normalize(self, raw):
        if set(raw) != {"conid", "side", "quantity", "price", "tif"}:
            raise Rejected("订单字段无效")
        conid = str(raw["conid"])
        if not conid.isdigit() or conid not in self.broker.contracts:
            raise Rejected("请选择已核实证券")
        return {"conid": conid, "side": raw["side"], "quantity": str(positive(raw["quantity"])),
                "price": str(positive(raw["price"])), "tif": raw["tif"]}

    def check(self, order):
        ccy = self.broker.contracts[order["conid"]]["currency"]
        fee = positive(self.fees[ccy])
        # Validate all fields BEFORE any what-if request or ticket coercion.
        initial = self.broker.snapshot()
        evaluate(order, initial, fee, number(self.clock()))
        quote = self.broker.quote(order["conid"])
        mid = (positive(quote["ask"]) + positive(quote["bid"])) / 2
        if abs(positive(order["price"]) / mid - 1) > Decimal(".10"):
            raise Rejected("限价偏离当前行情超过 10%")
        estimate = number(self.broker.whatif(order))
        if estimate < 0 or estimate > fee:
            raise Rejected("预计手续费超过预留上限")
        # What-if can be slow. Re-fetch cash, positions and ALL orders afterwards.
        snapshot = self.broker.snapshot()
        if not 0 <= number(self.clock()) - number(quote["timestamp"]) <= 15:
            raise Rejected("预检期间行情已过期")
        result = evaluate(order, snapshot, fee, number(self.clock()))
        result["estimated_fee"] = str(estimate)
        result["quote"] = quote
        return result

    def preview(self, raw):
        with self.lock:
            self.permit()
            order = self.normalize(raw)
            result = self.check(order)
            token = secrets.token_hex(16)
            self.previews = {k: v for k, v in self.previews.items() if v["expires"] > self.clock()}
            self.previews[token] = {"order": order, "expires": self.clock() + 30, "cost": result}
            return {"token": token, "expires": self.previews[token]["expires"], "order": order,
                    "paper": self.broker.paper, **result}

    def outcome(self, key, response):
        previous = self.journal.data["requests"][key]
        result = copy.deepcopy(previous)
        if isinstance(response, list) and len(response) == 1 and isinstance(response[0], dict):
            row = response[0]
            if row.get("order_id") and str(row["order_id"]).isdigit() and row.get("order_status"):
                result.update(state="accepted", order_id=str(row["order_id"]), status=row["order_status"])
            elif row.get("id") and isinstance(row.get("message"), list):
                result.update(state="warning", reply_id=str(row["id"]), messages=[str(x)[:500] for x in row["message"]])
            else:
                result["state"] = "unknown"
        else:
            # A generic error is not enough proof that no order was placed.
            result["state"] = "unknown"
        self.journal.put(key, result)
        if result["state"] in ("unknown", "warning"):
            self.journal.halt()
        return self.public_result(result)

    @staticmethod
    def public_result(result):
        return {k: v for k, v in result.items() if k in ("state", "order_id", "status", "messages")}

    def submit(self, token, confirmation):
        with self.lock:
            existing = self.journal.data["requests"].get(token)
            if existing:
                return self.public_result(existing)
            self.permit()
            preview = self.previews.get(token)
            if not preview or preview["expires"] < self.clock():
                raise Rejected("预览已过期，请重新预览")
            expected = "确认模拟交易" if self.broker.paper else "确认真实交易"
            if confirmation != expected:
                raise Rejected("请明确确认订单")
            cost = self.check(preview["order"])
            # Do not silently accept an increased NZD cost after confirmation.
            if number(cost["debit_nzd"]) > number(preview["cost"]["debit_nzd"]):
                raise Rejected("换汇成本已变动，请重新预览")
            ref = "rad-" + token
            self.journal.put(token, {"state": "pending", "ref": ref, "order": preview["order"], "time": self.clock()})
            try:
                response = self.broker.submit(preview["order"], ref)
            except Exception:
                self.journal.halt()
                raise Rejected("提交结果未知，已暂停；请对账，勿重复下单") from None
            return self.outcome(token, response)

    def warning(self, token, confirmed):
        with self.lock:
            record = self.journal.data["requests"].get(token)
            if not record or record["state"] != "warning" or type(confirmed) is not bool:
                raise Rejected("没有可确认的券商提示")
            if confirmed:
                # Never resume or auto-accept broker warnings. Check new cash again.
                if self.clock() - record["time"] > 30:
                    raise Rejected("券商提示已过期，请在券商端核实")
                self.check(record["order"])
            pending = copy.deepcopy(record)
            pending["state"] = "pending"
            self.journal.put(token, pending)
            try:
                response = self.broker.reply(record["reply_id"], confirmed)
            except Exception:
                self.journal.halt()
                raise Rejected("提示确认结果未知，请核实券商订单") from None
            if not confirmed and isinstance(response, dict) and response.get("msg") == "Order cancelled":
                pending["state"] = "rejected"
                self.journal.put(token, pending)
                return self.public_result(pending)
            return self.outcome(token, response)

    def cancel(self, oid):
        with self.lock:
            if not self.broker.paper and not self.live_enabled:
                raise Rejected("实盘尚未启用")
            if not str(oid).isdigit():
                raise Rejected("订单编号无效")
            self.broker.ready()
            orders = self.broker.orders()
            if not any(o["id"] == str(oid) and o["active"] for o in orders):
                raise Rejected("没有可撤销的券商挂单")
            # Cancel remains available while halted. A timeout never releases cash.
            try:
                self.broker.cancel(str(oid))
            except Exception:
                self.journal.halt()
                raise Rejected("撤单结果未知；等待券商确认") from None
            return {"state": "cancel_requested", "message": "已申请撤单，券商确认后才能释放资金"}

    def reconcile(self):
        with self.lock:
            self.broker.ready()
            orders = self.broker.orders()
            for key, record in list(self.journal.data["requests"].items()):
                if record["state"] not in ("pending", "unknown", "warning", "accepted") or record.get("reconciled"):
                    continue
                matched = [o for o in orders if o["ref"] == record["ref"]]
                if len(matched) == 1 and (not record.get("order_id") or record["order_id"] == matched[0]["id"]):
                    result = copy.deepcopy(record)
                    result.update(state="accepted", order_id=matched[0]["id"], status=matched[0]["status"])
                    self.journal.put(key, result)
                    if not matched[0]["active"]:
                        # Receipt is not cash settlement. Keep the fence until a
                        # terminal broker observation AND a newer ledger agree.
                        result.setdefault("terminal_seen", str(number(self.clock()).to_integral_value(rounding=ROUND_CEILING)))
                        self.journal.put(key, result)
                        snapshot = self.broker.snapshot()
                        final = [o for o in snapshot["orders"] if o["ref"] == record["ref"] and o["id"] == matched[0]["id"]]
                        if len(final) == 1 and not final[0]["active"] and number(snapshot["timestamp"]) >= number(result["terminal_seen"]):
                            result["reconciled"] = True
                            self.journal.put(key, result)
            return {"unresolved": self.journal.unresolved(), "halted": self.journal.data["halted"]}

    def halt(self, value):
        with self.lock:
            if type(value) is not bool:
                raise Rejected("暂停参数无效")
            if not value:
                self.broker.ready()
                if self.journal.unresolved():
                    raise Rejected("还有未知提交，请先对账")
            self.journal.halt(value)
            return {"halted": value}
