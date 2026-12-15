"""Realistic (rupee) paper book: lots, margin, expiry, whole shares (no network)."""
import numpy as np
import pandas as pd
import pytest

from app.lab import engine as E
from app.lab import realistic as R


def panel(closes: dict, start="2026-10-01"):
    n = len(next(iter(closes.values())))
    idx = pd.bdate_range(start, periods=n)
    c = pd.DataFrame(closes, index=idx, dtype=float)
    o = c.shift(1).fillna(c.iloc[0])
    h = np.maximum(o, c) * 1.002
    l = np.minimum(o, c) * 0.998
    v = pd.DataFrame(1e6, index=idx, columns=c.columns)
    return E.Panel(o, h, l, c, v)


def test_futures_lot_pnl_margin_and_skip():
    p = panel({"A": [1000.0] * 20 + [990.0] * 10, "B": [500.0] * 30})
    d = p.dates[20]
    sigs = [E.Signal(d, "A", -1, hold=3, strength=2), E.Signal(d, "B", -1, hold=3, strength=1)]
    # capital 1.4 lakh, margin 25%: A needs 100 x 990 x 0.25 = 24,750 ; B needs 1000 x 500 x 0.25 = 125,000
    tr, eq, op, sk = R.run_events_rs(p, sigs, 140_000, mode="lots", lot_size={"A": 100, "B": 1000},
                                     margin_pct=0.25)
    assert list(tr["ticker"]) == ["A"] and tr.iloc[0]["qty"] == 100
    assert list(sk["ticker"]) == ["B"] and "margin kam" in sk.iloc[0]["why"]
    entry, exit_ = tr.iloc[0]["entry"], tr.iloc[0]["exit"]
    cost = 0.15 / 200 * 100 * (entry + exit_)
    assert tr.iloc[0]["pnl_rs"] == pytest.approx(-100 * (exit_ - entry) - cost, abs=1)
    assert eq.iloc[-1] == pytest.approx(140_000 + tr.iloc[0]["pnl_rs"], abs=1)


def test_expiry_closes_futures_and_blocks_entry():
    p = panel({"A": [100.0] * 40}, start="2026-11-02")
    exp = R.expiry_days(p.dates)
    assert pd.Timestamp("2026-11-24") in exp                     # last Tuesday of Nov 2026
    d_exp = pd.Timestamp("2026-11-24")
    i = p.dates.get_loc(d_exp)
    sigs = [E.Signal(p.dates[i - 2], "A", -1, hold=10), E.Signal(p.dates[i - 1], "A", -1, hold=10)]
    tr, _, op, sk = R.run_events_rs(p, sigs, 1e6, mode="lots", lot_size={"A": 10}, expiries=exp)
    assert tr.iloc[0]["why"] == "expiry" and tr.iloc[0]["exit_date"] == d_exp
    assert len(op) == 0


def test_holiday_shifted_expiry_from_known_list():
    idx = pd.DatetimeIndex(["2026-11-19", "2026-11-20", "2026-11-23"])        # 24-Nov holiday, data ends 23-Nov
    assert R.expiry_days(idx) == set()
    assert R.expiry_days(idx, known=["2026-11-23", "2026-12-29"]) == {pd.Timestamp("2026-11-23")}


def test_cash_whole_shares_and_weights():
    p = panel({"A": [14000.0] * 30, "B": [100.0] * 30})
    sigs = [E.Signal(p.dates[10], "A", +1, hold=3), E.Signal(p.dates[10], "B", +1, hold=3)]
    tr, eq, op, sk = R.run_events_rs(p, sigs, 100_000, mode="cash", slots=10)   # slot = 10,000
    assert list(sk["ticker"]) == ["A"] and list(tr["ticker"]) == ["B"] and tr.iloc[0]["qty"] == 100
    w = pd.DataFrame([[0.5, 0.5]], index=[p.dates[5]], columns=["A", "B"])
    eq_w, hold, log = R.run_weights_rs(p, w, 40_000)
    assert dict(zip(hold["ticker"], hold["qty"])) == {"A": 1, "B": 199}
    assert eq_w.iloc[-1] < 40_000 and eq_w.iloc[-1] > 39_900            # only costs lost, prices flat
