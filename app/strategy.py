"""Up/Down signal generation.

For short-horizon binary markets the only defensible public signals are:
  * order-book imbalance (who is aggressively taking the other side), and
  * short-term momentum in the market's own probability, which aggregates all
    available information about the underlying asset.

A trade is only considered when momentum, book imbalance and the z-score of the
recent price distribution all agree, and when their combined confidence clears
a configurable threshold. Everything else is a no-trade. Risk gates in the
engine can only reduce activity, never increase it.
"""
from __future__ import annotations

import statistics
import time

from .config import Settings
from .models import Market, Position, Quote, Signal


class Strategy:
    def __init__(self, settings: Settings):
        self.settings = settings

    def is_tradable(self, market: Market, quote: Quote, now: float | None = None) -> tuple[bool, str]:
        s = self.settings
        now = now or time.time()
        if market.closed or not market.active:
            return False, "market closed"
        if not market.yes_token or not market.no_token:
            return False, "no outcome tokens"
        if market.window_end:
            elapsed = now - market.window_start if market.window_start else 0.0
            remaining = market.window_end - now
            if elapsed < s.entry_after_seconds:
                return False, f"window too new ({elapsed:.0f}s)"
            if remaining < s.min_window_remaining:
                return False, f"window ends soon ({remaining:.0f}s)"
        if not s.min_price <= quote.mid <= s.max_price:
            return False, "price outside band"
        if quote.spread > s.max_spread:
            return False, "spread too wide"
        if market.volume < s.min_volume:
            return False, "volume too low"
        min_depth = s.min_liquidity / 4
        if quote.yes_ask_size * quote.yes_ask < min_depth:
            return False, "thin Up book"
        if quote.no_ask_size * quote.no_ask < min_depth:
            return False, "thin Down book"
        return True, "ok"

    @staticmethod
    def _position_price(position: Position, quote: Quote) -> float:
        if position.side == "YES":
            return quote.yes_bid
        if position.side == "NO":
            return quote.no_bid
        return quote.yes_bid + quote.no_bid

    def evaluate(
        self,
        market: Market,
        quote: Quote,
        history: list[tuple[float, float]],
        position: Position | None,
        now: float | None = None,
    ) -> Signal:
        s = self.settings
        now = now or time.time()
        prices = [price for _, price in history]

        cost = quote.yes_ask + quote.no_ask
        if 0 < cost <= 1.0 - s.arb_min_edge - s.fee_buffer:
            edge = 1.0 - cost - s.fee_buffer
            return Signal("BUY_BOTH", f"cross-outcome arb {edge:.1%}", edge=edge, confidence=1.0)

        window = prices[-s.momentum_window :] if s.momentum_window > 0 else prices
        momentum = window[-1] - window[0] if len(window) >= 2 else 0.0
        mean = statistics.fmean(window) if window else quote.mid
        std = max(statistics.pstdev(window), 0.01) if len(window) > 1 else 0.01
        z = (quote.mid - mean) / std
        imbalance = quote.imbalance

        if position is not None:
            price = self._position_price(position, quote)
            pnl_pct = (price - position.entry_price) / position.entry_price if position.entry_price else 0.0
            remaining = (market.window_end or position.window_end) - now
            if 0 < remaining <= s.force_exit_seconds:
                return Signal("EXIT", "pre-resolution forced exit", z=z, momentum=momentum)
            if pnl_pct <= -s.stop_loss_pct:
                return Signal("EXIT", f"stop loss {pnl_pct:.1%}", z=z, momentum=momentum)
            if pnl_pct >= s.take_profit_pct:
                return Signal("EXIT", f"take profit {pnl_pct:.1%}", z=z, momentum=momentum)
            if (now - position.opened_at) / 60 >= s.max_hold_minutes:
                return Signal("EXIT", "max hold time", z=z, momentum=momentum)
            against = momentum < 0 if position.side == "YES" else momentum > 0
            if against and abs(momentum) >= s.min_momentum * 0.75:
                return Signal("EXIT", "momentum reversed", z=z, momentum=momentum)
            return Signal("HOLD", "", z=z, momentum=momentum)

        if len(window) < s.min_history:
            return Signal("HOLD", f"warming up {len(window)}/{s.min_history}", z=z, momentum=momentum)

        strength_m = min(abs(momentum) / max(s.min_momentum, 1e-6), 3.0)
        strength_i = min(abs(imbalance) / max(s.min_imbalance, 1e-6), 3.0)
        strength_z = min(abs(z) / max(s.entry_z, 1e-6), 3.0)
        confidence = 0.5 * strength_m + 0.3 * strength_i + 0.2 * strength_z
        confidence = min(confidence / 3.0, 1.0)

        if abs(momentum) < s.min_momentum:
            return Signal("HOLD", "momentum below threshold", z=z, momentum=momentum, confidence=confidence)
        if abs(imbalance) < s.min_imbalance:
            return Signal("HOLD", "book imbalance below threshold", z=z, momentum=momentum, confidence=confidence)
        if confidence < s.min_confidence:
            return Signal("HOLD", f"confidence {confidence:.2f} low", z=z, momentum=momentum, confidence=confidence)

        bullish = momentum > 0 and imbalance > 0 and z >= 0
        bearish = momentum < 0 and imbalance < 0 and z <= 0
        if not (bullish or bearish):
            return Signal("HOLD", "signals disagree", z=z, momentum=momentum, confidence=confidence)

        side_up = bullish
        entry = quote.yes_ask if side_up else quote.no_ask
        expected_move = abs(momentum) * 0.5 - s.fee_buffer
        edge = max(0.0, expected_move / entry) if entry > 0 else 0.0
        action = "BUY_YES" if side_up else "BUY_NO"
        return Signal(
            action,
            f"momentum {momentum:+.3f} imb {imbalance:+.2f} z {z:+.2f} conf {confidence:.2f}",
            z=z,
            momentum=momentum,
            edge=edge,
            confidence=confidence,
            fair=mean,
        )

    @staticmethod
    def signal_side(action: str) -> str | None:
        return {"BUY_YES": "YES", "BUY_NO": "NO", "BUY_BOTH": "BOTH"}.get(action)
