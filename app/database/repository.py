"""Thin repository over SQLAlchemy Core."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import numpy as np
import pandas as pd
from sqlalchemy import create_engine, insert, select, update, func
from sqlalchemy.engine import Engine

from app.database import schema as s


def _clean(o: Any) -> Any:
    """Make payloads JSON-safe (NaN → None, numpy → python, timestamps → ISO)."""
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return None if not math.isfinite(f) else round(f, 6)
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.bool_):
        return bool(o)
    if isinstance(o, (pd.Timestamp,)):
        return o.isoformat()
    if isinstance(o, np.ndarray):
        return _clean(o.tolist())
    return o


def _dt(ts):
    return None if ts is None else pd.Timestamp(ts).to_pydatetime()


# ---------------------------------------------------------------------- Phase 2: news
def _news_row(it) -> dict:
    return {"url_norm": it.url_norm[:1000], "url": it.url, "source": it.source[:128],
            "source_tier": it.source_tier, "headline": it.headline, "snippet": it.snippet,
            "published_ts": _dt(it.published_ts), "fetched_ts": _dt(it.fetched_ts),
            "tickers": sorted(set(it.tickers)), "event_id": it.event_id}


def _row_to_item(r) -> "NewsItem":
    from app.data.news.base import NewsItem, domain_of
    ts = pd.Timestamp(r["published_ts"]) if r["published_ts"] is not None else None
    if ts is not None:
        ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
    ft = pd.Timestamp(r["fetched_ts"]) if r["fetched_ts"] is not None else pd.Timestamp.now(tz="UTC")
    ft = ft.tz_localize("UTC") if ft.tzinfo is None else ft
    tick = r["tickers"]
    if isinstance(tick, str):
        tick = json.loads(tick)
    return NewsItem(headline=r["headline"], url=r["url"], source=r["source"], domain=domain_of(r["url"]),
                    published_ts=ts, provider="db", snippet=r["snippet"] or "", fetched_ts=ft,
                    source_tier=r["source_tier"] or 3, tickers=list(tick or []), event_id=r["event_id"])


def _upsert_news(self, items) -> int:
    """Insert new articles (by normalised URL); for known ones merge tickers / event_id. Returns #new."""
    new = 0
    with self.engine.begin() as conn:
        for it in items:
            row = _news_row(it)
            old = conn.execute(select(s.news).where(s.news.c.url_norm == row["url_norm"])).mappings().first()
            if old is None:
                conn.execute(insert(s.news).values(**row))
                new += 1
            else:
                tick = old["tickers"] if not isinstance(old["tickers"], str) else json.loads(old["tickers"])
                merged = sorted(set(tick or []) | set(row["tickers"]))
                upd = {"tickers": merged}
                if row["event_id"] and not old["event_id"]:
                    upd["event_id"] = row["event_id"]
                if old["published_ts"] is None and row["published_ts"] is not None:
                    upd["published_ts"] = row["published_ts"]
                conn.execute(update(s.news).where(s.news.c.id == old["id"]).values(**upd))
    return new


def _news_for(self, ticker: str, start, end) -> list:
    """Articles tagged with `ticker` and published in [start, end] (UTC-aware timestamps)."""
    with self.engine.connect() as conn:
        rows = conn.execute(select(s.news).where(
            (s.news.c.published_ts >= _dt(start - pd.Timedelta(hours=6)))
            & (s.news.c.published_ts <= _dt(end + pd.Timedelta(hours=6))))).mappings().all()
    out = []
    for r in rows:
        it = _row_to_item(r)
        if ticker in it.tickers and it.published_ts is not None and start <= it.published_ts <= end:
            out.append(it)
    return out


def _upsert_event(self, event_id: str, ticker: str, first_seen, summary: str, n_sources: int,
                  primary: bool) -> None:
    row = dict(event_id=event_id, ticker=ticker, first_seen_ts=_dt(first_seen), summary=summary,
               n_sources=n_sources, primary_source_found=primary)
    with self.engine.begin() as conn:
        if conn.execute(select(s.events.c.event_id).where(s.events.c.event_id == event_id)).first():
            conn.execute(update(s.events).where(s.events.c.event_id == event_id).values(**row))
        else:
            conn.execute(insert(s.events).values(**row))



# ---------------------------------------------------------------------- Phase 3: filings / deals
def _insert_filings(self, filings) -> int:
    """Insert filings not seen before (same ticker, category, time, url, subject). Returns #new."""
    new = 0
    with self.engine.begin() as conn:
        for f in filings:
            ts = _dt(f.published_ts)
            exists = conn.execute(select(s.filings.c.id).where(
                (s.filings.c.ticker == f.ticker) & (s.filings.c.category == f.category)
                & (s.filings.c.url == f.url) & (s.filings.c.subject == f.subject)
                & (s.filings.c.published_ts == ts))).first()
            if exists:
                continue
            conn.execute(insert(s.filings).values(
                exchange=f.exchange, ticker=f.ticker, category=f.category, subject=f.subject,
                published_ts=ts, url=f.url, attachment_url=f.url,
                raw={"company": f.company, "description": f.description, "feed": f.feed}))
            new += 1
    return new


def _filings_for(self, ticker: str, start, end) -> list:
    from app.data.filings.nse import Filing
    with self.engine.connect() as conn:
        rows = conn.execute(select(s.filings).where(
            (s.filings.c.ticker == ticker) & (s.filings.c.published_ts >= _dt(start - pd.Timedelta(hours=6)))
            & (s.filings.c.published_ts <= _dt(end + pd.Timedelta(hours=6))))).mappings().all()
    out = []
    for r in rows:
        ts = pd.Timestamp(r["published_ts"])
        ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
        if not (start <= ts <= end):
            continue
        raw = r["raw"] if not isinstance(r["raw"], str) else json.loads(r["raw"])
        raw = raw or {}
        out.append(Filing(r["exchange"], raw.get("company", ""), r["ticker"], r["category"], r["subject"],
                          raw.get("description", ""), ts, r["url"], raw.get("feed", "")))
    return out


def _upsert_deals(self, deals) -> int:
    new = 0
    with self.engine.begin() as conn:
        for d in deals:
            q = select(s.deals.c.id).where(
                (s.deals.c.kind == d.kind) & (s.deals.c.trade_date == d.trade_date) & (s.deals.c.ticker == d.ticker)
                & (s.deals.c.client == d.client) & (s.deals.c.side == d.side)
                & (s.deals.c.quantity == d.quantity) & (s.deals.c.price == d.price))
            if conn.execute(q).first():
                continue
            conn.execute(insert(s.deals).values(kind=d.kind, trade_date=d.trade_date, ticker=d.ticker,
                                                security=d.security, client=d.client, side=d.side,
                                                quantity=d.quantity, price=d.price))
            new += 1
    return new


def _deals_for(self, ticker: str, start_date: str, end_date: str) -> list:
    from app.data.filings.nse import Deal
    with self.engine.connect() as conn:
        rows = conn.execute(select(s.deals).where(
            (s.deals.c.ticker == ticker) & (s.deals.c.trade_date >= start_date)
            & (s.deals.c.trade_date <= end_date))).mappings().all()
    return [Deal(r["kind"], r["trade_date"], r["ticker"], r["security"], r["client"], r["side"],
                 r["quantity"], r["price"]) for r in rows]


class NewsRepositoryMixin:
    upsert_news = _upsert_news
    news_for = _news_for
    upsert_event = _upsert_event
    insert_filings = _insert_filings
    filings_for = _filings_for
    upsert_deals = _upsert_deals
    deals_for = _deals_for


class Repository(NewsRepositoryMixin):
    def __init__(self, url: str):
        if url.startswith("sqlite:///") and not url.startswith("sqlite:////") and url != "sqlite:///:memory:":
            Path(url.replace("sqlite:///", "")).parent.mkdir(parents=True, exist_ok=True)
        # sqlite: wait up to 30 s for a lock (the feed-poller thread writes while the scanner writes)
        kw = {"connect_args": {"timeout": 30}} if url.startswith("sqlite") else {}
        self.engine: Engine = create_engine(url, future=True, **kw)
        s.metadata.create_all(self.engine)

    # ---------------- reference -------------------------------------------
    def upsert_stocks(self, universe: pd.DataFrame) -> None:
        cols = {c.name for c in s.stocks.columns}
        with self.engine.begin() as conn:
            existing = {r[0] for r in conn.execute(select(s.stocks.c.ticker))}
            for rec in universe.to_dict("records"):
                row = {k: (None if (isinstance(v, float) and math.isnan(v)) else v)
                       for k, v in rec.items() if k in cols}
                if row["ticker"] in existing:
                    conn.execute(update(s.stocks).where(s.stocks.c.ticker == row["ticker"]).values(**row))
                else:
                    conn.execute(insert(s.stocks).values(**row))

    # ---------------- scanning --------------------------------------------
    def start_scan_run(self, **kw) -> int:
        kw = {k: _dt(v) if k in ("started_at", "as_of") else v for k, v in kw.items()}
        with self.engine.begin() as conn:
            return conn.execute(insert(s.scan_runs).values(**kw)).inserted_primary_key[0]

    def finish_scan_run(self, run_id: int, **kw) -> None:
        with self.engine.begin() as conn:
            conn.execute(update(s.scan_runs).where(s.scan_runs.c.id == run_id).values(**_clean(kw)))

    def insert_detections(self, rows: List[Dict]) -> None:
        if not rows:
            return
        rows = [{**_clean(r), "as_of": _dt(r["as_of"])} for r in rows]
        with self.engine.begin() as conn:
            conn.execute(insert(s.detections), rows)

    def log_provider_health(self, provider: str, ok: bool, latency_ms: float, error: Optional[str]) -> None:
        with self.engine.begin() as conn:
            conn.execute(insert(s.provider_health).values(provider=provider, ts=pd.Timestamp.now(tz='UTC').to_pydatetime(),
                                                          ok=ok, latency_ms=latency_ms, error=error))

    def save_volume_profile(self, ticker: str, as_of_date: str, method: str, n_days: int, profile: dict) -> None:
        with self.engine.begin() as conn:
            conn.execute(s.volume_profiles.delete().where(
                (s.volume_profiles.c.ticker == ticker) & (s.volume_profiles.c.as_of_date == as_of_date)))
            conn.execute(insert(s.volume_profiles).values(ticker=ticker, as_of_date=as_of_date, method=method,
                                                          n_days=n_days, profile=_clean(profile)))

    def save_bars(self, ticker: str, bars: pd.DataFrame, interval: str, source: str) -> None:
        if bars is None or bars.empty:
            return
        rows = [dict(ticker=ticker, ts=ts.to_pydatetime(), interval=interval, source=source, **_clean(r))
                for ts, r in bars.iterrows()]
        with self.engine.begin() as conn:
            conn.execute(s.price_data.delete().where(
                (s.price_data.c.ticker == ticker) & (s.price_data.c.interval == interval)
                & (s.price_data.c.ts >= rows[0]["ts"]) & (s.price_data.c.ts <= rows[-1]["ts"])))
            conn.execute(insert(s.price_data), rows)

    # ---------------- alerts ----------------------------------------------
    def upsert_alert(self, row: Dict) -> None:
        row = _clean(row)
        for k in ("first_detected", "last_updated", "onset_ts"):
            row[k] = _dt(row.get(k))
        with self.engine.begin() as conn:
            exists = conn.execute(select(s.alerts.c.alert_id).where(s.alerts.c.alert_id == row["alert_id"])).first()
            if exists:
                conn.execute(update(s.alerts).where(s.alerts.c.alert_id == row["alert_id"]).values(**row))
            else:
                conn.execute(insert(s.alerts).values(**row))

    def insert_alert_update(self, alert_id: str, as_of, jump_score: float, return_pct: float,
                            action: str, note: str = "") -> None:
        with self.engine.begin() as conn:
            conn.execute(insert(s.alert_updates).values(alert_id=alert_id, as_of=_dt(as_of), jump_score=jump_score,
                                                        return_pct=return_pct, action=action, note=note))

    def replace_catalysts(self, alert_id: str, candidates: List[Dict]) -> None:
        """Phase 4: the ranked catalyst candidates of one alert (replaced on each re-classification)."""
        rows = [{"alert_id": alert_id, "event_id": None, "category": c.get("category"),
                 "temporal_score": c.get("temporal"), "primary_score": c.get("primary"),
                 "relevance_score": c.get("relevance"), "magnitude_score": c.get("magnitude"),
                 "independence_score": c.get("independence"), "confidence": c.get("confidence"),
                 "label": c.get("label"),
                 "description": f"{c.get('source')} ({c.get('timing_text')}): {c.get('title')}"[:2000]}
                for c in candidates or []]
        with self.engine.begin() as conn:
            conn.execute(s.catalysts.delete().where(s.catalysts.c.alert_id == alert_id))
            if rows:
                conn.execute(insert(s.catalysts), rows)

    def set_catalyst(self, alert_id: str, status: str, payload: Dict) -> None:
        with self.engine.begin() as conn:
            conn.execute(update(s.alerts).where(s.alerts.c.alert_id == alert_id)
                         .values(catalyst_status=status, payload=_clean(payload)))

    def get_alerts(self, trade_date: Optional[str] = None) -> pd.DataFrame:
        q = select(s.alerts)
        if trade_date:
            q = q.where(s.alerts.c.trade_date == trade_date)
        with self.engine.connect() as conn:
            return pd.DataFrame(conn.execute(q).mappings().all())

    def count(self, table: str) -> int:
        t = s.metadata.tables[table]
        with self.engine.connect() as conn:
            return conn.execute(select(func.count()).select_from(t)).scalar_one()
