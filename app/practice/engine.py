"""Practice (paper) trading - pure logic, no I/O.

Everything here is deterministic and testable:
  suggest_levels()  default stop / target for an alert (VWAP-based stop, fixed R:R target)
  size_position()   whole-share quantity from the risk budget (same idea as the risk engine)
  simulate()        walk 1-minute bars after entry: stop / target / breakeven / square-off
  est_charges()     approximate Zerodha intraday equity charges
  summarize()       win rate, average R, expectancy, profit factor ...
  PortfolioRules / rule_problems()   a portfolio's strategy rules (which alerts it may trade)
  max_drawdown() / portfolio_stats() compare portfolios with different capital

Conservative conventions (so practice results are not flattering):
  * if a bar touches both the stop and the target, the STOP is assumed to have hit first
  * a bar that opens beyond the stop exits at that open (gap), not at the stop price
  * entry is at the close of the last completed bar (what you could actually have got)
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import time
from typing import Dict, Optional

import numpy as np
import pandas as pd

ONE_MIN = pd.Timedelta(minutes=1)


# --------------------------------------------------------------------------- settings
@dataclass
class PracticeSettings:
    capital: float = 100_000.0           # practice capital (Rs.)
    risk_per_trade_pct: float = 0.5      # Rs. lost if the stop hits = capital x this %
    max_position_pct: float = 50.0       # max value of one position, % of capital
    daily_loss_limit_pct: float = 2.0    # realised loss today beyond this blocks new trades (0 = off)
    max_open_trades: int = 3
    reward_risk: float = 2.0             # default target = entry +/- this x risk
    min_stop_pct: float = 0.6            # default stop distance limits (VWAP-based stop is clamped)
    max_stop_pct: float = 2.5
    breakeven_at_r: float = 1.0          # move stop to entry once trade is +this R (0 = off)
    squareoff: str = "15:20"             # intraday exit time
    include_charges: bool = True

    def risk_amount(self) -> float:
        return self.capital * self.risk_per_trade_pct / 100.0

    def max_position_value(self) -> float:
        return self.capital * self.max_position_pct / 100.0

    def squareoff_time(self) -> time:
        return time.fromisoformat(self.squareoff)


# --------------------------------------------------------------------------- portfolio strategy rules
DIRECTION_RULES = {"both": "Dono (UP + DOWN)", "up": "Sirf UP alerts", "down": "Sirf DOWN alerts"}
CATALYST_RULES = {"any": "Koi bhi", "high_med": "Sirf HIGH / MEDIUM catalyst",
                  "found": "Koi bhi catalyst mila ho (HIGH/MED/LOW)", "none": "Sirf bina catalyst wale"}


@dataclass
class PortfolioRules:
    """Which alerts a portfolio may trade - the 'strategy' being tested. Defaults allow everything."""
    direction: str = "both"          # both | up | down
    catalyst: str = "any"            # any | high_med | found | none
    start: str = "09:15"             # no new trades before this time
    end: str = "15:20"               # no new trades from this time
    min_score: float = 0.0           # jump score at alert must be >= this (0 = off)
    allow_fade: bool = True          # may trade against the alert direction
    max_trades_per_day: int = 0      # 0 = off
    min_volume_multiple: float = 0.0 # volume at the first alert must be >= this x normal (0 = off)

    def describe(self) -> str:
        parts = [DIRECTION_RULES.get(self.direction, self.direction),
                 "catalyst: " + CATALYST_RULES.get(self.catalyst, self.catalyst),
                 f"time {self.start}-{self.end}"]
        if self.min_score:
            parts.append(f"score >= {self.min_score:g}")
        if self.min_volume_multiple:
            parts.append(f"volume >= {self.min_volume_multiple:g}x")
        if not self.allow_fade:
            parts.append("fade nahi")
        if self.max_trades_per_day:
            parts.append(f"max {self.max_trades_per_day} trades/din")
        return " · ".join(parts)


def rule_problems(rules: PortfolioRules, alert: dict, when: Optional[pd.Timestamp] = None,
                  side: Optional[int] = None, trades_today: int = 0) -> list:
    """Reasons this alert / trade is OUTSIDE the portfolio's strategy (empty list = allowed)."""
    out = []
    d = 1 if (alert.get("direction") or 0) > 0 else -1
    if rules.direction == "up" and d < 0:
        out.append("Strategy sirf UP alerts leti hai.")
    if rules.direction == "down" and d > 0:
        out.append("Strategy sirf DOWN alerts leti hai.")
    cs = str(alert.get("catalyst_status") or "")
    if rules.catalyst == "high_med" and cs not in ("HIGH", "MEDIUM"):
        out.append("Strategy ko HIGH/MEDIUM catalyst chahiye.")
    elif rules.catalyst == "found" and cs not in ("HIGH", "MEDIUM", "LOW"):
        out.append("Strategy ko koi catalyst chahiye.")
    elif rules.catalyst == "none" and cs in ("HIGH", "MEDIUM", "LOW"):
        out.append("Strategy sirf bina-catalyst alerts ke liye hai.")
    if rules.min_score:
        sc = alert.get("first_score")
        if sc is None or (isinstance(sc, float) and math.isnan(sc)) or float(sc) < rules.min_score:
            out.append(f"Jump score {rules.min_score:g} se kam.")
    if rules.min_volume_multiple:
        vm = alert.get("vol_mult")
        if vm is None or (isinstance(vm, float) and math.isnan(vm)) or float(vm) < rules.min_volume_multiple:
            out.append(f"Volume {rules.min_volume_multiple:g}x se kam (alert pe).")
    if when is not None:
        t = when.time()
        if t < time.fromisoformat(rules.start) or t >= time.fromisoformat(rules.end):
            out.append(f"Strategy time {rules.start}-{rules.end} ke bahar.")
    if side is not None and not rules.allow_fade and side != d:
        out.append("Strategy mein fade (ulta trade) allowed nahi.")
    if rules.max_trades_per_day and trades_today >= rules.max_trades_per_day:
        out.append(f"Aaj ke {rules.max_trades_per_day} trades ho chuke (strategy limit).")
    return out


# --------------------------------------------------------------------------- helpers
def vwap(bars: pd.DataFrame) -> Optional[float]:
    if bars is None or bars.empty:
        return None
    tp = (bars["high"] + bars["low"] + bars["close"]) / 3.0
    vol = bars["volume"].astype(float)
    if vol.sum() <= 0:
        return float(tp.mean())
    return float((tp * vol).sum() / vol.sum())


def price_at(bars: pd.DataFrame, ts: pd.Timestamp) -> Optional[float]:
    """Close of the last bar that had COMPLETED by ts (bar start + 1 min <= ts)."""
    if bars is None or bars.empty:
        return None
    done = bars[bars.index + ONE_MIN <= ts]
    return float(done["close"].iloc[-1]) if not done.empty else None


def upto(bars: pd.DataFrame, ts: Optional[pd.Timestamp]) -> pd.DataFrame:
    """Only bars completed by ts - nothing from the future (replay safety)."""
    if bars is None or bars.empty or ts is None:
        return bars
    return bars[bars.index + ONE_MIN <= ts]


def suggest_levels(entry: float, direction: int, bars_so_far: pd.DataFrame,
                   s: PracticeSettings) -> Dict[str, float]:
    """Stop just beyond today's VWAP (a move that falls back through VWAP has failed),
    clamped to [min_stop_pct, max_stop_pct]; target = reward_risk x risk."""
    d = 1 if direction > 0 else -1
    vw = vwap(bars_so_far)
    if vw is not None and (entry - vw) * d > 0:
        dist_pct = abs(entry - vw) / entry * 100.0
        method = "VWAP"
    else:
        dist_pct = s.min_stop_pct
        method = "min %"
    clamped = min(max(dist_pct, s.min_stop_pct), s.max_stop_pct)
    if clamped != dist_pct:
        method += f" (clamped {s.min_stop_pct:g}-{s.max_stop_pct:g}%)"
    risk = entry * clamped / 100.0
    tick = 0.05
    sl = round(round((entry - d * risk) / tick) * tick, 2)
    tgt = round(round((entry + d * risk * s.reward_risk) / tick) * tick, 2)
    return {"sl": sl, "target": tgt, "stop_pct": round(clamped, 2), "vwap": vw, "method": method}


def size_position(entry: float, sl: float, s: PracticeSettings) -> Dict[str, object]:
    per_share = abs(entry - sl)
    if entry <= 0 or per_share <= 0:
        return {"qty": 0, "note": "Entry aur stop alag hone chahiye."}
    by_risk = math.floor(s.risk_amount() / per_share)
    by_value = math.floor(s.max_position_value() / entry)
    qty = max(0, min(by_risk, by_value))
    note = ("risk se" if by_risk <= by_value else
            f"max position {s.max_position_pct:g}% (Rs.{s.max_position_value():,.0f}) se chhota kiya")
    if qty == 0:
        note = "Itne risk budget mein 1 share bhi nahi aata - stop pass karo ya risk % badhao."
    return {"qty": int(qty), "risk_rs": round(qty * per_share, 2), "value_rs": round(qty * entry, 2),
            "per_share_risk": round(per_share, 2), "note": note}


def est_charges(entry: float, exit_px: float, qty: int, direction: int) -> float:
    """Approximate Zerodha NSE intraday (MIS) equity charges, Rs. Verify on your contract note."""
    if qty <= 0:
        return 0.0
    buy_px, sell_px = (entry, exit_px) if direction > 0 else (exit_px, entry)
    buy, sell = buy_px * qty, sell_px * qty
    brokerage = min(20.0, 0.0003 * buy) + min(20.0, 0.0003 * sell)
    stt = 0.00025 * sell
    txn = 0.0000297 * (buy + sell)
    sebi = 10.0 / 1e7 * (buy + sell)
    stamp = 0.00003 * buy
    gst = 0.18 * (brokerage + txn + sebi)
    return round(brokerage + stt + txn + sebi + stamp + gst, 2)


# --------------------------------------------------------------------------- simulation
def simulate(bars: pd.DataFrame, direction: int, entry_ts: pd.Timestamp, entry: float,
             sl: float, target: Optional[float], s: PracticeSettings,
             as_of: Optional[pd.Timestamp] = None, day_over: bool = False) -> Dict[str, object]:
    """Walk the completed 1-minute bars from entry_ts up to as_of.

    Returns status 'closed' (with exit_ts / exit_price / reason) or 'open' (with mark = last price).
    reason: TARGET | SL | BREAKEVEN | SQUAREOFF | EOD
    """
    d = 1 if direction > 0 else -1
    risk = abs(entry - sl) or 1e-9
    b = bars[bars.index >= entry_ts.floor("min")] if bars is not None and not bars.empty else bars
    if b is not None and not b.empty:
        b = b[b.index + ONE_MIN > entry_ts]           # bars that finished after the entry
        if as_of is not None:
            b = upto(b, as_of)
    cur_sl, moved = float(sl), False
    best, worst = entry, entry
    sq = s.squareoff_time()
    out = {"status": "open", "exit_ts": None, "exit_price": None, "reason": None,
           "mark": entry, "mark_ts": entry_ts, "cur_sl": cur_sl}

    def _close(ts, px, why):
        out.update(status="closed", exit_ts=ts, exit_price=round(float(px), 2), reason=why, mark=float(px),
                   mark_ts=ts)

    if b is not None:
        for ts, r in b.iterrows():
            o, h, l, c = float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])
            if ts.time() >= sq:
                _close(ts, o, "SQUAREOFF")
                break
            fav, adv = (h, l) if d > 0 else (l, h)
            stop_hit = (adv <= cur_sl) if d > 0 else (adv >= cur_sl)
            tgt_hit = target is not None and ((fav >= target) if d > 0 else (fav <= target))
            if stop_hit:
                gap = (o <= cur_sl) if d > 0 else (o >= cur_sl)
                worst = adv if (adv - worst) * d < 0 else worst
                _close(ts, o if gap else cur_sl, "BREAKEVEN" if moved else "SL")
                break
            if tgt_hit:
                gap = (o >= target) if d > 0 else (o <= target)
                best = fav if (fav - best) * d > 0 else best
                _close(ts, o if gap else target, "TARGET")
                break
            if (fav - best) * d > 0:
                best = fav
            if (adv - worst) * d < 0:
                worst = adv
            out["mark"], out["mark_ts"] = c, ts + ONE_MIN
            if s.breakeven_at_r and not moved and (best - entry) * d >= s.breakeven_at_r * risk:
                cur_sl, moved = float(entry), True
        if out["status"] == "open" and day_over and b is not None and not b.empty:
            _close(b.index[-1] + ONE_MIN, float(b["close"].iloc[-1]), "EOD")
    px = out["exit_price"] if out["status"] == "closed" else out["mark"]
    out["cur_sl"] = cur_sl
    out["r"] = round((px - entry) * d / risk, 2)
    out["mfe_pct"] = round((best - entry) * d / entry * 100, 2)
    out["mae_pct"] = round((worst - entry) * d / entry * 100, 2)
    out["mfe_r"] = round((best - entry) * d / risk, 2)
    return out


def pnl(entry: float, exit_px: float, qty: int, direction: int, with_charges: bool = True) -> Dict[str, float]:
    d = 1 if direction > 0 else -1
    gross = (exit_px - entry) * d * qty
    ch = est_charges(entry, exit_px, qty, direction) if with_charges else 0.0
    return {"gross": round(gross, 2), "charges": ch, "net": round(gross - ch, 2)}


# --------------------------------------------------------------------------- stats
def summarize(df: pd.DataFrame, r_col: str = "r_mult", pnl_col: Optional[str] = "net_pnl") -> Dict[str, object]:
    if df is None or df.empty:
        return {"trades": 0}
    r = df[r_col].astype(float)
    wins, losses = r[r > 0.05], r[r < -0.05]
    out = {
        "trades": int(len(r)),
        "win_rate_pct": round(len(wins) / len(r) * 100, 1),
        "avg_win_R": round(float(wins.mean()), 2) if len(wins) else 0.0,
        "avg_loss_R": round(float(losses.mean()), 2) if len(losses) else 0.0,
        "expectancy_R": round(float(r.mean()), 2),
        "total_R": round(float(r.sum()), 2),
    }
    if pnl_col and pnl_col in df:
        p = df[pnl_col].astype(float)
        gp, gl = p[p > 0].sum(), -p[p < 0].sum()
        out["net_pnl"] = round(float(p.sum()), 2)
        out["profit_factor"] = round(float(gp / gl), 2) if gl > 0 else (np.inf if gp > 0 else 0.0)
    return out


def group_table(df: pd.DataFrame, by: str, r_col: str = "r_mult", pnl_col: Optional[str] = "net_pnl") -> pd.DataFrame:
    if df is None or df.empty or by not in df:
        return pd.DataFrame()
    rows = []
    for k, g in df.groupby(by, dropna=False):
        s = summarize(g, r_col, pnl_col if pnl_col in g else None)
        s[by] = "-" if (k is None or (isinstance(k, float) and math.isnan(k))) else k
        rows.append(s)
    cols = [by, "trades", "win_rate_pct", "expectancy_R", "total_R", "avg_win_R", "avg_loss_R"]
    if pnl_col and pnl_col in df:
        cols += ["net_pnl"]
    return pd.DataFrame(rows)[cols].sort_values("expectancy_R", ascending=False).reset_index(drop=True)


def time_bucket(ts: pd.Timestamp) -> str:
    t = ts.time()
    if t < time(9, 45):
        return "1) 09:15-09:45"
    if t < time(11, 0):
        return "2) 09:45-11:00"
    if t < time(13, 30):
        return "3) 11:00-13:30"
    if t < time(14, 45):
        return "4) 13:30-14:45"
    return "5) 14:45+ (late)"


def score_bucket(x) -> str:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return "-"
    if x >= 85:
        return "85+"
    if x >= 75:
        return "75-85"
    if x >= 65:
        return "65-75"
    return "<65"


# --------------------------------------------------------------------------- portfolio comparison
def max_drawdown(pnl: pd.Series, capital: float) -> Dict[str, float]:
    """Biggest fall of the equity curve (capital + cumulative net P&L) from its previous peak."""
    if pnl is None or len(pnl) == 0:
        return {"dd_rs": 0.0, "dd_pct": 0.0}
    eq = float(capital) + pd.Series(pnl, dtype=float).cumsum()
    eq = pd.concat([pd.Series([float(capital)]), eq], ignore_index=True)
    dd = eq - eq.cummax()
    i = int(dd.idxmin())
    peak = float(eq[:i + 1].max()) or 1.0
    return {"dd_rs": round(float(dd.min()), 2), "dd_pct": round(float(dd.min()) / peak * 100, 2)}


def portfolio_stats(closed: pd.DataFrame, capital: float) -> Dict[str, object]:
    """summarize() plus what you need to compare portfolios of different size: return % and drawdown."""
    if closed is None or closed.empty:
        return {"trades": 0, "net_pnl": 0.0, "return_pct": 0.0, "dd_rs": 0.0, "dd_pct": 0.0}
    c = closed.sort_values("exit_ts") if "exit_ts" in closed else closed
    s = summarize(c)
    s.update(max_drawdown(c["net_pnl"].astype(float), capital))
    s["return_pct"] = round(s["net_pnl"] / capital * 100, 2) if capital else 0.0
    return s
