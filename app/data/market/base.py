"""Market-data provider interface.

Conventions (all providers MUST follow them):
* Intraday frames: tz-aware DatetimeIndex (session timezone) labelled by bar
  START time; float columns open, high, low, close, volume; sorted, unique.
* Daily frames: tz-naive, normalised DatetimeIndex (one row per session);
  same columns; prices split-adjusted where the source allows.
* `end` is exclusive-of-incomplete-bars: callers ask for bars that had
  CLOSED by `end`. `completed_bars()` enforces this, which is what prevents
  look-ahead in replay/backtests.
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, asdict
from datetime import date
from typing import Dict, Iterable, Optional

import pandas as pd

log = logging.getLogger(__name__)

OHLCV = ["open", "high", "low", "close", "volume"]

INTERVAL_TO_TIMEDELTA = {
    "1m": pd.Timedelta(minutes=1), "2m": pd.Timedelta(minutes=2),
    "5m": pd.Timedelta(minutes=5), "15m": pd.Timedelta(minutes=15),
    "30m": pd.Timedelta(minutes=30), "60m": pd.Timedelta(minutes=60),
}


class ProviderError(Exception):
    """Recoverable provider failure (network, throttling, empty data)."""


class DataQualityError(ProviderError):
    """Provider returned data that failed validation."""


@dataclass
class Quote:
    ticker: str
    ts: pd.Timestamp
    price: float
    prev_close: Optional[float]
    day_open: Optional[float]
    day_high: Optional[float]
    day_low: Optional[float]
    volume: Optional[float]
    source: str

    def to_dict(self) -> dict:
        d = asdict(self)
        d["ts"] = self.ts.isoformat()
        return d


def empty_frame(tz: Optional[str] = None) -> pd.DataFrame:
    idx = pd.DatetimeIndex([], tz=tz)
    return pd.DataFrame({c: pd.Series(dtype=float) for c in OHLCV}, index=idx)


def validate_ohlcv(df: pd.DataFrame, name: str = "", allow_empty: bool = False) -> pd.DataFrame:
    """Normalise and sanity-check an OHLCV frame. Raises DataQualityError."""
    if df is None or len(df) == 0:
        if allow_empty:
            return empty_frame()
        raise DataQualityError(f"{name}: empty frame")
    missing = [c for c in OHLCV if c not in df.columns]
    if missing:
        raise DataQualityError(f"{name}: missing columns {missing}")
    out = df[OHLCV].astype(float)
    out = out[~out.index.duplicated(keep="last")].sort_index()
    out = out.dropna(subset=["close"])
    out["volume"] = out["volume"].fillna(0.0).clip(lower=0)
    for c in ("open", "high", "low"):
        out[c] = out[c].fillna(out["close"])
    if (out["close"] <= 0).any():
        raise DataQualityError(f"{name}: non-positive prices")
    # repair minor high/low inconsistencies from vendors
    out["high"] = out[["open", "high", "low", "close"]].max(axis=1)
    out["low"] = out[["open", "high", "low", "close"]].min(axis=1)
    if len(out) == 0 and not allow_empty:
        raise DataQualityError(f"{name}: no valid rows")
    return out


def completed_bars(df: pd.DataFrame, as_of: pd.Timestamp, interval: str = "1m") -> pd.DataFrame:
    """Return only bars whose close time (start + interval) <= as_of."""
    if df is None or df.empty:
        return df
    step = INTERVAL_TO_TIMEDELTA.get(interval, pd.Timedelta(minutes=1))
    return df[df.index + step <= as_of]


class MarketDataProvider(ABC):
    name: str = "base"

    @abstractmethod
    def get_intraday(self, ticker: str, start: pd.Timestamp, end: pd.Timestamp,
                     interval: str = "1m") -> pd.DataFrame:
        """Completed intraday bars with start <= bar_start and bar_close <= end."""

    @abstractmethod
    def get_daily(self, ticker: str, start: date, end: date) -> pd.DataFrame:
        """Daily bars for sessions in [start, end] inclusive."""

    def get_intraday_batch(self, tickers: Iterable[str], start: pd.Timestamp, end: pd.Timestamp,
                           interval: str = "1m") -> Dict[str, pd.DataFrame]:
        """Default: loop. Providers with native batch endpoints override this.
        Tickers that fail are omitted (the fallback layer retries them)."""
        out: Dict[str, pd.DataFrame] = {}
        for t in tickers:
            try:
                out[t] = self.get_intraday(t, start, end, interval)
            except ProviderError as exc:
                log.debug("%s intraday failed for %s: %s", self.name, t, exc)
        return out

    def get_daily_batch(self, tickers: Iterable[str], start: date, end: date) -> Dict[str, pd.DataFrame]:
        """Default: loop. Tickers that fail are omitted."""
        out: Dict[str, pd.DataFrame] = {}
        for t in tickers:
            try:
                out[t] = self.get_daily(t, start, end)
            except ProviderError as exc:
                log.debug("%s daily failed for %s: %s", self.name, t, exc)
        return out

    def get_quote(self, ticker: str, as_of: Optional[pd.Timestamp] = None) -> Quote:
        as_of = as_of or pd.Timestamp.now(tz="Asia/Kolkata")
        day_start = as_of.normalize()
        bars = self.get_intraday(ticker, day_start, as_of)
        if bars.empty:
            raise ProviderError(f"{self.name}: no bars for {ticker}")
        daily = self.get_daily(ticker, (day_start - pd.Timedelta(days=10)).date(),
                               (day_start - pd.Timedelta(days=1)).date())
        prev_close = float(daily["close"].iloc[-1]) if not daily.empty else None
        return Quote(ticker=ticker, ts=bars.index[-1], price=float(bars["close"].iloc[-1]),
                     prev_close=prev_close, day_open=float(bars["open"].iloc[0]),
                     day_high=float(bars["high"].max()), day_low=float(bars["low"].min()),
                     volume=float(bars["volume"].sum()), source=self.name)
