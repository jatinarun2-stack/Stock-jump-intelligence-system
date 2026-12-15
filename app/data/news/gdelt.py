"""GDELT DOC 2.0 API: free global news search, no key needed.

Note that `seendate` is when GDELT FIRST SAW the article, not the
publisher's own timestamp. It is usually minutes to an hour after
publication, so items are tagged ts_kind="first_seen". Phase 4 must treat
the timing as approximate.
GDELT asks for at most about one request every 5 seconds.
"""
from __future__ import annotations

import json
import logging
from typing import Dict, List

import pandas as pd

from app.data.news.base import NewsError, NewsItem, NewsProvider, clean_text, tier_for
from app.data.news.http import PoliteClient

log = logging.getLogger(__name__)


def parse_gdelt(text: str) -> List[dict]:
    text = (text or "").strip()
    if not text:
        return []
    if not text.startswith("{"):
        # GDELT returns plain-text errors, e.g. "Please limit requests to one every 5 seconds..."
        raise NewsError(f"GDELT: {text[:160]}")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise NewsError(f"GDELT: bad JSON ({exc})") from exc
    return data.get("articles", []) or []


class GDELTProvider(NewsProvider):
    name = "gdelt"
    BASE = "https://api.gdeltproject.org/api/v2/doc/doc"

    def __init__(self, client: PoliteClient, tiers: Dict[str, int], rate_per_minute: float = 10):
        self.client, self.tiers = client, tiers
        client.set_rate("api.gdeltproject.org", rate_per_minute)

    def search(self, query: str, start: pd.Timestamp, end: pd.Timestamp, max_items: int = 50) -> List[NewsItem]:
        fmt = "%Y%m%d%H%M%S"
        params = {"query": f"{query} sourcelang:english", "mode": "artlist", "format": "json",
                  "maxrecords": str(min(250, max_items * 2)), "sort": "datedesc",
                  "startdatetime": start.tz_convert("UTC").strftime(fmt),
                  "enddatetime": end.tz_convert("UTC").strftime(fmt)}
        r = self.client.get(self.BASE, params=params)
        out = []
        for a in parse_gdelt(r.text):
            try:
                ts = pd.Timestamp(pd.to_datetime(a.get("seendate"), format="%Y%m%dT%H%M%SZ"), tz="UTC")
            except (ValueError, TypeError):
                ts = None
            dom = (a.get("domain") or "").lower()
            out.append(NewsItem(headline=clean_text(a.get("title"), 400), url=a.get("url", ""), source=dom,
                                domain=dom, published_ts=ts, provider=self.name, ts_kind="first_seen",
                                source_tier=tier_for(dom, self.tiers), query=query))
        return [i for i in out if i.url and i.headline][:max_items]
