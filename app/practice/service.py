"""Glue between the store, prices and the pure engine (used by the Streamlit page)."""
from __future__ import annotations

from datetime import date
from typing import Dict, List, Optional

import pandas as pd

from app.practice import engine as E
from app.practice.prices import PriceSource, now_ist, session_bounds
from app.practice.store import MAIN, PracticeStore


def _day(d) -> date:
    return d if isinstance(d, date) else date.fromisoformat(str(d))


def pre_trade_check(store: PracticeStore, s: E.PracticeSettings, mode: str, session: Optional[str],
                    day: str, qty: int, portfolio: str = MAIN, rules: Optional[E.PortfolioRules] = None,
                    alert: Optional[dict] = None, when: Optional[pd.Timestamp] = None,
                    side: Optional[int] = None) -> List[str]:
    """Problems that block a new trade (same discipline rules as the risk engine), per portfolio,
    plus the portfolio's strategy rules when `rules` and `alert` are given."""
    problems = []
    if qty < 1:
        problems.append("Quantity 0 hai.")
    open_df = store.trades(mode=mode, session=session if mode == "replay" else None, status="open", day=day,
                           portfolio=portfolio)
    if len(open_df) >= s.max_open_trades:
        problems.append(f"Already {len(open_df)} open trades (limit {s.max_open_trades}).")
    if rules is not None and alert is not None:
        problems += E.rule_problems(rules, alert, when, side,
                                    store.trades_count(mode, session, day, portfolio))
    if s.daily_loss_limit_pct > 0:
        lost = -store.realised_today(mode, session, day, portfolio)
        limit = s.capital * s.daily_loss_limit_pct / 100.0
        if lost >= limit:
            problems.append(f"Aaj ka loss Rs.{lost:,.0f} daily limit Rs.{limit:,.0f} tak pahunch gaya - aaj aur trade nahi.")
    return problems


def close_values(s: E.PracticeSettings, t: dict, exit_px: float) -> Dict[str, float]:
    p = E.pnl(float(t["entry_price"]), float(exit_px), int(t["qty"]), int(t["direction"]), s.include_charges)
    risk = abs(float(t["entry_price"]) - float(t["sl_initial"])) or 1e-9
    r = (float(exit_px) - float(t["entry_price"])) * (1 if t["direction"] > 0 else -1) / risk
    return {"gross_pnl": p["gross"], "charges": p["charges"], "net_pnl": p["net"], "r_mult": round(r, 2)}


def refresh_open(store: PracticeStore, prices: PriceSource, s: E.PracticeSettings, mode: str,
                 session: Optional[str], as_of: Optional[pd.Timestamp] = None,
                 portfolio: str = MAIN) -> pd.DataFrame:
    """Re-check every open trade against the minute bars up to `as_of` (default now).
    Stops / targets / square-off that were hit are closed in the book. Returns the open trades with
    live mark, unrealised P&L and current stop."""
    df = store.trades(mode=mode, session=session if mode == "replay" else None, status="open", portfolio=portfolio)
    rows = []
    for t in df.to_dict("records"):
        d = _day(t["day"])
        bars, _ = prices.day_bars(t["ticker"], d)
        _, close_ts = session_bounds(d)
        clock = as_of if as_of is not None else now_ist()
        day_over = clock >= close_ts
        res = E.simulate(bars, t["direction"], t["entry_ts"], t["entry_price"], t["sl_initial"], t["target"], s,
                         as_of=clock, day_over=day_over)
        upd = {"mfe_pct": res["mfe_pct"], "mae_pct": res["mae_pct"]}
        if res["cur_sl"] != t["sl"]:
            upd["sl"] = res["cur_sl"]
        if res["status"] == "closed":
            upd.update(status="closed", exit_ts=res["exit_ts"], exit_price=res["exit_price"], exit_reason=res["reason"],
                       **close_values(s, t, res["exit_price"]))
            store.update_trade(t["id"], **upd)
            continue
        store.update_trade(t["id"], **upd)
        mark = res["mark"]
        p = E.pnl(t["entry_price"], mark, t["qty"], t["direction"], False)
        t.update(mark=mark, mark_ts=res["mark_ts"], sl=res["cur_sl"], unreal_pnl=p["gross"], r_now=res["r"])
        rows.append(t)
    return pd.DataFrame(rows)


def refresh_all_live(store: PracticeStore, prices: PriceSource) -> None:
    """Bring the live paper trades of EVERY portfolio up to date (each with its own settings)."""
    for name in store.portfolio_names(include_archived=True):
        if not store.trades(mode="live", status="open", portfolio=name).empty:
            refresh_open(store, prices, store.load_settings(name), "live", None, portfolio=name)


def exit_now(store: PracticeStore, s: E.PracticeSettings, trade: dict, price: float, ts: pd.Timestamp,
             reason: str = "MANUAL") -> None:
    store.update_trade(int(trade["id"]), status="closed", exit_ts=ts, exit_price=round(float(price), 2),
                       exit_reason=reason, **close_values(s, trade, price))


def plan_key(s: E.PracticeSettings) -> str:
    return (f"vwap{ s.min_stop_pct:g}-{s.max_stop_pct:g}_rr{s.reward_risk:g}_be{s.breakeven_at_r:g}"
            f"_sq{s.squareoff}")


def alert_outcome(store: PracticeStore, prices: PriceSource, scanner: str, a: dict,
                  s: E.PracticeSettings) -> Optional[dict]:
    """What a standard plan would have done with this alert: enter at the alert minute's price,
    VWAP-based stop, target = R:R x risk, breakeven + square-off from settings.
    Cached once the day is over."""
    key = plan_key(s)
    d = a["first_ts"].date()
    finished = now_ist().date() > d or now_ist() >= session_bounds(d)[1]
    if finished:
        hit = store.get_outcome(a["alert_id"], scanner, key)
        if hit:
            return hit
    bars, src = prices.day_bars(a["ticker"], d)
    if bars is None or bars.empty:
        return None
    entry_ts = a["first_ts"]
    entry = E.price_at(bars, entry_ts)
    if entry is None:
        return None
    lv = E.suggest_levels(entry, a["direction"], E.upto(bars, entry_ts), s)
    res = E.simulate(bars, a["direction"], entry_ts, entry, lv["sl"], lv["target"], s,
                     as_of=None if finished else now_ist(), day_over=finished)
    _, close_ts = session_bounds(d)
    after = bars[bars.index + pd.Timedelta(minutes=1) > entry_ts]
    eod_move = ((float(after["close"].iloc[-1]) - entry) / entry * 100 * a["direction"]) if not after.empty else None
    out = {"entry": round(entry, 2), "sl": lv["sl"], "target": lv["target"], "stop_pct": lv["stop_pct"],
           "status": res["status"], "result": res["reason"] or "OPEN", "r": res["r"],
           "mfe_pct": res["mfe_pct"], "mae_pct": res["mae_pct"], "mfe_r": res["mfe_r"],
           "eod_move_pct": round(eod_move, 2) if eod_move is not None else None,
           "exit_ts": str(res["exit_ts"]) if res["exit_ts"] is not None else None, "bars": src}
    if finished and res["status"] == "closed":
        store.put_outcome(a["alert_id"], scanner, key, out)
    return out


def verdict(o: Optional[dict]) -> str:
    if not o:
        return "data nahi"
    if o["status"] != "closed":
        return "chal raha"
    if o["r"] >= 1.0:
        return "KAAM KA"
    if o["r"] > -0.2:
        return "neutral"
    return "BEKAAR"
