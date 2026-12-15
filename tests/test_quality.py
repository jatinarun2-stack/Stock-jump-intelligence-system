"""Alert quality grade (16-Oct-2026 study of 432 alerts)."""
from app.alerts.formatter import render_terminal  # noqa: F401  (import check)
from app.detection.quality import quality_grade, render_quality


def snap(minute=100, vwap=1.2, rec5=20.0, mkt=0.2, d=1):
    return {"direction": d, "price": {"move_direction": d, "dist_vwap_pct": vwap * d},
            "volume": {"minute_of_session": minute, "recent_multiples": {5: rec5, 15: rec5}},
            "decomposition": {"market_ret_pct": mkt * d}}


def test_grades():
    assert quality_grade(snap())["grade"] == "A"                              # time, vwap, volume, market
    assert quality_grade(snap(rec5=5, mkt=-1.0))["grade"] == "B"             # beyond VWAP but little else
    assert quality_grade(snap(minute=2))["grade"] == "C"                     # 09:17: opening noise
    assert quality_grade(snap(minute=200))["grade"] == "C"                   # lunch hour
    assert quality_grade(snap(vwap=0.2))["grade"] == "C"                     # not beyond VWAP
    assert quality_grade(snap(d=-1))["grade"] == "A"                         # works for falls too
    q = quality_grade(snap(rec5=5), filings={"filings": [{"subject": "Outcome of Board Meeting"}]})
    assert q["grade"] == "A"                                                  # evidence counts as a point


def test_json_keys_and_render():
    s = snap()
    s["volume"]["recent_multiples"] = {"5": 20.0}                             # as stored in the database
    q = quality_grade(s)
    assert q["grade"] == "A"
    txt = render_quality(q)
    assert "Quality: A" in txt and "not advice" in txt


def test_history_line_replaces_grade_in_alert_box():
    from app.detection.quality import render_history
    line = render_history({"direction": "UP", "as_of": "2026-10-22T10:30:00+05:30"})
    assert line and "UP alerts, 10:01-12:00" in line and "not a signal" in line
    assert render_history({"direction": "DOWN", "as_of": "2026-10-22T09:17:00+05:30"}).count("09:16-09:20") == 1


def test_history_adds_high_volume_line_only_for_big_volume():
    from app.detection.quality import backtest_stats, render_history
    if not backtest_stats().get("high_volume"):
        return
    hi = render_history({"direction": "UP", "as_of": "2026-10-28T09:40:00+05:30", "volume_multiple": 25})
    lo = render_history({"direction": "UP", "as_of": "2026-10-28T09:40:00+05:30", "volume_multiple": 4})
    assert "High-volume alert" in hi and "not a signal" in hi and "High-volume" not in lo
