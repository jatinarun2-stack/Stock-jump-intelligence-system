"""Zerodha Kite Connect market data (official exchange data).

Read-only: this module never places, modifies or cancels orders.

Pieces
------
* TokenStore        - today's access token in data/kite_token.json (expires 06:00 IST next day).
* InstrumentMap     - NSE symbol / index name -> instrument_token (Kite instrument dump, cached daily).
* BarBuilder        - turns WebSocket ticks into 1-minute OHLCV bars (bar = minute it STARTS).
* KiteStream        - KiteTicker WebSocket in a background thread feeding a BarBuilder.
* KiteProvider      - MarketDataProvider: daily + past minute candles from the historical API,
                      today's bars from the live stream (historical API fills anything the
                      stream missed: late start, disconnects).

Verified limits (kite.trade docs, Oct-2026): historical 3 req/s, 3,000 instruments per
WebSocket connection, access token valid until 06:00 next day.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

import pandas as pd

from app.data.market.base import MarketDataProvider, ProviderError, completed_bars, empty_frame, OHLCV
from app.data.market.ratelimit import TokenBucket

log = logging.getLogger(__name__)
IST = "Asia/Kolkata"

# our index names -> Kite tradingsymbol (segment INDICES)
INDEX_NAMES = {
    "NIFTY50": "NIFTY 50", "NIFTY_BANK": "NIFTY BANK", "NIFTY_IT": "NIFTY IT",
    "NIFTY_PHARMA": "NIFTY PHARMA", "NIFTY_ENERGY": "NIFTY ENERGY", "NIFTY_AUTO": "NIFTY AUTO",
    "NIFTY_FMCG": "NIFTY FMCG", "NIFTY_METAL": "NIFTY METAL", "NIFTY_REALTY": "NIFTY REALTY",
    "NIFTY_MEDIA": "NIFTY MEDIA", "NIFTY_PSU_BANK": "NIFTY PSU BANK", "NIFTY_INFRA": "NIFTY INFRA",
    "NIFTY_MIDCAP_100": "NIFTY MIDCAP 100",
}
MINUTE_SPAN = timedelta(days=30)       # stay well inside Kite's per-request limit for minute candles
DAY_SPAN = timedelta(days=1500)


# --------------------------------------------------------------------------- token
class TokenStore:
    """data/kite_token.json = {"access_token": ..., "login_time": ISO (IST), "user_id": ...}.
    A token is usable from its login until 06:00 IST of the following day."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def save(self, access_token: str, login_time: datetime, user_id: str = "") -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lt = pd.Timestamp(login_time)
        lt = lt.tz_localize(IST) if lt.tzinfo is None else lt.tz_convert(IST)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"access_token": access_token, "login_time": lt.isoformat(),
                                   "user_id": user_id}), encoding="utf-8")
        os.replace(tmp, self.path)

    def load(self, now: Optional[pd.Timestamp] = None) -> Optional[str]:
        """Today's valid access token, or None (missing / expired)."""
        if not self.path.exists():
            return None
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            lt = pd.Timestamp(d["login_time"])
        except Exception:
            return None
        now = now if now is not None else pd.Timestamp.now(tz=IST)
        expiry = (lt.tz_convert(IST).normalize() + pd.Timedelta(days=1, hours=6))
        return d.get("access_token") if now < expiry else None


# --------------------------------------------------------------------------- instruments
class InstrumentMap:
    """Symbol -> instrument_token for NSE equities and NSE indices."""

    def __init__(self, rows: Iterable[dict]):
        self.by_symbol: Dict[str, int] = {}
        self.index_by_name: Dict[str, int] = {}
        for r in rows:
            if r.get("exchange") != "NSE":
                continue
            seg, sym, tok = r.get("segment"), r.get("tradingsymbol"), r.get("instrument_token")
            if not sym or tok is None:
                continue
            if seg == "INDICES":
                self.index_by_name[sym] = int(tok)
            elif seg == "NSE" and r.get("instrument_type", "EQ") == "EQ":
                self.by_symbol.setdefault(sym, int(tok))

    def quote_symbol(self, ticker: str) -> Optional[str]:
        """'NSE:<tradingsymbol>' as the quote/ohlc API wants it."""
        if ticker in INDEX_NAMES:
            return f"NSE:{INDEX_NAMES[ticker]}" if INDEX_NAMES[ticker] in self.index_by_name else None
        for s in (ticker, f"{ticker}-BE", f"{ticker}-BZ"):
            if s in self.by_symbol:
                return f"NSE:{s}"
        return None

    def token(self, ticker: str) -> Optional[int]:
        if ticker in INDEX_NAMES:
            return self.index_by_name.get(INDEX_NAMES[ticker])
        for s in (ticker, f"{ticker}-BE", f"{ticker}-BZ"):     # trade-to-trade series carry a suffix
            if s in self.by_symbol:
                return self.by_symbol[s]
        return None

    @classmethod
    def load(cls, kite, cache_dir: Path, today: date) -> "InstrumentMap":
        """Instrument dump, downloaded once a day and cached as CSV."""
        cache_dir = Path(cache_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
        f = cache_dir / f"kite_instruments_{today.isoformat()}.csv"
        if f.exists():
            return cls(pd.read_csv(f).to_dict("records"))
        try:
            rows = kite.instruments("NSE")
        except Exception as exc:
            raise ProviderError(f"kite: instrument list unavailable: {exc!r}") from exc
        pd.DataFrame(rows)[["instrument_token", "tradingsymbol", "name", "segment", "exchange",
                            "instrument_type"]].to_csv(f, index=False)
        # keep only today's file - ONLY the dated NSE lists (kite_instruments_YYYY-MM-DD.csv): 25-Nov-2026 the old
        # pattern also deleted lab_download's kite_instruments_NFO_<date>.csv (F&O list + lot sizes) every morning
        for old in cache_dir.glob("kite_instruments_*.csv"):
            if old != f and re.fullmatch(r"kite_instruments_\d{4}-\d{2}-\d{2}\.csv", old.name):
                try:
                    old.unlink()
                except OSError:
                    pass
        return cls(rows)


# --------------------------------------------------------------------------- live bars
class BarBuilder:
    """1-minute OHLCV bars from ticks. Thread-safe.

    * bar timestamp = minute START (IST), like every other provider here
    * bar volume = growth of the exchange's cumulative day volume during that minute
      (the first bar also contains the pre-open auction volume, as exchange candles do)
    * ticks before the session open or after the close are ignored
    """

    def __init__(self, open_time: str = "09:15", close_time: str = "15:30"):
        self.open_t, self.close_t = pd.Timestamp(open_time).time(), pd.Timestamp(close_time).time()
        self._lock = threading.Lock()
        self._bars: Dict[int, Dict[pd.Timestamp, List[float]]] = {}   # token -> minute -> [o,h,l,c,cumvol_end]
        self._cum_before: Dict[int, Dict[pd.Timestamp, float]] = {}    # token -> minute -> cum vol before it
        self._last_cum: Dict[int, float] = {}
        self.day: Optional[date] = None
        self.first_tick: Optional[pd.Timestamp] = None
        self.last_tick: Optional[pd.Timestamp] = None

    def add(self, token: int, ts: pd.Timestamp, price: float, cum_volume: Optional[float]) -> None:
        ts = pd.Timestamp(ts)
        ts = ts.tz_localize(IST) if ts.tzinfo is None else ts.tz_convert(IST)
        if not (self.open_t <= ts.time() < self.close_t) or not price or price <= 0:
            return
        minute = ts.floor("min")
        with self._lock:
            if self.day != ts.date():                           # new day: start fresh
                self._bars, self._cum_before, self._last_cum = {}, {}, {}
                self.day, self.first_tick = ts.date(), ts
            bars = self._bars.setdefault(token, {})
            cum = float(cum_volume) if cum_volume is not None else self._last_cum.get(token, 0.0)
            if token not in self._last_cum:
                # first tick of this instrument today. In a normal start (before/at the open) the
                # baseline is 0, so the 09:15 bar includes the pre-open auction volume like exchange
                # candles. Joining mid-session, the day's volume so far must NOT land in one bar.
                open_ts = ts.normalize() + pd.Timedelta(hours=self.open_t.hour, minutes=self.open_t.minute)
                self._last_cum[token] = cum if ts >= open_ts + pd.Timedelta(minutes=1) else 0.0
            b = bars.get(minute)
            if b is None:
                self._cum_before.setdefault(token, {})[minute] = self._last_cum.get(token, 0.0)
                bars[minute] = [price, price, price, price, cum]
            else:
                b[1], b[2], b[3] = max(b[1], price), min(b[2], price), price
                b[4] = max(b[4], cum)
            self._last_cum[token] = max(self._last_cum.get(token, 0.0), cum)
            self.last_tick = ts if self.last_tick is None or ts > self.last_tick else self.last_tick

    def recent(self, token: int, since: pd.Timestamp) -> List[Tuple[pd.Timestamp, float, float, float]]:
        """Light-weight [(minute, open, close, volume)] from `since` on, incl. the minute in progress."""
        with self._lock:
            src = self._bars.get(token)
            if not src:
                return []
            before = self._cum_before.get(token, {})
            out = [(m, v[0], v[3], max(0.0, v[4] - before.get(m, 0.0))) for m, v in src.items() if m >= since]
        out.sort(key=lambda x: x[0])
        return out

    def frame(self, token: int, since: Optional[pd.Timestamp] = None) -> pd.DataFrame:
        """Bars of one instrument; with `since`, only minutes >= since (a live scan asks for the last
        ~10 minutes - building the whole day for 490 stocks every minute cost more as the day went on)."""
        with self._lock:
            src = self._bars.get(token, {})
            bars = dict(src) if since is None else {m: list(v) for m, v in src.items() if m >= since}
            before = self._cum_before.get(token, {})
            before = {m: before.get(m, 0.0) for m in bars}
        if not bars:
            return empty_frame(IST)
        idx = sorted(bars)
        rows = [[bars[m][0], bars[m][1], bars[m][2], bars[m][3], max(0.0, bars[m][4] - before.get(m, 0.0))]
                for m in idx]
        return pd.DataFrame(rows, columns=OHLCV, index=pd.DatetimeIndex(idx))


class KiteStream:
    """KiteTicker WebSocket (mode FULL: exchange timestamps + cumulative volume) feeding a BarBuilder.
    Records when it was connected, so the provider can back-fill any gap from the historical API."""

    def __init__(self, api_key: str, access_token: str, tokens: List[int], builder: BarBuilder,
                 ticker_factory: Optional[Callable] = None):
        self.api_key, self.access_token, self.tokens, self.builder = api_key, access_token, tokens, builder
        self._factory = ticker_factory
        self.ws = None
        self.connected = False
        self.connected_since: Optional[pd.Timestamp] = None
        self.gaps: List[Tuple[pd.Timestamp, pd.Timestamp]] = []    # [disconnect, reconnect) windows
        self._down_at: Optional[pd.Timestamp] = None
        self.error: Optional[str] = None
        self.bad_ticks = 0

    def start(self) -> None:
        if self._factory is not None:
            self.ws = self._factory(self.api_key, self.access_token)
        else:
            from kiteconnect import KiteTicker
            self.ws = KiteTicker(self.api_key, self.access_token, reconnect=True,
                                 reconnect_max_tries=300, reconnect_max_delay=30)
        self.ws.on_ticks = self._safe_on_ticks
        parse = getattr(self.ws, "_parse_binary", None)
        if parse is not None:
            def safe_parse(payload, _parse=parse):
                try:
                    return _parse(payload)
                except Exception as exc:  # a packet the library cannot decode: drop it, keep the stream
                    self.bad_ticks += 1
                    if self.bad_ticks <= 3:
                        log.warning("kite stream: could not decode a packet (%d bytes): %r", len(payload), exc)
                    return []
            self.ws._parse_binary = safe_parse
        self.ws.on_connect = self._on_connect
        self.ws.on_close = self._on_close
        self.ws.on_error = self._on_error
        self.ws.on_reconnect = lambda ws, n: log.info("kite stream reconnecting (attempt %s)", n)
        self.ws.connect(threaded=True)

    def stop(self) -> None:
        if self.ws is not None:
            try:
                self.ws.close()
            except Exception:
                pass

    # callbacks (run in the WebSocket thread)
    def _on_connect(self, ws, response=None):
        now = pd.Timestamp.now(tz=IST)
        if self._down_at is not None:
            self.gaps.append((self._down_at, now))
            self._down_at = None
        self.connected = True
        self.connected_since = self.connected_since or now
        for i in range(0, len(self.tokens), 3000):
            chunk = self.tokens[i:i + 3000]
            ws.subscribe(chunk)
            ws.set_mode(ws.MODE_FULL, chunk)
        log.info("kite stream connected, %d instruments subscribed", len(self.tokens))

    def _on_close(self, ws, code=None, reason=None):
        if self.connected:
            self._down_at = pd.Timestamp.now(tz=IST)
        self.connected = False
        if code is not None:
            log.info("kite stream closed (%s %s)", code, reason)

    def _on_error(self, ws, code=None, reason=None):
        self.error = f"{code} {reason}"
        log.info("kite stream error: %s %s", code, reason)

    def _safe_on_ticks(self, ws, ticks):
        """kiteconnect calls this without any error handling: an exception here reaches Twisted
        ("Unhandled Error"), the connection drops and every reconnect fails the same way."""
        try:
            self._on_ticks(ws, ticks)
        except Exception as exc:
            self.bad_ticks += 1
            if self.bad_ticks <= 3:
                log.warning("kite stream: tick handler error %r (stream kept alive)", exc)

    def _on_ticks(self, ws, ticks):
        now = pd.Timestamp.now(tz=IST)
        prev = self.builder.last_tick
        if prev is not None and prev.date() == now.date() and now - prev > pd.Timedelta(seconds=90):
            # the stream went quiet without a close event (PC asleep, network hiccup): those minutes and
            # the first one after (its volume would contain everything traded meanwhile) are re-loaded
            # from the historical API by the provider
            self.gaps.append((prev, now))
            log.info("kite stream: no ticks %s-%s, will back-fill", f"{prev:%H:%M}", f"{now:%H:%M}")
        for t in ticks:
            try:
                ts = _tick_time(t.get("exchange_timestamp")) or _tick_time(t.get("last_trade_time")) or now
                self.builder.add(t["instrument_token"], ts, t.get("last_price"), t.get("volume_traded"))
            except Exception as exc:     # one odd tick must never kill the stream (19-Oct-2026)
                self.bad_ticks += 1
                if self.bad_ticks <= 3:
                    log.warning("kite stream: skipped a tick it could not read (%r): %r", exc,
                                {k: t.get(k) for k in ("instrument_token", "last_price", "exchange_timestamp")})


def _tick_time(ts) -> Optional[pd.Timestamp]:
    """Exchange time of a tick as IST, or None. kiteconnect builds it with datetime.fromtimestamp(), i.e.
    naive local time; a zero timestamp becomes 1970-01-01 and Windows' astimezone() raises OSError
    for it (19-Oct-2026 pre-open: the stream died with 'Unhandled Error')."""
    if ts is None:
        return None
    try:
        if getattr(ts, "year", 2000) < 2000:
            return None
        if getattr(ts, "tzinfo", None) is None:
            return pd.Timestamp(ts).tz_localize(IST)     # this PC runs on IST, as the exchange does
        return pd.Timestamp(ts).tz_convert(IST)
    except Exception:
        return None


# --------------------------------------------------------------------------- provider
def _err(exc: Exception) -> ProviderError:
    return exc if isinstance(exc, ProviderError) else ProviderError(f"kite: {exc!r}")


class KiteProvider(MarketDataProvider):
    name = "kite"

    def __init__(self, kite, instruments: InstrumentMap, tz: str = IST, rate_per_second: float = 2.8,
                 stream: Optional[KiteStream] = None, builder: Optional[BarBuilder] = None,
                 clock: Callable[[], pd.Timestamp] = lambda: pd.Timestamp.now(tz=IST),
                 history: Optional[MarketDataProvider] = None, workers: int = 3):
        self.kite, self.instruments, self.tz = kite, instruments, tz
        # 15-Oct-2026: Kite gives history one stock per request (3/s) -> ~20 min morning preparation for
        # 490 stocks. Bulk history (daily stats, 20-day volume profiles) now comes from a batched source
        # (Yahoo); Kite supplies what needs to be exact: the official previous close (1 request for all)
        # and today's live bars.
        self.history = history
        self.workers = max(1, workers)
        self.official_prev_close: Dict[str, float] = {}
        self.bucket = TokenBucket(rate_per_second * 60, burst=3)
        self.stream, self.builder = stream, builder
        self.clock = clock
        self._backfill: Dict[Tuple[int, pd.Timestamp, pd.Timestamp], pd.DataFrame] = {}
        self._gapfill_cache: Dict[Tuple[pd.Timestamp, pd.Timestamp], Dict[str, pd.DataFrame]] = {}
        self._gap_frames: Dict[int, pd.DataFrame] = {}     # token -> history bars for stream gaps
        self._lock = threading.Lock()
        self.dead: Optional[str] = None           # set when the token is rejected: fail fast afterwards

    # ---------------- helpers
    def _token(self, ticker: str) -> int:
        tok = self.instruments.token(ticker)
        if tok is None:
            raise ProviderError(f"kite: no instrument for {ticker}")
        return tok

    def _hist(self, token: int, start: datetime, end: datetime, interval: str) -> list:
        if self.dead:
            raise ProviderError(f"kite: {self.dead}")
        self.bucket.acquire()
        try:
            return self.kite.historical_data(token, start, end, interval)
        except Exception as exc:
            name = type(exc).__name__
            if name in ("TokenException", "PermissionException"):
                self.dead = f"access token rejected ({exc}) - run scripts/kite_login.py"
                log.warning("kite: %s", self.dead)
            raise _err(exc)

    def _minutes(self, token: int, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
        frames, s = [], start
        while s < end:
            e = min(end, s + MINUTE_SPAN)
            rows = self._hist(token, s.tz_convert(self.tz).tz_localize(None).to_pydatetime(),
                              e.tz_convert(self.tz).tz_localize(None).to_pydatetime(), "minute")
            if rows:
                frames.append(_to_frame(rows, self.tz))
            s = e
        if not frames:
            return empty_frame(self.tz)
        df = pd.concat(frames).sort_index()
        return df[~df.index.duplicated(keep="last")]

    # ---------------- batch (what the scanner uses)
    def prev_closes(self, tickers: List[str]) -> Dict[str, float]:
        """Official previous close for many stocks in a few requests (quote/ohlc API, 500 per call)."""
        sym = {t: self.instruments.quote_symbol(t) for t in tickers}
        sym = {t: s for t, s in sym.items() if s}
        out: Dict[str, float] = {}
        items = list(sym.items())
        for i in range(0, len(items), 500):
            chunk = items[i:i + 500]
            if self.dead:
                break
            self.bucket.acquire()
            try:
                res = self.kite.ohlc([s for _, s in chunk])
            except Exception as exc:
                log.info("kite ohlc failed: %r", exc)
                continue
            for t, s in chunk:
                c = ((res.get(s) or {}).get("ohlc") or {}).get("close")
                if c and c > 0:
                    out[t] = float(c)
        self.official_prev_close.update(out)
        return out

    def get_daily_batch(self, tickers, start: date, end: date) -> Dict[str, pd.DataFrame]:
        tickers = list(tickers)
        try:
            self.prev_closes(tickers)          # official closes, used by the scanner's prev-close check
        except Exception as exc:
            log.info("kite prev closes unavailable: %r", exc)
        if self.history is not None:
            out = dict(self.history.get_daily_batch(tickers, start, end) or {})
            # 23-Oct-2026: ICICIPRULI became ICICILIFE - the batched source had no history under the new
            # symbol. A few stocks it misses are fetched from Kite one by one (Kite keeps the history).
            missing = [t for t in tickers if out.get(t) is None or out[t].empty]
            if missing and len(missing) <= 25:
                out.update(self._parallel(missing, lambda t: self.get_daily(t, start, end)))
            return out
        return self._parallel(tickers, lambda t: self.get_daily(t, start, end))

    def get_intraday_batch(self, tickers, start, end, interval="1m") -> Dict[str, pd.DataFrame]:
        tickers = list(tickers)
        start, end = pd.Timestamp(start).tz_convert(self.tz), pd.Timestamp(end).tz_convert(self.tz)
        today = self.clock().normalize()
        past: Dict[str, pd.DataFrame] = {}
        if start < today and self.history is not None:
            # past sessions in bulk from the history source (volume profiles, previous-day repair)
            try:
                past = self.history.get_intraday_batch(tickers, start, min(end, today), interval)
            except Exception as exc:
                log.info("history source failed (%r); using Kite per stock", exc)
                past = {}
        if end <= today and self.history is not None and past:
            missing = [t for t in tickers if past.get(t) is None or past[t].empty]
            if missing and len(missing) <= 25:          # renamed symbols etc.: Kite has the history
                past = dict(past)
                past.update(self._parallel(missing, lambda t: self.get_intraday(t, start, end, interval)))
            return past

        gapfill = self._gapfill_batch(tickers, max(start, today), end) if end > today else {}

        def one(t):
            s = start if (self.history is None or t not in past) else max(start, today)
            if t in gapfill and self.instruments.token(t) is not None:
                with self._lock:
                    self._gap_frames[self.instruments.token(t)] = gapfill[t]
            df = self.get_intraday(t, s, end, interval)
            if t in past and not past[t].empty:
                df = pd.concat([past[t], df]).sort_index(kind="stable")
                df = df[~df.index.duplicated(keep="last")]
            return df
        # threads only help while waiting for Kite's servers; when today's minutes all come from the
        # live stream (normal case) the work is in-memory and threads only add overhead
        net = (start < today and (self.history is None or not past)) or \
            (end > today and bool(self._missing_windows(max(start, today), end)) and not gapfill)
        return self._parallel(tickers, one, threads=net)

    def _gapfill_batch(self, tickers, start: pd.Timestamp, end: pd.Timestamp) -> Dict[str, pd.DataFrame]:
        """Minutes the live stream missed (late start, network drop, lid closed) for ALL stocks in one
        batched request to the history source, instead of one Kite request per stock (490 stocks at
        3/s = ~3 min, seen 15-Oct-2026 10:05 after the Wi-Fi dropped). Stocks the batch misses still
        go to Kite one by one."""
        if self.history is None or self.stream is None or self.stream_stale_since() is not None:
            return {}
        if not self._missing_windows(start, end):
            return {}
        # whole (un-clipped) gaps, so the cache key stays the same while a gap slides through the
        # scanner's 10-minute window (16-Oct-2026: the same gap was re-downloaded every minute for 10 min)
        day0 = start.normalize() + pd.Timedelta(hours=self.builder.open_t.hour if self.builder else 9,
                                                minutes=self.builder.open_t.minute if self.builder else 15)
        windows = [w for w in self._missing_windows(min(day0, start), end) if w[1] > start and w[0] < end]
        if not windows:
            return {}
        a, b = min(w[0] for w in windows), max(w[1] for w in windows)
        key = (a, b)
        with self._lock:
            if key in self._gapfill_cache:
                return self._gapfill_cache[key]
        try:
            got = self.history.get_intraday_batch(tickers, a, b, "1m")
        except Exception as exc:
            log.info("gap fill from history failed (%r); using Kite per stock", exc)
            return {}
        out = {}
        for t, df in (got or {}).items():
            if df is None or df.empty:
                continue
            df = df[(df.index >= a) & (df.index < b)]
            # the history source is a minute or two behind: only use it when it covers the window's end
            if not df.empty and df.index[-1] >= min(b, self.clock().floor("min")) - pd.Timedelta(minutes=3):
                out[t] = df
        if b <= self.clock() - pd.Timedelta(minutes=5):
            with self._lock:
                self._gapfill_cache[key] = out
        log.info("gap %s-%s filled from %s for %d/%d stocks", f"{a:%H:%M}", f"{b:%H:%M}",
                 getattr(self.history, "name", "history"), len(out), len(tickers))
        return out

    def _parallel(self, tickers, fn, threads: bool = True) -> Dict[str, pd.DataFrame]:
        """Run per-stock Kite calls in a few threads (the token bucket still caps the request rate)."""
        out: Dict[str, pd.DataFrame] = {}
        if not threads or self.workers <= 1 or len(tickers) <= 1:
            for t in tickers:
                try:
                    out[t] = fn(t)
                except ProviderError as exc:
                    log.debug("kite: %s: %s", t, exc)
            return out
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=self.workers) as ex:
            futs = {t: ex.submit(fn, t) for t in tickers}
            for t, f in futs.items():
                try:
                    out[t] = f.result()
                except ProviderError as exc:
                    log.debug("kite: %s: %s", t, exc)
                except Exception as exc:
                    log.info("kite: %s: unexpected %r", t, exc)
        return out

    # ---------------- daily
    def get_daily(self, ticker, start: date, end: date) -> pd.DataFrame:
        token = self._token(ticker)
        frames, s = [], pd.Timestamp(start)
        while s <= pd.Timestamp(end):
            e = min(pd.Timestamp(end), s + DAY_SPAN)
            rows = self._hist(token, s.to_pydatetime(), (e + pd.Timedelta(hours=23, minutes=59)).to_pydatetime(),
                              "day")
            if rows:
                frames.append(_to_frame(rows, self.tz))
            s = e + pd.Timedelta(days=1)
        if not frames:
            raise ProviderError(f"kite: no daily data for {ticker}")
        df = pd.concat(frames).sort_index()
        df.index = pd.DatetimeIndex(df.index.tz_convert(self.tz).tz_localize(None).normalize())
        df = df[~df.index.duplicated(keep="last")]
        today = self.clock().date()
        df = df[(df.index.date >= start) & (df.index.date <= end) & (df.index.date < today)]  # no partial day
        if df.empty:
            raise ProviderError(f"kite: no daily data for {ticker} in range")
        return df

    # ---------------- intraday
    def get_intraday(self, ticker, start, end, interval="1m"):
        if interval != "1m":
            raise ProviderError("kite provider serves 1-minute bars only")
        token = self._token(ticker)
        start, end = pd.Timestamp(start).tz_convert(self.tz), pd.Timestamp(end).tz_convert(self.tz)
        today = self.clock().normalize()
        parts = []
        if start < today:                                           # past sessions: historical API
            parts.append(self._minutes(token, start, min(end, today)))
        if end > today:                                             # today: live stream (+ back-fill)
            parts.append(self._today(token, max(start, today), end))
        parts = [p for p in parts if p is not None and not p.empty]
        if not parts:
            raise ProviderError(f"kite: no intraday bars for {ticker}")
        df = pd.concat(parts).sort_index()
        df = df[~df.index.duplicated(keep="last")]
        df = completed_bars(df[df.index >= start], end, interval)
        if df.empty:
            raise ProviderError(f"kite: no completed bars for {ticker}")
        return df

    STALE_AFTER = pd.Timedelta(seconds=120)

    def stream_stale_since(self) -> Optional[pd.Timestamp]:
        """Time of the last live tick if the stream has gone quiet during market hours, else None.
        14-Oct-2026: after the PC slept the WebSocket never came back and bars froze at 14:35;
        the 'connected' flag alone did not show it."""
        s, b = self.stream, self.builder
        if s is None or b is None:
            return None
        now = self.clock()
        o = now.normalize() + pd.Timedelta(hours=b.open_t.hour, minutes=b.open_t.minute)
        c = now.normalize() + pd.Timedelta(hours=b.close_t.hour, minutes=b.close_t.minute)
        if not (o + pd.Timedelta(minutes=2) <= now <= c):
            return None
        last = b.last_tick if (b.last_tick is not None and b.last_tick.date() == now.date()) else s.connected_since
        if last is None:
            last = o
        last = max(last, o)
        return last if now - last > self.STALE_AFTER else None

    def _today(self, token: int, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
        s = self.stream
        stale = self.stream_stale_since()
        if stale is not None or (s is not None and not s.connected and s._down_at is not None):
            # stream disconnected right now: one batched request to the fallback beats 490 per-stock
            # Kite requests over a network that is probably down too (16-Oct-2026 11:33: 166 s)
            # no live ticks for a while: let the fallback chain (Yahoo) serve today instead of
            # serving frozen bars or re-downloading every stock from the historical API each minute
            raise ProviderError(f"kite: no live ticks since {(stale or s._down_at):%H:%M}")
        live = self.builder.frame(token, since=start) if self.builder is not None else empty_frame(self.tz)
        windows = self._missing_windows(start, end)
        if windows and not live.empty:
            # minutes the stream missed, or saw only partly (join / reconnect minute), come from
            # the historical API; drop the stream's version of them
            keep = pd.Series(True, index=live.index)
            for a, b in windows:
                keep &= ~((live.index >= a) & (live.index < b))
            live = live[keep.values]
        with self._lock:
            pre = self._gap_frames.pop(token, None)
        fill = []
        for a, b in windows:
            got = pre[(pre.index >= a.floor("min")) & (pre.index < b)] if pre is not None else None
            fill.append(got if got is not None and not got.empty else self._backfill_window(token, a, b))
        parts = [f for f in fill if f is not None and not f.empty] + ([live] if not live.empty else [])
        if not parts:
            return empty_frame(self.tz)
        df = pd.concat(parts).sort_index(kind="stable")
        return df[~df.index.duplicated(keep="last")]

    def _missing_windows(self, start: pd.Timestamp, end: pd.Timestamp) -> List[Tuple[pd.Timestamp, pd.Timestamp]]:
        """Parts of [start, end) the live stream did not see: before it connected, and disconnects."""
        s = self.stream
        if s is None or s.connected_since is None:
            return [(start, end)]
        out = []
        first = s.connected_since.ceil("min")              # minute the stream joined is partial
        if start < first:
            out.append((start, min(end, first)))
        for a, b in s.gaps + ([(s._down_at, max(end, s._down_at))] if s._down_at is not None else []):
            a, b = a.floor("min"), b.ceil("min")
            if b > start and a < end:
                out.append((max(a, start), min(b, end)))
        return out

    def _backfill_window(self, token: int, a: pd.Timestamp, b: pd.Timestamp) -> pd.DataFrame:
        """Historical minute candles for a stream gap. Cached once the window is fully in the past."""
        now = self.clock()
        key = (token, a, b)
        with self._lock:
            if key in self._backfill:
                return self._backfill[key]
        df = self._minutes(token, a, b)
        if b <= now - pd.Timedelta(minutes=2):           # closed window: candles final, cache them
            with self._lock:
                self._backfill[key] = df
        return df


def _to_frame(rows: list, tz: str) -> pd.DataFrame:
    df = pd.DataFrame(rows)
    if df.empty:
        return empty_frame(tz)
    idx = pd.DatetimeIndex(pd.to_datetime(df["date"]))
    idx = idx.tz_localize(tz) if idx.tz is None else idx.tz_convert(tz)
    out = df[OHLCV].astype(float)
    out.index = idx
    return out


# --------------------------------------------------------------------------- construction
@dataclass
class KiteSetup:
    provider: Optional[KiteProvider]
    stream: Optional[KiteStream]
    message: str


def build_kite(cfg, tickers: List[str], start_stream: bool = False, kite_factory=None,
               ticker_factory=None, history: Optional[MarketDataProvider] = None) -> KiteSetup:
    """KiteProvider from .env keys + today's token. Never raises: returns provider=None and a
    message saying why (the fallback chain then simply uses Yahoo)."""
    api_key = os.environ.get("KITE_API_KEY", "").strip()
    if not api_key:
        return KiteSetup(None, None, "kite: KITE_API_KEY not set in .env - using Yahoo")
    store = TokenStore(cfg.resolve_path(cfg.market_data.kite.token_file))
    token = store.load()
    if not token:
        return KiteSetup(None, None, "kite: no valid login for today - run  python scripts\\kite_login.py  "
                                     "(using Yahoo until then)")
    try:
        if kite_factory is not None:
            kite = kite_factory(api_key, token)
        else:
            from kiteconnect import KiteConnect
            kite = KiteConnect(api_key=api_key, timeout=20)
            kite.set_access_token(token)
        today = pd.Timestamp.now(tz=IST).date()
        imap = InstrumentMap.load(kite, cfg.resolve_path("data"), today)
    except Exception as exc:
        return KiteSetup(None, None, f"kite: setup failed ({exc!r}) - using Yahoo")
    missing = [t for t in tickers if imap.token(t) is None]
    builder = BarBuilder(cfg.session.open, cfg.session.close)
    stream = None
    if start_stream:
        toks = sorted({imap.token(t) for t in tickers if imap.token(t) is not None})
        stream = KiteStream(api_key, token, toks, builder, ticker_factory=ticker_factory)
        try:
            stream.start()
        except Exception as exc:
            log.warning("kite stream could not start: %r", exc)
            stream = None
    prov = KiteProvider(kite, imap, cfg.session.timezone, cfg.market_data.kite.rate_per_second,
                        stream=stream, builder=builder, history=history)
    msg = (f"kite: connected ({len(tickers) - len(missing)}/{len(tickers)} symbols mapped"
           + (f"; not on Kite: {', '.join(missing[:8])}" if missing else "")
           + ("; live stream started" if stream else "") + ")")
    return KiteSetup(prov, stream, msg)
