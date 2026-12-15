"""End-of-day check: did the scanner flag the stocks that actually moved?

  python scripts/daily_report.py                    # today
  python scripts/daily_report.py --date 2026-10-07
  python scripts/daily_report.py --db data/replay.db --no-fetch   # replay database, no internet

For every stock in the universe it prints:
  day_move_%   actual close-to-close move (Yahoo daily data; needs internet)
  best_score   highest Jump Score the scanner gave it that day (blank = never reached 50)
  status       best status reached: alert > candidate > market_wide > (none)
  first_alert  time of the first alert
  verdict      a quick sanity label to review by hand

It also saves the table as CSV in data/reports/ so you can keep a validation log.
"""
import _bootstrap  # noqa: F401
import argparse
import json
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
from sqlalchemy import create_engine, text

from app.config import load_config
from app.scanner import load_universe
from app.utils.time import SessionCalendar

RANK = {"alert": 3, "candidate": 2, "market_wide": 1}


def _grade(payload) -> str:
    try:
        q = (json.loads(payload) if isinstance(payload, str) else payload or {}).get("quality") or {}
        return q.get("grade", "") or ""
    except Exception:
        return ""


def _catalyst(payload) -> str:
    """'RESULTS (HIGH 88)' / 'NONE' - the Phase 4 verdict stored with the alert."""
    try:
        c = (json.loads(payload) if isinstance(payload, str) else payload or {}).get("catalyst") or {}
        st = c.get("status") or ""
        if st in ("HIGH", "MEDIUM", "LOW"):
            return f"{c.get('category')} ({st} {c.get('confidence', 0):.0f})"
        return "NONE" if st == "NONE_FOUND" else ""
    except Exception:
        return ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=date.today().isoformat())
    ap.add_argument("--db", default=None, help="SQLite URL or path (default: config database)")
    ap.add_argument("--no-fetch", action="store_true", help="skip downloading actual daily moves")
    ap.add_argument("--big-move", type=float, default=3.0, help="%% move that counts as 'big' for the check")
    ap.add_argument("--tag", default=None, help="suffix for the output file (default: test database name)")
    a = ap.parse_args()
    cfg = load_config()
    url = a.db or cfg.database.url
    if not url.startswith("sqlite") and not url.startswith("postgres"):
        url = f"sqlite:///{url}"
    eng = create_engine(url)
    day = a.date

    with eng.connect() as c:
        det = pd.read_sql(text("SELECT ticker, as_of, status, jump_score, return_pct, metrics FROM detections"), c)
        alerts = pd.read_sql(text("SELECT alert_id, ticker, direction, first_detected, peak_move_pct, n_notifications, "
                                  "payload FROM alerts WHERE trade_date = :d"), c, params={"d": day})
        first_ret = pd.read_sql(text("SELECT alert_id, return_pct FROM alert_updates WHERE action = 'new' "
                                     "AND alert_id LIKE :p"), c, params={"p": f"%-{day.replace('-', '')}-%"})
    first_ret = dict(zip(first_ret["alert_id"], first_ret["return_pct"]))
    det["as_of"] = pd.to_datetime(det["as_of"], utc=True, format="mixed").dt.tz_convert(cfg.session.timezone)
    det = det[det["as_of"].dt.date.astype(str) == day]

    uni = load_universe(cfg)
    rows = []
    for t in uni["ticker"]:
        d = det[det["ticker"] == t]
        al = alerts[alerts["ticker"] == t]
        best = d.loc[d["status"].map(RANK).idxmax()] if not d.empty else None
        rows.append({
            "ticker": t,
            "best_score": round(d["jump_score"].max(), 1) if not d.empty else None,
            "status": best["status"] if best is not None else "",
            "max_move_seen_%": round(d.loc[d["return_pct"].abs().idxmax(), "return_pct"], 2) if not d.empty else None,
            "first_alert": pd.to_datetime(al["first_detected"].min()).strftime("%H:%M") if not al.empty else "",
            "alert_dir": ("UP" if int(al.sort_values("first_detected")["direction"].iloc[0]) > 0 else "DN")
                         if not al.empty else "",
            "day_%_at_alert": (round(first_ret.get(al.sort_values("first_detected")["alert_id"].iloc[0]), 2)
                               if not al.empty and first_ret.get(al.sort_values("first_detected")["alert_id"].iloc[0])
                               is not None else None),
            "n_notifications": int(al["n_notifications"].sum()) if not al.empty else 0,
            "quality": _grade(al.sort_values("first_detected")["payload"].iloc[0]) if not al.empty else "",
            "catalyst": _catalyst(al.sort_values("first_detected")["payload"].iloc[0]) if not al.empty else "",
        })
    rep = pd.DataFrame(rows)

    if not a.no_fetch:
        try:
            from app.data.market.yahoo import YahooProvider
            yp = YahooProvider(exchange=cfg.markets[0], tz=cfg.session.timezone, rate_limit_per_minute=60)
            d0 = date.fromisoformat(day)
            prev_day = SessionCalendar(cfg.session).previous_trading_day(d0)
            moves, stale = {}, 0
            tickers = list(uni["ticker"])
            try:
                daily = yp.get_daily_batch(tickers, d0 - timedelta(days=10), d0)   # batched: a few requests
            except Exception:
                daily = {}
            for t in tickers:
                df = daily.get(t)
                if df is None or len(df) < 2 or df.index[-1].date() != d0:
                    continue
                if df.index[-2].date() != prev_day:      # Yahoo daily gap: would compare to an older close
                    stale += 1
                    continue
                moves[t] = round(100 * (df["close"].iloc[-1] / df["close"].iloc[-2] - 1), 2)
            # Fallback (13-Oct-2026: Yahoo daily data lacked the previous day for EVERY stock, report came out
            # blank): use the last 1-minute bar of each day, the same repair the scanner applies each morning.
            missing = [t for t in tickers if t not in moves]
            n_fix = 0
            if missing:
                cal = SessionCalendar(cfg.session)
                try:
                    intr = yp.get_intraday_batch(missing, cal.session_open(prev_day),
                                                 cal.session_close(d0) + pd.Timedelta(minutes=1), "1m")
                except Exception:
                    intr = {}
                for t, b in intr.items():
                    if b is None or b.empty:
                        continue
                    loc = b.index.tz_convert(cfg.session.timezone) if b.index.tz is not None else b.index
                    dates = pd.Series(loc.date, index=b.index)
                    c_prev = b.loc[dates == prev_day, "close"]
                    c_now = b.loc[dates == d0, "close"]
                    if len(c_prev) and len(c_now):
                        moves[t] = round(100 * (float(c_now.iloc[-1]) / float(c_prev.iloc[-1]) - 1), 2)
                        n_fix += 1
            rep["day_move_%"] = rep["ticker"].map(moves)
            if stale or n_fix:
                print(f"(note: Yahoo daily data lacked {prev_day} for {stale} stock(s); day move rebuilt from "
                      f"1-minute bars for {n_fix}; still unknown: {len(tickers) - len(moves)})")
        except Exception as exc:
            print(f"(could not fetch actual moves: {exc})")
    if "day_move_%" not in rep:
        rep["day_move_%"] = None
    rep["day_move_%"] = pd.to_numeric(rep["day_move_%"], errors="coerce")
    rep["max_move_seen_%"] = pd.to_numeric(rep["max_move_seen_%"], errors="coerce")

    def verdict(r):
        big = pd.notna(r["day_move_%"]) and abs(r["day_move_%"]) >= a.big_move
        if r["status"] == "alert":
            return "ALERTED - check chart/news: was it a real, sudden, company-specific move?"
        if big and r["status"] == "market_wide":
            return "big move, judged sector/market-driven - check sector on that day"
        if big and r["status"] == "candidate":
            return "big move, reached candidate only - gradual move or weak volume? check chart"
        if big:
            return "BIG MOVE NOT FLAGGED - check: gradual drift? gap at open? data missing?"
        return ""

    rep["verdict"] = rep.apply(verdict, axis=1)

    def outcome(r):
        # How the alerted move ended the day: HELD (closed >= big-move in the alert's direction),
        # PARTLY (1 %..big-move that way), FADED (within +-1 %), REVERSED (closed the other way).
        if r["status"] != "alert" or pd.isna(r["day_move_%"]):
            return ""
        m = r["day_move_%"] * (1 if r["alert_dir"] == "UP" else -1)
        return "HELD" if m >= a.big_move else "PARTLY" if m >= 1 else "FADED" if m > -1 else "REVERSED"
    rep["outcome"] = rep.apply(outcome, axis=1)

    def after_alert(r):
        # % from the price at the FIRST alert to the close, in the alert's direction (+ = move continued)
        if r["status"] != "alert" or pd.isna(r["day_move_%"]) or pd.isna(r.get("day_%_at_alert")):
            return None
        sign = 1 if r["alert_dir"] == "UP" else -1
        return round(sign * 100 * ((1 + r["day_move_%"] / 100) / (1 + r["day_%_at_alert"] / 100) - 1), 2)
    rep["day_%_at_alert"] = pd.to_numeric(rep.get("day_%_at_alert"), errors="coerce")
    rep["after_alert_%"] = rep.apply(after_alert, axis=1)
    rep["alert_type"] = [("" if s != "alert" or pd.isna(x) else
                          "counter-trend" if (x < 0) == (d == "UP") and abs(x) >= 0.5 else "with-trend")
                         for s, x, d in zip(rep["status"], rep["day_%_at_alert"], rep["alert_dir"])]
    rep = rep.reindex(columns=["ticker", "day_move_%", "max_move_seen_%", "best_score", "status", "alert_dir",
                               "alert_type", "quality", "catalyst", "first_alert", "day_%_at_alert", "after_alert_%",
                               "n_notifications",
                               "outcome", "verdict"])
    sort_col = "day_move_%" if rep["day_move_%"].notna().any() else "max_move_seen_%"
    rep = rep.sort_values(by=sort_col, key=lambda s: s.abs().fillna(-1), ascending=False)

    pd.set_option("display.width", 200, "display.max_colwidth", 80, "display.max_rows", 500)
    print(f"\n=== Scanner validation report for {day} ===\n")
    print(rep.to_string(index=False))
    n_alert = (rep["status"] == "alert").sum()
    big = rep["day_move_%"].abs() >= a.big_move
    print(f"\nalerts: {n_alert}   stocks with |move| ≥ {a.big_move}%: {int(big.sum())}   "
          f"of those flagged (alert/candidate/market_wide): {int((big & (rep['status'] != '')).sum())}")
    oc = rep.loc[rep["outcome"] != "", "outcome"].value_counts()
    if len(oc):
        print("alert outcomes at the close: " + ", ".join(f"{k} {v}" for k, v in oc.items())
              + f"   (HELD = closed >= {a.big_move}% in the alert's direction)")
    aa = rep["after_alert_%"].dropna()
    if len(aa):
        print(f"after the alert (alert price -> close, in alert direction): median {aa.median():+.2f}%, "
              f"continued {int((aa > 0).sum())}/{len(aa)}, gave back > 1%: {int((aa < -1).sum())}")
        for kind, g in rep[rep["status"] == "alert"].groupby("alert_type"):
            g = g["after_alert_%"].dropna()
            if len(g):
                print(f"   {kind:13s}: {len(g)} alerts, median after-alert {g.median():+.2f}%")
        for gr, g in rep[(rep["status"] == "alert") & (rep["quality"] != "")].groupby("quality"):
            g = g["after_alert_%"].dropna()
            if len(g):
                print(f"   quality {gr}    : {len(g)} alerts, median after-alert {g.median():+.2f}%, "
                      f"continued {int((g > 0).sum())}/{len(g)}")
        al_rows = rep[(rep["status"] == "alert") & (rep["catalyst"] != "")]
        if len(al_rows):
            lab = al_rows["catalyst"].str.extract(r"\((HIGH|MEDIUM|LOW)")[0].fillna("NONE")
            for gr, g in al_rows.groupby(lab):
                g = g["after_alert_%"].dropna()
                if len(g):
                    print(f"   catalyst {gr:6s}: {len(g)} alerts, median after-alert {g.median():+.2f}%, "
                          f"continued {int((g > 0).sum())}/{len(g)}")
    if rep["day_move_%"].notna().any():
        med = rep["day_move_%"].median()
        print(f"market backdrop: median stock {med:+.2f}%  "
              f"(up >= {a.big_move}%: {int((rep['day_move_%'] >= a.big_move).sum())}, "
              f"down >= {a.big_move}%: {int((rep['day_move_%'] <= -a.big_move).sum())})")
    out = cfg.resolve_path("data/reports")
    out.mkdir(parents=True, exist_ok=True)
    tag = a.tag if a.tag is not None else (Path(a.db).stem if a.db and Path(a.db).stem != "stock_intel" else "")
    path = out / (f"validation_{day}_{tag}.csv" if tag else f"validation_{day}.csv")
    rep.to_csv(path, index=False)
    print(f"saved: {path}")


if __name__ == "__main__":
    main()
