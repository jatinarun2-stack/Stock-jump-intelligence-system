"""Quick Kite Connect check - safe to run NEXT TO the running scanner.

  python scripts/kite_check.py              # 6 checks, ~30 seconds
  python scripts/kite_check.py --seconds 30 # listen to the live stream longer

Read-only: no database writes, no orders. Uses only a handful of API requests.
"""
import _bootstrap  # noqa: F401
import argparse
import os
import sys
import time

import pandas as pd

from app.config import load_config
from app.data.market.kite import IST, BarBuilder, InstrumentMap, KiteStream, TokenStore
from app.scanner import load_universe

OK, BAD = "[ OK ]", "[FAIL]"


def naive(ts):
    """kiteconnect only formats a plain datetime (IST, no timezone); a pandas Timestamp is sent as-is
    and Kite answers 'invalid from date' (seen 14-Oct-2026)."""
    return pd.Timestamp(ts).tz_convert(IST).tz_localize(None).to_pydatetime()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=15, help="how long to listen to the live stream")
    a = ap.parse_args()
    cfg = load_config()
    api_key = os.environ.get("KITE_API_KEY", "").strip()
    if not api_key:
        sys.exit(f"{BAD} KITE_API_KEY missing in .env")
    token = TokenStore(cfg.resolve_path(cfg.market_data.kite.token_file)).load()
    if not token:
        sys.exit(f"{BAD} no valid login for today - run: python scripts\\kite_login.py")
    from kiteconnect import KiteConnect
    kite = KiteConnect(api_key=api_key, timeout=20)
    kite.set_access_token(token)

    # 1. login works
    try:
        prof = kite.profile()
        print(f"{OK} 1. login valid - user {prof.get('user_id')} ({prof.get('broker', 'ZERODHA')})")
    except Exception as exc:
        sys.exit(f"{BAD} 1. login rejected: {exc}  -> run python scripts\\kite_login.py again")

    # 2. instruments cover the universe
    uni = load_universe(cfg)
    now = pd.Timestamp.now(tz=IST)
    imap = InstrumentMap.load(kite, cfg.resolve_path("data"), now.date())
    idx = [cfg.universe.benchmark_index] + sorted({x for x in uni.get("sector_index", []) if isinstance(x, str)})
    names = list(uni["ticker"]) + idx
    missing = [t for t in names if imap.token(t) is None]
    print(f"{OK if len(missing) <= 5 else BAD} 2. symbols mapped: {len(names) - len(missing)}/{len(names)}"
          + (f"  not found: {', '.join(missing[:10])}" if missing else ""))

    # 3. official previous close (daily candles)
    samples = [t for t in ("RELIANCE", "HDFCBANK", "TCS") if imap.token(t)][:2] or list(uni["ticker"][:2])
    for t in samples + [cfg.universe.benchmark_index]:
        try:
            rows = kite.historical_data(imap.token(t), naive(now - pd.Timedelta(days=10)), naive(now), "day")
            d = pd.DataFrame(rows)
            d["d"] = pd.to_datetime(d["date"]).dt.date
            prev = d[d["d"] < now.date()].iloc[-1]
            print(f"{OK} 3. {t:10s} previous close {prev['close']:,.2f} on {prev['d']}")
        except Exception as exc:
            print(f"{BAD} 3. {t}: daily candles failed: {exc}")
        time.sleep(0.4)

    # 4. today's 1-minute candles (used for catch-up / gaps)
    t = samples[0]
    try:
        rows = kite.historical_data(imap.token(t), naive(now.normalize() + pd.Timedelta(hours=9, minutes=15)),
                                    naive(now), "minute")
        m = pd.DataFrame(rows)
        if len(m):
            last = pd.Timestamp(m["date"].iloc[-1])
            print(f"{OK} 4. {t} today: {len(m)} one-minute candles, last {last:%H:%M} close {m['close'].iloc[-1]:,.2f}")
        else:
            print(f"[info] 4. {t} today: no minute candles yet (market closed / holiday?)")
    except Exception as exc:
        print(f"{BAD} 4. minute candles failed: {exc}")

    # 5. live WebSocket ticks -> 1-minute bars
    toks = [imap.token(x) for x in samples + [cfg.universe.benchmark_index] if imap.token(x)]
    b = BarBuilder(cfg.session.open, cfg.session.close)
    s = KiteStream(api_key, token, toks, b)
    n_ticks = {"n": 0, "lag": []}
    orig = s._on_ticks

    def count(ws, ticks):
        n_ticks["n"] += len(ticks)
        for tk in ticks:
            ts = tk.get("exchange_timestamp")
            if ts is not None:
                n_ticks["lag"].append((pd.Timestamp.now(tz=IST) - pd.Timestamp(ts.astimezone()).tz_convert(IST))
                                      .total_seconds())
        orig(ws, ticks)
    s._on_ticks = count
    try:
        s.start()
        print(f"       5. listening to the live stream for {a.seconds} s ...")
        time.sleep(a.seconds)
    finally:
        s.stop()
    if n_ticks["n"]:
        lag = pd.Series(n_ticks["lag"]).median() if n_ticks["lag"] else float("nan")
        print(f"{OK} 5. live stream: {n_ticks['n']} ticks, median delay {lag:.1f} s after the exchange")
        f = b.frame(toks[0])
        if len(f):
            r = f.iloc[-1]
            print(f"{OK} 6. bar builder {samples[0]} {f.index[-1]:%H:%M}: O {r.open:,.2f} H {r.high:,.2f} "
                  f"L {r.low:,.2f} C {r.close:,.2f} V {r.volume:,.0f}  (compare with the Kite chart)")
    else:
        in_session = cfg.session.open <= f"{now:%H:%M}" < cfg.session.close
        print(f"{BAD if in_session else '[info]'} 5. no ticks received"
              + ("" if in_session else " (normal outside 09:15-15:30)")
              + (f" - stream error: {s.error}" if s.error else ""))
    print("\ndone. Nothing was written and no orders were placed.")


if __name__ == "__main__":
    main()
