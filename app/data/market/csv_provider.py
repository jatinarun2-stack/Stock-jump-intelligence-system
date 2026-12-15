"""CSV provider - offline replay, backtests and a local cache fallback.

Layout:
    <dir>/intraday/<TICKER>.csv   timestamp,open,high,low,close,volume  (bar start, IST if naive)
    <dir>/daily/<TICKER>.csv      date,open,high,low,close,volume
Ticker file names replace characters outside [A-Za-z0-9_-] with '_' (M&M → M_M).
"""
from __future__ import annotations

import re
from datetime import date
from functools import lru_cache
from pathlib import Path

import pandas as pd

from app.data.market.base import (MarketDataProvider, ProviderError, completed_bars,
                                  validate_ohlcv)


def safe_name(ticker: str) -> str:
    return re.sub(r"[^A-Za-z0-9_\-]", "_", ticker)


class CSVProvider(MarketDataProvider):
    name = "csv"

    def __init__(self, directory: str | Path, tz: str = "Asia/Kolkata"):
        self.dir = Path(directory)
        self.tz = tz

    @lru_cache(maxsize=2048)
    def _load(self, kind: str, ticker: str) -> pd.DataFrame:
        path = self.dir / kind / f"{safe_name(ticker)}.csv"
        if not path.exists():
            raise ProviderError(f"csv: {path} not found")
        df = pd.read_csv(path)
        tcol = "timestamp" if kind == "intraday" else "date"
        if tcol not in df.columns:
            tcol = df.columns[0]
        idx = pd.to_datetime(df.pop(tcol), utc=False)
        idx = pd.DatetimeIndex(idx)
        if kind == "intraday":
            idx = idx.tz_localize(self.tz) if idx.tz is None else idx.tz_convert(self.tz)
        else:
            idx = (idx.tz_localize(None) if idx.tz is not None else idx).normalize()
        df.index = idx
        df.columns = [c.lower() for c in df.columns]
        return validate_ohlcv(df, f"csv:{ticker}")

    def get_intraday(self, ticker, start, end, interval="1m"):
        df = self._load("intraday", ticker)
        df = completed_bars(df[df.index >= start], end, interval)
        if df.empty:
            raise ProviderError(f"csv: no intraday bars for {ticker} in window")
        return df

    def get_daily(self, ticker, start: date, end: date):
        df = self._load("daily", ticker)
        df = df[(df.index >= pd.Timestamp(start)) & (df.index <= pd.Timestamp(end))]
        if df.empty:
            raise ProviderError(f"csv: no daily bars for {ticker} in window")
        return df


def write_csv(directory: str | Path, kind: str, ticker: str, df: pd.DataFrame) -> Path:
    path = Path(directory) / kind / f"{safe_name(ticker)}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    out = df.copy()
    out.index.name = "timestamp" if kind == "intraday" else "date"
    out.to_csv(path)
    return path
