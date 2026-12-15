import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import load_config  # noqa: E402
from app.utils.time import SessionCalendar  # noqa: E402

TZ = "Asia/Kolkata"


@pytest.fixture
def cfg():
    return load_config(overrides={"database": {"url": "sqlite:///:memory:"}, "alerts": {"sinks": []}})


@pytest.fixture
def cal(cfg):
    return SessionCalendar(cfg.session)


def make_day_bars(cal, day, closes, volumes=None, first_open=None):
    """Build 1-minute bars starting 09:15 from a list of closes."""
    closes = np.asarray(closes, dtype=float)
    n = len(closes)
    idx = pd.date_range(cal.session_open(day), periods=n, freq="1min")
    opens = np.concatenate([[first_open if first_open is not None else closes[0]], closes[:-1]])
    vol = np.full(n, 1000.0) if volumes is None else np.asarray(volumes, dtype=float)
    return pd.DataFrame({"open": opens, "high": np.maximum(opens, closes), "low": np.minimum(opens, closes),
                         "close": closes, "volume": vol}, index=idx)


def make_daily(n=80, start_price=100.0, sigma=0.015, seed=0, end="2026-09-28", volume=1e6):
    rng = np.random.default_rng(seed)
    r = rng.normal(0, sigma, n)
    close = start_price * np.exp(np.cumsum(r))
    idx = pd.bdate_range(end=end, periods=n)
    return pd.DataFrame({"open": close, "high": close * 1.01, "low": close * 0.99, "close": close,
                         "volume": np.full(n, volume)}, index=idx)
