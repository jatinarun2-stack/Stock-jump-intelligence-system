"""Read the scanner's alerts (READ-ONLY - the scanner database is never written to).

Timestamps in the scanner database are stored as naive IST; they are returned tz-aware (Asia/Kolkata).
"""
from __future__ import annotations

import json
import sqlite3
import time as _time
from pathlib import Path
from typing import List, Optional

import pandas as pd

IST = "Asia/Kolkata"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCANNER_DBS = {"Scanner Kite": "data/kite.db", "Scanner Yahoo": "data/stock_intel.db"}


def db_path(name: str) -> Path:
    return PROJECT_ROOT / SCANNER_DBS.get(name, name)


def _connect(path: Path) -> sqlite3.Connection:
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=15)


def _query(path: Path, sql: str, params=()) -> pd.DataFrame:
    """Read with a few retries: the live scanner may be writing at that moment."""
    last = None
    for _ in range(4):
        try:
            con = _connect(path)
            try:
                return pd.read_sql_query(sql, con, params=params)
            finally:
                con.close()
        except sqlite3.OperationalError as exc:
            last = exc
            _time.sleep(0.5)
    raise last


def _ts(s: pd.Series) -> pd.Series:
    t = pd.to_datetime(s, format="mixed", errors="coerce")
    if getattr(t.dt, "tz", None) is None:
        return t.dt.tz_localize(IST)
    return t.dt.tz_convert(IST)


def available_days(path: Path) -> List[str]:
    if not Path(path).exists():
        return []
    df = _query(path, "SELECT DISTINCT trade_date FROM alerts ORDER BY trade_date DESC")
    return df["trade_date"].astype(str).tolist()


def _grade(p: dict) -> str:
    return ((p.get("quality") or {}).get("grade") or "-")


def _quality_text(p: dict) -> str:
    q = p.get("quality") or {}
    checks = q.get("checks") or []
    return " | ".join(("OK " if c.get("ok") else "X ") + str(c.get("text", "")) for c in checks)


def _catalyst(p: dict) -> tuple:
    c = p.get("catalyst") or {}
    st = c.get("status") or "NOT_ANALYSED"
    if st in ("HIGH", "MEDIUM", "LOW"):
        return st, f"{c.get('category_name') or c.get('category')} ({st} {c.get('confidence') or 0:.0f})", \
            (c.get("top") or {}).get("title") or c.get("description") or ""
    if st == "NONE_FOUND":
        return st, "koi news/filing nahi", c.get("description") or ""
    return st, "abhi analyse nahi", ""


_VOL_CACHE: dict = {}


def first_volume_multiples(path: Path, day: str, alerts: pd.DataFrame) -> dict:
    """alert_id -> volume multiple at the FIRST alert (what you knew then; the payload holds the latest).
    29-Oct-2026: >= 10x was the only group that held up in the back-test. Cached until a new alert appears."""
    key = (str(path), day, len(alerts))
    if key in _VOL_CACHE:
        return _VOL_CACHE[key]
    d = _query(path, "SELECT ticker, as_of, volume_multiple FROM detections WHERE status = 'alert' "
                     "AND as_of >= ? AND as_of < ? ORDER BY as_of", (day, day + " 99"))
    out = {}
    if not d.empty:
        d["as_of"] = _ts(d["as_of"])
        g = {t: x for t, x in d.groupby("ticker")}
        for r in alerts.itertuples(index=False):
            x = g.get(r.ticker)
            if x is None:
                continue
            x = x[x["as_of"] >= r.first_ts]
            if not x.empty and pd.notna(x["volume_multiple"].iloc[0]):
                out[r.alert_id] = round(float(x["volume_multiple"].iloc[0]), 1)
    _VOL_CACHE.clear()
    _VOL_CACHE[key] = out
    return out


def load_alerts(path: Path, day: str) -> pd.DataFrame:
    """One row per alert of `day`, with what was known at FIRST detection
    (first_score, first_move_pct, price_at_alert) plus the later snapshot fields."""
    path = Path(path)
    if not path.exists():
        return pd.DataFrame()
    a = _query(path, "SELECT alert_id, ticker, direction, first_detected, last_updated, peak_score, "
                     "peak_move_pct, last_move_pct, n_updates, status, catalyst_status, payload "
                     "FROM alerts WHERE trade_date = ?", (day,))
    if a.empty:
        return a
    first = _query(path, "SELECT alert_id, jump_score AS first_score, return_pct AS first_move_pct "
                         "FROM alert_updates WHERE action = 'new' AND alert_id LIKE ?",
                   (f"%-{day.replace('-', '')}-%",))
    first = first.drop_duplicates("alert_id")
    a = a.merge(first, on="alert_id", how="left")
    a["first_ts"] = _ts(a["first_detected"])
    a["last_ts"] = _ts(a["last_updated"])
    rows = []
    for r in a.itertuples(index=False):
        try:
            p = json.loads(r.payload) if isinstance(r.payload, str) else (r.payload or {})
        except ValueError:
            p = {}
        prev_close = p.get("prev_close")
        fm = r.first_move_pct if pd.notna(r.first_move_pct) else p.get("return_pct")
        px_alert = prev_close * (1 + fm / 100.0) if (prev_close and fm is not None) else p.get("price")
        cst, ctext, cdetail = _catalyst(p)
        decomp = p.get("classification") or {}
        rows.append({
            "alert_id": r.alert_id, "ticker": r.ticker, "name": p.get("name") or r.ticker,
            "sector": p.get("sector") or "-",
            "direction": 1 if (r.direction or 0) > 0 else -1,
            "dir": "UP" if (r.direction or 0) > 0 else "DOWN",
            "first_ts": r.first_ts, "last_ts": r.last_ts,
            "first_score": round(float(r.first_score), 1) if pd.notna(r.first_score) else None,
            "first_move_pct": round(float(fm), 2) if fm is not None else None,
            "price_at_alert": round(float(px_alert), 2) if px_alert else None,
            "prev_close": prev_close,
            "peak_score": r.peak_score, "peak_move_pct": r.peak_move_pct,
            "grade": _grade(p), "quality_checks": _quality_text(p),
            "catalyst_status": cst, "catalyst": ctext, "catalyst_detail": cdetail,
            "company_share": decomp.get("company_specific"),
            "triggers": ", ".join(p.get("triggers") or []),
            "adv_value_cr": p.get("adv_value_cr"),
            "n_updates": r.n_updates,
        })
    out = pd.DataFrame(rows).sort_values("first_ts").reset_index(drop=True)
    try:
        vm = first_volume_multiples(path, day, out)
    except Exception:                       # older databases / test files without detections
        vm = {}
    out["vol_mult"] = out["alert_id"].map(vm)
    return out


def alert_history(path: Path, alert_id: str) -> pd.DataFrame:
    h = _query(Path(path), "SELECT as_of, action, jump_score, return_pct FROM alert_updates "
                           "WHERE alert_id = ? ORDER BY as_of", (alert_id,))
    if not h.empty:
        h["as_of"] = _ts(h["as_of"])
    return h


def state_at(history: pd.DataFrame, ts: Optional[pd.Timestamp]) -> Optional[dict]:
    """Score / move of an alert as last printed at or before ts (replay: no future info)."""
    if history is None or history.empty:
        return None
    h = history if ts is None else history[history["as_of"] <= ts]
    if h.empty:
        return None
    r = h.iloc[-1]
    return {"as_of": r["as_of"], "score": round(float(r["jump_score"]), 1),
            "move_pct": round(float(r["return_pct"]), 2), "updates": int(len(h))}
