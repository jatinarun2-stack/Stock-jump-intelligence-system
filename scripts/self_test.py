"""Self-test on REAL market data: plant known jumps and check the engine finds them.

    python scripts/self_test.py              # downloads data from Yahoo, then tests
    python scripts/self_test.py --no-fetch   # reuse data already in data/market/

What it does
1. Downloads real 1-minute and daily NSE data (Yahoo) for the universe.
2. Picks the last COMPLETE trading day.
3. Replays that day as it really happened → "baseline" (any real alerts are listed for you to check).
4. Makes a copy of the data and plants two artificial events in quiet stocks:
       stock A: +6 % over 5 minutes at 11:30, volume 5× normal
       stock B: −5 % over 5 minutes at 13:45, volume 5× normal
   and replays the day again.
5. PASS if both planted events are detected within 5 minutes, with the right
   direction and start time, and alerts on all other stocks are unchanged.

The planted moves sit on top of real price noise and real volume patterns,
so this checks the whole engine (data → metrics → score → gate → alert)
under real conditions.
"""
import _bootstrap  # noqa: F401
import argparse
import math
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from app.config import load_config
from app.data.market.csv_provider import CSVProvider, safe_name, write_csv
from app.data.market.fallback import FallbackMarketDataProvider
from app.replay import replay_day
from app.scanner import Scanner, load_universe
from app.utils.time import SessionCalendar

PLANTS = [("11:30", +0.06), ("13:45", -0.05)]   # (time, log-return)
DURATION_MIN, VOL_MULT, MAX_DELAY_MIN = 5, 5.0, 5


def last_complete_day(intraday_dir: Path, cal: SessionCalendar, probe: str):
    df = pd.read_csv(intraday_dir / f"{safe_name(probe)}.csv", parse_dates=["timestamp"])
    ts = pd.DatetimeIndex(df["timestamp"])
    ts = ts.tz_localize(cal.tz) if ts.tz is None else ts.tz_convert(cal.tz)
    counts = pd.Series(1, index=ts).groupby(ts.date).count()
    full = [d for d, n in counts.items() if n >= 300 and cal.is_trading_day(d)]
    today = pd.Timestamp.now(tz=cal.tz)
    if cal.is_open(today):                       # today's session is not complete yet
        full = [d for d in full if d < today.date()]
    if len(full) < 2:
        sys.exit("Not enough complete 1-minute sessions in the data. Run without --no-fetch.")
    return full[-1], len(full)


def plant(intraday: pd.DataFrame, day, hhmm: str, mag: float, cal: SessionCalendar) -> pd.DataFrame:
    df = intraday.copy()
    cols = ["open", "high", "low", "close", "volume"]
    df[cols] = df[cols].astype(float)          # real Yahoo CSVs store volume as integers
    t0 = cal.session_open(day).replace(hour=int(hhmm[:2]), minute=int(hhmm[3:]))
    sel = (df.index >= t0) & (df.index.date == day)
    m = ((df.index[sel] - t0).total_seconds() / 60).values
    factor = np.exp(mag * np.minimum(1.0, (m + 1) / DURATION_MIN))
    for c in ("open", "high", "low", "close"):
        df.loc[sel, c] = df.loc[sel, c].values * factor
    # add (VOL_MULT-1) × the stock's TYPICAL minute volume, so "5× normal" holds even on a quiet day
    typical = float(df.loc[df.index.date != day, "volume"].median() or df["volume"].median())
    df.loc[sel, "volume"] = df.loc[sel, "volume"].values + (VOL_MULT - 1) * typical * np.exp(-m / 45)
    return df


def run_day(cfg, cal, uni, directory: Path, day):
    prov = FallbackMarketDataProvider([CSVProvider(directory, cfg.session.timezone)])
    sc = Scanner(cfg, prov, uni, repo=None, sinks=[], calendar=cal, mode="replay")
    first = {}
    for r in replay_day(sc, day, step_min=1):
        for s in r.by_status("alert"):
            first.setdefault(s["ticker"], s)
    return first, sc


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--data-dir", default=None, help="CSV data directory (default: config market_data.csv_directory)")
    a = ap.parse_args()

    cfg = load_config(overrides={"alerts": {"sinks": []}})
    cal = SessionCalendar(cfg.session)
    uni = load_universe(cfg)
    src = Path(a.data_dir) if a.data_dir else cfg.resolve_path(cfg.market_data.csv_directory)

    if not a.no_fetch:
        print("Step 1/4  downloading real data from Yahoo (1-2 min)...")
        subprocess.run([sys.executable, str(Path(__file__).parent / "fetch_history.py"),
                        "--interval", "1m", "--days", "10"], check=False)
    probe = uni["ticker"].iloc[0]
    if not (src / "intraday" / f"{safe_name(probe)}.csv").exists():
        sys.exit(f"No data in {src}. Run: python scripts/fetch_history.py --interval 1m --days 10")

    day, n_sessions = last_complete_day(src / "intraday", cal, probe)
    print(f"Step 2/4  test day: {day}  ({n_sessions} complete 1-minute sessions available)")

    print("Step 3/4  replaying the REAL day (baseline)...")
    base, sc = run_day(cfg, cal, uni, src, day)

    # choose quiet, eligible stocks from different sectors for the plants
    moves = {}
    for t, c in sc.ctx.items():
        if not c.eligible:
            continue
        try:
            d = pd.read_csv(src / "intraday" / f"{safe_name(t)}.csv", parse_dates=["timestamp"]).set_index("timestamp")
            d.index = pd.DatetimeIndex(d.index)
            d.index = d.index.tz_localize(cal.tz) if d.index.tz is None else d.index.tz_convert(cal.tz)
            d = d[d.index.date == day]
            if len(d) > 300:
                moves[t] = abs(d["close"].iloc[-1] / c.stats.prev_close - 1)
        except Exception:
            pass
    quiet = sorted((t for t in moves if t not in base), key=moves.get)
    targets, used_sectors = [], set()
    for t in quiet:
        sec = sc.ctx[t].meta.get("sector")
        if sec not in used_sectors:
            targets.append(t)
            used_sectors.add(sec)
        if len(targets) == len(PLANTS):
            break
    if len(targets) < len(PLANTS):
        sys.exit("Could not find enough quiet eligible stocks to plant events in.")

    work = cfg.resolve_path("data/selftest_market")
    if work.exists():
        shutil.rmtree(work)
    shutil.copytree(src, work)
    for t, (hhmm, mag) in zip(targets, PLANTS):
        f = work / "intraday" / f"{safe_name(t)}.csv"
        d = pd.read_csv(f, parse_dates=["timestamp"]).set_index("timestamp")
        d.index = pd.DatetimeIndex(d.index)
        d.index = d.index.tz_localize(cal.tz) if d.index.tz is None else d.index.tz_convert(cal.tz)
        write_csv(work, "intraday", t, plant(d, day, hhmm, mag, cal))

    print(f"Step 4/4  replaying again with planted events in {targets[0]} and {targets[1]}...")
    inj, _ = run_day(cfg, cal, uni, work, day)

    # ------------------------------------------------------------- verdict
    print("\n" + "=" * 72)
    print(f"SELF-TEST ON REAL DATA  -  {day}")
    print("=" * 72)
    ok = True
    for t, (hhmm, mag) in zip(targets, PLANTS):
        t0 = cal.session_open(day).replace(hour=int(hhmm[:2]), minute=int(hhmm[3:]))
        want = "UP" if mag > 0 else "DOWN"
        hit = inj.get(t)
        if hit is None:
            ok = False
            print(f"  FAIL  {t:11s} planted {100*(math.exp(mag)-1):+.1f}% at {hhmm}  ->  NOT DETECTED")
            continue
        at = pd.Timestamp(hit["as_of"])
        delay = (at - t0).total_seconds() / 60
        onset = pd.Timestamp(hit["price_onset"]) if hit.get("price_onset") else None
        onset_err = abs((onset - t0).total_seconds() / 60) if onset is not None else 99
        got = "UP" if hit["direction"] > 0 else "DOWN"
        good = 0 <= delay <= MAX_DELAY_MIN and got == want and onset_err <= 2
        ok &= good
        print(f"  {'PASS' if good else 'FAIL'}  {t:11s} planted {100*(math.exp(mag)-1):+.1f}% at {hhmm}  ->  "
              f"alert at {at:%H:%M} (delay {delay:.0f} min), direction {got}, "
              f"estimated start {onset:%H:%M} , Jump Score {hit['jump']['score']:.0f}")
    others_base = {t for t in base}
    others_inj = {t for t in inj if t not in targets}
    same = others_base == others_inj
    ok &= same
    print(f"  {'PASS' if same else 'FAIL'}  other stocks: real-day alerts {sorted(others_base) or 'none'} "
          f"{'unchanged' if same else 'CHANGED -> ' + str(sorted(others_inj))}")
    print("-" * 72)
    print(f"RESULT: {'PASS - engine detects planted jumps on real data correctly' if ok else 'FAIL - send this output to Claude'}")
    print("=" * 72)
    if base:
        print("\nReal alerts on this day (check each on a 1-min chart / news):")
        for t, s in sorted(base.items(), key=lambda kv: kv[1]["as_of"]):
            print(f"  {pd.Timestamp(s['as_of']):%H:%M}  {t:11s} move {s['price']['move_pct']:+.2f}% "
                  f"({s['price']['anchor']})  Jump {s['jump']['score']:.0f}  start ~{pd.Timestamp(s['price_onset']):%H:%M}")
    else:
        print("\nNo real alerts on this day (normal on a quiet day).")
    shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
