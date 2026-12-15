"""Step 3: what happened AFTER each back-test alert.

  python scripts/backtest_outcomes.py --dbs data/backtest/bt_*.db --data data/history_csv --out data/backtest/alerts_outcomes.csv

Entry = open of the first minute after the alert (the alert prints when that bar closes).
Returns are in the alert's direction (+ = the move continued), after a round-trip cost.
"""
import _bootstrap  # noqa: F401
import argparse
import glob
import json
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

COST_PCT = 0.10          # intraday round trip: brokerage + STT + exchange + a little slippage
HORIZONS = (5, 15, 30, 60)


def load_bars(data: Path, t: str, cache={}):
    if t not in cache:
        p = data / "intraday" / f"{t}.csv"
        if not p.exists():
            cache[t] = None
        else:
            d = pd.read_csv(p)
            d.index = pd.DatetimeIndex(pd.to_datetime(d.pop("timestamp"))).tz_convert("Asia/Kolkata")
            cache[t] = d
    return cache[t]


def load_daily(data: Path, t: str, cache={}):
    if t not in cache:
        p = data / "daily" / f"{t}.csv"
        cache[t] = pd.read_csv(p, index_col="date") if p.exists() else None
    return cache[t]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dbs", nargs="+", required=True)
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    data = Path(a.data)
    rows = []
    files = sorted({f for g in a.dbs for f in glob.glob(g)})
    for f in files:
        con = sqlite3.connect(f)
        for aid, t, d, payload in con.execute("SELECT alert_id, ticker, trade_date, payload FROM alerts"):
            p = json.loads(payload)
            first = con.execute("SELECT as_of, metrics FROM detections WHERE ticker=? AND status='alert' "
                                "AND as_of >= ? ORDER BY as_of LIMIT 1",
                                (t, str(p["timing"]["first_detected"])[:19].replace("T", " "))).fetchone()
            if not first:
                continue
            m = json.loads(first[1])
            pm, vm, dec = m["price"], m["volume"], m.get("decomposition", {})
            dr = 1 if m.get("direction", 1) > 0 else -1
            as_of = pd.Timestamp(m["as_of"])
            bars = load_bars(data, t)
            if bars is None:
                continue
            day = bars[bars.index.normalize() == as_of.normalize()]
            after = day[day.index >= as_of]
            if after.empty:
                continue
            entry = float(after["open"].iloc[0])
            r = {"alert_id": aid, "ticker": t, "date": str(as_of.date()), "time": f"{as_of:%H:%M}", "dir": dr,
                 "minute": vm.get("minute_of_session"), "price": pm["price"], "entry": entry,
                 "day_pct": pm["ret_prev_close_pct"], "gap": pm.get("gap_pct"), "intraday": pm.get("intraday_ret_pct"),
                 "vwap_dist": pm.get("dist_vwap_pct"), "dist_high": pm.get("dist_high_pct"),
                 "dist_low": pm.get("dist_low_pct"), "atr_move": pm.get("atr_move"), "day_z": pm.get("day_z"),
                 "anchor": pm.get("anchor"), "move": pm.get("move_pct"),
                 **{f"w{k}": (pm.get("window_returns_pct") or {}).get(str(k), (pm.get("window_returns_pct") or {}).get(k))
                    for k in (1, 5, 15, 30, 60)},
                 "vol_mult": vm.get("volume_multiple"), "vol_z": vm.get("volume_z"),
                 "rec5": (vm.get("recent_multiples") or {}).get("5", (vm.get("recent_multiples") or {}).get(5)),
                 "rec15": (vm.get("recent_multiples") or {}).get("15", (vm.get("recent_multiples") or {}).get(15)),
                 "mkt": dec.get("market_ret_pct"), "sect": dec.get("sector_ret_pct"),
                 "share_co": dec.get("share_company"), "idio_z": dec.get("idio_z"),
                 "score": m["jump"]["score"], "adv_cr": m["daily"].get("adv_value_cr"),
                 "atr": m["daily"].get("atr"), "sigma_d": m["daily"].get("sigma_d"),
                 "grade": (p.get("quality") or {}).get("grade")}
            for h in HORIZONS:
                w = after[after.index < as_of + pd.Timedelta(minutes=h)]
                r[f"r{h}"] = dr * (float(w["close"].iloc[-1]) / entry - 1) * 100 - COST_PCT if len(w) else np.nan
            w60 = after[after.index < as_of + pd.Timedelta(minutes=60)]
            hi, lo = float(w60["high"].max()), float(w60["low"].min())
            r["mfe60"] = (hi / entry - 1) * 100 if dr > 0 else (1 - lo / entry) * 100
            r["mae60"] = (lo / entry - 1) * 100 if dr > 0 else (1 - hi / entry) * 100
            dly = load_daily(data, t)
            close = float(dly.loc[r["date"], "close"]) if dly is not None and r["date"] in dly.index \
                else float(day["close"].iloc[-1])
            r["r_close"] = dr * (close / entry - 1) * 100 - COST_PCT
            rows.append(r)
    df = pd.DataFrame(rows).sort_values(["date", "time"])
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(a.out, index=False)
    print(f"{len(df)} alerts from {df['date'].nunique()} days -> {a.out}")
    for c in ["r15", "r30", "r60", "r_close"]:
        v = df[c].dropna()
        print(f"  {c:8s}: median {v.median():+.2f}%  mean {v.mean():+.2f}%  positive {(v > 0).mean():.0%}")


if __name__ == "__main__":
    main()
