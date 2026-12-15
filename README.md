# Stock Jump Intelligence

A real-time scanner for Indian equities (NSE) that detects **statistically unusual price moves**, explains them with **exchange filings and news**, and then **tests itself honestly**. Every alert is logged, followed up and scored. On top of the scanner sits a small **Strategy Lab** for daily-bar research and two forward paper books.

> **Setup and daily use:** [SETUP_GUIDE.md](SETUP_GUIDE.md) · **Results:** [RESULTS.md](RESULTS.md)
>
> Research and information tool only. It places no orders and gives no buy or sell advice. Market data comes from a personal Zerodha Kite Connect subscription and is **not** included in this repository.

**Headline finding:** the detector works, catching about 3 in 4 big movers, often within minutes. But trading the alerts has **no edge after costs**, and two rules that looked good in back-tests did not survive live testing. See [RESULTS.md](RESULTS.md).

---

## What it does

```mermaid
flowchart LR
    A[Kite live ticks] --> B[1-min bars]
    A --> E[EARLY warning<br/>every 5 s]
    B --> C[Scan ~490 stocks<br/>every minute]
    C --> D{Jump Score<br/>+ alert gate}
    D -->|alert| F[Catalyst check<br/>NSE filings + news]
    F --> G[Alert box + JSON + SQLite]
    G --> H[Evening: daily report<br/>+ alert ledger]
    H --> I[Did the alert<br/>work? rules tested live]
    J[6 years daily data<br/>stocks + futures OI] --> K[Strategy Lab<br/>walk-forward]
    K --> L[Paper books:<br/>ideal vs realistic]
```

**1. Detection (every minute, 09:15–15:30 IST)**
- **Price abnormality.** Return z-scores over 1/5/15/30/60-minute windows and the day, measured against the stock's own 60-day volatility. Also ATR-scaled moves, gap and VWAP distance.
- **Time-of-day volume.** Volume is compared with the *median volume at the same minute* over the last 20 sessions, not with the daily average. This keeps the opening rush from looking unusual.
- **Attribution.** A regression splits each move into market, sector and company-specific parts, using Vasicek-shrunk betas. A move is only an alert if at least 50% of it belongs to the company.
- **Jump Score (0–100).** A weighted, config-driven score: price 40%, volume 25%, relative strength 15%, ATR 10%, news 10%. Alerting also needs a multi-condition gate.
- **EARLY warnings.** These come from live ticks every 5 seconds (≥2% in 3 minutes on ≥3× volume) and arrive before the minute closes.
- **Suppression and escalation.** One event per stock, direction and day, with escalation if the move grows.

**2. Catalyst ("why is it moving?")**
- NSE corporate filings and RSS news are attached to each alert.
- A rule-based classifier assigns categories such as results, order win, M&A or broker view, with a 0–100 confidence based on 35% timing, 30% materiality, 15% source, 10% size-fit and 10% confirmation.
- Evidence first: the system never invents a reason. Routine paperwork is never called a catalyst.

**3. Self-evaluation (every evening)**
- **Daily validation report:** how many big movers were flagged, and what happened after each alert.
- **Alert ledger:** every alert across all days, with outcomes at +5/15/30/60 minutes and at the close. Candidate trading rules are re-tested on live alerts.
- **Backfill and catch-up:** missed minutes (late start, network outage) are replayed from Kite minute history.

**4. Strategy Lab (daily bars, 2020–2026)**
- Event and rebalance back-tests with next-open fills, realistic Indian costs (0.30% round trip for cash delivery, 0.15% for futures) and ATR stops.
- A 60/40 walk-forward split and a deflated-Sharpe "luck bar".
- Strategies tested: post-jump drift, jump reversal, short-term reversal, 52-week breakout, cross-sectional momentum, low volatility, sector pairs, and futures open-interest build-up.

**5. Paper books (forward test from 6 Nov 2026)**
- **Ideal book:** the Lab's combination of rules, in fractional sizes.
- **Realistic book:** the same signals in a ₹10 lakh account. Futures trade in whole lots with 25% margin, positions close at expiry, shares are whole numbers, and signals the account cannot afford are skipped and listed.

## Screenshots (live run, 14 Dec 2026)

**An alert as it appears in the scanner.** It shows the price and day move, the move over each time window, ATR context, volume against the normal volume for that minute of the day, the Jump Score, the market / sector / company split, back-tested history, and the catalyst check. Here no filing or news was found, so the reason is reported as unexplained instead of being guessed.

![Unusual-move alert: Paradeep Phosphates](docs/images/alert_unusual_move_paradeep.png)

**A follow-up on an existing alert ("move extending").** The company accounts for 98% of the move; the market and sector were flat.

![Move-extending update: Tata Communications](docs/images/alert_move_extending_tatacomm.png)

**A pullback on a strong day, with related news attached.** The news item is labelled LOW confidence and "not confirmed", because it is coverage of the move, not a filing.

![Pullback alert with news: Avanti Feeds](docs/images/alert_pullback_with_news_avantifeed.png)

**The per-minute scan log.** Each line lists the number of stocks scanned, the scan time and the top movers with their Jump Scores. New NSE filings and news are stored as they arrive.

![Per-minute scan log](docs/images/scan_log_per_minute.png)

**The speed monitor (`speed.ps1`).** Seconds per one-minute scan during the day. Anything above the 60 s line would skip minutes. On this day the scan time rose from about 3 s to about 25 s mid-session but stayed under the limit, with no stale-data minutes.

![Scan-speed monitor](docs/images/speed_monitor.png)

## Repository layout

| Path | Contents |
|---|---|
| `app/detection/` | price and volume anomaly, onset, Jump Score and gate, quality grade |
| `app/analysis/` | relative strength and beta decomposition |
| `app/intelligence/` | filings, news, catalyst classifier |
| `app/data/` | data providers: Kite, Yahoo, CSV, synthetic; fallback chain, rate limiting |
| `app/lab/` | Strategy Lab engine, strategies, realistic rupee simulator |
| `app/research/`, `app/backfill.py`, `app/catchup.py` | after-alert research, gap filling |
| `scripts/` | entry points: scanner, reports, ledger, backfill, lab, paper books, replay |
| `config/config.yaml` | every threshold and weight (no code changes needed to tune) |
| `tests/` | pytest suite (synthetic data, no network) |
| `*.ps1` | one-click Windows launchers |
| `ARCHITECTURE.md`, `DATA_SOURCES.md` | design notes, data sources and their limits |

## Quick start

**New here? Follow [SETUP_GUIDE.md](SETUP_GUIDE.md)**: install, Kite keys, the daily routine and how to read every report.

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows (source .venv/bin/activate on Linux/macOS)
pip install -r requirements.txt
copy .env.example .env             # add your own KITE_API_KEY / KITE_API_SECRET
pytest -q                          # runs offline on synthetic data

# offline demo: replay synthetic sessions with known injected jumps
python scripts/replay.py --source synthetic --days 10 --step 1 --quiet

# live (needs a Kite Connect subscription)
python scripts/kite_login.py       # once a day
python scripts/run_scanner.py      # during market hours
python scripts/daily_report.py --date YYYY-MM-DD --db data/kite.db --tag kite
python scripts/alert_ledger.py --summary
```

On Windows each step has a launcher: `scanner_kite.ps1`, `report.ps1`, `backfill.ps1`, `lab_paper.ps1` and others.

## Design principles
- **No look-ahead.** Signals use data up to a bar's close, and fills happen at the next bar's open.
- **Costs and constraints first.** Costs are always included. The realistic book adds lot sizes, margin and expiry.
- **Design / test split, and live verification.** A rule is not trusted until it holds on alerts it has never seen.
- **Keys only in `.env`.** No order-placement code. Market data is not redistributed.

## Tech
Python, pandas, NumPy, SciPy, SQLAlchemy/SQLite, pydantic, kiteconnect (WebSocket + REST), httpx, feedparser, pytest.

## License
MIT. See [LICENSE](LICENSE). This is not investment advice.
