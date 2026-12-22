"""Fail-closed scheduler and reconciliation for overnight strategies.

The mode (PAPER or LIVE) is bound to the logged-in account and to a
separate private-config opt-in per mode; execution is off by default.
"""
import threading
import time
from contextlib import contextmanager
from datetime import datetime

from .risk import Rejected, number
from .strategy_accounting import net_allocated_capital
from .strategy_calendar import (CALENDAR_START, CALENDAR_END, entry_exit_day,
                                next_exit_day, strategy_days, window_state)
from .strategy_valuation import record_valuation
from .us_calendar import NY, regular_end, trading_day


_ACTIVE_STATES = {"Submitted", "PreSubmitted", "PendingSubmit", "PendingCancel"}
_CANCELLED_STATES = {"Cancelled", "Canceled", "ApiCancelled"}


class StrategyRunner:
    def __init__(self, store, broker, scope, clock=time.time, interval=15, mode=None):
        if mode is None:
            mode = "PAPER" if getattr(broker, "paper", False) is True else "LIVE"
        if mode not in ("PAPER", "LIVE"):
            raise Rejected("策略交易模式无效")
        account = getattr(broker, "account", None)
        if isinstance(account, str) and account:
            account_mode = "PAPER" if account.startswith("DU") else "LIVE"
            if account_mode != mode:
                raise Rejected("策略调度器模式与登录账户不匹配")
        enabled = getattr(broker, "execution_enabled", None)
        if callable(enabled):
            allowed = enabled(mode) is True
        else:
            allowed = (mode == "PAPER" and getattr(broker, "paper", False) is True
                       and getattr(broker, "strategy_execution_enabled", False) is True)
        if not allowed:
            raise Rejected("策略调度器只允许私有配置明确启用的账户")
        self.store, self.broker, self.scope, self.mode = store, broker, scope, mode
        self.clock, self.interval = clock, interval
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self._reconciled = False
        self._lag_streak = 0
        self._recovery_since = None
        self._reconcile_stage = "broker_ready"
        self._operation_stage = "strategy"
        self._lock = threading.Lock()
        self._strategy_contracts = {}
        self._valued = {}

    @contextmanager
    def serialized(self):
        with self._lock:
            yield

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._wake.clear()
        self._thread = threading.Thread(target=self._run, name="strategy-runner", daemon=True)
        self._thread.start()

    def stop(self, timeout=15):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout)
            if self._thread.is_alive():
                raise Rejected("策略调度器未能及时停止")

    def _run(self):
        while not self._stop.is_set():
            self._wake.clear()
            if self._stop.is_set():break
            delay=self.interval
            try:
                self.run_once()
            except Exception as error:
                from .eventlog import event
                event("strategy_runner", outcome="tick_failed", error_type=type(error).__name__)
                # Repeated native 321 requests pile up Gateway warning dialogs.
                # Explicit owner resume still runs immediately, outside this loop.
                if getattr(error,"code",None)=="gateway_api_read_only":
                    delay=max(delay,120)
            if self._stop.is_set():break
            self._wake.wait(delay)

    _TRANSIENT_READ_CODES = frozenset({
        "broker_disconnected", "broker_upstream_unavailable", "sdk_connect_failed",
        "handshake_timeout", "account_auth_timeout", "account_download_timeout",
        "broker_callback_timeout", "connection_timeout", "summary_timeout",
        "broker_session_recovering",
    })
    _RECOVERY_GRACE_SECONDS = 300
    # A normal Paper gateway maintenance window can last over an hour.
    # Keep existing enabled intents suspended, not halted, during a known
    # read-only outage. Live retains its existing, shorter fail-closed limit.
    _PAPER_RECOVERY_GRACE_SECONDS = 90 * 60

    @property
    def recovery_pending(self):
        return self._recovery_since is not None

    def reconcile(self, *, background=False):
        try:
            result = self._reconcile()
            self._recovery_since = None
            return result
        except Exception as error:
            self._reconciled = False
            raw = getattr(error, "code", None)
            code = raw if isinstance(raw, str) and raw in (
                self._TRANSIENT_READ_CODES | {"gateway_api_read_only", "broker_identity_changed"}
            ) else "unknown"
            from .eventlog import event
            halted = self.store.control_state(self.scope)["global_halt"]
            # No order can be submitted while a read is incomplete. A short,
            # classified connection interruption with no unresolved orders
            # need not turn every enabled strategy into a permanent stop.
            # Unknown/identity/permission errors and ambiguous orders fail closed.
            if (background and not halted and code in self._TRANSIENT_READ_CODES
                    and not self.store.orders_for_scope(self.scope, unresolved_only=True)):
                now = self.clock()
                if self._recovery_since is None:
                    self._recovery_since = now
                grace = (self._PAPER_RECOVERY_GRACE_SECONDS if self.mode == "PAPER"
                         else self._RECOVERY_GRACE_SECONDS)
                if 0 <= now - self._recovery_since < grace:
                    event("strategy_runner", outcome="reconnecting", code=code, stage=self._reconcile_stage)
                    raise
            self._recovery_since = None
            event("strategy_runner", outcome="reconcile_failed", code=code, stage=self._reconcile_stage)
            if not halted:
                reason = {
                    "broker_disconnected": "broker_disconnected",
                    "gateway_api_read_only": "gateway_api_read_only",
                    "sdk_connect_failed": "broker_connection_failed",
                    "broker_upstream_unavailable": "broker_connection_failed",
                    "broker_callback_timeout": "broker_connection_failed",
                    "broker_session_recovering": "broker_connection_failed",
                }.get(code, "broker_connection_failed" if code in self._TRANSIENT_READ_CODES else "reconciliation_error")
                self.store.set_global_halt(self.scope, True, mode=self.mode, reason=reason)
            raise

    def _reconcile(self):
        """Reconcile every local intent against broker orders and seven-day executions."""
        self._reconcile_stage = "broker_ready"
        self.broker.ready()
        self._reconcile_stage = "open_orders"
        broker_orders = self.broker.orders()
        self._reconcile_stage = "contracts"
        local_orders = self.store.orders_for_scope(self.scope, unresolved_only=False)
        for order in local_orders:
            conid = order["conid"]
            if (order["status"] not in {
                    "INTENT", "SUBMISSION_UNKNOWN", "ACCEPTED", "PARTIALLY_FILLED",
                    "CANCEL_PENDING",
                } and order["created_at"] < self.clock() - 8 * 86400):
                continue
            if conid in self._strategy_contracts:
                continue
            contract = self.broker.strategy_contract(order["symbol"], order["currency"])
            if (contract["conid"] != conid or contract["symbol"] != order["symbol"]
                    or contract["currency"] != order["currency"]
                    or contract["listing_exchange"] != order["listing_exchange"]):
                raise Rejected("策略订单证券与当前已核实合约不匹配")
            self._strategy_contracts[conid] = contract
        self._reconcile_stage = "executions"
        trades = self.broker.strategy_trades()
        self._reconcile_stage = "ledger"
        local_by_ref = {row["order_ref"]: row for row in local_orders}
        broker_by_ref = {}
        for row in broker_orders:
            ref = row.get("ref", "")
            if isinstance(ref, str) and ref.startswith("rad-strat-"):
                broker_by_ref.setdefault(ref, []).append(row)
        fills_by_ref = {}
        for fill in trades:
            fills_by_ref.setdefault(fill["order_ref"], []).append(fill)
        healthy = all(ref in local_by_ref for ref in fills_by_ref)
        lagging_only = healthy
        for ref, matches in broker_by_ref.items():
            if ref not in local_by_ref or len(matches) != 1:
                healthy = False
                lagging_only = False
        for local in local_orders:
            ref = local["order_ref"]
            if ref in fills_by_ref:
                for fill in fills_by_ref[ref]:
                    self.store.record_fill(
                        self.scope, ref, fill["execution_id"], fill["conid"], fill["side"],
                        fill["quantity"], fill["price"], fill["commission"], fill["currency"],
                        fill["executed_at"],
                    )
                local = next(
                    row for row in self.store.orders_for_scope(self.scope)
                    if row["order_ref"] == ref
                )
            matches = broker_by_ref.get(ref, [])
            if len(matches) > 1:
                healthy = False
                lagging_only = False
                continue
            if matches:
                remote = matches[0]
                if (str(remote.get("symbol", "")) != local["symbol"]
                        or str(remote.get("side", "")).upper() != local["side"]
                        or number(remote.get("quantity", 0)) != local["quantity"]):
                    healthy = False
                    lagging_only = False
                    continue
                broker_id = str(remote.get("id", ""))
                if not broker_id.isdigit():
                    healthy = False
                    lagging_only = False
                    continue
                try:
                    remote_filled = number(remote.get("filled", "0"))
                except Rejected:
                    healthy = False
                    lagging_only = False
                    continue
                if remote_filled != local["filled_quantity"]:
                    healthy = False
                    continue
                status = str(remote.get("status", ""))
                if status in _ACTIVE_STATES or status in {"ApiPending", "PendingSubmit"}:
                    if local["status"] in {"FILLED", "CANCELLED", "REJECTED"}:
                        healthy = False
                        lagging_only = False
                    elif local["status"] in {"INTENT", "SUBMISSION_UNKNOWN"}:
                        self.store.update_order(self.scope, ref, "ACCEPTED", broker_id)
                elif status in _CANCELLED_STATES or status == "Inactive":
                    # Inactive is IB's terminal rejected/held state; without
                    # mapping it, reconciliation can never turn healthy.
                    terminal = "CANCELLED" if status in _CANCELLED_STATES else "REJECTED"
                    if local["status"] in {"FILLED", "REJECTED", "CANCELLED"} and terminal != local["status"]:
                        healthy = False
                        lagging_only = False
                    elif local["status"] in {"INTENT", "SUBMISSION_UNKNOWN", "ACCEPTED",
                                            "PARTIALLY_FILLED", "CANCEL_PENDING"}:
                        if local["status"] in {"INTENT", "SUBMISSION_UNKNOWN"}:
                            self.store.update_order(self.scope, ref, "ACCEPTED", broker_id)
                        self.store.update_order(self.scope, ref, terminal, broker_id)
                elif status == "Filled":
                    if remote_filled != local["quantity"] or local["status"] != "FILLED":
                        # Executions may lag orderStatus: lagging, not structural.
                        healthy = False
                else:
                    healthy = False
                    lagging_only = False
            elif local["status"] in {"INTENT", "SUBMISSION_UNKNOWN", "ACCEPTED",
                                     "PARTIALLY_FILLED", "CANCEL_PENDING"}:
                # An intent without broker evidence may already have reached IBKR.
                if local["status"] == "INTENT":
                    self.store.update_order(self.scope, ref, "SUBMISSION_UNKNOWN")
                healthy = False
                lagging_only = False
        # Post-fill cash breach: a gap fill beyond the pre-trade estimate
        # must terminate all strategies, never sit silently negative.
        for strategy in self.store.list(self.scope, include_archived=True):
            if number(self.store.cash_balance(self.scope, strategy["id"])) < 0:
                self.store.terminate_all(
                    self.scope, mode=self.mode, reason="post_fill_cash_breach")
                healthy = False
                lagging_only = False
                break
        if healthy:
            self._lag_streak = 0
        elif lagging_only and self._lag_streak < 2:
            # Filled-qty/execution lag: block this tick, halt only if the
            # mismatch persists across consecutive reconciliations.
            self._lag_streak += 1
        elif not self.store.control_state(self.scope)["global_halt"]:
            self.store.set_global_halt(self.scope, True, mode=self.mode, reason="reconciliation_mismatch")
        self._reconciled = healthy
        return healthy

    def _snapshot(self):
        strategy_snapshot = getattr(self.broker, "strategy_snapshot", None)
        return strategy_snapshot() if callable(strategy_snapshot) else self.broker.snapshot()

    def _owned_quantity(self, conid):
        return sum(
            (number(item["quantity"]) for item in self.store.positions(self.scope)
             if item["conid"] == conid),
            number(0),
        )

    def _position_matches(self, snapshot, conid):
        broker_quantity = number(snapshot["positions"].get(conid, "0"))
        return broker_quantity == self._owned_quantity(conid)

    def _unknown_open_orders(self, snapshot):
        local_refs = {row["order_ref"]
                      for row in self.store.orders_for_scope(self.scope)}
        return [row for row in snapshot.get("open_orders") or []
                if row.get("ref") not in local_refs]

    def verify_strategy(self, strategy_id):
        strategy = next(
            (row for row in self.store.list(self.scope) if row["id"] == strategy_id), None
        )
        if strategy is None:
            raise Rejected("找不到策略")
        contract = self.broker.strategy_contract(strategy["symbol"], strategy["currency"])
        snapshot = self._snapshot()
        unknown_orders = self._unknown_open_orders(snapshot)
        if unknown_orders or not self._position_matches(snapshot, contract["conid"]):
            self.store.set_global_halt(self.scope, True, mode=self.mode,
                                       reason="open_orders_mismatch" if unknown_orders else "position_mismatch")
            raise Rejected("账户订单或持仓尚未完成核对；已触发全局停止")
        return True

    def verify_all(self):
        self.broker.ready()
        snapshot = self._snapshot()
        if self._unknown_open_orders(snapshot):
            raise Rejected("账户存在未完成订单，不能清除全局停止")
        for strategy in self.store.list(self.scope):
            contract = self.broker.strategy_contract(strategy["symbol"], strategy["currency"])
            if not self._position_matches(snapshot, contract["conid"]):
                self.store.set_global_halt(self.scope, True, mode=self.mode, reason="position_mismatch")
                raise Rejected("券商持仓与策略账本不一致；全局停止保持启用")
        return True

    def _verify_global_start(self, confirmation):
        # Exact explicit Paper resume may restore only the native
        # simulator setting wiped by a clean re-login. Never do this
        # in background ticks, for Live, or with an invalid phrase.
        try:
            healthy=self.reconcile()
        except Rejected as error:
            configure=getattr(self.broker,"configure_paper_api",None)
            if (self.mode!="PAPER" or confirmation!="RESUME PAPER STRATEGIES"
                    or getattr(error,"code",None)!="gateway_api_read_only"
                    or not self.store.control_state(self.scope)["global_halt"]
                    or not callable(configure) or configure() is not True):
                raise
            healthy=self.reconcile()
        if not healthy:
            raise Rejected("券商对账未完成，不能清除全局停止")
        self.verify_all()

    def set_global_halt(self, halted, confirmation=None):
        with self.serialized():
            if not halted:
                self._verify_global_start(confirmation)
            state = self.store.set_global_halt(self.scope, halted, confirmation, mode=self.mode, reason="manual_stop")
            if not halted:
                self._wake.set()
            if halted:
                healthy = self.reconcile()
                self.cancel_strategy_entries()
                if not healthy:
                    raise Rejected("全局停止已启用；券商订单仍待核对")
            return state

    def transition_strategy(self, strategy_id, action):
        with self.serialized():
            if action == "START":
                item = next((row for row in self.store.list(self.scope) if row["id"] == strategy_id), None)
                if item is None or item["status"] not in {"DISABLED", "PAUSED", "HALTED"}:
                    raise Rejected("Strategy is not eligible to start")
                if self.store.control_state(self.scope)["global_halt"]:
                    self._verify_global_start(self.store.RESUME_CONFIRMATIONS[self.mode])
                else:
                    if not self.reconcile():
                        raise Rejected("Broker reconciliation is incomplete; strategy remains stopped")
                    self.verify_strategy(strategy_id)
                result = self.store.transition_strategy(
                    self.scope, strategy_id, "ENABLE" if item["status"] == "DISABLED" else "RESUME",
                    reconciled_start=True,
                )
                self._wake.set()
                return result
            if action in {"ENABLE", "RESUME"}:
                if not self.reconcile():
                    raise Rejected("券商对账未完成，不能启动策略")
                self.verify_strategy(strategy_id)
            result = self.store.transition_strategy(self.scope, strategy_id, action)
            if action in {"PAUSE", "HALT"}:
                healthy = self.reconcile()
                self.cancel_strategy_entries(strategy_id)
                if not healthy:
                    raise Rejected("策略已停止新入场；券商订单仍待核对")
            return result

    def cancel_strategy_entries(self, strategy_id=None):
        orders = {str(row["id"]): row for row in self.broker.orders()}
        for local in self.store.orders_for_scope(self.scope, unresolved_only=True):
            if (local["action"] != "ENTRY"
                    or (strategy_id is not None and local["strategy_id"] != strategy_id)
                    or local["status"] not in {"ACCEPTED", "PARTIALLY_FILLED"}
                    or not local["broker_order_id"]):
                continue
            remote = orders.get(local["broker_order_id"])
            if remote is None or not remote.get("active"):
                continue
            if remote.get("ref") != local["order_ref"]:
                raise Rejected("券商订单引用不匹配，不能撤单")
            self.store.update_order(
                self.scope, local["order_ref"], "CANCEL_PENDING", local["broker_order_id"]
            )
            self.broker.cancel_strategy_order(local["broker_order_id"])

    def _cancel_active_strategy_orders(self):
        self.cancel_strategy_entries()

    # --- Pre-trade leverage/cash guard (mandatory, fail closed) ---
    # No strategy order may use margin under any circumstance. Estimated
    # full cost (quantity x price estimate with gap reserve + commission
    # reserve + pending strategy orders' reserved cost) must fit within
    # min(available settled cash, allocated strategy capital, order cap).
    # Buying power is never consulted. Stale/missing data blocks submission;
    # exceeding the cash limit terminates ALL strategies in this scope.
    _MAX_DATA_AGE = 15

    def _terminate_all(self, reason="leverage_limit"):
        self.store.terminate_all(self.scope, mode=self.mode, reason=reason)
        try:
            orders = {str(row["id"]): row for row in self.broker.orders()}
            for local in self.store.orders_for_scope(self.scope, unresolved_only=True):
                if local["status"] not in {"ACCEPTED", "PARTIALLY_FILLED"} or not local["broker_order_id"]:
                    continue
                remote = orders.get(local["broker_order_id"])
                if not remote or not remote.get("active") or remote.get("ref") != local["order_ref"]:
                    continue
                self.store.update_order(self.scope, local["order_ref"],
                                        "CANCEL_PENDING", local["broker_order_id"])
                self.broker.cancel_strategy_order(local["broker_order_id"])
        except Exception:
            pass  # halt + disable already persisted; cancellation is best-effort
        raise Rejected("策略订单将超过可用现金/分配资本，已终止全部策略；禁止使用杠杆")

    def _fresh(self, stamp, label):
        try:
            age = self.clock() - float(number(stamp))
        except Exception:
            raise Rejected(f"{label}数据无法核实，策略订单已阻止") from None
        if not 0 <= age <= self._MAX_DATA_AGE:
            raise Rejected(f"{label}数据已过期，策略订单已阻止")

    @staticmethod
    def _commission_reserve(quantity):
        return number(1) + number(quantity) * number("0.01")

    def _allocation(self, strategy, strategy_cash):
        if strategy["reinvest_profits"]:
            return strategy_cash
        events = self.store.financial_state(
            self.scope, strategy["id"])["capital_events"]
        return min(strategy_cash, net_allocated_capital(events))

    def _pre_trade_check(self, strategy, action, contract, quantity):
        quantity = int(quantity)
        if quantity < 1:
            raise Rejected("策略订单数量无效")
        if action == "ENTRY":
            # Fees alone are a conservative lower bound on any buy's cost.
            # An impossible allocation must trip the CAP even if the exchange
            # is closed or a quote is temporarily unavailable.
            strategy_cash = number(self.store.cash_balance(self.scope, strategy["id"]))
            allocation = self._allocation(strategy, strategy_cash)
            if self._commission_reserve(quantity) >= allocation:
                self._terminate_all("cash_limit_exceeded")
        snapshot = self._snapshot()
        self._fresh(snapshot.get("timestamp"), "账户现金")
        if action == "EXIT":
            owned = number(self.store.position(self.scope, strategy["id"])["quantity"])
            broker_qty = number(snapshot.get("positions", {}).get(contract["conid"], "0"))
            if number(quantity) > owned or number(quantity) > broker_qty:
                self._terminate_all("short_sale_attempt")
            return
        if action != "ENTRY":
            raise Rejected("策略订单类型无效")
        quote = self.broker.quote(contract["conid"])
        self._fresh(quote.get("timestamp"), "行情")
        self._fresh(snapshot.get("timestamp"), "账户现金")
        try:
            ask = number(quote["ask"])
        except Exception:
            raise Rejected("行情价格无法核实，策略订单已阻止") from None
        if ask <= 0:
            raise Rejected("行情价格无法核实，策略订单已阻止")
        currency = strategy["currency"]
        cash_row = snapshot.get("cash", {}).get(currency)
        if not isinstance(cash_row, dict):
            raise Rejected("可用现金数据缺失，策略订单已阻止")
        try:
            settled = number(cash_row["settled"])
            balance = number(cash_row["balance"])
            fx = number(cash_row["fx_nzd"])
            order_cap = number(snapshot["max_order_nzd"]) / fx
        except Exception:
            raise Rejected("可用现金数据无法核实，策略订单已阻止") from None
        if fx <= 0:
            raise Rejected("汇率数据无法核实，策略订单已阻止")
        # Available cash only: settled and balance, never buying power/margin.
        available = min(settled, balance)
        strategy_cash = number(self.store.cash_balance(self.scope, strategy["id"]))
        allocation = self._allocation(strategy, strategy_cash)
        # Reserve cost of every other pending strategy buy in this scope.
        reserved = number(0)
        for local in self.store.orders_for_scope(self.scope, unresolved_only=True):
            if local["action"] != "ENTRY" or local["status"] not in {
                    "INTENT", "SUBMISSION_UNKNOWN", "ACCEPTED", "PARTIALLY_FILLED", "CANCEL_PENDING"}:
                continue
            pending_qty = number(local["quantity"]) - number(local["filled_quantity"])
            if pending_qty <= 0:
                continue
            if local.get("estimated_price") is not None:
                estimate = number(local["estimated_price"])
            elif local["currency"] == currency and local["conid"] == contract["conid"]:
                estimate = ask
            else:
                raise Rejected("待处理订单价格无法核实，策略订单已阻止")
            if estimate <= 0:
                raise Rejected("待处理订单价格无法核实，策略订单已阻止")
            if local["currency"] != currency:
                other = snapshot.get("cash", {}).get(local["currency"])
                if not isinstance(other, dict) or other.get("fx_nzd") is None:
                    raise Rejected("待处理订单币种汇率无法核实，策略订单已阻止")
                other_fx = number(other["fx_nzd"])
                if other_fx <= 0:
                    raise Rejected("待处理订单币种汇率无法核实，策略订单已阻止")
                reserved += (pending_qty * estimate * number("1.05")
                             + self._commission_reserve(pending_qty)) * other_fx / fx
            else:
                reserved += pending_qty * estimate * number("1.05") + self._commission_reserve(pending_qty)
        own = quantity * ask * number("1.05") + self._commission_reserve(quantity)
        # Own order must fit this strategy's allocation/order cap; own +
        # other pending strategy buys must fit actual account cash. Counting
        # other strategies' reservations against this allocation would make
        # multi-strategy same-day entry impossible.
        if own > min(allocation, order_cap) or own + reserved > available:
            self._terminate_all("cash_limit_exceeded")
        return ask

    def run_once(self):
        with self.serialized():
            healthy = self.reconcile(background=True)
            control = self.store.control_state(self.scope)
            if control["global_halt"]:
                self._cancel_active_strategy_orders()
            else:
                strategies = {
                    item["id"]: item["status"] for item in self.store.list(self.scope)
                }
                for strategy_id, status in strategies.items():
                    if status != "ENABLED":
                        self.cancel_strategy_entries(strategy_id)
            if not healthy or not self._reconciled:
                return
            now = float(self.clock())
            local_time = datetime.fromtimestamp(now, NY)
            current = local_time.date()
            strategies = self.store.list(self.scope)
            if (CALENDAR_START <= current <= CALENDAR_END and trading_day(current)
                    and local_time.hour == regular_end(current)
                    and local_time.minute >= 5 and not self._stop.is_set()):
                self._capture_close(strategies, current, now)
            for strategy in strategies:
                if self._stop.is_set():
                    return
                try:
                    self._operation_stage = "strategy"
                    if any(
                        row["strategy_id"] == strategy["id"]
                        for row in self.store.orders_for_scope(self.scope, unresolved_only=True)
                    ):
                        continue
                    position = self.store.position(self.scope, strategy["id"])
                    if number(position["quantity"]) > 0:
                        target_day = next_exit_day(datetime.strptime(position["entry_date"], "%Y-%m-%d").date())
                        while target_day < current:
                            target_day = next_exit_day(target_day)
                        if target_day == current and window_state("EXIT", current, now) == "READY":
                            self._run_exit(strategy, position, current, now)
                    elif strategy["status"] == "ENABLED" and not control["global_halt"]:
                        if current.strftime("%A").upper() in strategy_days(strategy):
                            if window_state("ENTRY", current, now) == "READY":
                                try:
                                    entry_exit_day(current, strategy["hold_over_weekend"])
                                except Rejected:
                                    continue
                                self._run_entry(strategy, current, now)
                except Rejected as error:
                    # One broken strategy must not starve other strategies'
                    # entries/exits in the same window.
                    from .eventlog import event
                    raw = getattr(error, "code", None)
                    code = raw if isinstance(raw, str) and raw in (
                        self._TRANSIENT_READ_CODES | {"gateway_api_read_only", "broker_identity_changed",
                                                      "broker_login_required"}
                    ) else "unknown"
                    event("strategy_runner", outcome="strategy_tick_failed",
                          error_type=type(error).__name__, code=code, stage=self._operation_stage)

    def _capture_close(self, strategies, day, now):
        """One valuation per tick after close, never in a submission window."""
        pending = {o["strategy_id"] for o in self.store.orders_for_scope(
            self.scope, unresolved_only=True)}
        self._valued = {key: state for key, state in self._valued.items() if state[0] == day}
        for item in strategies:
            key = item["id"]
            previous = self._valued.get(key)
            if key in pending or (previous and previous[1] == item["updated_at"] and now < previous[2]):
                continue
            try:
                record_valuation(self.store, self.scope, key, self.broker, self.clock)
            except (Rejected, OSError):
                from .eventlog import event
                event("strategy_runner", outcome="valuation_unavailable")
                self._valued[key] = (day, item["updated_at"], now + 300)
            else:
                self._valued[key] = (day, item["updated_at"], float("inf"))
            break

    def _preflight(self, strategy, action, conid):
        snapshot = self._snapshot()
        if not self._position_matches(snapshot, conid):
            self.store.set_global_halt(self.scope, True, mode=self.mode, reason="position_mismatch")
            raise Rejected("券商持仓与策略账本不一致；已触发全局停止")
        if self._unknown_open_orders(snapshot):
            raise Rejected("账户存在未完成订单，策略订单暂缓")
        return snapshot

    def _run_entry(self, strategy, day, now):
        self._operation_stage = "entry_contract"
        contract = self.broker.strategy_contract(strategy["symbol"], strategy["currency"])
        self._strategy_contracts[contract["conid"]] = contract
        conid = contract["conid"]
        self._operation_stage = "entry_preflight"
        snapshot = self._preflight(strategy, "ENTRY", conid)
        self._operation_stage = "entry_quote"
        quote = self.broker.quote(conid)
        self._operation_stage = "entry_cash"
        currency_cash = snapshot["cash"].get(strategy["currency"])
        if not isinstance(currency_cash, dict):
            raise Rejected("可用现金数据缺失，策略订单已阻止")
        cash = min(number(currency_cash["settled"]), number(currency_cash["balance"]))
        strategy_cash = number(self.store.cash_balance(self.scope, strategy["id"]))
        allocation = self._allocation(strategy, strategy_cash)
        order_cap = number(snapshot["max_order_nzd"]) / number(currency_cash["fx_nzd"])
        budget = min(cash, allocation, order_cap)
        # A 5% gap reserve reduces, but cannot eliminate, market-on-close slippage risk.
        quantity = int((budget - number(1)) / (number(quote["ask"]) * number("1.05") + number("0.01")))
        if quantity < 1:
            from .eventlog import event
            event("strategy_runner", outcome="entry_skipped", stage="entry_cash", code="insufficient_cash_for_share")
            return
        self._submit(strategy, day, "ENTRY", contract, quantity)

    def _run_exit(self, strategy, position, day, now):
        self._operation_stage = "exit_contract"
        contract = self.broker.strategy_contract(strategy["symbol"], strategy["currency"])
        self._strategy_contracts[contract["conid"]] = contract
        if contract["conid"] != position["conid"]:
            self.store.set_global_halt(self.scope, True, mode=self.mode, reason="contract_mismatch")
            raise Rejected("策略持仓与当前证券合约不匹配；已触发全局停止")
        self._operation_stage = "exit_preflight"
        self._preflight(strategy, "EXIT", contract["conid"])
        self._submit(strategy, day, "EXIT", contract, int(number(position["quantity"])))

    def _submit(self, strategy, day, action, contract, quantity):
        self._operation_stage = "pre_trade_guard"
        estimate = self._pre_trade_check(strategy, action, contract, quantity)
        # Slow broker reads can cross the auction deadline or a logout.
        if self._stop.is_set() or window_state(action, day, self.clock()) != "READY":
            raise Rejected("策略已停止或订单已错过提交时间")
        self._operation_stage = "order_intent"
        intent = self.store.begin_order(
            self.scope, strategy["id"], day.isoformat(), action, contract["conid"],
            contract["listing_exchange"], quantity, mode=self.mode,
            estimated_price=str(estimate) if estimate else None,
        )
        if not intent["created"]:
            return
        order = intent["order"]
        request = {
            "order_ref": order["order_ref"], "conid": order["conid"],
            "symbol": order["symbol"], "currency": order["currency"],
            "listing_exchange": order["listing_exchange"], "side": order["side"],
            "order_type": order["order_type"], "tif": order["tif"],
            "quantity": order["quantity"],
        }
        if self._stop.is_set() or window_state(action, day, self.clock()) != "READY":
            self.store.update_order(self.scope, order["order_ref"], "REJECTED")
            return
        self._operation_stage = "submit_order"
        try:
            response = self.broker.submit_strategy_order(request)
            accepted = (
                isinstance(response, list) and len(response) == 1
                and isinstance(response[0], dict)
                and str(response[0].get("order_id", "")).isdigit()
                and response[0].get("order_status") in {"Submitted", "PreSubmitted"}
                and not response[0].get("message") and not response[0].get("warn")
            )
            if not accepted:
                raise Rejected("券商未确认策略订单；已停止自动重试")
            self.store.update_order(
                self.scope, order["order_ref"], "ACCEPTED", str(response[0]["order_id"])
            )
        except Exception:
            self.store.update_order(self.scope, order["order_ref"], "SUBMISSION_UNKNOWN")
            if not self.store.control_state(self.scope)["global_halt"]:
                self.store.set_global_halt(self.scope, True, mode=self.mode, reason="submission_unknown")
            raise
