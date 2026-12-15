"""Strategy Lab engine (no network)."""
import numpy as np
import pandas as pd
import pytest

from app.lab import engine as E
from app.lab import strategies as S


def panel(closes: dict, opens: dict = None, n=None):
    idx = pd.bdate_range("2024-01-01", periods=len(next(iter(closes.values()))))
    c = pd.DataFrame(closes, index=idx, dtype=float)
    o = pd.DataFrame(opens, index=idx, dtype=float) if opens else c.shift(1).fillna(c.iloc[0])
    h = np.maximum(o, c) * 1.001
    l = np.minimum(o, c) * 0.999
    v = pd.DataFrame(1e6, index=idx, columns=c.columns)
    return E.Panel(o, h, l, c, v, bench=c.iloc[:, 0])


def test_event_trade_enters_next_open_and_pays_costs():
    closes = [100 * 1.01 ** i for i in range(30)]
    p = panel({"A": closes})
    d = p.dates[20]
    trades, eq = E.run_events(p, [E.Signal(d, "A", +1, hold=3)], slots=1)
    t = trades.iloc[0]
    assert t["entry_date"] == p.dates[21] and t["exit_date"] == p.dates[24] and t["days"] == 3
    assert t["entry"] == pytest.approx(p.open["A"].iloc[21])
    gross = (p.close["A"].iloc[24] / p.open["A"].iloc[21] - 1) * 100
    assert t["ret"] == pytest.approx(gross - E.COST_LONG)
    assert eq.iloc[-1] == pytest.approx(1 + t["ret"] / 100, rel=1e-3)
    assert eq.iloc[20] == 1.0                                         # nothing before the entry


def test_stop_and_shorts_only_for_allowed():
    closes = [100.0] * 25 + [90.0] * 5
    opens = [100.0] * 25 + [90.0] * 5                                 # day 25 OPENS at 90: gap down
    p = panel({"A": closes, "B": closes}, {"A": opens, "B": opens})
    sigs = [E.Signal(p.dates[22], "A", +1, hold=10, stop_atr=1.0), E.Signal(p.dates[22], "B", -1, hold=2)]
    trades, _ = E.run_events(p, sigs, slots=5, shorts_allowed={"A"})
    assert list(trades["ticker"]) == ["A"] and trades.iloc[0]["why"] == "stop"
    assert trades.iloc[0]["ret"] < -5                                  # gapped through the stop: filled at the open


def test_slots_limit_and_metrics():
    closes = [100 * 1.001 ** i for i in range(300)]
    p = panel({k: closes for k in "ABC"})
    sigs = [E.Signal(p.dates[10], k, +1, hold=5, strength=s) for k, s in zip("ABC", (1, 3, 2))]
    trades, eq = E.run_events(p, sigs, slots=2)
    assert sorted(trades["ticker"]) == ["B", "C"]                     # the strongest two
    m = E.metrics(eq.pct_change().fillna(0), p.bench, trades)
    assert m["trades"] == 2 and "Sharpe" in m and m["avg_trade%"] == pytest.approx(trades["ret"].mean(), abs=0.01)
    assert E.deflated_sharpe_note(100, 4) > E.deflated_sharpe_note(10, 4) > 0


def test_weights_backtest_and_oi_buildup():
    rng = np.random.default_rng(1)
    closes = {k: 100 * np.exp(np.cumsum(rng.normal(0, 0.01, 120))) for k in "AB"}
    p = panel(closes)
    w = pd.DataFrame([[1.0, 0.0]], index=[p.dates[50]], columns=["A", "B"])
    r, turn = E.run_weights(p, w)
    assert r.iloc[:50].abs().sum() == 0 and turn == 1.0
    oi = pd.Series(1e6, index=p.dates)
    oi.iloc[100] = 1.2e6
    jump = p.close["A"].copy()
    p.close.loc[p.dates[100]:, "A"] = jump.loc[p.dates[100]:] * 1.06       # +6% move on the OI day
    fut = {"A": pd.DataFrame({"close": p.close["A"], "oi": oi})}
    sigs = S.oi_buildup(p, fut, min_move_z=1.5, min_oi_chg=10, kind="long_buildup")
    assert [s.date for s in sigs] == [p.dates[100]] and sigs[0].side == 1


def test_month_end_needs_a_finished_month():
    idx = pd.bdate_range("2026-10-01", "2026-11-04")
    ends = S._month_ends(idx)
    assert pd.Timestamp("2026-10-30") in ends and idx[-1] not in ends      # November is not over yet
    idx2 = pd.bdate_range("2026-10-01", "2026-10-30")
    assert S._month_ends(idx2)[-1] == pd.Timestamp("2026-10-30")             # last weekday of October
