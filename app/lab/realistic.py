"""REALISTIC (rupee) version of the Lab paper book - what a real account of a given size could actually hold.

The Lab engine (engine.py) works in fractions: every trade gets 1/slots of the equity, any size is possible.
That is fine for judging a rule, but not for a real account:
  * a stock future can only be traded in whole LOTS (AMBER: 100 shares = ~Rs.6.3 lakh notional) and needs
    MARGIN (~20-30% of the notional) - a Rs.3.3 lakh sleeve can carry only 1-2 such lots, not 10 trades
  * a future EXPIRES (last Tuesday of the month, earlier if that is a holiday) - a position cannot simply
    be carried across it
  * cash shares come in whole numbers - Rs.16,000 buys 1 share of a Rs.14,000 stock
This module replays the SAME signals with those constraints, in rupees:
  futures ("lots"): 1 lot per signal, priced on the futures' own open/high/low/close, ATR stop on the futures,
                    entered only if the free margin covers lot x price x margin_pct, closed at the expiry-day
                    close at the latest, no new entry on an expiry day; signals that do not fit are listed
  cash ("cash")   : slot = equity / slots, whole shares only, only if the cash is there
  weights         : monthly rebalance into whole shares
Costs are the Lab's round-trip costs, half charged at entry and half at exit. PAPER ONLY - no orders.
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from app.lab.engine import COST_LONG, COST_SHORT, Panel, Signal


# --------------------------------------------------------------------------- futures prices + expiries
def futures_panel(fut: Dict[str, pd.DataFrame], dates: pd.DatetimeIndex) -> Panel:
    """Panel of the continuous near-month futures (OHLC from fut_daily), on the stock panel's dates."""
    names = sorted(fut)
    f = {k: pd.DataFrame({t: fut[t][k] for t in names if k in fut[t]}).reindex(dates)
         for k in ("open", "high", "low", "close", "volume")}
    return Panel(**f)


def last_tuesday(year: int, month: int) -> pd.Timestamp:
    d = pd.Timestamp(year, month, 1) + pd.offsets.MonthEnd(0)
    return d - pd.Timedelta(days=(d.weekday() - 1) % 7)


def expiry_days(dates: pd.DatetimeIndex, known=()) -> set:
    """Monthly stock-futures expiry = last Tuesday; on a holiday the trading day before it.
    A month counts only once its last Tuesday is reached or passed in `dates`. `known` = exact expiry
    dates from Kite's NFO list (covers a holiday-shifted expiry that is the newest day of the data)."""
    out = {pd.Timestamp(k) for k in known if pd.Timestamp(k) in set(dates)}
    if len(dates) == 0:
        return out
    last = dates[-1]
    for y, m in sorted({(d.year, d.month) for d in dates}):
        lt = last_tuesday(y, m)
        if lt > last:
            continue
        before = dates[dates <= lt]
        if len(before) and before[-1].month == m:
            out.add(before[-1])
    return out


# --------------------------------------------------------------------------- event sleeves in rupees
def run_events_rs(px: Panel, signals: List[Signal], capital: float, mode: str = "cash", slots: int = 10,
                  lot_size: Optional[Dict[str, int]] = None, lots: int = 1, margin_pct: float = 0.25,
                  expiries: Optional[set] = None, cost_round_pct: Optional[float] = None,
                  fallback_atr: Optional[pd.DataFrame] = None):
    """Returns (trades, equity Series in Rs., open positions, skipped signals).
    fallback_atr: ATR used where px has too little history for its own (e.g. a stock new in F&O) -
    without it such a trade would run with NO stop."""
    lot_size = lot_size or {}
    expiries = expiries or set()
    dates = px.dates
    pos = {d: i for i, d in enumerate(dates)}
    O, H, L, C = (x.to_numpy(float) for x in (px.open, px.high, px.low, px.close))
    col = {t: j for j, t in enumerate(px.close.columns)}
    atr_df = px.atr()
    if fallback_atr is not None:
        atr_df = atr_df.fillna(fallback_atr.reindex(index=atr_df.index, columns=atr_df.columns))
    atr = atr_df.to_numpy(float)
    if cost_round_pct is None:
        cost_round_pct = COST_SHORT if mode == "lots" else COST_LONG
    half = cost_round_pct / 200.0
    by_day: Dict[int, List[Signal]] = {}
    skipped = []
    for s in signals:
        i = pos.get(s.date)
        if i is None or i + 1 >= len(dates):
            continue
        if s.ticker not in col:
            skipped.append({"date": s.date, "ticker": s.ticker, "why": "price data nahi"})
            continue
        by_day.setdefault(i + 1, []).append(s)
    cash = float(capital)            # realised money (incl. costs); futures: the margin account
    open_pos: List[dict] = []
    trades, eq = [], np.full(len(dates), np.nan)

    def close_pos(p, i, px_exit, why):
        nonlocal cash
        q, d = p["qty"], p["side"]
        pnl = d * q * (px_exit - p["entry"])
        cost = half * q * px_exit
        cash += pnl - cost if mode == "lots" else q * px_exit - cost
        trades.append({"ticker": p["ticker"], "side": d, "qty": q, "lots": p.get("lots"),
                       "entry_date": dates[p["i0"]], "exit_date": dates[i], "entry": p["entry"], "exit": px_exit,
                       "days": i - p["i0"], "pnl_rs": round(pnl - cost - p["cost_in"], 0),
                       "ret%": round(d * (px_exit / p["entry"] - 1) * 100 - cost_round_pct, 2), "why": why})

    for i in range(len(dates)):
        is_exp = dates[i] in expiries
        still = []
        for p in open_pos:
            j, d = p["j"], p["side"]
            o, h, l, c = O[i, j], H[i, j], L[i, j], C[i, j]
            if np.isnan(c):
                still.append(p)
                continue
            if p["stop"] is not None and ((l <= p["stop"]) if d > 0 else (h >= p["stop"])):
                fill = o if ((o <= p["stop"]) if d > 0 else (o >= p["stop"])) else p["stop"]
                close_pos(p, i, fill, "stop")
            elif i - p["i0"] >= p["hold"]:
                close_pos(p, i, c, "time")
            elif mode == "lots" and is_exp:
                close_pos(p, i, c, "expiry")
            else:
                p["last"] = c
                still.append(p)
        open_pos = still

        cands = sorted(by_day.get(i, []), key=lambda s: -s.strength)
        held = {p["ticker"] for p in open_pos}
        for s in cands:
            j = col[s.ticker]
            o = O[i, j]
            if s.ticker in held:
                continue
            if np.isnan(o) or o <= 0:
                skipped.append({"date": s.date, "ticker": s.ticker, "why": "us din bhaav nahi"})
                continue
            if mode == "lots":
                if is_exp:
                    skipped.append({"date": s.date, "ticker": s.ticker, "why": "expiry ka din"})
                    continue
                ls = lot_size.get(s.ticker)
                if not ls:
                    skipped.append({"date": s.date, "ticker": s.ticker, "why": "lot size nahi mila"})
                    continue
                q = int(ls) * lots
                need = q * o * margin_pct
                used = sum(p["qty"] * p["last"] * margin_pct for p in open_pos)
                equity_now = cash + sum(p["side"] * p["qty"] * (p["last"] - p["entry"]) for p in open_pos)
                free = equity_now - used
                if need > free:
                    skipped.append({"date": s.date, "ticker": s.ticker,
                                    "why": f"margin kam (chahiye Rs.{need:,.0f}, free Rs.{max(free, 0):,.0f})"})
                    continue
            else:
                if len(open_pos) >= slots:
                    skipped.append({"date": s.date, "ticker": s.ticker, "why": "saare slot bhare"})
                    continue
                equity_now = cash + sum(p["qty"] * p["last"] for p in open_pos)
                q = int(math.floor(min(equity_now / slots, cash / (1 + half)) / o))
                if q <= 0:
                    skipped.append({"date": s.date, "ticker": s.ticker, "why": "paisa kam (1 share bhi nahi)"})
                    continue
            a = atr[i - 1, j] if i > 0 else np.nan
            stop = (o - s.side * s.stop_atr * a) if (s.stop_atr and not np.isnan(a)) else None
            cost_in = half * q * o
            cash -= cost_in if mode == "lots" else q * o + cost_in
            p = {"ticker": s.ticker, "j": j, "side": s.side, "qty": q, "lots": (lots if mode == "lots" else None),
                 "entry": o, "last": o, "i0": i, "hold": s.hold, "stop": stop, "cost_in": cost_in}
            held.add(s.ticker)
            c, h, l = C[i, j], H[i, j], L[i, j]
            if stop is not None and ((l <= stop) if s.side > 0 else (h >= stop)):
                close_pos(p, i, stop, "stop")
                continue
            if not np.isnan(c):
                p["last"] = c
            open_pos.append(p)

        if mode == "lots":
            eq[i] = cash + sum(p["side"] * p["qty"] * (p["last"] - p["entry"]) for p in open_pos)
        else:
            eq[i] = cash + sum(p["qty"] * p["last"] for p in open_pos)

    opened = pd.DataFrame([{
        "ticker": p["ticker"], "side": p["side"], "qty": p["qty"], "lots": p["lots"],
        "entry_date": dates[p["i0"]], "entry": p["entry"], "last": p["last"], "days": len(dates) - 1 - p["i0"],
        "stop": None if p["stop"] is None else round(p["stop"], 1),
        "notional_rs": round(p["qty"] * p["last"], 0),
        "margin_rs": round(p["qty"] * p["last"] * margin_pct, 0) if mode == "lots" else None,
        "pnl_rs": round(p["side"] * p["qty"] * (p["last"] - p["entry"]) - p["cost_in"], 0),
        "open_ret%": round(p["side"] * (p["last"] / p["entry"] - 1) * 100, 2)} for p in open_pos])
    return pd.DataFrame(trades), pd.Series(eq, index=dates), opened, pd.DataFrame(skipped)


# --------------------------------------------------------------------------- monthly weights in whole shares
def run_weights_rs(px: Panel, weights: pd.DataFrame, capital: float, cost_round_pct: float = COST_LONG):
    """Rebalance at the open after each weight row into WHOLE shares. Returns (equity Rs., holdings, trades)."""
    dates = px.dates
    O, C = px.open, px.close.ffill()
    half = cost_round_pct / 200.0
    targets = {}
    for d, row in weights.iterrows():
        i = dates.get_loc(d)
        if i + 1 < len(dates):
            targets[i + 1] = row[row > 0]
    cash, qty = float(capital), {}
    eq = pd.Series(np.nan, index=dates)
    log = []
    for i in range(len(dates)):
        if i in targets:
            o = O.iloc[i]
            value = cash + sum(q * (o.get(t) if pd.notna(o.get(t)) else C.iloc[i - 1][t]) for t, q in qty.items())
            new = {}
            for t, w in targets[i].items():
                if pd.notna(o.get(t)) and o[t] > 0:
                    n = int(math.floor(w * value / (o[t] * (1 + half))))
                    if n > 0:
                        new[t] = n
            for t in set(qty) | set(new):
                dq = new.get(t, 0) - qty.get(t, 0)
                if dq == 0:
                    continue
                p = o.get(t) if pd.notna(o.get(t)) else C.iloc[i - 1][t]
                cash -= dq * p + half * abs(dq) * p
                log.append({"date": dates[i], "ticker": t, "qty_change": dq, "price": p})
            qty = new
        c = C.iloc[i]
        eq.iloc[i] = cash + sum(q * (c[t] if pd.notna(c[t]) else 0.0) for t, q in qty.items())
    hold = pd.DataFrame([{"ticker": t, "qty": q, "last": float(C.iloc[-1][t]),
                          "value_rs": round(q * float(C.iloc[-1][t]), 0)} for t, q in sorted(qty.items())])
    return eq, hold, pd.DataFrame(log)
