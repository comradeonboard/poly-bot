"""Bot lifecycle, risk gates and the polling loop for Up/Down markets."""
from __future__ import annotations

import asyncio
import logging
import time

from .brokers import BrokerError, make_broker
from .config import Settings
from .discovery import MarketDiscovery
from .market_data import MarketData
from .models import Market, Quote, Signal
from .storage import Storage
from .strategy import Strategy

log = logging.getLogger(__name__)


class BotEngine:
    def __init__(self, settings: Settings, storage: Storage):
        self.settings = settings
        self.storage = storage
        self.data = MarketData(settings.book_workers)
        self.discovery = MarketDiscovery(settings, self.data.client)
        self.strategy = Strategy(settings)
        self.broker = make_broker(settings, storage.state_path)
        self.history: dict[str, list[tuple[float, float]]] = {}
        self.quotes: dict[str, Quote] = {}
        self.markets: dict[str, Market] = {}
        self.status = "stopped"
        self.task: asyncio.Task | None = None
        self.stop_event = asyncio.Event()
        self.started_at: float | None = None
        self.tick_count = 0
        self.tick_written = 0
        self.last_tick = 0.0
        self.last_error = ""
        self.kill_switch = False
        self.reference_equity = settings.bankroll

    # ---------------------------------------------------------------- lifecycle
    async def start(self) -> dict:
        self.settings.validate()
        if self.status in {"running", "stopping"}:
            return self.snapshot()
        self.stop_event = asyncio.Event()
        self.kill_switch = False
        self.last_error = ""
        self.task = asyncio.create_task(self._loop(), name="poly-bot-loop")
        self.status = "running"
        self.started_at = time.time()
        self._log("info", f"Bot started in {self.settings.mode} mode | categories: {','.join(self.settings.categories)}")
        return self.snapshot()

    async def stop(self, close_positions: bool = False) -> dict:
        if self.status == "stopped":
            return self.snapshot()
        self.status = "stopping"
        self.stop_event.set()
        if self.task is not None:
            try:
                await asyncio.wait_for(self.task, timeout=15)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self.task.cancel()
            self.task = None
        if close_positions:
            await self.close_all("manual stop with position close")
        self.status = "stopped"
        self.started_at = None
        self._log("info", "Bot stopped")
        return self.snapshot()

    async def shutdown(self) -> None:
        await self.stop()
        await self.data.close()
        await self.broker.close()

    # ------------------------------------------------------------------- loop
    async def _loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                await self._tick()
                self.tick_count += 1
                self.last_tick = time.time()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                self._log("error", f"Tick failed: {self.last_error}")
            try:
                await asyncio.wait_for(
                    self.stop_event.wait(), timeout=self.settings.poll_seconds
                )
            except asyncio.TimeoutError:
                continue

    async def _tick(self) -> None:
        markets = await self.discovery.discover()
        self.markets = {market.id: market for market in markets}
        if not markets:
            self._log("warning", "No Up/Down markets discovered")
            return

        quotes = await self.data.fetch_quotes(markets)
        self.quotes = quotes
        now = time.time()

        for market_id, quote in quotes.items():
            market = self.markets[market_id]
            self.storage.record_tick(
                now, market_id, market.category, market.asset, quote.mid,
                quote.yes_bid, quote.yes_ask, quote.imbalance, market.window_end,
            )
            self.tick_written += 1
            series = self.history.setdefault(market_id, [])
            series.append((now, quote.mid))
            max_len = max(self.settings.momentum_window * 2, self.settings.min_history * 2)
            if len(series) > max_len:
                del series[: len(series) - max_len]

        if self.tick_written % 1000 == 0:
            removed = self.storage.prune_ticks(7)
            if removed:
                self._log("info", f"Pruned {removed} old ticks")

        self._check_kill_switch()

        # Exits first: a position that is about to resolve must never block risk.
        for market_id, position in list(self.broker.positions.items()):
            quote = quotes.get(market_id)
            market = self.markets.get(market_id)
            if quote is None:
                if market and market.window_end and market.window_end - now < self.settings.force_exit_seconds:
                    self._log("warning", f"No quote to close expiring position {market_id}")
                continue
            signal = self.strategy.evaluate(
                market or self._market_from_position(position),
                quote,
                self.history.get(market_id, []),
                position,
                now,
            )
            if signal.action == "EXIT":
                await self._execute_exit(position, quote, signal)

        if self.kill_switch:
            return

        for market in markets:
            quote = quotes.get(market.id)
            if quote is None or market.id in self.broker.positions:
                continue
            ok, _reason = self.strategy.is_tradable(market, quote, now)
            if not ok:
                continue
            signal = self.strategy.evaluate(
                market, quote, self.history.get(market.id, []), None, now
            )
            side = Strategy.signal_side(signal.action)
            if side is None or signal.edge <= 0:
                continue
            if not self._risk_allows():
                break
            amount = min(
                self.settings.max_trade,
                self.settings.max_exposure - self.broker.exposure(),
            )
            if amount < 1:
                break
            try:
                trade = await self.broker.buy(market, side, amount, quote, signal.reason)
                position = self.broker.positions.get(market.id)
                if position:
                    position.window_end = market.window_end
                    position.category = market.category
                self.storage.record_trade(trade)
                self._log(
                    "info",
                    f"BUY [{market.category}] {market.question[:60]} | {side} ${trade.amount:.2f} | {signal.reason}",
                )
            except BrokerError as exc:
                self.last_error = str(exc)
                self._log("error", f"Buy skipped: {exc}")

        equity = self.broker.equity(quotes)
        exposure = self.broker.exposure()
        self.storage.snapshot(equity, getattr(self.broker, "cash", 0.0), exposure)

    @staticmethod
    def _market_from_position(position):
        return Market(
            id=position.market_id, question=position.question, slug=position.market_id,
            condition_id="", yes_token=position.yes_token, no_token=position.no_token,
            window_end=position.window_end, category=position.category,
        )

    # ------------------------------------------------------------------- risk
    def _risk_allows(self) -> bool:
        if self.kill_switch:
            return False
        if len(self.broker.positions) >= self.settings.max_positions:
            return False
        if self.broker.exposure() >= self.settings.max_exposure:
            return False
        if self.storage.daily_trade_count() >= self.settings.daily_trade_cap:
            return False
        return True

    def _check_kill_switch(self) -> None:
        realized = self.storage.daily_realized_pnl()
        limit = -self.reference_equity * self.settings.max_daily_loss_pct
        if realized <= limit and not self.kill_switch:
            self.kill_switch = True
            self._log("error", f"KILL SWITCH: daily loss {realized:.2f} breached {limit:.2f}")

    async def _execute_exit(self, position, quote: Quote, signal: Signal) -> None:
        try:
            trade = await self.broker.sell(position, quote, signal.reason)
            self.storage.record_trade(trade)
            self._log(
                "info",
                f"SELL {position.question[:60]} | {position.side} pnl {trade.pnl:+.2f} | {signal.reason}",
            )
        except BrokerError as exc:
            self.last_error = str(exc)
            self._log("error", f"Sell failed: {exc}")

    async def close_all(self, reason: str = "manual close") -> None:
        for market_id, position in list(self.broker.positions.items()):
            quote = self.quotes.get(market_id)
            if quote is None:
                self._log("warning", f"No quote for {market_id}; cannot close")
                continue
            await self._execute_exit(position, quote, Signal("EXIT", reason))

    # ------------------------------------------------------------------ state
    def _log(self, level: str, message: str) -> None:
        getattr(log, level)(message)
        self.storage.log(level, message)

    def snapshot(self) -> dict:
        now = time.time()
        positions = [
            position.to_dict(
                current_price=self._position_price(position, self.quotes.get(position.market_id)),
                now=now,
            )
            for position in self.broker.positions.values()
        ]
        equity = self.broker.equity(self.quotes)
        categories: dict[str, int] = {}
        for market in self.markets.values():
            categories[market.category] = categories.get(market.category, 0) + 1
        uptime = (time.time() - self.started_at) if self.started_at else 0.0
        return {
            "status": self.status,
            "mode": self.settings.mode,
            "live_unlocked": self.settings.allow_live,
            "kill_switch": self.kill_switch,
            "ticks": self.tick_count,
            "ticks_recorded": self.tick_written,
            "last_tick": self.last_tick,
            "uptime_seconds": round(uptime, 1),
            "tracked_markets": len(self.quotes),
            "categories": categories,
            "equity": round(equity, 2),
            "cash": round(getattr(self.broker, "cash", 0.0), 2),
            "exposure": round(self.broker.exposure(), 2),
            "realized_pnl": round(self.broker.realized_pnl, 2),
            "daily_realized_pnl": round(self.storage.daily_realized_pnl(), 2),
            "trades_today": self.storage.daily_trade_count(),
            "win_rate": self._win_rate(),
            "positions": positions,
            "last_error": self.last_error,
        }

    def _win_rate(self) -> float:
        with self.storage.lock:
            row = self.storage.conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END),0) AS wins "
                "FROM trades WHERE action = 'SELL'"
            ).fetchone()
        return round(row["wins"] / row["n"] * 100, 1) if row["n"] else 0.0

    @staticmethod
    def _position_price(position, quote: Quote | None) -> float | None:
        if quote is None:
            return None
        if position.side == "YES":
            return quote.yes_bid
        if position.side == "NO":
            return quote.no_bid
        return quote.yes_bid + quote.no_bid
