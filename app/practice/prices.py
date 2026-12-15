"""1-minute bars and last prices for practice trading.

Order: Kite (historical API, exact, needs today's login) -> Yahoo (free, 1-2 min late; 1-minute bars
only for roughly the last week, older days fall back to 5-minute bars).
Finished days are cached as CSV in data/practice/bars/<date>/<TICKER>.csv so a replay never needs the
internet twice. Nothing here can place orders.
"""
from __future__ import annotations

import logging
import threading
import time as _time
from datetime import date, datetime, time
from pathlib import Path
from typing import Dict, Iterable, Optional, Tuple

import pandas as pd

from app.practice.feed import IST, PROJECT_ROOT

log = logging.getLogger(__name__)
OPEN_T, CLOSE_T = time(9, 15), time(15, 30)


def now_ist() -> pd.Timestamp:
    return pd.Timestamp.now(tz=IST)


def session_bounds(day: date) -> Tuple[pd.Timestamp, pd.Timestamp]:
    o = pd.Timestamp(datetime.combine(day, OPEN_T)).tz_localize(IST)
    c = pd.Timestamp(datetime.combine(day, CLOSE_T)).tz_localize(IST)
    return o, c


class PriceSource:
    def __init__(self, root: Path = PROJECT_ROOT, live_ttl: float = 20.0):
        self.cache_dir = Path(root) / "data" / "practice" / "bars"
        self.live_ttl = live_ttl
        self._kite = None
        self._kite_tried_at = 0.0
        self.kite_message = "Kite: abhi try nahi kiya"
        self._yahoo = None
        self._mem: Dict[Tuple[str, str], Tuple[float, pd.DataFrame, str]] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ providers
    def kite(self):
        """KiteProvider without the live stream (historical minute API). Retried every 5 min if absent."""
        if self._kite is not None or _time.time() - self._kite_tried_at < 300:
            return self._kite
        self._kite_tried_at = _time.time()
        try:
            from app.config import load_config
            from app.data.market.kite import build_kite
            # 1 request/s: the scanner shares the same Kite limit (3/s) - never starve it
            cfg = load_config(overrides={"market_data": {"kite": {"rate_per_second": 1.0}}})
            setup = build_kite(cfg, [], start_stream=False)
            self._kite = setup.provider
            self.kite_message = ("Kite: connected (exact prices)" if setup.provider is not None
                                 else setup.message.replace("kite:", "Kite:"))
        except Exception as exc:                     # kiteconnect missing etc.
            self._kite = None
            self.kite_message = f"Kite: unavailable ({exc!r}) - Yahoo use ho raha hai"
        return self._kite

    def yahoo(self):
        if self._yahoo is None:
            from app.data.market.yahoo import YahooProvider
            self._yahoo = YahooProvider(exchange="NSE", tz=IST, rate_limit_per_minute=60, batch_size=50, threads=4)
        return self._yahoo

    # ------------------------------------------------------------------ bars
    def _cache_file(self, ticker: str, day: date) -> Path:
        return self.cache_dir / day.isoformat() / f"{ticker}.csv"

    def _read_cache(self, f: Path) -> Optional[pd.DataFrame]:
        if not f.exists():
            return None
        try:
            df = pd.read_csv(f, index_col=0)
            df.index = pd.to_datetime(df.index, format="mixed").tz_convert(IST)
            return df[["open", "high", "low", "close", "volume"]].astype(float)
        except Exception:
            return None

    def day_bars(self, ticker: str, day: date) -> Tuple[pd.DataFrame, str]:
        """All completed bars of `day` so far, and the source name ('kite' / 'yahoo 1m' / 'yahoo 5m' / 'cache')."""
        today = now_ist().date()
        key = (ticker, day.isoformat())
        if day < today:
            f = self._cache_file(ticker, day)
            cached = self._read_cache(f)
            if cached is not None and not cached.empty:
                return cached, "cache"
        with self._lock:
            hit = self._mem.get(key)
        if hit and (day < today or _time.time() - hit[0] < self.live_ttl):
            return hit[1], hit[2]
        o, c = session_bounds(day)
        end = min(now_ist(), c) if day == today else c
        if end <= o:
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"]), "-"
        df, src = None, "-"
        k = self.kite()
        if k is not None:
            try:
                df, src = k.get_intraday(ticker, o, end, "1m"), "kite"
            except Exception as exc:
                log.info("kite bars %s %s: %s", ticker, day, exc)
        if df is None or df.empty:
            for interval in ("1m", "5m"):
                try:
                    got = self.yahoo().get_intraday_batch([ticker], o, end, interval).get(ticker)
                except Exception as exc:
                    log.info("yahoo bars %s %s %s: %s", ticker, day, interval, exc)
                    got = None
                if got is not None and not got.empty:
                    df, src = got, f"yahoo {interval}"
                    break
        if df is None:
            df = pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        if src.endswith("5m") and not df.empty:
            df = _expand_5m(df)
        with self._lock:
            self._mem[key] = (_time.time(), df, src)
        if day < today and not df.empty and src in ("kite", "yahoo 1m"):
            f = self._cache_file(ticker, day)
            f.parent.mkdir(parents=True, exist_ok=True)
            df.to_csv(f)
        return df, src

    def prefetch(self, tickers: Iterable[str], day: date) -> None:
        """Without Kite: one batched Yahoo download for many stocks of a finished day (fast report card)."""
        today = now_ist().date()
        if day >= today or self.kite() is not None:
            return
        need = [t for t in dict.fromkeys(tickers)
                if self._read_cache(self._cache_file(t, day)) is None and (t, day.isoformat()) not in self._mem]
        if not need:
            return
        o, c = session_bounds(day)
        for interval in ("1m", "5m"):
            try:
                got = self.yahoo().get_intraday_batch(need, o, c, interval)
            except Exception as exc:
                log.info("yahoo prefetch %s: %s", interval, exc)
                got = {}
            for t, df in got.items():
                if df is None or df.empty:
                    continue
                if interval == "5m":
                    df = _expand_5m(df)
                with self._lock:
                    self._mem[(t, day.isoformat())] = (_time.time(), df, f"yahoo {interval}")
                if interval == "1m":
                    f = self._cache_file(t, day)
                    f.parent.mkdir(parents=True, exist_ok=True)
                    df.to_csv(f)
            need = [t for t in need if t not in got]
            if not need:
                break

    def ltp(self, tickers: Iterable[str]) -> Dict[str, float]:
        """Last traded price (Kite quote API, one call for all). Empty dict if Kite is not available."""
        tickers = list(dict.fromkeys(tickers))
        k = self.kite()
        if k is None or not tickers:
            return {}
        try:
            sym = {t: k.instruments.quote_symbol(t) for t in tickers}
            sym = {t: s for t, s in sym.items() if s}
            q = k.kite.ltp(list(sym.values()))
            return {t: float(q[s]["last_price"]) for t, s in sym.items() if s in q}
        except Exception as exc:
            log.info("kite ltp failed: %s", exc)
            return {}


def _expand_5m(df: pd.DataFrame) -> pd.DataFrame:
    """Old days only have 5-minute bars on Yahoo. Treat each as 5 one-minute bars with the same
    high/low (conservative for stop/target checks) so the rest of the code can stay 1-minute."""
    rows = []
    for ts, r in df.iterrows():
        for i in range(5):
            rows.append((ts + pd.Timedelta(minutes=i), r["open"] if i == 0 else r["close"], r["high"], r["low"],
                         r["close"], r["volume"] / 5.0))
    out = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"]).set_index("ts")
    return out
