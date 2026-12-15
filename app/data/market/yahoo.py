"""Yahoo Finance provider via the unofficial `yfinance` library.

Limits (see DATA_SOURCES.md): 1m bars only for roughly the last 7 days
(30 days in total), 5m for about 60 days, throttled without notice. Use it
for personal research only. Bars can arrive 1–2 minutes late.
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Dict, Iterable

import pandas as pd

from app.data.market.base import MarketDataProvider, ProviderError, completed_bars, empty_frame
from app.data.market.ratelimit import TokenBucket

log = logging.getLogger(__name__)
logging.getLogger("yfinance").setLevel(logging.CRITICAL)   # its own errors are re-raised/handled here

# Yahoo intraday limits: (max span per request, how far back data exists)
INTRADAY_LIMITS = {
    "1m": (pd.Timedelta(days=7), pd.Timedelta(days=29)),
    "2m": (pd.Timedelta(days=59), pd.Timedelta(days=59)),
    "5m": (pd.Timedelta(days=59), pd.Timedelta(days=59)),
    "15m": (pd.Timedelta(days=59), pd.Timedelta(days=59)),
    "30m": (pd.Timedelta(days=59), pd.Timedelta(days=59)),
    "60m": (pd.Timedelta(days=700), pd.Timedelta(days=729)),
}


def split_window(start: pd.Timestamp, end: pd.Timestamp, interval: str,
                 now: pd.Timestamp | None = None) -> list:
    """Clamp [start, end] to what Yahoo keeps and split it into request-sized chunks."""
    span, back = INTRADAY_LIMITS.get(interval, (pd.Timedelta(days=7), pd.Timedelta(days=29)))
    now = now if now is not None else pd.Timestamp.now(tz=start.tz)
    start = max(start, now - back)
    chunks, s = [], start
    while s < end:
        e = min(end, s + span)
        chunks.append((s, e))
        s = e
    return chunks

INDEX_SYMBOLS = {
    "NIFTY50": "^NSEI", "NIFTY_BANK": "^NSEBANK", "NIFTY_IT": "^CNXIT",
    "NIFTY_ENERGY": "^CNXENERGY", "NIFTY_AUTO": "^CNXAUTO", "NIFTY_PHARMA": "^CNXPHARMA",
    "NIFTY_FMCG": "^CNXFMCG", "NIFTY_METAL": "^CNXMETAL", "NIFTY_REALTY": "^CNXREALTY",
    "NIFTY_MEDIA": "^CNXMEDIA", "NIFTY_PSU_BANK": "^CNXPSUBANK", "NIFTY_INFRA": "^CNXINFRA",
    "NIFTY_MIDCAP_100": "NIFTY_MIDCAP_100.NS", "SENSEX": "^BSESN",
}


class YahooProvider(MarketDataProvider):
    name = "yahoo"

    def __init__(self, exchange: str = "NSE", tz: str = "Asia/Kolkata",
                 rate_limit_per_minute: int = 60, batch_size: int = 50, threads: int = 16):
        try:
            import yfinance  # noqa: F401
        except ImportError as exc:  # pragma: no cover
            raise ProviderError("yfinance not installed: pip install yfinance") from exc
        self.exchange, self.tz = exchange.upper(), tz
        self.bucket = TokenBucket(rate_limit_per_minute)
        self.batch_size = batch_size
        self.threads = max(1, int(threads))

    def symbol(self, ticker: str) -> str:
        if ticker in INDEX_SYMBOLS:
            return INDEX_SYMBOLS[ticker]
        if ticker.startswith("^") or "." in ticker:
            return ticker
        return f"{ticker}.{'BO' if self.exchange == 'BSE' else 'NS'}"

    # ------------------------------------------------------------------
    def _download(self, symbols, **kw) -> pd.DataFrame:
        import yfinance as yf
        self.bucket.acquire()
        try:
            return yf.download(symbols, progress=False, auto_adjust=False, threads=self.threads,
                               group_by="ticker", **kw)
        except Exception as exc:
            raise ProviderError(f"yahoo download failed: {exc!r}") from exc

    @staticmethod
    def _extract(raw: pd.DataFrame, symbol: str) -> pd.DataFrame:
        if raw is None or raw.empty:
            return empty_frame()
        df = raw
        if isinstance(raw.columns, pd.MultiIndex):
            lvl0 = raw.columns.get_level_values(0)
            if symbol in lvl0:
                df = raw[symbol]
            elif symbol in raw.columns.get_level_values(1):
                df = raw.xs(symbol, axis=1, level=1)
            else:
                return empty_frame()
        df = df.rename(columns=str.lower)
        if "close" not in df:
            return empty_frame()
        return df[["open", "high", "low", "close", "volume"]].dropna(subset=["close"])

    def _to_local(self, df: pd.DataFrame) -> pd.DataFrame:
        if df.empty:
            return df
        idx = df.index
        df.index = idx.tz_localize("UTC").tz_convert(self.tz) if idx.tz is None else idx.tz_convert(self.tz)
        return df

    # ------------------------------------------------------------------
    def get_intraday(self, ticker, start, end, interval="1m"):
        return self.get_intraday_batch([ticker], start, end, interval)[ticker]

    def get_intraday_batch(self, tickers: Iterable[str], start, end, interval="1m") -> Dict[str, pd.DataFrame]:
        tickers = list(tickers)
        parts: Dict[str, list] = {t: [] for t in tickers}
        windows = split_window(start, end, interval)
        for i in range(0, len(tickers), self.batch_size):
            chunk = tickers[i:i + self.batch_size]
            syms = [self.symbol(t) for t in chunk]
            for ws, we in windows:
                try:
                    raw = self._download(syms, start=ws.tz_convert("UTC").to_pydatetime(),
                                         end=(we + pd.Timedelta(minutes=1)).tz_convert("UTC").to_pydatetime(),
                                         interval=interval)
                except ProviderError as exc:
                    log.info("yahoo chunk %s–%s failed: %s", ws, we, exc)
                    continue
                for t, s in zip(chunk, syms):
                    df = self._to_local(self._extract(raw, s).copy())
                    if not df.empty:
                        parts[t].append(df)
        out: Dict[str, pd.DataFrame] = {}
        for t, frames in parts.items():
            if not frames:
                continue
            df = pd.concat(frames).sort_index()
            df = df[~df.index.duplicated(keep="last")]
            df = completed_bars(df[df.index >= start], end, interval)
            if not df.empty:
                out[t] = df
        if len(tickers) == 1 and not out:
            raise ProviderError(f"yahoo: no intraday data for {tickers[0]}")
        return out

    def get_daily_batch(self, tickers: Iterable[str], start: date, end: date) -> Dict[str, pd.DataFrame]:
        """One download per `batch_size` tickers (instead of one per ticker) - essential for Nifty 500."""
        tickers = list(tickers)
        out: Dict[str, pd.DataFrame] = {}
        for i in range(0, len(tickers), self.batch_size):
            chunk = tickers[i:i + self.batch_size]
            syms = [self.symbol(t) for t in chunk]
            try:
                raw = self._download(syms, start=start.isoformat(), end=(end + timedelta(days=1)).isoformat(),
                                     interval="1d")
            except ProviderError as exc:
                log.info("yahoo daily batch failed: %s", exc)
                continue
            for t, s in zip(chunk, syms):
                df = self._extract(raw, s).copy()
                if df.empty:
                    continue
                df.index = pd.DatetimeIndex(df.index).tz_localize(None).normalize()
                df = df[(df.index.date >= start) & (df.index.date <= end)]
                if not df.empty:
                    out[t] = df
        return out

    def get_daily(self, ticker, start: date, end: date):
        s = self.symbol(ticker)
        raw = self._download(s, start=start.isoformat(),
                             end=(end + timedelta(days=1)).isoformat(), interval="1d")
        df = self._extract(raw, s).copy()
        if df.empty:
            raise ProviderError(f"yahoo: no daily data for {ticker}")
        df.index = pd.DatetimeIndex(df.index).tz_localize(None).normalize()
        return df[(df.index.date >= start) & (df.index.date <= end)]
