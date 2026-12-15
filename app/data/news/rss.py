"""RSS-based news providers: publisher feeds (continuous) and Google News search (on demand)."""
from __future__ import annotations

import calendar
import logging
import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from typing import Dict, Iterable, List, Optional

import pandas as pd

from app.data.news.base import NewsError, NewsItem, NewsProvider, clean_text, domain_of, tier_for
from app.data.news.http import PoliteClient

log = logging.getLogger(__name__)

try:
    import feedparser  # type: ignore
except ImportError:  # pragma: no cover - fallback parser below
    feedparser = None


def _to_ts(value) -> Optional[pd.Timestamp]:
    if value is None:
        return None
    try:
        if hasattr(value, "tm_year"):                       # time.struct_time (UTC) from feedparser
            return pd.Timestamp(calendar.timegm(value), unit="s", tz="UTC")
        ts = pd.Timestamp(parsedate_to_datetime(value)) if isinstance(value, str) and "," in value[:6] \
            else pd.Timestamp(value)
        return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
    except (ValueError, TypeError, OverflowError):
        return None


def parse_feed(text: str) -> List[dict]:
    """Return a list of {title, link, published, summary, source_title, source_url}."""
    out: List[dict] = []
    if feedparser is not None:
        fp = feedparser.parse(text)
        for e in fp.entries:
            src = e.get("source") or {}
            out.append({"title": e.get("title", ""), "link": e.get("link", ""),
                        "published": _to_ts(e.get("published_parsed") or e.get("updated_parsed")
                                            or e.get("published")),
                        "summary": e.get("summary", ""),
                        "source_title": src.get("title") if isinstance(src, dict) else None,
                        "source_url": src.get("href") if isinstance(src, dict) else None})
        return out
    try:  # minimal RSS 2.0 fallback
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise NewsError(f"unparseable feed: {exc}") from exc
    for it in root.iter("item"):
        src = it.find("source")
        out.append({"title": it.findtext("title", ""), "link": it.findtext("link", ""),
                    "published": _to_ts(it.findtext("pubDate")), "summary": it.findtext("description", ""),
                    "source_title": src.text if src is not None else None,
                    "source_url": src.get("url") if src is not None else None})
    return out


class PublisherRSSProvider(NewsProvider):
    """Polls a list of publisher RSS feeds. `latest()` only - publishers' feeds are not searchable."""
    name = "rss"

    def __init__(self, client: PoliteClient, feeds: Iterable[dict], tiers: Dict[str, int]):
        self.client, self.tiers = client, tiers
        self.feeds = [f for f in feeds if f.get("enabled", True)]
        self.status: Dict[str, str] = {}

    def fetch_feed(self, feed: dict) -> List[NewsItem]:
        r = self.client.get(feed["url"])
        items = []
        for e in parse_feed(r.text):
            if not e["title"] or not e["link"]:
                continue
            dom = domain_of(e["link"]) or domain_of(feed["url"])
            items.append(NewsItem(headline=clean_text(e["title"], 400), url=e["link"], source=feed["name"],
                                  domain=dom, published_ts=e["published"], provider=self.name,
                                  snippet=clean_text(e["summary"]),
                                  source_tier=min(feed.get("tier", 3), tier_for(dom, self.tiers))))
        return items

    def latest(self) -> List[NewsItem]:
        out: List[NewsItem] = []
        for f in self.feeds:
            try:
                got = self.fetch_feed(f)
                self.status[f["name"]] = f"ok ({len(got)} items)"
                out.extend(got)
            except NewsError as exc:
                self.status[f["name"]] = f"failed: {exc}"
                log.info("feed %s failed: %s", f["name"], exc)
        return out

    def search(self, query, start, end, max_items=50):
        return []


class GoogleNewsProvider(NewsProvider):
    """Google News RSS search, used only on demand when an alert fires.
    It has no official API terms. Requests are rate-limited, and the PoliteClient skips
    them if robots.txt disallows the URL."""
    name = "google_news"
    BASE = "https://news.google.com/rss/search"

    def __init__(self, client: PoliteClient, tiers: Dict[str, int], rate_per_minute: float = 20):
        self.client, self.tiers = client, tiers
        client.set_rate("news.google.com", rate_per_minute)

    def search(self, query: str, start: pd.Timestamp, end: pd.Timestamp, max_items: int = 50) -> List[NewsItem]:
        q = f'{query} after:{(start - pd.Timedelta(days=1)).date()} before:{(end + pd.Timedelta(days=1)).date()}'
        r = self.client.get(self.BASE, params={"q": q, "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})
        items = []
        for e in parse_feed(r.text)[: max_items * 2]:
            src_name = e.get("source_title") or ""
            title = e["title"]
            if src_name and title.endswith(" - " + src_name):        # Google appends " - Publisher"
                title = title[: -len(src_name) - 3]
            dom = domain_of(e.get("source_url") or "") or domain_of(e["link"])
            ts = e["published"]
            if ts is not None and not (start <= ts <= end):
                continue
            items.append(NewsItem(headline=clean_text(title, 400), url=e["link"], source=src_name or dom,
                                  domain=dom, published_ts=ts, provider=self.name,
                                  snippet="", source_tier=tier_for(dom, self.tiers), query=query))
        return items[:max_items]


