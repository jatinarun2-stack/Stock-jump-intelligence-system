"""Mid-day review calculations (no network)."""
import json

import pandas as pd
import pytest

from app import midday as M

UNI = pd.DataFrame({"ticker": ["A", "B", "C", "D"], "name": ["A", "B", "C", "D"],
                    "sector": ["IT", "IT", "Bank", "Bank"]})


def q(ltp, pc, o=None, h=None, l=None):
    return {"last_price": ltp, "ohlc": {"close": pc, "open": o or pc, "high": h or max(ltp, pc), "low": l or min(ltp, pc)}}


def test_moves_breadth_and_mood():
    m = M.stock_moves({"A": q(105, 100), "B": q(102, 100), "C": q(97, 100), "D": q(100, 100), "X": q(0, 100)}, UNI)
    assert len(m) == 4 and m.set_index("ticker").at["A", "day_pct"] == pytest.approx(5)
    b = M.breadth(m)
    assert (b["adv"], b["dec"], b["flat"], b["up5"], b["dn2"]) == (2, 1, 1, 1, 1)
    assert M.mood({"n": 10, "adv_pct": 80, "median": 1}, 0.9).startswith("MAZBOOT TEZI")
    assert M.mood({"n": 10, "adv_pct": 20, "median": -1}, -0.9).startswith("MAZBOOT MANDI")
    assert M.mood({"n": 10, "adv_pct": 35, "median": -0.3}, 0.4).startswith("INDEX UPAR")
    assert M.mood({"n": 0}, None).startswith("Market data")
    st = M.sector_table(m, min_stocks=1)
    assert list(st.index) == ["IT", "Bank"] and st.at["IT", "best"] == "A +5.0%"


def test_alert_followthrough_signed_by_direction():
    alerts = pd.DataFrame([
        {"alert_id": "A-20261028-UP", "ticker": "A", "direction": 1, "first_detected": "2026-10-28 09:40:00",
         "catalyst_status": "HIGH", "payload": json.dumps({"prev_close": 100, "catalyst": {"status": "HIGH",
                                                                                          "category": "RESULTS", "confidence": 80}})},
        {"alert_id": "C-20261028-DN", "ticker": "C", "direction": -1, "first_detected": "2026-10-28 11:00:00",
         "catalyst_status": "NONE_FOUND", "payload": json.dumps({"prev_close": 100})},
    ])
    f = M.alert_followthrough(alerts, {"A-20261028-UP": 4.0, "C-20261028-DN": -3.0}, {"A": 106.08, "C": 98.94})
    a, c = f.iloc[0], f.iloc[1]
    assert a["price_at_alert"] == 104 and a["after_alert_%"] == pytest.approx(2.0) and a["catalyst"] == "HIGH/MED"
    assert c["after_alert_%"] == pytest.approx(-2.0, abs=0.01) and c["catalyst"] == "none"     # short went back up
    s = M.summary(f)
    assert s["n"] == 2 and s["cont"] == 1
    g = M.group_stats(f, "catalyst")
    assert g.at["HIGH/MED", "continued"] == 1 and g.at["none", "continued"] == 0
    assert M.time_bucket("09:18").startswith("1)") and M.time_bucket("14:30").startswith("5)")


def test_scan_health_counts_missing_and_stale():
    t = pd.date_range("2026-10-28 09:16", "2026-10-28 10:00", freq="1min")
    runs = pd.DataFrame({"as_of": t.astype(str), "duration_ms": 10000.0, "errors": "[]"})
    runs = runs.drop(index=[5, 6]).reset_index(drop=True)
    runs.loc[0, "errors"] = '["DATA STALE: newest bar"]'
    runs.loc[1, "duration_ms"] = 90000.0
    h = M.scan_health(runs, pd.Timestamp("2026-10-28 10:01", tz="Asia/Kolkata"))
    assert h["missing"] == ["09:21", "09:22"] and h["stale"] == 1 and h["slow"] == 1
    assert h["age_min"] == pd.Timedelta(minutes=1)
    assert M.scan_health(pd.DataFrame(), pd.Timestamp.now())["scans"] == 0


def test_early_and_missed():
    e = pd.DataFrame({"time": ["2026-10-28 09:20:00"] * 2, "ticker": ["A", "C"], "dir": ["UP", "DN"],
                      "price": [100.0, 100.0]})
    out = M.early_followthrough(e, {"A": 101.0, "C": 101.0})
    assert out["after_%"].tolist() == [1.0, -1.0]
    m = M.stock_moves({"A": q(105, 100), "B": q(94, 100), "C": q(101, 100)}, UNI)
    mm = M.missed_movers(m, {"A"}, {"B": "candidate"}, big=4)
    assert mm["ticker"].tolist() == ["B"] and mm.iloc[0]["scanner_status"] == "candidate"
