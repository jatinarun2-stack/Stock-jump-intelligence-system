"""Group articles that describe the same event into one EVENT_ID.

Signals: normalised URL (exact duplicates), headline similarity (token-set
ratio via rapidfuzz, falling back to difflib), optional sentence embeddings
(when sentence-transformers is installed and enabled), the same ticker, and
publication times within a window.
"""
from __future__ import annotations

import difflib
import hashlib
import logging
import re
from typing import Callable, Dict, List, Optional

import pandas as pd

from app.data.news.base import NewsItem

log = logging.getLogger(__name__)

try:
    from rapidfuzz import fuzz as _fuzz  # type: ignore
except ImportError:  # pragma: no cover
    _fuzz = None

STOP = set("""a an the and or of to in on for with at by from as is are was were be been its it this that
over after amid says said report reports shares share stock stocks price rises rise jumps jump falls fall gains gain
up down today live updates update news ltd limited""".split())


def norm_headline(h: str) -> str:
    h = re.sub(r"[^a-z0-9%₹ ]+", " ", (h or "").lower())
    return " ".join(w for w in h.split() if w not in STOP)


def headline_similarity(a: str, b: str) -> float:
    a, b = norm_headline(a), norm_headline(b)
    if not a or not b:
        return 0.0
    if _fuzz is not None:
        return _fuzz.token_set_ratio(a, b) / 100.0
    sa, sb = " ".join(sorted(set(a.split()))), " ".join(sorted(set(b.split())))
    return difflib.SequenceMatcher(None, sa, sb).ratio()


def _embedder(mode: str) -> Optional[Callable[[List[str]], "list"]]:
    if mode == "no":
        return None
    try:
        from sentence_transformers import SentenceTransformer  # type: ignore
    except ImportError:
        if mode == "yes":
            log.warning("use_embeddings=yes but sentence-transformers is not installed; using headline similarity")
        return None
    model = SentenceTransformer("all-MiniLM-L6-v2")
    return lambda texts: model.encode(texts, normalize_embeddings=True)


class Deduplicator:
    def __init__(self, threshold: float = 0.62, window_hours: float = 18, embeddings: str = "auto",
                 embed_threshold: float = 0.80):
        self.threshold, self.window = threshold, pd.Timedelta(hours=window_hours)
        self.embed_threshold = embed_threshold
        self._mode = embeddings
        self._embed = None
        self._embed_loaded = False

    def _get_embed(self):
        if not self._embed_loaded:
            self._embed_loaded = True
            try:
                self._embed = _embedder(self._mode)
            except Exception as exc:  # model download problems etc.
                log.warning("embeddings unavailable (%s); using headline similarity", exc)
                self._embed = None
        return self._embed

    @staticmethod
    def make_event_id(ticker: str, ts: Optional[pd.Timestamp], headline: str) -> str:
        day = ts.tz_convert("Asia/Kolkata").strftime("%Y%m%d") if ts is not None else "nodate"
        h = hashlib.sha1(norm_headline(headline).encode()).hexdigest()[:6]
        return f"{ticker}-{day}-{h}"

    def cluster(self, items: List[NewsItem], ticker: str) -> List[List[NewsItem]]:
        """Greedy clustering, oldest first. Returns clusters (each sorted by time); sets item.event_id."""
        # 1) exact URL duplicates
        uniq: Dict[str, NewsItem] = {}
        for it in items:
            k = it.url_norm
            if k not in uniq or (it.published_ts is not None and (uniq[k].published_ts is None
                                                                  or it.published_ts < uniq[k].published_ts)):
                uniq[k] = it
        rows = sorted(uniq.values(), key=lambda i: (i.published_ts is None, i.published_ts or pd.Timestamp.max.tz_localize("UTC")))
        embed = self._get_embed()
        vecs = embed([r.headline for r in rows]) if (embed and rows) else None

        clusters: List[List[int]] = []
        for i, it in enumerate(rows):
            placed = False
            for c in clusters:
                rep = rows[c[0]]
                if it.published_ts is not None and rep.published_ts is not None \
                        and abs(it.published_ts - rep.published_ts) > self.window:
                    continue
                sim = max(headline_similarity(it.headline, rows[j].headline) for j in c)
                if vecs is not None:
                    sim_e = max(float((vecs[i] * vecs[j]).sum()) for j in c)
                    same = sim >= self.threshold or sim_e >= self.embed_threshold
                else:
                    same = sim >= self.threshold
                if same:
                    c.append(i)
                    placed = True
                    break
            if not placed:
                clusters.append([i])

        out = []
        for c in clusters:
            members = [rows[i] for i in c]
            first = members[0]
            eid = self.make_event_id(ticker, first.published_ts, first.headline)
            for m in members:
                m.event_id = eid
            out.append(members)
        return out
