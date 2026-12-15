"""Back-test: run the LIVE scanner code over downloaded history, minute by minute (Step 2).

  python scripts/backtest_replay.py --data data/history_csv --out data/backtest --start 2026-08-19 --end 2026-10-21 --workers 2

Each worker replays whole days into its own SQLite file (no locking), with no news/filings
(not available for the past) and no alert sinks. The live databases are never touched.
"""
import _bootstrap  # noqa: F401
import argparse
import logging
import time
from datetime import date
from multiprocessing import Process
from pathlib import Path

import pandas as pd

from app.config import load_config
from app.database.repository import Repository
from app.replay import replay_day
from app.scanner import Scanner, load_universe
from app.utils.time import SessionCalendar


def worker(k: int, days, a):
    logging.basicConfig(level=logging.ERROR)
    cfg = load_config(a.config)
    cfg.market_data.providers = ["csv"]
    cfg.market_data.csv_directory = a.data
    cfg.alerts.sinks = []
    from app.data.market.csv_provider import CSVProvider
    provider = CSVProvider(a.data, tz=cfg.session.timezone)
    cal = SessionCalendar(cfg.session)
    repo = Repository(f"sqlite:///{Path(a.out) / f'bt_{k}.db'}")
    sc = Scanner(cfg, provider, load_universe(cfg), repo=repo, sinks=[], calendar=cal, mode="replay")
    import sqlite3
    dbf = Path(a.out) / f"bt_{k}.db"
    for d in days:
        con = sqlite3.connect(dbf)
        n_done = con.execute("SELECT count(*) FROM scan_runs WHERE as_of LIKE ? AND duration_ms IS NOT NULL",
                             (f"{d}%",)).fetchone()[0]
        if n_done >= 370:
            con.close()
            print(f"[w{k}] {d}: already done, skipped", flush=True)
            continue
        if n_done:                        # half-finished day (container restarted): start it again cleanly
            for tbl, col in (("detections", "as_of"), ("scan_runs", "as_of"), ("alert_updates", "as_of")):
                con.execute(f"DELETE FROM {tbl} WHERE {col} LIKE ?", (f"{d}%",))
            con.execute("DELETE FROM alerts WHERE trade_date LIKE ?", (f"{d}%",))
            con.commit()
        con.close()
        t0 = time.time()
        rs = replay_day(sc, d)
        n = sum(len(r.notifications) for r in rs)
        print(f"[w{k}] {d}: {len(rs)} scans, {n} alert notifications, {time.time() - t0:.0f} s", flush=True)


def one_day(args):
    """One day in a fresh process (memory is freed afterwards) into its own SQLite file."""
    d, a = args
    dbf = Path(a.out) / f"day_{d}.db"
    import sqlite3
    if dbf.exists():
        con = sqlite3.connect(dbf)
        try:
            n = con.execute("SELECT count(*) FROM scan_runs WHERE duration_ms IS NOT NULL").fetchone()[0]
        except sqlite3.Error:
            n = 0
        con.close()
        if n >= 370:
            return f"{d}: already done"
        dbf.unlink()                                  # half-finished: redo cleanly
    logging.basicConfig(level=logging.ERROR)
    cfg = load_config(a.config)
    cfg.market_data.providers = ["csv"]
    cfg.alerts.sinks = []
    from app.data.market.csv_provider import CSVProvider
    cal = SessionCalendar(cfg.session)
    sc = Scanner(cfg, CSVProvider(a.data, tz=cfg.session.timezone), load_universe(cfg),
                 repo=Repository(f"sqlite:///{dbf}"), sinks=[], calendar=cal, mode="replay")
    t0 = time.time()
    rs = replay_day(sc, d)
    return f"{d}: {len(rs)} scans, {sum(len(r.notifications) for r in rs)} alert notifications, {time.time() - t0:.0f} s"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--config", default=None)
    ap.add_argument("--dates", nargs="*")
    ap.add_argument("--skip", nargs="*", default=[], help="dates already replayed elsewhere")
    a = ap.parse_args()
    cfg = load_config(a.config)
    cal = SessionCalendar(cfg.session)
    days = [date.fromisoformat(x) for x in a.dates] if a.dates else \
        cal.trading_days(date.fromisoformat(a.start), date.fromisoformat(a.end))
    days = [d for d in days if d.isoformat() not in set(a.skip)]
    Path(a.out).mkdir(parents=True, exist_ok=True)
    print(f"back-test: {len(days)} days ({days[0]} .. {days[-1]}), {a.workers} workers", flush=True)
    from multiprocessing import Pool
    with Pool(a.workers, maxtasksperchild=1) as pool:
        for msg in pool.imap_unordered(one_day, [(d, a) for d in days]):
            print(msg, flush=True)


if __name__ == "__main__":
    main()
