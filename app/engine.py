"""Bot lifecycle, risk gates and the polling loop for Up/Down markets."""
from __future__ import annotations

import asyncio
import logging
import time

from .brokers import BrokerError, make_broker
from .config import Settings
from .discovery import MarketDiscovery
from .maker import Inventory, can_quote, quote_prices, should_merge
from .market_data import MarketData
from .models import Market, Quote, Signal, Trade, new_id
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
        self.inventories: dict[str, Inventory] = dict(self.broker.inventories)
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

        # Legacy directional positions from older runs must exit before new entries.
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

        if self.settings.strategy == "pair":
            await self._pair_entries(markets, quotes, now)
            self.storage.snapshot(
                self.broker.equity(quotes),
                getattr(self.broker, "cash", 0.0),
                self.broker.exposure(),
            )
            return

        # Maker inventories are closed when their window disappears from discovery.
        for market_id, inventory in list(self.inventories.items()):
            if market_id in quotes:
                continue
            market = self.markets.get(market_id) or self._market_from_inventory(inventory)
            quote = quotes.get(market_id)
            if quote is None:
                await self.broker.cancel_quotes(market)
                continue
            pnl = await self.broker.close_inventory(market, inventory, quote, "window closed")
            self._record_maker_close(market, inventory, pnl, "window closed")
            self._drop_inventory(market_id)

        for market in markets:
            quote = quotes.get(market.id)
            if quote is None:
                continue
            inventory = self.inventories.get(market.id)
            if inventory is None:
                inventory = Inventory(
                    market_id=market.id, question=market.question,
                    condition_id=market.condition_id, yes_token=market.yes_token,
                    no_token=market.no_token, category=market.category,
                    window_end=market.window_end, opened_at=now,
                )
                self.inventories[market.id] = inventory
                self.broker.inventories[market.id] = inventory
            inventory.question = market.question
            inventory.condition_id = market.condition_id
            inventory.window_end = market.window_end

            before_shares = inventory.yes_shares + inventory.no_shares
            filled_cost = await self.broker.sync_fills(market, inventory, quote)
            if filled_cost > 0:
                new_shares = inventory.yes_shares + inventory.no_shares - before_shares
                self._record_maker_fill(market, inventory, new_shares, filled_cost)

            if should_merge(inventory, self.settings):
                pairs = inventory.pairs
                pnl = await self.broker.merge(market, inventory)
                if pnl > 0:
                    self._record_maker_close(market, inventory, pnl, "merge", shares=pairs, amount=pairs)

            remaining = market.window_end - now if market.window_end else 1e9
            if remaining <= self.settings.force_exit_seconds:
                pnl = await self.broker.close_inventory(
                    market, inventory, quote, "forced pre-resolution exit"
                )
                self._record_maker_close(
                    market, inventory, pnl, "forced pre-resolution exit"
                )
                self._drop_inventory(market.id)
                continue

            if self.kill_switch:
                continue
            ok, _reason = self.strategy.is_tradable(market, quote, now)
            if not ok:
                continue
            allowed, _reason = can_quote(inventory, self.settings, self.kill_switch)
            if not allowed:
                continue
            if not self._risk_allows():
                break
            budget = min(
                self.settings.quote_size,
                self.settings.max_exposure - self.broker.exposure(),
            )
            if budget < 1:
                continue
            yes_price, no_price = quote_prices(inventory, quote, self.settings)
            try:
                await self.broker.place_quotes(market, yes_price, no_price, budget, quote)
            except BrokerError as exc:
                self.last_error = str(exc)
                self._log("error", f"Quote skipped: {exc}")

        equity = self.broker.equity(quotes)
        exposure = self.broker.exposure()
        self.storage.snapshot(equity, getattr(self.broker, "cash", 0.0), exposure)

    async def _pair_entries(self, markets, quotes: dict[str, Quote], now: float) -> None:
        if self.kill_switch:
            return
        ceiling = 1.0 - self.settings.taker_fee_buffer - self.settings.pair_min_edge
        for market in markets:
            quote = quotes.get(market.id)
            if quote is None or market.id in self.broker.positions:
                continue
            ok, _reason = self.strategy.is_tradable(market, quote, now)
            if not ok:
                continue
            if not self._risk_allows():
                break
            cost = quote.yes_ask + quote.no_ask
            if cost > ceiling:
                continue
            edge = 1.0 - cost - self.settings.taker_fee_buffer
            amount = min(
                self.settings.max_trade,
                self.settings.max_exposure - self.broker.exposure(),
            )
            if amount < 1:
                continue
            reason = f"UP {quote.yes_ask:.2f} + DOWN {quote.no_ask:.2f} = {cost:.3f}, edge {edge:.3f}"
            try:
                trade = await self.broker.buy(market, "BOTH", amount, quote, reason)
                self.storage.record_trade(trade)
                self._log(
                    "info",
                    f"PAIR [{market.category}] {market.question[:55]} | "
                    f"{trade.shares:.0f} pairs @ {cost:.3f} | expected {edge:.3f}",
                )
            except BrokerError as exc:
                self.last_error = str(exc)
                self._log("error", f"Pair skipped: {exc}")

    def _drop_inventory(self, market_id: str) -> None:
        self.inventories.pop(market_id, None)
        self.broker.inventories.pop(market_id, None)

    @staticmethod
    def _market_from_inventory(inventory: Inventory) -> Market:
        return Market(
            id=inventory.market_id, question=inventory.question, slug=inventory.market_id,
            condition_id=inventory.condition_id, yes_token=inventory.yes_token,
            no_token=inventory.no_token, window_end=inventory.window_end,
            category=inventory.category,
        )

    def _maker_trade(
        self, market: Market, inventory: Inventory, action: str, shares: float,
        price: float, amount: float, pnl: float, reason: str,
    ) -> None:
        trade = Trade(
            id=new_id(), timestamp=time.time(), market_id=market.id,
            question=market.question, action=action, side="PAIR", shares=shares,
            price=price, amount=amount, mode=self.settings.mode, pnl=pnl, reason=reason,
        )
        self.storage.record_trade(trade)

    def _record_maker_fill(
        self, market: Market, inventory: Inventory, shares: float, cost: float
    ) -> None:
        if shares <= 0 or cost <= 0:
            return
        self._maker_trade(
            market, inventory, "BUY", shares, cost / shares, cost, 0.0, "maker fill",
        )
        self._log(
            "info",
            f"MAKER FILL [{market.category}] {market.question[:55]} | "
            f"{shares:.1f} shares ${cost:.2f} | pair cost {inventory.pair_cost:.3f}",
        )

    def _record_maker_close(
        self, market: Market, inventory: Inventory, pnl: float, reason: str,
        shares: float | None = None, amount: float | None = None,
    ) -> None:
        shares = shares if shares is not None else inventory.pairs
        if abs(pnl) < 1e-9 and shares <= 0:
            return
        amount = amount if amount is not None else inventory.exposure
        self._maker_trade(market, inventory, "SELL", shares, 1.0, amount, pnl, reason)
        self._log("info", f"MAKER {reason} {market.question[:55]} | pnl {pnl:+.2f}")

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
        for market_id, inventory in list(self.inventories.items()):
            market = self.markets.get(market_id) or self._market_from_inventory(inventory)
            quote = self.quotes.get(market_id)
            if quote is None:
                await self.broker.cancel_quotes(market)
                continue
            pnl = await self.broker.close_inventory(market, inventory, quote, reason)
            self._record_maker_close(market, inventory, pnl, reason)
            self._drop_inventory(market_id)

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
        for market_id, inventory in self.inventories.items():
            data = inventory.to_dict(self.quotes.get(market_id))
            positions.append({
                "market_id": market_id,
                "question": data["question"],
                "category": data["category"],
                "side": "PAIR",
                "shares": data["pairs"] or max(data["up_shares"], data["down_shares"]),
                "cost": data["exposure"],
                "current_price": data["pair_cost"],
                "unrealized_pnl": data["unrealized_pnl"],
                "seconds_to_end": data["seconds_to_end"],
                "pair_cost": data["pair_cost"],
                "balance": data["balance"],
                "residual": data["residual"],
            })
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
