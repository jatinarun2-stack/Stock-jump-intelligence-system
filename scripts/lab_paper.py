"""LAB PAPER BOOK - forward (paper) test of the Strategy Lab combo, from a fixed start day onwards.

  python scripts/lab_paper.py                  # update the book with the newest daily data
  python scripts/lab_paper.py --capital 1000000
  python scripts/lab_paper.py --restart        # start a new book from today (old one is kept in history)

The book = 3 sleeves, 1/3 of capital each (the combo that passed the 6-year Lab test, 05-Nov-2026):
  1. momentum      top 20 by 12-1 month return, monthly, only while Nifty > its 200-day average
  2. OI short      futures short build-up (price down >= 1.5 sigma and OI up >= 10%), hold 5 days, 2 ATR stop
  3. jump reversal fall >= 3 sigma on LOW volume (<= 1.5x) -> long, hold 5 days, 2 ATR stop
It is recomputed every evening from the start day with exactly the back-test engine (signals at the close,
paper fills at the next open, costs, stops), so the forward record cannot drift from the tested rules.
Data: data/history/daily_long + fut_daily (lab_download.py updates them; report.ps1 runs both).
Writes data/lab/paper_book.json (start day), paper_equity.csv, paper_report_<date>.txt.
PAPER ONLY - no orders, and nothing here is a buy/sell recommendation.
"""
import _bootstrap  # noqa: F401
import argparse
import json
import sys
import warnings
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

SLEEVES = ("momentum", "OI short", "jump reversal")


def fno_set(cfg):
    fs = sorted(Path(cfg.resolve_path("data")).glob("kite_instruments_NFO_*.csv"))
    if not fs:
        return None
    d = pd.read_csv(fs[-1])
    return set(d.loc[d["instrument_type"] == "FUT", "name"].astype(str))


def build(p: E.Panel, fut, fno, start: pd.Timestamp):
    """Sleeve returns from `start` (first possible fills the next session), open positions, closed trades."""
    after = p.dates[p.dates >= start]
    if len(after) == 0:
        return None
    d0 = after[0]
    out = {}
    # 1. momentum - rebalanced at the start day and every month end after it
    w = S.xs_momentum(p, top=20, market_filter=True, extra_dates=[d0])
    w = w[w.index >= d0]
    r_mom, _ = E.run_weights(p, w) if len(w) else (pd.Series(0.0, index=p.dates[1:]), 0)
    last_w = w.iloc[-1] if len(w) else pd.Series(dtype=float)
    held = last_w[last_w > 0]
    # last rebalance trades at the open after its signal day - not yet filled if that is in the future
    if len(w) and w.index[-1] == p.dates[-1]:
        prev = w.iloc[-2] if len(w) > 1 else pd.Series(dtype=float)
        held = prev[prev > 0] if len(prev) else held.iloc[0:0]
    mom_pos = pd.DataFrame({"ticker": held.index, "side": 1, "weight%": (held.values * 100).round(1)})
    if len(mom_pos):
        mom_pos["last"] = [float(p.close[t].iloc[-1]) for t in mom_pos["ticker"]]
    out["momentum"] = (r_mom[r_mom.index >= d0], mom_pos, pd.DataFrame())

    # 2 + 3. event sleeves - only signals from the start day on
    for name, sigs in (("OI short", S.oi_buildup(p, fut, min_move_z=1.5, min_oi_chg=10.0, hold=5, stop_atr=2.0,
                                                  kind="short_buildup")),
                       ("jump reversal", S.jump_reversal(p, z=3.0, max_vol_mult=1.5, hold=5, stop_atr=2.0))):
        sigs = [s for s in sigs if s.date >= d0]
        trades, eq, opn = E.run_events(p, sigs, slots=10, shorts_allowed=fno, return_open=True)
        r = eq.pct_change().fillna(0.0)
        out[name] = (r[r.index >= d0], opn, trades)
    return d0, out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--capital", type=float, default=None, help="paper capital in Rs. (default 10,00,000)")
    ap.add_argument("--restart", action="store_true")
    a = ap.parse_args()
    warnings.filterwarnings("ignore")
    cfg = load_config()
    lab = Path(cfg.resolve_path("data/lab"))
    lab.mkdir(parents=True, exist_ok=True)
    book_f = lab / "paper_book.json"
    book = json.loads(book_f.read_text(encoding="utf-8")) if book_f.exists() else {}
    if a.restart and book:
        book.setdefault("history", []).append({k: v for k, v in book.items() if k != "history"})
        book.pop("start", None)
    if "start" not in book:
        book["start"] = date.today().isoformat()
        book["created"] = pd.Timestamp.now().isoformat(timespec="seconds")
    if a.capital:
        book["capital"] = a.capital
    book.setdefault("capital", 1_000_000.0)
    book_f.write_text(json.dumps(book, indent=2), encoding="utf-8")

    data = Path(cfg.resolve_path("data/history/daily_long"))
    if not any(data.glob("*.csv.gz")):
        sys.exit("data/history/daily_long khaali hai - pehle lab_download.ps1 chalao")
    uni = load_universe(cfg)
    p = E.load_panel(data, set(uni["ticker"]))
    fut = S.load_futures(cfg.resolve_path("data/history/fut_daily"))
    fno = fno_set(cfg)
    start = pd.Timestamp(book["start"])
    res = build(p, fut, fno, start)
    last = p.dates[-1]
    cap = float(book["capital"])
    lines = [f"LAB PAPER BOOK  ·  start {start:%d-%b-%Y}  ·  data till {last:%d-%b-%Y}  ·  paper capital Rs.{cap:,.0f}",
             "PAPER ONLY - koi order nahi, koi buy/sell salah nahi. Rules 6-saal ke Lab test se tay hain, badle nahi jaate.", ""]
    if res is None or len(res[1]["momentum"][0]) == 0:
        lines.append(f"Book {start:%d-%b-%Y} se shuru hoga - pehli paper fills agle trading din ke open par. "
                     "Kal shaam dobara chalao.")
        txt = "\n".join(lines)
        print(txt)
        (lab / f"paper_report_{last:%Y-%m-%d}.txt").write_text(txt, encoding="utf-8")
        return
    d0, out = res
    R = pd.DataFrame({k: v[0] for k, v in out.items()}).fillna(0.0)
    R["BOOK"] = R[list(SLEEVES)].mean(axis=1)
    nifty = p.bench.pct_change().reindex(R.index).fillna(0.0) if p.bench is not None else None
    eq = cap * (1 + R["BOOK"]).cumprod()
    hist = pd.DataFrame({"date": R.index.strftime("%Y-%m-%d"), "equity": eq.round(0).values,
                         **{f"{k}_ret%": (R[k] * 100).round(3).values for k in list(SLEEVES) + ["BOOK"]},
                         "nifty_ret%": ((nifty * 100).round(3).values if nifty is not None else np.nan)})
    hist.to_csv(lab / "paper_equity.csv", index=False)

    def tot(s):
        return ((1 + s).prod() - 1) * 100

    lines.append(f"Book value: Rs.{eq.iloc[-1]:,.0f}  ({tot(R['BOOK']):+.2f}% since start)  ·  aaj {R['BOOK'].iloc[-1] * 100:+.2f}%"
                 + (f"  ·  Nifty since start {tot(nifty):+.2f}%" if nifty is not None else ""))
    dd = (eq / eq.cummax() - 1).min() * 100
    lines.append(f"Max drawdown so far: {dd:.2f}%  ·  trading days: {len(R)}")
    lines.append("")
    for k in SLEEVES:
        r, opn, trades = out[k]
        ntr = len(trades) if trades is not None else 0
        win = f", closed {ntr} (win {int((trades['ret'] > 0).mean() * 100)}%)" if ntr else ""
        lines.append(f"[{k}]  since start {tot(R[k]):+.2f}%  ·  aaj {R[k].iloc[-1] * 100:+.2f}%  ·  open {len(opn)}{win}")
        if len(opn):
            cols = [c for c in ("ticker", "side", "weight%", "entry_date", "entry", "last", "days", "open_ret%") if c in opn]
            o = opn[cols].copy()
            if "entry_date" in o:
                o["entry_date"] = pd.to_datetime(o["entry_date"]).dt.strftime("%d-%b")
            o["side"] = o["side"].map({1: "LONG", -1: "SHORT(fut)"})
            lines += ["   " + x for x in o.to_string(index=False).splitlines()]
        lines.append("")
    txt = "\n".join(lines)
    print(txt)
    (lab / f"paper_report_{last:%Y-%m-%d}.txt").write_text(txt, encoding="utf-8")
    print(f"Saved: {lab / 'paper_equity.csv'}  and  paper_report_{last:%Y-%m-%d}.txt")


if __name__ == "__main__":
    main()
