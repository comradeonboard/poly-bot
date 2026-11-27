# Poly Bot - Up/Down market machine

Local, self-hosted trading machine for Polymarket Up/Down markets. This laptop is the server:
the web UI has **Start** and **Stop** buttons, live risk cards, positions, logs and a backtester.

**Dashboard:** https://comradeonboard.github.io/poly-bot/

## Update Log

Newest first. Older entries are kept and marked `(previous)` instead of being deleted - never rewrite history.

### 2026-11-27 - Push b149eb7

- feat: Google login gate for machine control

### 2026-11-27 - Google login gate (previous)

- Added Google OAuth login before machine control when OAuth credentials are configured.
- Added signed session cookies and allowlists by email or domain.
- Added login and logout controls to the dashboard.
- Wallet key remains required for real Polymarket orders.

### 2026-11-27 - Push 8588f98 (previous)

- feat: DOS pair dashboard with fee-aware real account mode

### 2026-11-27 - Push dc89a36 (previous)

- chore: remove README link from dashboard

### 2026-11-27 - Push 313f44f (previous)

- feat: maker engine, BTC 15m markets, clean live dashboard

### 2026-11-27 - Maker engine, BTC 15m, clean dashboard (previous)

- Replaced directional entries with two-sided post-only maker quoting, inventory skew, pair merges and residual caps.
- Added BTC and ETH 15-minute Up/Down discovery.
- Removed the live confirmation modal and backend connection fields from the UI.
- Live is the default. A wallet key in .env is still required before Start.
- Removed em and en dashes from project text.

### 2026-11-27 - Push 1c49b47 (previous)

- docs: link README update log from dashboard header

### 2026-11-27 - Push a34e52a (previous)

- fix: keep live trading locked by default, add health endpoint

### 2026-11-27 - Push 4070116 (previous)

- Initial build

### 2026-11-27 - GitHub Pages dashboard + append-only README log (previous)

- Dashboard published to GitHub Pages at `https://comradeonboard.github.io/poly-bot/`.
- `scripts/build-pages.sh` copies `app/static/index.html` into `docs/`; `pages.yml` deploys it on every push.
- UI gained a **Backend connection** panel (backend URL + optional `PB_UI_TOKEN`) so the Pages build controls the laptop backend. Pages defaults to `http://127.0.0.1:8000`.
- FastAPI now allows CORS from the Pages origin and accepts the `X-Auth-Token` header.
- Added `scripts/log-update.py` and `changelog.yml`: every push appends a new entry here and marks the old one `(previous)`.

### 2026-11-27 - Up/Down market pivot (previous)

- Repositioned from 24h mean-reversion to the four requested families: 5m crypto, 15m commodity, daily finance/4x, BTC 5m.
- Added deterministic slug discovery for short-window markets and Gamma search for daily Up-or-Down markets.
- Added momentum + order-book imbalance + z-score agreement filter with explicit no-trade states.
- Added tick recording, replay backtester, parameter sweeps, forced pre-resolution exits, daily trade cap and kill switch.
- Verified paper smoke test: 106 ticks across 15 live markets, clean start/stop, zero errors.
## The four market families

| Family | Assets | Window | Slug pattern |
|---|---|---|---|
| Crypto Up/Down | BTC, ETH, SOL, XRP | 5 min | `<asset>-updown-5m-<epoch>` |
| Crypto Up/Down 15m | BTC, ETH | 15 min | `<asset>-updown-15m-<epoch>` |
| Commodity Up/Down | Gold (XAU), WTI oil | 15 min (shortest actually listed) | `<asset>-updown-15m-<epoch>` |
| Finance / 4x Up/Down | FX pairs, indices, stocks | Daily | `<asset>-up-or-down-on-<date>` |
| BTC Up/Down | BTC | 5 min | `btc-updown-5m-<epoch>` (also covered by crypto) |

Discovery generates short-window slugs from the current UTC clock and uses Gamma search for
daily finance markets. It caches results for `PB_DISCOVERY_REFRESH_SECONDS`.

## Live by default

The dashboard now runs the simple Up/Down pair rule from the video. When `Up ask + Down ask`
is below `1 - taker fee - minimum edge`, it buys both legs and merges them back into collateral.
The built in taker fee buffer is 3.5 cents, so a 0.970 pair is skipped and a 0.960 pair is allowed.

Put a funded wallet key in `.env` before pressing Start. The SDK derives CLOB credentials from
that key, so there are no API keys to paste into the UI.

There is no guaranteed win rate. Risk caps and the daily kill switch are the guardrails.
`PB_STRATEGY=maker` still enables the post-only two-sided maker engine if you want that mode.

## Architecture

- `app/discovery.py` - finds the four Up/Down families.
- `app/market_data.py` - Gamma + CLOB public order books.
- `app/maker.py` - inventory, skewed post-only bids, pair-cost target, merge triggers.
- `app/strategy.py` - momentum + order-book imbalance + z-score agreement; no-trade otherwise.
- `app/engine.py` - lifecycle, maker loop, fill sync, merge, risk gates, forced exit, tick recording.
- `app/brokers.py` - paper fills walk the real book; live fills use the official `polymarket-client` SDK.
- `app/backtest.py` - replays stored ticks and sweeps parameters.
- `app/server.py` / `app/static/index.html` - local control UI and REST API.
- `docs/` - generated static dashboard deployed to GitHub Pages (never edit by hand).
- `scripts/build-pages.sh` - rebuilds `docs/` from the UI source.
- `scripts/log-update.py` - appends to this Update Log and marks the old entry `(previous)`.

Reference repos used: `Polymarket/py-sdk`, `Polymarket/agents`, `Polymarket/poly-market-maker`,
`Polymarket/agent-skills`. No third-party AI/RAG stack is bundled.

## Run

```bash
cp .env.example .env
./run.sh
# open http://127.0.0.1:8000
```

Default is **live**. Set `POLYMARKET_PRIVATE_KEY` in `.env`, run `./run.sh`, open the dashboard
and press **Start**. The bot will refuse to start without a key. It then quotes both sides of the
enabled Up/Down windows and merges pairs as they accumulate.

### Dashboard link

Open https://comradeonboard.github.io/poly-bot/ while `./run.sh` is running on this laptop.
The page connects to the local machine automatically, with no setup fields in the UI.

Deployment is automatic: every push to `main` runs `.github/workflows/pages.yml`, which rebuilds
`docs/` from `app/static/index.html` and publishes it. To regenerate locally: `bash scripts/build-pages.sh`.

### API key / credentials for live mode

Polymarket CLOB has two auth layers:
1. **L1:** your wallet signs an EIP-712 `ClobAuth` message.
2. **L2:** API credentials (`apiKey`, `secret`, `passphrase`) are derived from that signature,
   and each private request is HMAC-SHA256 signed.

The official SDK does both from `POLYMARKET_PRIVATE_KEY` (and optional
`POLYMARKET_WALLET_ADDRESS` for proxy wallets). You do **not** paste API keys into the UI.

To run:
1. Fund the Polymarket account with USDC.e on Polygon.
2. Put the signer key in `.env`. `PB_MODE=live` and `PB_ALLOW_LIVE=true` are already the defaults.
3. Start the server and press **Start**.
4. Start with `PB_MAX_TRADE` at the minimum that satisfies the book's `min_order_size`.
5. If your funds are in an email/proxy Polymarket wallet, also set `POLYMARKET_WALLET_ADDRESS`
   to that wallet address. The signer key must be authorized for that wallet.

> Check Polymarket's Terms of Service before trading. US persons and certain
> jurisdictions are prohibited from trading on Polymarket, including via agents.

## Risk controls (cannot be overridden by a signal)

- max quote size, max total exposure, max residual per market
- pair cost target `PB_PAIR_TARGET`, so bids never assemble a pair above the target
- max daily loss, kill switch stops all entries
- max fills per rolling 24h
- no quote in the first `PB_ENTRY_AFTER_SECONDS` or last `PB_MIN_WINDOW_REMAINING` of a window
- cancel quotes and unwind `PB_FORCE_EXIT_SECONDS` before resolution
- merge matched pairs at `PB_MIN_MERGE` so capital can work the next window

## Endpoints

`GET /api/status`, `/api/config`, `/api/categories`, `/api/markets`, `/api/discover`,
`/api/trades`, `/api/logs`, `/api/equity`, `/api/backtest`, `/api/backtest/sweep`;
`POST /api/start`, `/api/stop`, `/api/close-all`, `/api/settings`.
Bind to `127.0.0.1` and do not expose the API publicly.
