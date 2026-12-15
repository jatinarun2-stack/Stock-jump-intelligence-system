"""Yahoo's daily series can miss the previous session's bar in the morning (08-Oct-2026, BHARTIHEXA).
The scanner must not measure today's move from a two-day-old close."""
from datetime import date, timedelta

import numpy as np

from app.config import load_config
from app.data.market.synthetic import SyntheticMarket, SyntheticProvider
from app.scanner import Scanner, load_universe
from app.utils.time import SessionCalendar


def _setup(drop_intraday=False):
    cfg = load_config(overrides={"alerts": {"sinks": []}})
    cal = SessionCalendar(cfg.session)
    uni = load_universe(cfg)
    d = date(2026, 10, 6)
    prev = cal.previous_trading_day(d)
    m = SyntheticMarket(uni, cal, d - timedelta(days=150), d, intraday_days=8, seed=3)
    prov = SyntheticProvider(m)
    real_daily, real_batch, real_intra = prov.get_daily_batch, prov.get_daily, prov.get_intraday_batch
    victim = "TATAPOWER"

    def stale_batch(tickers, start, end):
        out = real_daily(tickers, start, end)
        out[victim] = out[victim][np.asarray(out[victim].index.date) < prev]   # yesterday's bar missing
        return out

    def intra(tickers, start, end, interval="1m"):
        out = real_intra(tickers, start, end, interval)
        if drop_intraday and victim in out:
            df = out[victim]
            loc = df.index.tz_convert(cal.tz) if df.index.tz is not None else df.index
            out[victim] = df[loc.date != prev]
        return out
    prov.get_daily_batch, prov.get_intraday_batch = stale_batch, intra
    sc = Scanner(cfg, prov, uni, sinks=[], calendar=cal)
    sc.prepare_day(d)
    true_daily = real_daily([victim], d - timedelta(days=150), prev)[victim]
    return sc, victim, prev, true_daily


def test_prev_close_repaired_from_intraday():
    sc, t, prev, true_daily = _setup()
    c = sc.ctx[t]
    assert c.eligible
    assert c.stats.prev_date.date() == prev
    assert abs(c.stats.prev_close / float(true_daily["close"].iloc[-1]) - 1) < 0.01


def test_stock_dropped_when_no_close_available():
    sc, t, prev, _ = _setup(drop_intraday=True)
    assert not sc.ctx[t].eligible
    assert "stale_prev_close" in sc.ctx[t].filter_reasons
