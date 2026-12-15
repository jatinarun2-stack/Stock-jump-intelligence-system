# Kite Connect integration plan

Goal: replace Yahoo as the PRIMARY market-data source with Zerodha Kite Connect
(official exchange data, real-time WebSocket), keep Yahoo as automatic fallback.
No order code is written - the system stays read-only, no BUY/SELL.

## What changes for the user
| | Yahoo (now) | Kite (after) |
|---|---|---|
| Scan time | 40-150 s | ~5-10 s (calculation only) |
| Data delay | 1-2 min, sometimes stale | real-time ticks |
| Previous close | often missing (135-495 stocks/day repaired) | official, from Kite |
| Missed minutes | slow scans skip minutes | none expected |

## Verified Kite facts (docs, 14-Oct-2026)
- Connect plan: Rs 500 / app / month (real-time WebSocket + historical candles).
- Login: kite.zerodha.com/connect/login?api_key=... -> redirect with `request_token`
  -> POST /session/token with checksum = SHA-256(api_key + request_token + api_secret)
  -> `access_token`, valid until 06:00 next day (regulatory) => one browser login every trading day.
- WebSocket: up to 3,000 instruments per connection, 3 connections per key; modes ltp / quote / full.
- Rate limits: historical 3 req/s, quote 1 req/s, others 10 req/s.
- To confirm on day 1: max date range per 1-minute historical request.

## Step 0 - user, one time (~15 min)
1. developers.kite.trade -> log in with Zerodha ID -> Create new app -> type **Connect** -> pay Rs 500.
2. Redirect URL: `http://127.0.0.1:5000/callback`
3. Copy API key + API secret into `.env` in the project folder:
   `KITE_API_KEY=...` and `KITE_API_SECRET=...`  (never paste them in chat).
4. `pip install kiteconnect`

## Step 1 - daily login helper  (scripts/kite_login.py)
- Opens the Kite login page in the browser, runs a tiny local server on 127.0.0.1:5000,
  catches the `request_token`, exchanges it, saves the access token to `data/kite_token.json`
  (date-stamped, git-ignored). ~30 s each morning.
- `start_scanner.ps1` / `.bat`: if today's token is missing, run the login first.
- If the user skips login, the scanner says so and runs on Yahoo (nothing breaks).

## Step 2 - instrument map  (app/data/market/kite_instruments.py)
- Download Kite's instrument list once a day (cached CSV), map NSE symbol -> instrument_token
  for the 486 stocks + NIFTY 50 + sector indices. Report any symbol that does not map.

## Step 3 - KiteProvider  (app/data/market/kite.py)
- Implements the existing MarketDataProvider interface, so the engine itself does not change:
  - `get_daily_batch`  -> historical "day" candles (prev close = official close).
  - `get_intraday_batch` for past days -> historical "minute" candles (volume profiles, catch-up).
  - `get_intraday_batch` for today -> served from the live bar builder (Step 4), no HTTP call.
- Respects 3 req/s; morning preparation estimated ~3-4 min for 486 stocks (same as now).

## Step 4 - live ticks -> 1-minute bars  (app/data/market/kite_stream.py)
- KiteTicker WebSocket in a background thread, mode "quote" (price + cumulative day volume).
- Builds 1-minute OHLCV bars in memory; bar volume = difference of cumulative volume.
- Bar for minute M closes at M+1 (same "completed bars only" rule as today - no look-ahead).
- Auto-reconnect; on reconnect, missing minutes are back-filled from historical minute candles.
- Ticks only during 09:15-15:30.

## Step 5 - fallback order
- `config.yaml: market_data.providers: [kite, yahoo, csv]`
- Kite down / token expired -> existing fallback + circuit breaker switch to Yahoo automatically,
  with a clear message on screen. health_check shows which provider served each scan.

## Step 6 - tests (before any live use)
- Fake tick stream -> bars match expected OHLCV exactly.
- Cumulative-volume reset / out-of-order ticks / reconnect gap back-fill.
- Token missing or expired -> clean fallback to Yahoo.
- Full existing suite must still pass.

## Step 7 - go-live check (first Kite day)
1. Morning: `kite_login`, start scanner -> startup line shows "provider: kite".
2. Run Yahoo side-by-side for one day (`--provider yahoo --db data/yahoo_check.db`) to compare
   alerts and prices; spot-check 3-4 alerts against the Kite app.
3. Evening: daily_report + health_check; expect scan time < 15 s and 100 % minute coverage.

## Rules kept unchanged
Thresholds, gates, catch-up, 15:20 cut-off, prev-close checks, reports, alert format, database.
Keys only in `.env`. Data for personal use only (Kite terms). No order placement code.
