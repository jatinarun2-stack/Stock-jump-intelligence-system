"""STRATEGY LAB - test a library of swing strategies on daily data, institutional style.

  python scripts/strategy_lab.py                       # uses data/history/daily_long (else data/history/daily)
  python scripts/strategy_lab.py --data data/history/daily --split 0.6

What it does for every strategy x parameter set:
  * portfolio simulation on daily bars (signal at the close, trade next open, costs, slots, stops)
  * the SAME numbers for the design period (first 60%) and the untouched test period (last 40%)
  * Sharpe / CAGR / max drawdown / win% / profit factor / beta to Nifty / trades per year
  * a 'luck bar': the Sharpe the best of N random strategies would reach by chance
Writes data/lab/lab_results_<date>.csv and lab_report_<date>.txt. Research only - no orders, no signals.
"""
import _bootstrap  # noqa: F401
import argparse
import itertools
import warnings
import sys
import time
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from app.config import load_config
from app.lab import engine as E
from app.lab import strategies as S
from app.scanner import load_universe

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def fno_set(cfg):
    fs = sorted(Path(cfg.resolve_path("data")).glob("kite_instruments_NFO_*.csv"))
    if not fs:
        return None
    d = pd.read_csv(fs[-1])
    return set(d.loc[d["instrument_type"] == "FUT", "name"].astype(str))


def grid(**kw):
    keys = list(kw)
    for vals in itertools.product(*kw.values()):
        yield dict(zip(keys, vals))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--split", type=float, default=0.6, help="share of days used for design")
    ap.add_argument("--slots", type=int, default=10)
    ap.add_argument("--only", default=None, help="run only strategies whose name contains this")
    a = ap.parse_args()
    warnings.filterwarnings("ignore")
    cfg = load_config()
    folder = Path(cfg.resolve_path(a.data)) if a.data else None
    if folder is None:
        long_ = Path(cfg.resolve_path("data/history/daily_long"))
        folder = long_ if long_.exists() and any(long_.glob("*.csv.gz")) else Path(cfg.resolve_path("data/history/daily"))
    uni = load_universe(cfg)
    t0 = time.time()
    p = E.load_panel(folder, set(uni["ticker"]))
    sector = dict(zip(uni["ticker"], uni["sector"]))
    fno = fno_set(cfg)
    dates = p.dates
    split = dates[int(len(dates) * a.split)]
    years = len(dates) / E.TRADING_DAYS
    print(f"data: {folder}  ·  {p.close.shape[1]} stocks  ·  {dates[0]:%d-%b-%Y} -> {dates[-1]:%d-%b-%Y} "
          f"({years:.1f} years)  ·  design < {split:%d-%b-%Y} <= test  ·  F&O list: "
          f"{len(fno) if fno else 'not found (shorts allowed for all - optimistic)'}")

    configs = []
    configs += [("jump_drift LONG", S.jump_drift, dict(c, side=1), "events")
                for c in grid(z=[2.5, 3.0], vol_mult=[2.0, 3.0], hold=[3, 5, 10], stop_atr=[0.0, 2.0])]
    configs += [("jump_drift SHORT (futures)", S.jump_drift, dict(c, side=-1), "events")
                for c in grid(z=[2.5, 3.0], vol_mult=[2.0, 3.0], hold=[3, 5, 10], stop_atr=[0.0, 2.0])]
    configs += [("jump_reversal", S.jump_reversal, c, "events")
                for c in grid(z=[2.5, 3.0], max_vol_mult=[1.5, 2.0], hold=[2, 3, 5])]
    configs += [("st_reversal", S.st_reversal, c, "events")
                for c in grid(lookback=[5, 10], hold=[5, 10], above_200=[True, False])]
    configs += [("breakout_52w", S.breakout_52w, c, "events") for c in grid(vol_mult=[1.5, 2.0, 3.0], stop_atr=[2.0, 3.0])]
    configs += [("xs_momentum", S.xs_momentum, c, "weights") for c in grid(top=[10, 20, 30], market_filter=[True, False])]
    configs += [("low_vol", S.low_vol, c, "weights") for c in grid(top=[20, 30])]
    configs += [("pairs (futures)", S.pairs, c, "pairs") for c in grid(entry_z=[2.0, 2.5], min_corr=[0.7, 0.8])]
    fut_dir = Path(cfg.resolve_path("data/history/fut_daily"))
    fut = S.load_futures(fut_dir) if fut_dir.exists() else {}
    if fut:
        print(f"futures with open interest: {len(fut)}")
        for kind in ("long_buildup", "short_buildup", "short_covering"):
            configs += [(f"futures OI {kind}", S.oi_buildup, dict(c, fut=fut, kind=kind), "events")
                        for c in grid(min_move_z=[1.5, 2.0], min_oi_chg=[5.0, 10.0], hold=[3, 5, 10])]
    if a.only:
        configs = [c for c in configs if a.only.lower() in c[0].lower()]

    rows = []
    bench_r = p.bench.pct_change().dropna() if p.bench is not None else None
    if bench_r is not None:
        bm = E.split_metrics(bench_r, split)
        rows.append({"strategy": "BENCHMARK Nifty 50 buy & hold", "params": "", **{f"tr_{k}": v for k, v in bm["train"].items()},
                     **{f"te_{k}": v for k, v in bm["test"].items()}})
    ew = p.close.pct_change().mean(axis=1).dropna()
    em = E.split_metrics(ew, split)
    rows.append({"strategy": "BENCHMARK equal-weight universe", "params": "", **{f"tr_{k}": v for k, v in em["train"].items()},
                 **{f"te_{k}": v for k, v in em["test"].items()}})
    for k, (name, fn, params, kind) in enumerate(configs, 1):
        try:
            if kind == "events":
                sigs = fn(p, **params)
                trades, eq = E.run_events(p, sigs, slots=a.slots, shorts_allowed=fno)
                r = eq.pct_change().fillna(0.0)
            elif kind == "weights":
                w = fn(p, **params)
                if w.empty:
                    continue
                r, _ = E.run_weights(p, w)
                trades = None
            else:
                trades, r = fn(p, sector, allowed=fno, **params)
            sm = E.split_metrics(r, split, p.bench, trades)
        except Exception as exc:
            print(f"   {name} {params}: failed {exc!r}")
            continue
        rows.append({"strategy": name, "params": ", ".join(f"{k_}={v}" for k_, v in params.items()
                                                           if k_ not in ("side", "fut", "kind")),
                     **{f"tr_{k_}": v for k_, v in sm["train"].items()},
                     **{f"te_{k_}": v for k_, v in sm["test"].items()}})
        if k % 10 == 0:
            print(f"   {k}/{len(configs)} configs ({time.time() - t0:.0f}s)")
    res = pd.DataFrame(rows)
    out = Path(cfg.resolve_path("data/lab"))
    out.mkdir(parents=True, exist_ok=True)
    stamp = date.today().isoformat()
    res.to_csv(out / f"lab_results_{stamp}.csv", index=False)

    luck_tr = E.deflated_sharpe_note(len(configs), years * a.split)
    lines = [f"STRATEGY LAB {stamp}  ·  {p.close.shape[1]} stocks  ·  {dates[0]:%d-%b-%Y} -> {dates[-1]:%d-%b-%Y}",
             f"design < {split:%d-%b-%Y} <= test  ·  {len(configs)} configurations  ·  'luck bar': the best of "
             f"{len(configs)} random strategies reaches Sharpe ~{luck_tr} in the design period by chance",
             "Costs: long 0.30%, short (futures) 0.15% per round trip incl. slippage. Research only.", ""]
    show = ["tr_Sharpe", "tr_CAGR%", "tr_maxDD%", "tr_win%", "tr_trades", "te_Sharpe", "te_CAGR%", "te_maxDD%",
            "te_win%", "te_trades", "te_beta"]
    show = [c for c in show if c in res]
    pd.set_option("display.width", 250)
    pd.set_option("display.max_colwidth", 60)
    for name, g in res.groupby("strategy", sort=False):
        g = g.sort_values("tr_Sharpe", ascending=False) if "tr_Sharpe" in g else g
        lines.append(f"--- {name}  (best 3 by design-period Sharpe; test = untouched)")
        lines.append(g[["params"] + show].head(3).to_string(index=False))
        lines.append("")
    passed = res[(res.get("tr_Sharpe", 0) > max(luck_tr, 0.5)) & (res.get("te_Sharpe", 0) > 0.5)
                 & ~res["strategy"].str.startswith("BENCHMARK")]
    lines.append("=== PASSED (design Sharpe above the luck bar AND test Sharpe > 0.5) ===")
    lines.append(passed[["strategy", "params"] + show].to_string(index=False) if len(passed) else "none")
    txt = "\n".join(lines)
    (out / f"lab_report_{stamp}.txt").write_text(txt, encoding="utf-8")
    print("\n" + txt)
    print(f"\nSaved: {out / f'lab_results_{stamp}.csv'}  and  lab_report_{stamp}.txt  ({time.time() - t0:.0f}s)")


if __name__ == "__main__":
    main()
