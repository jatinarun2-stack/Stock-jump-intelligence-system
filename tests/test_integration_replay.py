"""End-to-end: synthetic market with known events → the real Scanner.

Fine-grained (1-minute) scans around each injected event measure detection
delay. A coarse sweep (every 15 minutes) over all days, plus the event
windows, checks for false positives.
"""
from datetime import date, timedelta

import pandas as pd
import pytest

from app.config import load_config
from app.data.market.synthetic import SyntheticMarket, SyntheticProvider
from app.database.repository import Repository
from app.replay import default_scenario
from app.scanner import Scanner, load_universe
from app.utils.time import SessionCalendar

END = date(2026, 9, 29)


@pytest.fixture(scope="module")
def world():
    cfg = load_config(overrides={"alerts": {"sinks": []}})
    cal = SessionCalendar(cfg.session)
    uni = load_universe(cfg)
    days = cal.trading_days(END - timedelta(days=30), END)[-10:]
    events, overrides = default_scenario(days)
    mkt = SyntheticMarket(uni, cal, END - timedelta(days=200), END, intraday_days=30,
                          events=events, overrides=overrides, seed=11)
    repo = Repository("sqlite:///:memory:")
    sc = Scanner(cfg, SyntheticProvider(mkt), uni, repo=repo, sinks=[], calendar=cal, mode="replay")

    alerts = {}          # (ticker, day) -> first alert snapshot
    notifications = []

    def run(ts):
        r = sc.scan(ts)
        notifications.extend(r.notifications)
        for s in r.by_status("alert"):
            alerts.setdefault((s["ticker"], ts.date()), s)
        return r

    for d in days:
        open_ts = cal.session_open(d)
        minutes = set(range(15, cal.session_minutes + 1, 15))
        for e in events:
            if e.day == d:
                t0 = cal.minute_of_session(mkt.event_onset(e))
                minutes |= set(range(max(1, t0 - 5), min(cal.session_minutes, t0 + 30) + 1))
        for m in sorted(minutes):
            run(open_ts + pd.Timedelta(minutes=m))
    return dict(cfg=cfg, cal=cal, mkt=mkt, events=events, days=days, alerts=alerts,
                notifications=notifications, repo=repo, scanner=sc)


def _delay(world, ticker, ev):
    hit = world["alerts"].get((ticker, ev.day))
    if hit is None:
        return None
    return (pd.Timestamp(hit["as_of"]) - world["mkt"].event_onset(ev)).total_seconds() / 60


@pytest.mark.parametrize("ticker,max_delay", [("TATAPOWER", 5), ("INFY", 6), ("ICICIBANK", 5),
                                              ("SUNPHARMA", 5), ("WIPRO", 5), ("HINDUNILVR", 12)])
def test_company_events_detected_quickly(world, ticker, max_delay):
    ev = next(e for e in world["events"] if e.kind == "company" and e.target == ticker)
    d = _delay(world, ticker, ev)
    assert d is not None, f"{ticker} event missed"
    assert 0 <= d <= max_delay, f"{ticker} detected after {d} min"


def test_direction_of_down_move(world):
    ev = next(e for e in world["events"] if e.target == "INFY")
    assert world["alerts"][("INFY", ev.day)]["direction"] == -1


def test_illiquid_stock_filtered(world):
    assert not any(t == "NESTLEIND" for t, _ in world["alerts"])
    assert not world["scanner"].ctx["NESTLEIND"].eligible


def test_high_volatility_stock_not_flagged(world):
    assert not any(t == "VEDL" for t, _ in world["alerts"])


def test_sector_and_market_moves_not_called_company_specific(world):
    mkt = world["mkt"]
    for e in world["events"]:
        if e.kind in ("sector", "market"):
            affected = [t for t, s in mkt.specs.items() if e.kind == "market" or s.sector == e.target]
            flagged = [t for t in affected if (t, e.day) in world["alerts"]]
            assert not flagged, f"{e.kind} event misflagged as company-specific: {flagged}"


def test_no_false_positives_on_null_stock_days(world):
    truth = {(e.target, e.day) for e in world["events"] if e.kind == "company"}
    fps = [k for k in world["alerts"] if k not in truth]
    assert len(fps) <= 1, f"false positives: {fps}"


def test_onset_estimates_close_to_truth(world):
    for e in world["events"]:
        if e.kind != "company" or (e.target, e.day) not in world["alerts"]:
            continue
        est = world["alerts"][(e.target, e.day)].get("price_onset")
        err = abs((pd.Timestamp(est) - world["mkt"].event_onset(e)).total_seconds() / 60)
        assert err <= 3, f"{e.target}: onset error {err} min"


def test_suppression_limits_notifications(world):
    per_event = {}
    for n in world["notifications"]:
        per_event[n["alert_id"]] = per_event.get(n["alert_id"], 0) + 1
    assert per_event and max(per_event.values()) <= 3


def test_alert_payload_is_evidence_first(world):
    p = world["notifications"][0]
    for key in ("ticker", "price", "return_pct", "volume_multiple", "jump_score", "classification",
                "timing", "catalyst", "evidence", "disclaimers"):
        assert key in p
    # Phase 4: no filings/news in this synthetic world -> said plainly, nothing invented
    assert p["catalyst"]["status"] == "NONE_FOUND" and p["catalyst"]["top"] is None
    assert all({"claim", "source", "timestamp"} <= set(e) for e in p["evidence"])
    assert "news_catalyst" in p["missing_components"]


def test_database_populated(world):
    repo = world["repo"]
    assert repo.count("scan_runs") > 100
    assert repo.count("alerts") == len({n["alert_id"] for n in world["notifications"]})
    assert repo.count("detections") >= repo.count("alerts")
