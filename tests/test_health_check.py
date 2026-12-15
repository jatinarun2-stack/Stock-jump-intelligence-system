"""The mid-day review reads a live database without writing to it."""
import importlib.util
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from app.config import load_config
from app.data.market.synthetic import SyntheticMarket, SyntheticProvider
from app.database.repository import Repository
from app.scanner import Scanner, load_universe
from app.utils.time import SessionCalendar


def _load():
    p = Path(__file__).resolve().parents[1] / "scripts" / "health_check.py"
    spec = importlib.util.spec_from_file_location("health_check", p)
    m = importlib.util.module_from_spec(spec)
    import sys
    sys.path.insert(0, str(p.parent))
    spec.loader.exec_module(m)
    return m


def test_review_on_running_day(tmp_path):
    hc = _load()
    cfg = load_config(overrides={"alerts": {"sinks": []}})
    cal = SessionCalendar(cfg.session)
    d = date(2026, 10, 6)
    db = tmp_path / "t.db"
    repo = Repository(f"sqlite:///{db}")
    m = SyntheticMarket(load_universe(cfg), cal, d - timedelta(days=150), d, intraday_days=8, seed=2)
    sc = Scanner(cfg, SyntheticProvider(m), load_universe(cfg), repo=repo, sinks=[], calendar=cal, mode="live")
    t0 = cal.session_open(d)
    for k in range(1, 21):
        if k not in (8, 9, 10):                     # simulate 3 lost minutes
            sc.scan(t0 + pd.Timedelta(minutes=k))
    before = db.stat().st_mtime
    con = hc.open_ro(db)
    R = hc.review(cfg, cal, con, d, t0 + pd.Timedelta(minutes=21))
    con.close()
    rows = {r[1]: r for r in R.rows}
    assert rows["Heartbeat"][0] == "PASS"
    assert rows["Minute coverage"][0] == "WARN" and "08-" not in rows["Minute coverage"][2]
    assert "09:23-09:25" in rows["Minute coverage"][2]
    assert db.stat().st_mtime == before             # read-only
    try:
        hc.open_ro(db).execute("CREATE TABLE x(a)")
        raise AssertionError("should be read-only")
    except sqlite3.OperationalError:
        pass
