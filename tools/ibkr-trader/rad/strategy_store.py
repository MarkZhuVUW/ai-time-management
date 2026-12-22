"""Private SQLite persistence for strategy configurations and capital events."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal

from .risk import Rejected, number, positive
from .strategy_accounting import MAX_SAVED_STRATEGIES, net_allocated_capital, validate_strategy_config

_ORDER_ACTIONS = {"ENTRY": ("BUY", "MOC", "DAY"), "EXIT": ("SELL", "MKT", "OPG")}
_STRATEGY_LISTING_EXCHANGES = {"NASDAQ.NMS"}
_ORDER_STATES = {
    "INTENT", "SUBMISSION_UNKNOWN", "ACCEPTED", "PARTIALLY_FILLED",
    "FILLED", "CANCEL_PENDING", "CANCELLED", "REJECTED",
}
_ORDER_TRANSITIONS = {
    "INTENT": {"SUBMISSION_UNKNOWN", "ACCEPTED", "REJECTED"},
    "SUBMISSION_UNKNOWN": {"ACCEPTED", "REJECTED"},
    "ACCEPTED": {"CANCEL_PENDING", "CANCELLED", "FILLED", "REJECTED"},
    "PARTIALLY_FILLED": {"CANCEL_PENDING", "CANCELLED", "FILLED", "REJECTED"},
    # A cancel can lose the race with execution (e.g. MOC after the cancel
    # cutoff): a fully filled order must still reach FILLED or the position
    # is trapped behind a permanently unhealthy reconciliation.
    "CANCEL_PENDING": {"ACCEPTED", "CANCELLED", "FILLED", "REJECTED"},
    "FILLED": set(),
    "CANCELLED": {"FILLED"},
    "REJECTED": set(),
}
_UNRESOLVED_ORDER_STATES = {"INTENT", "SUBMISSION_UNKNOWN", "ACCEPTED", "PARTIALLY_FILLED", "CANCEL_PENDING"}


_HALT_REASONS = frozenset({
    "manual_stop", "reconciliation_error", "reconciliation_mismatch",
    "open_orders_mismatch", "position_mismatch", "contract_mismatch",
    "submission_unknown", "leverage_limit", "unknown",
    "broker_disconnected", "gateway_api_read_only", "broker_connection_failed",
})


class StrategyStore:
    def __init__(self, path, clock=time.time):
        self.path = Path(path)
        self.clock = clock
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise Rejected("策略数据库路径不安全")
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(self.path, flags, 0o600)
        except FileExistsError:
            if self.path.is_symlink():
                raise Rejected("策略数据库路径不安全")
        else:
            os.close(fd)
        if os.name == "posix" and self.path.stat().st_mode & 0o077:
            raise Rejected("策略数据库权限不安全")
        with self._connection() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS strategies (
                    id TEXT PRIMARY KEY,
                    scope_hash TEXT NOT NULL,
                    config TEXT NOT NULL,
                    status TEXT NOT NULL,
                    position_quantity TEXT NOT NULL DEFAULT '0',
                    unresolved_orders INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    archived_at REAL
                );
                CREATE INDEX IF NOT EXISTS strategies_scope_status
                    ON strategies(scope_hash, status);
                CREATE TABLE IF NOT EXISTS capital_events (
                    id TEXT PRIMARY KEY,
                    strategy_id TEXT NOT NULL REFERENCES strategies(id),
                    scope_hash TEXT NOT NULL,
                    type TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    transfer_id TEXT,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS capital_events_scope_strategy
                    ON capital_events(scope_hash, strategy_id, created_at, id);
                CREATE TABLE IF NOT EXISTS strategy_orders (
                    order_ref TEXT PRIMARY KEY,
                    strategy_id TEXT NOT NULL REFERENCES strategies(id),
                    scope_hash TEXT NOT NULL,
                    trading_date TEXT NOT NULL,
                    action TEXT NOT NULL,
                    conid TEXT NOT NULL,
                    listing_exchange TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    side TEXT NOT NULL,
                    order_type TEXT NOT NULL,
                    tif TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    filled_quantity INTEGER NOT NULL DEFAULT 0,
                    average_fill_price TEXT,
                    status TEXT NOT NULL,
                    broker_order_id TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE(strategy_id, trading_date, action)
                );
                CREATE INDEX IF NOT EXISTS strategy_orders_scope_status
                    ON strategy_orders(scope_hash, strategy_id, status);
                CREATE TABLE IF NOT EXISTS strategy_fills (
                    execution_id TEXT NOT NULL,
                    order_ref TEXT NOT NULL REFERENCES strategy_orders(order_ref),
                    strategy_id TEXT NOT NULL REFERENCES strategies(id),
                    scope_hash TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    price TEXT NOT NULL,
                    commission TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    executed_at REAL NOT NULL,
                    PRIMARY KEY(scope_hash, execution_id)
                );
                CREATE INDEX IF NOT EXISTS strategy_fills_scope_strategy
                    ON strategy_fills(scope_hash, strategy_id, executed_at, execution_id);
                CREATE TABLE IF NOT EXISTS strategy_positions (
                    strategy_id TEXT PRIMARY KEY REFERENCES strategies(id),
                    scope_hash TEXT NOT NULL,
                    conid TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    entry_date TEXT,
                    average_cost TEXT NOT NULL,
                    realized_pnl TEXT NOT NULL,
                    total_fees TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS strategy_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope_hash TEXT NOT NULL,
                    strategy_id TEXT,
                    event TEXT NOT NULL,
                    details TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS strategy_audit_scope_time
                    ON strategy_audit(scope_hash, created_at, id);
                CREATE TABLE IF NOT EXISTS strategy_controls (
                    scope_hash TEXT PRIMARY KEY,
                    global_halt INTEGER NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS strategy_snapshots (
                    scope_hash TEXT NOT NULL,
                    strategy_id TEXT NOT NULL REFERENCES strategies(id),
                    snapshot_date TEXT NOT NULL,
                    as_of REAL NOT NULL,
                    cash_balance TEXT NOT NULL,
                    position_market_value TEXT NOT NULL,
                    equity TEXT NOT NULL,
                    net_allocated_capital TEXT NOT NULL,
                    net_pnl TEXT NOT NULL,
                    capital_return TEXT,
                    mark_price TEXT,
                    PRIMARY KEY(scope_hash, strategy_id, snapshot_date)
                );
            """)
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(capital_events)")}
            if "transfer_id" not in columns:
                connection.execute("ALTER TABLE capital_events ADD COLUMN transfer_id TEXT")
            control_columns = {row["name"] for row in connection.execute("PRAGMA table_info(strategy_controls)")}
            if "alert" not in control_columns:
                connection.execute("ALTER TABLE strategy_controls ADD COLUMN alert TEXT")
            order_columns = {row["name"] for row in connection.execute("PRAGMA table_info(strategy_orders)")}
            if "estimated_price" not in order_columns:
                connection.execute("ALTER TABLE strategy_orders ADD COLUMN estimated_price TEXT")

    @contextmanager
    def _connection(self):
        connection = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
        except BaseException:
            if connection.in_transaction:
                connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _scope(scope):
        if not isinstance(scope, str) or not scope or len(scope) > 256:
            raise Rejected("策略所有者无效")
        return hashlib.sha256(scope.encode("utf-8")).hexdigest()

    RESUME_CONFIRMATIONS = {
        "PAPER": "RESUME PAPER STRATEGIES",
        "LIVE": "RESUME LIVE STRATEGIES",
    }

    @staticmethod
    def _mode(mode):
        if mode not in ("PAPER", "LIVE"):
            raise Rejected("策略交易模式无效")
        return mode

    @staticmethod
    def _row(row):
        if row is None:
            return None
        return {
            "id": row["id"],
            **json.loads(row["config"]),
            "status": row["status"],
            "enabled": row["status"] == "ENABLED",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def create(self, scope, config, mode="PAPER"):
        scope_hash = self._scope(scope)
        mode = self._mode(mode)
        if isinstance(config, dict) and config.get("trading_mode", mode) != mode:
            raise Rejected("策略交易模式与当前登录账户不匹配")
        normalized = validate_strategy_config({**config, "trading_mode": mode} if isinstance(config, dict) else config)
        now = float(self.clock())
        strategy_id = secrets.token_urlsafe(18)
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            count = connection.execute(
                "SELECT COUNT(*) FROM strategies WHERE scope_hash = ? AND status != 'ARCHIVED'",
                (scope_hash,),
            ).fetchone()[0]
            if count >= MAX_SAVED_STRATEGIES:
                raise Rejected("最多只能保存 10 个策略")
            connection.execute(
                "INSERT INTO strategies(id, scope_hash, config, status, created_at, updated_at) "
                "VALUES(?, ?, ?, 'DISABLED', ?, ?)",
                (strategy_id, scope_hash, json.dumps(normalized, separators=(",", ":"), sort_keys=True), now, now),
            )
            connection.execute(
                "INSERT INTO capital_events(id, strategy_id, scope_hash, type, amount, created_at) "
                "VALUES(?, ?, ?, 'ALLOCATION', ?, ?)",
                (secrets.token_urlsafe(18), strategy_id, scope_hash, normalized["allocated_capital"], now),
            )
            row = connection.execute(
                "SELECT * FROM strategies WHERE id = ? AND scope_hash = ?", (strategy_id, scope_hash)
            ).fetchone()
            connection.commit()
        return self._row(row)

    def list(self, scope, include_archived=False):
        scope_hash = self._scope(scope)
        with self._connection() as connection:
            query = "SELECT * FROM strategies WHERE scope_hash = ?"
            args = [scope_hash]
            if not include_archived:
                query += " AND status != 'ARCHIVED'"
            rows = connection.execute(query + " ORDER BY created_at, id", args).fetchall()
        return [self._row(row) for row in rows]

    def update(self, scope, strategy_id, config, mode="PAPER"):
        scope_hash = self._scope(scope)
        mode = self._mode(mode)
        if isinstance(config, dict) and config.get("trading_mode", mode) != mode:
            raise Rejected("策略交易模式与当前登录账户不匹配")
        normalized = validate_strategy_config({**config, "trading_mode": mode} if isinstance(config, dict) else config)
        now = float(self.clock())
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = connection.execute(
                "SELECT config, status, position_quantity, unresolved_orders FROM strategies "
                "WHERE id = ? AND scope_hash = ? AND status != 'ARCHIVED'",
                (strategy_id, scope_hash),
            ).fetchone()
            if current is None:
                raise Rejected("找不到可编辑的策略")
            if (current["status"] != "DISABLED" or number(current["position_quantity"]) != 0
                    or current["unresolved_orders"]):
                raise Rejected("仅无持仓、无未解决订单的关闭策略可编辑")
            previous = json.loads(current["config"])
            if previous.get("trading_mode", "PAPER") != mode:
                raise Rejected("策略交易模式与当前登录账户不匹配")
            if normalized["allocated_capital"] != previous["allocated_capital"]:
                raise Rejected("初始资金不可编辑；请通过资金流水调整")
            if (normalized["symbol"], normalized["currency"]) != (previous["symbol"], previous["currency"]):
                filled = connection.execute(
                    "SELECT COUNT(*) FROM strategy_fills WHERE strategy_id = ?", (strategy_id,)
                ).fetchone()[0]
                if filled:
                    raise Rejected("已有成交记录，标的与币种不可更改；请归档后新建策略")
            cursor = connection.execute(
                "UPDATE strategies SET config = ?, updated_at = ? "
                "WHERE id = ? AND scope_hash = ? AND status != 'ARCHIVED'",
                (json.dumps(normalized, separators=(",", ":"), sort_keys=True), now, strategy_id, scope_hash),
            )
            if cursor.rowcount != 1:
                raise Rejected("找不到可编辑的策略")
            row = connection.execute(
                "SELECT * FROM strategies WHERE id = ? AND scope_hash = ?", (strategy_id, scope_hash)
            ).fetchone()
            connection.commit()
        return self._row(row)

    def archive(self, scope, strategy_id):
        scope_hash = self._scope(scope)
        now = float(self.clock())
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT status, position_quantity, unresolved_orders FROM strategies "
                "WHERE id = ? AND scope_hash = ? AND status != 'ARCHIVED'",
                (strategy_id, scope_hash),
            ).fetchone()
            if row is None:
                raise Rejected("找不到可归档的策略")
            if row["status"] != "DISABLED":
                raise Rejected("仅关闭策略可归档")
            if number(row["position_quantity"]) != 0 or row["unresolved_orders"]:
                raise Rejected("存在未平仓头寸或未解决订单，不能归档")
            connection.execute(
                "UPDATE strategies SET status = 'ARCHIVED', archived_at = ?, updated_at = ? "
                "WHERE id = ? AND scope_hash = ?",
                (now, now, strategy_id, scope_hash),
            )
            connection.commit()
        return {"id": strategy_id, "status": "ARCHIVED"}

    def control_state(self, scope):
        scope_hash = self._scope(scope)
        with self._connection() as connection:
            connection.execute("BEGIN")
            row = connection.execute(
                "SELECT global_halt, updated_at, alert FROM strategy_controls WHERE scope_hash = ?",
                (scope_hash,),
            ).fetchone()
            # The first stop after the last explicit resume is the cause of
            # this halt episode. Follow-up verification can add audit events
            # without replacing the original trigger. No schema change needed.
            halted = row is None or bool(row["global_halt"])
            reason = "not_armed" if row is None else None
            halted_at = None
            if row is not None and halted:
                first = connection.execute(
                    "SELECT event, details, created_at FROM strategy_audit "
                    "WHERE scope_hash=? AND event IN ('GLOBAL_HALT','LEVERAGE_LIMIT_TERMINATED') "
                    "AND id>COALESCE((SELECT MAX(id) FROM strategy_audit "
                    "WHERE scope_hash=? AND event='GLOBAL_RESUME'),0) ORDER BY id LIMIT 1",
                    (scope_hash, scope_hash),
                ).fetchone()
                reason = "unknown"
                if first is not None:
                    halted_at = first["created_at"]
                    if first["event"] == "LEVERAGE_LIMIT_TERMINATED":
                        reason = "leverage_limit"
                    else:
                        try:
                            details = json.loads(first["details"])
                        except (TypeError, ValueError):
                            details = {}
                        candidate = details.get("reason") if isinstance(details, dict) else None
                        if isinstance(candidate, str) and candidate in _HALT_REASONS:
                            reason = candidate
                else:
                    halted_at = row["updated_at"]
        return {
            "global_halt": halted,
            "updated_at": None if row is None else row["updated_at"],
            "alert": None if row is None else row["alert"],
            "halt_reason": reason,
            "halted_at": halted_at,
        }

    def set_global_halt(self, scope, halted, confirmation=None, mode="PAPER", *, reason="unknown"):
        scope_hash = self._scope(scope)
        mode = self._mode(mode)
        if type(halted) is not bool:
            raise Rejected("全局紧急停止参数无效")
        if not halted and confirmation != self.RESUME_CONFIRMATIONS[mode]:
            raise Rejected("清除全局紧急停止需要明确确认")
        details = {"global_halt": halted}
        if halted:
            details["reason"] = reason if isinstance(reason, str) and reason in _HALT_REASONS else "unknown"
        now = float(self.clock())
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "INSERT INTO strategy_controls(scope_hash, global_halt, updated_at, alert) VALUES(?, ?, ?, NULL) "
                "ON CONFLICT(scope_hash) DO UPDATE SET global_halt=excluded.global_halt, "
                "updated_at=excluded.updated_at, alert=CASE WHEN excluded.global_halt=0 THEN NULL ELSE strategy_controls.alert END",
                (scope_hash, int(halted), now),
            )
            if halted:
                connection.execute(
                    "UPDATE strategies SET status='HALTED', updated_at=? "
                    "WHERE scope_hash=? AND status IN ('ENABLED','PAUSED')",
                    (now, scope_hash),
                )
            connection.execute(
                "INSERT INTO strategy_audit(scope_hash, event, details, created_at) VALUES(?, ?, ?, ?)",
                (scope_hash, "GLOBAL_HALT" if halted else "GLOBAL_RESUME",
                 json.dumps(details, separators=(",", ":")), now),
            )
            connection.commit()
        return self.control_state(scope)

    def terminate_all(self, scope, mode="PAPER", reason="leverage_limit"):
        """Cash-limit breach: halt, stop every strategy, persist alert.

        Active strategies become HALTED (never DISABLED): a strategy holding
        an overnight position must remain exit-eligible or the position is
        trapped with no UI/API path out. Never auto-resumes: clearing
        requires the mode's explicit resume confirmation, then RESUME."""
        scope_hash = self._scope(scope)
        mode = self._mode(mode)
        now = float(self.clock())
        alert = ("Strategy order would exceed available cash / allocated capital; "
                 "all strategies terminated. No margin or leverage is permitted.")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "INSERT INTO strategy_controls(scope_hash, global_halt, updated_at, alert) VALUES(?, 1, ?, ?) "
                "ON CONFLICT(scope_hash) DO UPDATE SET global_halt=1, updated_at=excluded.updated_at, alert=excluded.alert",
                (scope_hash, now, alert),
            )
            connection.execute(
                "UPDATE strategies SET status='HALTED', updated_at=? "
                "WHERE scope_hash=? AND status IN ('ENABLED','PAUSED','HALTED')",
                (now, scope_hash),
            )
            connection.execute(
                "INSERT INTO strategy_audit(scope_hash, event, details, created_at) VALUES(?, ?, ?, ?)",
                (scope_hash, "LEVERAGE_LIMIT_TERMINATED",
                 json.dumps({"reason": reason, "mode": mode}, separators=(",", ":")), now),
            )
            connection.commit()
        return self.control_state(scope)

    def transition_strategy(self, scope, strategy_id, action, *, reconciled_start=False):
        scope_hash = self._scope(scope)
        transitions = {
            "ENABLE": ("DISABLED", "ENABLED"),
            "PAUSE": ("ENABLED", "PAUSED"),
            "RESUME": (("PAUSED", "HALTED"), "ENABLED"),
            "DISABLE": (("ENABLED", "PAUSED", "HALTED"), "DISABLED"),
            "HALT": (("ENABLED", "PAUSED"), "HALTED"),
        }
        if not isinstance(action, str) or action not in transitions:
            raise Rejected("策略生命周期操作无效")
        allowed, target = transitions[action]
        if isinstance(allowed, str):
            allowed = (allowed,)
        now = float(self.clock())
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT status, position_quantity, unresolved_orders FROM strategies "
                "WHERE id=? AND scope_hash=? AND status!='ARCHIVED'",
                (strategy_id, scope_hash),
            ).fetchone()
            if row is None:
                raise Rejected("找不到策略")
            current = row["status"]
            if current not in allowed:
                raise Rejected("当前策略状态不允许此操作")
            if action in {"ENABLE", "RESUME"}:
                control = connection.execute(
                    "SELECT global_halt FROM strategy_controls WHERE scope_hash=?",
                    (scope_hash,),
                ).fetchone()
                if (control is None or control["global_halt"]) and not reconciled_start:
                    raise Rejected("全局紧急停止仍启用")
                if row["unresolved_orders"]:
                    raise Rejected("存在未解决订单，必须先完成对账")
                if action == "ENABLE" and number(row["position_quantity"]) != 0:
                    raise Rejected("初次启用前必须确认策略账本无持仓")
            if action == "DISABLE" and (
                number(row["position_quantity"]) != 0 or row["unresolved_orders"]
            ):
                raise Rejected("存在未平仓头寸或未解决订单，不能关闭策略")
            if action in {"ENABLE", "RESUME"} and reconciled_start and (control is None or control["global_halt"]):
                # A verified explicit single-strategy start clears the stop in
                # the same transaction; other strategies remain HALTED.
                connection.execute(
                    "INSERT INTO strategy_controls(scope_hash,global_halt,updated_at,alert) VALUES(?,0,?,NULL) "
                    "ON CONFLICT(scope_hash) DO UPDATE SET global_halt=0,updated_at=excluded.updated_at,alert=NULL",
                    (scope_hash, now),
                )
                connection.execute(
                    "INSERT INTO strategy_audit(scope_hash,event,details,created_at) VALUES(?,'GLOBAL_RESUME',?,?)",
                    (scope_hash, json.dumps({"global_halt":False,"reason":"explicit_strategy_start"}),now),
                )
            connection.execute(
                "UPDATE strategies SET status=?, updated_at=? WHERE id=? AND scope_hash=?",
                (target, now, strategy_id, scope_hash),
            )
            connection.execute(
                "INSERT INTO strategy_audit(scope_hash, strategy_id, event, details, created_at) "
                "VALUES(?, ?, 'LIFECYCLE', ?, ?)",
                (scope_hash, strategy_id, json.dumps(
                    {"action": action, "from": current, "to": target}, separators=(",", ":")
                ), now),
            )
            connection.commit()
        return {"id": strategy_id, "status": target, "enabled": target == "ENABLED"}

    def audit_history(self, scope, strategy_id=None):
        scope_hash = self._scope(scope)
        with self._connection() as connection:
            if strategy_id is None:
                rows = connection.execute(
                    "SELECT strategy_id, event, details, created_at FROM strategy_audit "
                    "WHERE scope_hash=? ORDER BY created_at, id",
                    (scope_hash,),
                ).fetchall()
            else:
                exists = connection.execute(
                    "SELECT 1 FROM strategies WHERE id=? AND scope_hash=?",
                    (strategy_id, scope_hash),
                ).fetchone()
                if exists is None:
                    raise Rejected("找不到策略")
                rows = connection.execute(
                    "SELECT strategy_id, event, details, created_at FROM strategy_audit "
                    "WHERE scope_hash=? AND strategy_id=? ORDER BY created_at, id",
                    (scope_hash, strategy_id),
                ).fetchall()
        return [
            {"strategy_id": row["strategy_id"], "event": row["event"],
             "details": json.loads(row["details"]), "created_at": row["created_at"]}
            for row in rows
        ]

    def capital_events(self, scope, strategy_id):
        scope_hash = self._scope(scope)
        with self._connection() as connection:
            exists = connection.execute(
                "SELECT 1 FROM strategies WHERE id = ? AND scope_hash = ?", (strategy_id, scope_hash)
            ).fetchone()
            if exists is None:
                raise Rejected("找不到策略")
            rows = connection.execute(
                "SELECT type, amount, transfer_id FROM capital_events WHERE strategy_id = ? AND scope_hash = ? "
                "ORDER BY created_at, rowid",
                (strategy_id, scope_hash),
            ).fetchall()
        return [
            {"type": row["type"], "amount": row["amount"], **({"transfer_id": row["transfer_id"]} if row["transfer_id"] else {})}
            for row in rows
        ]

    @staticmethod
    def _order_row(row):
        return {
            "order_ref": row["order_ref"],
            "strategy_id": row["strategy_id"],
            "trading_date": row["trading_date"],
            "action": row["action"],
            "conid": row["conid"],
            "listing_exchange": row["listing_exchange"],
            "symbol": row["symbol"],
            "currency": row["currency"],
            "side": row["side"],
            "order_type": row["order_type"],
            "tif": row["tif"],
            "quantity": row["quantity"],
            "filled_quantity": row["filled_quantity"],
            "average_fill_price": row["average_fill_price"],
            "status": row["status"],
            "broker_order_id": row["broker_order_id"],
            # The runner ages terminal orders out of reconciliation by this.
            "created_at": row["created_at"],
            "estimated_price": row["estimated_price"] if "estimated_price" in row.keys() else None,
        }

    def begin_order(self, scope, strategy_id, trading_date, action, conid, listing_exchange, quantity, mode="PAPER", estimated_price=None):
        """Persist the unique daily order intent before any external submission."""
        scope_hash = self._scope(scope)
        if not isinstance(trading_date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", trading_date):
            raise Rejected("策略交易日期无效")
        try:
            datetime.strptime(trading_date, "%Y-%m-%d")
        except ValueError:
            raise Rejected("策略交易日期无效") from None
        if not isinstance(action, str) or action not in _ORDER_ACTIONS:
            raise Rejected("策略订单阶段无效")
        if not isinstance(conid, str) or not re.fullmatch(r"\d{1,15}", conid):
            raise Rejected("策略证券合约无效")
        if not isinstance(listing_exchange, str) or listing_exchange not in _STRATEGY_LISTING_EXCHANGES:
            raise Rejected("策略证券上市交易所尚未支持")
        raw_quantity = positive(quantity)
        if raw_quantity != raw_quantity.to_integral_value() or raw_quantity > 1_000_000:
            raise Rejected("策略订单数量无效")
        side, order_type, tif = _ORDER_ACTIONS[action]
        now = float(self.clock())
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            strategy = connection.execute(
                "SELECT config, status, position_quantity FROM strategies "
                "WHERE id = ? AND scope_hash = ? AND status != 'ARCHIVED'",
                (strategy_id, scope_hash),
            ).fetchone()
            if strategy is None:
                raise Rejected("找不到策略")
            config = json.loads(strategy["config"])
            if config.get("trading_mode", "PAPER") != self._mode(mode):
                raise Rejected("策略订单交易模式与当前登录账户不匹配")
            if config["symbol"] == "" or config["currency"] == "":
                raise Rejected("策略证券配置无效")
            if action == "ENTRY":
                control = connection.execute(
                    "SELECT global_halt FROM strategy_controls WHERE scope_hash=?",
                    (scope_hash,),
                ).fetchone()
                if strategy["status"] != "ENABLED" or control is None or control["global_halt"]:
                    raise Rejected("策略未启用或全局紧急停止仍启用")
            if action == "EXIT" and number(strategy["position_quantity"]) <= 0:
                raise Rejected("策略账本没有可退出的持仓")
            if action == "EXIT" and strategy["status"] not in {
                    "ENABLED", "PAUSED", "HALTED", "DISABLED"}:
                raise Rejected("策略状态不允许退出订单")
            if action == "EXIT" and raw_quantity > number(strategy["position_quantity"]):
                raise Rejected("策略订单数量超过该策略独立持仓")
            order_ref = "rad-strat-" + hashlib.sha256(
                f"{scope_hash}:{strategy_id}:{trading_date}:{action}".encode("utf-8")
            ).hexdigest()[:40]
            existing = connection.execute(
                "SELECT * FROM strategy_orders WHERE strategy_id = ? AND trading_date = ? AND action = ?",
                (strategy_id, trading_date, action),
            ).fetchone()
            if existing is not None:
                order = self._order_row(existing)
                expected = {
                    "conid": conid,
                    "listing_exchange": listing_exchange,
                    "symbol": config["symbol"],
                    "currency": config["currency"],
                    "quantity": int(raw_quantity),
                    "side": side,
                    "order_type": order_type,
                    "tif": tif,
                }
                if any(order[key] != value for key, value in expected.items()):
                    raise Rejected("同一策略日期的订单意图与已保存订单不匹配")
                connection.commit()
                return {"created": False, "order": order}
            estimate = None
            if estimated_price is not None:
                estimate = str(positive(estimated_price))
            connection.execute(
                "INSERT INTO strategy_orders(order_ref, strategy_id, scope_hash, trading_date, action, conid, "
                "listing_exchange, symbol, currency, side, order_type, tif, quantity, status, created_at, updated_at, estimated_price) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'INTENT', ?, ?, ?)",
                (order_ref, strategy_id, scope_hash, trading_date, action, conid, listing_exchange,
                 config["symbol"], config["currency"], side, order_type, tif, int(raw_quantity), now, now, estimate),
            )
            connection.execute(
                "INSERT INTO strategy_audit(scope_hash, strategy_id, event, details, created_at) "
                "VALUES(?, ?, 'ORDER_INTENT', ?, ?)",
                (scope_hash, strategy_id, json.dumps({"order_ref": order_ref, "action": action}, separators=(",", ":")), now),
            )
            connection.execute(
                "UPDATE strategies SET unresolved_orders = unresolved_orders + 1, updated_at = ? "
                "WHERE id = ? AND scope_hash = ?",
                (now, strategy_id, scope_hash),
            )
            row = connection.execute(
                "SELECT * FROM strategy_orders WHERE order_ref = ?", (order_ref,)
            ).fetchone()
            connection.commit()
        return {"created": True, "order": self._order_row(row)}

    def update_order(self, scope, order_ref, state, broker_order_id=None):
        scope_hash = self._scope(scope)
        if not isinstance(order_ref, str) or not re.fullmatch(r"rad-strat-[a-f0-9]{40}", order_ref):
            raise Rejected("策略订单编号无效")
        if not isinstance(state, str) or state not in _ORDER_STATES:
            raise Rejected("策略订单状态无效")
        if broker_order_id is not None and (
            not isinstance(broker_order_id, str) or not re.fullmatch(r"\d{1,20}", broker_order_id)
        ):
            raise Rejected("券商订单编号无效")
        now = float(self.clock())
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM strategy_orders WHERE order_ref = ? AND scope_hash = ?",
                (order_ref, scope_hash),
            ).fetchone()
            if row is None:
                raise Rejected("找不到策略订单")
            if state != row["status"] and state not in _ORDER_TRANSITIONS[row["status"]]:
                raise Rejected("策略订单已结束，不能改变终态")
            if row["broker_order_id"] and broker_order_id and row["broker_order_id"] != broker_order_id:
                raise Rejected("券商订单编号与已记录订单不匹配")
            connection.execute(
                "UPDATE strategy_orders SET status = ?, broker_order_id = COALESCE(broker_order_id, ?), updated_at = ? "
                "WHERE order_ref = ? AND scope_hash = ?",
                (state, broker_order_id, now, order_ref, scope_hash),
            )
            old_unresolved = row["status"] in _UNRESOLVED_ORDER_STATES
            new_unresolved = state in _UNRESOLVED_ORDER_STATES
            if old_unresolved != new_unresolved:
                connection.execute(
                    "UPDATE strategies SET unresolved_orders = unresolved_orders + ?, updated_at = ? "
                    "WHERE id = ? AND scope_hash = ?",
                    (-1 if old_unresolved else 1, now, row["strategy_id"], scope_hash),
                )
            if state != row["status"]:
                connection.execute(
                    "INSERT INTO strategy_audit(scope_hash, strategy_id, event, details, created_at) "
                    "VALUES(?, ?, 'ORDER_STATE', ?, ?)",
                    (scope_hash, row["strategy_id"], json.dumps(
                        {"order_ref": order_ref, "from": row["status"], "to": state}, separators=(",", ":")
                    ), now),
                )
            updated = connection.execute(
                "SELECT * FROM strategy_orders WHERE order_ref = ?", (order_ref,)
            ).fetchone()
            connection.commit()
        return self._order_row(updated)

    def record_fill(self, scope, order_ref, execution_id, conid, side, quantity, price,
                    commission, currency, executed_at):
        """Apply each broker execution once to the strategy-specific position ledger."""
        scope_hash = self._scope(scope)
        if not isinstance(order_ref, str) or not re.fullmatch(r"rad-strat-[a-f0-9]{40}", order_ref):
            raise Rejected("策略订单编号无效")
        if not isinstance(execution_id, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", execution_id):
            raise Rejected("券商成交编号无效")
        if not isinstance(conid, str) or not re.fullmatch(r"\d{1,15}", conid):
            raise Rejected("策略成交合约无效")
        if side not in {"BUY", "SELL"}:
            raise Rejected("策略成交方向无效")
        raw_quantity = positive(quantity)
        if raw_quantity != raw_quantity.to_integral_value() or raw_quantity > 1_000_000:
            raise Rejected("策略成交数量无效")
        fill_price = positive(price)
        fee = number(commission)
        if fee < 0:
            raise Rejected("策略成交费用无效")
        if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
            raise Rejected("策略成交币种无效")
        stamp = number(executed_at)
        if stamp <= 0:
            raise Rejected("策略成交时间无效")
        now = float(self.clock())
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT order_ref, quantity, price, commission, currency, executed_at FROM strategy_fills "
                "WHERE execution_id = ? AND scope_hash = ?",
                (execution_id, scope_hash),
            ).fetchone()
            if existing is not None:
                same = (
                    existing["order_ref"] == order_ref
                    and existing["quantity"] == int(raw_quantity)
                    and number(existing["price"]) == fill_price
                    and number(existing["commission"]) == fee
                    and existing["currency"] == currency
                    and number(existing["executed_at"]) == stamp
                )
                if not same:
                    raise Rejected("重复的券商成交编号包含不同数据")
                connection.commit()
                return {"duplicate": True}
            order = connection.execute(
                "SELECT * FROM strategy_orders WHERE order_ref = ? AND scope_hash = ?",
                (order_ref, scope_hash),
            ).fetchone()
            if order is None or order["status"] == "REJECTED":
                raise Rejected("成交不匹配可核实的策略订单")
            if conid != order["conid"] or side != order["side"] or currency != order["currency"]:
                raise Rejected("策略成交证券、方向或币种与订单不匹配")
            filled = connection.execute(
                "SELECT COALESCE(SUM(quantity), 0) FROM strategy_fills WHERE order_ref = ?",
                (order_ref,),
            ).fetchone()[0]
            fill_qty = int(raw_quantity)
            if filled + fill_qty > order["quantity"]:
                raise Rejected("策略成交数量超过订单")
            position = connection.execute(
                "SELECT * FROM strategy_positions WHERE strategy_id = ? AND scope_hash = ?",
                (order["strategy_id"], scope_hash),
            ).fetchone()
            old_qty = position["quantity"] if position else 0
            entry_date = position["entry_date"] if position else None
            old_cost = number(position["average_cost"]) if position else Decimal(0)
            realized = number(position["realized_pnl"]) if position else Decimal(0)
            total_fees = number(position["total_fees"]) if position else Decimal(0)
            if order["side"] == "BUY":
                new_qty = old_qty + fill_qty
                new_cost = (old_cost * old_qty + fill_price * fill_qty + fee) / new_qty
                new_realized = realized
                if old_qty == 0:
                    entry_date = order["trading_date"]
            else:
                if fill_qty > old_qty:
                    raise Rejected("策略卖出成交超过该策略独立持仓")
                new_qty = old_qty - fill_qty
                new_cost = old_cost if new_qty else Decimal(0)
                new_realized = realized + (fill_price - old_cost) * fill_qty - fee
                if new_qty == 0:
                    entry_date = None
            new_fees = total_fees + fee
            connection.execute(
                "INSERT INTO strategy_fills(execution_id, order_ref, strategy_id, scope_hash, quantity, price, "
                "commission, currency, executed_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (execution_id, order_ref, order["strategy_id"], scope_hash, fill_qty, str(fill_price),
                 str(fee), currency, float(stamp)),
            )
            connection.execute(
                "INSERT INTO strategy_positions(strategy_id, scope_hash, conid, symbol, currency, quantity, "
                "entry_date, average_cost, realized_pnl, total_fees, updated_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(strategy_id) DO UPDATE SET conid=excluded.conid, symbol=excluded.symbol, "
                "currency=excluded.currency, quantity=excluded.quantity, entry_date=excluded.entry_date, "
                "average_cost=excluded.average_cost, "
                "realized_pnl=excluded.realized_pnl, total_fees=excluded.total_fees, updated_at=excluded.updated_at",
                (order["strategy_id"], scope_hash, order["conid"], order["symbol"], currency, new_qty, entry_date,
                 str(new_cost), str(new_realized), str(new_fees), now),
            )
            total_filled = filled + fill_qty
            if total_filled == order["quantity"]:
                next_state = "FILLED"
            elif order["status"] in {"CANCEL_PENDING", "CANCELLED"}:
                next_state = order["status"]
            else:
                next_state = "PARTIALLY_FILLED"
            connection.execute(
                "UPDATE strategy_orders SET filled_quantity = ?, average_fill_price = ?, status = ?, updated_at = ? "
                "WHERE order_ref = ? AND scope_hash = ?",
                (total_filled, str((number(order["average_fill_price"] or "0") * filled + fill_price * fill_qty)
                                   / total_filled), next_state, now, order_ref, scope_hash),
            )
            old_unresolved = order["status"] in _UNRESOLVED_ORDER_STATES
            new_unresolved = next_state in _UNRESOLVED_ORDER_STATES
            if old_unresolved != new_unresolved:
                connection.execute(
                    "UPDATE strategies SET unresolved_orders = unresolved_orders + ?, updated_at = ? "
                    "WHERE id = ? AND scope_hash = ?",
                    (1 if new_unresolved else -1, now, order["strategy_id"], scope_hash),
                )
            connection.execute(
                "UPDATE strategies SET position_quantity = ?, updated_at = ? WHERE id = ? AND scope_hash = ?",
                (str(new_qty), now, order["strategy_id"], scope_hash),
            )
            connection.execute(
                "INSERT INTO strategy_audit(scope_hash, strategy_id, event, details, created_at) "
                "VALUES(?, ?, 'FILL_RECORDED', ?, ?)",
                (scope_hash, order["strategy_id"], json.dumps(
                    {"order_ref": order_ref, "execution_id": execution_id, "quantity": fill_qty},
                    separators=(",", ":")
                ), now),
            )
            connection.commit()
        return {"duplicate": False, "quantity": new_qty, "average_cost": str(new_cost),
                "realized_pnl": str(new_realized), "total_fees": str(new_fees)}

    def position(self, scope, strategy_id):
        scope_hash = self._scope(scope)
        with self._connection() as connection:
            row = connection.execute(
                "SELECT conid, symbol, currency, quantity, entry_date, average_cost, realized_pnl, total_fees "
                "FROM strategy_positions WHERE strategy_id = ? AND scope_hash = ?",
                (strategy_id, scope_hash),
            ).fetchone()
        if row is None:
            return {"quantity": 0, "entry_date": None, "average_cost": "0", "realized_pnl": "0", "total_fees": "0"}
        return dict(row)

    def order_history(self, scope, strategy_id):
        scope_hash = self._scope(scope)
        with self._connection() as connection:
            exists = connection.execute(
                "SELECT 1 FROM strategies WHERE id=? AND scope_hash=?",
                (strategy_id, scope_hash),
            ).fetchone()
            if exists is None:
                raise Rejected("找不到策略")
            rows = connection.execute(
                "SELECT * FROM strategy_orders WHERE strategy_id = ? AND scope_hash = ? "
                "ORDER BY created_at, order_ref",
                (strategy_id, scope_hash),
            ).fetchall()
        return [self._order_row(row) for row in rows]

    def fill_history(self, scope, strategy_id):
        scope_hash = self._scope(scope)
        with self._connection() as connection:
            exists = connection.execute(
                "SELECT 1 FROM strategies WHERE id=? AND scope_hash=?",
                (strategy_id, scope_hash),
            ).fetchone()
            if exists is None:
                raise Rejected("找不到策略")
            rows = connection.execute(
                "SELECT f.execution_id, f.order_ref, o.action, o.side, o.symbol, f.quantity, "
                "f.price, f.commission, f.currency, f.executed_at "
                "FROM strategy_fills f JOIN strategy_orders o ON o.order_ref=f.order_ref "
                "WHERE f.strategy_id=? AND f.scope_hash=? ORDER BY f.executed_at, f.execution_id",
                (strategy_id, scope_hash),
            ).fetchall()
        return [dict(row) for row in rows]

    def orders_for_scope(self, scope, unresolved_only=False):
        scope_hash = self._scope(scope)
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM strategy_orders WHERE scope_hash=? "
                + ("AND status IN ('INTENT','SUBMISSION_UNKNOWN','ACCEPTED','PARTIALLY_FILLED','CANCEL_PENDING') " if unresolved_only else "")
                + "ORDER BY created_at, order_ref",
                (scope_hash,),
            ).fetchall()
        return [self._order_row(row) for row in rows]

    def positions(self, scope):
        scope_hash = self._scope(scope)
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT strategy_id, conid, symbol, currency, quantity, entry_date, average_cost, "
                "realized_pnl, total_fees FROM strategy_positions WHERE scope_hash=? AND quantity>0 "
                "ORDER BY strategy_id",
                (scope_hash,),
            ).fetchall()
        return [dict(row) for row in rows]

    def cash_balance(self, scope, strategy_id):
        return self.financial_state(scope, strategy_id)["cash_balance"]

    def financial_state(self, scope, strategy_id):
        scope_hash = self._scope(scope)
        with self._connection() as connection:
            connection.execute("BEGIN")
            strategy_row = connection.execute(
                "SELECT * FROM strategies WHERE id=? AND scope_hash=?",
                (strategy_id, scope_hash),
            ).fetchone()
            if strategy_row is None:
                raise Rejected("找不到策略")
            events = connection.execute(
                "SELECT type, amount, transfer_id FROM capital_events WHERE strategy_id=? AND scope_hash=?",
                (strategy_id, scope_hash),
            ).fetchall()
            fills = connection.execute(
                "SELECT o.side, f.quantity, f.price, f.commission FROM strategy_fills f "
                "JOIN strategy_orders o ON o.order_ref=f.order_ref "
                "WHERE f.strategy_id=? AND f.scope_hash=?",
                (strategy_id, scope_hash),
            ).fetchall()
            position_row = connection.execute(
                "SELECT conid,symbol,currency,quantity,entry_date,average_cost,realized_pnl,total_fees "
                "FROM strategy_positions WHERE strategy_id=? AND scope_hash=?",
                (strategy_id, scope_hash),
            ).fetchone()
            connection.commit()
        capital_events = [
            {"type": row["type"], "amount": row["amount"],
             **({"transfer_id": row["transfer_id"]} if row["transfer_id"] else {})}
            for row in events
        ]
        balance = net_allocated_capital(capital_events)
        for fill in fills:
            notional = number(fill["quantity"]) * number(fill["price"])
            fee = number(fill["commission"])
            balance += -notional - fee if fill["side"] == "BUY" else notional - fee
        position = dict(position_row) if position_row else {
            "quantity": 0, "entry_date": None, "average_cost": "0",
            "realized_pnl": "0", "total_fees": "0",
        }
        return {
            "strategy": self._row(strategy_row),
            "cash_balance": str(balance),
            "capital_events": capital_events,
            "position": position,
        }

    def record_performance_snapshot(self, scope, strategy_id, snapshot, *, expected_update=None):
        scope_hash = self._scope(scope)
        if not isinstance(snapshot, dict) or set(snapshot) != {
            "date", "as_of", "cash_balance", "position_market_value", "equity",
            "net_allocated_capital", "net_pnl", "capital_return", "mark_price",
        }:
            raise Rejected("策略估值快照格式无效")
        try:
            datetime.strptime(snapshot["date"], "%Y-%m-%d")
        except (TypeError, ValueError):
            raise Rejected("策略估值日期无效") from None
        as_of = number(snapshot["as_of"])
        if as_of <= 0:
            raise Rejected("策略估值时间无效")
        values = {}
        for key in ("cash_balance", "position_market_value", "equity",
                    "net_allocated_capital", "net_pnl"):
            values[key] = number(snapshot[key])
        if (values["cash_balance"] < 0 or values["position_market_value"] < 0
                or values["equity"] != values["cash_balance"] + values["position_market_value"]
                or values["net_pnl"] != values["equity"] - values["net_allocated_capital"]):
            raise Rejected("策略估值快照不一致")
        capital_return = snapshot["capital_return"]
        if capital_return is not None:
            capital_return = number(capital_return)
        expected_return = (
            values["net_pnl"] / values["net_allocated_capital"] * 100
            if values["net_allocated_capital"] > 0 else None
        )
        if capital_return != expected_return:
            raise Rejected("策略收益率快照不一致")
        mark_price = snapshot["mark_price"]
        if mark_price is not None:
            mark_price = positive(mark_price)
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            exists = connection.execute(
                "SELECT updated_at FROM strategies WHERE id=? AND scope_hash=? AND status!='ARCHIVED'",
                (strategy_id, scope_hash),
            ).fetchone()
            if exists is None:
                raise Rejected("找不到策略")
            if expected_update is not None and exists["updated_at"] != expected_update:
                raise Rejected("策略账本已更新，请重新获取估值")
            previous = connection.execute(
                "SELECT as_of FROM strategy_snapshots WHERE scope_hash=? AND strategy_id=? "
                "AND snapshot_date=?",
                (scope_hash, strategy_id, snapshot["date"]),
            ).fetchone()
            if previous is not None and as_of < number(previous["as_of"]):
                raise Rejected("策略估值快照不能倒退")
            connection.execute(
                "INSERT INTO strategy_snapshots(scope_hash,strategy_id,snapshot_date,as_of,cash_balance,"
                "position_market_value,equity,net_allocated_capital,net_pnl,capital_return,mark_price) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(scope_hash,strategy_id,snapshot_date) "
                "DO UPDATE SET as_of=excluded.as_of,cash_balance=excluded.cash_balance,"
                "position_market_value=excluded.position_market_value,equity=excluded.equity,"
                "net_allocated_capital=excluded.net_allocated_capital,net_pnl=excluded.net_pnl,"
                "capital_return=excluded.capital_return,mark_price=excluded.mark_price",
                (scope_hash, strategy_id, snapshot["date"], float(as_of),
                 str(values["cash_balance"]), str(values["position_market_value"]),
                 str(values["equity"]), str(values["net_allocated_capital"]),
                 str(values["net_pnl"]), None if capital_return is None else str(capital_return),
                 None if mark_price is None else str(mark_price)),
            )
            row = connection.execute(
                "SELECT snapshot_date,as_of,cash_balance,position_market_value,equity,"
                "net_allocated_capital,net_pnl,capital_return,mark_price FROM strategy_snapshots "
                "WHERE scope_hash=? AND strategy_id=? AND snapshot_date=?",
                (scope_hash, strategy_id, snapshot["date"]),
            ).fetchone()
            connection.commit()
        return dict(row)

    def performance_history(self, scope, strategy_id):
        scope_hash = self._scope(scope)
        with self._connection() as connection:
            exists = connection.execute(
                "SELECT 1 FROM strategies WHERE id=? AND scope_hash=?",
                (strategy_id, scope_hash),
            ).fetchone()
            if exists is None:
                raise Rejected("找不到策略")
            rows = connection.execute(
                "SELECT snapshot_date,as_of,cash_balance,position_market_value,equity,"
                "net_allocated_capital,net_pnl,capital_return,mark_price FROM strategy_snapshots "
                "WHERE scope_hash=? AND strategy_id=? ORDER BY snapshot_date",
                (scope_hash, strategy_id),
            ).fetchall()
        return [dict(row) for row in rows]

    def record_capital_event(self, scope, strategy_id, event_type, amount, peer_strategy_id=None):
        scope_hash = self._scope(scope)
        value = positive(amount)
        if value != value.quantize(Decimal(".01")):
            raise Rejected("资金流水最多支持两位小数")
        if not isinstance(event_type, str) or event_type not in {"ALLOCATION", "WITHDRAWAL", "TRANSFER"}:
            raise Rejected("资金流水类型无效")
        if peer_strategy_id is not None and not isinstance(peer_strategy_id, str):
            raise Rejected("资金转账目标无效")
        if (event_type == "TRANSFER") != (peer_strategy_id is not None):
            raise Rejected("资金转账目标无效")
        now = float(self.clock())
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            source = connection.execute(
                "SELECT config, status, position_quantity, unresolved_orders FROM strategies "
                "WHERE id = ? AND scope_hash = ?",
                (strategy_id, scope_hash),
            ).fetchone()
            if source is None or source["status"] == "ARCHIVED":
                raise Rejected("找不到可调整资金的策略")
            if source["status"] != "DISABLED" or number(source["position_quantity"]) != 0 or source["unresolved_orders"]:
                raise Rejected("仅无持仓、无未解决订单的关闭策略可调整资金")
            source_config = json.loads(source["config"])
            events = connection.execute(
                "SELECT type, amount FROM capital_events WHERE strategy_id = ? AND scope_hash = ?",
                (strategy_id, scope_hash),
            ).fetchall()
            current_capital = net_allocated_capital([dict(row) for row in events])
            if event_type in {"WITHDRAWAL", "TRANSFER"}:
                # Cap at actual virtual cash, not net allocated capital:
                # after a realized loss, withdrawing the full allocated
                # amount would drive cash negative and break valuation.
                cash = current_capital
                for fill in connection.execute(
                        "SELECT o.side, f.quantity, f.price, f.commission "
                        "FROM strategy_fills f JOIN strategy_orders o "
                        "ON o.order_ref=f.order_ref "
                        "WHERE f.strategy_id=? AND f.scope_hash=?",
                        (strategy_id, scope_hash)):
                    notional = number(fill["quantity"]) * number(fill["price"])
                    fee = number(fill["commission"])
                    cash += -notional - fee if fill["side"] == "BUY" else notional - fee
                if value > min(current_capital, cash):
                    raise Rejected("资金流水不能超过策略可用现金")

            transfer_id = secrets.token_urlsafe(18) if event_type == "TRANSFER" else None
            entries = []
            if event_type == "TRANSFER":
                peer = connection.execute(
                    "SELECT config, status, position_quantity, unresolved_orders FROM strategies "
                    "WHERE id = ? AND scope_hash = ?",
                    (peer_strategy_id, scope_hash),
                ).fetchone()
                if peer is None or peer_strategy_id == strategy_id or peer["status"] != "DISABLED":
                    raise Rejected("找不到可接收转账的策略")
                if number(peer["position_quantity"]) != 0 or peer["unresolved_orders"]:
                    raise Rejected("目标策略存在持仓或未解决订单")
                peer_config = json.loads(peer["config"])
                if (peer_config["currency"], peer_config["trading_mode"]) != (
                    source_config["currency"], source_config["trading_mode"]
                ):
                    raise Rejected("转账策略必须使用相同币种和交易模式")
                peer_events = connection.execute(
                    "SELECT type, amount FROM capital_events WHERE strategy_id = ? AND scope_hash = ?",
                    (peer_strategy_id, scope_hash),
                ).fetchall()
                net_allocated_capital([dict(row) for row in peer_events])
                entries = [
                    (strategy_id, "TRANSFER_OUT", transfer_id),
                    (peer_strategy_id, "TRANSFER_IN", transfer_id),
                ]
            else:
                entries = [(strategy_id, event_type, None)]

            for target_id, kind, event_id in entries:
                connection.execute(
                    "INSERT INTO capital_events(id, strategy_id, scope_hash, type, amount, transfer_id, created_at) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?)",
                    (secrets.token_urlsafe(18), target_id, scope_hash, kind, str(value), event_id, now),
                )
            target_ids = tuple(dict.fromkeys(item[0] for item in entries))
            connection.execute(
                "UPDATE strategies SET updated_at = ? WHERE id IN (%s) AND scope_hash = ?" % (
                    ",".join("?" for _ in target_ids)
                ),
                (now, *target_ids, scope_hash),
            )
            connection.commit()
        return {"type": event_type, "amount": str(value), **({"transfer_id": transfer_id} if transfer_id else {})}
