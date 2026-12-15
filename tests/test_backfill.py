"""Back-filling a missed day / part of a day after market hours (no network)."""
from datetime import date, timedelta

import pandas as pd

from app import backfill as B
from app.config import load_config
from app.data.market.synthetic import InjectedEvent, SyntheticMarket, SyntheticProvider
from app.database.repository import Repository
from app.scanner import Scanner, load_universe
from app.utils.time import SessionCalendar


def sc_idx(uni):
    return sorted({x for x in uni.get("sector_index", []) if isinstance(x, str)})


def test_missing_minutes_and_window():
    d = date(2026, 10, 6)
    m = B.missing_minutes(d, {"09:16", "09:17"}, "09:16", "09:20")
    assert [t.strftime("%H:%M") for t in m] == ["09:18", "09:19", "09:20"] and str(m[0].tz) == "Asia/Kolkata"
    assert len(B.missing_minutes(d, set())) == 374                    # 09:16 .. 15:29, like a live day
    cfg = load_config()
    cal = SessionCalendar(cfg.session)
    s, e = B.history_window(cal, d, 20)
    assert s < cal.session_open(d) - pd.Timedelta(days=25) and e == cal.session_close(d)


def test_local_history_used_only_if_it_covers_the_window(tmp_path):
    idx = pd.date_range(pd.Timestamp("2026-10-01 09:15").tz_localize("Asia/Kolkata"), periods=3, freq="1min")
    df = pd.DataFrame({"ts": idx.strftime("%Y-%m-%d %H:%M:%S%z"), "open": 1.0, "high": 1.0, "low": 1.0,
                       "close": 1.0, "volume": 5.0})
    df.to_csv(tmp_path / "ABC.csv.gz", index=False)
    s = idx[0]
    assert B.load_local_minutes(tmp_path, "ABC", s, idx[-1] + pd.Timedelta(minutes=1)) is not None
    assert B.load_local_minutes(tmp_path, "ABC", s, s + pd.Timedelta(days=5)) is None     # ends too early
    assert B.load_local_minutes(tmp_path, "XYZ", s, s) is None


def test_backfill_fills_only_the_gap_and_continues_the_day():
    cfg = load_config(overrides={"alerts": {"sinks": []}, "universe": {"file": "config/universe/nifty_sample.csv"}})
    cal = SessionCalendar(cfg.session)
    uni = load_universe(cfg)
    d = date(2026, 10, 6)
    m = SyntheticMarket(uni, cal, d - timedelta(days=150), d, intraday_days=25, seed=9,
                        events=[InjectedEvent("company", d, "10:35", 0.07, "TATAPOWER", volume_multiple=6)])
    prov = SyntheticProvider(m)
    repo = Repository("sqlite:///:memory:")
    live = Scanner(cfg, prov, uni, repo=repo, sinks=[], calendar=cal)
    for ts in pd.date_range(cal.session_open(d) + pd.Timedelta(minutes=1), periods=5, freq="1min"):
        live.scan(ts)                                                  # the day started, then the PC died

    with repo.engine.connect() as c:
        done = {str(r[0])[11:16] for r in c.exec_driver_sql("SELECT as_of FROM scan_runs")}
    todo = B.missing_minutes(d, done, "09:16", "10:50", cal.tz)
    assert len(todo) == 95 - 5 and todo[0].strftime("%H:%M") == "09:21"

    start, end = B.history_window(cal, d, cfg.statistics.volume_profile_max_days)
    names = list(uni["ticker"]) + [cfg.universe.benchmark_index] + list(sc_idx(uni))
    snap = prov.get_intraday_batch(names, start, end)
    bp = B.BackfillProvider(snap, [prov])
    assert not hasattr(bp, "official_prev_close")
    sc = Scanner(cfg, bp, uni, repo=repo, sinks=[], calendar=cal, mode="live")
    msgs = []
    res = B.run(sc, d, todo, printer=msgs.append, progress_every=0)
    assert len(res) == 90 and sc.mode == "live"
    notes = [n for r in res for n in r.notifications if n["ticker"] == "TATAPOWER"]
    assert notes and notes[0]["scan_mode"] == "catchup"
    t = pd.Timestamp(notes[0]["as_of"])
    assert cal.session_open(d).replace(hour=10, minute=35) <= t <= cal.session_open(d).replace(hour=10, minute=41)
    assert any("TATAPOWER" in x for x in msgs)
    with repo.engine.connect() as c:
        rows = list(c.exec_driver_sql("SELECT as_of, mode FROM scan_runs"))
    mins = [str(r[0])[11:16] for r in rows]
    assert len(mins) == len(set(mins)) == 95                            # nothing scanned twice
    assert {r[1] for r in rows} == {"live", "catchup"}
    assert B.run(sc, d, []) == []
