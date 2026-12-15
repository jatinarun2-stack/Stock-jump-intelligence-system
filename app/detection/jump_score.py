"""Configurable Jump Score (0–100) and the alert gate.

Each component is mapped to 0–100 by a linear ramp between the `floor` and
`cap` values in config. The weights also come from config. When a component
is unavailable (for example news before Phase 4), its weight is spread over
the other components. Every alert lists which components were missing.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional

from app.config import AlertThresholdsCfg, JumpScoreCfg


def ramp(x: float, floor: float, cap: float) -> float:
    if x is None or not math.isfinite(x):
        return 0.0
    return 100.0 * min(1.0, max(0.0, (x - floor) / (cap - floor)))


@dataclass
class ScoreInputs:
    day_z: float                  # signed
    max_window_z: float           # absolute
    volume_multiple: Optional[float]
    recent_volume_multiple: Optional[float]
    idio_z: Optional[float]       # signed company-specific z
    atr_move: Optional[float]     # signed
    direction: int                # +1 / −1
    idio_window_z: Optional[float] = None  # signed company-specific z over short windows
    news_score: Optional[float] = None   # 0–100, Phase 4


@dataclass
class JumpScore:
    score: float
    components: Dict[str, Optional[float]]
    raw: Dict[str, Optional[float]]
    weights_used: Dict[str, float]
    missing: List[str] = field(default_factory=list)

    def to_dict(self):
        return asdict(self)


def compute_jump_score(x: ScoreInputs, cfg: JumpScoreCfg) -> JumpScore:
    r = cfg.ramps
    price_raw = max(abs(x.day_z), cfg.window_z_discount * x.max_window_z)

    vol_raw = None
    if x.volume_multiple is not None and math.isfinite(x.volume_multiple):
        rec = x.recent_volume_multiple if (x.recent_volume_multiple is not None
                                           and math.isfinite(x.recent_volume_multiple)) else 0.0
        vol_raw = max(x.volume_multiple, cfg.recent_surge_discount * rec)

    # relative strength counts only if the company-specific part points the same way as the move
    rs_raw = None
    if x.idio_z is not None:
        rs_raw = max(0.0, x.idio_z * x.direction)
        if x.idio_window_z is not None:
            rs_raw = max(rs_raw, cfg.window_z_discount * x.idio_window_z * x.direction)
    atr_raw = None if x.atr_move is None else max(0.0, x.atr_move * x.direction)

    comps: Dict[str, Optional[float]] = {
        "price_abnormality": ramp(price_raw, r["price_abnormality"].floor, r["price_abnormality"].cap),
        "volume_abnormality": None if vol_raw is None else ramp(
            math.log(max(vol_raw, 1e-9)), math.log(r["volume_abnormality"].floor), math.log(r["volume_abnormality"].cap)),
        "relative_strength": None if rs_raw is None else ramp(rs_raw, r["relative_strength"].floor, r["relative_strength"].cap),
        "volatility_adjusted": None if atr_raw is None else ramp(atr_raw, r["volatility_adjusted"].floor, r["volatility_adjusted"].cap),
        "news_catalyst": x.news_score,
    }
    raw = {"price_abnormality": price_raw, "volume_abnormality": vol_raw, "relative_strength": rs_raw,
           "volatility_adjusted": atr_raw, "news_catalyst": x.news_score}

    missing = [k for k, v in comps.items() if v is None and cfg.weights.get(k, 0) > 0]
    avail_w = {k: w for k, w in cfg.weights.items() if comps.get(k) is not None}
    if cfg.renormalize_missing_components:
        tot = sum(avail_w.values())
        weights = {k: w / tot for k, w in avail_w.items()} if tot > 0 else {}
    else:
        weights = avail_w
    score = sum(weights[k] * comps[k] for k in weights)
    return JumpScore(score=round(score, 2), components=comps, raw=raw, weights_used=weights, missing=missing)


# --------------------------------------------------------------------------
@dataclass
class GateDecision:
    status: str                  # "alert" | "candidate" | "market_wide" | "below_threshold"
    triggers: List[str]
    failed_checks: List[str]

    def to_dict(self):
        return asdict(self)


def evaluate_gate(*, jump: JumpScore, move_magnitude_pct: float, window_returns_pct: Dict[int, Optional[float]],
                  day_z: float, volume_multiple: Optional[float], company_component_pct: Optional[float],
                  th: AlertThresholdsCfg, company_share: Optional[float] = None) -> GateDecision:
    """`volume_multiple` should be the EFFECTIVE multiple used by the score:
    max(cumulative-vs-time-of-day, discount × last-15-min surge). Cumulative
    volume alone reacts too slowly to a midday jump."""
    trig: List[str] = []
    for w, thr in ((5, th.price_change_5m), (15, th.price_change_15m), (60, th.price_change_1h)):
        v = window_returns_pct.get(w)
        if v is not None and abs(v) >= thr:
            trig.append(f"{w}m_move {v:+.2f}% ≥ {thr}%")
    if abs(day_z) >= th.return_zscore:
        trig.append(f"return_z {day_z:+.2f} ≥ {th.return_zscore}")
    vm = volume_multiple if (volume_multiple is not None and math.isfinite(volume_multiple)) else None
    price_trig = bool(trig)
    # 08-Oct-2026 review: volume-only alerts with a 2-3 % move were right 4/15 times, with >= 3 % 13/19 times
    vol_min_move = th.min_abs_move_pct if price_trig else max(th.min_abs_move_pct, th.volume_trigger_min_move_pct)
    if vm is not None and vm >= th.volume_multiple and move_magnitude_pct >= vol_min_move:
        trig.append(f"volume {vm:.1f}× ≥ {th.volume_multiple}×")

    failed: List[str] = []
    if not trig:
        failed.append("no_price_or_volume_trigger" if price_trig or vm is None or vm < th.volume_multiple
                      else f"volume_only_needs_move>={th.volume_trigger_min_move_pct}%")
    if move_magnitude_pct < th.min_abs_move_pct:
        failed.append(f"abs_move<{th.min_abs_move_pct}%")
    if vm is None or vm < th.min_volume_multiple:
        failed.append(f"volume<{th.min_volume_multiple}×")
    if jump.score < th.jump_score:
        failed.append(f"jump_score<{th.jump_score}")

    market_wide = ((company_component_pct is not None
                    and abs(company_component_pct) < th.min_idiosyncratic_move_pct)
                   or (company_share is not None and company_share < th.min_company_share))

    if not failed:
        if market_wide and not th.alert_on_market_wide:
            return GateDecision("market_wide", trig, ["idiosyncratic_move_too_small"])
        return GateDecision("alert", trig, [])
    if jump.score >= th.candidate_score:
        return GateDecision("candidate", trig, failed)
    return GateDecision("below_threshold", trig, failed)
