"""Strategy library for the Strategy Lab. Each strategy is defined BEFORE looking at results, with a small
parameter grid, and is judged on the design period and then on the untouched test period.

Families (all from published research / standard institutional practice, not invented on our data):
  jump_drift      - big jump day on heavy volume closing near its high -> momentum over the next days
                    (post-event drift; the swing version of our scanner's alerts)
  jump_reversal   - big fall WITHOUT company news proxy (low volume) -> short-term bounce (overreaction)
  st_reversal     - weekly losers among liquid stocks bounce (classic short-term reversal)
  breakout_52w    - close at a 52-week high on volume -> trend continuation, exit on a 20-day low
  xs_momentum     - monthly: buy the strongest 12-1 month performers, only while the index is above
                    its 200-day average (market filter)
  low_vol         - quarterly: lowest-volatility stocks (defensive factor)
  pairs           - same-sector pairs with high correlation: spread z-score +-2 -> mean reversion
                    (long one, short the other; needs futures for the short leg)
Research only - no buy/sell signals.
"""
from __future__ import annotations

from typing import Dict, List

import numpy as np
import pandas as pd

from app.lab.engine import Panel, Signal


def _liquid(p: Panel, min_value_cr: float = 10.0) -> pd.DataFrame:
    """Traded value (20-day average) >= min_value_cr crore, known at each close."""
    val = (p.close * p.volume).rolling(20, min_periods=15).mean() / 1e7
    return val >= min_value_cr


def _events(mask: pd.DataFrame, strength: pd.DataFrame, side: int, hold: int, stop_atr: float,
            exit_fn=None) -> List[Signal]:
    out = []
    st = strength.where(mask)
    for d, row in st.iterrows():
        for t, v in row.dropna().items():
            out.append(Signal(d, t, side, hold, stop_atr, float(v), exit_fn))
    return out


# --------------------------------------------------------------------------- event strategies
def jump_drift(p: Panel, z: float = 3.0, vol_mult: float = 3.0, close_pos: float = 0.75, hold: int = 5,
               stop_atr: float = 2.0, side: int = +1) -> List[Signal]:
    r = np.log(p.close / p.close.shift(1))
    sig = r.rolling(60, min_periods=40).std().shift(1)
    zz = r / sig
    vm = p.volume / p.volume.rolling(20, min_periods=15).mean().shift(1)
    rng = (p.high - p.low).replace(0, np.nan)
    pos = (p.close - p.low) / rng                      # 1 = closed at the high
    if side > 0:
        m = (zz >= z) & (vm >= vol_mult) & (pos >= close_pos)
    else:
        m = (zz <= -z) & (vm >= vol_mult) & (pos <= 1 - close_pos)
    return _events(m & _liquid(p), zz.abs(), side, hold, stop_atr)


def jump_reversal(p: Panel, z: float = 3.0, max_vol_mult: float = 2.0, hold: int = 3,
                  stop_atr: float = 2.0) -> List[Signal]:
    r = np.log(p.close / p.close.shift(1))
    sig = r.rolling(60, min_periods=40).std().shift(1)
    zz = r / sig
    vm = p.volume / p.volume.rolling(20, min_periods=15).mean().shift(1)
    m = (zz <= -z) & (vm <= max_vol_mult)
    return _events(m & _liquid(p), -zz, +1, hold, stop_atr)


def st_reversal(p: Panel, lookback: int = 5, n: int = 10, hold: int = 5, stop_atr: float = 0.0,
                above_200: bool = True) -> List[Signal]:
    ret = p.close / p.close.shift(lookback) - 1
    liq = _liquid(p, 25)
    ok = liq
    if above_200:
        ok = ok & (p.close > p.close.rolling(200, min_periods=150).mean())   # dip in an up-trend
    rk = ret.where(ok).rank(axis=1, method="first")
    m = rk <= n
    # one signal per week (every `hold` days) to keep turnover sane
    m.iloc[[i for i in range(len(m)) if i % hold]] = False
    return _events(m, -ret, +1, hold, stop_atr)


def _exit_20d_low(panel: Panel, ticker: str, i0: int, i: int, side: int) -> bool:
    c = panel.close[ticker]
    lo = c.iloc[max(0, i - 20):i].min()
    return bool(c.iloc[i] < lo) if side > 0 else False


def breakout_52w(p: Panel, vol_mult: float = 2.0, hold: int = 60, stop_atr: float = 3.0) -> List[Signal]:
    hi = p.close.rolling(250, min_periods=200).max().shift(1)
    vm = p.volume / p.volume.rolling(20, min_periods=15).mean().shift(1)
    m = (p.close > hi) & (vm >= vol_mult)
    strength = vm.where(m)
    return _events(m & _liquid(p), strength, +1, hold, stop_atr, _exit_20d_low)


# --------------------------------------------------------------------------- rebalance strategies
def _month_ends(idx: pd.DatetimeIndex) -> List[pd.Timestamp]:
    s = pd.Series(idx, index=idx)
    ends = list(s.groupby([idx.year, idx.month]).max())
    # the newest day only counts as a month end if the next weekday is already in a new month
    # (otherwise the current month is not finished - the paper book would rebalance every day)
    if ends and ends[-1] == idx[-1] and (idx[-1] + pd.offsets.BDay(1)).month == idx[-1].month:
        ends = ends[:-1]
    return ends


def xs_momentum(p: Panel, top: int = 20, look: int = 252, skip: int = 21, market_filter: bool = True,
                extra_dates=None) -> pd.DataFrame:
    """extra_dates: also rebalance on these days (e.g. the paper book's start day)."""
    mom = p.close.shift(skip) / p.close.shift(look) - 1
    liq = _liquid(p, 25)
    rows = {}
    when = sorted(set(_month_ends(p.dates)) | set(extra_dates or []))
    for d in when:
        m = mom.loc[d].where(liq.loc[d]).dropna()
        if len(m) < top * 2:
            continue
        w = pd.Series(0.0, index=p.close.columns)
        on = True
        if market_filter and p.bench is not None:
            b = p.bench.loc[:d]
            on = len(b) >= 200 and b.iloc[-1] > b.iloc[-200:].mean()
        if on:
            w[m.nlargest(top).index] = 1.0 / top
        rows[d] = w
    return pd.DataFrame(rows).T


def low_vol(p: Panel, top: int = 30, look: int = 60) -> pd.DataFrame:
    vol = np.log(p.close / p.close.shift(1)).rolling(look, min_periods=look - 10).std()
    liq = _liquid(p, 25)
    rows = {}
    for d in _month_ends(p.dates)[::3]:
        v = vol.loc[d].where(liq.loc[d]).dropna()
        if len(v) < top * 2:
            continue
        w = pd.Series(0.0, index=p.close.columns)
        w[v.nsmallest(top).index] = 1.0 / top
        rows[d] = w
    return pd.DataFrame(rows).T


# --------------------------------------------------------------------------- pairs (market neutral)
def pairs(p: Panel, sector: Dict[str, str], form: int = 250, entry_z: float = 2.0, exit_z: float = 0.5,
          stop_z: float = 4.0, max_days: int = 20, min_corr: float = 0.8, top_pairs: int = 20,
          refit_every: int = 63, cost: float = 0.30, allowed: set = None):
    """Returns (trades DataFrame, daily return Series). Each open pair gets 1/top_pairs of equity,
    split long/short. Pairs are re-selected every `refit_every` days on the PAST `form` days only."""
    lc = np.log(p.close)
    dates = p.dates
    rets = pd.Series(0.0, index=dates)
    trades = []
    open_p = {}
    pairs_now: List[tuple] = []
    stats = {}
    for i in range(form, len(dates)):
        d = dates[i]
        if (i - form) % refit_every == 0:
            win = lc.iloc[i - form:i]
            dr = win.diff().dropna(how="all")
            cands = []
            names = [t for t in win.columns if win[t].notna().sum() >= form * 0.95
                     and (allowed is None or t in allowed)]
            by_sec: Dict[str, list] = {}
            for t in names:
                by_sec.setdefault(sector.get(t, "?"), []).append(t)
            for sec, ts in by_sec.items():
                if sec == "?" or len(ts) < 2:
                    continue
                cm = dr[ts].corr()
                for a_ in range(len(ts)):
                    for b_ in range(a_ + 1, len(ts)):
                        c = cm.iloc[a_, b_]
                        if c >= min_corr:
                            cands.append((c, ts[a_], ts[b_]))
            cands.sort(reverse=True)
            pairs_now = [(a, b) for _, a, b in cands[:top_pairs]]
            stats = {}
            for a, b in pairs_now:
                beta = np.polyfit(win[b].values, win[a].values, 1)[0]
                spr = win[a] - beta * win[b]
                stats[(a, b)] = (beta, spr.mean(), spr.std())
        # daily P&L of open pairs (close to close)
        day = 0.0
        for k in list(open_p):
            a, b = k
            o = open_p[k]
            ra = lc[a].iloc[i] - lc[a].iloc[i - 1]
            rb = lc[b].iloc[i] - lc[b].iloc[i - 1]
            if np.isnan(ra) or np.isnan(rb):
                continue
            day += o["w"] * (o["dir"] * ra - o["dir"] * rb) / 2
            o["pnl"] += (o["dir"] * ra - o["dir"] * rb) / 2
            beta, mu, sd = o["stats"]
            z = (lc[a].iloc[i] - beta * lc[b].iloc[i] - mu) / sd
            why = None
            if abs(z) <= exit_z:
                why = "target"
            elif abs(z) >= stop_z:
                why = "stop"
            elif i - o["i0"] >= max_days:
                why = "time"
            if why:
                day -= o["w"] * cost / 100
                trades.append({"pair": f"{a}/{b}", "entry_date": dates[o["i0"]], "exit_date": d,
                               "days": i - o["i0"], "ret": o["pnl"] * 100 - cost, "why": why})
                del open_p[k]
        # new entries at today's close (signal and fill at the close = slightly optimistic; cost covers it)
        for k in pairs_now:
            if k in open_p or len(open_p) >= top_pairs:
                continue
            a, b = k
            beta, mu, sd = stats[k]
            if sd <= 0 or np.isnan(lc[a].iloc[i]) or np.isnan(lc[b].iloc[i]):
                continue
            z = (lc[a].iloc[i] - beta * lc[b].iloc[i] - mu) / sd
            if abs(z) >= entry_z and abs(z) < stop_z:
                open_p[k] = {"dir": -1 if z > 0 else 1, "i0": i, "w": 1.0 / top_pairs, "pnl": 0.0, "stats": stats[k]}
        rets.iloc[i] = day
    return pd.DataFrame(trades), rets.iloc[form:]


# --------------------------------------------------------------------------- futures open interest
def load_futures(folder) -> Dict[str, pd.DataFrame]:
    from pathlib import Path
    out = {}
    for f in sorted(Path(folder).glob("*.csv.gz")):
        d = pd.read_csv(f)
        if "oi" not in d:
            continue
        d.index = pd.DatetimeIndex(pd.to_datetime(d.pop("ts").astype(str).str[:10]))
        out[f.name[:-7]] = d[~d.index.duplicated(keep="last")].sort_index()
    return out


def oi_buildup(p: Panel, fut: Dict[str, pd.DataFrame], min_move_z: float = 1.5, min_oi_chg: float = 8.0,
               hold: int = 5, stop_atr: float = 2.0, kind: str = "long_buildup") -> List[Signal]:
    """Futures positioning (classic derivatives-desk read):
         long_buildup   price up strongly + OI up   -> new longs -> follow (long)
         short_buildup  price down strongly + OI up -> new shorts -> follow (short, futures)
         short_covering price up + OI DOWN          -> shorts closing, often fades -> no follow-through test (short)
       OI changes above 60% in a day are skipped (contract roll artefacts in the continuous series)."""
    names = [t for t in fut if t in p.close.columns]
    if not names:
        return []
    oi = pd.DataFrame({t: fut[t]["oi"] for t in names}).reindex(p.dates)
    oi_chg = (oi / oi.shift(1) - 1) * 100
    r = np.log(p.close[names] / p.close[names].shift(1))
    z = r / r.rolling(60, min_periods=40).std().shift(1)
    ok = oi_chg.abs() < 60
    if kind == "long_buildup":
        m, side = (z >= min_move_z) & (oi_chg >= min_oi_chg), +1
    elif kind == "short_buildup":
        m, side = (z <= -min_move_z) & (oi_chg >= min_oi_chg), -1
    else:
        m, side = (z >= min_move_z) & (oi_chg <= -min_oi_chg), -1
    m = (m & ok).reindex(columns=p.close.columns, fill_value=False)
    strength = (z.abs() * oi_chg.abs()).reindex(columns=p.close.columns)
    return _events(m, strength, side, hold, stop_atr)
