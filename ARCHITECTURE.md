# Stock Jump Intelligence: Design Document

This document covers the pre-coding deliverables (§35.1–14 of the brief). Data-source detail is in [DATA_SOURCES.md](DATA_SOURCES.md).

---

## 1. System architecture

```
                         ┌──────────────────────── config/config.yaml + .env ───────────────────────┐
                         │                                                                          │
 ┌──────────────┐   ┌────▼─────────────────┐   ┌───────────────────────┐   ┌──────────────────────┐ │
 │ Market-data  │──▶│  SCANNER (1-min loop)│──▶│ DETECTION ENGINE      │──▶│ SUPPRESSION /        │ │
 │ providers    │   │  universe, clock,    │   │ price_anomaly         │   │ EVENT MANAGER        │ │
 │ (fallback    │   │  liquidity filters   │   │ volume_anomaly (ToD)  │   │ one event per        │ │
 │  chain)      │   └──────────────────────┘   │ relative_strength     │   │ stock+direction      │ │
 └──────────────┘                              │ jump_score            │   └─────────┬────────────┘ │
                                               └───────────────────────┘             │ jump ≥ T    │
      Phase 1 ends here  ─────────────────────────────────────────────────────────── ▼ ──────────┘
 ┌──────────────┐   ┌──────────────────────┐   ┌───────────────────────┐   ┌──────────────────────┐
 │ News / RSS / │──▶│ EVIDENCE COLLECTOR   │──▶│ EVENT-TIME ANALYSIS   │──▶│ CATALYST CONFIDENCE  │
 │ GDELT        │   │ dedup → EVENT_ID     │   │ news_ts vs onset_ts   │   │ 0-100, HIGH…UNCONF.  │
 │ NSE/BSE RSS  │   │ entity match, embed. │   │ timeline builder      │   └─────────┬────────────┘
 └──────────────┘   └──────────────────────┘   └───────────────────────┘             │ conf/score gate
                                                                                      ▼
                                               ┌───────────────────────┐   ┌──────────────────────┐
                                               │ LLM ANALYST (evidence │──▶│ ALERT SINKS          │
                                               │ only, cited claims)   │   │ terminal/JSON/Tg/... │
                                               └───────────────────────┘   └──────────────────────┘
                     All stages read/write ──▶  SQLAlchemy DB (SQLite → Postgres)  ◀── Streamlit dashboard
```

Design principles:

* **Evidence first.** Every field in an alert maps to a stored measurement or a stored source row. No field is free text generated without a source.
* **Cost funnel.** The cheap stages run on all stocks: free data, then vectorised statistics. Stock-specific news lookups run only on candidates, and the LLM runs only on alerts that already have evidence.
* **No look-ahead.** Every computation takes an explicit `as_of` timestamp. Data after `as_of` is sliced away twice, once by the provider and again inside the metric functions. This is what makes replay and backtests trustworthy.
* **Pluggable providers.** Providers are abstract interfaces with a fallback chain and a circuit breaker.
* **Config over code.** All thresholds, weights, filters and universes live in YAML.

## 2. Data-source comparison / 3. Free API availability / 4. Rate limits
See DATA_SOURCES.md. In summary:

* No free source gives **licensed, reliable, real-time, whole-universe** Indian tick data. `yfinance` works for research, but it is unofficial and throttled.
* A broker API is the pragmatic choice for live use. Kite Connect costs ₹500/month and is the only paid item in the plan.
* NewsAPI's free tier has a 24-hour delay and is barred from production use, so it is unsuitable. GDELT, Google News RSS and publisher RSS are the free real-time options.
* NSE and BSE **officially publish RSS feeds** for announcements. These are the primary source for catalysts.

## 5. NSE/BSE data-access considerations
* NSE's terms of use prohibit systematic or automated scraping and redistribution. The system therefore **does not scrape nseindia.com pages or its internal JSON endpoints.**
* Permitted routes are: exchange-published RSS feeds, daily archive files (bhavcopy, bulk/block deals, F&O bhavcopy) downloaded once a day, licensed broker feeds, and a manually refreshed universe CSV from niftyindices.com.
* Symbols use the NSE symbol as the key (`RELIANCE`). The BSE scrip code and ISIN are stored in `stocks` so BSE filings can be joined later.
* The trading session runs 09:15–15:30 IST (375 minutes). Pre-open runs 09:00–09:08. Exchange holidays are listed in config.
* Circuit limits matter. A stock locked at its upper circuit shows no volume surge after the lock. Phase 1 still scores the move, and later phases will read the circuit band.

## 6. News-source strategy (Phase 2–3)
1. **Continuous ingestion (cheap).** Poll exchange RSS every 60 seconds and publisher RSS every 2–5 minutes. Store the headline, URL, published timestamp, source and snippet.
2. **On-demand search (only for candidates).** Run GDELT and Google News RSS queries such as `"<company name>" OR <symbol>`, limited to the window [onset − 24h, now].
3. **Entity match.** Match on symbol, company-name aliases and ISIN. Uncertain cases go to spaCy NER.
4. **Deduplication.** Normalise URLs (strip utm/amp), check headline similarity (rapidfuzz), cosine similarity of sentence-transformer embeddings, and a time window. Similar articles group into an `EVENT_ID`.
5. **Source tiers.** Tier 1 is exchange filings and the company. Tier 2 is Reuters, PTI and the major business dailies. Tier 3 is aggregators and blogs. Tier 4 is social media, always labelled *UNVERIFIED MARKET CHATTER*.

## 7. Database schema
Built with SQLAlchemy Core. Types are portable, so switching from SQLite to Postgres only needs `DATABASE_URL` changed. Tables marked (P1) are populated in Phase 1. The others are created now, so later phases need no migrations to start.

| Table | Key columns | Notes |
|---|---|---|
| `stocks` (P1) | ticker PK, exchange, name, isin, bse_code, sector, industry, sector_index, market_cap_cr, active | from universe CSV |
| `company_metadata` | ticker, key, value, source, as_of | aliases, IR URL, etc. |
| `price_data` (P1, optional) | ticker, ts, interval, o/h/l/c/v, source; unique(ticker, ts, interval) | bar cache |
| `volume_profiles` (P1) | ticker, minute_of_session, mean_log_cumvol, std_log_cumvol, n_days, as_of | time-of-day volume norm |
| `scan_runs` (P1) | id, started_at, as_of, n_stocks, n_candidates, n_alerts, duration_ms, errors | observability |
| `detections` (P1) | id, scan_run_id, ticker, as_of, jump_score, direction, metrics JSON | every candidate ≥ candidate threshold |
| `alerts` (P1) | alert_id PK, ticker, direction, first_detected, last_updated, onset_ts, peak_score, status, n_updates, payload JSON | one row per *event*; updated, not duplicated |
| `alert_updates` (P1) | alert_id, as_of, jump_score, return_pct, note | escalation history |
| `provider_health` (P1) | provider, ts, ok, latency_ms, error | fallback log |
| `news` | id, url_norm unique, source, source_tier, headline, snippet, published_ts, fetched_ts, tickers JSON, event_id | Phase 2 |
| `filings` | id, exchange, ticker, category, subject, published_ts, url, attachment_url | Phase 3 |
| `events` | event_id, ticker, event_type, first_seen_ts, summary, n_sources, primary_source_found | deduped cluster |
| `catalysts` | id, alert_id, event_id, category, temporal_score, primary_score, relevance, magnitude, independence, confidence, label | Phase 4 |
| `evidence` | id, alert_id, claim, source, source_type, url, timestamp, confidence | §27 traceability |
| `fno_data` | ticker, ts, expiry, oi, oi_change, fut_price, basis, pcr | Phase 12 |

## 8. Detection methodology (implemented in Phase 1)

Inputs are intraday bars (1m preferred; 5m also works), daily history (≥ 60 sessions), benchmark and peer returns.

**Price metrics** (`price_anomaly.py`): windowed returns over 1/5/15/30/60 minutes (as-of lookup), change since previous close, intraday return since open, gap %, VWAP and distance from it, distance from day high and low.

**Historical abnormality:**
* `σ_d` is the standard deviation of daily close-to-close returns over the lookback. A robust MAD estimate is optional.
* Day-return z = (r_day − μ_d) / σ_d.
* Window z uses σ_w = σ_d · √(w/375) · k_intraday. This is the sqrt-time scaling of daily volatility. The √-scaling understates opening-minute volatility, so the first 15 minutes use a configurable `opening_vol_multiplier`.
* ATR-adjusted move = (P − prev_close) / ATR14. Wilder's true range includes gaps.
* The z-score is computed on log returns so that large moves are symmetric.

**Volume anomaly with time-of-day normalisation** (`volume_anomaly.py`):
* The *time-of-day profile* is built when there are ≥ N previous intraday sessions. For every session minute m it stores the mean and standard deviation of log(cumulative volume up to m).
  - volume multiple = cumvol_today(m) / exp(mean_log_cumvol(m))
  - volume z = (log cumvol_today − mean) / std
* If there is not enough intraday history, the fallback is a U-shaped default profile F(m) × ADV20, with z based on the standard deviation of log daily volume. The output records which method was used.
* *Recent surge* signals compare the last **5 and 15 minutes** of volume with the profile's expected volume for those same slices. The *effective* multiple is max(cumulative, 0.8 × recent). Testing showed that cumulative volume alone lags a midday jump by 5–10 minutes.

**Relative strength and decomposition** (`relative_strength.py`):
* Market return comes from the benchmark index. If that is unavailable, it is the median return of the universe.
* Sector return comes from the sector index. If that is unavailable, it is the median of peers in the universe, excluding the stock itself.
* Betas come from 60-day OLS: β_m regresses the stock on the market, then β_s regresses the residual on (sector − market). Both are **Vasicek-shrunk towards 1** (prior sd 0.3). Unshrunk sector betas have a standard error of about 0.3, and in testing that noise leaked sector moves into the "company-specific" residual and caused false alerts on sector days.
* The move decomposes as r = β_m·r_m (market) + β_s·(r_sec − r_m) (sector) + ε (company-specific). The shares reported are |component| / Σ|components|.
* The company-specific ε is also expressed in σ_idio units (residual std scaled to the current fraction of the session).
* The same decomposition is computed over 5/15/30-minute windows (ε_w / σ_idio,w), so a sharp midday move is judged against what its sector did *in the same minutes*.
* **This is a statistical attribution, not a catalyst.** The alert labels it that way.

**Jump score** (`jump_score.py`), 0–100. Each component maps to 0–100 with a linear ramp between a `floor` and a `cap`:

| Component | Weight | Raw input | Floor → cap |
|---|---|---|---|
| price_abnormality | 0.40 | max(|day z|, max window z × 0.8) | 1.5 → 5.0 σ |
| volume_abnormality | 0.25 | log(max(cum multiple, 0.8 × recent-surge multiple)) | 1× → 6× |
| relative_strength | 0.15 | max(day idio z, 0.8 × window idio z), counted only in the move's direction | 1.0 → 4.0 σ |
| volatility_adjusted | 0.10 | (P − prev close)/ATR in the move's direction | 0.75 → 3.0 ATR |
| news_catalyst | 0.10 | *not available until Phase 4* | – |

When a component is unavailable, its weight is spread over the available components (`renormalize_missing_components: true`), and the alert lists which components were missing.

**Alert gate.** All of the following must hold:
1. The stock passes the liquidity filters: minimum 20-day average traded value in ₹, minimum ADV in shares, minimum market cap, minimum price, and enough history.
2. At least one **trigger** fires: a 5m/15m/1h window move ≥ its threshold, or |day z| ≥ `return_zscore`.
3. |abnormal move| ≥ `min_abs_move_pct`. This stops a 1.2% move in a very low-volatility stock from alerting. The *abnormal move* is measured over its **anchor**: the day, or the look-back window whose z-score is clearly larger. A stock up 3% that crashes 5% in five minutes is therefore a −5% down-move, not a +0.4% day.
4. The volume confirmation holds (multiple ≥ `min_volume_multiple`).
5. jump_score ≥ `jump_score` threshold.
6. The move is not market- or sector-driven. If the company-specific part of the anchor move is < `min_idiosyncratic_move_pct`, **or** it accounts for less than `min_company_share` (50%) of |market| + |sector| + |company|, the detection is stored as `market_wide` and does not alert, unless configured to.

**Onset estimate (most-anomalous window).** The `onset_ts` is the start of the abnormal move, which is critical for the Phase 4 timing analysis. For every reference point s (the previous close, or any bar close today), compute z(s) = sign · ln(P_now/P_s) / (σ_min·√(now − s)). The onset is the bar after the s that maximises z. A sharp jump beats a slow drift because long windows pay √time. The previous close sits 112.5 "minutes" before the open (overnight variance ≈ 30% of a day), so if it wins, the move is a gap with its onset at 09:15. In replay the mean onset error was 0.2 minutes. The *volume onset* is the first bar in the crossing window whose own volume is ≥ `k×` expected.

**Suppression.** An event is keyed by (ticker, direction, trading day). Later detections *update* the event with the new score, move and peak. A re-alert ("escalate") is sent only if the move extends by ≥ `escalation_move_pct`, or the score rises by ≥ `escalation_score_delta` after `cooldown_minutes`. There is always at least `min_minutes_between_notifications` between notifications. A reversal in direction opens a new event.

## 9. Catalyst scoring methodology (Phase 4 design)
Catalyst confidence is scored 0–100:

| Component | Weight | Scoring |
|---|---|---|
| Temporal alignment | 30 | Δ = onset − publication. Δ ∈ [0, 15m] scores 100. For Δ ∈ (15m, 24h] the score decays with a 3-hour half-life. Pre-market news (published before 09:15 on the same day) is treated as Δ = open. **News published after the onset scores 0 as a cause.** It is kept as *coverage*, unless it quotes an earlier filing. |
| Primary-source confirmation | 25 | Exchange filing = 100, company IR = 90, Tier 2 only = 40, none = 0 |
| Relevance | 20 | Classifier probability that the event concerns *this* company and is a price-relevant category |
| Magnitude / significance | 15 | For example, order size / market cap, or EPS surprise vs consensus (when available) |
| Independent confirmation | 10 | Distinct Tier 1–2 sources: 1 = 30, 2 = 70, ≥ 3 = 100. Contradictions apply a penalty. |

Labels are HIGH (80–100), MEDIUM (60–79), LOW (40–59) and UNCONFIRMED (< 40). They map to the brief's Confirmed / Likely / Possible / No identifiable catalyst. Every alert carries the disclaimer: *"Analytical confidence score, not proof of causality."*

## 10. Project directory structure

```
stock-intelligence/
├── app/
│   ├── config.py                  # pydantic settings loaded from YAML + .env
│   ├── utils/time.py              # IST session calendar helpers
│   ├── data/market/               # base.py, yahoo.py, csv_provider.py, synthetic.py, fallback.py, ratelimit.py
│   ├── data/{news,filings,fundamentals}/   # Phase 2–3
│   ├── detection/                 # price_anomaly.py, volume_anomaly.py, jump_score.py, onset.py
│   ├── analysis/                  # relative_strength.py (Phase 1); sector/fno later
│   ├── intelligence/              # Phase 2–4
│   ├── llm/                       # Phase 5
│   ├── alerts/                    # formatter.py (terminal + JSON), suppression.py; telegram etc. Phase 7
│   ├── database/                  # schema.py, repository.py
│   ├── dashboard/                 # Phase 6
│   └── scanner.py                 # orchestrates a scan cycle
├── config/config.yaml, config/universe/*.csv
├── scripts/                       # run_scanner.py, replay.py, fetch_history.py
├── tests/
├── ARCHITECTURE.md, DATA_SOURCES.md, README.md, requirements.txt, .env.example
```

## 11. Dependencies
* **Phase 1 (installed):** pandas, numpy, scipy, pydantic, PyYAML, SQLAlchemy, python-dotenv, yfinance (optional at runtime), pytest.
* **Phase 2–4:** httpx, feedparser, beautifulsoup4, rapidfuzz, sentence-transformers (all-MiniLM-L6-v2, about 90 MB), spaCy (en_core_web_sm).
* **Phase 5:** anthropic / openai / google-genai (optional), or Ollama over HTTP.
* **Phase 6–7:** streamlit, plotly, APScheduler (optional), python-telegram-bot or plain httpx.
* Polars, statsmodels and scikit-learn are deliberately deferred. numpy and pandas cover Phase 1, and fewer dependencies mean fewer breakages.

## 12. Development roadmap
| Phase | Deliverable | Exit criterion |
|---|---|---|
| **1** ✅ | Scanner, price/volume anomaly, jump score, suppression, DB, terminal/JSON alerts, replay harness | Tests pass. Synthetic replay detects injected jumps with ≤ 5 minutes delay and no alerts on null stock-days. |
| 2 ✅ | News aggregation (RSS, GDELT, Google News), dedup, entity matching, alert news timeline | Offline tests pass (25 news tests). Live: run `news_check.py --probe` and check 20 real movers |
| 3 ✅ | NSE RSS filings (7 feeds), bulk/block deals, symbol resolution, alert integration; Nifty 500 universe builder | Offline tests pass. Live: `filings_check.py --probe`. BSE is deferred because its RSS page returned 403 to verification. |
| 4 | Catalyst classifier, event-time analysis, confidence, timeline | Hand-labelled set of 100 moves: HIGH precision ≥ 85% |
| 5 | LLM evidence synthesis, with citations checked against stored evidence | Zero uncited claims on the test set |
| 6 | Streamlit dashboard | – |
| 7 | Telegram / email / webhook sinks | – |
| 8 | Historical backtest suite and metrics | Report on detection rate, false positives, delay |

## 13. Estimated computational requirements
* **Universe:** Nifty 500 with 1-minute cycles, about 375 cycles/day.
* **CPU:** vectorised metrics take about 2–5 ms per stock, so roughly 1–3 s per cycle on one core. The bottleneck is **data fetch**: a yfinance batch of 500 tickers takes 20–60 s and gets throttled, while a broker WebSocket is effectively instant.
* **Memory:** 500 stocks × 375 bars × 6 cols × 8 B ≈ 9 MB/day, plus profiles (500 × 375 × 2 floats) ≈ 3 MB. Under 500 MB in total, including pandas overhead.
* **Storage:** only detections and alerts are stored by default. That is about 1–20 MB/month in SQLite. With `persist_bars: true` it grows by about 1 GB/year for Nifty 500 1m bars.
* **Phase 4 NLP:** MiniLM embeddings take about 5 ms/headline on CPU, and no GPU is needed.
* **LLM (Phase 5):** at 5–20 alerts/day and about 6k tokens each, that is roughly 30–120k tokens/day.

## 14. Risks and limitations
1. **Data licensing.** Yahoo and exchange data are for personal research only. Live use should move to a broker feed.
2. **Data quality.** yfinance intraday bars can be missing, late (1–2 minutes), or revised. Corporate actions (splits, bonuses) distort unadjusted history. Daily history is used adjusted, and bar gaps are tolerated.
3. **Latency.** Free sources lag 1–2 minutes, so detection delay depends on the data source more than on the algorithm.
4. **Statistical limits.** Sqrt-time scaling mis-states intraday volatility, especially at the open. Volatility changes over time (earnings seasons). Fat tails make z-scores above 3 more common than a normal distribution implies. The thresholds are tuned for signal-to-noise, not for statistical significance.
5. **Circuit-locked stocks** show a frozen price and falling volume, which weakens the volume signal.
6. **Attribution ≠ causation.** Both the return decomposition and catalyst confidence are analytical estimates.
7. **News timestamps.** Publisher timestamps can be wrong, time-zone-shifted or updated in place. GDELT timestamps are crawl times. Exchange filings carry the most reliable timestamps.
8. **Survivorship bias** in backtests that use today's Nifty 500 list.
9. **LLM risk.** Hallucination is controlled by evidence-only prompts and citation validation, but it is not eliminated.
10. **Not investment advice.** The system never emits buy or sell signals.
