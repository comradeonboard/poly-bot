"""SQLite journal for trades, events and equity snapshots."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from .models import Trade


class Storage:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.state_path = path.parent / "paper_state.json"
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS trades (
                    id TEXT PRIMARY KEY,
                    ts REAL NOT NULL,
                    market_id TEXT NOT NULL,
                    question TEXT,
                    action TEXT NOT NULL,
                    side TEXT NOT NULL,
                    shares REAL NOT NULL,
                    price REAL NOT NULL,
                    amount REAL NOT NULL,
                    mode TEXT NOT NULL,
                    pnl REAL DEFAULT 0,
                    reason TEXT
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    level TEXT NOT NULL,
                    message TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    equity REAL NOT NULL,
                    cash REAL NOT NULL,
                    exposure REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ticks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    market_id TEXT NOT NULL,
                    category TEXT,
                    asset TEXT,
                    mid REAL NOT NULL,
                    bid REAL NOT NULL,
                    ask REAL NOT NULL,
                    imbalance REAL NOT NULL,
                    window_end REAL
                );
                CREATE INDEX IF NOT EXISTS idx_ticks_market_ts ON ticks (market_id, ts);
                """
            )
            self.conn.commit()

    def record_trade(self, trade: Trade) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO trades VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    trade.id, trade.timestamp, trade.market_id, trade.question,
                    trade.action, trade.side, trade.shares, trade.price,
                    trade.amount, trade.mode, trade.pnl, trade.reason,
                ),
            )
            self.conn.commit()

    def log(self, level: str, message: str) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT INTO events (ts, level, message) VALUES (?,?,?)",
                (time.time(), level, str(message)[:1000]),
            )
            self.conn.commit()

    def record_tick(
        self, ts: float, market_id: str, category: str, asset: str,
        mid: float, bid: float, ask: float, imbalance: float, window_end: float,
    ) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT INTO ticks (ts, market_id, category, asset, mid, bid, ask, imbalance, window_end) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (ts, market_id, category, asset, mid, bid, ask, imbalance, window_end),
            )
            self.conn.commit()

    def prune_ticks(self, days: int = 7) -> int:
        cutoff = time.time() - days * 86400
        with self.lock:
            cursor = self.conn.execute("DELETE FROM ticks WHERE ts < ?", (cutoff,))
            self.conn.commit()
            return cursor.rowcount

    def get_ticks(self, market_id: str | None = None, limit: int = 100000) -> list[dict]:
        with self.lock:
            if market_id:
                rows = self.conn.execute(
                    "SELECT * FROM ticks WHERE market_id = ? ORDER BY ts ASC LIMIT ?",
                    (market_id, limit),
                ).fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT * FROM ticks ORDER BY ts ASC LIMIT ?", (limit,)
                ).fetchall()
        return [dict(row) for row in rows]

    def snapshot(self, equity: float, cash: float, exposure: float) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT INTO snapshots (ts, equity, cash, exposure) VALUES (?,?,?,?)",
                (time.time(), equity, cash, exposure),
            )
            self.conn.commit()

    def get_trades(self, limit: int = 100) -> list[dict]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM trades ORDER BY ts DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    def get_logs(self, limit: int = 200) -> list[dict]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    def get_snapshots(self, limit: int = 200) -> list[dict]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM snapshots ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in reversed(rows)]

    def daily_realized_pnl(self) -> float:
        start = time.time() - 86400
        with self.lock:
            row = self.conn.execute(
                "SELECT COALESCE(SUM(pnl), 0) AS total FROM trades WHERE ts >= ? AND action = 'SELL'",
                (start,),
            ).fetchone()
        return float(row["total"])

    def daily_trade_count(self) -> int:
        start = time.time() - 86400
        with self.lock:
            row = self.conn.execute(
                "SELECT COUNT(*) AS n FROM trades WHERE ts >= ? AND action = 'BUY'", (start,)
            ).fetchone()
        return int(row["n"])

    @staticmethod
    def pretty(event: dict) -> str:
        return json.dumps(event, sort_keys=True)
