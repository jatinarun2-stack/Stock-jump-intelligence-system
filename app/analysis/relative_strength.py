"""Relative strength and statistical return decomposition.

    r_stock = β_m·r_market + β_s·(r_sector − r_market) + ε   (ε = company-specific)

This is a STATISTICAL attribution of the move. It does not identify a
catalyst.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, asdict
from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd


@dataclass
class Betas:
    beta_market: float
    beta_sector: float
    sigma_idio: float        # daily σ of ε
    n: int

    def to_dict(self):
        return asdict(self)


def _shrink(beta_hat: float, se: float, prior_mean: float = 1.0, prior_sd: float = 0.3) -> float:
    """Vasicek (Bayesian) shrinkage of an OLS beta towards a prior mean.
    With 60 daily observations a sector beta has a standard error of about
    0.3. Unshrunk, estimation noise leaks sector moves into the
    'company-specific' residual."""
    if not math.isfinite(se) or se <= 0:
        return beta_hat
    w = prior_sd ** 2 / (prior_sd ** 2 + se ** 2)
    return w * beta_hat + (1 - w) * prior_mean


def estimate_betas(stock_ret: pd.Series, market_ret: Optional[pd.Series],
                   sector_ret: Optional[pd.Series], sigma_total: float, min_obs: int = 20,
                   shrink: bool = True) -> Betas:
    """Two-step OLS on aligned daily log returns, Vasicek-shrunk towards 1 and
    clipped to [0, 3]. Falls back to (1, 1, σ_total) when data is short."""
    if market_ret is None or len(stock_ret) < min_obs:
        return Betas(1.0, 1.0 if sector_ret is not None else 0.0, sigma_total, 0)
    df = pd.concat({"s": stock_ret, "m": market_ret}, axis=1, sort=True)
    if sector_ret is not None:
        df["x"] = sector_ret
    df = df.dropna()
    n = len(df)
    if n < min_obs:
        return Betas(1.0, 1.0 if sector_ret is not None else 0.0, sigma_total, n)
    vm = df["m"].var()
    bm = df["s"].cov(df["m"]) / vm if vm > 0 else 1.0
    resid = df["s"] - bm * df["m"]
    if shrink and vm > 0:
        bm = _shrink(bm, resid.std(ddof=2) / (math.sqrt(vm) * math.sqrt(n)))
    bm = float(np.clip(bm, 0, 3))
    resid = df["s"] - bm * df["m"]
    bs = 0.0
    if "x" in df:
        sx = df["x"] - df["m"]
        vx = sx.var()
        if vx > 0:
            bs = resid.cov(sx) / vx
            if shrink:
                r2 = resid - bs * sx
                bs = _shrink(bs, r2.std(ddof=2) / (math.sqrt(vx) * math.sqrt(n)))
        bs = float(np.clip(bs, 0, 3))
        resid = resid - bs * sx
    return Betas(bm, bs, float(max(resid.std(ddof=1), 1e-4)), n)


@dataclass
class Decomposition:
    stock_ret_pct: float
    market_ret_pct: Optional[float]
    sector_ret_pct: Optional[float]
    market_source: str
    sector_source: str
    excess_vs_market_pct: Optional[float]
    excess_vs_sector_pct: Optional[float]
    market_component_pct: float
    sector_component_pct: float
    company_component_pct: float
    share_market: float
    share_sector: float
    share_company: float
    idio_z: float             # company component in session-scaled σ_idio units

    def to_dict(self):
        return asdict(self)


def decompose(r_stock: float, r_market: Optional[float], r_sector: Optional[float], betas: Betas,
              elapsed_fraction: float, market_source: str = "index", sector_source: str = "index") -> Decomposition:
    """All inputs are log returns from the previous close. Excess returns are reported as
    simple-return differences (e.g. +9.2 % − +1.4 % = +7.8 %); components are in log-% units."""
    rm = r_market if r_market is not None else 0.0
    rs = r_sector if r_sector is not None else rm
    mkt = betas.beta_market * rm
    sec = betas.beta_sector * (rs - rm) if r_sector is not None else 0.0
    comp = r_stock - mkt - sec
    tot = abs(mkt) + abs(sec) + abs(comp)
    shares = (abs(mkt) / tot, abs(sec) / tot, abs(comp) / tot) if tot > 0 else (0.0, 0.0, 1.0)
    # Overnight gap variance is present from 09:15, so part of the day's σ is
    # "used" at the open. 0.3 + 0.7·f is a conservative stand-in for that.
    scale = betas.sigma_idio * math.sqrt(0.3 + 0.7 * min(max(elapsed_fraction, 0.0), 1.0))
    pct = lambda x: 100 * (math.exp(x) - 1)  # noqa: E731
    return Decomposition(
        stock_ret_pct=pct(r_stock), market_ret_pct=pct(rm) if r_market is not None else None,
        sector_ret_pct=pct(rs) if r_sector is not None else None,
        market_source=market_source if r_market is not None else "unavailable",
        sector_source=sector_source if r_sector is not None else "unavailable",
        excess_vs_market_pct=pct(r_stock) - pct(rm) if r_market is not None else None,
        excess_vs_sector_pct=pct(r_stock) - pct(rs) if r_sector is not None else None,
        market_component_pct=100 * mkt, sector_component_pct=100 * sec, company_component_pct=100 * comp,
        share_market=shares[0], share_sector=shares[1], share_company=shares[2],
        idio_z=comp / scale if scale > 0 else 0.0)


def window_idio_z(stock_w: Dict[int, Optional[float]], mkt_w: Optional[Dict[int, Optional[float]]],
                  sec_w: Optional[Dict[int, Optional[float]]], betas: Betas, sigma_fn,
                  windows=(5, 15, 30)) -> Tuple[float, Dict[int, float], Dict[int, Tuple[float, float]]]:
    """Company-specific return over short windows, in σ units:
        ε_w = r_w − β_m·m_w − β_s·(s_w − m_w),   z_w = ε_w / σ_idio,w
    `sigma_fn(sigma_daily, w)` scales daily σ to a w-minute window.
    Returns (z with the largest |z|, per-window z, per-window (ε in log-%, company share of |move|))."""
    zs: Dict[int, float] = {}
    eps_pct: Dict[int, Tuple[float, float]] = {}
    for w in windows:
        r = stock_w.get(w)
        if r is None:
            continue
        m = (mkt_w or {}).get(w) or 0.0
        x = (sec_w or {}).get(w)
        f_m = betas.beta_market * m
        f_s = betas.beta_sector * (x - m) if x is not None else 0.0
        eps = r - f_m - f_s
        zs[w] = eps / sigma_fn(betas.sigma_idio, w)
        tot = abs(f_m) + abs(f_s) + abs(eps)
        eps_pct[w] = (100 * eps, abs(eps) / tot if tot > 0 else 1.0)
    if not zs:
        return 0.0, zs, eps_pct
    best = max(zs.values(), key=abs)
    return best, zs, eps_pct
