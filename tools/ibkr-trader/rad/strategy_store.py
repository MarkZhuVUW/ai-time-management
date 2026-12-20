"""Private SQLite persistence for strategy configurations and capital events."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time
from contextlib import contextmanager
from decimal import Decimal

from .risk import Rejected, number, positive
from .strategy_accounting import MAX_SAVED_STRATEGIES, net_allocated_capital, validate_strategy_config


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
            """)
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(capital_events)")}
            if "transfer_id" not in columns:
                connection.execute("ALTER TABLE capital_events ADD COLUMN transfer_id TEXT")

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

    @staticmethod
    def _row(row):
        if row is None:
            return None
        return {
            "id": row["id"],
            **json.loads(row["config"]),
            "status": row["status"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def create(self, scope, config):
        scope_hash = self._scope(scope)
        normalized = validate_strategy_config(config)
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

    def update(self, scope, strategy_id, config):
        scope_hash = self._scope(scope)
        normalized = validate_strategy_config(config)
        now = float(self.clock())
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = connection.execute(
                "SELECT config FROM strategies WHERE id = ? AND scope_hash = ? AND status != 'ARCHIVED'",
                (strategy_id, scope_hash),
            ).fetchone()
            if current is None:
                raise Rejected("找不到可编辑的策略")
            previous = json.loads(current["config"])
            if normalized["allocated_capital"] != previous["allocated_capital"]:
                raise Rejected("初始资金不可编辑；请通过资金流水调整")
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
                "SELECT position_quantity, unresolved_orders FROM strategies "
                "WHERE id = ? AND scope_hash = ? AND status != 'ARCHIVED'",
                (strategy_id, scope_hash),
            ).fetchone()
            if row is None:
                raise Rejected("找不到可归档的策略")
            if number(row["position_quantity"]) != 0 or row["unresolved_orders"]:
                raise Rejected("存在未平仓头寸或未解决订单，不能归档")
            connection.execute(
                "UPDATE strategies SET status = 'ARCHIVED', archived_at = ?, updated_at = ? "
                "WHERE id = ? AND scope_hash = ?",
                (now, now, strategy_id, scope_hash),
            )
            connection.commit()
        return {"id": strategy_id, "status": "ARCHIVED"}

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
            if event_type in {"WITHDRAWAL", "TRANSFER"} and value > current_capital:
                raise Rejected("资金流水不能超过策略净投入资本")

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
