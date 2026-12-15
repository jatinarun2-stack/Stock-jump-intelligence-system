"""NSE primary-source data (Phase 3), using only officially PUBLISHED files.

* Corporate-filing RSS feeds listed at nseindia.com/static/rss-feed
  (announcements, financial results, board meetings, corporate actions,
  insider trading, SAST, buy-backs)
* Daily bulk-deal and block-deal CSV files (nsearchives.nseindia.com/content/equities/)

Nothing is scraped from NSE web pages. Formats were checked against the
live feeds on 07-Oct-2026:
  <title>Inox Green Energy Services Limited</title>
  <link>https://nsearchives.nseindia.com/corporate/IGESL_07102026074723_IGESL__PR_STXs_dsc.pdf</link>
  <description>... |SUBJECT: Press Release</description>
  <pubDate>07-Oct-2026 07:52:27</pubDate>          (IST, no timezone)
"""
from __future__ import annotations

import hashlib
import io
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from typing import Dict, Iterable, List, Optional

import pandas as pd

from app.data.news.base import NewsError, clean_text
from app.data.news.http import PoliteClient

log = logging.getLogger(__name__)
IST = "Asia/Kolkata"

_SYM_IN_LINK = re.compile(r"/([A-Z0-9&\-]{2,20})_\d{8,}")
_NORM = re.compile(r"[^a-z0-9& ]+")


def norm_company(name: str) -> str:
    """'Inox Green Energy Services Limited' / 'Inox Green Energy Services Ltd.' → 'inox green energy services'"""
    n = (name or "").lower().replace("&amp;", "&")
    n = re.sub(r"\s+-\s+ex-date.*$", "", n)                  # corporate-action titles
    n = _NORM.sub(" ", n)
    n = re.sub(r"\b(limited|ltd|the|co|company|corporation|corp)\b", " ", n)
    return re.sub(r"\s+", " ", n).strip()


def parse_nse_time(s: str) -> Optional[pd.Timestamp]:
    s = (s or "").strip()
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y"):
        try:
            return pd.Timestamp(pd.to_datetime(s, format=fmt)).tz_localize(IST).tz_convert("UTC")
        except (ValueError, TypeError):
            continue
    try:  # RFC-822 fallback
        ts = pd.Timestamp(pd.to_datetime(s, utc=True))
        return ts
    except (ValueError, TypeError):
        return None


@dataclass
class Filing:
    exchange: str
    company: str
    ticker: Optional[str]
    category: str
    subject: str
    description: str
    published_ts: Optional[pd.Timestamp]       # UTC
    url: str
    feed: str

    @property
    def key(self) -> str:
        raw = f"{self.category}|{self.url}|{self.company}|{self.published_ts}|{self.subject}"
        return hashlib.sha1(raw.encode()).hexdigest()[:20]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["published_ts"] = self.published_ts.isoformat() if self.published_ts is not None else None
        d["key"] = self.key
        return d


def _subject(category: str, desc: str) -> str:
    m = re.search(r"\|\s*SUBJECT:\s*(.+)$", desc)
    if m:
        return m.group(1).strip()
    m = re.search(r"PURPOSE:\s*([^|]+)", desc)
    if m:
        return m.group(1).strip().title()
    if category == "financial_results":
        rel = re.search(r"RELATING TO:\s*([^|]+)", desc)
        per = re.search(r"PERIOD ENDED:\s*([^|]+)", desc)
        return "Financial results" + (f" - {rel.group(1).strip()}" if rel else "") + (f" ({per.group(1).strip()})" if per else "")
    return {"insider_trading": "Insider trading disclosure", "substantial_acquisition": "Substantial acquisition (SAST Reg 29)",
            "board_meeting": "Board meeting", "buyback": "Buy-back update"}.get(category, category.replace("_", " ").title())


def parse_nse_feed(xml_text: str, category: str, feed_name: str) -> List[Filing]:
    try:
        root = ET.fromstring(xml_text.strip().encode("utf-8") if isinstance(xml_text, str) else xml_text)
    except ET.ParseError as exc:
        raise NewsError(f"{feed_name}: unparseable XML ({exc})") from exc
    out = []
    for it in root.iter("item"):
        company = re.sub(r"\s+", " ", (it.findtext("title") or "")).strip()
        link = (it.findtext("link") or "").strip()
        desc = clean_text(it.findtext("description") or "", 600)
        if not company:
            continue
        out.append(Filing(exchange="NSE", company=company, ticker=None, category=category,
                          subject=_subject(category, desc), description=desc,
                          published_ts=parse_nse_time(it.findtext("pubDate") or ""), url=link, feed=feed_name))
    return out


class SymbolResolver:
    """Map a filing to a universe ticker: symbol in the attachment file name first, then company name."""

    def __init__(self, universe: pd.DataFrame):
        self.tickers = set(universe["ticker"])
        self.by_name: Dict[str, str] = {}
        for r in universe.to_dict("records"):
            self.by_name[norm_company(str(r.get("name", "")))] = r["ticker"]

    def resolve(self, f: Filing) -> Optional[str]:
        m = _SYM_IN_LINK.search(f.url or "")
        if m and m.group(1) in self.tickers:
            return m.group(1)
        return self.by_name.get(norm_company(f.company))


class NSEFilingsProvider:
    name = "nse_filings"

    def __init__(self, client: PoliteClient, feeds: Iterable[dict], rate_per_minute: float = 20):
        self.client = client
        self.feeds = [f for f in feeds if f.get("enabled", True)]
        client.set_rate("nsearchives.nseindia.com", rate_per_minute)
        self.status: Dict[str, str] = {}

    def fetch_feed(self, feed: dict) -> List[Filing]:
        r = self.client.get(feed["url"])
        return parse_nse_feed(r.text, feed["category"], feed["name"])

    def latest(self) -> List[Filing]:
        out = []
        for f in self.feeds:
            try:
                got = self.fetch_feed(f)
                self.status[f["name"]] = f"ok ({len(got)} items)"
                out += got
            except NewsError as exc:
                self.status[f["name"]] = f"failed: {exc}"
        return out


# ---------------------------------------------------------------- bulk / block deals
@dataclass
class Deal:
    kind: str                 # bulk | block
    trade_date: str           # ISO date
    ticker: str
    security: str
    client: str
    side: str                 # BUY | SELL
    quantity: float
    price: float

    @property
    def value_cr(self) -> float:
        return self.quantity * self.price / 1e7

    def to_dict(self) -> dict:
        d = asdict(self)
        d["value_cr"] = round(self.value_cr, 2)
        return d


def parse_deals_csv(text: str, kind: str) -> List[Deal]:
    if not text or "NO RECORDS" in text[:400].upper() and text.count("\n") <= 2:
        return []
    df = pd.read_csv(io.StringIO(text))
    df.columns = [c.strip() for c in df.columns]
    col = {c.lower(): c for c in df.columns}

    def pick(*names):
        for n in names:
            for k, v in col.items():
                if k.startswith(n):
                    return v
        raise NewsError(f"deals CSV: missing column {names}")
    c_date, c_sym, c_name = pick("date"), pick("symbol"), pick("security")
    c_client, c_side, c_qty, c_px = pick("client"), pick("buy/sell", "buy"), pick("quantity"), pick("trade price", "price")
    out = []
    for r in df.to_dict("records"):
        sym = str(r[c_sym]).strip()
        if not sym or sym.upper() == "NO RECORDS" or sym.lower() == "nan":
            continue
        try:
            d = pd.to_datetime(str(r[c_date]).strip(), format="%d-%b-%Y").date().isoformat()
            qty = float(str(r[c_qty]).replace(",", ""))
            px = float(str(r[c_px]).replace(",", ""))
        except (ValueError, TypeError):
            continue
        out.append(Deal(kind, d, sym, str(r[c_name]).strip(), str(r[c_client]).strip(),
                        str(r[c_side]).strip().upper(), qty, px))
    return out


class NSEDealsProvider:
    name = "nse_deals"

    def __init__(self, client: PoliteClient, bulk_url: str, block_url: str):
        self.client, self.urls = client, {"bulk": bulk_url, "block": block_url}
        self.status: Dict[str, str] = {}

    def latest(self) -> List[Deal]:
        out = []
        for kind, url in self.urls.items():
            try:
                got = parse_deals_csv(self.client.get(url).text, kind)
                self.status[kind] = f"ok ({len(got)} deals)"
                out += got
            except NewsError as exc:
                self.status[kind] = f"failed: {exc}"
        return out
