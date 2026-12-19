"""Synthetic protocol fixtures. Never imported by production code."""
import copy
import time
from rad.risk import Rejected

CONTRACTS = {"100": {"symbol": "TEST", "currency": "USD", "exchange": "NASDAQ", "sec_type": "STK"}}
ORDER = {"conid": "100", "side": "BUY", "quantity": "2", "price": "100", "tif": "DAY"}


class FakeBroker:
    paper = True
    contracts = CONTRACTS

    def __init__(self, clock=time.time):
        self.clock = clock
        self.rows = []
        self.response = [{"order_id": "123", "order_status": "Submitted"}]
        self.submit_calls = 0
        self.fee = "1"
        self.change = None
        self.offline = False
        self.cash = {"NZD": {"settled": "1000", "balance": "1000", "fx_nzd": "1"},
                     "USD": {"settled": "500", "balance": "500", "fx_nzd": "2"}}

    def ready(self):
        if self.offline:
            raise Rejected("测试断线")

    def snapshot(self):
        self.ready()
        return {"authenticated": True, "timestamp": str(self.clock()), "cash": copy.deepcopy(self.cash),
                "positions": {"100": "10"}, "holdings": [{"conid": "100", "symbol": "TEST", "currency": "USD", "quantity": "10", "value_nzd": "2000", "cost_basis_local":"800", "marked_value_local":"1000", "unrealized_pnl_nzd":"150"}],
                "nav_nzd": "4000", "leverage": ".5", "orders": copy.deepcopy(self.rows), "open_orders": [r for r in self.rows if r["active"]],
                "contracts": self.contracts, "max_order_nzd": "5000"}

    def quote(self, conid):
        return {"bid": "99", "ask": "101", "timestamp": str(self.clock())}

    def search(self, symbol):
        return [{"conid":"100",**CONTRACTS['100']}]

    def whatif(self, order):
        if self.change:
            self.change()
        return self.fee

    def submit(self, order, ref):
        self.submit_calls += 1
        self.last_ref = ref
        if isinstance(self.response, Exception):
            raise self.response
        return copy.deepcopy(self.response)

    def orders(self):
        return self.rows

    def cancel(self, oid):
        self.ready()
        self.cancelled = oid
        return {"msg": "Request was submitted"}

    def reply(self, reply_id, confirmed):
        self.ready()
        return [{"order_id": "123", "order_status": "Submitted"}] if confirmed else {"msg": "Order cancelled"}


def history_fixture():
    return {"currency": "NZD", "method": "CASH_ADJUSTED_GAIN", "source": "SYNTHETIC TEST ONLY",
            "portfolio": [{"date": "2026-01-01", "value": "10000", "deposits": "0"},
                          {"date": "2026-02-01", "value": "12500", "deposits": "2000"},
                          {"date": "2026-03-01", "value": "13000", "deposits": "2000"}],
            "benchmarks": [{"id": "sp500", "source": "SYNTHETIC TEST ONLY", "method": "TOTAL_RETURN_NZD",
                            "points": [{"date": "2026-01-01", "value": "100"}, {"date": "2026-02-01", "value": "106"},
                                       {"date": "2026-03-01", "value": "108"}]}]}
