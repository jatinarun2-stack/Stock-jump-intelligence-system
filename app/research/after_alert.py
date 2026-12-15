"""What happens AFTER an alert - shared by the back-test research and the daily alert ledger.

Pure functions, no I/O. Conventions (deliberately conservative):
  * entry 'alert' = open of the first minute after the alert (the alert prints when that bar closes)
  * entry 'brk5'  = wait 5 minutes, then enter only if the 5-minute extreme in the alert direction is
                    broken within the next 25 minutes (fill at that level + 0.05% or the open if it gaps)
  * entry 'fadevwap' = the move FAILS: within 45 minutes a bar closes back through VWAP -> trade AGAINST
                    the alert at the next open (04-Nov-2026 research: the only fade that held up)
  * inside one bar the STOP is assumed to hit before the target; a gap through the stop fills at the open
  * every result is net of a 0.10% round-trip cost; square-off 15:20
Research tool - never a buy/sell signal.
"""
from __future__ import annotations

import re
from datetime import time
from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd

COST_PCT = 0.10
SQUAREOFF = time(15, 20)
HIGH_VOLUME = 10.0          # 29-Oct-2026 back-test: alerts at >= 10x normal volume behaved best

# name -> (stop ATR, target ATR, breakeven at ATR, trail ATR, time stop min, max minutes)
EXITS: Dict[str, Tuple[float, float, float, float, int, int]] = {
    "60min": (0, 0, 0, 0, 0, 60),
    "close": (0, 0, 0, 0, 0, 0),
    "S.5 T1": (0.5, 1.0, 0, 0, 0, 0),
    "S.5 BE.3 trail.3": (0.5, 0, 0.3, 0.3, 0, 0),
    "S.5 BE.5 trail.5": (0.5, 0, 0.5, 0.5, 0, 0),
    "S.5 T.5": (0.5, 0.5, 0, 0, 0, 0),
    "S1 T1": (1.0, 1.0, 0, 0, 0, 0),
}
ENTRIES = ("alert", "brk5", "fadevwap")


def vwap_series(bars: pd.DataFrame) -> np.ndarray:
    tp = (bars["high"] + bars["low"] + bars["close"]) / 3
    v = bars["volume"].astype(float)
    return ((tp * v).cumsum() / v.cumsum().replace(0, np.nan)).ffill().bfill().to_numpy(float)


def day_arrays(bars: pd.DataFrame):
    """bars: one day of 1-minute OHLCV, index = minute start (tz-aware)."""
    return (bars["open"].to_numpy(float), bars["high"].to_numpy(float), bars["low"].to_numpy(float),
            bars["close"].to_numpy(float), np.array([t.time() for t in bars.index]))


def find_entry(arr, i_alert: int, d: int, rule: str, vw: Optional[np.ndarray] = None
               ) -> Optional[Tuple[int, float, int]]:
    """(entry bar, entry price, side) - side is +1 long / -1 short; None if the rule never triggers."""
    o, h, l, c, tm = arr
    if i_alert >= len(o):
        return None
    if rule == "alert":
        return i_alert, float(o[i_alert]), d
    if rule == "fadevwap":
        if vw is None or i_alert < 1 or (c[i_alert - 1] - vw[i_alert - 1]) * d <= 0:
            return None                                   # must still be on the alert's side of VWAP
        for j in range(i_alert, min(i_alert + 45, len(c) - 1)):
            if (c[j] - vw[j]) * d < 0:
                return j + 1, float(o[j + 1]), -d
        return None
    if rule == "brk5":
        j5 = i_alert + 5
        if j5 >= len(o):
            return None
        lvl = h[i_alert:j5].max() if d > 0 else l[i_alert:j5].min()
        for j in range(j5, min(j5 + 25, len(o))):
            if (h[j] > lvl) if d > 0 else (l[j] < lvl):
                px = max(o[j], lvl * 1.0005) if d > 0 else min(o[j], lvl * 0.9995)
                return j, float(px), d
        return None
    raise ValueError(rule)


def simulate(arr, i0: int, entry: float, d: int, stop_pct=0.0, tgt_pct=0.0, be_pct=0.0, trail_pct=0.0,
             time_stop=0, max_min=0) -> float:
    """Net % result of one trade entered at the open of bar i0 (price `entry`)."""
    o, h, l, c, tm = arr
    stop = entry * (1 - d * stop_pct / 100) if stop_pct else None
    tgt = entry * (1 + d * tgt_pct / 100) if tgt_pct else None
    best, moved, n = entry, False, len(o)

    def res(px):
        return d * (px / entry - 1) * 100 - COST_PCT

    for j in range(i0, n):
        if tm[j] >= SQUAREOFF or (max_min and j - i0 >= max_min):
            return res(o[j])
        fav, adv = (h[j], l[j]) if d > 0 else (l[j], h[j])
        if stop is not None and ((adv <= stop) if d > 0 else (adv >= stop)):
            return res(o[j] if ((o[j] <= stop) if d > 0 else (o[j] >= stop)) else stop)
        if tgt is not None and ((fav >= tgt) if d > 0 else (fav <= tgt)):
            return res(o[j] if ((o[j] >= tgt) if d > 0 else (o[j] <= tgt)) else tgt)
        if (fav - best) * d > 0:
            best = fav
        if be_pct and not moved and d * (best / entry - 1) * 100 >= be_pct:
            moved = True
            if stop is None or (entry - stop) * d > 0:
                stop = entry
        if trail_pct and moved:
            ts = best * (1 - d * trail_pct / 100)
            if stop is None or (ts - stop) * d > 0:
                stop = ts
        if time_stop and j - i0 == time_stop and d * (c[j] / entry - 1) <= 0:
            return res(o[j + 1] if j + 1 < n else c[j])
    return res(c[n - 1])


def outcomes(bars: pd.DataFrame, as_of: pd.Timestamp, d: int, atr_pct: float) -> Dict[str, float]:
    """Plain returns (r5..r60, r_close, mfe60/mae60) + every entry x exit rule, for one alert."""
    out: Dict[str, float] = {}
    if bars is None or bars.empty:
        return out
    i_alert = int(bars.index.searchsorted(as_of))
    if i_alert >= len(bars):
        return out
    arr = day_arrays(bars)
    vw = vwap_series(bars)
    o, h, l, c, tm = arr
    e0 = o[i_alert]
    for k in (5, 15, 30, 60):
        j = min(i_alert + k, len(c)) - 1
        out[f"r{k}"] = round(d * (c[j] / e0 - 1) * 100 - COST_PCT, 3)
    out["r_close"] = round(d * (c[-1] / e0 - 1) * 100 - COST_PCT, 3)
    w = slice(i_alert, min(i_alert + 60, len(c)))
    hi, lo = h[w].max(), l[w].min()
    out["mfe60"] = round((hi / e0 - 1) * 100 if d > 0 else (1 - lo / e0) * 100, 3)
    out["mae60"] = round((lo / e0 - 1) * 100 if d > 0 else (1 - hi / e0) * 100, 3)
    for er in ENTRIES:
        e = find_entry(arr, i_alert, d, er, vw)
        if e is None or tm[e[0]] >= SQUAREOFF:
            continue
        j, px, side = e
        for xn, (s, t, be, tr, ts, mx) in EXITS.items():
            out[f"{er}|{xn}"] = round(simulate(arr, j, px, side, s * atr_pct, t * atr_pct, be * atr_pct,
                                               tr * atr_pct, ts, mx), 3)
    return out


# --------------------------------------------------------------------------- catalyst tone (very rough)
_POS = r"(profit (up|rises|jumps|surges|soars|grows)|net profit up|beats?|record (high|profit|revenue)|order win|" \
       r"wins? (order|contract)|bags?|secures?|approval|approved|upgrade|raises? (target|guidance)|buyback|" \
       r"bonus|stake (buy|hike)|acquires?|strong (growth|results|quarter)|surge|rall(y|ies)|jumps?|soars?)"
_NEG = r"(profit (down|falls|drops|declines|slumps|plunges)|loss widens|net loss|miss(es|ed)?|downgrade|" \
       r"cuts? (target|guidance)|resign|penalty|fine[ds]?|fraud|raid|probe|default|weak (results|quarter|demand)|" \
       r"falls?|drops?|declines?|slumps?|plunges?|tumbles?|sinks?|pledge|block deal sell|stake sale|ofs)"


def catalyst_tone(texts) -> int:
    """+1 good-news words, -1 bad-news words, 0 unknown/mixed. Filing titles like 'Outcome of Board Meeting'
    say nothing - those stay 0. Logged for research only."""
    s = " ".join(t for t in texts if isinstance(t, str)).lower()
    if not s:
        return 0
    p, n = len(re.findall(_POS, s)), len(re.findall(_NEG, s))
    return 1 if p > n else -1 if n > p else 0
