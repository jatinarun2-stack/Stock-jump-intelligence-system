"""After-alert research rules and the daily alert ledger (no network)."""
import json
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from app.research import after_alert as A

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
TZ = "Asia/Kolkata"


def day_bars(closes, start="2026-10-28 09:15", spread=0.05):
    idx = pd.date_range(pd.Timestamp(start).tz_localize(TZ), periods=len(closes), freq="1min")
    c = np.asarray(closes, float)
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) + spread, "low": np.minimum(o, c) - spread,
                         "close": c, "volume": 1000.0}, index=idx)


def ts(hm):
    return pd.Timestamp(f"2026-10-28 {hm}").tz_localize(TZ)


def test_steady_trend_wins_and_brk5_waits():
    b = day_bars(np.linspace(100, 110, 375))
    o = A.outcomes(b, ts("10:00"), 1, atr_pct=2.0)
    assert o["r60"] > 0 and o["r_close"] > o["r60"] and o["mfe60"] > 0
    assert o["brk5|S.5 BE.3 trail.3"] > 0 and o["alert|close"] > 0
    o_dn = A.outcomes(b, ts("10:00"), -1, atr_pct=2.0)
    assert o_dn["r60"] < 0 and "brk5|close" not in o_dn          # no new low after 5 min -> no entry


def test_stop_hits_before_target_and_cost():
    arr = A.day_arrays(day_bars([100, 100, 100], spread=0))
    assert A.simulate(arr, 0, 100.0, 1) == pytest.approx(-A.COST_PCT)          # flat to the close
    b = day_bars([100, 100, 100])
    b.iloc[1, b.columns.get_loc("high")] = 103
    b.iloc[1, b.columns.get_loc("low")] = 98
    r = A.simulate(A.day_arrays(b), 1, 100.0, 1, stop_pct=1, tgt_pct=2)
    assert r == pytest.approx(-1 - A.COST_PCT)                                  # both touched -> stop


def test_trailing_stop_locks_profit():
    closes = [100] * 5 + list(np.linspace(100, 104, 20)) + list(np.linspace(104, 100, 20))
    r = A.simulate(A.day_arrays(day_bars(closes, spread=0)), 1, 100.0, 1, stop_pct=1, be_pct=0.5, trail_pct=0.5)
    assert 2.5 < r < 4


def test_catalyst_tone():
    assert A.catalyst_tone(["Q2 net profit jumps 40%, beats estimates"]) == 1
    assert A.catalyst_tone(["Profit falls 30% as margins slump"]) == -1
    assert A.catalyst_tone(["Outcome of Board Meeting"]) == 0 and A.catalyst_tone([None]) == 0


def test_ledger_reads_first_alert_snapshot(tmp_path):
    import alert_ledger as L
    db = tmp_path / "k.db"
    c = sqlite3.connect(db)
    c.executescript("CREATE TABLE alerts (alert_id, ticker, trade_date, direction, first_detected, catalyst_status, "
                    "payload); CREATE TABLE detections (ticker, as_of, status, metrics);")
    m = {"price": {"price": 104.0, "ret_prev_close_pct": 4.0, "dist_vwap_pct": 0.8, "move_pct": 3.5},
         "volume": {"volume_multiple": 12.5, "minute_of_session": 40, "recent_multiples": {"5": 9.0}},
         "decomposition": {"market_ret_pct": -0.3, "sector_ret_pct": 0.2, "share_company": 0.9},
         "daily": {"atr": 2.08, "adv_value_cr": 50}, "jump": {"score": 88}}
    p = {"catalyst": {"status": "HIGH", "category": "RESULTS", "confidence": 90,
                      "top": {"title": "Net profit jumps 50%"}}}
    c.execute("INSERT INTO alerts VALUES (?,?,?,?,?,?,?)", ("ABC-20261028-UP", "ABC", "2026-10-28", 1,
                                                            "2026-10-28 09:55:00", "HIGH", json.dumps(p)))
    c.execute("INSERT INTO detections VALUES (?,?,?,?)", ("ABC", "2026-10-28 09:55:00", "alert", json.dumps(m)))
    c.execute("INSERT INTO detections VALUES (?,?,?,?)", ("ABC", "2026-10-28 10:30:00", "alert",
                                                          json.dumps({**m, "volume": {"volume_multiple": 2}})))
    c.commit()
    c.close()
    df = L.load_alerts(db, "2026-10-28")
    r = df.iloc[0]
    assert r["time"] == "09:55" and r["vol_mult"] == 12.5 and r["high_volume"] == 1
    assert r["atr_pct"] == pytest.approx(2.0) and r["catalyst_tone"] == 1 and r["tone_aligned"] == 1
    led = df.drop(columns=["as_of"]).assign(r60=0.5, r_close=1.0, early_first=0, **{L.RULE: 0.4})
    L.summary(led, "2026-10-28")                                                # prints, must not fail


def test_fade_on_vwap_failure():
    # jumps up to 105 by 09:40 (UP alert), then falls back below VWAP and keeps falling
    closes = list(np.linspace(100, 105, 25)) + list(np.linspace(105, 98, 60)) + [98] * 290
    b = day_bars(closes)
    o = A.outcomes(b, ts("09:40"), 1, atr_pct=2.0)
    assert o["fadevwap|close"] > 0 and o["alert|close"] < 0          # the fade wins when the move fails
    arr = A.day_arrays(b)
    j, px, side = A.find_entry(arr, 25, 1, "fadevwap", A.vwap_series(b))
    assert side == -1 and j > 25
    steady = day_bars(np.linspace(100, 110, 375))                    # never comes back to VWAP -> no fade
    assert "fadevwap|close" not in A.outcomes(steady, ts("10:00"), 1, atr_pct=2.0)
