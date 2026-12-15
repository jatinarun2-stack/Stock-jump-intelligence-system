import pytest

from app.config import JumpScoreCfg, load_config
from app.detection.jump_score import ScoreInputs, compute_jump_score, evaluate_gate, ramp


def _inputs(**kw):
    base = dict(day_z=4.0, max_window_z=5.0, volume_multiple=4.0, recent_volume_multiple=6.0,
                idio_z=3.5, atr_move=2.5, direction=1)
    base.update(kw)
    return ScoreInputs(**base)


def test_ramp():
    assert ramp(0.5, 1, 5) == 0
    assert ramp(3, 1, 5) == 50
    assert ramp(9, 1, 5) == 100
    assert ramp(float("nan"), 1, 5) == 0


def test_missing_news_is_renormalised(cfg):
    js = compute_jump_score(_inputs(), cfg.jump_score)
    assert "news_catalyst" in js.missing
    assert abs(sum(js.weights_used.values()) - 1) < 1e-9
    assert 0 <= js.score <= 100


def test_score_monotonic_in_abnormality(cfg):
    lo = compute_jump_score(_inputs(day_z=2, max_window_z=2, volume_multiple=1.2, recent_volume_multiple=1.0,
                                    idio_z=1, atr_move=0.5), cfg.jump_score)
    hi = compute_jump_score(_inputs(), cfg.jump_score)
    assert hi.score > lo.score + 40


def test_weights_come_from_config():
    cfg = load_config(overrides={"jump_score": {"weights": {
        "price_abnormality": 1.0, "volume_abnormality": 0.0, "relative_strength": 0.0,
        "volatility_adjusted": 0.0, "news_catalyst": 0.0}}})
    js = compute_jump_score(_inputs(volume_multiple=50), cfg.jump_score)
    assert js.score == pytest.approx(js.components["price_abnormality"], abs=0.01)


def test_invalid_weights_rejected():
    with pytest.raises(ValueError):
        JumpScoreCfg(weights={"price_abnormality": 0.9, "volume_abnormality": 0.3})


def test_relative_strength_counts_only_in_move_direction(cfg):
    against = compute_jump_score(_inputs(idio_z=-4.0), cfg.jump_score)   # stock up, but less than sector
    assert against.components["relative_strength"] == 0


def _gate(cfg, score=85, ret=6.0, w5=2.5, z=4.0, vol=3.5, comp=5.0):
    js = compute_jump_score(_inputs(), cfg.jump_score)
    js.score = score
    return evaluate_gate(jump=js, move_magnitude_pct=abs(ret), window_returns_pct={5: w5, 15: 1.0, 60: 1.0},
                         day_z=z, volume_multiple=vol, company_component_pct=comp, th=cfg.alert_thresholds)


def test_gate_statuses(cfg):
    assert _gate(cfg).status == "alert"
    assert _gate(cfg, score=60).status == "candidate"
    assert _gate(cfg, score=30).status == "below_threshold"
    assert _gate(cfg, comp=0.5).status == "market_wide"                 # sector/market drove it
    js = compute_jump_score(_inputs(), cfg.jump_score); js.score = 90
    g = evaluate_gate(jump=js, move_magnitude_pct=6, window_returns_pct={5: 3.0}, day_z=4, volume_multiple=3,
                      company_component_pct=2.0, company_share=0.3, th=cfg.alert_thresholds)
    assert g.status == "market_wide"                                    # company part only 30 % of the move
    assert _gate(cfg, vol=1.1).status == "candidate"                    # no volume confirmation
    g = _gate(cfg, ret=1.2, w5=0.5, z=3.5)                              # tiny move in a low-vol stock
    assert g.status != "alert" and any("abs_move" in f for f in g.failed_checks)


def test_gate_requires_a_trigger(cfg):
    g = _gate(cfg, w5=0.5, z=2.0, vol=2.0)
    assert "no_price_or_volume_trigger" in g.failed_checks
