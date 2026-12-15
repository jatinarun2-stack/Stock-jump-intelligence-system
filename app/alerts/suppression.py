"""Alert suppression: one event per (ticker, direction, trading day).

A repeat detection updates the existing event and does not create a new
alert. A new notification ("escalate") is sent only when the move extends
materially, or when the score rises by enough and the cooldown has passed.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Dict, Optional, Tuple

import pandas as pd

from app.config import SuppressionCfg


@dataclass
class OpenEvent:
    alert_id: str
    ticker: str
    direction: int
    trade_date: str
    first_detected: pd.Timestamp
    last_updated: pd.Timestamp
    last_notified: pd.Timestamp
    onset_ts: Optional[pd.Timestamp]
    peak_score: float
    last_score: float
    peak_move_pct: float
    last_move_pct: float
    notified_score: float
    notified_move_pct: float
    n_updates: int = 0
    n_notifications: int = 1

    def to_row(self, payload: dict) -> dict:
        d = asdict(self)
        for k in ("last_notified", "notified_score", "notified_move_pct"):
            d.pop(k)
        d["status"] = "open"
        d["catalyst_status"] = "NOT_ANALYSED"
        d["payload"] = payload
        return d


class EventManager:
    def __init__(self, cfg: SuppressionCfg):
        self.cfg = cfg
        self.events: Dict[Tuple[str, int, str], OpenEvent] = {}

    def process(self, ticker: str, direction: int, as_of: pd.Timestamp, score: float, move_pct: float,
                onset_ts: Optional[pd.Timestamp]) -> Tuple[OpenEvent, str]:
        """Returns (event, action) where action ∈ {"new", "escalate", "update"}.
        Only "new" and "escalate" should notify the sinks."""
        day = as_of.date().isoformat()
        key = (ticker, direction, day)
        ev = self.events.get(key)
        if ev is None:
            ev = OpenEvent(alert_id=f"{ticker}-{day.replace('-', '')}-{'UP' if direction > 0 else 'DN'}",
                           ticker=ticker, direction=direction, trade_date=day, first_detected=as_of,
                           last_updated=as_of, last_notified=as_of, onset_ts=onset_ts, peak_score=score,
                           last_score=score, peak_move_pct=move_pct, last_move_pct=move_pct,
                           notified_score=score, notified_move_pct=move_pct)
            self.events[key] = ev
            return ev, "new"

        ev.n_updates += 1
        ev.last_updated, ev.last_score, ev.last_move_pct = as_of, score, move_pct
        ev.peak_score = max(ev.peak_score, score)
        if abs(move_pct) > abs(ev.peak_move_pct):
            ev.peak_move_pct = move_pct
        # the onset is fixed at first detection; later bars cannot move it earlier

        move_ext = abs(move_pct) - abs(ev.notified_move_pct)
        score_up = score - ev.notified_score
        since = as_of - ev.last_notified
        cooled = since >= pd.Timedelta(minutes=self.cfg.cooldown_minutes)
        floor_ok = since >= pd.Timedelta(minutes=self.cfg.min_minutes_between_notifications)
        if floor_ok and (move_ext >= self.cfg.escalation_move_pct
                         or (score_up >= self.cfg.escalation_score_delta and cooled)):
            ev.last_notified, ev.notified_score, ev.notified_move_pct = as_of, score, move_pct
            ev.n_notifications += 1
            return ev, "escalate"
        return ev, "update"

    def restore(self, rows) -> int:
        """Re-load today's events from the database after a restart, so a restarted scanner neither
        re-announces them as 'new' nor overwrites their first-detected time and history."""
        n = 0
        for r in rows:
            first = pd.Timestamp(r["first_detected"])
            last = pd.Timestamp(r["last_updated"]) if r.get("last_updated") is not None else first
            tz = "Asia/Kolkata"
            first = first.tz_localize(tz) if first.tzinfo is None else first
            last = last.tz_localize(tz) if last.tzinfo is None else last
            onset = r.get("onset_ts")
            onset = (pd.Timestamp(onset).tz_localize(tz) if pd.Timestamp(onset).tzinfo is None else pd.Timestamp(onset)) \
                if onset is not None and not (isinstance(onset, float) and pd.isna(onset)) else None
            key = (r["ticker"], int(r["direction"]), r["trade_date"])
            if key in self.events:
                continue
            self.events[key] = OpenEvent(
                alert_id=r["alert_id"], ticker=r["ticker"], direction=int(r["direction"]), trade_date=r["trade_date"],
                first_detected=first, last_updated=last, last_notified=last, onset_ts=onset,
                peak_score=float(r["peak_score"]), last_score=float(r["last_score"]),
                peak_move_pct=float(r["peak_move_pct"]), last_move_pct=float(r["last_move_pct"]),
                notified_score=float(r["last_score"]), notified_move_pct=float(r["last_move_pct"]),
                n_updates=int(r.get("n_updates") or 0), n_notifications=int(r.get("n_notifications") or 1))
            n += 1
        return n

    def reset_day(self, day: str) -> None:
        self.events = {k: v for k, v in self.events.items() if k[2] == day}
