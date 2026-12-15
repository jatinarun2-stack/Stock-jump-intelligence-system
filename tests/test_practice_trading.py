"""Practice-trading engine and book (no network)."""
import numpy as np
import pandas as pd
import pytest

from app.practice import engine as E
from app.practice.store import PracticeStore

TZ = "Asia/Kolkata"


def bars_from(closes, start="2026-10-15 09:15", highs=None, lows=None, vol=1000.0):
    idx = pd.date_range(pd.Timestamp(start).tz_localize(TZ), periods=len(closes), freq="1min")
    c = np.asarray(closes, float)
    o = np.concatenate([[c[0]], c[:-1]])
    h = np.maximum(o, c) if highs is None else np.asarray(highs, float)
    l = np.minimum(o, c) if lows is None else np.asarray(lows, float)
    return pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": vol}, index=idx)


S = E.PracticeSettings(capital=100_000, risk_per_trade_pct=0.5, breakeven_at_r=0, squareoff="15:20")


def ts(hm):
    return pd.Timestamp(f"2026-10-15 {hm}").tz_localize(TZ)


def test_long_target_hit():
    b = bars_from([100, 100, 101, 102, 103, 104])
    r = E.simulate(b, 1, ts("09:16"), 100, 99, 102, S)
    assert r["status"] == "closed" and r["reason"] == "TARGET" and r["exit_price"] == 102
    assert r["r"] == pytest.approx(2.0)


def test_short_stop_hit_and_both_in_one_bar_is_stop():
    b = bars_from([100, 100, 100], highs=[100, 100, 102], lows=[100, 100, 97])
    r = E.simulate(b, -1, ts("09:16"), 100, 101, 98, S)
    assert r["reason"] == "SL" and r["exit_price"] == 101 and r["r"] == pytest.approx(-1.0)


def test_gap_through_stop_exits_at_open():
    b = bars_from([100, 100, 97, 96])
    b.iloc[2, b.columns.get_loc("open")] = 97.5
    b.iloc[2, b.columns.get_loc("high")] = 97.6
    r = E.simulate(b, 1, ts("09:16"), 100, 99, 104, S)
    assert r["reason"] == "SL" and r["exit_price"] == 97.5


def test_breakeven_then_stopped_at_entry():
    s = E.PracticeSettings(breakeven_at_r=1.0, squareoff="15:20")
    b = bars_from([100, 100, 101.2, 100.5, 99.5])
    r = E.simulate(b, 1, ts("09:16"), 100, 99, 103, s)
    assert r["reason"] == "BREAKEVEN" and r["exit_price"] == 100 and r["r"] == 0


def test_no_look_ahead_in_replay():
    b = bars_from([100, 100, 100, 100, 110])          # target only reached in the 09:19 bar
    r = E.simulate(b, 1, ts("09:16"), 100, 99, 102, S, as_of=ts("09:19"))
    assert r["status"] == "open"
    r = E.simulate(b, 1, ts("09:16"), 100, 99, 102, S, as_of=ts("09:20"))
    assert r["status"] == "closed" and r["reason"] == "TARGET"
    assert E.price_at(b, ts("09:18")) == 100 and len(E.upto(b, ts("09:18"))) == 3


def test_squareoff_and_eod():
    b = bars_from([100] * 6, start="2026-10-15 15:17")
    r = E.simulate(b, 1, ts("15:18"), 100, 99, 105, S)
    assert r["reason"] == "SQUAREOFF" and r["exit_ts"] == ts("15:20")
    b2 = bars_from([100, 100.5], start="2026-10-15 10:00")
    r2 = E.simulate(b2, 1, ts("10:00"), 100, 99, 105, S, day_over=True)
    assert r2["reason"] == "EOD" and r2["exit_price"] == 100.5


def test_sizing_whole_shares_and_caps():
    z = E.size_position(500, 495, S)                   # risk Rs.500 / Rs.5 = 100 sh, value 50k = cap 100
    assert z["qty"] == 100
    z = E.size_position(500, 499, S)                   # risk allows 500 sh, 50% cap allows 100
    assert z["qty"] == 100 and "max position" in z["note"]
    assert E.size_position(100, 100, S)["qty"] == 0


def test_suggest_levels_vwap_and_clamp():
    b = bars_from([100, 101, 102, 103])
    lv = E.suggest_levels(103, 1, b, S)
    assert lv["sl"] < 103 and lv["target"] > 103 and S.min_stop_pct <= lv["stop_pct"] <= S.max_stop_pct
    lv = E.suggest_levels(103, -1, b, S)              # short above VWAP -> min stop
    assert lv["sl"] > 103 and lv["stop_pct"] == S.min_stop_pct


def test_charges_reasonable():
    c = E.est_charges(500, 505, 100, 1)                # ~Rs.1 lakh turnover intraday
    assert 10 < c < 60


def test_summary_and_groups():
    df = pd.DataFrame({"r_mult": [2, -1, -1, 2, 0], "net_pnl": [1000, -500, -500, 1000, 0],
                       "grade": ["A", "C", "C", "A", "B"]})
    s = E.summarize(df)
    assert s["trades"] == 5 and s["win_rate_pct"] == 40.0 and s["expectancy_R"] == 0.4 and s["profit_factor"] == 2.0
    g = E.group_table(df, "grade")
    assert g.iloc[0]["grade"] == "A"


def test_store_roundtrip(tmp_path):
    st = PracticeStore(tmp_path / "p.db")
    s = st.load_settings()
    s.capital = 50_000
    st.save_settings(s)
    assert st.load_settings().capital == 50_000
    tid = st.add_trade(mode="replay", session="x", scanner="k", day="2026-10-15", alert_id="A-1", ticker="ABC",
                       direction=1, entry_ts=ts("10:00"), entry_price=100.0, qty=10, sl_initial=99.0, target=102.0)
    t = st.trades(mode="replay", status="open")
    assert len(t) == 1 and t.iloc[0]["sl"] == 99.0 and t.iloc[0]["entry_ts"] == ts("10:00")
    st.update_trade(tid, status="closed", exit_price=102.0, net_pnl=-5.0)
    assert st.realised_today("replay", "x", "2026-10-15") == -5.0
    st.decide("replay", "x", "k", "2026-10-15", "A-1", "ABC", "SKIP", "late")
    st.decide("replay", "x", "k", "2026-10-15", "A-1", "ABC", "TAKE", "")
    assert st.decisions(session="x")["decision"].tolist() == ["TAKE"]


# --------------------------------------------------------------------------- portfolios (27-Oct-2026)
def test_old_book_migrates_to_main_with_backup(tmp_path):
    import sqlite3
    db = tmp_path / "p.db"
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE trades (id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT, session TEXT, scanner TEXT, day TEXT,
            alert_id TEXT, ticker TEXT, direction INTEGER, created_at TEXT, entry_ts TEXT, entry_price REAL, qty INTEGER,
            sl_initial REAL, sl REAL, target REAL, grade TEXT, catalyst_status TEXT, score_at_entry REAL,
            move_at_entry REAL, setup TEXT, reason TEXT, status TEXT DEFAULT 'open', exit_ts TEXT, exit_price REAL,
            exit_reason TEXT, gross_pnl REAL, charges REAL, net_pnl REAL, r_mult REAL, mfe_pct REAL, mae_pct REAL,
            lesson TEXT);
        CREATE TABLE decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT, session TEXT, scanner TEXT, day TEXT,
            alert_id TEXT, ticker TEXT, decision TEXT, reason TEXT, decided_at TEXT, clock_ts TEXT,
            UNIQUE(session, alert_id));
        INSERT INTO trades (mode, session, day, ticker, status, net_pnl) VALUES ('replay','s1','2026-10-21','ABC','closed',120);
        INSERT INTO decisions (mode, session, alert_id, decision) VALUES ('replay','s1','A-1','TAKE');
        INSERT INTO settings VALUES ('practice', '{"capital": 250000}');
    """)
    con.commit()
    con.close()
    st = PracticeStore(db)
    assert st.portfolio_names() == ["Main"]
    assert st.load_settings("Main").capital == 250000
    t = st.trades()
    assert len(t) == 1 and t.iloc[0]["portfolio"] == "Main" and t.iloc[0]["net_pnl"] == 120
    assert st.decisions(portfolio="Main")["decision"].tolist() == ["TAKE"]
    assert list(tmp_path.glob("p_before_portfolios_*.db"))
    PracticeStore(db)                                   # second open: no new backup, nothing changes
    assert len(list(tmp_path.glob("p_before_portfolios_*.db"))) == 1 and len(st.trades()) == 1


def test_portfolios_are_separate(tmp_path):
    st = PracticeStore(tmp_path / "p.db")
    st.create_portfolio("Catalyst 5L", "sirf HIGH/MED", E.PracticeSettings(capital=500_000),
                        E.PortfolioRules(catalyst="high_med"))
    with pytest.raises(ValueError):
        st.create_portfolio("catalyst 5l")
    assert st.load_settings("Catalyst 5L").capital == 500_000 and st.load_settings("Main").capital == 100_000
    assert st.load_rules("Catalyst 5L").catalyst == "high_med"
    for pf, pnl in (("Main", -300.0), ("Catalyst 5L", 900.0)):
        st.add_trade(portfolio=pf, mode="live", session="live-x", day="2026-10-27", alert_id="A-1", ticker="ABC",
                     direction=1, entry_ts=ts("10:00"), entry_price=100.0, qty=10, sl_initial=99.0, target=102.0,
                     status="closed", net_pnl=pnl)
        st.decide("live", "live-x", "k", "2026-10-27", "A-1", "ABC", "TAKE", "", portfolio=pf)
    assert st.realised_today("live", None, "2026-10-27", "Main") == -300.0
    assert st.realised_today("live", None, "2026-10-27", "Catalyst 5L") == 900.0
    assert len(st.trades()) == 2 and len(st.decisions(session="live-x")) == 2
    st.update_portfolio("Catalyst 5L", archived=True)
    assert st.portfolio_names() == ["Main"] and len(st.portfolio_names(include_archived=True)) == 2
    with pytest.raises(ValueError):
        st.update_portfolio("Main", archived=True)


def test_strategy_rules():
    a = {"direction": -1, "catalyst_status": "NONE_FOUND", "first_score": 70.0}
    assert E.rule_problems(E.PortfolioRules(), a, ts("10:00"), -1) == []
    r = E.PortfolioRules(direction="up", catalyst="high_med", start="09:30", end="14:00", min_score=75,
                         allow_fade=False, max_trades_per_day=2)
    p = E.rule_problems(r, a, ts("09:20"), 1, trades_today=2)
    assert len(p) == 6
    ok = {"direction": 1, "catalyst_status": "HIGH", "first_score": 80.0}
    assert E.rule_problems(r, ok, ts("10:00"), 1, trades_today=1) == []


def test_drawdown_and_portfolio_stats():
    dd = E.max_drawdown(pd.Series([1000, -500, -1000, 2000]), 100_000)
    assert dd["dd_rs"] == -1500 and dd["dd_pct"] == pytest.approx(-1500 / 101_000 * 100, abs=0.01)
    df = pd.DataFrame({"r_mult": [1, -1], "net_pnl": [2000, -1000],
                       "exit_ts": [ts("10:00"), ts("11:00")]})
    s = E.portfolio_stats(df, 50_000)
    assert s["return_pct"] == 2.0 and s["dd_rs"] == -1000
    assert E.portfolio_stats(pd.DataFrame(), 50_000)["trades"] == 0


def test_volume_rule_and_first_alert_volume(tmp_path):
    import json
    import sqlite3
    from app.practice import feed as F
    r = E.PortfolioRules(min_volume_multiple=10)
    assert E.rule_problems(r, {"direction": 1, "vol_mult": 12.0}) == []
    assert E.rule_problems(r, {"direction": 1, "vol_mult": 4.0}) and E.rule_problems(r, {"direction": 1})
    assert "volume >= 10x" in r.describe()
    db = tmp_path / "k.db"
    c = sqlite3.connect(db)
    c.executescript("""CREATE TABLE alerts (alert_id, ticker, trade_date, direction, first_detected, last_updated,
        peak_score, peak_move_pct, last_move_pct, n_updates, status, catalyst_status, payload);
        CREATE TABLE alert_updates (alert_id, as_of, jump_score, return_pct, action);
        CREATE TABLE detections (ticker, as_of, status, volume_multiple);""")
    c.execute("INSERT INTO alerts VALUES ('ABC-20261028-UP','ABC','2026-10-28',1,'2026-10-28 09:40:00',"
              "'2026-10-28 10:00:00',80,3,3,2,'open','NONE_FOUND',?)", (json.dumps({"prev_close": 100}),))
    c.execute("INSERT INTO alert_updates VALUES ('ABC-20261028-UP','2026-10-28 09:40:00',80,3,'new')")
    for t, v in (("09:30:00", 50.0), ("09:40:00", 12.3), ("10:00:00", 4.0)):
        c.execute("INSERT INTO detections VALUES ('ABC', ?, 'alert', ?)", (f"2026-10-28 {t}", v))
    c.commit()
    c.close()
    a = F.load_alerts(db, "2026-10-28")
    assert a.iloc[0]["vol_mult"] == 12.3          # the first ALERT row, not earlier / later ones
