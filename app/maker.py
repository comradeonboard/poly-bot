"""Two-sided maker logic: collect cheap Up/Down pairs, balance, merge, guard risk.

This follows the structure used by the largest short-window Polymarket bots:
rest post-only bids below the mid on both sides, skew quotes against inventory,
merge matched pairs back into collateral, and cap one-sided exposure.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from .config import Settings
from .models import Market, Quote


@dataclass
class Inventory:
    market_id: str
    question: str = ""
    condition_id: str = ""
    yes_token: str = ""
    no_token: str = ""
    yes_shares: float = 0.0
    no_shares: float = 0.0
    yes_cost: float = 0.0
    no_cost: float = 0.0
    opened_at: float = field(default_factory=time.time)
    window_end: float = 0.0
    category: str = ""
    merges: int = 0

    @property
    def yes_avg(self) -> float:
        return self.yes_cost / self.yes_shares if self.yes_shares else 0.0

    @property
    def no_avg(self) -> float:
        return self.no_cost / self.no_shares if self.no_shares else 0.0

    @property
    def pairs(self) -> float:
        return min(self.yes_shares, self.no_shares)

    @property
    def residual(self) -> float:
        return self.yes_shares - self.no_shares

    @property
    def pair_cost(self) -> float:
        return self.yes_avg + self.no_avg if self.pairs > 0 else 0.0

    @property
    def balance(self) -> float:
        biggest = max(self.yes_shares, self.no_shares)
        return self.pairs / biggest if biggest else 0.0

    @property
    def exposure(self) -> float:
        return self.yes_cost + self.no_cost

    @property
    def value(self) -> float:
        return self.pairs + max(0.0, self.residual) * 0.5 + min(0.0, self.residual) * 0.5

    def add(self, side: str, shares: float, cost: float) -> None:
        if shares <= 0 or cost <= 0:
            return
        if side == "YES":
            self.yes_shares += shares
            self.yes_cost += cost
        elif side == "NO":
            self.no_shares += shares
            self.no_cost += cost

    def merge(self, amount: float | None = None) -> float:
        """Turn matched pairs into $1 collateral. Returns realized pnl."""
        pairs = self.pairs if amount is None else min(self.pairs, max(0.0, amount))
        if pairs <= 0:
            return 0.0
        removed_cost = pairs * (self.yes_avg + self.no_avg)
        self.yes_shares -= pairs
        self.no_shares -= pairs
        self.yes_cost -= pairs * self.yes_avg
        self.no_cost -= pairs * self.no_avg
        self.merges += 1
        return pairs - removed_cost

    def to_dict(self, quote: Quote | None = None) -> dict:
        mid_up = quote.yes_bid if quote else self.yes_avg
        mid_down = quote.no_bid if quote else self.no_avg
        mark = self.pairs * (mid_up + mid_down) + self.residual * (mid_up if self.residual > 0 else mid_down)
        return {
            "market_id": self.market_id,
            "question": self.question,
            "category": self.category,
            "up_shares": round(self.yes_shares, 2),
            "down_shares": round(self.no_shares, 2),
            "up_avg": round(self.yes_avg, 4),
            "down_avg": round(self.no_avg, 4),
            "pairs": round(self.pairs, 2),
            "residual": round(self.residual, 2),
            "pair_cost": round(self.pair_cost, 4),
            "balance": round(self.balance, 2),
            "exposure": round(self.exposure, 2),
            "realized_pairs_pnl": round(self.merges, 0),
            "mark": round(mark, 2),
            "unrealized_pnl": round(mark - self.exposure, 2),
            "seconds_to_end": round(self.window_end - time.time(), 1),
        }


def quote_prices(inv: Inventory, quote: Quote, settings: Settings) -> tuple[float, float]:
    """Post-only bids under the mid, leaning away from the heavy side."""
    total = inv.yes_shares + inv.no_shares
    tilt = inv.residual / total if total else 0.0
    yes_bid = quote.yes_mid - settings.quote_offset - settings.inventory_skew * tilt
    no_bid = quote.no_mid - settings.quote_offset + settings.inventory_skew * tilt
    if inv.no_shares:
        yes_bid = min(yes_bid, settings.pair_target - inv.no_avg)
    if inv.yes_shares:
        no_bid = min(no_bid, settings.pair_target - inv.yes_avg)
    lo, hi = settings.min_price, settings.max_price
    return round(min(hi, max(lo, yes_bid)), 2), round(min(hi, max(lo, no_bid)), 2)


def can_quote(inv: Inventory, settings: Settings, kill_switch: bool) -> tuple[bool, str]:
    if kill_switch:
        return False, "kill switch"
    if inv.exposure >= settings.max_exposure:
        return False, "exposure cap"
    if abs(inv.residual) >= settings.max_residual:
        return False, "residual cap"
    if inv.pair_cost > 0 and inv.pair_cost > settings.pair_target:
        return False, "pair cost above target"
    return True, "ok"


def should_merge(inv: Inventory, settings: Settings) -> bool:
    return inv.pairs >= settings.min_merge
