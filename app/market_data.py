"""Public Polymarket data: Gamma market discovery + CLOB order books. No auth needed."""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any

import httpx

from .models import Market, Quote

log = logging.getLogger(__name__)

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"


def _json_field(value: Any, fallback=None):
    if value is None or value == "":
        return fallback
    if isinstance(value, (list, dict)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return fallback


def _float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _levels(levels: list[dict], side: str) -> list[list[float]]:
    rows = [
        [_float(item.get("price")), _float(item.get("size"))]
        for item in (levels or [])
        if _float(item.get("price")) > 0 and _float(item.get("size")) > 0
    ]
    rows.sort(key=lambda item: item[0], reverse=side == "bid")
    return rows[:20]


def _best_price(levels: list[dict], side: str) -> tuple[float, float]:
    """Return (price, size) for the top bid/ask level."""
    rows = []
    for level in levels or []:
        price = _float(level.get("price"))
        size = _float(level.get("size"))
        if price > 0 and size > 0:
            rows.append((price, size))
    if not rows:
        return 0.0, 0.0
    return max(rows, key=lambda item: item[0]) if side == "bid" else min(rows, key=lambda item: item[0])


class MarketData:
    def __init__(self, book_workers: int = 6):
        self.client = httpx.AsyncClient(
            base_url=GAMMA,
            timeout=httpx.Timeout(10.0),
            follow_redirects=True,
            headers={"User-Agent": "poly-bot/1.0"},
        )
        self.clob = httpx.AsyncClient(
            base_url=CLOB,
            timeout=httpx.Timeout(10.0),
            follow_redirects=True,
            headers={"User-Agent": "poly-bot/1.0"},
        )
        self.sem = asyncio.Semaphore(max(1, book_workers))

    async def close(self) -> None:
        await self.client.aclose()
        await self.clob.aclose()

    async def fetch_markets(self, limit: int = 40) -> list[Market]:
        params = {
            "closed": "false",
            "active": "true",
            "limit": str(max(1, min(limit, 200))),
            "order": "volumeNum",
            "ascending": "false",
        }
        try:
            response = await self.client.get("/markets", params=params)
            response.raise_for_status()
            rows = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("Gamma ordered market fetch failed (%s), retrying plain", exc)
            response = await self.client.get("/markets", params={"closed": "false", "limit": limit})
            response.raise_for_status()
            rows = response.json()

        markets: list[Market] = []
        for row in rows:
            tokens = _json_field(row.get("clobTokenIds"), []) or []
            if len(tokens) < 2:
                continue
            outcomes = [str(o).lower() for o in (_json_field(row.get("outcomes"), ["Yes", "No"]) or [])]
            yes_index = outcomes.index("yes") if "yes" in outcomes else 0
            no_index = 1 - yes_index if len(tokens) > 1 else 1
            markets.append(
                Market(
                    id=str(row.get("id", "")),
                    question=str(row.get("question") or ""),
                    slug=str(row.get("slug") or ""),
                    condition_id=str(row.get("conditionId") or ""),
                    yes_token=str(tokens[yes_index]),
                    no_token=str(tokens[no_index]),
                    volume=_float(row.get("volumeNum")),
                    liquidity=_float(row.get("liquidityNum")),
                    end_date=str(row.get("endDate") or ""),
                    active=bool(row.get("active", True)),
                    closed=bool(row.get("closed", False)),
                )
            )
        return markets

    async def _book(self, token: str) -> dict:
        async with self.sem:
            response = await self.clob.get("/book", params={"token_id": token})
            response.raise_for_status()
            return response.json()

    async def fetch_quote(self, market: Market) -> Quote | None:
        try:
            yes_book, no_book = await asyncio.gather(
                self._book(market.yes_token),
                self._book(market.no_token),
            )
        except (httpx.HTTPError, ValueError) as exc:
            log.debug("Book unavailable for %s: %s", market.id, exc)
            return None

        yes_bid, yes_bid_size = _best_price(yes_book.get("bids", []), "bid")
        yes_ask, yes_ask_size = _best_price(yes_book.get("asks", []), "ask")
        no_bid, no_bid_size = _best_price(no_book.get("bids", []), "bid")
        no_ask, no_ask_size = _best_price(no_book.get("asks", []), "ask")

        # Complementary prices are a safe fallback when one book is thin.
        if no_ask <= 0 and yes_bid > 0:
            no_ask, no_ask_size = round(1 - yes_bid, 4), yes_bid_size
        if no_bid <= 0 and yes_ask > 0:
            no_bid, no_bid_size = round(1 - yes_ask, 4), yes_ask_size
        if yes_ask <= 0 and no_bid > 0:
            yes_ask, yes_ask_size = round(1 - no_bid, 4), no_bid_size
        if yes_bid <= 0 and no_ask > 0:
            yes_bid, yes_bid_size = round(1 - no_ask, 4), no_ask_size

        if yes_ask <= 0 or no_ask <= 0:
            return None
        return Quote(
            market_id=market.id,
            yes_bid=yes_bid,
            yes_ask=yes_ask,
            no_bid=no_bid,
            no_ask=no_ask,
            yes_bid_size=yes_bid_size,
            yes_ask_size=yes_ask_size,
            no_bid_size=no_bid_size,
            no_ask_size=no_ask_size,
            depth={
                "yes_asks": _levels(yes_book.get("asks", []), "ask"),
                "yes_bids": _levels(yes_book.get("bids", []), "bid"),
                "no_asks": _levels(no_book.get("asks", []), "ask"),
                "no_bids": _levels(no_book.get("bids", []), "bid"),
            },
        )

    async def fetch_quotes(self, markets: list[Market]) -> dict[str, Quote]:
        results = await asyncio.gather(
            *(self.fetch_quote(market) for market in markets),
            return_exceptions=True,
        )
        quotes: dict[str, Quote] = {}
        for market, result in zip(markets, results):
            if isinstance(result, Exception):
                log.debug("Quote error for %s: %s", market.id, result)
            elif result is not None:
                quotes[market.id] = result
        return quotes

    @staticmethod
    def hours_to_end(market: Market, now: datetime | None = None) -> float:
        if not market.end_date:
            return 9999.0
        try:
            end = datetime.fromisoformat(market.end_date.replace("Z", "+00:00"))
            if end.tzinfo is None:
                end = end.replace(tzinfo=timezone.utc)
            return (end - (now or datetime.now(timezone.utc))).total_seconds() / 3600
        except ValueError:
            return 9999.0
