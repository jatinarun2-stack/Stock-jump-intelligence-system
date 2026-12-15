"""Live scans top up today's bars incrementally; results must equal a full re-download."""
from datetime import date, timedelta

import pandas as pd

from app.config import load_config
from app.data.market.synthetic import InjectedEvent, SyntheticMarket, SyntheticProvider
from app.scanner import Scanner, load_universe
from app.utils.time import SessionCalendar


def test_incremental_cache_matches_full_download():
    cfg = load_config(overrides={"alerts": {"sinks": []}})
    cal = SessionCalendar(cfg.session)
    uni = load_universe(cfg)
    d = date(2026, 10, 6)
    m = SyntheticMarket(uni, cal, d - timedelta(days=150), d, intraday_days=8, seed=5,
                        events=[InjectedEvent("company", d, "11:05", 0.06, "TATAPOWER", volume_multiple=6)])
    p_live, p_ref = SyntheticProvider(m), SyntheticProvider(m)
    spans = []
    real = p_live.get_intraday_batch

    def spy(tickers, start, end, interval="1m"):
        spans.append((end - start).total_seconds() / 60)
        return real(tickers, start, end, interval)
    p_live.get_intraday_batch = spy
    live = Scanner(cfg, p_live, uni, sinks=[], calendar=cal, mode="live")
    ref = Scanner(cfg, p_ref, uni, sinks=[], calendar=cal, mode="replay")
    t0 = cal.session_open(d) + pd.Timedelta(minutes=100)
    live_alerts, ref_alerts = [], []
    for k in range(0, 40):
        ts = t0 + pd.Timedelta(minutes=k)
        spans.clear()
        a, b = live.scan(ts), ref.scan(ts)
        live_alerts += [n["ticker"] for n in a.notifications]
        ref_alerts += [n["ticker"] for n in b.notifications]
        sa = {s["ticker"]: round(s["jump"]["score"], 6) for s in a.snapshots}
        sb = {s["ticker"]: round(s["jump"]["score"], 6) for s in b.snapshots}
        assert sa == sb, ts
        if 0 < k < 30:
            assert max(spans) <= 11          # only the last ~10 minutes are downloaded
    assert live_alerts == ref_alerts and "TATAPOWER" in live_alerts


def test_stale_data_blocks_alerts():
    """If the data source freezes, the cache must not be scanned as if it were live."""
    cfg = load_config(overrides={"alerts": {"sinks": []}})
    cal = SessionCalendar(cfg.session)
    uni = load_universe(cfg)
    d = date(2026, 10, 6)
    m = SyntheticMarket(uni, cal, d - timedelta(days=150), d, intraday_days=8, seed=5,
                        events=[InjectedEvent("company", d, "11:05", 0.06, "TATAPOWER", volume_multiple=6)])
    prov = SyntheticProvider(m)
    real = prov.get_intraday_batch
    frozen_at = cal.session_open(d) + pd.Timedelta(minutes=100)          # 10:55

    def frozen(tickers, start, end, interval="1m"):
        return real(tickers, start, min(end, frozen_at), interval)
    prov.get_intraday_batch = frozen
    sc = Scanner(cfg, prov, uni, sinks=[], calendar=cal, mode="live")
    r = sc.scan(frozen_at + pd.Timedelta(minutes=30))
    assert any("DATA STALE" in e for e in r.errors)
    assert not r.notifications
