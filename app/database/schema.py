"""Database schema (SQLAlchemy Core). The types are portable, so moving from
SQLite to PostgreSQL only needs DATABASE_URL changed.

Phase 1 writes: stocks, scan_runs, detections, alerts, alert_updates,
provider_health, volume_profiles, price_data (optional).
The remaining tables are defined now so later phases need no migrations.
"""
from sqlalchemy import (JSON, Boolean, Column, DateTime, Float, ForeignKey, Integer, MetaData,
                        String, Table, Text, UniqueConstraint, Index)

metadata = MetaData()

stocks = Table(
    "stocks", metadata,
    Column("ticker", String(32), primary_key=True),
    Column("exchange", String(8), nullable=False, default="NSE"),
    Column("name", String(200)),
    Column("isin", String(12)),
    Column("bse_code", String(12)),
    Column("sector", String(64)),
    Column("industry", String(128)),
    Column("sector_index", String(64)),
    Column("market_cap_cr", Float),
    Column("active", Boolean, default=True),
)

company_metadata = Table(
    "company_metadata", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ticker", String(32), ForeignKey("stocks.ticker"), index=True),
    Column("key", String(64)), Column("value", Text), Column("source", String(64)),
    Column("as_of", DateTime(timezone=True)),
)

price_data = Table(
    "price_data", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ticker", String(32), nullable=False),
    Column("ts", DateTime(timezone=True), nullable=False),
    Column("interval", String(8), nullable=False),
    Column("open", Float), Column("high", Float), Column("low", Float), Column("close", Float),
    Column("volume", Float), Column("source", String(32)),
    UniqueConstraint("ticker", "ts", "interval", name="uq_price_bar"),
)

volume_profiles = Table(
    "volume_profiles", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ticker", String(32), index=True),
    Column("as_of_date", String(10)),
    Column("method", String(32)), Column("n_days", Integer),
    Column("profile", JSON),               # {"mean_log_cum": [...], "std_log_cum": [...]}
    UniqueConstraint("ticker", "as_of_date", name="uq_volume_profile"),
)

scan_runs = Table(
    "scan_runs", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("started_at", DateTime(timezone=True)),
    Column("as_of", DateTime(timezone=True), index=True),
    Column("mode", String(16)),            # live | replay
    Column("n_universe", Integer), Column("n_scanned", Integer), Column("n_filtered", Integer),
    Column("n_candidates", Integer), Column("n_alerts", Integer),
    Column("duration_ms", Float), Column("errors", JSON),
)

detections = Table(
    "detections", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("scan_run_id", Integer, ForeignKey("scan_runs.id"), index=True),
    Column("ticker", String(32), index=True),
    Column("as_of", DateTime(timezone=True), index=True),
    Column("status", String(24)),          # alert | candidate | market_wide
    Column("jump_score", Float), Column("direction", Integer),
    Column("return_pct", Float), Column("volume_multiple", Float), Column("return_z", Float),
    Column("metrics", JSON),
)

alerts = Table(
    "alerts", metadata,
    Column("alert_id", String(64), primary_key=True),   # TICKER-YYYYMMDD-UP/DN-n
    Column("ticker", String(32), index=True),
    Column("trade_date", String(10), index=True),
    Column("direction", Integer),
    Column("first_detected", DateTime(timezone=True)),
    Column("last_updated", DateTime(timezone=True)),
    Column("onset_ts", DateTime(timezone=True)),
    Column("peak_score", Float), Column("last_score", Float),
    Column("peak_move_pct", Float), Column("last_move_pct", Float),
    Column("n_updates", Integer, default=0),
    Column("n_notifications", Integer, default=1),
    Column("status", String(24)),                        # open | closed
    Column("catalyst_status", String(32), default="NOT_ANALYSED"),
    Column("payload", JSON),
)

alert_updates = Table(
    "alert_updates", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("alert_id", String(64), ForeignKey("alerts.alert_id"), index=True),
    Column("as_of", DateTime(timezone=True)),
    Column("jump_score", Float), Column("return_pct", Float),
    Column("action", String(16)),          # new | update | escalate
    Column("note", Text),
)

provider_health = Table(
    "provider_health", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("provider", String(32), index=True),
    Column("ts", DateTime(timezone=True)),
    Column("ok", Boolean), Column("latency_ms", Float), Column("error", Text),
)

# ---------------- Phase 2+ ---------------------------------------------------
news = Table(
    "news", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("url_norm", String(1000), unique=True),
    Column("url", Text), Column("source", String(128)), Column("source_tier", Integer),
    Column("headline", Text), Column("snippet", Text),
    Column("published_ts", DateTime(timezone=True), index=True),
    Column("fetched_ts", DateTime(timezone=True)),
    Column("tickers", JSON), Column("event_id", String(64), index=True),
)

filings = Table(
    "filings", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("exchange", String(8)), Column("ticker", String(32), index=True),
    Column("category", String(128)), Column("subject", Text),
    Column("published_ts", DateTime(timezone=True), index=True),
    Column("url", Text), Column("attachment_url", Text), Column("raw", JSON),
)

events = Table(
    "events", metadata,
    Column("event_id", String(64), primary_key=True),
    Column("ticker", String(32), index=True), Column("event_type", String(64)),
    Column("first_seen_ts", DateTime(timezone=True)), Column("summary", Text),
    Column("n_sources", Integer), Column("primary_source_found", Boolean),
)

catalysts = Table(
    "catalysts", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("alert_id", String(64), ForeignKey("alerts.alert_id"), index=True),
    Column("event_id", String(64)), Column("category", String(64)),
    Column("temporal_score", Float), Column("primary_score", Float), Column("relevance_score", Float),
    Column("magnitude_score", Float), Column("independence_score", Float),
    Column("confidence", Float), Column("label", String(16)), Column("description", Text),
)

evidence = Table(
    "evidence", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("alert_id", String(64), index=True),
    Column("claim", Text), Column("source", String(128)), Column("source_type", String(32)),
    Column("url", Text), Column("timestamp", DateTime(timezone=True)), Column("confidence", Float),
)

deals = Table(
    "deals", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("kind", String(8)), Column("trade_date", String(10), index=True),
    Column("ticker", String(32), index=True), Column("security", String(200)),
    Column("client", String(300)), Column("side", String(8)),
    Column("quantity", Float), Column("price", Float),
    UniqueConstraint("kind", "trade_date", "ticker", "client", "side", "quantity", "price", name="uq_deal"),
)

fno_data = Table(
    "fno_data", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ticker", String(32), index=True), Column("ts", DateTime(timezone=True)),
    Column("expiry", String(10)), Column("oi", Float), Column("oi_change", Float),
    Column("fut_price", Float), Column("basis", Float), Column("pcr", Float),
)

Index("ix_detections_ticker_asof", detections.c.ticker, detections.c.as_of)
