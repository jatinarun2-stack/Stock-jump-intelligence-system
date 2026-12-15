"""Volume anomaly with time-of-day normalisation.

The cumulative volume at 10:00 is compared with the typical cumulative
volume *at 10:00*, not with the full-day average.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, asdict
from typing import Dict, Optional, Sequence

import numpy as np
import pandas as pd

from app.data.market.base import INTERVAL_TO_TIMEDELTA, completed_bars
from app.utils.time import SessionCalendar


@dataclass
class VolumeProfile:
    mean_log_cum: np.ndarray      # E[log cumvol through minute m]
    std_log_cum: np.ndarray
    mean_minute_vol: np.ndarray   # expected volume in minute m
    n_days: int
    method: str                   # "empirical" | "default_u_shape"

    def expected_cum(self, m: int) -> float:
        return float(np.exp(self.mean_log_cum[m]))

    def expected_between(self, m0: int, m1: int) -> float:
        """Expected volume in minutes (m0, m1] (inclusive of m1)."""
        return float(self.mean_minute_vol[m0 + 1:m1 + 1].sum())


def u_shape_weights(n: int, edge: float = 4.0) -> np.ndarray:
    m = np.arange(n)
    w = 1.0 + edge * np.exp(-m / 20.0) + 0.6 * edge * np.exp(-(n - 1 - m) / 25.0)
    return w / w.sum()


def default_profile(adv_shares: float, log_vol_sigma: float, n: int) -> VolumeProfile:
    w = u_shape_weights(n)
    cum = np.cumsum(w)
    return VolumeProfile(mean_log_cum=np.log(adv_shares * cum), std_log_cum=np.full(n, log_vol_sigma),
                         mean_minute_vol=adv_shares * w, n_days=0, method="default_u_shape")


def _robust_minute_profile(M: np.ndarray, smooth_min: int = 15) -> np.ndarray:
    """Typical volume per minute of the session, robust to outlier days.

    It takes the MEDIAN across days, not the mean. One news day with 5×
    normal volume (e.g. monthly auto-sales day) would otherwise inflate the
    "normal" level and hide real surges for weeks. The result is then
    smoothed with a centred 15-minute rolling mean, because single-minute
    medians are noisy.
    """
    med = np.median(M, axis=0)
    sm = pd.Series(med).rolling(smooth_min, center=True, min_periods=1).mean().to_numpy()
    return np.maximum(sm, 1e-9)


def build_volume_profile(history: pd.DataFrame, cal: SessionCalendar, min_days: int = 5,
                         max_days: int = 20) -> Optional[VolumeProfile]:
    """Empirical per-minute profile from previous sessions' intraday bars.
    Works for any bar size: each bar's volume is placed at its last minute."""
    if history is None or history.empty:
        return None
    n = cal.session_minutes
    h = history.copy()
    local = h.index.tz_convert(cal.tz)
    h["d"] = local.date
    h["m"] = cal.minute_index(h.index)
    days = sorted(h["d"].unique())[-max_days:]
    if len(days) < min_days:
        return None
    step_min = 1
    if len(h) > 1:
        step_min = max(1, int(pd.Series(h.index).diff().dropna().dt.total_seconds().median() // 60))
    cum_rows, minute_rows = [], []
    for d in days:
        g = h[h["d"] == d]
        per_min = np.zeros(n)
        m = np.clip(g["m"].values + step_min - 1, 0, n - 1)
        np.add.at(per_min, m, g["volume"].values)
        if per_min.sum() <= 0:
            continue
        cum = np.cumsum(per_min)
        cum_rows.append(np.log(np.maximum(cum, 1.0)))
        # spread coarse-bar volume evenly for the per-minute expectation
        minute_rows.append(np.repeat(per_min.reshape(-1, step_min).sum(1) / step_min, step_min)[:n]
                           if n % step_min == 0 else per_min)
    if len(cum_rows) < min_days:
        return None
    C = np.vstack(cum_rows)
    return VolumeProfile(mean_log_cum=C.mean(0), std_log_cum=np.maximum(C.std(0, ddof=1), 0.05),
                         mean_minute_vol=_robust_minute_profile(np.vstack(minute_rows)), n_days=len(cum_rows),
                         method="empirical")


@dataclass
class VolumeMetrics:
    cum_volume: float
    expected_cum_volume: float
    volume_multiple: float        # cumulative / expected cumulative at this time of day
    volume_z: float
    recent_multiples: Dict[int, float]   # {window_min: volume in last w min / expected for that slice}
    recent_multiple: float        # max over recent windows (short windows react fastest)
    naive_multiple_vs_adv: float  # cum / full-day ADV (shown for contrast only)
    minute_of_session: int
    method: str

    def to_dict(self) -> dict:
        return asdict(self)


EARLY_MINUTES = 3     # minute index 3 = volume through 09:18


def compute_volume_metrics(bars: pd.DataFrame, profile: VolumeProfile, adv_shares: float,
                           as_of: pd.Timestamp, cal: SessionCalendar,
                           recent_windows_min: Sequence[int] = (5, 15),
                           interval: str = "1m") -> Optional[VolumeMetrics]:
    bars = completed_bars(bars, as_of, interval)
    if bars is None or bars.empty:
        return None
    bars = bars[bars.index >= cal.session_open(as_of.date())]
    if bars.empty:
        return None
    step = INTERVAL_TO_TIMEDELTA.get(interval, pd.Timedelta(minutes=1))
    step_min = max(1, int(step.total_seconds() // 60))
    last_end = bars.index[-1] + step
    m = cal.minute_of_session(last_end - pd.Timedelta(minutes=1))
    cum = float(bars["volume"].sum())
    # 16-Oct-2026: Yahoo's 09:15 bar usually has ~0 volume, so the history profile "expected" about one
    # share by 09:16 and the first scan showed 21,000x volume (CCL). The first minutes are compared with
    # the volume normally traded by 09:18 instead - conservative, and it ignores a missing first bar.
    me = max(m, EARLY_MINUTES) if profile.method == "empirical" else m
    exp_cum = profile.expected_cum(me)
    mult = cum / exp_cum if exp_cum > 0 else float("nan")
    z = (math.log(max(cum, 1.0)) - profile.mean_log_cum[me]) / profile.std_log_cum[me]

    recent: Dict[int, float] = {}
    ends = bars.index + step
    for w in recent_windows_min:
        w_eff = max(w, step_min)                       # a 5-min window on 5m bars = 1 bar
        vol_w = float(bars.loc[ends > last_end - pd.Timedelta(minutes=w_eff), "volume"].sum())
        exp_w = profile.expected_between(max(-1, m - w_eff), m)
        if me != m:
            exp_w = max(exp_w, exp_cum)
        # 16-Oct-2026 15:29: the source had ~0 volume for the last bars of past days, so the "normal"
        # volume of the closing minutes was ~0 and the 5-min multiple read 6e13x. Never expect less than
        # a quarter of an average minute of the day for each minute of the window.
        if profile.method == "empirical" and len(profile.mean_log_cum):
            avg_min = math.exp(profile.mean_log_cum[-1]) / len(profile.mean_log_cum)
            exp_w = max(exp_w, 0.25 * avg_min * min(w_eff, m + 1))
        recent[w] = vol_w / exp_w if exp_w > 0 else float("nan")
    finite = [v for v in recent.values() if math.isfinite(v)]
    return VolumeMetrics(cum_volume=cum, expected_cum_volume=exp_cum, volume_multiple=mult, volume_z=float(z),
                         recent_multiples=recent, recent_multiple=max(finite) if finite else float("nan"),
                         naive_multiple_vs_adv=cum / adv_shares if adv_shares > 0 else float("nan"),
                         minute_of_session=m, method=profile.method)
