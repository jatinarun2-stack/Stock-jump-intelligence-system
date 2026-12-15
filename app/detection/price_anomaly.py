"""Price metrics and historical-abnormality measures.

Every function takes an explicit `as_of`. Bars that had not closed by then
are dropped, so replay cannot see the future.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, asdict
from typing import Dict, Optional

import numpy as np
import pandas as pd

from app.config import StatisticsCfg
from app.data.market.base import INTERVAL_TO_TIMEDELTA, completed_bars
from app.utils.time import SessionCalendar

WINDOWS_MIN = (1, 5, 15, 30, 60)


@dataclass
class DailyStats:
    prev_close: float
    prev_date: pd.Timestamp
    mu_d: float               # mean daily log return
    sigma_d: float            # daily log-return σ
    atr: float                # Wilder ATR (price units)
    adv_shares: float
    adv_value_cr: float       # ₹ Cr
    log_vol_sigma: float      # σ of log daily volume
    n_days: int
    returns: pd.Series = field(repr=False, default=None)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("returns", None)
        d["prev_date"] = str(self.prev_date.date())
        return d


def daily_stats(daily: pd.DataFrame, cfg: StatisticsCfg) -> Optional[DailyStats]:
    """Statistics from completed daily sessions strictly BEFORE the scan day."""
    if daily is None or len(daily) < 3:
        return None
    d = daily.tail(cfg.lookback_days + 1)
    rets = np.log(d["close"]).diff().dropna()
    if cfg.robust_sigma:
        med = rets.median()
        sigma = 1.4826 * (rets - med).abs().median()
        mu = med
    else:
        sigma, mu = rets.std(ddof=1), rets.mean()
    sigma = float(max(sigma, 1e-4))

    prev_c = d["close"].shift(1)
    tr = pd.concat([d["high"] - d["low"], (d["high"] - prev_c).abs(), (d["low"] - prev_c).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / cfg.atr_period, adjust=False).mean().iloc[-1]   # Wilder smoothing

    v = daily["volume"].tail(cfg.adv_period)
    adv = float(v.mean())
    adv_value_cr = float((daily["close"].tail(cfg.adv_period) * v).mean() / 1e7)
    lv = np.log(daily["volume"].tail(cfg.lookback_days).replace(0, np.nan).dropna())
    log_vol_sigma = float(max(lv.std(ddof=1) if len(lv) > 2 else 0.35, 0.10))
    return DailyStats(prev_close=float(d["close"].iloc[-1]), prev_date=d.index[-1], mu_d=float(mu),
                      sigma_d=sigma, atr=float(atr), adv_shares=adv, adv_value_cr=adv_value_cr,
                      log_vol_sigma=log_vol_sigma, n_days=len(daily), returns=rets)


@dataclass
class PriceMetrics:
    as_of: pd.Timestamp
    last_bar_ts: pd.Timestamp
    price: float
    prev_close: float
    day_open: float
    day_high: float
    day_low: float
    ret_prev_close_pct: float
    log_ret_day: float
    intraday_ret_pct: float
    gap_pct: float
    vwap: float
    dist_vwap_pct: float
    dist_high_pct: float
    dist_low_pct: float
    window_returns_pct: Dict[int, Optional[float]]
    window_z: Dict[int, Optional[float]]
    day_z: float
    atr_move: float            # (P − prev_close) / ATR
    vol_adj_move: float        # log_ret / σ_d (no mean adjustment)
    anchor: str = "day"        # which measurement is most abnormal: "day" or "<w>m"
    move_pct: float = 0.0      # return over the anchor (the "abnormal move")
    move_direction: int = 1    # sign of the abnormal move (may differ from the day's sign)

    @property
    def direction(self) -> int:
        return self.move_direction

    def move_magnitude_pct(self) -> float:
        """Size of the move for the min-move gate: the anchor move, or the day
        move if it points the same way and is larger."""
        day_same_way = (self.ret_prev_close_pct * self.move_direction) > 0
        return max(abs(self.move_pct), abs(self.ret_prev_close_pct) if day_same_way else 0.0)

    def max_window_z(self) -> float:
        """Largest |z| over the 5/15/30/60-minute windows. The 1-minute window is shown but not scored:
        on real data single 1-minute bars are dominated by bid-ask bounce and print noise (seen live
        07-Oct-2026: 1-minute 'anchors' hid genuine day moves)."""
        vals = [abs(z) for w, z in self.window_z.items() if w >= 5 and z is not None and np.isfinite(z)]
        return max(vals) if vals else 0.0

    def to_dict(self) -> dict:
        d = asdict(self)
        d["as_of"] = self.as_of.isoformat()
        d["last_bar_ts"] = self.last_bar_ts.isoformat()
        return d


def _price_path(bars: pd.DataFrame, cal: SessionCalendar, interval: str) -> pd.Series:
    """Observable prices indexed by the time they became known:
    session-open → first open; each bar end → its close."""
    step = INTERVAL_TO_TIMEDELTA.get(interval, pd.Timedelta(minutes=1))
    s = pd.Series(bars["close"].values, index=bars.index + step)
    first = pd.Series([bars["open"].iloc[0]], index=[bars.index[0]])
    return pd.concat([first, s])


def window_log_returns(bars: pd.DataFrame, cal: SessionCalendar, interval: str,
                       prev_close: Optional[float]) -> Dict[int, Optional[float]]:
    """Log return over each look-back window, ending at the last completed bar.
    `bars` must already be today-only and completed. If a window reaches
    before the open, windows of 30 min or more measure from the previous close
    (so they include the gap); shorter ones measure from the opening price."""
    path = _price_path(bars, cal, interval)
    price = float(path.iloc[-1])
    step = INTERVAL_TO_TIMEDELTA.get(interval, pd.Timedelta(minutes=1))
    out: Dict[int, Optional[float]] = {}
    for w in WINDOWS_MIN:
        if pd.Timedelta(minutes=w) < step:        # e.g. 1m window on 5m bars
            out[w] = None
            continue
        ref_t = path.index[-1] - pd.Timedelta(minutes=w)
        if ref_t < path.index[0]:
            ref = prev_close if (w >= 30 and prev_close) else float(path.iloc[0])
        else:
            ref = float(path.asof(ref_t))
        out[w] = math.log(price / ref)
    return out


def window_sigma(sigma_d: float, window_min: int, minute_of_session: int, cfg: StatisticsCfg) -> float:
    """σ of a w-minute log return: sqrt-time scaling of daily σ, inflated near the open."""
    s = sigma_d * math.sqrt(window_min / cfg.session_minutes)
    if minute_of_session < cfg.opening_minutes + window_min:
        s *= cfg.opening_vol_multiplier
    return s


def compute_price_metrics(bars: pd.DataFrame, stats: DailyStats, as_of: pd.Timestamp,
                          cal: SessionCalendar, cfg: StatisticsCfg, interval: str = "1m",
                          window_anchor_discount: float = 0.8) -> Optional[PriceMetrics]:
    bars = completed_bars(bars, as_of, interval)
    if bars is None or bars.empty:
        return None
    bars = bars[bars.index >= cal.session_open(as_of.date())]
    if bars.empty:
        return None
    price = float(bars["close"].iloc[-1])
    day_open = float(bars["open"].iloc[0])
    hi, lo = float(bars["high"].max()), float(bars["low"].min())
    pc = stats.prev_close

    typical = (bars["high"] + bars["low"] + bars["close"]) / 3
    vol = bars["volume"]
    vwap = float((typical * vol).sum() / vol.sum()) if vol.sum() > 0 else float(typical.mean())

    mos = cal.minute_of_session(bars.index[-1])
    wlr = window_log_returns(bars, cal, interval, pc)
    wr: Dict[int, Optional[float]] = {}
    wz: Dict[int, Optional[float]] = {}
    for w, lr in wlr.items():
        wr[w] = None if lr is None else 100 * (math.exp(lr) - 1)
        wz[w] = None if lr is None else lr / window_sigma(stats.sigma_d, w, mos, cfg)

    log_ret = math.log(price / pc)
    day_z = (log_ret - stats.mu_d) / stats.sigma_d
    # anchor: the day move, unless a short window is clearly more abnormal
    # (e.g. a stock up 3 % that then crashes 5 % in five minutes)
    anchor, move_pct = "day", 100 * (price / pc - 1)
    valid = {w: z for w, z in wz.items() if z is not None and w >= 5}     # 1-minute bars too noisy to anchor
    if valid:
        w_best = max(valid, key=lambda w: abs(valid[w]))
        if window_anchor_discount * abs(valid[w_best]) > abs(day_z) and \
                (math.copysign(1, valid[w_best]) != math.copysign(1, log_ret) or abs(wr[w_best]) >= abs(move_pct)):
            anchor, move_pct = f"{w_best}m", wr[w_best]
    return PriceMetrics(
        as_of=as_of, last_bar_ts=bars.index[-1], price=price, prev_close=pc, day_open=day_open,
        day_high=hi, day_low=lo, ret_prev_close_pct=100 * (price / pc - 1), log_ret_day=log_ret,
        intraday_ret_pct=100 * (price / day_open - 1), gap_pct=100 * (day_open / pc - 1),
        vwap=vwap, dist_vwap_pct=100 * (price / vwap - 1), dist_high_pct=100 * (price / hi - 1),
        dist_low_pct=100 * (price / lo - 1), window_returns_pct=wr, window_z=wz,
        day_z=day_z,
        atr_move=(price - pc) / stats.atr if stats.atr > 0 else 0.0,
        vol_adj_move=log_ret / stats.sigma_d, anchor=anchor, move_pct=move_pct,
        move_direction=1 if move_pct >= 0 else -1)
