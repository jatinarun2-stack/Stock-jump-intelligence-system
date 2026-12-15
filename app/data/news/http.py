"""Polite HTTP client for news sources.

* identifies itself with a User-Agent
* per-host token-bucket rate limits
* honours robots.txt (cached per host; if robots.txt cannot be read the
  URL is allowed, the standard robots convention)
* retries 429/5xx with exponential back-off, and never hammers
"""
from __future__ import annotations

import logging
import time
import urllib.robotparser
from typing import Dict, Optional
from urllib.parse import urlsplit

import httpx

from app.data.market.ratelimit import TokenBucket
from app.data.news.base import NewsError

log = logging.getLogger(__name__)


class RobotsDisallowed(NewsError):
    pass


class PoliteClient:
    def __init__(self, user_agent: str, timeout: float = 12.0, respect_robots: bool = True,
                 default_rate_per_minute: float = 30, transport: Optional[httpx.BaseTransport] = None,
                 max_retries: int = 2):
        self.ua = user_agent
        self.respect_robots = respect_robots
        self.default_rate = default_rate_per_minute
        self.max_retries = max_retries
        self._buckets: Dict[str, TokenBucket] = {}
        self._robots: Dict[str, Optional[urllib.robotparser.RobotFileParser]] = {}
        self.client = httpx.Client(timeout=timeout, follow_redirects=True, transport=transport,
                                   headers={"User-Agent": user_agent,
                                            "Accept": "application/rss+xml, application/xml, application/json, text/xml, */*"})

    def set_rate(self, host: str, per_minute: float) -> None:
        self._buckets[host] = TokenBucket(per_minute, burst=max(1, int(per_minute // 10) or 1))

    def _bucket(self, host: str) -> TokenBucket:
        if host not in self._buckets:
            self.set_rate(host, self.default_rate)
        return self._buckets[host]

    def allowed(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        p = urlsplit(url)
        base = f"{p.scheme}://{p.netloc}"
        if base not in self._robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                r = self.client.get(base + "/robots.txt")
                if r.status_code >= 400:          # no robots.txt → everything allowed
                    rp = None
                else:
                    rp.parse(r.text.splitlines())
            except httpx.HTTPError:
                rp = None
            self._robots[base] = rp
        rp = self._robots[base]
        return True if rp is None else rp.can_fetch(self.ua, url)

    def get(self, url: str, params: Optional[dict] = None) -> httpx.Response:
        full = str(httpx.URL(url, params=params)) if params else url
        if not self.allowed(full):
            raise RobotsDisallowed(f"robots.txt disallows {full}")
        host = urlsplit(full).netloc
        last_exc: Optional[Exception] = None
        wait = 0.0
        for attempt in range(self.max_retries + 1):
            self._bucket(host).acquire()
            try:
                r = self.client.get(url, params=params)
            except httpx.HTTPError as exc:
                last_exc = exc
                wait = min(30, 5 * (2 ** attempt))
            else:
                if r.status_code == 200:
                    return r
                if r.status_code in (429, 500, 502, 503, 504):
                    last_exc = NewsError(f"HTTP {r.status_code} from {host}")
                    wait = self._retry_after(r, attempt)
                else:
                    raise NewsError(f"HTTP {r.status_code} from {host}")
            if attempt < self.max_retries:
                log.info("%s: retrying in %.0f s (%s)", host, wait, last_exc)
                time.sleep(wait)
        raise NewsError(f"{host}: {last_exc!r}")

    @staticmethod
    def _retry_after(r: httpx.Response, attempt: int) -> float:
        """Server's Retry-After if given, else a long back-off for rate limits (20 s, 40 s, ...)."""
        ra = r.headers.get("Retry-After")
        if ra and ra.strip().isdigit():
            return min(120.0, float(ra))
        return min(90.0, (20.0 if r.status_code == 429 else 5.0) * (2 ** attempt))

    def close(self) -> None:
        self.client.close()
