"""Exchange-filings intelligence (Phase 3).

* `poll()`          - fetch the NSE filing RSS feeds, map each filing to a universe ticker, store
* `refresh_deals()` - fetch NSE's daily bulk/block-deal files, store
* `filings_context()` - for an alert: filings in [onset − lookback, onset + after] and recent
  bulk/block deals, each placed on the timeline relative to the move onset

Filings are PRIMARY sources (tier 1). Phase 3 still does not decide which item
caused the move. Phase 4 scores timing, primary source, relevance and magnitude.
"""
from __future__ import annotations

import logging
from typing import Dict, List, Optional

import pandas as pd

from app.config import AppConfig
from app.data.filings.nse import Deal, Filing, NSEDealsProvider, NSEFilingsProvider, SymbolResolver
from app.data.news.http import PoliteClient
from app.intelligence.news_search import _fmt_rel

log = logging.getLogger(__name__)

PHASE3_NOTE = ("Exchange filings are primary sources. They are listed by time relative to the move; "
               "Phase 3 does not decide which one (if any) caused it - that is the catalyst engine (Phase 4).")


class FilingsService:
    def __init__(self, cfg: AppConfig, universe: pd.DataFrame, repo=None,
                 provider: Optional[NSEFilingsProvider] = None, deals_provider: Optional[NSEDealsProvider] = None,
                 client: Optional[PoliteClient] = None):
        f = cfg.filings
        self.cfg, self.fcfg, self.repo, self.tz = cfg, f, repo, cfg.session.timezone
        if provider is None or deals_provider is None:
            client = client or PoliteClient(cfg.news.user_agent, cfg.news.timeout_seconds, cfg.news.respect_robots_txt)
        self.provider = provider or NSEFilingsProvider(client, [x.model_dump() for x in f.feeds], f.rate_per_minute)
        self.deals_provider = deals_provider or NSEDealsProvider(client, f.bulk_deals_url, f.block_deals_url)
        self.resolver = SymbolResolver(universe)
        self._filings: Dict[str, Filing] = {}      # used when no repository is attached
        self._deals: Dict[tuple, Deal] = {}
        self.last_unresolved = 0

    # ------------------------------------------------------------------ ingestion
    def poll(self) -> int:
        items = self.provider.latest()
        resolved, unresolved = [], 0
        for it in items:
            it.ticker = self.resolver.resolve(it)
            if it.ticker:
                resolved.append(it)
            else:
                unresolved += 1            # company not in the universe
        self.last_unresolved = unresolved
        if self.repo is not None:
            return self.repo.insert_filings(resolved)
        new = 0
        for it in resolved:
            if it.key not in self._filings:
                self._filings[it.key] = it
                new += 1
        return new

    def refresh_deals(self) -> int:
        deals = [d for d in self.deals_provider.latest() if d.ticker in self.resolver.tickers]
        if self.repo is not None:
            return self.repo.upsert_deals(deals)
        new = 0
        for d in deals:
            k = (d.kind, d.trade_date, d.ticker, d.client, d.side, d.quantity, d.price)
            if k not in self._deals:
                self._deals[k] = d
                new += 1
        return new

    # ------------------------------------------------------------------ queries
    def _filings_for(self, ticker, start, end) -> List[Filing]:
        if self.repo is not None:
            return self.repo.filings_for(ticker, start, end)
        return [f for f in self._filings.values() if f.ticker == ticker and f.published_ts is not None
                and start <= f.published_ts <= end]

    def _deals_for(self, ticker, d0: str, d1: str) -> List[Deal]:
        if self.repo is not None:
            return self.repo.deals_for(ticker, d0, d1)
        return [d for d in self._deals.values() if d.ticker == ticker and d0 <= d.trade_date <= d1]

    def filings_context(self, ticker: str, onset: pd.Timestamp, as_of: pd.Timestamp) -> dict:
        f = self.fcfg
        onset_u = onset.tz_convert("UTC")
        start = onset_u - pd.Timedelta(hours=f.lookback_hours)
        end = min(as_of.tz_convert("UTC"), onset_u + pd.Timedelta(minutes=f.after_onset_minutes))
        rows = []
        for x in sorted(self._filings_for(ticker, start, end), key=lambda x: x.published_ts):
            rel = (x.published_ts - onset_u).total_seconds() / 60
            rows.append({"exchange": x.exchange, "category": x.category, "subject": x.subject,
                         "description": x.description, "published": x.published_ts.tz_convert(self.tz).isoformat(),
                         "minutes_from_onset": round(rel, 1), "timing": "before_onset" if rel < 0 else "after_onset",
                         "timing_text": _fmt_rel(rel), "url": x.url, "source_tier": 1})
        rows.sort(key=lambda r: (r["timing"] != "before_onset", abs(r["minutes_from_onset"])))
        day = onset.tz_convert(self.tz).date()
        d0 = (day - pd.Timedelta(days=f.deals_lookback_days)).isoformat()
        deals = sorted(self._deals_for(ticker, d0, day.isoformat()), key=lambda d: (d.trade_date, -d.value_cr), reverse=True)
        deal_rows = [d.to_dict() for d in deals[:10]]
        status = "FOUND" if (rows or deal_rows) else "NONE_FOUND"
        return {"status": status, "window": {"from": start.tz_convert(self.tz).isoformat(),
                                             "to": end.tz_convert(self.tz).isoformat()},
                "filings": rows[:10], "deals": deal_rows, "note": PHASE3_NOTE}
