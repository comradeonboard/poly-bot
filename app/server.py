"""Local control server: REST API + the Start/Stop web UI."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .backtest import run as run_backtest, sweep as sweep_backtest
from .config import BASE_DIR, Settings
from .engine import BotEngine
from .storage import Storage

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
)
log = logging.getLogger("polybot.server")

settings = Settings.from_env()
storage = Storage(BASE_DIR / "data" / "polybot.db")
engine = BotEngine(settings, storage)

@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    await engine.shutdown()


app = FastAPI(title="Poly Bot Control", docs_url="/docs", redoc_url=None, lifespan=lifespan)

# The same UI is served locally and from GitHub Pages. Pages needs CORS to reach
# the backend running on this laptop (or a tunneled URL configured in the UI).
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-Auth-Token"],
)

STATIC = BASE_DIR / "app" / "static"


def require_token(x_auth_token: Optional[str] = None) -> None:
    """Optional shared-secret guard for non-loopback deployments."""
    if settings.ui_token and x_auth_token != settings.ui_token:
        raise HTTPException(status_code=401, detail="Invalid or missing X-Auth-Token")


class StartRequest(BaseModel):
    pass


class StopRequest(BaseModel):
    close_positions: bool = False


class SettingsUpdate(BaseModel):
    max_trade: Optional[float] = None
    max_exposure: Optional[float] = None
    max_positions: Optional[int] = None
    max_daily_loss_pct: Optional[float] = None
    entry_z: Optional[float] = None
    exit_z: Optional[float] = None
    stop_loss_pct: Optional[float] = None
    poll_seconds: Optional[float] = None
    min_price: Optional[float] = None
    max_price: Optional[float] = None
    max_spread: Optional[float] = None
    min_momentum: Optional[float] = None
    min_imbalance: Optional[float] = None
    min_confidence: Optional[float] = None
    take_profit_pct: Optional[float] = None
    force_exit_seconds: Optional[float] = None
    daily_trade_cap: Optional[int] = None
    taker_fee_buffer: Optional[float] = None
    pair_min_edge: Optional[float] = None


@app.get("/health")
async def health(_: None = Depends(require_token)):
    return {"ok": True, "status": engine.status, "mode": settings.mode}


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/status")
async def status(_: None = Depends(require_token)):
    return engine.snapshot()


@app.get("/api/config")
async def config(_: None = Depends(require_token)):
    return settings.public_dict()


@app.post("/api/start")
async def start(payload: StartRequest, _: None = Depends(require_token)):
    try:
        return await engine.start()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/stop")
async def stop(payload: StopRequest, _: None = Depends(require_token)):
    return await engine.stop(close_positions=payload.close_positions)


@app.post("/api/close-all")
async def close_all(_: None = Depends(require_token)):
    await engine.close_all("manual close-all")
    return engine.snapshot()


@app.post("/api/settings")
async def update_settings(payload: SettingsUpdate, _: None = Depends(require_token)):
    for key, value in payload.model_dump(exclude_none=True).items():
        if not hasattr(settings, key):
            continue
        if value is not None and value <= 0 and key not in {"entry_z", "exit_z"}:
            raise HTTPException(status_code=400, detail=f"{key} must be positive")
        setattr(settings, key, value)
    storage.log("info", f"Settings updated: {payload.model_dump(exclude_none=True)}")
    return settings.public_dict()


@app.get("/api/trades")
async def trades(limit: int = 100, _: None = Depends(require_token)):
    return storage.get_trades(min(limit, 500))


@app.get("/api/logs")
async def logs(limit: int = 200, _: None = Depends(require_token)):
    return storage.get_logs(min(limit, 500))


@app.get("/api/equity")
async def equity(limit: int = 200, _: None = Depends(require_token)):
    return storage.get_snapshots(min(limit, 500))


@app.get("/api/categories")
async def categories(_: None = Depends(require_token)):
    return {
        "enabled": settings.categories,
        "crypto_assets": settings.crypto_assets,
        "crypto_15m_assets": settings.crypto_15m_assets,
        "commodity_assets": settings.commodity_assets,
        "crypto_window": settings.crypto_window,
        "crypto_15m_window": settings.crypto_15m_window,
        "commodity_window": settings.commodity_window,
    }


@app.get("/api/discover")
async def discover(force: bool = False, _: None = Depends(require_token)):
    rows = await engine.discovery.discover(force=force)
    result = []
    for market in rows:
        quote = engine.quotes.get(market.id)
        result.append({**market.to_dict(), "quote": quote.to_dict() if quote else None})
    return result


@app.get("/api/markets")
async def markets(_: None = Depends(require_token)):
    result = []
    for market in engine.markets.values():
        quote = engine.quotes.get(market.id)
        result.append({**market.to_dict(), "quote": quote.to_dict() if quote else None})
    return result


@app.get("/api/backtest")
async def backtest(days: float = 2.0, _: None = Depends(require_token)):
    return run_backtest(settings, storage, days=max(0.1, min(days, 30)))


@app.get("/api/backtest/sweep")
async def backtest_sweep(
    param: str = "min_momentum", days: float = 2.0, _: None = Depends(require_token)
):
    allowed = {
        "min_momentum": [0.02, 0.035, 0.05, 0.07, 0.1],
        "min_imbalance": [0.05, 0.1, 0.15, 0.25, 0.4],
        "min_confidence": [0.4, 0.5, 0.6, 0.7, 0.8],
        "entry_z": [0.8, 1.0, 1.4, 2.0],
        "take_profit_pct": [0.08, 0.12, 0.18, 0.25],
    }
    if param not in allowed:
        raise HTTPException(status_code=400, detail=f"Unsupported sweep parameter: {param}")
    return sweep_backtest(settings, storage, param, allowed[param], days=max(0.1, min(days, 30)))


def main() -> None:
    import uvicorn

    uvicorn.run(app, host=settings.host, port=settings.port, log_level="info")


if __name__ == "__main__":
    main()
