"""Fast watch: second-level early warnings from the Kite live stream.

The full scanner works on CLOSED 1-minute bars, so a move that starts at 11:32:10 is seen at
~11:33:10 at the earliest. This watcher looks at the live ticks every few seconds (including the
minute still in progress) and prints an EARLY WARNING when a stock moves fast on heavy volume.
It is only a heads-up: the next full scan decides whether it is a real alert.

Read-only and in-memory (no network, no database writes); results are logged to a CSV so the
benefit can be measured later. Never a buy/sell signal.
"""
from __future__ import annotations

import csv
import math
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple

import pandas as pd

from app.detection.quality import render_early_history


@dataclass
class FastHit:
    ts: pd.Timestamp
    ticker: str
    direction: str            # UP / DN
    price: float
    move_pct: float           # over the window (incl. the minute in progress)
    window_min: int
    volume_multiple: float    # window volume / normal for that time of day (nan if unknown)
    day_pct: float            # vs previous close


class FastWatch:
    def __init__(self, scanner, kite, cal, every_seconds: float = 5.0, window_min: int = 3,
                 move_pct: float = 2.0, volume_multiple: float = 3.0, cooldown_min: int = 15,
                 start: str = "09:17", stop: str = "15:20", log_file: Optional[Path] = None,
                 printer: Callable[[str], None] = print, clock: Optional[Callable[[], pd.Timestamp]] = None):
        self.sc, self.kite, self.cal = scanner, kite, cal
        self.every, self.window, self.move_pct, self.vol_mult = every_seconds, window_min, move_pct, volume_multiple
        self.cooldown = pd.Timedelta(minutes=cooldown_min)
        self.start_t, self.stop_t = pd.Timestamp(start).time(), pd.Timestamp(stop).time()
        self.log_file, self.printer = log_file, printer
        self.clock = clock or cal.now
        self.last_hit: Dict[Tuple[str, str], pd.Timestamp] = {}
        self._stop = threading.Event()

    # ------------------------------------------------------------------ one pass
    def check(self, now: Optional[pd.Timestamp] = None):
        now = now or self.clock()
        if not (self.start_t <= now.time() < self.stop_t):
            return []
        b, imap = self.kite.builder, self.kite.instruments
        if b is None or self.kite.stream_stale_since() is not None:
            return []
        cur = now.floor("min")
        ref_min = cur - pd.Timedelta(minutes=self.window)
        m_now = self.cal.minute_of_session(cur)
        hits = []
        for t, c in list(self.sc.ctx.items()):
            if not getattr(c, "eligible", False):
                continue
            tok = imap.token(t)
            if tok is None:
                continue
            bars = b.recent(tok, ref_min - pd.Timedelta(minutes=1))
            if not bars or bars[-1][0] < cur - pd.Timedelta(minutes=1):
                continue
            before = [x for x in bars if x[0] < ref_min]
            ref = float(before[-1][2]) if before else float(bars[0][1])
            last = float(bars[-1][2])
            if ref <= 0 or last <= 0:
                continue
            move = (last / ref - 1) * 100
            if abs(move) < self.move_pct:
                continue
            vol = float(sum(x[3] for x in bars if x[0] >= ref_min))
            elapsed = self.window + (now - cur).total_seconds() / 60.0
            exp = float("nan")
            prof = getattr(c, "profile", None)
            if prof is not None and getattr(prof, "mean_minute_vol", None) is not None:
                lo = max(0, m_now - self.window)
                per = prof.mean_minute_vol[lo:m_now + 1]
                if len(per):
                    exp = float(per.mean()) * elapsed
            # 19-Oct-2026: some profiles expect almost nothing for a minute (missing source bars), which
            # showed 8,179x volume. Never expect less than a quarter of an average minute of the day.
            adv = getattr(getattr(c, "stats", None), "adv_shares", None)
            if adv and adv > 0:
                floor = 0.25 * adv / self.cal.session_minutes * elapsed
                exp = floor if not (exp == exp) else max(exp, floor)      # exp == exp: not NaN
            vm = vol / exp if exp and exp > 0 and math.isfinite(exp) else float("nan")
            if not (vm >= self.vol_mult) and not (math.isnan(vm) and abs(move) >= 2 * self.move_pct):
                continue
            d = "UP" if move > 0 else "DN"
            key = (t, d)
            if key in self.last_hit and now - self.last_hit[key] < self.cooldown:
                continue
            self.last_hit[key] = now
            pc = getattr(getattr(c, "stats", None), "prev_close", None) or float("nan")
            hits.append(FastHit(now, t, d, last, move, self.window, vm, (last / pc - 1) * 100 if pc else float("nan")))
        for h in hits:
            self._report(h)
        return hits

    def _report(self, h: FastHit):
        arrow = "▲" if h.direction == "UP" else "▼"
        # 29-Oct-2026: 100-800x readings were checked against Kite minute data and are REAL (news days, new
        # listings with a thin history). Above 50x the exact number means little, so the screen caps it.
        vm = ("50x+" if h.volume_multiple >= 50 else f"{h.volume_multiple:.1f}x") \
            if math.isfinite(h.volume_multiple) else "n/a"
        self.printer(f"\n⚡ EARLY [{h.ts:%H:%M:%S}] {h.ticker} {arrow} {h.move_pct:+.1f}% in last {h.window_min} min "
                     f"(volume {vm} normal) · price ₹{h.price:,.2f} · day {h.day_pct:+.1f}%"
                     f"  - heads-up only, full check at the next scan"
                     + (f"\n{render_early_history()}" if render_early_history() else "") + "\n")
        if self.log_file is not None:
            try:
                new = not self.log_file.exists()
                self.log_file.parent.mkdir(parents=True, exist_ok=True)
                with open(self.log_file, "a", newline="", encoding="utf-8") as fh:
                    w = csv.writer(fh)
                    if new:
                        w.writerow(["time", "ticker", "dir", "price", "move_pct", "window_min",
                                    "volume_multiple", "day_pct"])
                    w.writerow([f"{h.ts:%Y-%m-%d %H:%M:%S}", h.ticker, h.direction, round(h.price, 2),
                                round(h.move_pct, 2), h.window_min, round(h.volume_multiple, 2)
                                if math.isfinite(h.volume_multiple) else "", round(h.day_pct, 2)])
            except OSError:
                pass

    # ------------------------------------------------------------------ thread
    def run(self):
        while not self._stop.wait(self.every):
            try:
                self.check()
            except Exception as exc:   # never disturb the scanner
                self.printer(f"   fast watch error: {exc!r}")

    def start(self):
        th = threading.Thread(target=self.run, name="fast-watch", daemon=True)
        th.start()
        return th

    def stop(self):
        self._stop.set()
