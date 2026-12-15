from datetime import date

import numpy as np
import pandas as pd

from app.detection.volume_anomaly import (build_volume_profile, compute_volume_metrics, default_profile,
                                          u_shape_weights)

DAY = date(2026, 9, 29)


def _history(cal, n_days=10, adv=375_000, seed=1):
    rng = np.random.default_rng(seed)
    w = u_shape_weights(cal.session_minutes)
    frames = []
    d = DAY
    days = []
    while len(days) < n_days:
        d = cal.previous_trading_day(d)
        days.append(d)
    for d in days:
        idx = pd.date_range(cal.session_open(d), periods=cal.session_minutes, freq="1min")
        v = adv * w * np.exp(rng.normal(0, 0.2, len(w)))
        frames.append(pd.DataFrame({"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": v}, index=idx))
    return pd.concat(frames).sort_index(), w


def _today(cal, w, adv, minutes, surge_from=None, surge=1.0):
    idx = pd.date_range(cal.session_open(DAY), periods=minutes, freq="1min")
    v = adv * w[:minutes].copy()
    if surge_from is not None:
        v[surge_from:] *= surge
    return pd.DataFrame({"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": v}, index=idx)


def test_time_of_day_normalisation(cal):
    adv = 375_000
    hist, w = _history(cal, adv=adv)
    prof = build_volume_profile(hist, cal, 5, 20)
    assert prof.method == "empirical" and prof.n_days == 10
    today = _today(cal, w, adv, 30)                          # normal 09:15–09:45
    vm = compute_volume_metrics(today, prof, adv, cal.session_open(DAY) + pd.Timedelta(minutes=30), cal)
    assert 0.8 < vm.volume_multiple < 1.25                   # normal for 09:45
    assert vm.naive_multiple_vs_adv < 0.35                   # naive full-day compare would say "quiet"
    assert abs(vm.volume_z) < 2


def test_surge_detected_by_recent_multiple(cal):
    adv = 375_000
    hist, w = _history(cal, adv=adv)
    prof = build_volume_profile(hist, cal, 5, 20)
    today = _today(cal, w, adv, 180, surge_from=165, surge=5.0)   # 5× from 12:00
    vm = compute_volume_metrics(today, prof, adv, cal.session_open(DAY) + pd.Timedelta(minutes=180), cal)
    assert vm.recent_multiples[5] > 4.0 and vm.recent_multiples[15] > 4.0
    # 3 minutes into a surge the 5-min window reacts far faster than the 15-min one
    early = compute_volume_metrics(today.iloc[:168], prof, adv, cal.session_open(DAY) + pd.Timedelta(minutes=168), cal)
    assert early.recent_multiples[5] > 2.5 > early.recent_multiples[15]
    assert vm.volume_multiple < 1.6                          # cumulative lags - why effective multiple exists


def test_default_profile_when_history_short(cal):
    hist, _ = _history(cal, n_days=2)
    assert build_volume_profile(hist, cal, 5, 20) is None
    prof = default_profile(1e6, 0.3, cal.session_minutes)
    assert prof.method == "default_u_shape"
    assert abs(prof.expected_cum(cal.session_minutes - 1) - 1e6) / 1e6 < 1e-9


def test_five_minute_bars_supported(cal):
    adv = 375_000
    hist, w = _history(cal, adv=adv)
    h5 = hist.resample("5min").agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna()
    prof = build_volume_profile(h5, cal, 5, 20)
    today = _today(cal, w, adv, 60).resample("5min").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    vm = compute_volume_metrics(today, prof, adv, cal.session_open(DAY) + pd.Timedelta(minutes=60), cal,
                                interval="5m")
    assert 0.8 < vm.volume_multiple < 1.25


def test_closing_minutes_with_missing_history_volume_are_not_absurd():
    """16-Oct-2026 15:29: recent 5-min volume showed 6e13x because past days had ~0 volume at the close."""
    import numpy as np
    import pandas as pd
    from app.config import load_config
    from app.detection.volume_anomaly import VolumeProfile, compute_volume_metrics
    from app.utils.time import SessionCalendar
    cal = SessionCalendar(load_config().session)
    n = cal.session_minutes
    per = np.full(n, 1000.0)
    per[-10:] = 0.0
    prof = VolumeProfile(mean_log_cum=np.log(np.maximum(np.cumsum(per), 1.0)), std_log_cum=np.full(n, 0.5),
                         mean_minute_vol=np.maximum(per, 1e-9), n_days=20, method="empirical")
    idx = pd.date_range(pd.Timestamp("2026-10-16 09:15", tz="Asia/Kolkata"), periods=n, freq="1min")
    bars = pd.DataFrame({"open": 10.0, "high": 10.0, "low": 10.0, "close": 10.0, "volume": 1000.0}, index=idx)
    vm = compute_volume_metrics(bars, prof, 400000, pd.Timestamp("2026-10-16 15:30:05", tz="Asia/Kolkata"), cal)
    assert vm.recent_multiple < 10
