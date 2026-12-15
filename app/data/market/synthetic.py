"""Synthetic market with known ground truth, for testing and replay.

It is a factor model: stock return = β·market + sector + idiosyncratic. It
has U-shaped intraday volatility and volume, overnight gaps, and lognormal
volume noise. `InjectedEvent`s add known jumps (company, sector or market)
with elevated volume, so detection rate, delay and false positives can be
measured against the truth.

THIS IS NOT MARKET DATA. It exists to test the detection logic before any
real data is involved.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from app.data.market.base import MarketDataProvider, ProviderError, completed_bars
from app.utils.time import SessionCalendar


@dataclass
class InjectedEvent:
    kind: str                 # "company" | "sector" | "market"
    day: date
    time: str                 # "HH:MM" onset (IST)
    magnitude: float          # total log-return, e.g. 0.07
    target: str = ""          # ticker for company, sector name for sector
    duration_min: int = 6     # minutes over which the move unfolds
    volume_multiple: float = 5.0
    volume_decay_min: float = 45.0


@dataclass
class StockSpec:
    ticker: str
    sector: str
    price: float
    sigma_daily: float        # idiosyncratic daily σ
    beta: float
    adv_shares: float


def u_shape(n: int, edge: float, a: float = 1.0) -> np.ndarray:
    """U-shaped weights over n minutes, normalised to sum 1."""
    m = np.arange(n)
    w = a + edge * np.exp(-m / 20.0) + 0.6 * edge * np.exp(-(n - 1 - m) / 25.0)
    return w / w.sum()


class SyntheticMarket:
    def __init__(self, universe: pd.DataFrame, calendar: SessionCalendar, start: date, end: date,
                 intraday_days: int = 25, seed: int = 7, market_sigma: float = 0.009,
                 sector_sigma: float = 0.007, events: Optional[List[InjectedEvent]] = None,
                 overrides: Optional[Dict[str, dict]] = None, benchmark: str = "NIFTY50",
                 noise_df: Optional[float] = None):
        """noise_df: if set, minute/daily shocks are Student-t with that many degrees of
        freedom (unit variance), giving fat tails like real markets (df≈3-5)."""
        self.cal = calendar
        self.rng = np.random.default_rng(seed)
        self.noise_df = noise_df
        self.days = calendar.trading_days(start, end)
        self.intraday_days = set(self.days[-intraday_days:])
        self.events = events or []
        self.benchmark = benchmark
        self.n = calendar.session_minutes
        self.var_w = u_shape(self.n, edge=3.0)          # intraday variance weights
        self.vol_w = u_shape(self.n, edge=4.0)          # intraday volume weights
        self.minute_ts = {d: pd.date_range(calendar.session_open(d), periods=self.n, freq="1min")
                          for d in self.intraday_days}
        overrides = overrides or {}

        self.specs: Dict[str, StockSpec] = {}
        for _, row in universe.iterrows():
            t = row["ticker"]
            spec = StockSpec(ticker=t, sector=row["sector"],
                             price=float(self.rng.uniform(150, 3000)),
                             sigma_daily=float(self.rng.uniform(0.010, 0.020)),
                             beta=float(self.rng.uniform(0.7, 1.3)), adv_shares=0.0)
            spec.adv_shares = float(self.rng.uniform(80, 600)) * 1e7 / spec.price  # ₹80–600 Cr/day
            for k, v in overrides.get(t, {}).items():
                setattr(spec, k, v)
            self.specs[t] = spec
        self.sectors = sorted({s.sector for s in self.specs.values()})
        self.sector_index = {s: f"SECTOR_{s}" for s in self.sectors}
        if "sector_index" in universe.columns:
            for _, row in universe.iterrows():
                self.sector_index[row["sector"]] = row["sector_index"]
        self.market_sigma, self.sector_sigma = market_sigma, sector_sigma
        self._daily: Dict[str, pd.DataFrame] = {}
        self._intraday: Dict[str, pd.DataFrame] = {}
        self._generate()

    # ------------------------------------------------------------------
    def _noise(self, sigma, size=None):
        if not self.noise_df:
            return self.rng.normal(0, sigma, size)
        df = self.noise_df
        return sigma * self.rng.standard_t(df, size) * np.sqrt((df - 2) / df)

    def _event_paths(self, d: date):
        """Return per-minute log-return increments and volume multipliers for events on day d."""
        add_ret: Dict[str, np.ndarray] = {}
        vol_mult: Dict[str, np.ndarray] = {}
        m = np.arange(self.n)
        for ev in self.events:
            if ev.day != d:
                continue
            t0 = self.cal.minute_of_session(self.cal.session_open(d).replace(
                hour=int(ev.time[:2]), minute=int(ev.time[3:])))
            inc = np.zeros(self.n)
            dur = max(1, ev.duration_min)
            inc[t0:t0 + dur] = ev.magnitude / min(dur, self.n - t0)
            vm = np.where(m >= t0, 1 + (ev.volume_multiple - 1) * np.exp(-(m - t0) / ev.volume_decay_min), 1.0)
            if ev.kind == "company":
                ret_keys, vol_keys = [ev.target], [ev.target]
            elif ev.kind == "sector":
                ret_keys = [f"__sector__{ev.target}"]
                vol_keys = [t for t, s in self.specs.items() if s.sector == ev.target]
            elif ev.kind == "market":
                ret_keys, vol_keys = ["__market__"], list(self.specs)
            else:
                raise ValueError(ev.kind)
            for k in ret_keys:
                add_ret[k] = add_ret.get(k, 0) + inc
            for k in vol_keys:
                vol_mult[k] = vol_mult.get(k, 1) * vm
        return add_ret, vol_mult

    def _generate(self) -> None:
        rng, n = self.rng, self.n
        price = {t: s.price for t, s in self.specs.items()}
        idx_level = {self.benchmark: 20000.0, **{self.sector_index[s]: 10000.0 for s in self.sectors}}
        daily_rows: Dict[str, list] = {k: [] for k in list(self.specs) + list(idx_level)}
        intra: Dict[str, list] = {k: [] for k in daily_rows}
        sq = np.sqrt(self.var_w)

        for d in self.days:
            mkt_gap = rng.normal(0, 0.3 * self.market_sigma)
            sec_gap = {s: rng.normal(0, 0.3 * self.sector_sigma) for s in self.sectors}
            if d in self.intraday_days:
                add_ret, vol_mult = self._event_paths(d)
                mkt = self._noise(self.market_sigma, n) * sq + add_ret.get("__market__", 0)
                sec = {s: self._noise(self.sector_sigma, n) * sq + add_ret.get(f"__sector__{s}", 0)
                       for s in self.sectors}
                ts = self.minute_ts[d]
                # indices
                for key, gap, path in ([(self.benchmark, mkt_gap, mkt)] +
                                       [(self.sector_index[s], mkt_gap + sec_gap[s], mkt + sec[s])
                                        for s in self.sectors]):
                    self._emit(key, idx_level[key], gap, path, np.full(n, np.nan), ts, d, daily_rows, intra)
                    idx_level[key] = idx_level[key] * np.exp(gap + path.sum())
                for t, s in self.specs.items():
                    idio = self._noise(s.sigma_daily, n) * sq
                    # sector/market events flow through the factors; company events are added here
                    path = s.beta * mkt + sec[s.sector] + idio + add_ret.get(t, 0)
                    gap = s.beta * mkt_gap + sec_gap[s.sector] + rng.normal(0, 0.3 * s.sigma_daily)
                    day_vol = s.adv_shares * np.exp(rng.normal(-0.03, 0.25))
                    vol = day_vol * self.vol_w * np.exp(rng.normal(-0.06, 0.35, n)) * vol_mult.get(t, 1.0)
                    self._emit(t, price[t], gap, path, vol, ts, d, daily_rows, intra)
                    price[t] = price[t] * np.exp(gap + path.sum())
            else:
                m = float(self._noise(self.market_sigma))
                secr = {s: float(self._noise(self.sector_sigma)) for s in self.sectors}
                self._daily_bar(self.benchmark, idx_level, mkt_gap, m, np.nan, d, daily_rows)
                for s in self.sectors:
                    self._daily_bar(self.sector_index[s], idx_level, mkt_gap + sec_gap[s], m + secr[s], np.nan, d, daily_rows)
                for t, s in self.specs.items():
                    r = s.beta * m + secr[s.sector] + float(self._noise(s.sigma_daily))
                    gap = s.beta * mkt_gap + sec_gap[s.sector] + rng.normal(0, 0.3 * s.sigma_daily)
                    self._daily_bar(t, price, gap, r, s.adv_shares * np.exp(rng.normal(-0.03, 0.25)), d, daily_rows)

        for k, rows in daily_rows.items():
            df = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume"]).set_index("date")
            df.index = pd.DatetimeIndex(df.index)
            self._daily[k] = df
        for k, frames in intra.items():
            self._intraday[k] = pd.concat(frames) if frames else pd.DataFrame()

    def _daily_bar(self, key, level, gap, r, vol, d, rows):
        o = level[key] * np.exp(gap)
        c = level[key] * np.exp(gap + r)
        rng = self.rng
        h = max(o, c) * (1 + abs(rng.normal(0, 0.004)))
        low = min(o, c) * (1 - abs(rng.normal(0, 0.004)))
        rows[key].append((pd.Timestamp(d), o, h, low, c, vol))
        level[key] = c

    def _emit(self, key, start_level, gap, path, vol, ts, d, rows, intra):
        o0 = start_level * np.exp(gap)
        closes = o0 * np.exp(np.cumsum(path))
        opens = np.concatenate([[o0], closes[:-1]])
        noise = np.abs(self.rng.normal(0, 0.0004, len(closes)))
        highs = np.maximum(opens, closes) * (1 + noise)
        lows = np.minimum(opens, closes) * (1 - noise)
        df = pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes,
                           "volume": vol}, index=ts)
        intra[key].append(df)
        rows[key].append((pd.Timestamp(d), opens[0], highs.max(), lows.min(), closes[-1],
                          np.nansum(vol) if not np.all(np.isnan(vol)) else np.nan))

    # ------------------------------------------------------------------
    def event_onset(self, ev: InjectedEvent) -> pd.Timestamp:
        return self.cal.session_open(ev.day).replace(hour=int(ev.time[:2]), minute=int(ev.time[3:]))


class SyntheticProvider(MarketDataProvider):
    name = "synthetic"

    def __init__(self, market: SyntheticMarket):
        self.m = market

    def get_intraday(self, ticker, start, end, interval="1m"):
        df = self.m._intraday.get(ticker)
        if df is None or df.empty:
            raise ProviderError(f"synthetic: unknown ticker {ticker}")
        df = completed_bars(df[df.index >= start], end, interval)
        if df.empty:
            raise ProviderError(f"synthetic: no bars for {ticker} in window")
        return df

    def get_daily(self, ticker, start, end):
        df = self.m._daily.get(ticker)
        if df is None:
            raise ProviderError(f"synthetic: unknown ticker {ticker}")
        out = df[(df.index >= pd.Timestamp(start)) & (df.index <= pd.Timestamp(end))]
        if out.empty:
            raise ProviderError(f"synthetic: no daily bars for {ticker}")
        return out
