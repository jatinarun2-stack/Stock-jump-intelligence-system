"""BACKFILL - fill a missed day (or the missed part of a day) into data/kite.db, AFTER market hours.

  python scripts/backfill.py --date 2026-11-02              # only the minutes that are missing
  python scripts/backfill.py --date 2026-11-02 --from 14:10 --to 15:29
  python scripts/backfill.py --date 2026-11-02 --check      # only show what is missing, change nothing
  python scripts/backfill.py --date 2026-11-02 --no-report  # skip the daily report + ledger afterwards
  python scripts/backfill.py --since 2026-10-26             # every trading day since then that has gaps

What it does:
  1. finds the scan minutes of that day that are not in the database (09:16-15:29)
  2. loads that day's 1-minute bars + the ~20 sessions before it ONCE (data/history/minute if it
     covers the day, else Kite's historical API - Kite keeps ~60 days of minute data)
  3. runs the normal scanner for each missing minute, seeing only the bars closed by then
     (recorded as catch-up scans; alerts already raised that day continue, nothing is scanned twice)
  4. makes the daily report and the alert-ledger entry for that day
Not possible afterwards: early warnings (need live ticks); catalysts only from filings/news that
were stored (the feeds are polled once at the start). Refuses to run while the market is open
(the live scanner and this would share Kite's request limit). No orders, no buy/sell signals.
"""
import _bootstrap  # noqa: F401
import argparse
import logging
import os
import sqlite3
import subprocess
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from app import backfill as B
from app.config import load_config
from app.database.repository import Repository
from app.scanner import Scanner, load_universe
from app.utils.time import SessionCalendar

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


class NoSearchNews:
    """News service that only uses STORED news: web searches for an old move would return today's
    results and are slow."""

    def __init__(self, svc):
        self.svc = svc

    def news_context(self, ticker, onset, as_of, search=True):
        return self.svc.news_context(ticker, onset, as_of, search=False)

    def __getattr__(self, k):
        return getattr(self.svc, k)


def done_minutes(db: Path, day: str) -> set:
    con = sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    try:
        rows = con.execute("SELECT substr(as_of, 12, 5) FROM scan_runs WHERE as_of >= ? AND as_of < ? "
                           "AND duration_ms IS NOT NULL AND n_scanned > 0", (day, day + " 99")).fetchall()
    finally:
        con.close()
    return {r[0] for r in rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None)
    ap.add_argument("--since", default=None, help="check / fill every trading day from this date to the last "
                                                     "finished one")
    ap.add_argument("--from", dest="frm", default=None, help="first minute HH:MM (default 09:16)")
    ap.add_argument("--to", default=None, help="last minute HH:MM (default 15:29)")
    ap.add_argument("--db", default="data/kite.db")
    ap.add_argument("--check", action="store_true", help="only report what is missing")
    ap.add_argument("--no-report", action="store_true")
    ap.add_argument("--force-market-hours", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    if os.name == "nt":
        os.system("")
    cfg = load_config()
    cal = SessionCalendar(cfg.session)
    now = cal.now()
    if not a.date and not a.since:
        sys.exit("--date YYYY-MM-DD ya --since YYYY-MM-DD do")
    if a.since:
        last = now.date() if now >= cal.session_close(now.date()) + pd.Timedelta(minutes=1) \
            else now.date() - timedelta(days=1)
        days = [d for d in cal.trading_days(date.fromisoformat(a.since), last)]
        db = cfg.resolve_path(a.db)
        gaps = []
        print("Din        scans  chhoote")
        for d in days:
            dm = done_minutes(db, d.isoformat())
            n_done, n_miss = len(dm), len(B.missing_minutes(d, dm, a.frm, a.to, cal.tz))
            print(f"{d}  {n_done:5d}  {n_miss:5d}" + ("" if n_miss == 0 else "  <-- bharna hai"))
            if n_miss:
                gaps.append(d)
        if a.check or not gaps:
            print("Sab din poore." if not gaps else f"{len(gaps)} din mein gap (bharne ke liye --check hatao).")
            return
        for d in gaps:
            print(f"\n################ {d} ################")
            try:
                fill_day(cfg, cal, d, a, now)
            except SystemExit as exc:                  # one bad day must not stop the others
                print(f"   {d}: {exc}")
        return
    fill_day(cfg, cal, date.fromisoformat(a.date), a, now)


def fill_day(cfg, cal, day, a, now):
    db = cfg.resolve_path(a.db)
    a.date = day.isoformat()

    if not cal.is_trading_day(day):
        sys.exit(f"{day} trading day nahi tha (weekend / NSE holiday) - kuch bharna nahi.")
    if day > now.date() or (day == now.date() and now < cal.session_close(day) + pd.Timedelta(minutes=1)):
        sys.exit("Aaj ka market abhi khula hai - abhi scanner_kite.ps1 chalao, woh chhoote minute khud bharta hai. "
                 "Backfill market band hone ke baad chalao.")
    if cal.is_open(now) and not a.force_market_hours:
        sys.exit("Market khula hai: backfill aur live scanner Kite ki request limit share karte. "
                 "15:30 ke baad chalao.")
    if (now.date() - day).days > 58:
        sys.exit("Kite sirf ~60 din ka minute data deta hai - itna purana din nahi bhar sakta.")
    if not Path(db).exists():
        sys.exit(f"{db} nahi mila")

    done = done_minutes(db, a.date)
    todo = B.missing_minutes(day, done, a.frm, a.to, cal.tz)
    print(f"{a.date}: database mein {len(done)} scan minute(s) pehle se; chhoote: {len(todo)}"
          + (f"  ({todo[0]:%H:%M} ... {todo[-1]:%H:%M})" if todo else ""))
    if a.check or not todo:
        if not todo:
            print("Kuch bharna nahi - din poora hai.")
        return

    # ---------------------------------------------------------------- data: one load for the whole job
    uni = load_universe(cfg)
    idx = [cfg.universe.benchmark_index] + sorted({x for x in uni.get("sector_index", []) if isinstance(x, str)})
    names = list(dict.fromkeys(list(uni["ticker"]) + idx))
    start, end = B.history_window(cal, day, cfg.statistics.volume_profile_max_days)
    t0 = time.time()
    intraday, need = {}, []
    local = cfg.resolve_path("data/history/minute")
    for t in names:
        d = B.load_local_minutes(local, t, start, end, cal.tz)
        if d is not None and not d.empty:
            intraday[t] = d
        else:
            need.append(t)
    if intraday:
        print(f"   {len(intraday)} stocks ka minute data data\\history se mila")
    kite = None
    from app.data.market.kite import build_kite
    setup = build_kite(cfg, names, start_stream=False, history=None)
    kite = setup.provider
    if need:
        if kite is None:
            sys.exit(f"{len(need)} stocks ka data chahiye par {setup.message}. Pehle kite_login.py chalao.")
        # make Kite treat the whole day as history (historical API), not as 'today'
        kite.clock = lambda: (pd.Timestamp(day) + pd.Timedelta(days=1)).tz_localize(cal.tz)
        print(f"   {len(need)} stocks ka minute data Kite se ({start:%d-%b} se {end:%d-%b}) - "
              f"~{max(1, len(need) // 150)}-{max(2, len(need) // 80)} min lagenge...")
        got = kite.get_intraday_batch(need, start, end)
        intraday.update({t: d for t, d in got.items() if d is not None and not d.empty})
    have_day = sum(1 for d in intraday.values() if (d.index.date == day).any())
    print(f"   data ready: {have_day}/{len(names)} stocks ke paas {day} ki candles ({time.time() - t0:.0f}s)")
    if have_day < max(5, len(names) // 2):
        sys.exit("Is din ka minute data nahi mila - backfill ruk gaya (database mein kuch nahi likha).")

    daily_sources = []
    try:
        from app.data.market.yahoo import YahooProvider
        y = cfg.market_data.yahoo
        daily_sources.append(YahooProvider(exchange=cfg.markets[0], tz=cfg.session.timezone,
                                           rate_limit_per_minute=y.rate_limit_per_minute, batch_size=y.batch_size,
                                           threads=y.threads))
    except Exception as exc:
        print(f"   (Yahoo daily nahi: {exc}) - Kite se daily data")
    if kite is not None:
        kite.prev_closes = lambda tickers: {}          # quote API = TODAY's prev close: wrong for a past day
        kite.official_prev_close = {}
        daily_sources.append(kite)
    provider = B.BackfillProvider(intraday, daily_sources)

    # ---------------------------------------------------------------- scanner
    repo = Repository(f"sqlite:///{db}")
    news = filings = None
    if cfg.filings.enabled:
        try:
            from app.intelligence.filings_service import FilingsService
            filings = FilingsService(cfg, uni, repo=repo)
            n = filings.poll()
            print(f"   filings feed: {n} nayi filing(s) store hui")
        except Exception as exc:
            print(f"   (filings feed nahi mila: {exc!r}) - sirf pehle se stored filings")
    if cfg.news.enabled:
        try:
            from app.intelligence.news_search import NewsService
            svc = NewsService(cfg, uni, repo=repo)
            try:
                n = svc.poll_feeds()
                print(f"   news feeds: {n} naye article(s) store hue")
            except Exception as exc:
                print(f"   (news feeds nahi mile: {exc!r})")
            news = NoSearchNews(svc)
        except Exception as exc:
            print(f"   (news service nahi: {exc!r})")
    sc = Scanner(cfg, provider, uni, repo=repo, sinks=[], calendar=cal, mode="catchup", news_service=news,
                 filings_service=filings)
    print(f"   {len(todo)} minute(s) scanner se chala rahe hain...")
    t1 = time.time()
    res = B.run(sc, day, todo)
    n_new = sum(1 for r in res for p in r.notifications if p.get("action") == "new")
    print(f"BACKFILL DONE: {len(res)} scans, {n_new} naye alert(s), {time.time() - t1:.0f}s  "
          f"(catch-up ke roop mein darj; early warnings nahi bante)")

    if not a.no_report:
        py = sys.executable
        print("\n=== KITE report ===")
        subprocess.run([py, str(Path(__file__).with_name("daily_report.py")), "--date", a.date, "--db", str(a.db),
                        "--tag", "kite"])
        print("\n=== ALERT LEDGER ===")
        subprocess.run([py, str(Path(__file__).with_name("alert_ledger.py")), "--date", a.date])


if __name__ == "__main__":
    main()
