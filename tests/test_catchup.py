from datetime import date, timedelta

import pandas as pd

from app.catchup import catch_up, last_scan_time
from app.config import load_config
from app.data.market.synthetic import InjectedEvent, SyntheticMarket, SyntheticProvider
from app.database.repository import Repository
from app.scanner import Scanner, load_universe
from app.utils.time import SessionCalendar


def test_catch_up_finds_move_that_happened_while_asleep():
    cfg = load_config(overrides={"alerts": {"sinks": []}})
    cal = SessionCalendar(cfg.session)
    uni = load_universe(cfg)
    d = date(2026, 10, 6)
    m = SyntheticMarket(uni, cal, d - timedelta(days=150), d, intraday_days=8, seed=9,
                        events=[InjectedEvent("company", d, "10:35", 0.07, "TATAPOWER", volume_multiple=6)])
    repo = Repository("sqlite:///:memory:")
    calls = {"n": 0}
    prov = SyntheticProvider(m)
    real = prov.get_intraday_batch

    def counting(*a, **k):
        calls["n"] += 1
        return real(*a, **k)
    prov.get_intraday_batch = counting
    sc = Scanner(cfg, prov, uni, repo=repo, sinks=[], calendar=cal)
    sc.scan(cal.session_open(d).replace(hour=10, minute=20))          # last scan before the laptop slept
    calls["n"] = 0
    msgs = []
    res = catch_up(sc, cal.session_open(d).replace(hour=10, minute=21),
                   cal.session_open(d).replace(hour=10, minute=50), printer=msgs.append)
    assert calls["n"] == 1                                            # ONE download for the whole gap
    notes = [n for r in res for n in r.notifications if n["ticker"] == "TATAPOWER"]
    assert notes, "move during the gap should be found"
    first = notes[0]
    assert first["scan_mode"] == "catchup"
    t = pd.Timestamp(first["as_of"])
    assert cal.session_open(d).replace(hour=10, minute=35) <= t <= cal.session_open(d).replace(hour=10, minute=40)
    onset = pd.Timestamp(first["timing"]["price_onset"])
    assert abs((onset - cal.session_open(d).replace(hour=10, minute=35)).total_seconds()) <= 120
    assert sc.mode == "live" and sc.provider is prov                   # restored afterwards
    assert last_scan_time(repo, d, cal.tz).strftime("%H:%M") == "10:50"
    from app.alerts.formatter import render_terminal
    assert "[CATCH-UP · happened at" in render_terminal(first)


def test_empty_scans_do_not_count_as_scanned():
    from datetime import date
    import pandas as pd
    from app.catchup import last_scan_time
    from app.database.repository import Repository
    repo = Repository("sqlite:///:memory:")
    tz = "Asia/Kolkata"
    d = date(2026, 11, 23)
    for hm, n in (("12:40", 488), ("13:22", 0), ("13:23", 0)):          # internet down after 12:40
        rid = repo.start_scan_run(started_at=pd.Timestamp.now(tz="UTC"),
                                  as_of=pd.Timestamp(f"2026-11-23 {hm}").tz_localize(tz), mode="live", n_universe=495)
        repo.finish_scan_run(rid, n_scanned=n, n_filtered=0, n_candidates=0, n_alerts=0, duration_ms=5.0, errors=[])
    assert last_scan_time(repo, d, tz).strftime("%H:%M") == "12:40"
