# Poly Bot — Up/Down market machine

Local, self-hosted trading machine for Polymarket Up/Down markets. This laptop is the server:
the web UI has **Start** and **Stop** buttons, live risk cards, positions, logs and a backtester.

**Dashboard:** https://comradeonboard.github.io/poly-bot/ &nbsp;·&nbsp; **Backend:** `http://127.0.0.1:8000`

## Update Log

Newest first. Older entries are kept and marked `(previous)` instead of being deleted — never rewrite history.

### 2026-11-27 — Push 1c49b47

- docs: link README update log from dashboard header

### 2026-11-27 — Push a34e52a (previous)

- fix: keep live trading locked by default, add health endpoint

### 2026-11-27 — Push 4070116 (previous)

- Initial build

### 2026-11-27 — GitHub Pages dashboard + append-only README log (previous)

- Dashboard published to GitHub Pages at `https://comradeonboard.github.io/poly-bot/`.
- `scripts/build-pages.sh` copies `app/static/index.html` into `docs/`; `pages.yml` deploys it on every push.
- UI gained a **Backend connection** panel (backend URL + optional `PB_UI_TOKEN`) so the Pages build controls the laptop backend. Pages defaults to `http://127.0.0.1:8000`.
- FastAPI now allows CORS from the Pages origin and accepts the `X-Auth-Token` header.
- Added `scripts/log-update.py` and `changelog.yml`: every push appends a new entry here and marks the old one `(previous)`.

### 2026-11-27 — Up/Down market pivot (previous)

- Repositioned from 24h mean-reversion to the four requested families: 5m crypto, 15m commodity, daily finance/4x, BTC 5m.
- Added deterministic slug discovery for short-window markets and Gamma search for daily Up-or-Down markets.
- Added momentum + order-book imbalance + z-score agreement filter with explicit no-trade states.
- Added tick recording, replay backtester, parameter sweeps, forced pre-resolution exits, daily trade cap and kill switch.
- Verified paper smoke test: 106 ticks across 15 live markets, clean start/stop, zero errors.
## The four market families

| Family | Assets | Window | Slug pattern |
|---|---|---|---|
| Crypto Up/Down | BTC, ETH, SOL, XRP | 5 min | `<asset>-updown-5m-<epoch>` |
| Commodity Up/Down | Gold (XAU), WTI oil | 15 min (shortest actually listed) | `<asset>-updown-15m-<epoch>` |
| Finance / 4x Up/Down | FX pairs, indices, stocks | Daily | `<asset>-up-or-down-on-<date>` |
| BTC Up/Down | BTC | 5 min | `btc-updown-5m-<epoch>` (also covered by crypto) |

Discovery generates short-window slugs from the current UTC clock and uses Gamma search for
daily finance markets. It caches results for `PB_DISCOVERY_REFRESH_SECONDS`.

## Honest expectations

**There is no 90% guaranteed strategy.** Five-minute binary markets are close to efficient.
This bot is built to (a) avoid bad trades, (b) measure its own edge on recorded ticks, and
(c) refuse to run live unless you explicitly unlock it. If the backtest does not show a
positive expectancy after fees/slippage, do not trade it with real money.

## Architecture

- `app/discovery.py` — finds the four Up/Down families.
- `app/market_data.py` — Gamma + CLOB public order books.
- `app/strategy.py` — momentum + order-book imbalance + z-score agreement; no-trade otherwise.
- `app/engine.py` — lifecycle, risk gates, forced exit before resolution, tick recording.
- `app/brokers.py` — paper fills walk the real book; live fills use the official `polymarket-client` SDK.
- `app/backtest.py` — replays stored ticks and sweeps parameters.
- `app/server.py` / `app/static/index.html` — local control UI and REST API.
- `docs/` — generated static dashboard deployed to GitHub Pages (never edit by hand).
- `scripts/build-pages.sh` — rebuilds `docs/` from the UI source.
- `scripts/log-update.py` — appends to this Update Log and marks the old entry `(previous)`.

Reference repos used: `Polymarket/py-sdk`, `Polymarket/agents`, `Polymarket/poly-market-maker`,
`Polymarket/agent-skills`. No third-party AI/RAG stack is bundled.

## Run

```bash
cp .env.example .env
./run.sh
# open http://127.0.0.1:8000
```

Default is **paper**: simulated fills against live books, no wallet needed.
Press **Start**, let it record ticks for a few hours, then open the Backtest panel.

### GitHub Pages deployment

GitHub Pages is **static only** — it cannot run the Python backend or place trades. The Pages
site is the same dashboard, pointed at the backend running on your laptop:

1. Start the backend locally: `./run.sh` (listens on `http://127.0.0.1:8000`).
2. Open https://comradeonboard.github.io/poly-bot/.
3. In **Backend connection**, keep `http://127.0.0.1:8000` (browsers treat loopback as trustworthy even from HTTPS), or enter a secure tunnel URL such as `https://<tunnel>.trycloudflare.com`.
4. If `PB_UI_TOKEN` is set on the backend, paste it into **UI token**.
5. Press **Save connection**, then **Start**. The choice is stored only in that browser's `localStorage`.

Deployment is automatic: every push to `main` runs `.github/workflows/pages.yml`, which rebuilds
`docs/` from `app/static/index.html` and publishes it. To regenerate locally: `bash scripts/build-pages.sh`.

To expose the laptop backend beyond loopback, use a tunnel and set `PB_CORS_ORIGINS` to include
your Pages/tunnel origin plus `PB_UI_TOKEN`. Do not expose the API without a token.

### API key / credentials for live mode

Polymarket CLOB has two auth layers:
1. **L1:** your wallet signs an EIP-712 `ClobAuth` message.
2. **L2:** API credentials (`apiKey`, `secret`, `passphrase`) are derived from that signature,
   and each private request is HMAC-SHA256 signed.

The official SDK does both from `POLYMARKET_PRIVATE_KEY` (and optional
`POLYMARKET_WALLET_ADDRESS` for proxy wallets). You do **not** paste API keys into the UI.

To go live:
1. Fund the Polymarket account with USDC.e on Polygon.
2. Put the signer key in `.env` and set `PB_ALLOW_LIVE=true`, `PB_MODE=live`.
3. Start the server and press **Start** — the UI requires an explicit live confirmation.
4. Start with `PB_MAX_TRADE` at the minimum that satisfies the book's `min_order_size`.

> Check Polymarket's Terms of Service before trading. US persons and certain
> jurisdictions are prohibited from trading on Polymarket, including via agents.

## Risk controls (cannot be overridden by a signal)

- max trade size, max total exposure, max simultaneous positions
- max daily loss → kill switch stops all entries
- max trades per rolling 24h
- no entry in the first `PB_ENTRY_AFTER_SECONDS` or last `PB_MIN_WINDOW_REMAINING` of a window
- forced exit `PB_FORCE_EXIT_SECONDS` before resolution
- stop loss / take profit / momentum reversal / max hold

## Endpoints

`GET /api/status`, `/api/config`, `/api/categories`, `/api/markets`, `/api/discover`,
`/api/trades`, `/api/logs`, `/api/equity`, `/api/backtest`, `/api/backtest/sweep`;
`POST /api/start`, `/api/stop`, `/api/close-all`, `/api/settings`.
Set `PB_UI_TOKEN` if you bind to anything other than `127.0.0.1`, then send `X-Auth-Token`.
