"""LAB PAPER BOOK - REALISTIC version: the same 3 sleeves, but only what a real account of this size can hold.

  python scripts/lab_paper_real.py                     # Rs.10 lakh, 1 lot per OI signal, margin 25%
  python scripts/lab_paper_real.py --capital 2500000   # try another account size
  python scripts/lab_paper_real.py --margin 30         # margin as % of the futures notional

Same start day and same signals as lab_paper.py (data/lab/paper_book.json), but in rupees:
  momentum      whole shares, Rs. capital/3 split over the top 20, monthly
  OI short      FUTURES in whole lots (lot size from Kite's NFO list), priced on the futures' own OHLC,
                margin = lot x price x margin%, a signal is SKIPPED when the free margin is not enough,
                closed at the expiry-day close at the latest (no carry across expiry), 2 ATR stop on the future
  jump reversal cash delivery, 10 slots, whole shares
The ideal book (lab_paper.py) is unchanged; this one shows how much of it a real account could follow.
Writes data/lab/real/real_equity.csv and real_report_<date>.txt. PAPER ONLY - no orders, no buy/sell advice.
"""
import _bootstrap  # noqa: F401
import argparse
import json
import sys
import warnings
from pathlib import Path

import pandas as pd

from app.config import load_config
from app.lab import engine as E
from app.lab import realistic as R
from app.lab import strategies as S
from app.scanner import load_universe

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

SLEEVES = ("momentum", "OI short", "jump reversal")


def lot_sizes(cfg):
    """(lot size per F&O stock, known expiry dates): data/lab/fno_lots.csv (lab_download writes it),
    else the newest kite_instruments_NFO_*.csv."""
    f = Path(cfg.resolve_path("data/lab/fno_lots.csv"))
    if f.exists():
        d = pd.read_csv(f)
    else:
        fs = sorted(Path(cfg.resolve_path("data")).glob("kite_instruments_NFO_*.csv"))
        if not fs:
            return {}, []
        d = pd.read_csv(fs[-1])
        d = d[d["instrument_type"] == "FUT"]
    exp = sorted(set(pd.to_datetime(d["expiry"]).dt.normalize())) if "expiry" in d else []
    d = d.sort_values("expiry").drop_duplicates("name") if "expiry" in d else d
    return {str(n): int(l) for n, l in zip(d["name"], d["lot_size"]) if pd.notna(l) and l > 0}, exp


def fmt(df: pd.DataFrame, cols) -> list:
    cols = [c for c in cols if c in df]
    o = df[cols].copy()
    for c in ("entry_date", "exit_date", "date"):
        if c in o:
            o[c] = pd.to_datetime(o[c]).dt.strftime("%d-%b")
    if "side" in o:
        o["side"] = o["side"].map({1: "LONG", -1: "SHORT(fut)"})
    return ["   " + x for x in o.to_string(index=False).splitlines()]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--capital", type=float, default=None, help="account size in Rs. (default 10,00,000)")
    ap.add_argument("--margin", type=float, default=25.0, help="futures margin as %% of notional (default 25)")
    ap.add_argument("--lots", type=int, default=1, help="lots per OI signal (default 1)")
    a = ap.parse_args()
    warnings.filterwarnings("ignore")
    cfg = load_config()
    lab = Path(cfg.resolve_path("data/lab"))
    out = lab / "real"
    out.mkdir(parents=True, exist_ok=True)
    book_f = lab / "paper_book.json"
    if not book_f.exists():
        sys.exit("data/lab/paper_book.json nahi mila - pehle lab_paper.ps1 chalao (start din wahi se aata hai)")
    book = json.loads(book_f.read_text(encoding="utf-8"))
    start = pd.Timestamp(book["start"])
    cap = float(a.capital or book.get("capital", 1_000_000.0))
    margin = a.margin / 100.0

    uni = load_universe(cfg)
    p = E.load_panel(cfg.resolve_path("data/history/daily_long"), set(uni["ticker"]))
    fut = S.load_futures(cfg.resolve_path("data/history/fut_daily"))
    lots, known_exp = lot_sizes(cfg)
    after = p.dates[p.dates >= start]
    last = p.dates[-1]
    head = [f"LAB PAPER BOOK - REALISTIC  ·  start {start:%d-%b-%Y}  ·  data till {last:%d-%b-%Y}  ·  "
            f"account Rs.{cap:,.0f}",
            f"Asli account ki seemayein: futures poore lot mein (1 lot/signal), margin {a.margin:g}% of notional, "
            f"expiry par band, shares poore number mein.",
            "PAPER ONLY - koi order nahi, koi buy/sell salah nahi.", ""]
    if len(after) < 2:
        txt = "\n".join(head + ["Book shuru hone ke baad abhi data kam hai - kal shaam dobara chalao."])
        print(txt)
        return
    d0 = after[0]
    sl = cap / 3.0

    w = S.xs_momentum(p, top=20, market_filter=True, extra_dates=[d0])
    w = w[w.index >= d0]
    eq_m, hold_m, _ = R.run_weights_rs(p, w, sl)

    sig_oi = [s for s in S.oi_buildup(p, fut, min_move_z=1.5, min_oi_chg=10.0, hold=5, stop_atr=2.0,
                                      kind="short_buildup") if s.date >= d0]
    fpx = R.futures_panel(fut, p.dates)
    tr_oi, eq_oi, op_oi, sk_oi = R.run_events_rs(fpx, sig_oi, sl, mode="lots", lot_size=lots, lots=a.lots,
                                                 margin_pct=margin, expiries=R.expiry_days(p.dates, known_exp),
                                                 fallback_atr=p.atr())
    sig_jr = [s for s in S.jump_reversal(p, z=3.0, max_vol_mult=1.5, hold=5, stop_atr=2.0) if s.date >= d0]
    tr_jr, eq_jr, op_jr, sk_jr = R.run_events_rs(p, sig_jr, sl, mode="cash", slots=10)

    EQ = pd.DataFrame({"momentum": eq_m, "OI short": eq_oi, "jump reversal": eq_jr}).loc[d0:].ffill().fillna(sl)
    EQ["BOOK"] = EQ.sum(axis=1)
    EQ.round(0).to_csv(out / "real_equity.csv", index_label="date")
    tot = EQ["BOOK"].iloc[-1]
    dd = (EQ["BOOK"] / EQ["BOOK"].cummax() - 1).min() * 100
    lines = head + [f"Book value: Rs.{tot:,.0f}  ({(tot / cap - 1) * 100:+.2f}% since start)  ·  "
                    f"max drawdown {dd:.2f}%  ·  trading days {len(EQ)}"]
    ideal = lab / "paper_equity.csv"
    if ideal.exists():
        try:
            ib = pd.read_csv(ideal)
            lines.append(f"Ideal (lab_paper) book isi din tak: {(ib['equity'].iloc[-1] / book.get('capital', cap) - 1) * 100:+.2f}%"
                         "  -> dono ka farak = asli account ki seemaon ka asar")
        except Exception:
            pass
    lines.append("")

    v = EQ["momentum"].iloc[-1]
    lines.append(f"[momentum]  Rs.{v:,.0f}  ({(v / sl - 1) * 100:+.2f}%)  ·  {len(hold_m)} stocks, poore shares")
    if len(hold_m):
        lines += fmt(hold_m, ["ticker", "qty", "last", "value_rs"])
    lines.append("")

    for name, eqx, trx, opx, skx in (("OI short", eq_oi, tr_oi, op_oi, sk_oi),
                                     ("jump reversal", eq_jr, tr_jr, op_jr, sk_jr)):
        v = EQ[name].iloc[-1]
        win = f", closed {len(trx)} (win {int((trx['pnl_rs'] > 0).mean() * 100)}%, Rs.{trx['pnl_rs'].sum():+,.0f})" \
            if len(trx) else ""
        lines.append(f"[{name}]  Rs.{v:,.0f}  ({(v / sl - 1) * 100:+.2f}%)  ·  open {len(opx)}{win}  ·  "
                     f"signals skipped {len(skx)}")
        if len(opx):
            lines.append("   khule:")
            lines += fmt(opx, ["ticker", "side", "lots", "qty", "entry_date", "entry", "last", "stop",
                               "notional_rs", "margin_rs", "pnl_rs", "open_ret%"])
        if len(trx):
            lines.append("   band hue:")
            lines += fmt(trx, ["ticker", "side", "lots", "qty", "entry_date", "exit_date", "entry", "exit", "why",
                               "pnl_rs", "ret%"])
        if len(skx):
            lines.append("   chhoot gaye (asli account mein mumkin nahi the):")
            lines += fmt(skx, ["date", "ticker", "why"])
        lines.append("")
    if not lots:
        lines.append("! lot size list nahi mili - lab_download.ps1 chalao (woh data\\lab\\fno_lots.csv banata hai)")
    txt = "\n".join(lines)
    print(txt)
    (out / f"real_report_{last:%Y-%m-%d}.txt").write_text(txt, encoding="utf-8")
    print(f"Saved: {out / 'real_equity.csv'}  and  real_report_{last:%Y-%m-%d}.txt")


if __name__ == "__main__":
    main()
