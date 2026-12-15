"""Trading-session calendar helpers (IST by default)."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Iterable, Optional

import numpy as np
import pandas as pd

from app.config import SessionCfg


class SessionCalendar:
    def __init__(self, cfg: SessionCfg):
        self.tz = cfg.timezone
        self.open_t = time.fromisoformat(cfg.open)
        self.close_t = time.fromisoformat(cfg.close)
        self.holidays = {date.fromisoformat(d) for d in cfg.holidays}
        self.session_minutes = int(
            (datetime.combine(date.min, self.close_t) - datetime.combine(date.min, self.open_t)).seconds / 60)

    # ---- day level -----------------------------------------------------
    def is_trading_day(self, d: date) -> bool:
        return d.weekday() < 5 and d not in self.holidays

    def session_open(self, d: date) -> pd.Timestamp:
        return pd.Timestamp(datetime.combine(d, self.open_t)).tz_localize(self.tz)

    def session_close(self, d: date) -> pd.Timestamp:
        return pd.Timestamp(datetime.combine(d, self.close_t)).tz_localize(self.tz)

    def previous_trading_day(self, d: date) -> date:
        d = d - timedelta(days=1)
        while not self.is_trading_day(d):
            d -= timedelta(days=1)
        return d

    def trading_days(self, start: date, end: date) -> list[date]:
        out, d = [], start
        while d <= end:
            if self.is_trading_day(d):
                out.append(d)
            d += timedelta(days=1)
        return out

    # ---- minute level --------------------------------------------------
    def now(self) -> pd.Timestamp:
        return pd.Timestamp.now(tz=self.tz)

    def is_open(self, ts: Optional[pd.Timestamp] = None) -> bool:
        ts = self.localize(ts or self.now())
        return (self.is_trading_day(ts.date())
                and self.session_open(ts.date()) <= ts <= self.session_close(ts.date()))

    def minute_of_session(self, ts: pd.Timestamp) -> int:
        """0 for the 09:15 bar … session_minutes-1 for the last bar (clipped)."""
        ts = self.localize(ts)
        m = int((ts - self.session_open(ts.date())).total_seconds() // 60)
        return int(np.clip(m, 0, self.session_minutes - 1))

    def elapsed_fraction(self, ts: pd.Timestamp) -> float:
        """Fraction of the session elapsed at `ts` (bar *end* convention)."""
        return min(1.0, (self.minute_of_session(ts) + 1) / self.session_minutes)

    def localize(self, ts) -> pd.Timestamp:
        ts = pd.Timestamp(ts)
        return ts.tz_localize(self.tz) if ts.tzinfo is None else ts.tz_convert(self.tz)

    def minute_index(self, index: pd.DatetimeIndex) -> np.ndarray:
        """Vectorised minute-of-session for every timestamp (clipped to the session)."""
        idx = index.tz_convert(self.tz) if index.tz is not None else index.tz_localize(self.tz)
        m = (np.asarray(idx.hour) * 60 + np.asarray(idx.minute)) - (self.open_t.hour * 60 + self.open_t.minute)
        return np.clip(m, 0, self.session_minutes - 1)
