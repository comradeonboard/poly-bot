"""Replay recorded ticks to measure real signal performance before risking money."""
from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import replace
from typing import Iterable

from .config import Settings
from .models import Market, Quote, Signal
from .storage import Storage
from .strategy import Strategy


def _quote_from_tick(tick: dict) -> Quote:
    bid = float(tick["bid"])
    ask = float(tick["ask"])
    imb = max(-0.95, min(0.95, float(tick["imbalance"])))
    bid_size = 1000 * (1 + imb)
    ask_size = 1000 * (1 - imb)
    return Quote(
        market_id=tick["market_id"],
        yes_bid=bid,
        yes_ask=ask,
        no_bid=round(1 - ask, 4),
        no_ask=round(1 - bid, 4),
        yes_bid_size=bid_size,
        yes_ask_size=ask_size,
        no_bid_size=ask_size,
        no_ask_size=bid_size,
    )


def _market_from_tick(tick: dict) -> Market:
    end = float(tick.get("window_end") or 0)
    return Market(
        id=tick["market_id"], question=tick["market_id"], slug=tick["market_id"],
        condition_id="", yes_token="yes", no_token="no",
        category=tick.get("category") or "", asset=tick.get("asset") or "",
        window_end=end, window_start=end - 300 if end else 0,
    )


def _metrics(closed: list[float]) -> dict:
    wins = [pnl for pnl in closed if pnl > 0]
    losses = [pnl for pnl in closed if pnl < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    for pnl in closed:
        equity += pnl
        peak = max(peak, equity)
        max_dd = min(max_dd, equity - peak)
    return {
        "trades": len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else 0.0,
        "total_pnl": round(sum(closed), 2),
        "avg_pnl": round(sum(closed) / len(closed), 2) if closed else 0.0,
        "profit_factor": round(gross_profit / gross_loss, 2) if gross_loss else 0.0,
        "max_drawdown": round(max_dd, 2),
        "expectancy": round(sum(closed) / len(closed), 4) if closed else 0.0,
    }


def run(settings: Settings, storage: Storage, days: float = 2.0, **overrides) -> dict:
    strategy = Strategy(replace(settings, **overrides) if overrides else settings)
    cutoff = time.time() - days * 86400
    ticks = [tick for tick in storage.get_ticks() if float(tick["ts"]) >= cutoff]

    by_market: dict[str, list[dict]] = defaultdict(list)
    for tick in ticks:
        by_market[tick["market_id"]].append(tick)

    closed: list[float] = []
    signals = 0
    for market_id, rows in by_market.items():
        rows.sort(key=lambda row: row["ts"])
        history: list[tuple[float, float]] = []
        entry = None  # (shares, cost, side, bid price, opened_at)
        for tick in rows:
            quote = _quote_from_tick(tick)
            market = _market_from_tick(tick)
            now = float(tick["ts"])
            signal: Signal = strategy.evaluate(market, quote, history, None if entry is None else _position(market_id, entry, now))
            history.append((now, quote.mid))
            if len(history) > settings.momentum_window * 2:
                history = history[-settings.momentum_window * 2 :]
            if quote.spread > settings.max_spread or not settings.min_price <= quote.mid <= settings.max_price:
                continue
            if entry is not None:
                exit_signal = signal if signal.action == "EXIT" else Signal("HOLD")
                remaining = (market.window_end or 0) - now
                if remaining <= settings.force_exit_seconds:
                    exit_signal = Signal("EXIT", "forced")
                if exit_signal.action == "EXIT":
                    exit_price = quote.yes_bid if entry[2] == "YES" else quote.no_bid
                    closed.append(entry[0] * exit_price - entry[1])
                    entry = None
                continue
            signals += 1
            if signal.action in {"BUY_YES", "BUY_NO"} and signal.edge > 0:
                price = quote.yes_ask if signal.action == "BUY_YES" else quote.no_ask
                if price <= 0:
                    continue
                amount = settings.max_trade
                entry = (amount / price, amount, "YES" if signal.action == "BUY_YES" else "NO", price, now)

    return {
        "days": days,
        "ticks": len(ticks),
        "markets": len(by_market),
        "signals_evaluated": signals,
        **_metrics(closed),
        "parameters": {
            "min_momentum": strategy.settings.min_momentum,
            "min_imbalance": strategy.settings.min_imbalance,
            "min_confidence": strategy.settings.min_confidence,
            "entry_z": strategy.settings.entry_z,
            "stop_loss_pct": strategy.settings.stop_loss_pct,
            "take_profit_pct": strategy.settings.take_profit_pct,
        },
    }


def _position(market_id: str, entry: tuple, now: float):
    from .models import Position

    return Position(
        market_id=market_id, question=market_id, side=entry[2], shares=entry[0],
        entry_price=entry[3], cost=entry[1], opened_at=entry[4],
    )


def sweep(settings: Settings, storage: Storage, param: str, values: Iterable[float], days: float = 2.0) -> list[dict]:
    results = []
    for value in values:
        result = run(settings, storage, days=days, **{param: value})
        result[param] = value
        results.append(result)
    return results
