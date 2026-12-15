"""Mid-day market intelligence review - pure calculations (no network, no database writes).

Used by scripts/midday_review.py. Every function takes plain DataFrames / dicts so it can be tested
without Kite. Descriptive only: it says what the market and the scanner did so far today - never a
buy/sell signal.
"""
from __future__ import annotations

import json
import math
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

SESSION_FIRST_SCAN = "09:16"
SESSION_LAST_SCAN = "15:29"


# --------------------------------------------------------------------------- market
def stock_moves(quotes: Dict[str, dict], universe: pd.DataFrame) -> pd.DataFrame:
    """quotes: ticker -> {'last_price', 'ohlc': {'open','high','low','close'(=previous close)}}.
    Returns one row per stock with day %, % from open and where the price sits in today's range."""
    rows = []
    meta = universe.set_index("ticker")
    for t, q in quotes.items():
        o = (q or {}).get("ohlc") or {}
        ltp, pc = q.get("last_price"), o.get("close")
        if not ltp or not pc or pc <= 0:
            continue
        hi, lo, op = o.get("high") or ltp, o.get("low") or ltp, o.get("open") or ltp
        rng = hi - lo
        rows.append({
            "ticker": t,
            "name": meta.at[t, "name"] if t in meta.index and "name" in meta else t,
            "sector": (meta.at[t, "sector"] if t in meta.index and "sector" in meta else None) or "Other",
            "ltp": float(ltp), "prev_close": float(pc),
            "day_pct": (ltp / pc - 1) * 100,
            "from_open_pct": (ltp / op - 1) * 100 if op else np.nan,
            "range_pos": (ltp - lo) / rng if rng > 0 else 0.5,     # 0 = at day low, 1 = at day high
        })
    return pd.DataFrame(rows)


def breadth(m: pd.DataFrame, flat: float = 0.1) -> Dict[str, float]:
    if m is None or m.empty:
        return {"n": 0}
    d = m["day_pct"]
    n = len(d)
    return {
        "n": n,
        "adv": int((d > flat).sum()), "dec": int((d < -flat).sum()), "flat": int((d.abs() <= flat).sum()),
        "adv_pct": round((d > flat).sum() / n * 100, 1),
        "median": round(float(d.median()), 2), "mean": round(float(d.mean()), 2),
        "up2": int((d >= 2).sum()), "dn2": int((d <= -2).sum()),
        "up5": int((d >= 5).sum()), "dn5": int((d <= -5).sum()),
        "near_high": int((m["range_pos"] >= 0.9).sum()), "near_low": int((m["range_pos"] <= 0.1).sum()),
        "rising_from_open": int((m["from_open_pct"] > 0).sum()),
    }


def mood(b: Dict[str, float], index_pct: Optional[float]) -> str:
    """One plain-language line about today's market so far (description, not advice)."""
    if not b.get("n"):
        return "Market data nahi mila."
    a, ix = b["adv_pct"], index_pct if index_pct is not None else b["median"]
    if a >= 65 and ix >= 0.5:
        return "MAZBOOT TEZI - zyadatar stocks aur index dono upar (broad rally)."
    if a <= 35 and ix <= -0.5:
        return "MAZBOOT MANDI - zyadatar stocks aur index dono neeche (broad selling)."
    if ix > 0.2 and a < 45:
        return "INDEX UPAR, BAAKI MARKET KAMZOR - kuch bade stocks index ko utha rahe hain (narrow)."
    if ix < -0.2 and a > 55:
        return "INDEX NEECHE, BAAKI MARKET MAZBOOT - broader market index se behtar."
    if a >= 55:
        return "HALKI TEZI - thode zyada stocks upar."
    if a <= 45:
        return "HALKI MANDI - thode zyada stocks neeche."
    return "MIXED / SIDEWAYS - koi saaf direction nahi."


def index_row(q: Optional[dict]) -> Optional[Dict[str, float]]:
    if not q:
        return None
    o = q.get("ohlc") or {}
    ltp, pc = q.get("last_price"), o.get("close")
    if not ltp or not pc:
        return None
    hi, lo, op = o.get("high") or ltp, o.get("low") or ltp, o.get("open") or ltp
    return {"ltp": ltp, "day_pct": (ltp / pc - 1) * 100, "from_open_pct": (ltp / op - 1) * 100 if op else np.nan,
            "range_pos": (ltp - lo) / (hi - lo) if hi > lo else 0.5, "high": hi, "low": lo}


def sector_table(m: pd.DataFrame, min_stocks: int = 3) -> pd.DataFrame:
    if m is None or m.empty:
        return pd.DataFrame()
    g = m.groupby("sector")
    t = pd.DataFrame({
        "stocks": g.size(),
        "median_%": g["day_pct"].median().round(2),
        "adv_%": (g["day_pct"].apply(lambda s: (s > 0.1).mean() * 100)).round(0),
        "best": g.apply(lambda x: f"{x.loc[x['day_pct'].idxmax(), 'ticker']} {x['day_pct'].max():+.1f}%"),
        "worst": g.apply(lambda x: f"{x.loc[x['day_pct'].idxmin(), 'ticker']} {x['day_pct'].min():+.1f}%"),
    })
    t = t[t["stocks"] >= min_stocks]
    return t.sort_values("median_%", ascending=False)


# --------------------------------------------------------------------------- scanner health
def scan_health(runs: pd.DataFrame, now: pd.Timestamp) -> Dict[str, object]:
    """runs: scan_runs rows of today (as_of naive IST, duration_ms, errors JSON text)."""
    if runs is None or runs.empty:
        return {"scans": 0}
    t = pd.to_datetime(runs["as_of"], format="mixed")
    mins = set(t.dt.strftime("%H:%M"))
    last = t.max()
    end = min(now.tz_localize(None) if now.tzinfo else now, last.normalize() + pd.Timedelta(hours=15, minutes=29))
    exp = pd.date_range(last.normalize() + pd.Timedelta(hours=9, minutes=16), end.floor("min"), freq="1min")
    missing = [x.strftime("%H:%M") for x in exp if x.strftime("%H:%M") not in mins and x <= last]
    dur = runs["duration_ms"].astype(float) / 1000
    stale = int(runs["errors"].fillna("").astype(str).str.contains("STALE").sum())
    by_hour = (pd.DataFrame({"h": t.dt.hour, "s": dur}).groupby("h")["s"]
               .agg(["count", "median", "max"]).round(1))
    return {"scans": len(runs), "last": last, "age_min": (now.tz_localize(None) if now.tzinfo else now) - last,
            "missing": missing, "stale": stale, "median_s": round(float(dur.median()), 1),
            "p90_s": round(float(dur.quantile(0.9)), 1), "slow": int((dur > 60).sum()), "by_hour": by_hour}


# --------------------------------------------------------------------------- alerts so far
def _payload(p) -> dict:
    try:
        return json.loads(p) if isinstance(p, str) else (p or {})
    except ValueError:
        return {}


def catalyst_bucket(status: Optional[str]) -> str:
    s = str(status or "")
    if s in ("HIGH", "MEDIUM"):
        return "HIGH/MED"
    if s == "LOW":
        return "LOW"
    if s == "NONE_FOUND":
        return "none"
    return "not checked"


def alert_followthrough(alerts: pd.DataFrame, first_ret: Dict[str, float], ltp: Dict[str, float]) -> pd.DataFrame:
    """One row per alert: price at the first alert vs the price now, signed in the alert direction
    (+ = the move continued after the alert, - = it went back)."""
    rows = []
    for r in alerts.to_dict("records"):
        p = _payload(r.get("payload"))
        pc = p.get("prev_close")
        fr = first_ret.get(r["alert_id"])
        if fr is None or (isinstance(fr, float) and math.isnan(fr)):
            fr = p.get("return_pct")
        d = 1 if (r.get("direction") or 0) > 0 else -1
        px_alert = pc * (1 + fr / 100) if (pc and fr is not None) else None
        now = ltp.get(r["ticker"])
        after = (now / px_alert - 1) * 100 * d if (now and px_alert) else np.nan
        cat = p.get("catalyst") or {}
        rows.append({
            "time": pd.Timestamp(r["first_detected"]).strftime("%H:%M"), "ticker": r["ticker"],
            "dir": "UP" if d > 0 else "DN", "move_at_alert_%": round(fr, 2) if fr is not None else np.nan,
            "price_at_alert": round(px_alert, 2) if px_alert else np.nan, "ltp": now,
            "after_alert_%": round(after, 2) if after == after else np.nan,
            "day_%_now": round((now / pc - 1) * 100, 2) if (now and pc) else np.nan,
            "catalyst": catalyst_bucket(r.get("catalyst_status")),
            "catalyst_text": (f"{cat.get('category_name') or cat.get('category')} ({cat.get('status')} "
                              f"{cat.get('confidence') or 0:.0f})") if cat.get("status") in ("HIGH", "MEDIUM", "LOW")
            else "",
        })
    return pd.DataFrame(rows)


def time_bucket(hhmm: str) -> str:
    if hhmm < "09:22":
        return "1) 09:16-09:21 (pehle 5 min)"
    if hhmm < "10:00":
        return "2) 09:22-10:00"
    if hhmm < "12:00":
        return "3) 10:00-12:00"
    if hhmm < "14:00":
        return "4) 12:00-14:00"
    return "5) 14:00+"


def group_stats(df: pd.DataFrame, by: str, col: str = "after_alert_%") -> pd.DataFrame:
    if df is None or df.empty or by not in df:
        return pd.DataFrame()
    ok = df.dropna(subset=[col])
    if ok.empty:
        return pd.DataFrame()
    g = ok.groupby(by)[col]
    return pd.DataFrame({"alerts": g.size(), "continued": g.apply(lambda s: int((s > 0).sum())),
                         "continued_%": g.apply(lambda s: round((s > 0).mean() * 100)),
                         "median_%": g.median().round(2), "mean_%": g.mean().round(2)})


def summary(df: pd.DataFrame, col: str = "after_alert_%") -> Dict[str, object]:
    v = df[col].dropna() if df is not None and not df.empty and col in df else pd.Series(dtype=float)
    if v.empty:
        return {"n": 0}
    return {"n": int(len(v)), "cont": int((v > 0).sum()), "cont_pct": round((v > 0).mean() * 100),
            "median": round(float(v.median()), 2), "mean": round(float(v.mean()), 2)}


# --------------------------------------------------------------------------- early warnings
def early_followthrough(early: pd.DataFrame, ltp: Dict[str, float]) -> pd.DataFrame:
    if early is None or early.empty:
        return pd.DataFrame()
    e = early.copy()
    e["ltp"] = e["ticker"].map(ltp)
    sign = np.where(e["dir"].astype(str).str.upper().str.startswith("UP"), 1, -1)
    e["after_%"] = ((e["ltp"] / e["price"].astype(float) - 1) * 100 * sign).round(2)
    return e


def missed_movers(m: pd.DataFrame, alerted: set, best_status: Dict[str, str], big: float = 4.0) -> pd.DataFrame:
    if m is None or m.empty:
        return pd.DataFrame()
    x = m[(m["day_pct"].abs() >= big) & (~m["ticker"].isin(alerted))].copy()
    x["scanner_status"] = x["ticker"].map(best_status).fillna("never flagged")
    return x.reindex(x["day_pct"].abs().sort_values(ascending=False).index)
