"""News intelligence service (Phase 2).

* `poll_feeds()`   - cheap and continuous: publisher RSS → match tickers → store
* `news_context()` - on an alert: stored items plus on-demand search (Google News RSS,
                     GDELT) for the window [onset − lookback, onset + after], matched to the
                     ticker, de-duplicated into EVENTs and placed on a timeline relative to the
                     move onset.

Phase 2 only FINDS and ORGANISES news. It does not decide which item (if any)
caused the move. That is Phase 4 (catalyst classification and confidence).
"""
from __future__ import annotations

import logging
from typing import Dict, List, Optional

import pandas as pd

from app.config import AppConfig
from app.data.news.base import NewsError, NewsItem, NewsProvider
from app.data.news.gdelt import GDELTProvider
from app.data.news.http import PoliteClient
from app.data.news.rss import GoogleNewsProvider, PublisherRSSProvider
from app.intelligence.dedup import Deduplicator
from app.intelligence.entity_match import EntityMatcher

log = logging.getLogger(__name__)

PHASE2_NOTE = ("Related news only - listed by time relative to the move. Phase 2 does not decide "
               "which item (if any) caused the move; that is the catalyst engine (Phase 4).")


def _fmt_rel(minutes: float) -> str:
    m = abs(minutes)
    span = f"{m:.0f} min" if m < 120 else f"{m / 60:.1f} h"
    return f"{span} BEFORE the move began" if minutes < 0 else f"{span} after the move began"


class NewsService:
    def __init__(self, cfg: AppConfig, universe: pd.DataFrame, repo=None,
                 feed_provider: Optional[NewsProvider] = None,
                 search_providers: Optional[List[NewsProvider]] = None,
                 client: Optional[PoliteClient] = None):
        n = cfg.news
        self.cfg, self.ncfg, self.repo = cfg, n, repo
        self.tz = cfg.session.timezone
        self.matcher = EntityMatcher(universe, cfg.resolve_path(n.aliases_file))
        self.dedup = Deduplicator(n.dedup_similarity, n.dedup_window_hours, n.use_embeddings)
        own_client = client is None
        if feed_provider is None or search_providers is None:
            client = client or PoliteClient(n.user_agent, n.timeout_seconds, n.respect_robots_txt)
        self.feed_provider = feed_provider if feed_provider is not None else PublisherRSSProvider(
            client, [f.model_dump() for f in n.feeds], n.source_tiers)
        if search_providers is None:
            search_providers = []
            if n.google_news_enabled:
                search_providers.append(GoogleNewsProvider(client, n.source_tiers, n.google_news_rate_per_minute))
            if n.gdelt_enabled:
                # own client WITHOUT retries: a slow/throttled GDELT must never hold up the minute scan
                # (08-Oct-2026: 429 back-offs made scans with a new alert take 100-140 s)
                g_client = PoliteClient(n.user_agent, min(n.timeout_seconds, 8.0), n.respect_robots_txt,
                                        max_retries=0) if own_client else client
                search_providers.append(GDELTProvider(g_client, n.source_tiers, n.gdelt_rate_per_minute))
        self.search_providers = search_providers
        self._skip_until: Dict[str, pd.Timestamp] = {}  # source -> retry after (cool-down after errors)
        self._cache: Dict[str, NewsItem] = {}            # used when no repository is attached
        self.last_status: Dict[str, str] = {}

    # ------------------------------------------------------------------ storage
    def _tag(self, items: List[NewsItem]) -> List[NewsItem]:
        out = []
        for it in items:
            t = self.matcher.match_item(it.headline, it.snippet)
            if t:
                it.tickers = sorted(set(it.tickers) | set(t))
                out.append(it)
        return out

    def _store(self, items: List[NewsItem]) -> int:
        if not items:
            return 0
        if self.repo is not None:
            return self.repo.upsert_news(items)
        new = 0
        for it in items:
            k = it.url_norm
            if k in self._cache:
                self._cache[k].tickers = sorted(set(self._cache[k].tickers) | set(it.tickers))
            else:
                self._cache[k] = it
                new += 1
        return new

    def _stored_for(self, ticker: str, start, end) -> List[NewsItem]:
        if self.repo is not None:
            return self.repo.news_for(ticker, start, end)
        return [i for i in self._cache.values() if ticker in i.tickers and i.published_ts is not None
                and start <= i.published_ts <= end]

    # ------------------------------------------------------------------ continuous
    def poll_feeds(self) -> int:
        """Fetch publisher feeds, keep items that mention a universe company, store. Returns #new."""
        try:
            items = self.feed_provider.latest()
        except NewsError as exc:
            log.info("feed polling failed: %s", exc)
            return 0
        self.last_status.update(getattr(self.feed_provider, "status", {}))
        return self._store(self._tag(items))

    # ------------------------------------------------------------------ on demand
    def search_ticker(self, ticker: str, start: pd.Timestamp, end: pd.Timestamp) -> List[NewsItem]:
        found: List[NewsItem] = []
        terms = self.matcher.query_terms(ticker)
        now = pd.Timestamp.now(tz="UTC")
        for p in self.search_providers:
            until = self._skip_until.get(p.name)
            if until is not None and now < until:
                self.last_status[p.name] = f"skipped (recent error; retry after {until.tz_convert(self.tz):%H:%M})"
                continue
            got_any, err = 0, None
            for term in (terms[:1] if p.name == "gdelt" else terms[:2]):   # GDELT: one query (rate limits)
                q = f'"{term}"'
                try:
                    res = p.search(q, start, end, self.ncfg.max_articles_per_alert * 3)
                except NewsError as exc:
                    err = str(exc)
                    self._skip_until[p.name] = now + pd.Timedelta(minutes=self.ncfg.search_cooldown_minutes)
                    break
                for it in self._tag(res):
                    if ticker in it.tickers:
                        found.append(it)
                        got_any += 1
            self.last_status[p.name] = f"error: {err}" if err else f"ok ({got_any} matched)"
        return found

    def news_context(self, ticker: str, onset: pd.Timestamp, as_of: pd.Timestamp, search: bool = True) -> dict:
        n = self.ncfg
        onset_u, as_of_u = onset.tz_convert("UTC"), as_of.tz_convert("UTC")
        start = onset_u - pd.Timedelta(hours=n.lookback_hours)
        end = min(as_of_u, onset_u + pd.Timedelta(minutes=n.after_onset_minutes))
        self.last_status = {}
        items = list(self._stored_for(ticker, start, end))
        if search and self.search_providers:
            fresh = self.search_ticker(ticker, start, end)
            self._store(fresh)
            items += fresh
        items = [i for i in items if i.published_ts is not None and start <= i.published_ts <= end]
        clusters = self.dedup.cluster(items, ticker)

        events = []
        for c in clusters:
            first = min(c, key=lambda i: i.published_ts)
            best = min(c, key=lambda i: (i.source_tier, i.published_ts))
            rel = (first.published_ts - onset_u).total_seconds() / 60
            sources = sorted({i.source for i in c})
            events.append({
                "event_id": first.event_id,
                "headline": best.headline,
                "first_published": first.published_ts.tz_convert(self.tz).isoformat(),
                "minutes_from_onset": round(rel, 1),
                "timing": "before_onset" if rel < 0 else "after_onset",
                "timing_text": _fmt_rel(rel),
                "timestamp_quality": "approximate (GDELT first-seen time)" if all(i.ts_kind == "first_seen" for i in c)
                                     else "publisher timestamp",
                "n_sources": len(sources), "sources": sources,
                "best_tier": best.source_tier,
                "urls": [i.url for i in sorted(c, key=lambda i: (i.source_tier, i.published_ts))][:5],
            })
            if self.repo is not None:
                self.repo.upsert_event(first.event_id, ticker, first.published_ts, best.headline,
                                       len(sources), any(i.source_tier == 1 for i in c))
                self.repo.upsert_news(c)
        # before-onset events closest to the onset first, then coverage after the onset
        events.sort(key=lambda e: (e["timing"] != "before_onset", abs(e["minutes_from_onset"])))
        events = events[: n.max_articles_per_alert]
        return {
            "status": "FOUND" if events else "NONE_FOUND",
            "window": {"from": start.tz_convert(self.tz).isoformat(), "to": end.tz_convert(self.tz).isoformat()},
            "providers": dict(self.last_status),
            "n_articles": len(items), "n_events": len(clusters),
            "events": events,
            "note": PHASE2_NOTE,
        }
