from datetime import date

import numpy as np
import pandas as pd

from app.detection.onset import estimate_price_onset, estimate_volume_onset
from app.detection.volume_anomaly import default_profile
from tests.conftest import make_day_bars

DAY = date(2026, 9, 29)


def _path(jump_at, n=120, jump=0.07, drift=0.0, seed=0, sigma_min=0.0008):
    rng = np.random.default_rng(seed)
    r = rng.normal(drift, sigma_min, n)
    r[jump_at:jump_at + 5] += jump / 5
    return 100 * np.exp(np.cumsum(r))


def test_onset_of_midday_jump(cal):
    closes = _path(80, drift=0.0003)             # slow up-drift, then jump at bar 80 (10:35)
    bars = make_day_bars(cal, DAY, closes, first_open=100)
    for lag in (3, 10, 40):                      # detected shortly or long after
        as_of = cal.session_open(DAY) + pd.Timedelta(minutes=min(80 + lag, 120))
        on = estimate_price_onset(bars, 100.0, as_of, cal, sigma_daily=0.015)
        assert abs((on - cal.session_open(DAY)).total_seconds() / 60 - 80) <= 2


def test_gap_onset_is_open(cal):
    closes = _path(200, n=60, jump=0.0) * 1.06   # opened +6 % and held
    bars = make_day_bars(cal, DAY, closes, first_open=closes[0])
    on = estimate_price_onset(bars, 100.0, cal.session_open(DAY) + pd.Timedelta(minutes=60), cal, sigma_daily=0.015)
    assert on == cal.session_open(DAY)


def test_down_move_onset(cal):
    closes = _path(50, jump=-0.06)
    bars = make_day_bars(cal, DAY, closes, first_open=100)
    on = estimate_price_onset(bars, 100.0, cal.session_open(DAY) + pd.Timedelta(minutes=70), cal, sigma_daily=0.015)
    assert abs((on - cal.session_open(DAY)).total_seconds() / 60 - 50) <= 2


def test_volume_onset(cal):
    prof = default_profile(1e6, 0.3, cal.session_minutes)
    exp = prof.mean_minute_vol[:120]
    vol = exp.copy()
    vol[90:] *= 6
    bars = make_day_bars(cal, DAY, np.full(120, 100.0), volumes=vol)
    on = estimate_volume_onset(bars, prof, cal.session_open(DAY) + pd.Timedelta(minutes=120), cal, 3.0)
    assert on == cal.session_open(DAY) + pd.Timedelta(minutes=90)
