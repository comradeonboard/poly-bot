"""Execution layer. Paper fills walk the real order book; live fills use the official SDK."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING

from .config import Settings
from .models import Market, Position, Quote, Trade, new_id

if TYPE_CHECKING:
    from .storage import Storage

log = logging.getLogger(__name__)


class BrokerError(RuntimeError):
    pass


def _dec(value) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError):
        return Decimal("0")


def _walk_buy(levels: list[list[float]], budget: float) -> tuple[float, float, float]:
    """Walk ask levels with a USD budget. Returns (shares, avg price, cost)."""
    spent = 0.0
    shares = 0.0
    for price, size in levels or []:
        if price <= 0 or size <= 0 or budget - spent <= 1e-9:
            break
        spend = min(budget - spent, price * size)
        shares += spend / price
        spent += spend
    if shares <= 0 or spent <= 0:
        return 0.0, 0.0, 0.0
    return shares, spent / shares, spent


def _walk_sell(levels: list[list[float]], shares: float) -> tuple[float, float, float]:
    """Walk bid levels with a share quantity. Returns (filled, avg price, proceeds)."""
    filled = 0.0
    proceeds = 0.0
    remaining = shares
    for price, size in levels or []:
        if remaining <= 1e-9 or price <= 0 or size <= 0:
            break
        take = min(remaining, size)
        proceeds += take * price
        filled += take
        remaining -= take
    if filled <= 0:
        return 0.0, 0.0, 0.0
    return filled, proceeds / filled, proceeds


class PaperBroker:
    """Simulated execution with realistic book slippage and no fees."""

    def __init__(self, settings: Settings, state_path: Path):
        self.settings = settings
        self.state_path = state_path
        self.cash = settings.bankroll
        self.realized_pnl = 0.0
        self.positions: dict[str, Position] = {}
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.load()

    def load(self) -> None:
        if not self.state_path.exists():
            return
        try:
            state = json.loads(self.state_path.read_text())
            self.cash = float(state.get("cash", self.settings.bankroll))
            self.realized_pnl = float(state.get("realized_pnl", 0.0))
            self.positions = {
                key: Position(**value) for key, value in state.get("positions", {}).items()
            }
        except (OSError, ValueError, TypeError) as exc:
            log.warning("Could not load paper state: %s", exc)

    def save(self) -> None:
        state = {
            "cash": self.cash,
            "realized_pnl": self.realized_pnl,
            "positions": {key: asdict(value) for key, value in self.positions.items()},
        }
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2))
        tmp.replace(self.state_path)

    @staticmethod
    def _levels(quote: Quote, side: str, action: str) -> list[list[float]]:
        key = f"{side.lower()}_{'asks' if action == 'buy' else 'bids'}"
        levels = quote.depth.get(key) or []
        if not levels:
            price = quote.price_for(side) if action == "buy" else quote.bid_for(side)
            levels = [[price, 1e9]]
        return levels

    async def buy(
        self, market: Market, side: str, amount: float, quote: Quote, reason: str
    ) -> Trade:
        amount = min(amount, self.cash, self.settings.max_trade)
        if amount <= 0:
            raise BrokerError("no cash available")

        if side == "BOTH":
            half = amount / 2
            yes_shares, yes_price, _ = _walk_buy(self._levels(quote, "YES", "buy"), half)
            no_shares, no_price, _ = _walk_buy(self._levels(quote, "NO", "buy"), half)
            shares = min(yes_shares, no_shares)
            entry = yes_price + no_price
        else:
            shares, entry, _ = _walk_buy(self._levels(quote, side, "buy"), amount)
        if shares <= 0 or entry <= 0:
            raise BrokerError("no liquidity for buy")

        cost = shares * entry
        self.cash -= cost
        position = Position(
            market_id=market.id, question=market.question, side=side,
            shares=shares, entry_price=entry, cost=cost, opened_at=time.time(),
            yes_token=market.yes_token, no_token=market.no_token, peak_price=entry,
        )
        self.positions[market.id] = position
        self.save()
        log.info("PAPER BUY %s %s %.2f shares @ %.4f", market.id, side, shares, entry)
        return Trade(
            id=new_id(), timestamp=time.time(), market_id=market.id,
            question=market.question, action="BUY", side=side, shares=shares,
            price=entry, amount=cost, mode="paper", reason=reason,
        )

    async def sell(self, position: Position, quote: Quote, reason: str) -> Trade:
        if position.side == "BOTH":
            half = position.shares / 2
            _, yes_price, yes_proceeds = _walk_sell(self._levels(quote, "YES", "sell"), half)
            _, no_price, no_proceeds = _walk_sell(self._levels(quote, "NO", "sell"), half)
            filled = half * 2
            avg = yes_price + no_price
            proceeds = yes_proceeds + no_proceeds
        else:
            filled, avg, proceeds = _walk_sell(self._levels(quote, position.side, "sell"), position.shares)
        if filled <= 0 or proceeds <= 0:
            raise BrokerError("no liquidity for sell")

        pnl = proceeds - position.cost
        self.cash += proceeds
        self.realized_pnl += pnl
        self.positions.pop(position.market_id, None)
        self.save()
        log.info("PAPER SELL %s %s pnl %.2f", position.market_id, position.side, pnl)
        return Trade(
            id=new_id(), timestamp=time.time(), market_id=position.market_id,
            question=position.question, action="SELL", side=position.side,
            shares=filled, price=avg, amount=proceeds, mode="paper",
            pnl=pnl, reason=reason,
        )

    def equity(self, quotes: dict[str, Quote]) -> float:
        total = self.cash
        for market_id, position in self.positions.items():
            quote = quotes.get(market_id)
            if quote is None:
                total += position.cost
            elif position.side == "YES":
                total += position.shares * quote.yes_bid
            elif position.side == "NO":
                total += position.shares * quote.no_bid
            else:
                total += position.shares * (quote.yes_bid + quote.no_bid)
        return total

    def exposure(self) -> float:
        return sum(position.cost for position in self.positions.values())

    async def close(self) -> None:
        self.save()


class LiveBroker:
    """Trades through Polymarket's official SDK. Fails closed on errors."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.client = None
        self.realized_pnl = 0.0
        self.positions: dict[str, Position] = {}
        self.cash = 0.0

    async def _ensure_client(self):
        if self.client is not None:
            return self.client
        try:
            from polymarket import AsyncSecureClient
        except ImportError as exc:  # pragma: no cover
            raise BrokerError(
                "polymarket-client is not installed; run .venv/bin/pip install -r requirements.txt"
            ) from exc
        kwargs = {"private_key": self.settings.private_key}
        if self.settings.wallet_address:
            kwargs["wallet"] = self.settings.wallet_address
        self.client = await AsyncSecureClient.create(**kwargs)
        log.info("Live CLOB client authenticated")
        return self.client

    async def buy(
        self, market: Market, side: str, amount: float, quote: Quote, reason: str
    ) -> Trade:
        client = await self._ensure_client()
        amount = min(amount, self.settings.max_trade)
        legs = ["YES", "NO"] if side == "BOTH" else [side]
        per_leg = amount / len(legs)
        total_cost = Decimal("0")
        total_shares = Decimal("0")
        for leg in legs:
            asset_id = market.yes_token if leg == "YES" else market.no_token
            try:
                estimate = await client.estimate_market_price(
                    asset_id=asset_id, side="BUY", amount=f"{per_leg:.4f}", order_type="FAK"
                )
                response = await client.place_market_order(
                    asset_id=asset_id, side="BUY", amount=f"{per_leg:.4f}",
                    max_price=estimate, max_spend=f"{per_leg:.4f}", order_type="FAK",
                )
            except Exception as exc:
                raise BrokerError(f"live buy failed for {leg}: {exc}") from exc
            if not getattr(response, "ok", False):
                raise BrokerError(
                    f"live buy rejected for {leg}: {getattr(response, 'message', 'unknown')}"
                )
            shares = _dec(getattr(response, "taking_amount", 0)) / Decimal(1_000_000)
            cost = _dec(getattr(response, "making_amount", 0)) / Decimal(1_000_000)
            if shares <= 0:
                shares = _dec(per_leg) / max(_dec(estimate), Decimal("0.0001"))
                cost = _dec(per_leg)
            total_shares += shares
            total_cost += cost
        if total_shares <= 0:
            raise BrokerError("live buy returned zero shares")

        entry = float(total_cost / total_shares)
        position = Position(
            market_id=market.id, question=market.question, side=side,
            shares=float(total_shares), entry_price=entry, cost=float(total_cost),
            opened_at=time.time(), yes_token=market.yes_token, no_token=market.no_token,
            peak_price=entry,
        )
        self.positions[market.id] = position
        log.info("LIVE BUY %s %s %.2f shares @ %.4f", market.id, side, position.shares, entry)
        return Trade(
            id=new_id(), timestamp=time.time(), market_id=market.id,
            question=market.question, action="BUY", side=side, shares=position.shares,
            price=entry, amount=position.cost, mode="live", reason=reason,
        )

    async def sell(self, position: Position, quote: Quote, reason: str) -> Trade:
        client = await self._ensure_client()
        legs = ["YES", "NO"] if position.side == "BOTH" else [position.side]
        shares_per_leg = position.shares / len(legs)
        total_proceeds = Decimal("0")
        for leg in legs:
            asset_id = position.yes_token if leg == "YES" else position.no_token
            if not asset_id:
                continue
            try:
                estimate = await client.estimate_market_price(
                    asset_id=asset_id, side="SELL", shares=f"{shares_per_leg:.4f}", order_type="FAK"
                )
                response = await client.place_market_order(
                    asset_id=asset_id, side="SELL", shares=f"{shares_per_leg:.4f}",
                    min_price=estimate, order_type="FAK",
                )
            except Exception as exc:
                raise BrokerError(f"live sell failed for {leg}: {exc}") from exc
            if not getattr(response, "ok", False):
                raise BrokerError(
                    f"live sell rejected for {leg}: {getattr(response, 'message', 'unknown')}"
                )
            total_proceeds += _dec(getattr(response, "taking_amount", 0)) / Decimal(1_000_000)
        proceeds = float(total_proceeds)
        pnl = proceeds - position.cost
        self.realized_pnl += pnl
        self.positions.pop(position.market_id, None)
        log.info("LIVE SELL %s pnl %.2f", position.market_id, pnl)
        return Trade(
            id=new_id(), timestamp=time.time(), market_id=position.market_id,
            question=position.question, action="SELL", side=position.side,
            shares=position.shares, price=proceeds / position.shares if position.shares else 0,
            amount=proceeds, mode="live", pnl=pnl, reason=reason,
        )

    def equity(self, quotes: dict[str, Quote]) -> float:
        return sum(position.cost for position in self.positions.values()) + self.cash

    def exposure(self) -> float:
        return sum(position.cost for position in self.positions.values())

    async def close(self) -> None:
        if self.client is not None:
            try:
                await self.client.close()
            except Exception as exc:  # pragma: no cover
                log.warning("Live client close failed: %s", exc)
            self.client = None


def make_broker(settings: Settings, state_path: Path) -> PaperBroker | LiveBroker:
    if settings.mode == "live":
        return LiveBroker(settings)
    return PaperBroker(settings, state_path)
