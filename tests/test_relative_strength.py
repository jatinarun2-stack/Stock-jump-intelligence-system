import math

import numpy as np
import pandas as pd

from app.analysis.relative_strength import decompose, estimate_betas, Betas


def test_beta_recovery():
    rng = np.random.default_rng(3)
    idx = pd.bdate_range("2026-01-01", periods=250)
    m = pd.Series(rng.normal(0, 0.01, 250), idx)
    sx = pd.Series(rng.normal(0, 0.008, 250), idx)
    sector = m + sx
    stock = 1.2 * m + 0.8 * sx + rng.normal(0, 0.01, 250)
    b = estimate_betas(pd.Series(stock, idx), m, sector, 0.02, shrink=False)
    assert abs(b.beta_market - 1.2) < 0.15
    assert abs(b.beta_sector - 0.8) < 0.2
    assert abs(b.sigma_idio - 0.01) < 0.002


def test_short_history_falls_back():
    b = estimate_betas(pd.Series([0.01] * 5), pd.Series([0.01] * 5), None, 0.02)
    assert b.beta_market == 1.0 and b.n == 0


def test_decomposition_adds_up():
    b = Betas(1.1, 0.9, 0.015, 60)
    d = decompose(math.log(1.092), math.log(1.006), math.log(1.014), b, 0.5)
    total = d.market_component_pct + d.sector_component_pct + d.company_component_pct
    assert math.isclose(total, 100 * math.log(1.092), rel_tol=1e-9)
    assert d.share_company > 0.75                       # +9.2 % vs sector +1.4 %: company-specific
    assert math.isclose(d.share_company + d.share_sector + d.share_market, 1.0)
    assert math.isclose(d.excess_vs_sector_pct, 7.8, abs_tol=1e-9)


def test_market_move_attributed_to_market():
    b = Betas(1.0, 0.0, 0.015, 60)
    d = decompose(math.log(0.97), math.log(0.97), None, b, 0.5)
    assert d.share_market > 0.99 and abs(d.company_component_pct) < 1e-9
    assert d.sector_source == "unavailable"


def test_window_idio_z_isolates_company_move():
    from app.analysis.relative_strength import window_idio_z
    b = Betas(1.0, 1.0, 0.015, 60)
    sig = lambda sd, w: sd * math.sqrt(w / 375)  # noqa: E731
    # stock −4 % in 15 min while market/sector flat → strongly negative company z
    z, zs, eps = window_idio_z({5: -0.03, 15: -0.04, 30: -0.04}, {5: 0.0, 15: 0.0, 30: 0.0},
                          {5: 0.0, 15: 0.0, 30: 0.0}, b, sig)
    assert z < -10 and set(zs) == {5, 15, 30} and abs(eps[15][0] + 4.0) < 1e-9 and eps[15][1] == 1.0
    # same stock move but the whole sector fell with it → company z ≈ 0
    z2, _, _ = window_idio_z({5: -0.03, 15: -0.04, 30: -0.04}, {5: 0.0, 15: 0.0, 30: 0.0},
                          {5: -0.03, 15: -0.04, 30: -0.04}, b, sig)
    assert abs(z2) < 1e-9


def test_shrinkage_pulls_noisy_beta_towards_one():
    rng = np.random.default_rng(5)
    idx = pd.bdate_range("2026-01-01", periods=60)
    m = pd.Series(rng.normal(0, 0.009, 60), idx)
    sx = pd.Series(rng.normal(0, 0.007, 60), idx)
    stock = pd.Series(1.0 * m + 1.0 * sx + rng.normal(0, 0.02, 60), idx)   # noisy stock, true betas 1
    raw = estimate_betas(stock, m, m + sx, 0.02, shrink=False)
    shr = estimate_betas(stock, m, m + sx, 0.02, shrink=True)
    assert abs(shr.beta_sector - 1) <= abs(raw.beta_sector - 1) + 1e-12
    assert abs(shr.beta_market - 1) <= abs(raw.beta_market - 1) + 1e-12
