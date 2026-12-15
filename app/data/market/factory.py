"""Build the configured provider fallback chain."""
from __future__ import annotations

import logging
from typing import Optional

from app.config import AppConfig
from app.data.market.base import MarketDataProvider, ProviderError
from app.data.market.csv_provider import CSVProvider
from app.data.market.fallback import FallbackMarketDataProvider

log = logging.getLogger(__name__)


def build_market_provider(cfg: AppConfig, repo=None, extra: Optional[dict] = None,
                          tickers: Optional[list] = None, live: bool = False,
                          printer=print) -> MarketDataProvider:
    """`extra` maps provider names to ready instances (e.g. {"synthetic": SyntheticProvider(...)}).
    `tickers`/`live` are only used by Kite (instrument mapping, live WebSocket)."""
    extra = extra or {}
    chain = []
    for name in cfg.market_data.providers:
        if name in extra:
            chain.append(extra[name])
        elif name == "kite":
            from app.data.market.kite import build_kite
            history = None
            try:                      # bulk history comes from Yahoo (batched); Kite gives live data + closes
                from app.data.market.yahoo import YahooProvider
                history = YahooProvider(exchange=cfg.markets[0], tz=cfg.session.timezone,
                                        rate_limit_per_minute=cfg.market_data.yahoo.rate_limit_per_minute,
                                        batch_size=cfg.market_data.yahoo.batch_size,
                                        threads=cfg.market_data.yahoo.threads)
            except ProviderError:
                pass
            setup = build_kite(cfg, list(tickers or []), start_stream=live, history=history)
            printer(f"   {setup.message}")
            if setup.provider is not None:
                chain.append(setup.provider)
        elif name == "yahoo":
            try:
                from app.data.market.yahoo import YahooProvider
                chain.append(YahooProvider(exchange=cfg.markets[0], tz=cfg.session.timezone,
                                           rate_limit_per_minute=cfg.market_data.yahoo.rate_limit_per_minute,
                                           batch_size=cfg.market_data.yahoo.batch_size,
                                           threads=cfg.market_data.yahoo.threads))
            except ProviderError as exc:
                log.warning("yahoo provider unavailable: %s", exc)
        elif name == "csv":
            chain.append(CSVProvider(cfg.resolve_path(cfg.market_data.csv_directory), cfg.session.timezone))
        else:
            log.warning("unknown provider '%s' in config (ignored)", name)
    if not chain:
        raise RuntimeError("no market-data providers could be constructed")
    cb = cfg.market_data.circuit_breaker
    return FallbackMarketDataProvider(chain, cb.failure_threshold, cb.cooldown_seconds,
                                      health_callback=repo.log_provider_health if repo else None)
