import pandas as pd
import pytest

from app.data.market.base import DataQualityError, MarketDataProvider, ProviderError, validate_ohlcv
from app.data.market.fallback import FallbackMarketDataProvider
from tests.conftest import make_daily


class Fake(MarketDataProvider):
    def __init__(self, name, fail=False, bad=False):
        self.name, self.fail, self.bad, self.calls = name, fail, bad, 0

    def get_intraday(self, ticker, start, end, interval="1m"):
        return self.get_daily(ticker, None, None)

    def get_daily(self, ticker, start, end):
        self.calls += 1
        if self.fail:
            raise ProviderError(f"{self.name} down")
        df = make_daily(n=10)
        if self.bad:
            df["close"] = -1
        return df


def test_falls_back_to_second_provider():
    a, b = Fake("a", fail=True), Fake("b")
    health = []
    fb = FallbackMarketDataProvider([a, b], health_callback=lambda *x: health.append(x))
    df = fb.get_daily("X", None, None)
    assert len(df) == 10 and fb.last_source["X"] == "b"
    assert [h[0] for h in health] == ["a", "b"] and health[0][1] is False


def test_bad_data_triggers_fallback():
    fb = FallbackMarketDataProvider([Fake("a", bad=True), Fake("b")])
    fb.get_daily("X", None, None)
    assert fb.last_source["X"] == "b"


def test_all_fail_raises():
    fb = FallbackMarketDataProvider([Fake("a", fail=True), Fake("b", fail=True)])
    with pytest.raises(ProviderError):
        fb.get_daily("X", None, None)


def test_circuit_breaker_skips_then_recovers():
    now = [0.0]
    a, b = Fake("a", fail=True), Fake("b")
    fb = FallbackMarketDataProvider([a, b], failure_threshold=2, cooldown_seconds=60, clock=lambda: now[0])
    for _ in range(5):
        fb.get_daily("X", None, None)
    assert a.calls == 2                       # opened after 2 failures, then skipped
    now[0] = 61
    a.fail = False
    fb.get_daily("X", None, None)
    assert a.calls == 3 and fb.last_source["X"] == "a"   # half-open trial succeeded


def test_batch_fills_gaps_from_next_provider():
    class Partial(Fake):
        def get_intraday_batch(self, tickers, start, end, interval="1m"):
            return {t: make_daily(n=5) for t in tickers if t != "B"}
    fb = FallbackMarketDataProvider([Partial("p"), Fake("q")])
    out = fb.get_intraday_batch(["A", "B"], None, None)
    assert set(out) == {"A", "B"} and fb.last_source["B"] == "q"


def test_validate_ohlcv():
    with pytest.raises(DataQualityError):
        validate_ohlcv(pd.DataFrame({"close": [1.0]}), "x")
    df = make_daily(n=3)
    df.loc[df.index[0], "high"] = 0.5          # inconsistent high gets repaired
    out = validate_ohlcv(df, "x")
    assert (out["high"] >= out[["open", "close"]].max(axis=1)).all()
