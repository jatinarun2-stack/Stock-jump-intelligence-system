# DATA_SOURCES.md

Status of each source as checked on **30 Sep 2026**. Free tiers and terms change often, so check the provider's own page before you depend on one.
"Verified" means the limit was read from the provider's own pricing or terms page on that date. "Unverified" means it comes from community reports or docs I could not confirm.

> **Legal note.** This project is a personal research tool. Several sources below are licensed for **personal, internal, non-display** use only. Redistributing exchange data, or showing it to third parties, usually needs a licence from the exchange or vendor. This is not legal advice.

---

## 1. Market data (prices / volume)

| Source | Purpose | Free limit | Auth | India coverage | Reliability | Legal / usage | Role in system |
|---|---|---|---|---|---|---|---|
| **Zerodha Kite Connect** (Connect plan) | Real-time ticks over WebSocket, historical candles | **Free "Personal" plan has no historical or real-time data.** The Connect plan costs ₹500/month per app and includes WebSocket data and historical candles (verified). | API key + daily login token | NSE/BSE/NFO, full | High (broker-grade) | Licensed through the broker for the account holder's own use | **Recommended primary live source** |
| Other broker APIs (Upstox, Angel One SmartAPI, Dhan, Fyers) | Same idea | Varies. Several advertise free market-data APIs for account holders (unverified). | API key + OAuth/TOTP | NSE/BSE/NFO | High | Account-holder use only | Alternative primary; plug in as a `MarketDataProvider` |
| **Yahoo Finance via `yfinance`** | 1m/5m intraday bars, daily history, index levels | No official API. It is an unofficial library. 1m bars cover only about the last 7 days (30 days in total), 5m bars about 60 days. Throttled without warning. | None | `.NS` / `.BO` tickers and indices such as `^NSEI` | **Medium-low.** Often blocked or rate-limited, and it was blocked from this build sandbox. | Yahoo's terms restrict automated and commercial use. Personal research only. | **Default free provider for Phase 1 and backtest downloads** |
| Stooq | Daily history (CSV) | Free, no key. Limits undocumented. | None | Limited for India | Medium | Personal use | Daily-history fallback |
| Alpha Vantage | Daily / intraday | **25 requests/day** (verified) | API key | BSE via `.BSE` suffix for daily. Intraday coverage for India is patchy. | Medium | Free tier is for personal use | Emergency fallback only; 25/day cannot scan a universe |
| Twelve Data (Basic) | Quotes / time series | **8 credits/min, 800/day** (verified). The Basic plan covers US equities, forex and crypto; India is not listed. "Internal non-display usage" only (verified). | API key | Not on the free plan | High | Non-display only | Not useful for India on the free plan |
| Finnhub (free) | Quotes, news, US fundamentals | Commonly reported as 60 calls/min (unverified, because the pricing page did not render). International exchange data is mostly paid. | API key | Minimal on free | High | Personal | US extension later; company news |
| Polygon / Massive | US data | Free tier is US-only, with delayed or EOD data | API key | None | High | Personal | US extension only |
| Kaggle NSE datasets | Historical backtesting | Free download | Account | Varies by dataset | Static | Dataset licence varies | Offline backtests (`CSVProvider`) |
| **NSE / BSE websites** | Quotes, option chain, bhavcopy | Undocumented | Cookies | Full | Medium (anti-bot) | **NSE terms of use explicitly prohibit "any systematic or automated data collection activities (including scraping, data mining, data extraction and data harvesting)"** (verified). | **Not used for scraping.** Only officially published files and RSS (see §3). |
| Trendlyne (connected in your Claude workspace) | Snapshot fundamentals, price/volume, deals, corporate events | Governed by your Trendlyne subscription | Your account | India | High | Your subscription terms | Optional research source through Claude. It is not wired into the Python app. |

**Recommendation.** Phase 1 ships with `YahooProvider` for free use and `CSVProvider` / `SyntheticProvider` for testing. Before you trust live alerts, add a broker provider such as Kite Connect at ₹500/month. It is the only route here that is licensed, low-latency and reliable for scanning 500 stocks every minute.

## 2. News

| Source | Purpose | Free limit | Auth | Notes | Role |
|---|---|---|---|---|---|
| **GDELT DOC 2.0 API** | Global news search with timestamps | Free, no key. Updates every 15 minutes. **About 1 request per 5 s** (it answers 429 or a plain-text warning if exceeded). It returned 429 to a test request during the build. | None | Good recall. Timestamps are **first-seen crawl times**, not publish times, so they are tagged `first_seen`. | On-demand search (Phase 2) |
| **Google News RSS** (`news.google.com/rss/search?q=`) | Query-based headlines | Free and undocumented. Throttle politely. | None | No official API terms. Links go through a redirect. **Probe on 07-Oct-2026: robots.txt disallows `/rss/search`, so it is OFF by default** (`news.google_news_enabled: false`). It is not used. | On-demand search when an alert fires (Phase 2) |
| Publisher RSS: Economic Times, Business Standard, Mint, BusinessLine (working, probe 07-Oct-2026). Moneycontrol is stale (about 2.5 years old), Financial Express is empty, and CNBC-TV18's robots.txt disallows access, so all three are disabled. | Indian market headlines | Free RSS | None | Store headline, URL, time and snippet only. Do not store full text (copyright). | Continuous ingestion (Phase 2) |
| NewsAPI.org (Developer) | Search | **100 requests/day, 24-hour article delay, search up to one month back, not allowed in production (even internal)** (verified) | API key | The 24-hour delay makes it useless for real-time catalysts | Backtests / dev only |
| Bing News Search | Search | Microsoft retired the Bing Search APIs in 2025 (unverified) | – | – | Not planned |
| Reuters / Bloomberg | Premium news | Paywalled or licensed | – | Use only headlines that appear in public RSS or GDELT | Indirect only |
| Yahoo Finance news (`yfinance.Ticker.news`) | Ticker-tagged news | Unofficial | None | Sparse for India | Secondary |

## 3. Filings / regulatory

| Source | Purpose | Access | Notes | Role |
|---|---|---|---|---|
| **NSE RSS feeds** (nseindia.com/static/rss-feed; e.g. `nsearchives.nseindia.com/content/RSS/Online_announcements.xml`, `Corporate_action.xml`) | Corporate announcements, corporate actions, board meetings, results | Officially published RSS. TTL 5 min. `pubDate` is IST with no zone, e.g. `07-Oct-2026 07:52:27`. The symbol is in the attachment file name. | These are exchange-published feeds meant for subscription, which makes them the most defensible free route. Polled every 3 minutes. | **Primary filings source (Phase 3, built)** |
| **BSE RSS** (bseindia.com RSS page) | Announcements | Officially published RSS | The RSS page returned HTTP 403 when checked (07-Oct-2026). Deferred, because NSE covers every Nifty 500 company. | Later |
| NSE bulk & block deal files (`nsearchives.nseindia.com/content/equities/bulk.csv`, `block.csv`) | Deals | Published daily files. Format checked on 07-Oct-2026. | Fetched hourly | **Phase 3 (built)** |
| SEBI (sebi.gov.in) | Orders, circulars | Public pages / RSS | Low frequency | Phase 3 |
| Company IR pages | Press releases | Public pages | Respect robots.txt. Fetch one page per event, not by crawling. | Phase 3 (on demand) |
| SEC EDGAR | US filings | Free, 10 req/s, User-Agent required | US extension | Later |

## 4. Fundamentals

| Source | Free limit | Coverage | Role |
|---|---|---|---|
| Financial Modeling Prep (Basic) | **250 calls/day, US only, end-of-day, sample of about 87 symbols** (verified) | Not usable for India | US extension |
| Alpha Vantage | 25/day | Limited for India | Not used |
| Universe CSV (`config/universe/*.csv`) | – | Market cap, sector, industry, maintained by you | **Phase 1 source of market cap and sector** |
| NSE index constituent CSVs (niftyindices.com) | Public download | Official constituents | Refresh the universe monthly |

## 5. F&O data (Phase 12)
NSE F&O bhavcopy (daily archive: OI, futures price) is free and end-of-day. Intraday OI needs a broker feed; Kite Connect streams OI for derivatives.

## 6. Fallback chains (as configured)

```
Market data:  Broker (future) → Yahoo → CSV cache → log failure + mark stock "stale"
News:         Exchange RSS → GDELT → Google News RSS → publisher RSS
Filings:      NSE RSS → BSE RSS → company IR page (on demand)
```

## 7. Politeness rules applied in code
- A token-bucket rate limiter for each provider (`rate_limit_per_minute` in config).
- A circuit breaker: after N consecutive failures, a provider is skipped for a cooldown period.
- A User-Agent that identifies the tool; robots.txt is respected for any HTML fetch; RSS and APIs are preferred.
- Only metadata is stored (headline, URL, timestamp, source, short snippet). Full article text is not stored.
