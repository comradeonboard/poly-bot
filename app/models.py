"""Small data containers shared by the data feed, strategy, brokers and API."""
from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field


def new_id() -> str:
    return uuid.uuid4().hex[:12]


@dataclass
class Market:
    id: str
    question: str
    slug: str
    condition_id: str
    yes_token: str  # "Up" outcome token
    no_token: str   # "Down" outcome token
    volume: float = 0.0
    liquidity: float = 0.0
    end_date: str = ""
    active: bool = True
    closed: bool = False
    category: str = ""
    asset: str = ""
    window_seconds: int = 0
    window_start: float = 0.0
    window_end: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Quote:
    market_id: str
    yes_bid: float
    yes_ask: float
    no_bid: float
    no_ask: float
    yes_bid_size: float = 0.0
    yes_ask_size: float = 0.0
    no_bid_size: float = 0.0
    no_ask_size: float = 0.0
    depth: dict = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

    @property
    def mid(self) -> float:
        return (self.yes_bid + self.yes_ask) / 2 if self.yes_bid > 0 else self.yes_ask

    @property
    def yes_mid(self) -> float:
        return (self.yes_bid + self.yes_ask) / 2 if self.yes_bid > 0 else self.yes_ask

    @property
    def no_mid(self) -> float:
        return (self.no_bid + self.no_ask) / 2 if self.no_bid > 0 else self.no_ask

    @property
    def spread(self) -> float:
        return max(0.0, self.yes_ask - self.yes_bid)

    @property
    def imbalance(self) -> float:
        """Positive = buy pressure on Up; range approximately [-1, 1]."""
        bid = self.yes_bid_size + self.no_ask_size   # bids on Up + asks on Down
        ask = self.yes_ask_size + self.no_bid_size   # asks on Up + bids on Down
        total = bid + ask
        return (bid - ask) / total if total > 0 else 0.0

    def price_for(self, side: str) -> float:
        return self.yes_ask if side == "YES" else self.no_ask

    def bid_for(self, side: str) -> float:
        return self.yes_bid if side == "YES" else self.no_bid

    def to_dict(self) -> dict:
        data = asdict(self)
        data.pop("depth", None)
        data["mid"] = round(self.mid, 4)
        data["spread"] = round(self.spread, 4)
        data["imbalance"] = round(self.imbalance, 3)
        return data


@dataclass
class Signal:
    action: str  # HOLD | BUY_YES | BUY_NO | BUY_BOTH | EXIT
    reason: str = ""
    z: float = 0.0
    momentum: float = 0.0
    edge: float = 0.0
    confidence: float = 0.0
    fair: float = 0.0


@dataclass
class Position:
    market_id: str
    question: str
    side: str  # YES (Up) | NO (Down) | BOTH
    shares: float
    entry_price: float
    cost: float
    opened_at: float
    yes_token: str = ""
    no_token: str = ""
    peak_price: float = 0.0
    window_end: float = 0.0
    category: str = ""

    def to_dict(self, current_price: float | None = None, now: float | None = None) -> dict:
        price = current_price if current_price is not None else self.entry_price
        value = self.shares * price
        pnl = value - self.cost
        data = asdict(self)
        data.update(
            current_price=round(price, 4),
            value=round(value, 2),
            unrealized_pnl=round(pnl, 2),
            unrealized_pnl_pct=round(pnl / self.cost * 100, 2) if self.cost else 0.0,
            age_minutes=round(((now or time.time()) - self.opened_at) / 60, 1),
            seconds_to_end=round(self.window_end - (now or time.time()), 1),
        )
        return data


@dataclass
class Trade:
    id: str
    timestamp: float
    market_id: str
    question: str
    action: str  # BUY | SELL
    side: str
    shares: float
    price: float
    amount: float
    mode: str
    pnl: float = 0.0
    reason: str = ""

    def to_dict(self) -> dict:
        return asdict(self)
