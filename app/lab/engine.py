"""Strategy Lab engine - daily bars, portfolio level, no look-ahead.

Conventions (deliberately conservative):
  * a signal uses data up to the CLOSE of day t; the trade is entered at the OPEN of day t+1
  * exits: after N days at the close, or at a stop (gap through the stop fills at the open)
  * costs per round trip: long cash delivery 0.30% (STT 0.1% x2, stamp, exchange, GST, slippage);
    short only through futures 0.15% (F&O stocks only) - both include ~0.05% slippage per side
  * portfolio: fixed number of slots, each slot = 1/slots of equity (no leverage); a signal is skipped
    when all slots are busy (first come, by signal strength)
Research only - no orders, no buy/sell signals.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional

import numpy as np
import pandas as pd

COST_LONG = 0.30
COST_SHORT = 0.15
TRADING_DAYS = 252


# --------------------------------------------------------------------------- data
@dataclass
class Panel:
    open: pd.DataFrame
    high: pd.DataFrame
    low: pd.DataFrame
    close: pd.DataFrame
    volume: pd.DataFrame
    meta: pd.DataFrame = field(default_factory=pd.DataFrame)      # ticker -> sector, fno ...
    bench: Optional[pd.Series] = None                             # benchmark close (NIFTY 50)

    @property
    def dates(self):
        return self.close.index

    def atr(self, n: int = 14) -> pd.DataFrame:
        pc = self.close.shift(1)
        tr = np.maximum(self.high - self.low, np.maximum((self.high - pc).abs(), (self.low - pc).abs()))
        return tr.rolling(n, min_periods=n).mean()


def load_panel(folder: Path, tickers: Optional[Iterable[str]] = None, bench: str = "NIFTY50",
               min_rows: int = 120) -> Panel:
    folder = Path(folder)
    frames = {}
    for f in sorted(folder.glob("*.csv.gz")):
        t = f.name[:-7]
        if tickers is not None and t not in tickers and t != bench:
            continue
        d = pd.read_csv(f)
        col = "ts" if "ts" in d.columns else d.columns[0]
        idx = pd.to_datetime(d.pop(col).astype(str).str[:10])
        d.index = pd.DatetimeIndex(idx)
        d = d[~d.index.duplicated(keep="last")].sort_index()
        if len(d) >= min_rows or t == bench:
            frames[t] = d
    b = frames.pop(bench, None)
    fields = {k: pd.DataFrame({t: d[k] for t, d in frames.items()}).sort_index()
              for k in ("open", "high", "low", "close", "volume")}
    if b is not None:
        bench_s = b["close"].reindex(fields["close"].index).ffill()
    else:
        bench_s = None
    return Panel(**fields, bench=bench_s)


# --------------------------------------------------------------------------- event back-test
@dataclass
class Signal:
    date: pd.Timestamp          # signal day (data up to its close)
    ticker: str
    side: int                   # +1 long, -1 short
    hold: int                   # max trading days
    stop_atr: float = 0.0       # 0 = no stop
    strength: float = 0.0       # ranking when slots are scarce
    exit_fn: Optional[Callable] = None   # optional custom exit: (panel, ticker, i_entry, i_now, side) -> bool


def run_events(panel: Panel, signals: List[Signal], slots: int = 10, shorts_allowed: Optional[set] = None,
               cost_long: float = COST_LONG, cost_short: float = COST_SHORT, return_open: bool = False):
    """Simulate a slot-based portfolio. Returns (trades DataFrame, daily equity Series)."""
    dates = panel.dates
    pos = {d: i for i, d in enumerate(dates)}
    O, H, L, C = (x.to_numpy(float) for x in (panel.open, panel.high, panel.low, panel.close))
    col = {t: j for j, t in enumerate(panel.close.columns)}
    atr = panel.atr().to_numpy(float)
    by_day: Dict[int, List[Signal]] = {}
    for s in signals:
        i = pos.get(s.date)
        if i is None or i + 1 >= len(dates) or s.ticker not in col:
            continue
        if s.side < 0 and shorts_allowed is not None and s.ticker not in shorts_allowed:
            continue
        by_day.setdefault(i + 1, []).append(s)          # entered next morning
    open_pos: List[dict] = []
    trades = []
    equity = np.ones(len(dates))
    eq = 1.0
    for i in range(len(dates)):
        # --- exits during day i
        day_pnl = 0.0
        still = []
        for p in open_pos:
            j, d = p["j"], p["side"]
            o, h, l, c = O[i, j], H[i, j], L[i, j], C[i, j]
            if np.isnan(c):
                still.append(p)
                continue
            exit_px, why = None, None
            if p["stop"] is not None:
                hit = (l <= p["stop"]) if d > 0 else (h >= p["stop"])
                if hit:
                    exit_px = o if ((o <= p["stop"]) if d > 0 else (o >= p["stop"])) else p["stop"]
                    why = "stop"
            if exit_px is None and (i - p["i0"] >= p["hold"] or
                                    (p["exit_fn"] is not None and p["exit_fn"](panel, p["ticker"], p["i0"], i, d))):
                exit_px, why = c, "time" if i - p["i0"] >= p["hold"] else "rule"
            mark = exit_px if exit_px is not None else c
            day_pnl += p["w"] * d * (mark / p["last"] - 1)
            p["last"] = mark
            if exit_px is not None:
                cost = (cost_long if d > 0 else cost_short) / 100
                day_pnl -= p["w"] * cost
                gross = d * (exit_px / p["entry"] - 1) * 100
                trades.append({"ticker": p["ticker"], "side": d, "signal": dates[p["i0"] - 1], "entry_date": dates[p["i0"]],
                               "exit_date": dates[i], "entry": p["entry"], "exit": exit_px, "days": i - p["i0"],
                               "ret": gross - (cost_long if d > 0 else cost_short), "why": why})
            else:
                still.append(p)
        open_pos = still
        # --- entries at the open of day i
        cands = sorted(by_day.get(i, []), key=lambda s: -s.strength)
        free = slots - len(open_pos)
        held = {p["ticker"] for p in open_pos}
        for s in cands:
            if free <= 0:
                break
            j = col[s.ticker]
            o = O[i, j]
            if s.ticker in held or np.isnan(o) or o <= 0:
                continue
            a = atr[i - 1, j]
            stop = (o - s.side * s.stop_atr * a) if (s.stop_atr and not np.isnan(a)) else None
            open_pos.append({"ticker": s.ticker, "j": j, "side": s.side, "entry": o, "last": o, "i0": i,
                             "hold": s.hold, "stop": stop, "w": 1.0 / slots, "exit_fn": s.exit_fn})
            held.add(s.ticker)
            free -= 1
            # entry day: stop can already hit after the open, otherwise mark at the close
            c, h, l = C[i, j], H[i, j], L[i, j]
            p = open_pos[-1]
            if stop is not None and ((l <= stop) if s.side > 0 else (h >= stop)):
                cost = (cost_long if s.side > 0 else cost_short) / 100
                day_pnl += (1.0 / slots) * (s.side * (stop / o - 1) - cost)
                trades.append({"ticker": s.ticker, "side": s.side, "signal": dates[i - 1], "entry_date": dates[i],
                               "exit_date": dates[i], "entry": o, "exit": stop, "days": 0,
                               "ret": s.side * (stop / o - 1) * 100 - cost * 100, "why": "stop"})
                open_pos.pop()
                held.discard(s.ticker)
                continue
            if not np.isnan(c):
                day_pnl += (1.0 / slots) * s.side * (c / o - 1)
                p["last"] = c
        eq *= (1 + day_pnl)
        equity[i] = eq
    if return_open:
        opened = [{"ticker": p["ticker"], "side": p["side"], "entry_date": dates[p["i0"]], "entry": p["entry"],
                   "last": p["last"], "days": len(dates) - 1 - p["i0"], "hold": p["hold"], "stop": p["stop"],
                   "open_ret%": round(p["side"] * (p["last"] / p["entry"] - 1) * 100, 2)} for p in open_pos]
        return pd.DataFrame(trades), pd.Series(equity, index=dates), pd.DataFrame(opened)
    return pd.DataFrame(trades), pd.Series(equity, index=dates)


# --------------------------------------------------------------------------- rebalance back-test
def run_weights(panel: Panel, weights: pd.DataFrame, cost_long: float = COST_LONG):
    """weights: rows = rebalance signal dates (data to that close), cols = tickers, values = target weight.
    Trades at the next open; daily returns close-to-close otherwise. Cost = turnover x half round trip."""
    C, O = panel.close, panel.open
    dates = panel.dates
    w_now = pd.Series(0.0, index=C.columns)
    target_at = {}
    for d, row in weights.iterrows():
        i = dates.get_loc(d)
        if i + 1 < len(dates):
            target_at[i + 1] = row.reindex(C.columns).fillna(0.0)
    rets = []
    turn = []
    for i in range(1, len(dates)):
        r_cc = (C.iloc[i] / C.iloc[i - 1] - 1).fillna(0.0)
        if i in target_at:
            new = target_at[i]
            r_co = (O.iloc[i] / C.iloc[i - 1] - 1).fillna(0.0)          # old book until the open
            r_oc = (C.iloc[i] / O.iloc[i] - 1).fillna(0.0)              # new book from the open
            t = (new - w_now).abs().sum()
            r = (w_now * r_co).sum() + (new * r_oc).sum() - t * cost_long / 200
            w_now = new
            turn.append(t)
        else:
            r = (w_now * r_cc).sum()
        rets.append(r)
    s = pd.Series(rets, index=dates[1:])
    return s, (np.mean(turn) if turn else 0.0)


# --------------------------------------------------------------------------- metrics
def metrics(daily_ret: pd.Series, bench: Optional[pd.Series] = None, trades: Optional[pd.DataFrame] = None) -> dict:
    r = daily_ret.dropna()
    if len(r) < 20:
        return {}
    eq = (1 + r).cumprod()
    years = len(r) / TRADING_DAYS
    cagr = eq.iloc[-1] ** (1 / years) - 1 if eq.iloc[-1] > 0 else -1
    vol = r.std() * math.sqrt(TRADING_DAYS)
    sharpe = (r.mean() * TRADING_DAYS) / vol if vol > 0 else np.nan
    dn = r[r < 0].std() * math.sqrt(TRADING_DAYS)
    sortino = (r.mean() * TRADING_DAYS) / dn if dn > 0 else np.nan
    dd = (eq / eq.cummax() - 1).min()
    out = {"CAGR%": round(cagr * 100, 1), "vol%": round(vol * 100, 1), "Sharpe": round(sharpe, 2),
           "Sortino": round(sortino, 2), "maxDD%": round(dd * 100, 1),
           "Calmar": round(cagr / -dd, 2) if dd < 0 else np.nan, "days": len(r),
           "exposure%": round((r != 0).mean() * 100)}
    if bench is not None:
        b = bench.pct_change().reindex(r.index).fillna(0)
        if b.var() > 0:
            out["beta"] = round(float(np.cov(r, b)[0, 1] / b.var()), 2)
            out["corr"] = round(float(np.corrcoef(r, b)[0, 1]), 2)
    if trades is not None and len(trades):
        t = trades["ret"]
        w, l = t[t > 0], t[t <= 0]
        out.update({"trades": len(t), "win%": round((t > 0).mean() * 100), "avg_trade%": round(t.mean(), 2),
                    "avg_win%": round(w.mean(), 2) if len(w) else 0, "avg_loss%": round(l.mean(), 2) if len(l) else 0,
                    "PF": round(w.sum() / -l.sum(), 2) if l.sum() < 0 else np.inf,
                    "trades/yr": round(len(t) / years)})
    return out


def split_metrics(daily_ret: pd.Series, split: pd.Timestamp, bench=None, trades=None) -> dict:
    """Same metrics for the design period (< split) and the untouched test period (>= split)."""
    res = {}
    for name, mask in (("train", daily_ret.index < split), ("test", daily_ret.index >= split)):
        tr = None
        if trades is not None and len(trades):
            tr = trades[(trades["entry_date"] < split) if name == "train" else (trades["entry_date"] >= split)]
        res[name] = metrics(daily_ret[mask], bench, tr)
    return res


def deflated_sharpe_note(n_configs: int, years: float) -> float:
    """Rough Sharpe that the BEST of n random configs reaches by luck (expected max of n normals / sqrt(T)).
    A strategy should clear this comfortably before it is taken seriously."""
    if n_configs <= 1 or years <= 0:
        return 0.0
    from statistics import NormalDist
    z = NormalDist().inv_cdf(1 - 1 / n_configs)
    return round(z / math.sqrt(years), 2)
