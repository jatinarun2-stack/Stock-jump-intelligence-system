"""Provider fallback chain with a per-provider circuit breaker.

    Provider A → Provider B → Provider C → log failure (raise ProviderError)
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Callable, Dict, Iterable, List, Optional

import pandas as pd

from app.data.market.base import MarketDataProvider, ProviderError, validate_ohlcv

log = logging.getLogger(__name__)

HealthCallback = Callable[[str, bool, float, Optional[str]], None]


@dataclass
class _Breaker:
    failure_threshold: int
    cooldown_seconds: float
    failures: int = 0
    opened_at: Optional[float] = None

    def available(self, now: float) -> bool:
        if self.opened_at is None:
            return True
        if now - self.opened_at >= self.cooldown_seconds:  # half-open: allow a trial call
            return True
        return False

    def record(self, ok: bool, now: float) -> None:
        if ok:
            self.failures, self.opened_at = 0, None
        else:
            self.failures += 1
            if self.failures >= self.failure_threshold:
                self.opened_at = now


class FallbackMarketDataProvider(MarketDataProvider):
    name = "fallback"

    def __init__(self, providers: List[MarketDataProvider], failure_threshold: int = 3,
                 cooldown_seconds: float = 300, health_callback: Optional[HealthCallback] = None,
                 clock: Callable[[], float] = time.monotonic):
        if not providers:
            raise ValueError("at least one provider required")
        self.providers = providers
        self._clock = clock
        self._breakers: Dict[str, _Breaker] = {
            p.name: _Breaker(failure_threshold, cooldown_seconds) for p in providers}
        self._health_cb = health_callback
        self.last_source: Dict[str, str] = {}

    # ------------------------------------------------------------------
    def _call(self, what: str, ticker: str, fn: Callable[[MarketDataProvider], pd.DataFrame]) -> pd.DataFrame:
        errors = []
        for p in self.providers:
            br = self._breakers[p.name]
            now = self._clock()
            if not br.available(now):
                errors.append(f"{p.name}: circuit open")
                continue
            t0 = time.perf_counter()
            try:
                df = validate_ohlcv(fn(p), f"{p.name}:{ticker}")
                br.record(True, now)
                self._health(p.name, True, t0, None)
                self.last_source[ticker] = p.name
                return df
            except ProviderError as exc:
                br.record(False, now)
                self._health(p.name, False, t0, str(exc))
                errors.append(f"{p.name}: {exc}")
                log.debug("provider %s failed %s for %s (%s); falling back", p.name, what, ticker, exc)
            except Exception as exc:  # unexpected → treat as provider failure, keep going
                br.record(False, now)
                self._health(p.name, False, t0, repr(exc))
                errors.append(f"{p.name}: {exc!r}")
                log.info("provider %s raised unexpected error: %r", p.name, exc)
        log.info("all providers failed %s for %s: %s", what, ticker, "; ".join(errors))
        raise ProviderError(f"all providers failed for {ticker}: {'; '.join(errors)}")

    def _health(self, name: str, ok: bool, t0: float, err: Optional[str]) -> None:
        if self._health_cb:
            try:
                self._health_cb(name, ok, (time.perf_counter() - t0) * 1000, err)
            except Exception:  # pragma: no cover - logging must never break scanning
                log.exception("health callback failed")

    # ------------------------------------------------------------------
    def get_intraday(self, ticker, start, end, interval="1m"):
        return self._call("intraday", ticker, lambda p: p.get_intraday(ticker, start, end, interval))

    def get_daily(self, ticker, start: date, end: date):
        return self._call("daily", ticker, lambda p: p.get_daily(ticker, start, end))

    def get_daily_batch(self, tickers: Iterable[str], start, end):
        return self._batch(list(tickers), lambda p, ts: p.get_daily_batch(ts, start, end), "daily")

    def get_intraday_batch(self, tickers: Iterable[str], start, end, interval="1m"):
        return self._batch(list(tickers), lambda p, ts: p.get_intraday_batch(ts, start, end, interval), "intraday")

    def _batch(self, tickers, fn, what):
        remaining = list(tickers)
        out: Dict[str, pd.DataFrame] = {}
        for p in self.providers:
            if not remaining:
                break
            br = self._breakers[p.name]
            now = self._clock()
            if not br.available(now):
                continue
            t0 = time.perf_counter()
            try:
                got = fn(p, remaining)
            except Exception as exc:
                br.record(False, now)
                self._health(p.name, False, t0, repr(exc))
                continue
            ok_any = False
            for t, df in got.items():
                try:
                    out[t] = validate_ohlcv(df, f"{p.name}:{t}")
                    self.last_source[t] = p.name
                    ok_any = True
                except ProviderError:
                    pass
            br.record(ok_any, now)
            self._health(p.name, ok_any, t0, None if ok_any else "batch returned no valid data")
            remaining = [t for t in remaining if t not in out]
        if remaining:
            log.info("no provider returned %s data for %d tickers: %s", what, len(remaining), remaining[:10])
        return out
