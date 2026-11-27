"""Discover the Up/Down market families this bot is built for.

Crypto and commodity short-window markets have deterministic slugs such as
`btc-updown-5m-1795773300` and `xau-updown-15m-1795772700`. Finance markets use
`<asset>-up-or-down-on-<month>-<day>-<year>` and are found by search.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

import httpx

from .config import Settings
from .models import Market

log = logging.getLogger(__name__)

FINANCE_EXCLUDE = {"btc", "eth", "sol", "xrp", "doge", "bitcoin", "ethereum", "solana"}


def _json_field(value, fallback=None):
    if value is None or value == "":
        return fallback
    if isinstance(value, (list, dict)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return fallback


def _float(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _epoch(value: str | None, default: float = 0.0) -> float:
    if not value:
        return default
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except ValueError:
        return default


class MarketDiscovery:
    def __init__(self, settings: Settings, client: httpx.AsyncClient):
        self.settings = settings
        self.client = client
        self.sem = asyncio.Semaphore(8)
        self._last_refresh = 0.0
        self._cache: list[Market] = []

    async def _get(self, path: str, params: dict | None = None):
        async with self.sem:
            response = await self.client.get(path, params=params)
            response.raise_for_status()
            return response.json()

    @staticmethod
    def _to_market(
        row: dict,
        event: dict,
        category: str,
        asset: str,
        window_seconds: int,
    ) -> Market | None:
        tokens = _json_field(row.get("clobTokenIds"), []) or []
        if len(tokens) < 2:
            return None
        outcomes = [str(item).lower() for item in (_json_field(row.get("outcomes"), ["Up", "Down"]) or [])]
        up_index = outcomes.index("up") if "up" in outcomes else (
            outcomes.index("yes") if "yes" in outcomes else 0
        )
        end = _epoch(row.get("endDate") or event.get("endDate"))
        start = _epoch(event.get("startDate"), 0.0)
        if not start and window_seconds:
            start = end - window_seconds
        return Market(
            id=str(row.get("id", "")),
            question=str(row.get("question") or event.get("title") or ""),
            slug=str(row.get("slug") or event.get("slug") or ""),
            condition_id=str(row.get("conditionId") or ""),
            yes_token=str(tokens[up_index]),
            no_token=str(tokens[1 - up_index]),
            volume=_float(row.get("volume") or event.get("volume")),
            liquidity=_float(row.get("liquidity")),
            end_date=str(row.get("endDate") or event.get("endDate") or ""),
            active=bool(row.get("active", event.get("active", True))),
            closed=bool(row.get("closed", event.get("closed", False))),
            category=category,
            asset=asset,
            window_seconds=window_seconds or max(1, int(end - start)),
            window_start=start,
            window_end=end,
        )

    async def _window_markets(self, prefix: str, window: int, category: str) -> list[Market]:
        now = int(datetime.now(timezone.utc).timestamp())
        aligned = now // window * window
        slugs = [f"{prefix}-updown-{window // 60}m-{aligned + offset}" for offset in (0, window)]
        found: list[Market] = []
        for slug in slugs:
            try:
                event = await self._get(f"/events/slug/{slug}")
            except (httpx.HTTPError, ValueError):
                continue
            if event.get("closed"):
                continue
            for row in event.get("markets", [])[:1]:
                market = self._to_market(row, event, category, prefix, window)
                if market and not market.closed:
                    found.append(market)
        return found

    async def _finance_markets(self) -> list[Market]:
        now = datetime.now(timezone.utc)
        found: list[Market] = []
        for day_offset in range(max(1, self.settings.finance_lookahead_days) + 1):
            day = now + timedelta(days=day_offset)
            label = f"{day.strftime('%B')} {day.day} {day.year}"
            try:
                data = await self._get(
                    "/public-search",
                    {"q": f"Up or Down on {label}", "limit_per_type": 50},
                )
            except (httpx.HTTPError, ValueError) as exc:
                log.debug("Finance search failed: %s", exc)
                continue
            for event in data.get("events", []):
                slug = str(event.get("slug", ""))
                if event.get("closed") or "-up-or-down-on-" not in slug:
                    continue
                asset = slug.split("-up-or-down-on-")[0]
                if any(token in asset for token in FINANCE_EXCLUDE):
                    continue
                end = _epoch(event.get("endDate"))
                if end < now.timestamp() - 3600 or end > (now + timedelta(days=3)).timestamp():
                    continue
                for row in event.get("markets", [])[:1]:
                    market = self._to_market(row, event, "finance_updown", asset, 0)
                    if market and not market.closed and market.volume >= self.settings.min_volume:
                        found.append(market)
        found.sort(key=lambda item: item.volume, reverse=True)
        return found[:10]

    async def discover(self, force: bool = False) -> list[Market]:
        now = datetime.now(timezone.utc).timestamp()
        if not force and self._cache and now - self._last_refresh < self.settings.discovery_refresh_seconds:
            return self._cache

        tasks = []
        enabled = set(self.settings.categories)
        if "crypto_5m" in enabled:
            for asset in self.settings.crypto_assets:
                tasks.append(self._window_markets(asset, self.settings.crypto_window, "crypto_5m"))
        if "crypto_15m" in enabled:
            for asset in self.settings.crypto_15m_assets:
                tasks.append(
                    self._window_markets(asset, self.settings.crypto_15m_window, "crypto_15m")
                )
        if "commodity_15m" in enabled:
            for asset in self.settings.commodity_assets:
                tasks.append(
                    self._window_markets(asset, self.settings.commodity_window, "commodity_15m")
                )
        if "finance_updown" in enabled:
            tasks.append(self._finance_markets())

        results = await asyncio.gather(*tasks, return_exceptions=True)
        markets: dict[str, Market] = {}
        for result in results:
            if isinstance(result, Exception):
                log.debug("Discovery task failed: %s", result)
                continue
            for market in result:
                markets[market.id] = market
        self._cache = sorted(markets.values(), key=lambda m: m.window_end)[: self.settings.max_markets]
        self._last_refresh = now
        log.info(
            "Discovered %d markets (%s)",
            len(self._cache),
            ", ".join(sorted({m.category for m in self._cache})) or "none",
        )
        return self._cache
