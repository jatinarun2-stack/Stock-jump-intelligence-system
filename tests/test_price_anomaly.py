import math
from datetime import date

import numpy as np
import pandas as pd

from app.detection.price_anomaly import compute_price_metrics, daily_stats, window_sigma
from tests.conftest import make_daily, make_day_bars

DAY = date(2026, 9, 29)


def _stats(cfg):
    d = make_daily()
    st = daily_stats(d, cfg.statistics)
    st.prev_close = 100.0          # deterministic reference
    return st


def test_window_returns_and_gap(cfg, cal):
    st = _stats(cfg)
    closes = np.full(60, 102.0)
    closes[-5:] = [102.5, 103, 104, 105, 106]          # 5-min run-up into bar 59 (10:14)
    bars = make_day_bars(cal, DAY, closes, first_open=101.0)
    as_of = cal.session_open(DAY) + pd.Timedelta(minutes=60)
    pm = compute_price_metrics(bars, st, as_of, cal, cfg.statistics)
    assert math.isclose(pm.price, 106.0)
    assert math.isclose(pm.ret_prev_close_pct, 6.0, rel_tol=1e-9)
    assert math.isclose(pm.gap_pct, 1.0, rel_tol=1e-9)
    # 5-minute return: price known at 10:10 (close of bar 10:09) was 102
    assert math.isclose(pm.window_returns_pct[5], (106 / 102 - 1) * 100, rel_tol=1e-9)
    assert math.isclose(pm.window_returns_pct[1], (106 / 105 - 1) * 100, rel_tol=1e-9)
    assert pm.window_z[5] > pm.window_z[60] > 0


def test_day_zscore_formula(cfg, cal):
    st = _stats(cfg)
    bars = make_day_bars(cal, DAY, [100, 101, 103])
    pm = compute_price_metrics(bars, st, cal.session_open(DAY) + pd.Timedelta(minutes=3), cal, cfg.statistics)
    assert math.isclose(pm.day_z, (math.log(1.03) - st.mu_d) / st.sigma_d, rel_tol=1e-9)
    assert math.isclose(pm.atr_move, 3.0 / st.atr, rel_tol=1e-9)


def test_vwap(cfg, cal):
    st = _stats(cfg)
    bars = make_day_bars(cal, DAY, [100, 110], volumes=[3000, 1000])
    pm = compute_price_metrics(bars, st, cal.session_open(DAY) + pd.Timedelta(minutes=2), cal, cfg.statistics)
    tp = ((bars.high + bars.low + bars.close) / 3).values
    assert math.isclose(pm.vwap, (tp[0] * 3000 + tp[1] * 1000) / 4000)


def test_no_lookahead(cfg, cal):
    """Bars after as_of (including the still-forming bar) must not change anything."""
    st = _stats(cfg)
    base = np.linspace(100, 101, 120)
    a = make_day_bars(cal, DAY, base)
    b_closes = base.copy()
    b_closes[60:] = 150                                 # future spike
    b = make_day_bars(cal, DAY, b_closes)
    as_of = cal.session_open(DAY) + pd.Timedelta(minutes=60)   # bar 60 (10:15) not closed yet
    pa = compute_price_metrics(a, st, as_of, cal, cfg.statistics)
    pb = compute_price_metrics(b, st, as_of, cal, cfg.statistics)
    assert pa.price == pb.price and pa.day_high == pb.day_high and pa.vwap == pb.vwap


def test_opening_sigma_inflated(cfg):
    s_open = window_sigma(0.02, 5, 2, cfg.statistics)
    s_mid = window_sigma(0.02, 5, 200, cfg.statistics)
    assert math.isclose(s_open / s_mid, cfg.statistics.opening_vol_multiplier)


def test_robust_sigma_option(cfg):
    d = make_daily(sigma=0.01)
    d.iloc[-10, d.columns.get_loc("close")] *= 1.5     # one outlier day
    cfg.statistics.robust_sigma = False
    s1 = daily_stats(d, cfg.statistics).sigma_d
    cfg.statistics.robust_sigma = True
    s2 = daily_stats(d, cfg.statistics).sigma_d
    assert s2 < s1                                     # MAD is not blown up by the outlier
