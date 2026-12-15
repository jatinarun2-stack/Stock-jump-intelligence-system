"""Live scanner: one scan per minute during market hours.

  python scripts/run_scanner.py            # loop during the session
  python scripts/run_scanner.py --once     # single scan now (works after hours on the last bars)
"""
import _bootstrap  # noqa: F401
import argparse
import logging
import os
import sys
import time
from pathlib import Path

import pandas as pd

from app.config import load_config
from app.data.market.factory import build_market_provider
from app.database.repository import Repository
from app.scanner import Scanner, load_universe
from app.utils.time import SessionCalendar


def keep_awake():
    """Windows: tell the OS this program is working, so it does not idle into sleep / modern standby
    while the scanner runs (released automatically when the process exits). No effect elsewhere."""
    if os.name != "nt":
        return
    try:
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_AWAYMODE_REQUIRED = 0x80000000, 0x00000001, 0x00000040
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED)
        print("power: Windows asked to stay awake while the scanner runs")
    except Exception as exc:
        print(f"power: could not ask Windows to stay awake ({exc!r})")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--as-of", default=None, help="ISO timestamp for --once (default: now)")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--no-news", action="store_true", help="disable the Phase 2 news lookup")
    ap.add_argument("--no-filings", action="store_true", help="disable the Phase 3 NSE filings lookup")
    ap.add_argument("--no-catchup", action="store_true",
                    help="do not replay minutes missed while the PC was asleep/off (default: replay them)")
    ap.add_argument("--db", default=None,
                    help="separate SQLite file for a TEST run, e.g. data/kite_test.db (main database untouched)")
    ap.add_argument("--alerts-dir", default=None, help="separate folder for alert JSON files (test runs)")
    ap.add_argument("--providers", default=None, help="override the data sources, e.g. 'kite' or 'kite,yahoo'")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO if a.verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config(a.config)
    if os.name == "nt":
        os.system("")          # switch on colours (ANSI) in the Windows console
    keep_awake()
    if a.db:
        cfg.database.url = f"sqlite:///{a.db}"
        cfg.alerts.json_directory = a.alerts_dir or str(Path(a.db).with_suffix("")) + "_alerts"
    elif a.alerts_dir:
        cfg.alerts.json_directory = a.alerts_dir
    if a.providers:
        cfg.market_data.providers = [x.strip() for x in a.providers.split(",") if x.strip()]
    if a.db or a.providers:
        print(f"database: {cfg.database.url} | alert files: {cfg.alerts.json_directory} | "
              f"data: {' -> '.join(cfg.market_data.providers)}")
    cal = SessionCalendar(cfg.session)
    repo = Repository(cfg.database.url)
    universe = load_universe(cfg)
    idx = [cfg.universe.benchmark_index] + sorted({x for x in universe.get("sector_index", []) if isinstance(x, str)})
    provider = build_market_provider(cfg, repo, tickers=list(universe["ticker"]) + idx, live=not a.once)
    news = None
    if cfg.news.enabled and not a.no_news:
        from app.intelligence.news_search import NewsService
        news = NewsService(cfg, universe, repo=repo)
    filings = None
    if cfg.filings.enabled and not a.no_filings:
        from app.intelligence.filings_service import FilingsService
        filings = FilingsService(cfg, universe, repo=repo)
    sc = Scanner(cfg, provider, universe, repo=repo, calendar=cal, mode="live", news_service=news,
                 filings_service=filings)

    if a.once:
        as_of = cal.localize(pd.Timestamp(a.as_of)) if a.as_of else cal.now()
        if not cal.is_open(as_of):
            as_of = min(as_of, cal.session_close(as_of.date())) if cal.is_trading_day(as_of.date()) \
                else cal.session_close(cal.previous_trading_day(as_of.date()))
        r = sc.scan(as_of)
        _summary(r)
        return

    print("scanner started - Ctrl+C to stop")
    kite = next((p for p in getattr(provider, "providers", [provider]) if getattr(p, "name", "") == "kite"), None)
    last_kite_warn = None
    delay = cfg.session.bar_close_delay_seconds
    if kite is not None:
        # live ticks arrive ~0.3 s after the exchange: a closed minute is final almost at once
        delay = min(delay, 2)
        if cfg.fast_watch.enabled:
            from app.fast_watch import FastWatch
            fw = cfg.fast_watch
            FastWatch(sc, kite, cal, every_seconds=fw.every_seconds, window_min=fw.window_minutes,
                      move_pct=fw.move_pct, volume_multiple=fw.volume_multiple, cooldown_min=fw.cooldown_minutes,
                      log_file=Path(cfg.alerts.json_directory) / f"early_{cal.now():%Y-%m-%d}.csv").start()
            print(f"   early warnings: every {fw.every_seconds:g} s from live ticks "
                  f"(move >= {fw.move_pct:g}% in {fw.window_minutes} min with volume >= {fw.volume_multiple:g}x)")
    from app.catchup import catch_up, last_scan_time
    last_scan = last_scan_time(repo, cal.now().date(), cal.tz)     # resume after a restart
    if last_scan is not None:
        print(f"   last scan today was at {last_scan:%H:%M}; missed minutes will be replayed")
    # Feed polling (NSE filings, deals, publisher RSS) runs in a background thread, so a slow website
    # never delays the minute scan (08-Oct-2026: polls ran in the scan loop).
    import threading
    stop = threading.Event()

    def poller():
        last_poll = last_fpoll = last_deals = None
        while not stop.is_set():
            now = cal.now()
            try:
                if filings is not None:
                    if last_fpoll is None or now - last_fpoll >= pd.Timedelta(minutes=cfg.filings.poll_every_minutes):
                        last_fpoll = now
                        n_new = filings.poll()
                        if n_new:
                            print(f"   filings: {n_new} new NSE filing(s) for universe companies stored")
                    if cfg.filings.deals_enabled and (last_deals is None or now - last_deals >= pd.Timedelta(hours=1)):
                        last_deals = now
                        n_new = filings.refresh_deals()
                        if n_new:
                            print(f"   deals: {n_new} new bulk/block deal(s) stored")
                if news is not None and (last_poll is None or now - last_poll
                                         >= pd.Timedelta(minutes=cfg.news.poll_feeds_every_minutes)):
                    last_poll = now
                    n_new = news.poll_feeds()
                    if n_new:
                        print(f"   news: {n_new} new article(s) about universe companies stored")
            except Exception as exc:  # polling must never stop the scanner
                print(f"   (feed polling error, will retry: {exc!r})")
            stop.wait(20)
    if filings is not None or news is not None:
        threading.Thread(target=poller, name="feed-poller", daemon=True).start()
    proc_start = cal.now()
    while True:
        now = cal.now()
        if not cal.is_open(now):
            # warm-up before the open: load history/volume profiles (takes minutes for Nifty 500)
            # so the first scans at 09:16 are not delayed
            today = now.date()
            if cal.is_trading_day(today) and sc.day != today and now < cal.session_open(today) \
                    and cal.session_open(today) - now <= pd.Timedelta(minutes=30):
                sc.prepare_day(today)
                continue
            time.sleep(30)
            continue
        now_min = now.floor("min")
        if now_min < cal.session_open(now_min.date()) + pd.Timedelta(minutes=1):
            # 09:15: no 1-minute bar has closed yet, nothing to scan
            time.sleep(max(1.0, (now_min + pd.Timedelta(minutes=1, seconds=delay)
                                 - cal.now()).total_seconds()))
            continue
        if last_scan is not None and last_scan.date() != now_min.date():
            last_scan = None
        gap_from = (last_scan + pd.Timedelta(minutes=1)) if last_scan is not None \
            else cal.session_open(now_min.date()) + pd.Timedelta(minutes=1)
        if not a.no_catchup and now_min - gap_from >= pd.Timedelta(minutes=2):
            # laptop slept / scanner started late / restarted: replay the missed minutes first
            try:
                catch_up(sc, gap_from, now_min - pd.Timedelta(minutes=1))
            except Exception as exc:  # never let catch-up stop live scanning
                print(f"   catch-up failed ({exc!r}); continuing live")
        r = sc.scan(now_min)
        _summary(r)
        if r.n_scanned > 0:
            last_scan = now_min
        else:
            # 23-Nov-2026: internet down -> 0 stocks prepared. Do not count this minute as scanned (catch-up
            # replays it once data is back) and prepare the day again on the next minute.
            print("   !! no stock could be scanned (no market data - internet down?). Day will be prepared "
                  "again next minute; these minutes are replayed automatically when data is back.")
            sc.day = None
        _log_timing(cfg, r, getattr(sc, "last_timing", None))
        if kite is not None:
            since = kite.stream_stale_since()
            # 23-Nov-2026: a fresh process has had no ticks yet ('silent since 09:15') - give the stream 5 min
            # before restarting again, otherwise it restarted every 33 s (71 times) while the internet was down
            if since is not None and cal.now() - since > pd.Timedelta(minutes=5) \
                    and cal.now() - proc_start > pd.Timedelta(minutes=5):
                if os.environ.get("SCANNER_AUTORESTART") == "1":
                    print(f"   !! Kite live stream silent since {since:%H:%M} - restarting the scanner to "
                          f"reconnect (missed minutes are replayed automatically)")
                    sys.exit(75)
                if last_kite_warn is None or cal.now() - last_kite_warn > pd.Timedelta(minutes=5):
                    last_kite_warn = cal.now()
                    print(f"   !! Kite live stream silent since {since:%H:%M} - using the backup source. "
                          f"Press Ctrl+C and start the scanner again to reconnect Kite "
                          f"(start_scanner.ps1 does this automatically).")
        nxt = now.floor("min") + pd.Timedelta(minutes=1, seconds=delay)
        time.sleep(max(1.0, (nxt - cal.now()).total_seconds()))


def _log_timing(cfg, r, tm):
    """29-Oct-2026: one line per live scan in data/reports/scan_timing_<date>.csv, and a breakdown on screen
    when a scan is slow - to find out why 10:00-12:00 scans take 20+ s. Never disturbs scanning."""
    if not tm:
        return
    try:
        f = cfg.resolve_path(f"data/reports/scan_timing_{r.as_of:%Y-%m-%d}.csv")
        f.parent.mkdir(parents=True, exist_ok=True)
        cols = ["data_s", "metrics_s", "evaluate_s", "news_filings_s", "recheck_s", "db_s", "alerts"]
        new = not f.exists()
        with open(f, "a", encoding="utf-8") as fh:
            if new:
                fh.write("as_of,total_s," + ",".join(cols) + "\n")
            fh.write(f"{r.as_of:%H:%M},{r.duration_ms / 1000:.2f}," + ",".join(str(tm.get(c, "")) for c in cols) + "\n")
        if r.duration_ms > 30_000:
            parts = sorted(((k, v) for k, v in tm.items() if k.endswith("_s")), key=lambda x: -x[1])
            print("   slow scan: " + ", ".join(f"{k[:-2]} {v:.0f}s" for k, v in parts[:4]))
    except Exception:
        pass


def _summary(r):
    top = sorted(r.snapshots, key=lambda s: -s["jump"]["score"])[:5]
    print(f"[{r.as_of:%H:%M}] scanned {r.n_scanned} (filtered {r.n_filtered}) in {r.duration_ms:.0f} ms; "
          f"alerts {len(r.notifications)}; top: " +
          ", ".join(f"{s['ticker']} {s['price']['ret_prev_close_pct']:+.1f}% J{s['jump']['score']:.0f}" for s in top))
    for e in r.errors[:5]:
        print("   error:", e)
    if r.n_scanned == 0:
        print("   no stock could be scanned - usually no market data reached the scanner. Check provider "
              "access (Yahoo is often throttled/blocked) or run scripts/fetch_history.py for CSV data. "
              "See DATA_SOURCES.md.")


if __name__ == "__main__":
    main()
