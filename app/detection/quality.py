"""Alert quality grade (A / B / C) - which alerts historically kept moving in their direction.

Built from the first 432 alerts (7-16 Oct 2026), outcome = move from the alert price to the close,
in the alert's direction:

    grade  alerts  median after alert  kept moving
    A        121        +0.32%              66%
    B        137        -0.20%              42%
    C        174        -0.67%              37%

A beat B and C on every one of the 7 days with A alerts. The checks are simple on purpose (few
rules = less over-fitting), and the table is re-checked every evening in the daily report.
It is a statistical label about PAST alerts - not a buy/sell signal.
"""
from __future__ import annotations

import math
from typing import Dict, Optional

# minute_of_session = minutes after 09:15 of the last closed bar
OPENING_NOISE_MAX = 5          # 09:16-09:20 alerts: 40% kept moving
LUNCH = (165, 225)             # 12:00-13:00 alerts: 27% kept moving
VWAP_MIN = 0.75                # price at least this far beyond VWAP in the move's direction
FRESH_VOLUME_MIN = 15.0        # last-5-minute volume vs normal for that time of day
MARKET_AGAINST = -0.45         # NIFTY moving this much against the alert


def _f(x) -> Optional[float]:
    try:
        x = float(x)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def quality_grade(snap: Dict, news: Optional[Dict] = None, filings: Optional[Dict] = None) -> Dict:
    pm, vm, dec = snap.get("price", {}), snap.get("volume", {}), snap.get("decomposition", {})
    d = 1 if (pm.get("move_direction") or snap.get("direction") or 1) > 0 else -1
    minute = vm.get("minute_of_session")
    vwap = _f(pm.get("dist_vwap_pct"))
    rec = vm.get("recent_multiples") or {}
    rec5 = _f(rec.get(5, rec.get("5")))
    mkt = _f(dec.get("market_ret_pct"))
    evidence = bool((filings or {}).get("filings") or (filings or {}).get("deals") or (news or {}).get("events"))

    checks = []
    if minute is None:
        time_ok, why = True, "time n/a"
    elif minute <= OPENING_NOISE_MAX:
        time_ok, why = False, "first 5 min of the day (opening noise)"
    elif LUNCH[0] < minute <= LUNCH[1]:
        time_ok, why = False, "12:00-13:00 (lunch-hour moves fade)"
    else:
        time_ok, why = True, "time of day OK"
    checks.append({"name": "time", "ok": time_ok, "text": why})
    vw_ok = vwap is not None and d * vwap >= VWAP_MIN
    checks.append({"name": "vwap", "ok": vw_ok,
                   "text": f"{'beyond' if vw_ok else 'not beyond'} VWAP ({'n/a' if vwap is None else f'{vwap:+.1f}%'})"})
    fv_ok = rec5 is not None and rec5 >= FRESH_VOLUME_MIN
    checks.append({"name": "fresh_volume", "ok": fv_ok,
                   "text": f"last-5-min volume {'n/a' if rec5 is None else f'{rec5:.0f}x'}"})
    mk_ok = mkt is None or d * mkt > MARKET_AGAINST
    checks.append({"name": "market", "ok": mk_ok,
                   "text": "market not against" if mk_ok else f"market against ({mkt:+.1f}%)"})
    checks.append({"name": "evidence", "ok": evidence,
                   "text": "filing/news found" if evidence else "no filing/news yet"})
    points = sum(c["ok"] for c in checks if c["name"] != "time")
    if time_ok and vw_ok and points >= 3:
        grade = "A"
    elif time_ok and vw_ok:
        grade = "B"
    else:
        grade = "C"
    return {"grade": grade, "checks": checks, "points": points,
            "note": "based on how past alerts behaved - not a buy/sell signal"}


def render_quality(q: Optional[Dict]) -> Optional[str]:
    if not q:
        return None
    marks = "  ".join(("✓ " if c["ok"] else "✗ ") + c["text"] for c in q["checks"])
    hist = {"A": "past A alerts: ~2 of 3 kept moving", "B": "past B alerts: ~4 of 10 kept moving",
            "C": "past C alerts: ~1 of 3 kept moving"}[q["grade"]]
    return f"Quality: {q['grade']}  ({hist}; history, not advice)\n   {marks}"


# --------------------------------------------------------------------------- back-test history line
# 22-Oct-2026: a 43-day back-test of the live scanner (2,327 alerts, Kite 1-minute history) found that
# the A/B/C grade does NOT separate good from bad alerts (A 43% / B 40% / C 45% still ahead after
# 60 min). The grade is kept in the payload for research, but the alert box now shows what really
# happened after similar past alerts instead.
import json as _json
from pathlib import Path as _Path

_STATS_FILE = _Path(__file__).resolve().parents[2] / "config" / "backtest_stats.json"
_BUCKETS = [(5, "09:16-09:20"), (45, "09:21-10:00"), (165, "10:01-12:00"), (225, "12:01-13:00"),
            (280, "13:01-13:55"), (375, "13:56-15:30")]
_stats_cache: Dict = {}


def backtest_stats() -> Dict:
    if "s" not in _stats_cache:
        try:
            _stats_cache["s"] = _json.loads(_STATS_FILE.read_text(encoding="utf-8"))
        except Exception:
            _stats_cache["s"] = {}
    return _stats_cache["s"]


def _bucket(minute: Optional[int]) -> Optional[str]:
    if minute is None:
        return None
    for hi, name in _BUCKETS:
        if minute <= hi:
            return name
    return _BUCKETS[-1][1]


def render_history(p: Dict) -> Optional[str]:
    """'After similar past alerts' line for the alert box (direction + time of day)."""
    st = backtest_stats()
    if not st:
        return None
    try:
        import pandas as _pd
        t = _pd.Timestamp(p.get("as_of"))
        minute = (t.hour * 60 + t.minute) - (9 * 60 + 15) - 1          # last closed bar
    except Exception:
        minute = None
    key = f"{'UP' if p.get('direction') == 'UP' else 'DOWN'}|{_bucket(minute)}"
    b = (st.get("buckets") or {}).get(key) or st.get("all")
    if not b:
        return None
    where = key.replace("|", " alerts, ") if key in (st.get("buckets") or {}) else "all alerts"
    line = (f"History ({where}; {b['n']} back-tested over {st.get('days')} days): {b['ahead60'] * 100:.0f}% still "
            f"ahead after 60 min · in 60 min typically best {b['mfe60']:+.1f}% / worst {b['mae60']:+.1f}% · "
            f"no reliable edge found - info only, not a signal")
    hv = st.get("high_volume") or {}
    try:
        vm = float(p.get("volume_multiple") or 0)
    except (TypeError, ValueError):
        vm = 0.0
    if hv and vm >= float(hv.get("threshold", 10)):
        # 29-Oct-2026 back-test: the only group that held up in both halves of the walk-forward test
        line += (f"\nHigh-volume alert ({vm:.0f}x >= {hv['threshold']:g}x): back-test pattern - waiting 5 min for a "
                 f"fresh {'high' if p.get('direction') == 'UP' else 'low'} + 0.5 ATR stop + trailing stop won "
                 f"{hv['win'] * 100:.0f}% of {hv['trades']} trades (avg {hv['mean_pct']:+.2f}% after costs; other alerts "
                 f"{hv['rest_win'] * 100:.0f}%, {hv['rest_mean_pct']:+.2f}%). Still being verified live - info only, "
                 f"not a signal")
    return line


def render_early_history() -> Optional[str]:
    e = backtest_stats().get("early")
    if not e:
        return None
    return (f"   history of this trigger ({e['n']} back-tested): {e['ahead60'] * 100:.0f}% still ahead after 60 min, "
            f"typically best {e['mfe60']:+.1f}% / worst {e['mae60']:+.1f}%")
