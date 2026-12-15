"""Step 4: how well does each quality rule separate good alerts from bad ones - and a walk-forward
search for better thresholds (rules picked on the OLDER days, judged on the NEWER days only).

  python scripts/backtest_grades.py --csv data/backtest/alerts_outcomes.csv
"""
import argparse
import itertools

import numpy as np
import pandas as pd

TARGETS = ("r30", "r60", "r_close")


def summary(df, mask, name, target="r60"):
    x = df.loc[mask, target].dropna()
    if not len(x):
        return {"group": name, "n": 0}
    return {"group": name, "n": len(x), "median": round(x.median(), 2), "mean": round(x.mean(), 2),
            "win": round((x > 0).mean(), 3), "mfe60": round(df.loc[mask, "mfe60"].median(), 2),
            "mae60": round(df.loc[mask, "mae60"].median(), 2)}


def features(df):
    d = df.copy()
    s = d["dir"]
    d["vwap_d"] = s * d["vwap_dist"]
    d["mkt_d"] = s * d["mkt"].fillna(0)
    d["sect_d"] = s * d["sect"].fillna(0)
    d["w15d"] = s * d["w15"]
    d["w60d"] = s * d["w60"]
    d["atr_ext"] = (s * d["atr_move"]).abs()
    d["with_day"] = np.sign(d["day_pct"]) == s
    return d


def rule_mask(d, p):
    t_ok = (d["minute"] > p["open_skip"]) & ~((d["minute"] > 165) & (d["minute"] <= 225) & p["skip_lunch"])
    if p["late_skip"]:
        t_ok &= d["minute"] <= p["late_skip"]
    pts = ((d["vwap_d"] >= p["vwap"]).astype(int) + (d["rec5"] >= p["rec5"]).astype(int)
           + (d["mkt_d"] > p["mkt"]).astype(int) + (d["atr_ext"] <= p["atr_max"]).astype(int))
    return t_ok & (d["vwap_d"] >= p["vwap"]) & (pts >= p["min_pts"])


GRID = {"open_skip": [0, 5, 15], "skip_lunch": [True, False], "late_skip": [0, 300],
        "vwap": [0.0, 0.5, 0.75, 1.0], "rec5": [5, 15, 30], "mkt": [-9, -0.45, 0.0],
        "atr_max": [99, 3.0, 2.0], "min_pts": [2, 3]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--target", default="r60", choices=TARGETS)
    ap.add_argument("--min_n", type=int, default=60)
    a = ap.parse_args()
    df = features(pd.read_csv(a.csv))
    days = sorted(df["date"].unique())
    cut = days[int(len(days) * 2 / 3)]
    train, test = df[df["date"] < cut], df[df["date"] >= cut]
    print(f"{len(df)} alerts, {len(days)} days; train {days[0]}..{cut} ({len(train)}), test {cut}..{days[-1]} ({len(test)})")
    for tgt in TARGETS:
        print(f"\n== current grade, outcome {tgt} ==")
        print(pd.DataFrame([summary(df, df["grade"] == g, g, tgt) for g in "ABC"] +
                           [summary(test, test["grade"] == g, "test " + g, tgt) for g in "ABC"]).to_string(index=False))
    # walk-forward search
    best = []
    keys = list(GRID)
    for vals in itertools.product(*GRID.values()):
        p = dict(zip(keys, vals))
        m = rule_mask(train, p)
        x = train.loc[m, a.target].dropna()
        if len(x) < a.min_n:
            continue
        best.append((x.mean(), x.median(), (x > 0).mean(), len(x), p))
    best.sort(key=lambda r: (-r[1], -r[0]))
    print(f"\n== top rules on TRAIN ({a.target}), then their TEST result ==")
    rows = []
    for mean, med, win, n, p in best[:10]:
        mt = rule_mask(test, p)
        y = test.loc[mt, a.target].dropna()
        rest = test.loc[~mt, a.target].dropna()
        rows.append({**p, "train_n": n, "train_med": round(med, 2), "train_win": round(win, 2),
                     "test_n": len(y), "test_med": round(y.median(), 2) if len(y) else None,
                     "test_win": round((y > 0).mean(), 2) if len(y) else None,
                     "test_rest_med": round(rest.median(), 2) if len(rest) else None})
    print(pd.DataFrame(rows).to_string(index=False))


if __name__ == "__main__":
    main()
