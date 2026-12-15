# Stock Jump Intelligence (Phase 1)

A market-intelligence scanner for **Indian equities (NSE/BSE)**. It detects *statistically unusual* price moves, measures them against the stock's own history, its sector and the market, and records a traceable alert. Later phases add the "why" (news, filings, catalyst confidence).

> Research and information tool only. It never produces buy or sell signals.

* Design: [ARCHITECTURE.md](ARCHITECTURE.md), which covers all 14 pre-coding deliverables
* Data sources, limits and legal notes: [DATA_SOURCES.md](DATA_SOURCES.md)

## Phase 1 scope
| Built | Not yet (later phases) |
|---|---|
| Configurable universe and liquidity filters | News / RSS / GDELT (P2) |
| Provider interface, fallback chain, circuit breaker | NSE/BSE filings via RSS (P3) |
| Yahoo (yfinance), CSV and synthetic providers | Catalyst classification and confidence (P4) |
| Price metrics: 1/5/15/30/60-min returns, gap, VWAP, day high/low distance | LLM evidence synthesis (P5) |
| Historical abnormality: return z, window z, ATR move, volatility-adjusted move | Streamlit dashboard (P6) |
| **Time-of-day-normalised volume** (empirical profile, U-shape fallback) plus 5/15-min surge | Telegram/email/webhook (P7) |
| Relative strength vs market and sector, day and window level (Vasicek-shrunk betas) | Full historical backtest on real data (P8) |
| Configurable **Jump Score** (0–100) and multi-condition alert gate | |
| Move-onset estimate (price and volume) for later news timing | |
| Suppression: one event per stock, direction and day, with escalation | |
| SQLite/Postgres schema (all phases), JSON and terminal alerts | |
| Replay harness and synthetic ground truth | |

## Quick start
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                 # no keys needed for Phase 1

pytest -q                            # 58 tests, about 90 s (integration replay included)

# Replay 10 synthetic sessions with known injected events and print detection metrics
python scripts/replay.py --source synthetic --days 10 --step 1 --quiet

# False-positive check on a pure-noise market
python scripts/replay.py --source synthetic --no-events --days 20 --step 5 --quiet

# Real data: download history from Yahoo (1m bars cover about the last 7 days), then replay
python scripts/fetch_history.py --interval 1m --days 7
python scripts/replay.py --source csv --dates 2026-09-29

# Live during market hours (09:15–15:30 IST), one scan per minute
python scripts/run_scanner.py
python scripts/run_scanner.py --once          # a single scan now
```
Alerts print to the terminal and are written to `data/alerts/<ALERT_ID>.json`, with an update history. Everything is stored in `data/stock_intel.db`.

## Tuning without code
All thresholds and weights live in `config/config.yaml`: triggers (`price_change_5m/15m/1h`, `return_zscore`, `volume_multiple`), confirmations (`min_volume_multiple`, `min_abs_move_pct`, `min_idiosyncratic_move_pct`, `min_company_share`), `jump_score` weights and ramps, suppression, liquidity filters, providers and universe. Weights must sum to 1, and the config loader rejects invalid values.

To scan a different universe, point `universe.file` at a CSV with `ticker,name,exchange,sector,sector_index,market_cap_cr,isin`. For example, export the Nifty 500 constituent list from niftyindices.com and add the sector index names used in `app/data/market/yahoo.py`.

## How a detection works (one scan)
1. **Fetch** completed bars from 09:15 to `as_of` for every eligible stock, the benchmark and the sector indices (fallback chain).
2. **Price metrics.** Windowed returns and their z-scores (daily σ scaled by √time, inflated in the opening minutes), day return z, ATR move and VWAP.
3. **Volume.** Cumulative volume against the *same time of day* on previous sessions, plus 5- and 15-minute surge multiples.
4. **Relative strength.** A beta decomposition splits the move into market, sector and company-specific parts, over the day and over 5/15/30-minute windows.
5. **Anchor.** The move is measured over the most abnormal horizon. A stock up 3% that falls 5% in five minutes is treated as a *down* move.
6. **Jump Score** is a weighted sum of ramped components. News carries a 10% weight but is missing until Phase 4, so the other weights are renormalised and the alert says so.
7. **Gate.** An alert needs a trigger, a minimum move size, volume confirmation, a score of at least the threshold, and a company-specific move rather than a market-wide one.
8. **Onset.** The most-anomalous-window estimate of when the move started (09:15 for a gap). This is what Phase 4 compares against news timestamps.
9. **Suppression.** The first alert notifies. Later scans update the same event and re-notify only on material extension.

## Example alert
Actual scanner output from the synthetic replay (`scripts/replay.py`). **Synthetic data, not a real market event.** It shows the event state one hour after first detection (first alert at 10:37, two minutes after the injected onset at 10:35):
```
════════════════════════════════════════════════════════════════
UPDATE   [TATAPOWER-20260916-UP]
Tata Power  (NSE: TATAPOWER)   sector: Energy
────────────────────────────────────────────────────────────────
Price: ₹2,619.52   Day: +8.27% vs prev close ₹2,419.42
Abnormal move: ▲ +8.27% (since previous close)
Day range: ₹2,425.51 – ₹2,633.43   Gap: +0.29%   vs VWAP: +3.21%
Windows: 1m +0.03%  5m -0.38%  15m -0.12%  30m -0.23%  60m +4.99%
Volume: 1.4× normal for time of day (cumulative, z +1.3); recent 5m 2.0× / 15m 2.0×  [empirical profile]
Return z-score: +4.19   ATR move: +2.51   Jump Score: 77/100  (missing: news_catalyst)
Market: -0.12%   Sector: +0.24% (index:NIFTY_ENERGY)   Excess vs sector: +8.03%
Attribution (statistical): company 95% · sector 3% · market 2%
Timing: price onset 10:35 · volume onset 10:35 · detected 10:37
Triggers: 60m_move +4.99% ≥ 4.0%; return_z +4.19 ≥ 3.0
Why is it moving?  CATALYST: NOT YET ANALYSED (news/filings engine - Phase 2-4)
════════════════════════════════════════════════════════════════
```
Run the replay to see full real output. The JSON alert has the same fields plus `evidence[]` (every claim with its source and timestamp) and `catalyst.status = "NOT_ANALYSED"`.

## Phase 2: News aggregation (built)
When an alert fires, the scanner now attaches **related news, organised on a timeline around the move**:
```
News found (related - NOT yet judged as the cause):
  • 06-Oct 13:08  [5 min BEFORE the move began]  T2 Business Standard (+4 more sources)
      Nestle India announces price hike across product portfolio
Why is it moving?  CATALYST: NOT YET CLASSIFIED (catalyst engine - Phase 4)
```
*(The example uses invented test headlines from `tests/fixtures`.)*

| Piece | What it does |
|---|---|
| `app/data/news/http.py` | Polite HTTP: User-Agent, per-site rate limits, **robots.txt honoured**, retry/back-off on 429/5xx |
| `app/data/news/rss.py` | Publisher RSS feeds (polled every 3 min during market hours) plus Google News RSS search (only when an alert fires) |
| `app/data/news/gdelt.py` | GDELT DOC 2.0 search (only on alerts; timestamps are approximate first-seen times) |
| `app/intelligence/entity_match.py` + `config/universe/aliases.yaml` | Headline → ticker matching: names are case-insensitive, symbols (SBI, ITC, HUL, M&M) are case-sensitive, look-alikes are excluded ("SBI Life", "ITC Hotels", "Reliance Power", "NTPC Green") |
| `app/intelligence/dedup.py` | Groups the same story from many sites into one **EVENT_ID**: normalised URLs, headline similarity, time window (embeddings optional) |
| `app/intelligence/news_search.py` | Searches onset − 24 h … onset + 2 h, stores articles and events, and labels each event *N min BEFORE / after the move began* |

Only headline, short snippet, URL, source and time are stored; full article text never is. Phase 2 **does not** decide the cause. Ranking by timing, primary source, relevance and confidence is Phase 4.

```powershell
python scripts\news_check.py --probe                                   # which sources work from your PC
python scripts\news_check.py --feeds                                   # poll feeds once, list matched articles
python scripts\news_check.py --ticker NESTLEIND --at "2026-10-06 13:13" # news around a past move
python scripts\run_scanner.py                                          # live: alerts now include news
python scripts\run_scanner.py --no-news                                # live without news lookups
```

## Phase 3: Exchange filings + bigger universe (built)
**Bigger universe.** 32 large caps rarely make sudden moves. To build the Nifty 500 list from NSE's official constituent file:
```powershell
python scripts\build_universe.py --activate        # writes config/universe/nifty500.csv and switches config to it
```
Daily history is now downloaded in batches (100 stocks per Yahoo request). Scanning 500 stocks takes about 1.5 s of compute per minute. Yahoo download time dominates.

**NSE filings (primary sources, tier 1).** These come from NSE's officially published RSS feeds: announcements, financial results, board meetings, corporate actions, insider trading, SAST, and buy-backs. NSE's daily **bulk and block deal** files are added on top. Each filing is mapped to a ticker using the symbol in the attachment file name, or else the company name. When an alert fires, it shows:
```
Exchange filings (NSE - primary source; NOT yet judged as the cause):
  • 06-Oct 13:02  [11 min BEFORE the move began]  Press Release
      Nestle India Limited has informed the Exchange regarding a press release ...
  • BULK DEAL 2026-10-06: SOME MUTUAL FUND BUY 1,200,000 sh @ ₹1,325.40 (₹159.0 Cr)
```
*(Invented test data, in NSE's real format.)*

```powershell
python scripts\filings_check.py --probe       # do the NSE feeds work from your PC?
python scripts\filings_check.py --latest      # fetch now, list today's filings for universe companies
python scripts\filings_check.py --deals       # today's bulk/block deals
python scripts\run_scanner.py                 # live: polls filings every 3 min, deals hourly
```
NSE feeds carry only recent items, so filings history builds up while the scanner (or `--latest`) runs.

## Running every day (Windows)
* **Catch-up after a gap.** If the laptop sleeps, loses network, or the scanner starts late or is restarted, the next live cycle downloads today's bars once and replays the missed minutes. Alerts that happened in the gap are recorded with their real time and marked `[CATCH-UP · happened at HH:MM]`. Use `--no-catchup` to disable this.
* **Auto-restart.** `start_scanner.bat` runs the scanner and restarts it 30 s after any stop.
* **Auto-start (Task Scheduler).** Create Basic Task → Weekly, Mon–Fri, 09:05 → Start a program → `start_scanner.bat` (Start in: the project folder). In Properties → Conditions, tick "Wake the computer to run this task". In Settings, untick "Stop the task if it runs longer than 3 days".
* **Lid closed but plugged in.** Control Panel → Power Options → "Choose what closing the lid does" → *Plugged in: Do nothing*, so the scanner keeps running. If the PC is actually off, nothing runs, and catch-up fills the gap once it is back on (Yahoo keeps the day's 1-minute bars).

## Phase 1 test results
* **58 automated tests pass.** They cover unit maths (window returns, z-scores, VWAP, ATR, no look-ahead, time-of-day volume, 5m-bar support, betas and shrinkage, decomposition, onset, gate, suppression, fallback and circuit breaker, config validation, DB schema) plus an end-to-end replay.
* **Full replay** (10 sessions × 31 eligible stocks, a scan every minute, synthetic ground truth, `examples/replay_report.json`):

| Metric | Result |
|---|---|
| Company-specific events detected | **6 / 6** (one illiquid event correctly filtered) |
| Detection delay after true onset | mean **3.2 min**, max 8 min (a gradual 10-min, +3.5 % move in a low-vol stock) |
| Onset-time error | mean **0.2 min** |
| False positives | **0** in 310 stock-days, including a +4 % sector day and a −3 % market day |
| Notifications per event | 1.8 (first alert plus at most one escalation) |
| Pure-noise market, 640 stock-days (Gaussian and fat-tailed t₃ shocks) | **0** alerts |
| Robustness: 4 extra random seeds | 24 / 24 events detected, 0 false positives |

These numbers come from synthetic data, so they validate the *logic*. They do not validate real-market precision. Calibrating on real NSE data is Phase 8.

## Known limitations (Phase 1)
* **Data.** Live data needs a working feed. Yahoo is unofficial and throttled, and it was blocked from the build sandbox, so **all Phase 1 tests use synthetic and CSV data**. Real-data validation needs `fetch_history.py` on your machine, or a broker provider.
* The synthetic market is a factor model. It is useful for checking logic, delay and false-positive behaviour, but real markets have fatter tails, volatility clustering, circuit limits and data glitches, so **thresholds must be re-tuned on real data (Phase 8).**
* Volatility scaling uses √time. Intraday volatility is U-shaped, and the opening minutes use a single multiplier.
* Market cap is optional in the universe CSV (blank means the filter is skipped when `allow_unknown_market_cap: true`).
* Circuit-locked stocks, corporate actions on the scan day, and pre-open auction data are not handled yet.
* A single process with serial provider calls. Nifty 500 at 1-minute cadence works on metrics (about 5 ms per stock), but Yahoo fetch latency will dominate.
