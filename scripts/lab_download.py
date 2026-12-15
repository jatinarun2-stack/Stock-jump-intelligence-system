"""Download LONG daily history for the Strategy Lab (read-only, no orders, no database writes).

  python scripts/lab_download.py               # 6 years: stocks + indices, and F&O futures (continuous, with OI)
  python scripts/lab_download.py --years 8
  python scripts/lab_download.py --check       # only report what is already there

Saves:
  data/history/daily_long/<TICKER>.csv.gz   ts,open,high,low,close,volume        (Nifty 500 + indices)
  data/history/fut_daily/<NAME>.csv.gz      ts,open,high,low,close,volume,oi     (near-month future, stitched
                                                                                   'continuous' series from Kite)
  data/kite_instruments_NFO_<date>.csv      F&O list (which stocks can be shorted through futures)
Resumable + incremental: up-to-date files are skipped, older files only fetch the missing days (fast
enough to run every evening - report.ps1 does it for the Lab paper book). Run AFTER 15:35 (shares Kite's 3 requests/s
with the live scanner). ~1,400 requests, ~10 minutes.
"""
import _bootstrap  # noqa: F401
import argparse
import os
import sys
import time

import pandas as pd

from app.config import load_config
from app.data.market.kite import IST, InstrumentMap, TokenStore
from app.data.market.ratelimit import TokenBucket
from app.scanner import load_universe

SPAN_DAYS = 1900          # Kite: up to 2000 days of daily candles per request


def naive(ts):
    return pd.Timestamp(ts).tz_convert(IST).tz_localize(None).to_pydatetime()


def to_frame(rows, with_oi=False) -> pd.DataFrame:
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    t = pd.to_datetime(df["date"])
    t = t.dt.tz_localize(IST) if t.dt.tz is None else t.dt.tz_convert(IST)
    df["ts"] = t.dt.strftime("%Y-%m-%d %H:%M:%S%z")
    cols = ["ts", "open", "high", "low", "close", "volume"] + (["oi"] if with_oi and "oi" in df else [])
    return df[cols]


def last_date(p):
    if not p.exists() or p.stat().st_size < 200:
        return None
    try:
        return pd.Timestamp(pd.read_csv(p, usecols=["ts"])["ts"].iloc[-1][:10])
    except Exception:
        return None


def target_day(now) -> pd.Timestamp:
    """Newest session whose daily candle should exist: today after 15:35, else the previous weekday."""
    d = now.normalize().tz_localize(None)
    if not (now.weekday() < 5 and f"{now:%H:%M}" >= "15:35"):
        d -= pd.offsets.BDay(1)
    while d.weekday() >= 5:
        d -= pd.Timedelta(days=1)
    return d


def merge_save(p, new: pd.DataFrame):
    if p.exists():
        try:
            old = pd.read_csv(p)
            new = pd.concat([old, new]).drop_duplicates("ts", keep="last").sort_values("ts")
        except Exception:
            pass
    tmp = p.with_suffix(".tmp.gz")
    new.to_csv(tmp, index=False)
    os.replace(tmp, p)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", type=int, default=6)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--force-market-hours", action="store_true")
    a = ap.parse_args()
    cfg = load_config()
    root = cfg.resolve_path("data/history")
    d_out, f_out = root / "daily_long", root / "fut_daily"
    d_out.mkdir(parents=True, exist_ok=True)
    f_out.mkdir(parents=True, exist_ok=True)
    now = pd.Timestamp.now(tz=IST)
    # 06-Nov-2026: after 15:35 today's finished candle must be included (the paper book needs it)
    end = now.normalize() + (pd.Timedelta(days=1) if (now.weekday() < 5 and f"{now:%H:%M}" >= "15:35")
                             else pd.Timedelta(0))
    start = end - pd.DateOffset(years=a.years)
    uni = load_universe(cfg)
    idx = [cfg.universe.benchmark_index] + sorted({x for x in uni.get("sector_index", []) if isinstance(x, str)})
    names = list(dict.fromkeys(list(uni["ticker"]) + idx))
    tgt = target_day(now)
    lastd = {t: last_date(d_out / f"{t}.csv.gz") for t in names}
    todo = [t for t in names if lastd[t] is None or lastd[t] < tgt]
    print(f"daily_long: {len(names) - len(todo)}/{len(names)} up to date till {tgt:%d-%b-%Y}"
          f"  ({start:%d-%b-%Y} -> {end:%d-%b-%Y})")
    if a.check:
        n_f = len(list(f_out.glob("*.csv.gz")))
        print(f"fut_daily: {n_f} futures files")
        return
    if "09:00" <= f"{now:%H:%M}" < "15:35" and now.weekday() < 5 and not a.force_market_hours:
        sys.exit("market hours: run this after 15:35 (the live scanner needs Kite's request limit)")
    api_key = os.environ.get("KITE_API_KEY", "").strip()
    token = TokenStore(cfg.resolve_path(cfg.market_data.kite.token_file)).load()
    if not api_key or not token:
        sys.exit("no valid Kite login for today - run: python scripts\\kite_login.py")
    from kiteconnect import KiteConnect
    kite = KiteConnect(api_key=api_key, timeout=30)
    kite.set_access_token(token)
    imap = InstrumentMap.load(kite, cfg.resolve_path("data"), now.date())
    bucket = TokenBucket(2.8 * 60, burst=3)

    def hist(tok, s, e, continuous=False, oi=False):
        for attempt in range(4):
            bucket.acquire()
            try:
                return kite.historical_data(tok, naive(s), naive(e), "day", continuous=continuous, oi=oi)
            except Exception as exc:
                if type(exc).__name__ in ("TokenException", "PermissionException"):
                    sys.exit(f"Kite rejected the login ({exc}) - run python scripts\\kite_login.py")
                if attempt == 3:
                    raise
                time.sleep(2 * (attempt + 1))

    def series(tok, continuous=False, oi=False, since=None):
        s0 = start if since is None else max(start, (since - pd.Timedelta(days=7)).tz_localize(IST))
        parts, s = [], s0
        while s < end:
            e = min(end, s + pd.Timedelta(days=SPAN_DAYS))
            rows = hist(tok, s, e - pd.Timedelta(minutes=1), continuous, oi)
            if rows:
                parts.append(to_frame(rows, oi))
            s = e
        return pd.concat(parts).drop_duplicates("ts").sort_values("ts") if parts else pd.DataFrame()

    t0, failed = time.time(), []
    for i, t in enumerate(todo, 1):
        tok = imap.token(t)
        if tok is None:
            failed.append((t, "not on Kite"))
            continue
        try:
            d = series(tok, since=lastd[t])
            if d.empty:
                failed.append((t, "no data"))
            else:
                merge_save(d_out / f"{t}.csv.gz", d)
        except SystemExit:
            raise
        except Exception as exc:
            failed.append((t, repr(exc)[:60]))
        if i % 50 == 0 or i == len(todo):
            el = time.time() - t0
            print(f"   stocks {i}/{len(todo)}, {el / 60:.1f} min, ~{el / i * (len(todo) - i) / 60:.0f} min left")

    # ---- F&O futures: continuous near-month series with open interest
    try:
        nfo = pd.DataFrame(kite.instruments("NFO"))
        nfo[["instrument_token", "tradingsymbol", "name", "expiry", "strike", "instrument_type", "segment",
             "lot_size", "exchange"]].to_csv(cfg.resolve_path(f"data/kite_instruments_NFO_{now:%Y-%m-%d}.csv"),
                                             index=False)
        # 25-Nov-2026: lot sizes + expiries for the realistic paper book (lab_paper_real.py), in data/lab so the
        # scanner's daily instrument-cache cleanup can never touch it
        try:
            lots = nfo[nfo["instrument_type"] == "FUT"][["name", "tradingsymbol", "expiry", "lot_size"]].copy()
            lots["expiry"] = pd.to_datetime(lots["expiry"]).dt.strftime("%Y-%m-%d")
            cfg.resolve_path("data/lab").mkdir(parents=True, exist_ok=True)
            lots.sort_values(["expiry", "name"]).to_csv(cfg.resolve_path("data/lab/fno_lots.csv"), index=False)
        except Exception as exc:
            print(f"(lot-size list not saved: {exc!r})")
    except Exception as exc:
        print(f"NFO list failed ({exc!r}) - futures skipped")
        nfo = pd.DataFrame()
    if not nfo.empty:
        fut = nfo[nfo["instrument_type"] == "FUT"].copy()
        fut["expiry"] = pd.to_datetime(fut["expiry"])
        fut = fut[fut["expiry"] >= pd.Timestamp(now.date())].sort_values("expiry").drop_duplicates("name")
        want = set(uni["ticker"]) | {"NIFTY", "BANKNIFTY"}
        fut = fut[fut["name"].isin(want)]
        flast = {r.name: last_date(f_out / f"{r.name}.csv.gz") for r in fut.itertuples()}
        ftodo = [r for r in fut.itertuples() if flast[r.name] is None or flast[r.name] < tgt]
        print(f"futures: {len(fut)} F&O underlyings in the universe, {len(ftodo)} to download")
        for i, r in enumerate(ftodo, 1):
            try:
                d = series(int(r.instrument_token), continuous=True, oi=True, since=flast[r.name])
                if not d.empty:
                    merge_save(f_out / f"{r.name}.csv.gz", d)
                else:
                    failed.append((r.name + " fut", "no data"))
            except SystemExit:
                raise
            except Exception as exc:
                failed.append((r.name + " fut", repr(exc)[:60]))
            if i % 50 == 0 or i == len(ftodo):
                print(f"   futures {i}/{len(ftodo)}, {(time.time() - t0) / 60:.1f} min")
    print(f"finished in {(time.time() - t0) / 60:.1f} min; failed {len(failed)}"
          + (": " + ", ".join(f"{t} ({w})" for t, w in failed[:12]) if failed else ""))
    if failed:
        print("run it again to retry the failed ones")


if __name__ == "__main__":
    main()
