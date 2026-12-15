"""Download Kite history for the back-test (Step 1). Read-only: no orders, no database writes.

  python scripts/history_download.py                # last 3 months of 1-minute candles + 1 year daily
  python scripts/history_download.py --months 6
  python scripts/history_download.py --check        # only report what is already downloaded

Saves to data/history/minute/<TICKER>.csv.gz and data/history/daily/<TICKER>.csv.gz
(separate folder - the scanner and both databases are not touched).
Resumable: run it again and it skips stocks that are complete. Run it AFTER market hours,
so it does not compete with the live scanner for Kite's 3 requests/second.
"""
import _bootstrap  # noqa: F401
import argparse
import os
import sys
import time
from datetime import timedelta

import pandas as pd

from app.config import load_config
from app.data.market.kite import IST, InstrumentMap, TokenStore
from app.data.market.ratelimit import TokenBucket
from app.scanner import load_universe

MINUTE_CHUNK_DAYS = 55          # Kite allows 60 days of minute candles per request
DAILY_DAYS = 400


def naive(ts) -> "datetime":  # noqa: F821
    """kiteconnect only formats a plain datetime (IST, no timezone)."""
    return pd.Timestamp(ts).tz_convert(IST).tz_localize(None).to_pydatetime()


def to_frame(rows) -> pd.DataFrame:
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    t = pd.to_datetime(df["date"])
    t = t.dt.tz_localize(IST) if t.dt.tz is None else t.dt.tz_convert(IST)
    df["ts"] = t.dt.strftime("%Y-%m-%d %H:%M:%S%z")
    return df[["ts", "open", "high", "low", "close", "volume"]]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=int, default=3)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--force-market-hours", action="store_true")
    a = ap.parse_args()
    cfg = load_config()
    out = cfg.resolve_path("data/history")
    (out / "minute").mkdir(parents=True, exist_ok=True)
    (out / "daily").mkdir(parents=True, exist_ok=True)

    uni = load_universe(cfg)
    idx = [cfg.universe.benchmark_index] + sorted({x for x in uni.get("sector_index", []) if isinstance(x, str)})
    names = list(dict.fromkeys(list(uni["ticker"]) + idx))
    now = pd.Timestamp.now(tz=IST)
    end = now.normalize()                                    # up to the end of YESTERDAY: no partial day
    start = end - pd.DateOffset(months=a.months)

    def done(t):
        p = out / "minute" / f"{t}.csv.gz"
        return p.exists() and (out / "daily" / f"{t}.csv.gz").exists() and p.stat().st_size > 200

    todo = [t for t in names if not done(t)]
    print(f"history: {len(names) - len(todo)}/{len(names)} instruments already downloaded "
          f"({start:%d-%b-%Y} -> {end - timedelta(days=1):%d-%b-%Y}) in {out}")
    if a.check or not todo:
        return
    if "09:00" <= f"{now:%H:%M}" < "15:35" and now.weekday() < 5 and not a.force_market_hours:
        sys.exit("market hours: run this after 15:35 so the live scanner keeps Kite's full rate "
                 "(or add --force-market-hours)")

    api_key = os.environ.get("KITE_API_KEY", "").strip()
    token = TokenStore(cfg.resolve_path(cfg.market_data.kite.token_file)).load()
    if not api_key or not token:
        sys.exit("no valid Kite login for today - run: python scripts\\kite_login.py")
    from kiteconnect import KiteConnect
    kite = KiteConnect(api_key=api_key, timeout=30)
    kite.set_access_token(token)
    imap = InstrumentMap.load(kite, cfg.resolve_path("data"), now.date())
    bucket = TokenBucket(2.8 * 60, burst=3)

    def hist(tok, s, e, interval):
        for attempt in range(4):
            bucket.acquire()
            try:
                return kite.historical_data(tok, naive(s), naive(e), interval)
            except Exception as exc:
                name = type(exc).__name__
                if name in ("TokenException", "PermissionException"):
                    sys.exit(f"Kite rejected the login ({exc}) - run python scripts\\kite_login.py")
                if attempt == 3:
                    raise
                time.sleep(2 * (attempt + 1))         # throttled / network blip: wait and retry

    t0, failed = time.time(), []
    for i, t in enumerate(todo, 1):
        tok = imap.token(t)
        if tok is None:
            failed.append((t, "not on Kite"))
            continue
        try:
            parts, s = [], start
            while s < end:
                e = min(end, s + pd.Timedelta(days=MINUTE_CHUNK_DAYS))
                rows = hist(tok, s, e, "minute")
                if rows:
                    parts.append(to_frame(rows))
                s = e
            m = pd.concat(parts).drop_duplicates("ts").sort_values("ts") if parts else pd.DataFrame()
            d = to_frame(hist(tok, end - pd.Timedelta(days=DAILY_DAYS), end - pd.Timedelta(minutes=1), "day"))
            if m.empty:
                failed.append((t, "no minute data"))
                continue
            d.to_csv(out / "daily" / f"{t}.csv.gz", index=False)
            m.to_csv(out / "minute" / f"{t}.csv.gz", index=False)     # written last = marks it complete
        except SystemExit:
            raise
        except Exception as exc:
            failed.append((t, repr(exc)[:80]))
        if i % 25 == 0 or i == len(todo):
            el = time.time() - t0
            print(f"   {i}/{len(todo)} done, {el / 60:.1f} min so far, ~{el / i * (len(todo) - i) / 60:.0f} min left")
    print(f"finished: {len(todo) - len(failed)} downloaded, {len(failed)} failed"
          + (": " + ", ".join(f"{t} ({w})" for t, w in failed[:15]) if failed else ""))
    if failed:
        print("run the same command again to retry the failed ones")


if __name__ == "__main__":
    main()
