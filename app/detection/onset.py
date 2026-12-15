"""Estimate WHEN an abnormal move began. Phase 4 compares this with news
timestamps, so it matters that the estimate is transparent."""
from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

from app.data.market.base import INTERVAL_TO_TIMEDELTA, completed_bars
from app.detection.volume_anomaly import VolumeProfile
from app.utils.time import SessionCalendar


def estimate_price_onset(bars: pd.DataFrame, prev_close: float, as_of: pd.Timestamp,
                         cal: SessionCalendar, interval: str = "1m", sigma_daily: float = 0.02,
                         min_window_min: int = 3, overnight_equiv_min: float = 112.5,
                         direction: Optional[int] = None) -> Optional[pd.Timestamp]:
    """Most-anomalous-window method.

    For every candidate reference point s (previous close, or any bar close
    today), compute z(s) = sign · ln(P_now / P_s) / (σ_min · √(now − s)).
    The reference that maximises z starts the most abnormal stretch ending
    now, and the onset is the bar after it. A jump is short and large, so it
    dominates slow drifts: a long window pays √time in the denominator.
    The previous close sits `overnight_equiv_min` minutes "before" the open
    (overnight variance ≈ 30 % of a day). If it wins, the move is a gap and
    the onset is 09:15.
    """
    bars = completed_bars(bars, as_of, interval)
    if bars is None or bars.empty:
        return None
    bars = bars[bars.index >= cal.session_open(as_of.date())]
    if bars.empty:
        return None
    closes = bars["close"].values
    p_now = closes[-1]
    sign = float(direction) if direction else (1.0 if p_now >= prev_close else -1.0)
    step = INTERVAL_TO_TIMEDELTA.get(interval, pd.Timedelta(minutes=1))
    step_min = step.total_seconds() / 60
    n = len(closes)
    # elapsed minutes from each reference point to "now" (end of last bar)
    t_end = n * step_min
    ref_prices = np.concatenate([[prev_close], closes[:-1]])
    ref_times = np.concatenate([[-overnight_equiv_min], np.arange(1, n) * step_min])
    dt = np.maximum(t_end - ref_times, min_window_min)
    sigma_min = sigma_daily / np.sqrt(cal.session_minutes)
    z = sign * np.log(p_now / ref_prices) / (sigma_min * np.sqrt(dt))
    best = int(np.argmax(z))
    return bars.index[0] if best == 0 else bars.index[best]


def estimate_volume_onset(bars: pd.DataFrame, profile: VolumeProfile, as_of: pd.Timestamp,
                          cal: SessionCalendar, multiple: float = 3.0, window: int = 5,
                          search_from: Optional[pd.Timestamp] = None,
                          interval: str = "1m") -> Optional[pd.Timestamp]:
    """First bar (from `search_from`) where rolling `window`-minute volume ≥ multiple × expected."""
    bars = completed_bars(bars, as_of, interval)
    if bars is None or bars.empty:
        return None
    bars = bars[bars.index >= cal.session_open(as_of.date())]
    m = cal.minute_index(bars.index)
    exp = profile.mean_minute_vol[m]
    step_min = max(1, int(INTERVAL_TO_TIMEDELTA.get(interval, pd.Timedelta(minutes=1)).total_seconds() // 60))
    w = max(1, window // step_min)
    ratio = (pd.Series(bars["volume"].values).rolling(w, min_periods=1).sum()
             / pd.Series(exp * step_min).rolling(w, min_periods=1).sum()).values
    mask = ratio >= multiple
    if search_from is not None:
        mask &= np.asarray(bars.index >= search_from)
    hits = np.nonzero(mask)[0]
    if not len(hits):
        return None
    # the rolling window crossed at hits[0]; report the first bar INSIDE that window
    # whose own volume was already ≥ multiple × expected (else the crossing bar)
    h = hits[0]
    per_bar = bars["volume"].values / np.maximum(exp * step_min, 1e-9)
    lo = max(0, h - w + 1)
    inside = np.nonzero(per_bar[lo:h + 1] >= multiple)[0]
    return bars.index[lo + int(inside[0])] if len(inside) else bars.index[h]
