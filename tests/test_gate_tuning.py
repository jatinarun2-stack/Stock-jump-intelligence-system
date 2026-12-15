"""Gate rules added after the 08-Oct-2026 review."""
from types import SimpleNamespace

from app.config import AlertThresholdsCfg
from app.detection.jump_score import evaluate_gate

TH = AlertThresholdsCfg()


def _gate(move, wins, vol, score=85):
    return evaluate_gate(jump=SimpleNamespace(score=score), move_magnitude_pct=move, window_returns_pct=wins,
                         day_z=1.0, volume_multiple=vol, company_component_pct=move, th=TH, company_share=0.9)


def test_volume_alone_needs_three_percent():
    g = _gate(2.2, {5: 0.8, 15: 1.5, 60: 2.2}, vol=12)
    assert g.status == "candidate" and any("volume_only" in f for f in g.failed_checks)
    assert _gate(3.4, {5: 0.8, 15: 1.5, 60: 3.4}, vol=12).status == "alert"


def test_price_trigger_with_volume_still_alerts_at_two_percent():
    assert _gate(2.3, {5: 2.3, 15: 2.3, 60: 2.3}, vol=5).status == "alert"
