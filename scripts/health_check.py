"""Mid-day system review: is the live scanner healthy?

Runs NEXT TO the scanner without disturbing it:
  * opens the database READ-ONLY (never writes, never locks it for long)
  * makes NO internet requests
  * lowers its own CPU priority

  python scripts/health_check.py               # one review now
  python scripts/health_check.py --watch 10    # repeat every 10 minutes (Ctrl+C to stop)
  python scripts/health_check.py --date 2026-10-09 --at 12:30   # review a past day up to a time

Each check prints PASS / WARN / FAIL with a one-line hint. A copy is saved to
data/reports/health_<date>_<HHMM>.txt.
"""
import _bootstrap  # noqa: F401
import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from app.config import load_config
from app.utils.time import SessionCalendar

ICON = {"PASS": "[ OK ]", "WARN": "[WARN]", "FAIL": "[FAIL]", "INFO": "[info]"}


def low_priority():
    """Below-normal CPU priority so the scanner always wins."""
    try:
        if os.name == "nt":
            import ctypes
            k = ctypes.windll.kernel32
            k.SetPriorityClass(k.GetCurrentProcess(), 0x00004000)   # BELOW_NORMAL_PRIORITY_CLASS
        else:
            os.nice(10)
    except Exception:
        pass


def open_ro(db_path: Path) -> sqlite3.Connection:
    uri = f"file:{db_path.as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def ts(v, tz=None):
    t = pd.Timestamp(v)
    if tz and t.tzinfo is None:
        t = t.tz_localize(tz)
    return t


class Review:
    def __init__(self):
        self.rows = []

    def add(self, level, name, msg, hint=""):
        self.rows.append((level, name, msg, hint))

    def worst(self):
        order = {"FAIL": 3, "WARN": 2, "PASS": 1, "INFO": 0}
        return max((order[r[0]] for r in self.rows), default=0)

    def render(self, title):
        out = [title, "=" * len(title)]
        for level, name, msg, hint in self.rows:
            out.append(f"{ICON[level]} {name:<22} {msg}")
            if hint and level in ("WARN", "FAIL"):
                out.append(f"{'':29}-> {hint}")
        w = self.worst()
        verdict = {3: "PROBLEM - see FAIL lines", 2: "RUNNING, with warnings", 1: "HEALTHY", 0: "no data"}[w]
        out += ["", f"OVERALL: {verdict}"]
        return "\n".join(out)


def review(cfg, cal, con, day, now_ist):
    R = Review()
    tz = cal.tz
    open_ts, close_ts = cal.session_open(day), cal.session_close(day)
    in_session = open_ts + pd.Timedelta(minutes=2) <= now_ist <= close_ts
    lo, hi = f"{day} 00:00:00", f"{day} 23:59:59"

    # ---------------------------------------------------------------- 1. heartbeat
    runs = pd.read_sql("SELECT started_at, as_of, mode, n_universe, n_scanned, n_filtered, n_candidates, "
                       "n_alerts, duration_ms, errors FROM scan_runs WHERE as_of BETWEEN ? AND ? "
                       "AND mode IN ('live','catchup') ORDER BY as_of", con, params=(lo, hi))
    if runs.empty:
        R.add("FAIL" if in_session else "INFO", "Heartbeat", "no scans recorded today",
              "scanner not started, or it is writing to a different database")
        return R
    runs["as_of"] = pd.to_datetime(runs["as_of"]).dt.tz_localize(tz)
    runs = runs[runs["as_of"] <= now_ist]
    live = runs[runs["mode"] == "live"]
    last = runs["as_of"].max()
    age = (now_ist - last).total_seconds() / 60
    if in_session:
        lvl = "PASS" if age <= 3 else "WARN" if age <= 6 else "FAIL"
        R.add(lvl, "Heartbeat", f"last scan {last:%H:%M} ({age:.0f} min ago)",
              "scanner may be stuck, crashed or the PC slept - check its window")
    else:
        R.add("INFO", "Heartbeat", f"last scan {last:%H:%M} (market closed now)")

    # ---------------------------------------------------------------- 2. minute coverage
    start = open_ts + pd.Timedelta(minutes=1)
    end = min(now_ist.floor("min") - pd.Timedelta(minutes=1), close_ts - pd.Timedelta(minutes=1))   # 15:29 = last bar
    if end > start:
        expected = pd.date_range(start, end, freq="1min")
        have = set(runs["as_of"])
        missing = [t for t in expected if t not in have]
        frac = 1 - len(missing) / len(expected)
        n_catch = int((runs["mode"] == "catchup").sum())
        lvl = "PASS" if frac >= 0.97 else "WARN" if frac >= 0.85 else "FAIL"
        gaps = _gaps(missing)
        R.add(lvl, "Minute coverage", f"{frac:.0%} of {len(expected)} minutes scanned "
              f"({n_catch} filled by catch-up)" + (f"; missing: {gaps}" if gaps else ""),
              "missing minutes = moves there were never checked; catch-up should fill them")

    # ---------------------------------------------------------------- 3. speed
    recent = live[live["as_of"] >= now_ist - pd.Timedelta(minutes=30)] if in_session else live
    if not recent.empty:
        d = recent["duration_ms"] / 1000
        p50, p90, mx = d.median(), d.quantile(0.9), d.max()
        slow = int((d > 60).sum())
        lvl = "PASS" if p90 <= 45 and slow == 0 else "WARN" if p90 <= 75 else "FAIL"
        R.add(lvl, "Scan speed", f"median {p50:.0f}s, p90 {p90:.0f}s, max {mx:.0f}s, "
              f">60s: {slow} (last {'30 min' if in_session else 'day'})",
              "slow scans skip minutes; usual causes: Yahoo throttling, battery saver, laptop busy")
        trend = live.set_index("as_of")["duration_ms"].resample("60min").median().dropna() / 1000
        if len(trend) >= 2:
            R.add("INFO", "Speed by hour", "  ".join(f"{t:%H}h {v:.0f}s" for t, v in trend.items()))

    # ---------------------------------------------------------------- 4. universe coverage
    tail = runs.tail(10)
    elig = (tail["n_universe"] - tail["n_filtered"]).median()
    scanned = tail["n_scanned"].median()
    if elig and elig > 0:
        cov = scanned / elig
        lvl = "PASS" if cov >= 0.95 else "WARN" if cov >= 0.8 else "FAIL"
        R.add(lvl, "Stock coverage", f"{scanned:.0f}/{elig:.0f} eligible stocks scanned per minute ({cov:.0%})",
              "many stocks without intraday bars - Yahoo partially failing")
    errs = []
    for e in tail["errors"].dropna():
        try:
            errs += json.loads(e)
        except Exception:
            pass
    if errs:
        R.add("WARN" if len(errs) > 20 else "INFO", "Scan errors", f"{len(errs)} in last 10 scans, e.g. {errs[0]}")

    # ---------------------------------------------------------------- 5. data provider
    since_utc = (now_ist - pd.Timedelta(minutes=30)).tz_convert("UTC").tz_localize(None)
    now_utc = now_ist.tz_convert("UTC").tz_localize(None)
    ph = pd.read_sql("SELECT provider, ok, latency_ms, error FROM provider_health WHERE ts >= ? AND ts <= ?", con,
                     params=(str(since_utc), str(now_utc)))
    if not ph.empty:
        for prov, g in ph.groupby("provider"):
            bad = g[g["ok"] == 0]
            # 23-Oct-2026: a renamed symbol (ICICIPRULI -> ICICILIFE) failed every minute, in a tiny
            # one-stock request, and showed as "kite FAIL". Those are symbol problems, not a broken feed.
            err = bad["error"].fillna("")
            single = err.str.contains(r"no intraday data for \w+'?\)?$", regex=True) | \
                ((err == "batch returned no valid data") & (bad["latency_ms"] < 100))
            names = sorted(set(err.str.extract(r"for ([A-Z0-9&\-]+)")[0].dropna()))
            fail = int((~single).sum())
            lat = g.loc[g["ok"] == 1, "latency_ms"].median() / 1000 if (g["ok"] == 1).any() else float("nan")
            lvl = "PASS" if fail == 0 else "WARN" if fail < 5 else "FAIL"
            extra = f" (+{int(single.sum())} for single missing symbol(s){': ' + ', '.join(names[:5]) if names else ''})" \
                if single.any() else ""
            R.add(lvl, f"Market data ({prov})", f"{len(g)} requests in 30 min, {fail} failed, median {lat:.1f}s{extra}",
                  f"{prov} errors - scans may be incomplete" + (" (token expired? run kite_login)" if prov == "kite" else ""))
    elif in_session:
        R.add("WARN", "Market data", "no provider records in last 30 min")

    # ---------------------------------------------------------------- 6. alerts
    al = pd.read_sql("SELECT alert_id, ticker, direction, first_detected, peak_move_pct, n_notifications, payload "
                     "FROM alerts WHERE trade_date = ?", con, params=(str(day),))
    n = len(al)
    hours = max(0.25, (min(now_ist, close_ts) - open_ts).total_seconds() / 3600)
    rate = n / hours
    lvl = "PASS" if rate <= 12 else "WARN"
    R.add(lvl if n else "INFO", "Alerts", f"{n} events today ({rate:.1f}/hour)"
          + (f", last at {pd.Timestamp(al['first_detected'].max()):%H:%M}" if n else ""),
          "unusually many alerts - market-wide day, or thresholds too loose")
    if n:
        pays = [json.loads(p) for p in al["payload"]]
        lags = [p.get("lag_minutes") for p in pays if p.get("lag_minutes") is not None]
        if lags:
            s = pd.Series(lags)
            lvl = "PASS" if s.median() <= 2 else "WARN"
            R.add(lvl, "Alert lag", f"median {s.median():.1f} min, worst {s.max():.1f} min "
                  "(alert printed vs data time)", "alerts reach you late - scans too slow")
        onset_delay = []
        for p in pays:
            po = (p.get("timing") or {}).get("price_onset")
            if po and p.get("scan_mode") == "live":
                onset_delay.append((pd.Timestamp(p["as_of"]) - pd.Timestamp(po)).total_seconds() / 60)
        if onset_delay:
            s = pd.Series(onset_delay)
            R.add("INFO", "Move age at alert", f"estimated move start -> first alert: median {s.median():.0f} min, "
                  f"worst {s.max():.0f} min (big = slow build-up or gap at open)")
        # sanity of the numbers inside alerts
        bad = []
        for p in pays:
            pr, pc = p.get("price"), p.get("prev_close")
            lo_, hi_ = p.get("intraday_low"), p.get("intraday_high")
            if not pr or not pc or pc <= 0:
                bad.append(f"{p['ticker']}: missing price/prev close")
            elif abs(p.get("return_pct", 0)) > 20:
                bad.append(f"{p['ticker']}: day move {p['return_pct']:+.1f}% (check prev close)")
            elif lo_ and hi_ and not (lo_ * 0.999 <= pr <= hi_ * 1.001):
                bad.append(f"{p['ticker']}: price outside day range")
        R.add("FAIL" if bad else "PASS", "Alert data sanity",
              "; ".join(bad[:4]) if bad else f"all {n} alerts have consistent price / prev close / range",
              "suspicious numbers - compare with Kite before trusting")
        both = al.groupby("ticker")["direction"].nunique()
        flips = list(both[both > 1].index)
        if flips:
            R.add("INFO", "Both directions", f"{len(flips)} stock(s) alerted UP and DOWN: {', '.join(flips[:6])}")
        late = [a for a, f in zip(al["alert_id"], al["first_detected"])
                if cfg.alert_thresholds.no_new_alerts_after
                and f"{pd.Timestamp(f):%H:%M}" > cfg.alert_thresholds.no_new_alerts_after]
        if late:
            R.add("WARN", "Late-session rule", f"{len(late)} new alert(s) after "
                  f"{cfg.alert_thresholds.no_new_alerts_after}: {', '.join(late[:4])}",
                  "the closing-session cut-off is not active - is the latest code running?")

    # ---------------------------------------------------------------- 7. alert files
    adir = cfg.resolve_path(cfg.alerts.json_directory)
    if adir.exists() and n:
        files = {p.stem.replace(".json", ""): p for p in adir.glob("*.json")}
        today_ids = set(al["alert_id"])
        missing_f = [a for a in today_ids if a not in files]
        empty = [p.name for p in adir.glob("*.json") if p.stat().st_size == 0 and p.stem in today_ids]
        corrupt = [p.name for p in adir.glob("*.corrupt")
                   if datetime.fromtimestamp(p.stat().st_mtime).date() == day]
        lvl = "PASS" if not (missing_f or empty or corrupt) else "WARN"
        R.add(lvl, "Alert JSON files", f"{len(today_ids) - len(missing_f)}/{len(today_ids)} written"
              + (f"; empty: {empty[:3]}" if empty else "") + (f"; corrupt: {corrupt[:3]}" if corrupt else ""),
              "alerts saved in the database but not as files - check disk / permissions")

    # ---------------------------------------------------------------- 8. feeds (background poller)
    nw = con.execute("SELECT MAX(fetched_ts) FROM news WHERE fetched_ts <= ?", (str(now_utc),)).fetchone()[0]
    if nw:
        t = ts(nw, "UTC").tz_convert(tz)
        mins = (now_ist - t).total_seconds() / 60
        lvl = "PASS" if mins <= 30 or not in_session else "WARN"
        R.add(lvl, "News feeds (RSS)", f"newest article stored {t:%H:%M} ({mins:.0f} min ago)",
              "no new articles for 30+ min - feed poller may have stopped (quiet news is also possible)")
    day_utc = pd.Timestamp(str(day)).tz_localize(tz).tz_convert("UTC").tz_localize(None)
    fl = con.execute("SELECT COUNT(*), MAX(published_ts) FROM filings WHERE published_ts >= ? AND published_ts <= ?",
                     (str(day_utc), str(now_utc))).fetchone()       # stored in UTC
    if fl and fl[0]:
        R.add("PASS", "NSE filings", f"{fl[0]} filings today, newest {ts(fl[1], 'UTC').tz_convert(tz):%H:%M}")
    elif in_session and now_ist > open_ts + pd.Timedelta(hours=1):
        R.add("WARN", "NSE filings", "no filings stored today", "filings poller may not be running")

    return R


def _gaps(missing):
    if not missing:
        return ""
    spans, s, p = [], missing[0], missing[0]
    for t in missing[1:]:
        if t - p > pd.Timedelta(minutes=1):
            spans.append((s, p))
            s = t
        p = t
    spans.append((s, p))
    txt = [f"{a:%H:%M}" if a == b else f"{a:%H:%M}-{b:%H:%M}" for a, b in spans]
    return ", ".join(txt[:6]) + (" ..." if len(txt) > 6 else "")


def run_once(cfg, cal, db_path, day, at, name=""):
    now_ist = cal.localize(pd.Timestamp(f"{day} {at}")) if at else cal.now()
    con = open_ro(db_path)
    try:
        R = review(cfg, cal, con, day, now_ist)
    finally:
        con.close()
    text = R.render(f"System review{' - ' + name.upper() if name else ''} {day} {now_ist:%H:%M}")
    print(text)
    out = cfg.resolve_path("data/reports/health")          # kept out of the main reports folder
    out.mkdir(parents=True, exist_ok=True)
    (out / f"health_{day}{'_' + name if name else ''}_{now_ist:%H%M}.txt").write_text(text, encoding="utf-8")
    return R.worst()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--watch", type=float, default=0, help="repeat every N minutes")
    ap.add_argument("--date", default=None)
    ap.add_argument("--at", default=None, help="HH:MM - review as if it were this time (past days)")
    ap.add_argument("--db", default=None, help="path to the SQLite file (default: from config)")
    ap.add_argument("--name", default="", help="label shown in the review, e.g. kite / yahoo")
    a = ap.parse_args()
    low_priority()
    cfg = load_config()
    cal = SessionCalendar(cfg.session)
    url = cfg.database.url
    db_path = Path(a.db) if a.db else Path(url.replace("sqlite:///", ""))
    if not db_path.is_absolute():
        db_path = cfg.resolve_path(str(db_path))
    if not db_path.exists():
        sys.exit(f"database not found: {db_path}")
    if db_path.stem != "stock_intel":                        # e.g. data/kite.db -> data/kite_alerts
        cfg.alerts.json_directory = str(db_path.with_name(db_path.stem + "_alerts"))
    day = pd.Timestamp(a.date).date() if a.date else cal.now().date()
    while True:
        try:
            worst = run_once(cfg, cal, db_path, day, a.at, a.name)
        except sqlite3.OperationalError as exc:      # DB busy for a moment: just try again later
            print(f"(database busy: {exc}; will retry)")
            worst = 0
        if not a.watch:
            sys.exit(2 if worst == 3 else 0)
        print(f"\nnext review in {a.watch:g} min (Ctrl+C to stop)\n")
        time.sleep(a.watch * 60)


if __name__ == "__main__":
    main()
