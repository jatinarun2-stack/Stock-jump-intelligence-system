"""Historical replay: step a simulated clock through past sessions minute by
minute, and (with synthetic ground truth) score the detector.

Replay uses exactly the same Scanner as live mode. Look-ahead is prevented
because providers and metric functions only return bars that had closed by
`as_of`.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import date
from typing import Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

from app.scanner import ScanResult, Scanner


def replay_day(scanner: Scanner, day: date, step_min: int = 1, first_minute: int = 1,
               callback=None) -> List[ScanResult]:
    cal = scanner.cal
    if not cal.is_trading_day(day):
        return []
    scanner.prepare_day(day)
    open_ts = cal.session_open(day)
    results = []
    for m in range(first_minute, cal.session_minutes + 1, step_min):
        r = scanner.scan(open_ts + pd.Timedelta(minutes=m))
        results.append(r)
        if callback:
            callback(r)
    return results


@dataclass
class ReplayReport:
    days: int
    stock_days: int
    true_events: int
    detected: int
    detection_rate: float
    avg_delay_min: Optional[float]
    max_delay_min: Optional[float]
    false_positive_events: int
    false_positive_rate_per_100_stock_days: float
    factor_events_misflagged: int      # sector/market moves alerted as company-specific
    notifications: int
    alert_events: int
    notifications_per_event: float
    onset_error_min: Optional[float]   # mean |estimated onset − true onset|
    details: List[dict] = field(default_factory=list)

    def to_dict(self):
        return asdict(self)


def evaluate_against_truth(results: Iterable[ScanResult], events, market, scanner: Scanner,
                           days: List[date]) -> ReplayReport:
    """`events`: InjectedEvent list; `market`: SyntheticMarket (for onsets)."""
    first_alert: Dict[Tuple[str, date], dict] = {}
    notif = 0
    for r in results:
        notif += len(r.notifications)
        for s in r.by_status("alert"):
            key = (s["ticker"], pd.Timestamp(s["as_of"]).date())
            if key not in first_alert:
                first_alert[key] = s

    company = {(e.target, e.day): e for e in events if e.kind == "company"}
    factor_affected = set()
    for e in events:
        if e.kind == "sector":
            factor_affected |= {(t, e.day) for t, sp in market.specs.items() if sp.sector == e.target}
        elif e.kind == "market":
            factor_affected |= {(t, e.day) for t in market.specs}

    delays, onset_err, details, detected = [], [], [], 0
    eligible_truth = 0
    for key, e in company.items():
        ctx = None
        scanner.prepare_day(e.day) if scanner.day != e.day else None
        ctx = scanner.ctx.get(e.target)
        if ctx is None or not ctx.eligible:
            details.append({"ticker": e.target, "day": str(e.day), "result": "filtered (by design)",
                            "reasons": ctx.filter_reasons if ctx else ["unknown"]})
            continue
        eligible_truth += 1
        onset = market.event_onset(e)
        hit = first_alert.get(key)
        if hit is not None and pd.Timestamp(hit["as_of"]) >= onset:
            detected += 1
            dly = (pd.Timestamp(hit["as_of"]) - onset).total_seconds() / 60
            delays.append(dly)
            if hit.get("price_onset"):
                onset_err.append(abs((pd.Timestamp(hit["price_onset"]) - onset).total_seconds() / 60))
            details.append({"ticker": e.target, "day": str(e.day), "result": "detected", "delay_min": dly,
                            "true_onset": onset.strftime("%H:%M"), "est_onset": hit.get("price_onset"),
                            "move_at_detection_pct": round(hit["price"]["ret_prev_close_pct"], 2),
                            "jump_score": hit["jump"]["score"]})
        else:
            details.append({"ticker": e.target, "day": str(e.day), "result": "MISSED"})

    fp = [k for k in first_alert if k not in company]
    misflag = [k for k in fp if k in factor_affected]
    for k in fp:
        s = first_alert[k]
        details.append({"ticker": k[0], "day": str(k[1]), "result": "false_positive" + (" (factor event)" if k in factor_affected else ""),
                        "as_of": s["as_of"], "move_pct": round(s["price"]["ret_prev_close_pct"], 2),
                        "jump_score": s["jump"]["score"]})
    stock_days = len(days) * sum(1 for c in scanner.ctx.values() if c.eligible)
    n_events = len(first_alert)
    return ReplayReport(
        days=len(days), stock_days=stock_days, true_events=eligible_truth, detected=detected,
        detection_rate=detected / eligible_truth if eligible_truth else float("nan"),
        avg_delay_min=float(np.mean(delays)) if delays else None,
        max_delay_min=float(np.max(delays)) if delays else None,
        false_positive_events=len(fp),
        false_positive_rate_per_100_stock_days=100 * len(fp) / stock_days if stock_days else float("nan"),
        factor_events_misflagged=len(misflag), notifications=notif, alert_events=n_events,
        notifications_per_event=notif / n_events if n_events else 0.0,
        onset_error_min=float(np.mean(onset_err)) if onset_err else None, details=details)


def default_scenario(days: List[date]):
    """Ten-session test scenario covering the cases in the brief. Needs ≥ 8 days."""
    from app.data.market.synthetic import InjectedEvent as E
    d = days
    events = [
        E("company", d[0], "10:35", +0.070, "TATAPOWER", duration_min=6, volume_multiple=6),   # classic order-win jump
        E("company", d[1], "13:05", -0.060, "INFY", duration_min=8, volume_multiple=5),        # sharp fall
        E("sector", d[2], "11:00", +0.040, "Metals", duration_min=20, volume_multiple=2.5),    # sector-wide
        E("market", d[3], "10:15", -0.030, "", duration_min=30, volume_multiple=2.0),          # market-wide
        E("company", d[4], "14:00", +0.035, "HINDUNILVR", duration_min=10, volume_multiple=4),  # modest move, low-vol stock
        E("company", d[5], "09:15", +0.050, "ICICIBANK", duration_min=2, volume_multiple=5),   # opening jump (pre-market news)
        E("company", d[6], "11:20", +0.080, "NESTLEIND", duration_min=5, volume_multiple=6),   # illiquid → must be filtered
        E("company", d[7], "12:10", +0.055, "SUNPHARMA", duration_min=5, volume_multiple=5),
        E("company", d[7], "12:40", -0.050, "WIPRO", duration_min=5, volume_multiple=5),
    ]
    overrides = {
        "HINDUNILVR": {"sigma_daily": 0.008},                     # low-vol: +3.5 % is ~4σ
        "VEDL": {"sigma_daily": 0.045},                           # high-vol: big noise, should NOT alert
        "NESTLEIND": {"adv_shares": 20_000.0, "price": 150.0},    # ₹0.3 Cr/day → filtered
    }
    return events, overrides
