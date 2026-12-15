"""Back-fill a missed day (or the missed part of a day) into the live database AFTER market hours.

The live scanner already replays missed minutes while the market is open (app/catchup.py). This module
does the same for a day that is over: the day's 1-minute bars (and the ~20 sessions before it, for the
volume profiles) are loaded ONCE - from data/history/minute (history_download) when it covers the day,
otherwise from Kite's historical API - and every missing minute is run through the normal Scanner,
seeing only the bars that had closed by that minute (no look-ahead). Rows are recorded like catch-up
scans (mode 'catchup'); minutes already in the database are never scanned twice.

Not possible after the fact: early warnings (they need live ticks) and news/filings that were never
stored (feeds are polled once at the start; web searches are not used for old moves).
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence

import pandas as pd

from app.data.market.base import MarketDataProvider, ProviderError, completed_bars

log = logging.getLogger(__name__)

FIRST_SCAN, LAST_SCAN = "09:16", "15:29"          # the minutes a full live day scans


class BackfillProvider(MarketDataProvider):
    """Intraday bars from an in-memory snapshot; daily bars from a list of sources (first that has them).
    Deliberately has no 'official_prev_close': Kite's quote API only knows TODAY's previous close."""
    name = "backfill"

    def __init__(self, intraday: Dict[str, pd.DataFrame], daily_sources: Sequence[MarketDataProvider]):
        self.intraday = intraday
        self.daily_sources = [s for s in daily_sources if s is not None]
        self.last_source: dict = {}

    def get_intraday(self, ticker, start, end, interval="1m"):
        df = self.intraday.get(ticker)
        if df is None or df.empty:
            raise ProviderError(f"backfill: no bars for {ticker}")
        out = completed_bars(df[df.index >= start], end, interval)
        if out.empty:
            raise ProviderError(f"backfill: no bars for {ticker} before {end}")
        return out

    def get_intraday_batch(self, tickers, start, end, interval="1m"):
        out = {}
        for t in tickers:
            try:
                out[t] = self.get_intraday(t, start, end, interval)
            except ProviderError:
                pass
        return out

    def get_daily(self, ticker, start, end):
        last = None
        for s in self.daily_sources:
            try:
                d = s.get_daily(ticker, start, end)
                if d is not None and not d.empty:
                    return d
            except Exception as exc:          # next source
                last = exc
        raise ProviderError(f"backfill: no daily bars for {ticker} ({last!r})")

    def get_daily_batch(self, tickers, start, end):
        out: Dict[str, pd.DataFrame] = {}
        for s in self.daily_sources:
            missing = [t for t in tickers if t not in out]
            if not missing:
                break
            try:
                got = s.get_daily_batch(missing, start, end) or {}
            except Exception as exc:
                log.info("daily source %s failed: %r", getattr(s, "name", s), exc)
                continue
            out.update({t: d for t, d in got.items() if d is not None and not d.empty})
        return out


def missing_minutes(day: date, done: Iterable[str], frm: Optional[str] = None, to: Optional[str] = None,
                    tz: str = "Asia/Kolkata") -> List[pd.Timestamp]:
    """Scan times (HH:MM, IST) of `day` between frm..to that are not in `done`."""
    frm, to = frm or FIRST_SCAN, to or LAST_SCAN
    done = set(done)
    rng = pd.date_range(pd.Timestamp(f"{day} {frm}"), pd.Timestamp(f"{day} {to}"), freq="1min")
    return [t.tz_localize(tz) for t in rng if t.strftime("%H:%M") not in done]


def history_window(cal, day: date, max_days: int):
    """First and last minute the scanner needs for `day`: profile sessions before it + the day itself."""
    prev = cal.previous_trading_day(day)
    hist_days = cal.trading_days(prev - timedelta(days=max_days * 2), prev)[-max_days:]
    start = cal.session_open(hist_days[0]) if hist_days else cal.session_open(day)
    return start, cal.session_close(day)


def load_local_minutes(folder: Path, ticker: str, start: pd.Timestamp, end: pd.Timestamp,
                       tz: str = "Asia/Kolkata") -> Optional[pd.DataFrame]:
    """data/history/minute/<T>.csv.gz from history_download - used only if it covers the whole window
    (it stops at the day it was downloaded)."""
    f = Path(folder) / f"{ticker}.csv.gz"
    if not f.exists():
        return None
    try:
        d = pd.read_csv(f)
        col = "ts" if "ts" in d.columns else d.columns[0]
        idx = pd.DatetimeIndex(pd.to_datetime(d.pop(col), utc=True)).tz_convert(tz)
        d.index = idx
        d = d[["open", "high", "low", "close", "volume"]].astype(float)
    except Exception:
        return None
    if d.empty or d.index[0] > start + pd.Timedelta(days=3) or d.index[-1] < end - pd.Timedelta(minutes=20):
        return None
    return d[(d.index >= start) & (d.index < end)]


def run(scanner, day: date, minutes: List[pd.Timestamp], printer: Callable[[str], None] = print,
        progress_every: int = 30):
    """Prepare `day` (restores alerts already raised that day) and scan the given minutes."""
    if not minutes:
        return []
    scanner.prepare_day(day)
    orig_mode = scanner.mode
    scanner.mode = "catchup"
    results = []
    try:
        for i, ts in enumerate(minutes):
            r = scanner.scan(ts)
            results.append(r)
            for n in r.notifications:
                p = n.get("payload", n) if isinstance(n, dict) else {}
                printer(f"   [{ts:%H:%M}] ALERT {p.get('ticker', '?')} {p.get('direction', '')} "
                        f"{p.get('return_pct', 0) or 0:+.1f}%  ({p.get('action', '')})")
            if progress_every and (i + 1) % progress_every == 0:
                printer(f"   ... {i + 1}/{len(minutes)} minutes done (now at {ts:%H:%M})")
    finally:
        scanner.mode = orig_mode
    return results
