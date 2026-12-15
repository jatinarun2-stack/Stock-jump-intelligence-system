"""Back-test of EARLY-warning style triggers on downloaded 1-minute history.

Trigger at the close of minute m: price moved >= MOVE% over the last W minutes AND the volume of
those W minutes is >= VOL x normal for that time of day (profile = median of the previous 20 days,
same floor as live: a quarter of an average minute). Entry = open of the next minute.

  python scripts/backtest_early.py --data data/history_csv --out data/backtest/early_signals.csv
"""
import argparse
import glob
import os

import numpy as np
import pandas as pd

COST = 0.10
N = 375


def load(path):
    d = pd.read_csv(path)
    ts = pd.to_datetime(d.pop("timestamp"))
    d["day"] = ts.dt.strftime("%Y-%m-%d")
    d["m"] = (ts.dt.hour * 60 + ts.dt.minute) - (9 * 60 + 15)
    return d[(d["m"] >= 0) & (d["m"] < N)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--start", default="2026-08-19")
    ap.add_argument("--windows", default="3,5")
    ap.add_argument("--min_move", type=float, default=1.0)
    ap.add_argument("--min_vol", type=float, default=2.0)
    a = ap.parse_args()
    wins = [int(x) for x in a.windows.split(",")]
    rows = []
    files = sorted(glob.glob(os.path.join(a.data, "intraday", "*.csv")))
    for f in files:
        t = os.path.basename(f)[:-4]
        if t.startswith("NIFTY"):
            continue
        d = load(f)
        days = sorted(d["day"].unique())
        V = np.full((len(days), N), np.nan)
        O = np.full((len(days), N), np.nan)
        H, L, C = V.copy(), V.copy(), V.copy()
        for i, (day, g) in enumerate(d.groupby("day", sort=True)):
            m = g["m"].values
            V[i, m], O[i, m], H[i, m], L[i, m], C[i, m] = g["volume"], g["open"], g["high"], g["low"], g["close"]
        for i, day in enumerate(days):
            if day < a.start or i < 20:
                continue
            past = np.nan_to_num(V[i - 20:i])
            prof = pd.Series(np.median(past, axis=0)).rolling(15, center=True, min_periods=1).mean().values
            avg_min = past.sum(axis=1).mean() / N
            prof = np.maximum(prof, 0.25 * avg_min)
            c, v = C[i], np.nan_to_num(V[i])
            last_sig = {}
            for w in wins:
                for m in range(max(w, 2), 365):              # 09:17 .. 15:20
                    if np.isnan(c[m]) or np.isnan(c[m - w]) or m + 1 >= N or np.isnan(O[i, m + 1]):
                        continue
                    mv = (c[m] / c[m - w] - 1) * 100
                    if abs(mv) < a.min_move:
                        continue
                    vm = v[m - w + 1:m + 1].sum() / (prof[m - w + 1:m + 1].sum() or 1)
                    if vm < a.min_vol:
                        continue
                    dr = 1 if mv > 0 else -1
                    key = (w, dr)
                    if key in last_sig and m - last_sig[key] < 15:
                        continue
                    last_sig[key] = m
                    e = O[i, m + 1]
                    r = {"ticker": t, "date": day, "minute": m, "w": w, "dir": dr, "move": mv, "vol_mult": vm,
                         "day_pct": (c[m] / C[i - 1][~np.isnan(C[i - 1])][-1] - 1) * 100
                         if np.any(~np.isnan(C[i - 1])) else np.nan}
                    for h in (5, 15, 30, 60):
                        j = min(N - 1, m + h)
                        seg = c[m + 1:j + 1]
                        seg = seg[~np.isnan(seg)]
                        r[f"r{h}"] = dr * (seg[-1] / e - 1) * 100 - COST if len(seg) else np.nan
                    hi = np.nanmax(H[i, m + 1:min(N, m + 61)])
                    lo = np.nanmin(L[i, m + 1:min(N, m + 61)])
                    r["mfe60"] = (hi / e - 1) * 100 if dr > 0 else (1 - lo / e) * 100
                    r["mae60"] = (lo / e - 1) * 100 if dr > 0 else (1 - hi / e) * 100
                    rows.append(r)
    out = pd.DataFrame(rows)
    out.to_csv(a.out, index=False)
    print(f"{len(out)} signals -> {a.out}")


if __name__ == "__main__":
    main()
