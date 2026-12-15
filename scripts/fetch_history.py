"""Download history from Yahoo into data/market/{daily,intraday}/ for CSV replay.

  python scripts/fetch_history.py --interval 1m --days 7     # 1m: Yahoo keeps ~7 days
  python scripts/fetch_history.py --interval 5m --days 55    # then set bar_interval: 5m
"""
import _bootstrap  # noqa: F401
import argparse
from datetime import date, timedelta

import pandas as pd

from app.config import load_config
from app.data.market.base import ProviderError
from app.data.market.csv_provider import write_csv
from app.data.market.yahoo import YahooProvider
from app.scanner import load_universe


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", default="1m")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--daily-days", type=int, default=200)
    a = ap.parse_args()
    cfg = load_config()
    out = cfg.resolve_path(cfg.market_data.csv_directory)
    yp = YahooProvider(exchange=cfg.markets[0], tz=cfg.session.timezone, rate_limit_per_minute=30)
    uni = load_universe(cfg)
    symbols = list(uni["ticker"]) + [cfg.universe.benchmark_index] + sorted(uni["sector_index"].dropna().unique())
    end = pd.Timestamp.now(tz=cfg.session.timezone)
    start = (end - pd.Timedelta(days=a.days)).normalize()
    for t in symbols:
        try:
            d = yp.get_daily(t, date.today() - timedelta(days=a.daily_days), date.today())
            write_csv(out, "daily", t, d)
            i = yp.get_intraday(t, start, end, a.interval)
            write_csv(out, "intraday", t, i)
            print(f"{t:12s} daily {len(d):4d}  intraday {len(i):6d}")
        except (ProviderError, KeyError) as exc:
            print(f"{t:12s} FAILED: {exc}")


if __name__ == "__main__":
    main()
