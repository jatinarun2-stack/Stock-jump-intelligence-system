"""News data model and provider interface (Phase 2).

Only METADATA is stored: headline, short snippet, URL, timestamps and
source. Full article text is never stored (copyright).
"""
from __future__ import annotations

import hashlib
import html
import re
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import pandas as pd

TRACKING_PARAMS = re.compile(r"^(utm_|fbclid|gclid|ref$|ref_|cmpid|from$|src$|ito$|_ga)", re.I)


class NewsError(Exception):
    """Recoverable news-provider failure."""


@dataclass
class NewsItem:
    headline: str
    url: str
    source: str                         # publisher name as shown, e.g. "Economic Times"
    domain: str                         # publisher domain, e.g. "economictimes.indiatimes.com"
    published_ts: Optional[pd.Timestamp]   # when the publisher says it was published (UTC-aware)
    provider: str                       # rss | google_news | gdelt
    ts_kind: str = "published"          # published | first_seen (GDELT crawl time)
    snippet: str = ""
    fetched_ts: pd.Timestamp = field(default_factory=lambda: pd.Timestamp.now(tz="UTC"))
    source_tier: int = 3
    tickers: List[str] = field(default_factory=list)
    event_id: Optional[str] = None
    query: Optional[str] = None

    @property
    def url_norm(self) -> str:
        return normalize_url(self.url)

    @property
    def key(self) -> str:
        return hashlib.sha1(self.url_norm.encode()).hexdigest()[:16]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["url_norm"] = self.url_norm
        for k in ("published_ts", "fetched_ts"):
            d[k] = d[k].isoformat() if d[k] is not None else None
        return d


def normalize_url(url: str) -> str:
    """Canonical form for de-duplication: lower-case host, no www/m./amp, no tracking params,
    no fragment, no trailing slash."""
    try:
        p = urlsplit(url.strip())
    except ValueError:
        return url.strip().lower()
    host = p.netloc.lower()
    for pre in ("www.", "m.", "amp."):
        if host.startswith(pre):
            host = host[len(pre):]
    path = re.sub(r"/amp(/|$)", "/", p.path)
    path = re.sub(r"\.amp(\.html?)?$", r"\1", path).rstrip("/") or "/"
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=False) if not TRACKING_PARAMS.match(k)]
    return urlunsplit(("https", host, path, urlencode(sorted(q)), ""))


def domain_of(url: str) -> str:
    try:
        host = urlsplit(url).netloc.lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def tier_for(domain: str, tiers: Dict[str, int], default: int = 3) -> int:
    """Longest-suffix match of the domain against the configured tier map."""
    domain = (domain or "").lower()
    best, best_len = default, -1
    for d, t in tiers.items():
        d = d.lower()
        if (domain == d or domain.endswith("." + d)) and len(d) > best_len:
            best, best_len = t, len(d)
    return best


_TAG = re.compile(r"<[^>]+>")


def clean_text(s: Optional[str], limit: int = 300) -> str:
    """Strip HTML, unescape entities, collapse whitespace, truncate (metadata-only storage)."""
    if not s:
        return ""
    s = html.unescape(_TAG.sub(" ", s))
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


class NewsProvider(ABC):
    name = "base"

    def latest(self) -> List[NewsItem]:
        """Newest items from continuous feeds (cheap; polled). Search-only providers return []."""
        return []

    @abstractmethod
    def search(self, query: str, start: pd.Timestamp, end: pd.Timestamp, max_items: int = 50) -> List[NewsItem]:
        """Items matching `query` published in [start, end]. Feed-only providers may return []."""
