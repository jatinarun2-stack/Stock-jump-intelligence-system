"""Kite Connect provider - everything tested with fakes (no network, no real keys)."""
from datetime import date, datetime

import pandas as pd
import pytest

from app.data.market.base import ProviderError
from app.data.market.fallback import FallbackMarketDataProvider
from app.data.market.kite import (BarBuilder, InstrumentMap, KiteProvider, TokenStore, build_kite)

IST = "Asia/Kolkata"


def T(s):
    return pd.Timestamp(s, tz=IST)


ROWS = [
    {"exchange": "NSE", "segment": "NSE", "tradingsymbol": "TCS", "instrument_token": 101, "instrument_type": "EQ"},
    {"exchange": "NSE", "segment": "NSE", "tradingsymbol": "XYZ-BE", "instrument_token": 102, "instrument_type": "EQ"},
    {"exchange": "NSE", "segment": "INDICES", "tradingsymbol": "NIFTY 50", "instrument_token": 256265},
    {"exchange": "BSE", "segment": "BSE", "tradingsymbol": "TCS", "instrument_token": 999},
]


# ------------------------------------------------------------------ token + instruments
def test_token_valid_until_six_next_morning(tmp_path):
    st = TokenStore(tmp_path / "t.json")
    assert st.load() is None
    st.save("abc", datetime(2026, 10, 14, 8, 30), "AB1234")
    assert st.load(T("2026-10-14 15:00")) == "abc"
    assert st.load(T("2026-10-15 05:59")) == "abc"
    assert st.load(T("2026-10-15 06:00")) is None


def test_instrument_map():
    m = InstrumentMap(ROWS)
    assert m.token("TCS") == 101            # NSE, not BSE
    assert m.token("XYZ") == 102            # trade-to-trade series suffix
    assert m.token("NIFTY50") == 256265
    assert m.token("NOPE") is None


# ------------------------------------------------------------------ live bars
def test_bar_builder_ohlcv_and_preopen_volume():
    b = BarBuilder()
    b.add(1, T("2026-10-14 09:07:00"), 99.0, 5000)          # pre-open tick: ignored as a price ...
    b.add(1, T("2026-10-14 09:15:02"), 100.0, 6000)          # ... but its volume is in the first bar
    b.add(1, T("2026-10-14 09:15:40"), 102.0, 6500)
    b.add(1, T("2026-10-14 09:15:59"), 101.0, 7000)
    b.add(1, T("2026-10-14 09:16:10"), 99.5, 7400)
    b.add(1, T("2026-10-14 15:31:00"), 50.0, 9999)           # after close: ignored
    f = b.frame(1)
    assert list(f.index) == [T("2026-10-14 09:15"), T("2026-10-14 09:16")]
    assert f.iloc[0].tolist() == [100.0, 102.0, 100.0, 101.0, 7000.0]
    assert f.iloc[1].tolist() == [99.5, 99.5, 99.5, 99.5, 400.0]


def test_bar_builder_joined_mid_session_does_not_dump_day_volume():
    b = BarBuilder()
    b.add(1, T("2026-10-14 11:00:20"), 100.0, 1_000_000)     # first tick: day volume so far
    b.add(1, T("2026-10-14 11:00:50"), 100.5, 1_000_300)
    assert b.frame(1)["volume"].iloc[0] == 300.0


# ------------------------------------------------------------------ provider with a fake Kite client
class FakeKite:
    """historical_data on a regular 1-minute grid; price = 100 + minute index."""

    def __init__(self):
        self.calls = []

    def historical_data(self, token, start, end, interval):
        # the real kiteconnect only formats an exact, naive `datetime` (IST); anything else is sent
        # verbatim and Kite rejects it with "invalid from date"
        for x in (start, end):
            assert type(x) is datetime and x.tzinfo is None, f"bad date type for Kite: {type(x)} {x!r}"
        self.calls.append((token, start, end, interval))
        if interval == "day":
            days = pd.bdate_range(start, end)
            return [{"date": pd.Timestamp(d, tz=IST).to_pydatetime(), "open": 100, "high": 101, "low": 99,
                     "close": 100 + i, "volume": 1000} for i, d in enumerate(days)]
        rows = []
        for d in pd.bdate_range(pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()):
            for k in range(375):
                ts = pd.Timestamp(d, tz=IST) + pd.Timedelta(hours=9, minutes=15 + k)
                if pd.Timestamp(start, tz=IST) <= ts < pd.Timestamp(end, tz=IST):
                    rows.append({"date": ts.to_pydatetime(), "open": 100 + k, "high": 100 + k,
                                 "low": 100 + k, "close": 100 + k, "volume": 10})
        return rows


class FakeStream:
    def __init__(self, since, connected=True, down_at=None, gaps=None):
        self.connected_since, self.connected, self._down_at, self.gaps = since, connected, down_at, gaps or []


def make(now, stream=None, builder=None):
    return KiteProvider(FakeKite(), InstrumentMap(ROWS), rate_per_second=1000, stream=stream,
                        builder=builder, clock=lambda: now)


def test_daily_excludes_today_and_uses_official_close():
    p = make(T("2026-10-14 10:00"))
    d = p.get_daily("TCS", date(2026, 10, 1), date(2026, 10, 14))
    assert d.index[-1] == pd.Timestamp("2026-10-13")         # today's partial candle dropped
    assert d.index.tz is None


def test_past_minutes_chunked_and_completed_only():
    p = make(T("2026-10-14 10:00"))
    df = p.get_intraday("TCS", T("2026-09-01 09:15"), T("2026-10-13 15:30"))
    assert len(p.kite.calls) >= 2                              # > 30 days -> several requests
    assert df.index[-1] == T("2026-10-13 15:29")


def test_today_from_stream_with_backfill_for_late_start():
    now = T("2026-10-14 10:30:05")
    b = BarBuilder()
    for m in range(5, 30):                                     # stream joined at 10:05:20
        b.add(101, T(f"2026-10-14 10:{m:02d}:30"), 500.0 + m, 10_000 + m)
    p = make(now, stream=FakeStream(T("2026-10-14 10:05:20")), builder=b)
    df = p.get_intraday("TCS", T("2026-10-14 09:15"), now)
    assert df.index[0] == T("2026-10-14 09:15") and df.index[-1] == T("2026-10-14 10:29")
    assert df.loc[T("2026-10-14 10:05"), "close"] == 100 + 50   # partial join minute -> historical
    assert df.loc[T("2026-10-14 10:06"), "close"] == 506.0       # afterwards -> live stream
    n = len(p.kite.calls)
    p.get_intraday("TCS", T("2026-10-14 09:15"), now)
    assert len(p.kite.calls) == n                                # closed back-fill window is cached


def test_stream_down_hands_today_to_fallback():
    now = T("2026-10-14 11:00")
    p = make(now, stream=FakeStream(T("2026-10-14 09:00"), connected=False, down_at=T("2026-10-14 10:50")),
             builder=BarBuilder())
    with pytest.raises(ProviderError):
        p.get_intraday("TCS", T("2026-10-14 09:15"), now)


def test_rejected_token_fails_fast():
    p = make(T("2026-10-14 10:00"))

    class TokenException(Exception):
        pass

    def boom(*a, **k):
        raise TokenException("Incorrect `api_key` or `access_token`.")
    p.kite.historical_data = boom
    with pytest.raises(ProviderError):
        p.get_daily("TCS", date(2026, 10, 1), date(2026, 10, 13))
    assert p.dead and "kite_login" in p.dead


def test_fallback_uses_next_provider_for_unmapped_symbols():
    class Other:
        name = "yahoo"

        def get_intraday_batch(self, tickers, s, e, i="1m"):
            idx = pd.DatetimeIndex([T("2026-10-13 09:15")])
            return {t: pd.DataFrame({"open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0], "volume": [1.0]},
                                    index=idx) for t in tickers}
    p = make(T("2026-10-14 10:00"))
    fb = FallbackMarketDataProvider([p, Other()])
    out = fb.get_intraday_batch(["TCS", "NOPE"], T("2026-10-13 09:15"), T("2026-10-13 15:30"))
    assert fb.last_source["TCS"] == "kite" and fb.last_source["NOPE"] == "yahoo"
    assert set(out) == {"TCS", "NOPE"}


def test_build_kite_without_keys_falls_back(monkeypatch, tmp_path):
    from app.config import load_config
    monkeypatch.delenv("KITE_API_KEY", raising=False)
    s = build_kite(load_config(), ["TCS"])
    assert s.provider is None and "KITE_API_KEY" in s.message
    monkeypatch.setenv("KITE_API_KEY", "x")
    cfg = load_config(overrides={"market_data": {"kite": {"token_file": str(tmp_path / "none.json")}}})
    s = build_kite(cfg, ["TCS"])
    assert s.provider is None and "kite_login" in s.message


def test_frozen_stream_is_detected_and_handed_to_fallback():
    """14-Oct-2026: PC slept, WebSocket never recovered, bars froze at 14:35 and were re-used for an hour."""
    b = BarBuilder()
    b.add(101, T("2026-10-14 14:34:50"), 356.8, 1000)
    now = T("2026-10-14 14:55:10")
    p = make(now, stream=FakeStream(T("2026-10-14 09:05")), builder=b)
    assert p.stream_stale_since() is not None
    with pytest.raises(ProviderError):
        p.get_intraday("TCS", T("2026-10-14 09:15"), now)
    p2 = make(T("2026-10-14 14:35:30"), stream=FakeStream(T("2026-10-14 09:05")), builder=b)
    assert p2.stream_stale_since() is None                     # 40 s quiet is fine
    p3 = make(T("2026-10-14 16:00"), stream=FakeStream(T("2026-10-14 09:05")), builder=b)
    assert p3.stream_stale_since() is None                     # after the close: not stale


def test_quiet_gap_in_stream_is_recorded_for_backfill():
    from app.data.market.kite import KiteStream
    from datetime import datetime as dtm
    b = BarBuilder()
    s = KiteStream("k", "t", [101], b)
    now = pd.Timestamp.now(tz=IST)
    if (now - pd.Timedelta(minutes=6)).date() != now.date():
        pytest.skip("just after midnight: the 5-minute gap would span two days")
    b.last_tick = now - pd.Timedelta(minutes=5)
    s._on_ticks(None, [{"instrument_token": 101, "last_price": 10.0, "volume_traded": 5,
                        "exchange_timestamp": dtm.now()}])
    assert len(s.gaps) == 1


def test_history_from_bulk_source_and_official_closes():
    """Kite scanner: bulk history from a batched source, official prev close in one ohlc call."""
    class Hist:
        name = "yahoo"
        calls = 0

        def get_daily_batch(self, tickers, s, e):
            Hist.calls += 1
            return {t: pd.DataFrame({"open": [1.0], "high": [1.0], "low": [1.0], "close": [99.0], "volume": [1.0]},
                                    index=pd.DatetimeIndex([pd.Timestamp("2026-10-13")])) for t in tickers}

        def get_intraday_batch(self, tickers, s, e, i="1m"):
            Hist.calls += 1
            idx = pd.DatetimeIndex([T("2026-10-13 15:29")])
            return {t: pd.DataFrame({"open": [1.0], "high": [1.0], "low": [1.0], "close": [98.0], "volume": [1.0]},
                                    index=idx) for t in tickers}

    k = FakeKite()
    k.ohlc = lambda syms: {s: {"ohlc": {"close": 101.5}} for s in syms}
    now = T("2026-10-14 09:00")
    p = KiteProvider(k, InstrumentMap(ROWS), rate_per_second=1000, clock=lambda: now, history=Hist())
    d = p.get_daily_batch(["TCS", "NIFTY50"], date(2026, 9, 1), date(2026, 10, 13))
    assert set(d) == {"TCS", "NIFTY50"} and not k.calls          # no per-stock Kite requests
    assert p.official_prev_close == {"TCS": 101.5, "NIFTY50": 101.5}
    h = p.get_intraday_batch(["TCS"], T("2026-09-20 09:15"), T("2026-10-13 15:30"))
    assert "TCS" in h and not k.calls


def test_stream_gap_filled_from_history_in_one_batch():
    """15-Oct-2026: Wi-Fi dropped 10:04-10:11 (lid closed); re-loading the gap from Kite stock by stock
    took ~3 min. Now the whole gap comes from the history source in one request."""
    class Hist:
        name = "yahoo"
        calls = 0

        def get_intraday_batch(self, tickers, s, e, i="1m"):
            Hist.calls += 1
            idx = pd.date_range(s, e, freq="1min", inclusive="left")
            return {t: pd.DataFrame({"open": 7.0, "high": 7.0, "low": 7.0, "close": 7.0, "volume": 5.0},
                                    index=idx) for t in tickers}

    b = BarBuilder()
    for m in list(range(0, 4)) + list(range(12, 20)):
        b.add(101, T(f"2026-10-15 10:{m:02d}:30"), 500.0 + m, 10_000 + m)
    now = T("2026-10-15 10:20:05")
    stream = FakeStream(T("2026-10-15 09:05"), gaps=[(T("2026-10-15 10:04:10"), T("2026-10-15 10:11:40"))])
    k = FakeKite()
    p = KiteProvider(k, InstrumentMap(ROWS), rate_per_second=1000, stream=stream, builder=b,
                     clock=lambda: now, history=Hist())
    out = p.get_intraday_batch(["TCS"], T("2026-10-15 10:00"), now)
    df = out["TCS"]
    assert Hist.calls == 1 and not k.calls                       # no per-stock Kite requests
    assert df.loc[T("2026-10-15 10:06"), "close"] == 7.0          # gap from history
    assert df.loc[T("2026-10-15 10:15"), "close"] == 515.0        # live stream afterwards


def test_first_minute_volume_not_compared_with_missing_first_bar():
    """16-Oct-2026: history profile had ~0 volume for 09:15 (Yahoo) -> CCL showed 21,184x volume at 09:16."""
    import numpy as np
    from app.config import load_config
    from app.detection.volume_anomaly import VolumeProfile, compute_volume_metrics
    from app.utils.time import SessionCalendar
    cal = SessionCalendar(load_config().session)
    n = cal.session_minutes
    per = np.full(n, 1000.0)
    per[0] = 0.0                                   # source drops the first bar's volume
    cum = np.log(np.maximum(np.cumsum(per), 1.0))
    prof = VolumeProfile(mean_log_cum=cum, std_log_cum=np.full(n, 0.5), mean_minute_vol=np.maximum(per, 1e-9),
                         n_days=20, method="empirical")
    bars = pd.DataFrame({"open": [10.0], "high": [10.0], "low": [10.0], "close": [10.0], "volume": [20000.0]},
                        index=pd.DatetimeIndex([T("2026-10-16 09:15")]))
    vm = compute_volume_metrics(bars, prof, 400000, T("2026-10-16 09:16:05"), cal)
    assert vm.volume_multiple < 20 and vm.recent_multiple < 20


def test_gap_fetched_once_while_it_slides_through_the_scan_window():
    """16-Oct-2026 11:36-11:45: after a 3-min drop each 1-minute scan re-downloaded the gap (25-52 s scans)."""
    class Hist:
        name = "yahoo"
        calls = 0

        def get_intraday_batch(self, tickers, s, e, i="1m"):
            Hist.calls += 1
            idx = pd.date_range(s, e, freq="1min", inclusive="left")
            return {t: pd.DataFrame({"open": 7.0, "high": 7.0, "low": 7.0, "close": 7.0, "volume": 5.0},
                                    index=idx) for t in tickers}

    b = BarBuilder()
    for m in list(range(20, 32)) + list(range(36, 59)):
        b.add(101, T(f"2026-10-16 11:{m:02d}:30"), 500.0 + m, 10_000 + m)
    stream = FakeStream(T("2026-10-16 09:05"), gaps=[(T("2026-10-16 11:32:36"), T("2026-10-16 11:35:50"))])
    clock = {"now": T("2026-10-16 11:42:05")}
    k = FakeKite()
    p = KiteProvider(k, InstrumentMap(ROWS), rate_per_second=1000, stream=stream, builder=b,
                     clock=lambda: clock["now"], history=Hist())
    for m in range(42, 47):
        clock["now"] = T(f"2026-10-16 11:{m}:05")
        out = p.get_intraday_batch(["TCS"], clock["now"] - pd.Timedelta(minutes=10), clock["now"])
        if m <= 43:                                            # 11:34 still inside the 10-min window
            assert out["TCS"].loc[T("2026-10-16 11:34"), "close"] == 7.0
    assert Hist.calls == 1 and not k.calls


def test_disconnected_stream_goes_to_fallback_at_once():
    b = BarBuilder()
    b.add(101, T("2026-10-16 11:32:30"), 500.0, 10_000)
    now = T("2026-10-16 11:33:05")
    p = make(now, stream=FakeStream(T("2026-10-16 09:05"), connected=False, down_at=T("2026-10-16 11:32:36")),
             builder=b)
    with pytest.raises(ProviderError):
        p.get_intraday("TCS", now - pd.Timedelta(minutes=10), now)
    assert not p.kite.calls                                  # no per-stock Kite requests over a dead network


def test_odd_ticks_never_kill_the_stream():
    """19-Oct-2026: a tick with a zero timestamp (1970) made Windows' astimezone() raise inside the
    WebSocket callback -> 'Unhandled Error', no live data."""
    from app.data.market.kite import KiteStream
    from datetime import datetime as dtm
    b = BarBuilder()
    s = KiteStream("k", "t", [101], b)
    zero = dtm.fromtimestamp(0)
    s._safe_on_ticks(None, [{"instrument_token": 101, "last_price": 10.0, "volume_traded": 5,
                             "exchange_timestamp": zero, "last_trade_time": zero},
                            {"instrument_token": 101, "last_price": None},
                            {"no_token": True}])
    assert s.bad_ticks >= 1
    s._on_ticks = lambda ws, t: 1 / 0
    s._safe_on_ticks(None, [{}])                                 # handler error is swallowed and counted
    assert s.bad_ticks >= 2


def test_symbols_missing_from_bulk_history_come_from_kite():
    """23-Oct-2026: ICICIPRULI -> ICICILIFE; the bulk source had no history under the new symbol."""
    class Hist:
        name = "yahoo"

        def get_daily_batch(self, tickers, s, e):
            return {t: pd.DataFrame({"open": [1.0], "high": [1.0], "low": [1.0], "close": [99.0], "volume": [1.0]},
                                    index=pd.DatetimeIndex([pd.Timestamp("2026-10-13")])) for t in tickers if t != "TCS"}
    k = FakeKite()
    k.ohlc = lambda syms: {}
    p = KiteProvider(k, InstrumentMap(ROWS), rate_per_second=1000, clock=lambda: T("2026-10-14 09:00"), history=Hist())
    d = p.get_daily_batch(["TCS", "NIFTY50"], date(2026, 9, 1), date(2026, 10, 13))
    assert not d["TCS"].empty and len(k.calls) >= 1           # TCS fetched from Kite
