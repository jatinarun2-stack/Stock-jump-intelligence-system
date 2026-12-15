"""Early warnings from live ticks (16-Oct-2026: alerts came ~1 minute after the move started)."""
from types import SimpleNamespace

import numpy as np
import pandas as pd

from app.config import load_config
from app.data.market.kite import BarBuilder, InstrumentMap, KiteProvider
from app.fast_watch import FastWatch
from app.utils.time import SessionCalendar
from tests.test_kite import ROWS, FakeKite, FakeStream, T


def setup(now, jump=0.02, vol=6000):
    cal = SessionCalendar(load_config().session)
    b = BarBuilder()
    cum = 0
    for k in range(10):                               # 11:20-11:29 quiet: 100 shares a minute at 500
        cum += 100
        b.add(101, T(f"2026-10-16 11:2{k}:30"), 500.0, cum)
    b.add(101, T("2026-10-16 11:30:10"), 500.0 * (1 + jump / 2), cum + vol // 2)
    b.add(101, T("2026-10-16 11:30:40"), 500.0 * (1 + jump), cum + vol)        # minute still open
    kite = KiteProvider(FakeKite(), InstrumentMap(ROWS), rate_per_second=1000,
                        stream=FakeStream(T("2026-10-16 09:05")), builder=b, clock=lambda: now)
    prof = SimpleNamespace(mean_minute_vol=np.full(cal.session_minutes, 100.0))
    sc = SimpleNamespace(ctx={"TCS": SimpleNamespace(eligible=True, profile=prof,
                                                     stats=SimpleNamespace(prev_close=490.0))})
    out = []
    return FastWatch(sc, kite, cal, printer=out.append, clock=lambda: now), out


def test_fast_move_on_volume_warns_within_seconds():
    now = T("2026-10-16 11:30:45")
    fw, out = setup(now)
    hits = fw.check()
    assert len(hits) == 1 and hits[0].direction == "UP" and hits[0].move_pct > 1.9
    assert "EARLY" in out[0] and "11:30:45" in out[0]
    assert fw.check() == []                                   # cooldown: no repeat


def test_small_move_or_thin_volume_is_ignored():
    now = T("2026-10-16 11:30:45")
    fw, _ = setup(now, jump=0.005)
    assert fw.check() == []
    fw, _ = setup(now, vol=300)
    assert fw.check() == []


def test_tiny_profile_does_not_give_absurd_volume():
    """19-Oct-2026: GALLANTT showed 8,179x because the profile expected ~0 shares for that minute."""
    now = T("2026-10-16 11:30:45")
    fw, out = setup(now, jump=0.03)
    c = fw.sc.ctx["TCS"]
    c.profile.mean_minute_vol[:] = 0.001
    c.stats.adv_shares = 375 * 100.0                       # an average minute = 100 shares
    hits = fw.check()
    assert hits and hits[0].volume_multiple < 100


def test_default_move_is_two_percent():
    now = T("2026-10-16 11:30:45")
    fw, _ = setup(now, jump=0.017)                           # 1.7%: below the new 2% bar
    assert fw.move_pct == 2.0 and fw.check() == []
