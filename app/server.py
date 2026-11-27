"""Local control server: REST API + the Start/Stop web UI."""
from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager
from typing import Optional
from urllib.parse import urlencode, urlparse

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel

from .auth import (
    SESSION_COOKIE,
    SESSION_TTL,
    STATE_COOKIE,
    decode_session,
    email_allowed,
    encode_session,
    make_state,
)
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
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-Auth-Token"],
)

STATIC = BASE_DIR / "app" / "static"
OAUTH_STATES: dict[str, dict] = {}


def google_login_enabled() -> bool:
    return bool(settings.google_client_id and settings.google_client_secret)


def require_access(
    request: Request, x_auth_token: Optional[str] = Header(default=None)
) -> str:
    """Gate machine control behind Google login when OAuth is configured."""
    if settings.ui_token and x_auth_token != settings.ui_token:
        raise HTTPException(status_code=401, detail="Invalid or missing access token")
    if google_login_enabled():
        email = decode_session(settings, request.cookies.get(SESSION_COOKIE))
        if not email:
            raise HTTPException(status_code=401, detail="Google login required")
        return email
    return "local"


def safe_return_to(value: str | None) -> str:
    if not value:
        return "/"
    if value.startswith("/") and not value.startswith("//"):
        return value
    parts = urlparse(value)
    origin = f"{parts.scheme}://{parts.netloc}"
    if parts.scheme in {"http", "https"} and origin in settings.cors_origins:
        return value
    return "/"


@app.get("/api/session")
async def session_info(request: Request):
    email = decode_session(settings, request.cookies.get(SESSION_COOKIE))
    return {
        "authenticated": bool(email),
        "email": email,
        "google_login_enabled": google_login_enabled(),
    }


@app.get("/auth/google/login")
async def google_login(request: Request, return_to: str = "/"):
    if not google_login_enabled():
        return PlainTextResponse("Google login is not configured", status_code=503)
    state = make_state()
    redirect_uri = settings.google_redirect_uri or (
        str(request.base_url).rstrip("/") + "/auth/google/callback"
    )
    OAUTH_STATES[state] = {
        "created": time.time(),
        "redirect_uri": redirect_uri,
        "return_to": safe_return_to(return_to),
    }
    params = urlencode(
        {
            "client_id": settings.google_client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "prompt": "select_account",
        }
    )
    response = RedirectResponse(
        "https://accounts.google.com/o/oauth2/v2/auth?" + params, status_code=303
    )
    response.set_cookie(
        STATE_COOKIE, state, max_age=600, httponly=True, samesite="lax"
    )
    return response


@app.get("/auth/google/callback")
async def google_callback(
    request: Request,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
):
    stored = OAUTH_STATES.pop(state or "", None)
    cookie_state = request.cookies.get(STATE_COOKIE)
    if not stored or not state or state != cookie_state:
        return PlainTextResponse("Login session expired. Try again.", status_code=400)
    if time.time() - stored["created"] > 600:
        return PlainTextResponse("Login session expired. Try again.", status_code=400)
    if error or not code:
        return PlainTextResponse("Google login was cancelled.", status_code=400)

    try:
        async with httpx.AsyncClient(timeout=20) as client:
            token_response = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": settings.google_client_id,
                    "client_secret": settings.google_client_secret,
                    "code": code,
                    "grant_type": "authorization_code",
                    "redirect_uri": stored["redirect_uri"],
                },
            )
            if token_response.status_code != 200:
                return PlainTextResponse("Google token exchange failed.", status_code=502)
            access_token = token_response.json().get("access_token")
            if not access_token:
                return PlainTextResponse("Google token response was invalid.", status_code=502)
            info_response = await client.get(
                "https://openidconnect.googleapis.com/v1/userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
            )
    except httpx.HTTPError:
        return PlainTextResponse("Could not reach Google.", status_code=502)
    if info_response.status_code != 200:
        return PlainTextResponse("Could not read your Google account.", status_code=502)

    info = info_response.json()
    email = str(info.get("email", "")).lower()
    if not info.get("verified_email") or not email_allowed(settings, email):
        return PlainTextResponse("This Google account is not allowed.", status_code=403)

    response = RedirectResponse(stored["return_to"], status_code=303)
    response.set_cookie(
        SESSION_COOKIE,
        encode_session(settings, email),
        max_age=SESSION_TTL,
        httponly=True,
        samesite="lax",
    )
    response.delete_cookie(STATE_COOKIE)
    log.info("Google login accepted for %s", email)
    return response


@app.post("/auth/logout")
async def google_logout():
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie(SESSION_COOKIE)
    response.delete_cookie(STATE_COOKIE)
    return response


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
async def health(_: None = Depends(require_access)):
    return {"ok": True, "status": engine.status, "mode": settings.mode}


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/status")
async def status(_: None = Depends(require_access)):
    return engine.snapshot()


@app.get("/api/config")
async def config(_: None = Depends(require_access)):
    return settings.public_dict()


@app.post("/api/start")
async def start(payload: StartRequest, _: None = Depends(require_access)):
    try:
        return await engine.start()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/stop")
async def stop(payload: StopRequest, _: None = Depends(require_access)):
    return await engine.stop(close_positions=payload.close_positions)


@app.post("/api/close-all")
async def close_all(_: None = Depends(require_access)):
    await engine.close_all("manual close-all")
    return engine.snapshot()


@app.post("/api/settings")
async def update_settings(payload: SettingsUpdate, _: None = Depends(require_access)):
    for key, value in payload.model_dump(exclude_none=True).items():
        if not hasattr(settings, key):
            continue
        if value is not None and value <= 0 and key not in {"entry_z", "exit_z"}:
            raise HTTPException(status_code=400, detail=f"{key} must be positive")
        setattr(settings, key, value)
    storage.log("info", f"Settings updated: {payload.model_dump(exclude_none=True)}")
    return settings.public_dict()


@app.get("/api/trades")
async def trades(limit: int = 100, _: None = Depends(require_access)):
    return storage.get_trades(min(limit, 500))


@app.get("/api/logs")
async def logs(limit: int = 200, _: None = Depends(require_access)):
    return storage.get_logs(min(limit, 500))


@app.get("/api/equity")
async def equity(limit: int = 200, _: None = Depends(require_access)):
    return storage.get_snapshots(min(limit, 500))


@app.get("/api/categories")
async def categories(_: None = Depends(require_access)):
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
async def discover(force: bool = False, _: None = Depends(require_access)):
    rows = await engine.discovery.discover(force=force)
    result = []
    for market in rows:
        quote = engine.quotes.get(market.id)
        result.append({**market.to_dict(), "quote": quote.to_dict() if quote else None})
    return result


@app.get("/api/markets")
async def markets(_: None = Depends(require_access)):
    result = []
    for market in engine.markets.values():
        quote = engine.quotes.get(market.id)
        result.append({**market.to_dict(), "quote": quote.to_dict() if quote else None})
    return result


@app.get("/api/backtest")
async def backtest(days: float = 2.0, _: None = Depends(require_access)):
    return run_backtest(settings, storage, days=max(0.1, min(days, 30)))


@app.get("/api/backtest/sweep")
async def backtest_sweep(
    param: str = "min_momentum", days: float = 2.0, _: None = Depends(require_access)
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
