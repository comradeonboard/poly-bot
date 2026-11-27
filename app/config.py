"""Environment driven configuration. Secrets are read from .env and never serialized to the UI."""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - fallback for minimal installs
    def load_dotenv(*_args, **_kwargs):
        return False

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _get(name: str, default, cast=str):
    raw = os.getenv(name)
    if raw is None or raw == "":
        # Apply the cast to the default too: bool("false") would be True and
        # would leave live trading unlocked when PB_ALLOW_LIVE is unset.
        return cast(default)
    try:
        return cast(raw)
    except (TypeError, ValueError):
        return default


def _csv(name: str, default: str) -> list[str]:
    return [item.strip() for item in str(_get(name, default)).split(",") if item.strip()]


@dataclass
class Settings:
    # Runtime
    mode: str = "live"
    allow_live: bool = True
    strategy: str = "pair"
    host: str = "127.0.0.1"
    port: int = 8000
    poll_seconds: float = 2.0
    discovery_refresh_seconds: float = 30.0
    book_workers: int = 8
    ui_token: str = ""
    session_secret: str = ""
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = ""
    google_allowed_emails: list[str] = None  # type: ignore[assignment]
    google_allowed_domains: list[str] = None  # type: ignore[assignment]
    cors_origins: list[str] = None  # type: ignore[assignment]

    # Market focus
    categories: list[str] = None  # type: ignore[assignment]
    crypto_assets: list[str] = None  # type: ignore[assignment]
    commodity_assets: list[str] = None  # type: ignore[assignment]
    crypto_15m_assets: list[str] = None  # type: ignore[assignment]
    crypto_window: int = 300
    crypto_15m_window: int = 900
    commodity_window: int = 900
    finance_lookahead_days: int = 1
    max_markets: int = 24

    # Capital / risk
    bankroll: float = 500.0
    max_trade: float = 10.0
    max_exposure: float = 60.0
    max_positions: int = 4
    max_daily_loss_pct: float = 0.04
    fee_buffer: float = 0.01
    daily_trade_cap: int = 40

    # Up/Down signal
    momentum_window: int = 40
    min_momentum: float = 0.055
    min_imbalance: float = 0.12
    entry_z: float = 1.4
    exit_z: float = 0.35
    stop_loss_pct: float = 0.12
    take_profit_pct: float = 0.18
    max_hold_minutes: float = 15.0
    min_history: int = 12
    min_confidence: float = 0.52
    arb_min_edge: float = 0.02
    taker_fee_buffer: float = 0.035
    pair_min_edge: float = 0.005

    # Maker quotation (two-sided pair collection)
    pair_target: float = 0.97
    quote_offset: float = 0.01
    inventory_skew: float = 0.03
    quote_size: float = 5.0
    max_residual: float = 40.0
    min_merge: float = 5.0

    # Timing / market filters
    entry_after_seconds: float = 20.0
    min_window_remaining: float = 45.0
    force_exit_seconds: float = 20.0
    min_price: float = 0.05
    max_price: float = 0.95
    max_spread: float = 0.05
    min_liquidity: float = 100.0
    min_volume: float = 100.0

    # Credentials (never exposed via API)
    private_key: str = ""
    wallet_address: str = ""

    def __post_init__(self) -> None:
        if self.categories is None:
            self.categories = ["crypto_5m", "crypto_15m", "commodity_15m", "finance_updown"]
        if self.crypto_assets is None:
            self.crypto_assets = ["btc", "eth", "sol", "xrp"]
        if self.commodity_assets is None:
            self.commodity_assets = ["xau", "wti"]
        if self.crypto_15m_assets is None:
            self.crypto_15m_assets = ["btc", "eth"]
        if self.google_allowed_emails is None:
            self.google_allowed_emails = []
        if self.google_allowed_domains is None:
            self.google_allowed_domains = []
        if self.cors_origins is None:
            self.cors_origins = [
                "http://127.0.0.1:8000",
                "http://localhost:8000",
                "https://comradeonboard.github.io",
            ]

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            mode=str(_get("PB_MODE", "live")).lower(),
            allow_live=bool(_get("PB_ALLOW_LIVE", "true", lambda v: v.lower() in {"1", "true", "yes"})),
            strategy=str(_get("PB_STRATEGY", "pair")).lower(),
            host=str(_get("PB_HOST", "127.0.0.1")),
            port=int(_get("PB_PORT", 8000)),
            poll_seconds=float(_get("PB_POLL_SECONDS", 2.0)),
            discovery_refresh_seconds=float(_get("PB_DISCOVERY_REFRESH_SECONDS", 30.0)),
            book_workers=int(_get("PB_BOOK_WORKERS", 8)),
            ui_token=str(_get("PB_UI_TOKEN", "")),
            session_secret=str(_get("PB_SESSION_SECRET", "")),
            google_client_id=str(_get("GOOGLE_CLIENT_ID", "")),
            google_client_secret=str(_get("GOOGLE_CLIENT_SECRET", "")),
            google_redirect_uri=str(_get("GOOGLE_REDIRECT_URI", "")),
            google_allowed_emails=_csv("GOOGLE_ALLOWED_EMAILS", ""),
            google_allowed_domains=_csv("GOOGLE_ALLOWED_DOMAINS", ""),
            cors_origins=_csv(
                "PB_CORS_ORIGINS",
                "http://127.0.0.1:8000,http://localhost:8000,https://comradeonboard.github.io",
            ),
            categories=_csv("PB_CATEGORIES", "crypto_5m,crypto_15m,commodity_15m,finance_updown"),
            crypto_assets=_csv("PB_CRYPTO_ASSETS", "btc,eth,sol,xrp"),
            commodity_assets=_csv("PB_COMMODITY_ASSETS", "xau,wti"),
            crypto_15m_assets=_csv("PB_CRYPTO_15M_ASSETS", "btc,eth"),
            crypto_window=int(_get("PB_CRYPTO_WINDOW", 300)),
            crypto_15m_window=int(_get("PB_CRYPTO_15M_WINDOW", 900)),
            commodity_window=int(_get("PB_COMMODITY_WINDOW", 900)),
            finance_lookahead_days=int(_get("PB_FINANCE_LOOKAHEAD_DAYS", 1)),
            max_markets=int(_get("PB_MAX_MARKETS", 24)),
            bankroll=float(_get("PB_BANKROLL", 500.0)),
            max_trade=float(_get("PB_MAX_TRADE", 10.0)),
            max_exposure=float(_get("PB_MAX_EXPOSURE", 60.0)),
            max_positions=int(_get("PB_MAX_POSITIONS", 4)),
            max_daily_loss_pct=float(_get("PB_MAX_DAILY_LOSS_PCT", 0.04)),
            fee_buffer=float(_get("PB_FEE_BUFFER", 0.01)),
            daily_trade_cap=int(_get("PB_DAILY_TRADE_CAP", 40)),
            momentum_window=int(_get("PB_MOMENTUM_WINDOW", 40)),
            min_momentum=float(_get("PB_MIN_MOMENTUM", 0.055)),
            min_imbalance=float(_get("PB_MIN_IMBALANCE", 0.12)),
            entry_z=float(_get("PB_ENTRY_Z", 1.4)),
            exit_z=float(_get("PB_EXIT_Z", 0.35)),
            stop_loss_pct=float(_get("PB_STOP_LOSS_PCT", 0.12)),
            take_profit_pct=float(_get("PB_TAKE_PROFIT_PCT", 0.18)),
            max_hold_minutes=float(_get("PB_MAX_HOLD_MINUTES", 15.0)),
            min_history=int(_get("PB_MIN_HISTORY", 12)),
            min_confidence=float(_get("PB_MIN_CONFIDENCE", 0.52)),
            arb_min_edge=float(_get("PB_ARB_MIN_EDGE", 0.02)),
            taker_fee_buffer=float(_get("PB_TAKER_FEE_BUFFER", 0.035)),
            pair_min_edge=float(_get("PB_PAIR_MIN_EDGE", 0.005)),
            pair_target=float(_get("PB_PAIR_TARGET", 0.97)),
            quote_offset=float(_get("PB_QUOTE_OFFSET", 0.01)),
            inventory_skew=float(_get("PB_INVENTORY_SKEW", 0.03)),
            quote_size=float(_get("PB_QUOTE_SIZE", 5.0)),
            max_residual=float(_get("PB_MAX_RESIDUAL", 40.0)),
            min_merge=float(_get("PB_MIN_MERGE", 5.0)),
            entry_after_seconds=float(_get("PB_ENTRY_AFTER_SECONDS", 20.0)),
            min_window_remaining=float(_get("PB_MIN_WINDOW_REMAINING", 45.0)),
            force_exit_seconds=float(_get("PB_FORCE_EXIT_SECONDS", 20.0)),
            min_price=float(_get("PB_MIN_PRICE", 0.05)),
            max_price=float(_get("PB_MAX_PRICE", 0.95)),
            max_spread=float(_get("PB_MAX_SPREAD", 0.05)),
            min_liquidity=float(_get("PB_MIN_LIQUIDITY", 100.0)),
            min_volume=float(_get("PB_MIN_VOLUME", 100.0)),
            private_key=str(_get("POLYMARKET_PRIVATE_KEY", "")),
            wallet_address=str(_get("POLYMARKET_WALLET_ADDRESS", "")),
        )

    def public_dict(self) -> dict:
        data = asdict(self)
        data.pop("private_key", None)
        data.pop("ui_token", None)
        data.pop("session_secret", None)
        data.pop("google_client_secret", None)
        data["has_credentials"] = bool(self.private_key)
        data["google_login_enabled"] = bool(self.google_client_id and self.google_client_secret)
        data["google_allowed_emails"] = list(self.google_allowed_emails)
        data["google_allowed_domains"] = list(self.google_allowed_domains)
        return data

    def validate(self) -> None:
        if self.mode not in {"paper", "live"}:
            raise ValueError("PB_MODE must be 'paper' or 'live'")
        if self.strategy not in {"pair", "maker"}:
            raise ValueError("PB_STRATEGY must be 'pair' or 'maker'")
        if self.mode == "live" and not self.allow_live:
            raise ValueError("Live mode is locked. Set PB_ALLOW_LIVE=true to unlock it.")
        if self.mode == "live" and not self.private_key:
            raise ValueError("Live mode needs POLYMARKET_PRIVATE_KEY in .env")
        if self.max_trade <= 0 or self.max_exposure <= 0:
            raise ValueError("max_trade and max_exposure must be positive")
        if self.max_trade > self.max_exposure:
            raise ValueError("max_trade cannot exceed max_exposure")
        if not 0 < self.min_price < self.max_price < 1:
            raise ValueError("Require 0 < min_price < max_price < 1")
        if self.poll_seconds <= 0:
            raise ValueError("poll_seconds must be positive")
