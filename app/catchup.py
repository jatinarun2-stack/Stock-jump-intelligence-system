"""Catch-up after a gap (laptop asleep, network down, late start, crash + restart).

The day's 1-minute bars are downloaded ONCE. The missed minutes are then
replayed through the normal scanner, each one seeing only the bars that had
closed by that minute (no look-ahead). An alert that would have fired at
10:37 is therefore recorded with 10:37 as its detection time and the correct
onset, and is marked as a catch-up alert.
"""
from __future__ import annotations

import logging
from typing import Dict, List, Optional

import pandas as pd

from app.data.market.base import MarketDataProvider, ProviderError, completed_bars

log = logging.getLogger(__name__)


class SnapshotProvider(MarketDataProvider):
    """Serves intraday bars from an in-memory snapshot; daily data comes from the real provider."""
    name = "snapshot"

    def __init__(self, base: MarketDataProvider, intraday: Dict[str, pd.DataFrame]):
        self.base, self.intraday = base, intraday
        self.last_source = getattr(base, "last_source", {})

    def get_intraday(self, ticker, start, end, interval="1m"):
        df = self.intraday.get(ticker)
        if df is None or df.empty:
            raise ProviderError(f"snapshot: no bars for {ticker}")
        out = completed_bars(df[df.index >= start], end, interval)
        if out.empty:
            raise ProviderError(f"snapshot: no bars for {ticker} before {end}")
        return out

    def get_daily(self, ticker, start, end):
        return self.base.get_daily(ticker, start, end)

    def get_daily_batch(self, tickers, start, end):
        return self.base.get_daily_batch(tickers, start, end)


def catch_up(scanner, start: pd.Timestamp, end: pd.Timestamp, step_min: Optional[int] = None,
             printer=print) -> List:
    """Replay minutes start..end (inclusive, IST) through `scanner`. Returns the ScanResults."""
    cal = scanner.cal
    start, end = cal.localize(start).floor("min"), cal.localize(end).floor("min")
    day = start.date()
    open_ts, close_ts = cal.session_open(day), cal.session_close(day)
    start = max(start, open_ts + pd.Timedelta(minutes=1))
    end = min(end, close_ts)
    if end < start:
        return []
    if scanner.day != day:
        scanner.prepare_day(day)
    n_min = int((end - start).total_seconds() // 60) + 1
    step = step_min or (1 if n_min <= 60 else 2)
    tickers = [t for t, c in scanner.ctx.items() if c.eligible] + [scanner.bench] + list(scanner.sector_indices)
    printer(f"   catch-up: replaying {start:%H:%M}-{end:%H:%M} ({n_min} min, every {step} min) "
            f"from one download of today's bars...")
    bars = scanner.provider.get_intraday_batch(tickers, open_ts, end + pd.Timedelta(minutes=1), scanner.interval)
    if not bars:
        printer("   catch-up: no intraday data available - skipped")
        return []
    orig_provider, orig_mode = scanner.provider, scanner.mode
    scanner.provider, scanner.mode = SnapshotProvider(orig_provider, bars), "catchup"
    results, n_alerts = [], 0
    try:
        ts = start
        while ts <= end:
            r = scanner.scan(ts)
            results.append(r)
            n_alerts += len(r.notifications)
            ts += pd.Timedelta(minutes=step)
    finally:
        scanner.provider, scanner.mode = orig_provider, orig_mode
    printer(f"   catch-up done: {len(results)} scans, {n_alerts} alert(s) found in the gap")
    return results


def last_scan_time(repo, day, tz: str) -> Optional[pd.Timestamp]:
    """Latest live/catch-up scan recorded today (to resume after a restart)."""
    if repo is None:
        return None
    from sqlalchemy import select, func
    from app.database import schema as s
    lo = pd.Timestamp(day).tz_localize(tz).to_pydatetime()
    hi = (pd.Timestamp(day) + pd.Timedelta(days=1)).tz_localize(tz).to_pydatetime()
    with repo.engine.connect() as conn:
        v = conn.execute(select(func.max(s.scan_runs.c.as_of)).where(
            (s.scan_runs.c.as_of >= lo) & (s.scan_runs.c.as_of < hi)
            & (s.scan_runs.c.mode.in_(["live", "catchup"]))
            & (s.scan_runs.c.n_scanned > 0))).scalar()          # empty scans (no data) do not count
    if v is None:
        return None
    ts = pd.Timestamp(v)
    return ts.tz_localize(tz) if ts.tzinfo is None else ts.tz_convert(tz)
