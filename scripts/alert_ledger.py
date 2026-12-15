"""DAILY ALERT LEDGER - what happened after every live alert, kept forever in one growing file.

  python scripts/alert_ledger.py                  # today (run after 15:30; report.ps1 does it)
  python scripts/alert_ledger.py --date 2026-10-28
  python scripts/alert_ledger.py --summary        # only print the running totals
  python scripts/alert_ledger.py --since 2026-10-14   # back-fill every scanner day since then (one time)

For each alert of the day (Kite scanner database, read-only) it stores
  * what was known at the FIRST alert: time, direction, score, volume multiple, VWAP distance, market /
    sector move, catalyst (status, category, rough good/bad-news tone), early warning before it
  * what happened next: r5/r15/r30/r60/r_close, best/worst in 60 min (MFE/MAE) and the result of every
    entry x exit rule of app/research/after_alert.py (net of 0.10% cost)
in data/ledger/alert_ledger.csv (re-running a day replaces that day). Minute bars come from Kite
(one request per alerted stock, ~30 s) or the practice-app bar cache.
Research only - no orders, no buy/sell signals.
"""
import _bootstrap  # noqa: F401
import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from app.config import load_config
from app.data.market.kite import IST, InstrumentMap, TokenStore
from app.research import after_alert as A

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

RULE = "brk5|S.5 BE.3 trail.3"          # the back-test candidate being verified live
BT_REF = {"n": 151, "win": 0.65, "mean": 0.22}
# 04-Nov-2026 strategy research (43-day back-test, both walk-forward halves positive) - verified here live:
CANDIDATES = [
    ("Fade on VWAP failure, opening alerts (09:16-09:21) -> close", "fadevwap|close",
     lambda p: p["time"] < "09:22", "n=359 win 60% avg +0.39%"),
    ("Fade on VWAP failure, opening alerts -> 1 ATR stop/target", "fadevwap|S1 T1",
     lambda p: p["time"] < "09:22", "n=359 win 58% avg +0.30%"),
    ("Fade on VWAP failure, all alerts -> close", "fadevwap|close", lambda p: p["time"] >= "00:00",
     "n=899 win 54% avg +0.15%"),
    ("High-volume 5-min breakout -> 0.5 ATR stop/target", "brk5|S.5 T.5",
     lambda p: p["high_volume"] == 1, "n=151 win 62% avg +0.34%"),
]


def load_alerts(dbp: Path, day: str) -> pd.DataFrame:
    con = sqlite3.connect(Path(dbp).resolve().as_uri() + "?mode=ro", uri=True, timeout=20)
    try:
        al = pd.read_sql_query("SELECT alert_id, ticker, direction, first_detected, catalyst_status, payload "
                               "FROM alerts WHERE trade_date = ? ORDER BY first_detected", con, params=(day,))
        rows = []
        for r in al.itertuples(index=False):
            first = con.execute("SELECT as_of, metrics FROM detections WHERE ticker=? AND status='alert' AND as_of >= ? "
                                "ORDER BY as_of LIMIT 1", (r.ticker, str(r.first_detected)[:19])).fetchone()
            rows.append((r, first))
    finally:
        con.close()
    out = []
    for r, first in rows:
        p = json.loads(r.payload) if isinstance(r.payload, str) else (r.payload or {})
        m = json.loads(first[1]) if first else {}
        pm, vm, dec, dl = m.get("price") or {}, m.get("volume") or {}, m.get("decomposition") or {}, m.get("daily") or {}
        as_of = pd.Timestamp(first[0] if first else r.first_detected)
        as_of = as_of.tz_localize(IST) if as_of.tzinfo is None else as_of.tz_convert(IST)
        cat = p.get("catalyst") or {}
        top = cat.get("top") or {}
        texts = [top.get("title"), top.get("detail"), cat.get("description")]
        texts += [e.get("headline") or e.get("title") for e in ((p.get("news") or {}).get("events") or [])
                  if isinstance(e, dict)]
        tone = A.catalyst_tone(texts)
        d = 1 if (r.direction or 0) > 0 else -1
        price, atr = pm.get("price") or p.get("price"), dl.get("atr") or p.get("atr")
        out.append({
            "alert_id": r.alert_id, "date": day, "time": f"{as_of:%H:%M}", "as_of": as_of, "ticker": r.ticker, "dir": d,
            "minute": vm.get("minute_of_session"), "score": (m.get("jump") or {}).get("score", p.get("jump_score")),
            "day_pct": pm.get("ret_prev_close_pct", p.get("return_pct")), "move": pm.get("move_pct"),
            "vwap_dist": pm.get("dist_vwap_pct"), "vol_mult": vm.get("volume_multiple", p.get("volume_multiple")),
            "rec5": (vm.get("recent_multiples") or {}).get("5"), "mkt": dec.get("market_ret_pct"),
            "sect": dec.get("sector_ret_pct"), "share_co": dec.get("share_company"),
            "atr_pct": (atr / price * 100) if (atr and price) else np.nan, "adv_cr": dl.get("adv_value_cr"),
            "catalyst_status": r.catalyst_status, "catalyst_category": cat.get("category"),
            "catalyst_conf": cat.get("confidence"), "catalyst_tone": tone,
            "tone_aligned": (np.nan if tone == 0 else int(tone == d)),
            "high_volume": int((vm.get("volume_multiple") or 0) >= A.HIGH_VOLUME),
        })
    return pd.DataFrame(out)


class Bars:
    """One day of minute bars per stock: practice-app cache first, then Kite historical API."""

    def __init__(self, cfg, day: str):
        self.cfg, self.day, self.kite, self.imap, self.msg = cfg, day, None, None, ""
        self.cache_dir = cfg.resolve_path(f"data/practice/bars/{day}")

    def _kite(self):
        if self.kite is None and not self.msg:
            api_key = os.environ.get("KITE_API_KEY", "").strip()
            token = TokenStore(self.cfg.resolve_path(self.cfg.market_data.kite.token_file)).load()
            if not api_key or not token:
                self.msg = "Kite login nahi mila (scanner_kite.ps1 roz login karta hai)"
                return None
            from kiteconnect import KiteConnect
            self.kite = KiteConnect(api_key=api_key, timeout=20)
            self.kite.set_access_token(token)
            self.imap = InstrumentMap.load(self.kite, self.cfg.resolve_path("data"), pd.Timestamp.now(tz=IST).date())
        return self.kite

    def get(self, t: str):
        f = Path(self.cache_dir) / f"{t}.csv"
        if f.exists():
            try:
                d = pd.read_csv(f, index_col=0)
                d.index = pd.DatetimeIndex(pd.to_datetime(d.index, utc=True)).tz_convert(IST)
                if len(d) > 300:
                    return d
            except Exception:
                pass
        k = self._kite()
        if k is None:
            return None
        tok = self.imap.token(t)
        if tok is None:
            return None
        for attempt in range(3):
            try:
                rows = k.historical_data(tok, f"{self.day} 09:15:00", f"{self.day} 15:30:00", "minute")
                time.sleep(0.36)                                  # Kite historical: 3 requests / second
                break
            except Exception as exc:
                if attempt == 2:
                    self.msg = f"Kite history fail: {exc}"
                    return None
                time.sleep(1.5)
        if not rows:
            return None
        d = pd.DataFrame(rows)
        idx = pd.DatetimeIndex(pd.to_datetime(d.pop("date")))
        d.index = idx.tz_localize(IST) if idx.tz is None else idx.tz_convert(IST)
        return d[["open", "high", "low", "close", "volume"]]


def early_before(cfg, day: str, df: pd.DataFrame) -> pd.Series:
    f = cfg.resolve_path(f"data/kite_alerts/early_{day}.csv")
    if not Path(f).exists() or df.empty:
        return pd.Series(0, index=df.index)
    e = pd.read_csv(f)
    first = e.groupby(["ticker", "dir"])["time"].min()
    def hit(r):
        k = (r["ticker"], "UP" if r["dir"] > 0 else "DN")
        return int(k in first.index and first[k][11:16] <= r["time"])
    return df.apply(hit, axis=1)


def stats(v: pd.Series) -> str:
    v = v.dropna()
    if v.empty:
        return "n=0"
    return f"n={len(v)}  win {(v > 0).mean() * 100:.0f}%  avg {v.mean():+.2f}%  median {v.median():+.2f}%"


def summary(led: pd.DataFrame, day: str = None):
    print("\n" + "=" * 96)
    print(f"  ALERT LEDGER  ·  {led['date'].nunique()} live days  ·  {len(led)} alerts  (research - no signals)")
    print("=" * 96)
    for title, part in ([("AAJ", led[led["date"] == day])] if day else []) + [("SAB DIN", led)]:
        if part.empty:
            continue
        print(f"\n  {title} ({len(part)} alerts)")
        print(f"    Alert pe entry, 60 min baad      : {stats(part['r60'])}")
        print(f"    Alert pe entry, close tak        : {stats(part['r_close'])}")
        hv = part[part["high_volume"] == 1]
        print(f"    HIGH-VOLUME (>= {A.HIGH_VOLUME:g}x) alerts: {len(hv)}")
        if RULE in part:
            print(f"    Candidate rule [5-min breakout + 0.5 ATR stop + trail 0.3 ATR] on high-volume: "
                  f"{stats(hv[RULE])}")
            print(f"       (back-test reference: n={BT_REF['n']} win {BT_REF['win'] * 100:.0f}% avg {BT_REF['mean']:+.2f}%)")
            print(f"    Same rule on all other alerts   : {stats(part[part['high_volume'] == 0][RULE])}")
        for title, col, sel, ref in CANDIDATES:
            if col in part:
                sub = part[[bool(sel(r)) for r in part.to_dict("records")]]
                print(f"    {title}: {stats(sub[col])}   (back-test: {ref})")
        for name, mask in (("catalyst HIGH/MED", part["catalyst_status"].isin(["HIGH", "MEDIUM"])),
                           ("no catalyst", part["catalyst_status"] == "NONE_FOUND"),
                           ("tone matches move", part["tone_aligned"] == 1),
                           ("tone against move", part["tone_aligned"] == 0),
                           ("early warning came first", part.get("early_first", pd.Series(0, index=part.index)) == 1)):
            print(f"    {name:32s}: r60 {stats(part[mask]['r60'])}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=date.today().isoformat())
    ap.add_argument("--db", default="data/kite.db")
    ap.add_argument("--out", default="data/ledger/alert_ledger.csv")
    ap.add_argument("--summary", action="store_true")
    ap.add_argument("--since", default=None, help="back-fill all days with alerts from this date on")
    a = ap.parse_args()
    if a.since:
        cfg = load_config()
        con = sqlite3.connect(Path(cfg.resolve_path(a.db)).resolve().as_uri() + "?mode=ro", uri=True)
        days = [r[0] for r in con.execute("SELECT DISTINCT trade_date FROM alerts WHERE trade_date >= ? "
                                          "ORDER BY trade_date", (a.since,))]
        con.close()
        print(f"Back-fill: {len(days)} din ({', '.join(days)})")
        for d in days:
            run_day(cfg, d, a.db, a.out, show=False)
        led = pd.read_csv(cfg.resolve_path(a.out))
        return summary(led)
    cfg = load_config()
    if a.summary:
        out = cfg.resolve_path(a.out)
        if not Path(out).exists():
            sys.exit("Ledger abhi khaali hai.")
        return summary(pd.read_csv(out))
    run_day(cfg, a.date, a.db, a.out)


def run_day(cfg, day: str, db: str, out_file: str, show: bool = True):
    out = cfg.resolve_path(out_file)
    old = pd.read_csv(out) if Path(out).exists() else pd.DataFrame()
    dbp = cfg.resolve_path(db)
    if not Path(dbp).exists():
        sys.exit(f"{dbp} nahi mila")
    df = load_alerts(dbp, day)
    if df.empty:
        print(f"{day}: koi alert nahi.")
        return summary(old) if (show and not old.empty) else None
    df["early_first"] = early_before(cfg, day, df)
    bars = Bars(cfg, day)
    res, miss = [], []
    for i, r in df.iterrows():
        b = bars.get(r["ticker"])
        if b is None or b.empty:
            miss.append(r["ticker"])
            res.append({})
            continue
        res.append(A.outcomes(b, r["as_of"], int(r["dir"]), float(r["atr_pct"]) if r["atr_pct"] == r["atr_pct"] else 2.0))
        if (i + 1) % 20 == 0:
            print(f"   {i + 1}/{len(df)} ...")
    df = pd.concat([df.reset_index(drop=True), pd.DataFrame(res)], axis=1).drop(columns=["as_of"])
    if miss:
        print(f"   bars nahi mile ({len(miss)}): {', '.join(miss[:10])}  {bars.msg}")
    if not old.empty:
        old = old[old["date"] != day]
    led = pd.concat([old, df], ignore_index=True).sort_values(["date", "time"])
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(out) + ".tmp")
    led.to_csv(tmp, index=False)
    os.replace(tmp, out)
    print(f"Ledger updated: {out}  ({len(df)} alerts of {day}; total {len(led)})")
    if show:
        summary(led, day)


if __name__ == "__main__":
    main()
