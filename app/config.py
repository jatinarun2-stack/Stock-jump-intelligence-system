"""Typed configuration loaded from config/config.yaml (+ .env overrides).

Every threshold / weight used anywhere in the app is defined here, so the
user can tune behaviour without touching Python code.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Optional

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

try:  # optional
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "config.yaml"


class UniverseCfg(BaseModel):
    name: str = "CUSTOM"
    file: str = "config/universe/nifty_sample.csv"
    benchmark_index: str = "NIFTY50"


class FiltersCfg(BaseModel):
    minimum_market_cap: float = 1000
    allow_unknown_market_cap: bool = True
    minimum_average_daily_volume: float = 100_000
    minimum_average_daily_value_cr: float = 5
    minimum_price: float = 20
    minimum_history_days: int = 40


class SessionCfg(BaseModel):
    timezone: str = "Asia/Kolkata"
    open: str = "09:15"
    close: str = "15:30"
    bar_close_delay_seconds: int = 5
    holidays: List[str] = Field(default_factory=list)


class CircuitBreakerCfg(BaseModel):
    failure_threshold: int = 3
    cooldown_seconds: int = 300


class YahooCfg(BaseModel):
    rate_limit_per_minute: int = 60
    batch_size: int = 50
    threads: int = 16                  # parallel HTTP requests per batch (yfinance fetches one ticker per request)


class KiteCfg(BaseModel):
    token_file: str = "data/kite_token.json"   # written by scripts/kite_login.py (git-ignored)
    rate_per_second: float = 2.8               # Kite historical API allows 3 req/s


class MarketDataCfg(BaseModel):
    providers: List[str] = Field(default_factory=lambda: ["yahoo", "csv"])
    bar_interval: str = "1m"
    csv_directory: str = "data/market"
    incremental_minutes: int = 10      # live scans re-download only the last N minutes ...
    full_refresh_minutes: int = 30     # ... plus a full-day refresh this often
    yahoo: YahooCfg = YahooCfg()
    kite: KiteCfg = KiteCfg()
    circuit_breaker: CircuitBreakerCfg = CircuitBreakerCfg()


class StatisticsCfg(BaseModel):
    lookback_days: int = 60
    atr_period: int = 14
    adv_period: int = 20
    robust_sigma: bool = False
    session_minutes: int = 375
    opening_vol_multiplier: float = 2.0
    opening_minutes: int = 15
    volume_profile_min_days: int = 5
    volume_profile_max_days: int = 20
    recent_volume_windows_minutes: List[int] = Field(default_factory=lambda: [5, 15])


class FastWatchCfg(BaseModel):
    """Second-level early warnings from the Kite live stream (heads-up only; the scan confirms)."""
    enabled: bool = True
    every_seconds: float = 5
    window_minutes: int = 3
    move_pct: float = 2.0          # 19-Oct-2026: 1.5% gave 56 warnings a day, median -0.15% afterwards
    volume_multiple: float = 3.0
    cooldown_minutes: int = 15


class AlertThresholdsCfg(BaseModel):
    price_change_5m: float = 2.0
    price_change_15m: float = 3.0
    price_change_1h: float = 4.0
    return_zscore: float = 3.0
    volume_multiple: float = 3.0
    min_volume_multiple: float = 1.5
    min_abs_move_pct: float = 2.0
    min_idiosyncratic_move_pct: float = 1.5
    min_company_share: float = 0.5
    jump_score: float = 70
    candidate_score: float = 50
    alert_on_market_wide: bool = False
    volume_trigger_min_move_pct: float = 2.5   # volume may trigger ALONE only with a move at least this big
    no_new_alerts_after: Optional[str] = "15:20"   # closing-session volume surge: no NEW events after this


class Ramp(BaseModel):
    floor: float
    cap: float

    @model_validator(mode="after")
    def _check(self):
        if self.cap <= self.floor:
            raise ValueError(f"ramp cap ({self.cap}) must exceed floor ({self.floor})")
        return self


class JumpScoreCfg(BaseModel):
    renormalize_missing_components: bool = True
    weights: Dict[str, float] = Field(default_factory=lambda: {
        "price_abnormality": 0.40, "volume_abnormality": 0.25,
        "relative_strength": 0.15, "volatility_adjusted": 0.10,
        "news_catalyst": 0.10})
    ramps: Dict[str, Ramp] = Field(default_factory=lambda: {
        "price_abnormality": Ramp(floor=1.5, cap=5.0),
        "volume_abnormality": Ramp(floor=1.0, cap=6.0),
        "relative_strength": Ramp(floor=1.0, cap=4.0),
        "volatility_adjusted": Ramp(floor=0.75, cap=3.0)})
    window_z_discount: float = 0.8
    recent_surge_discount: float = 0.8

    @field_validator("weights")
    @classmethod
    def _weights_sum(cls, v: Dict[str, float]):
        total = sum(v.values())
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"jump_score.weights must sum to 1.0 (got {total:.4f})")
        if any(w < 0 for w in v.values()):
            raise ValueError("jump_score.weights must be non-negative")
        return v


class OnsetCfg(BaseModel):
    volume_surge_multiple: float = 3.0


class SuppressionCfg(BaseModel):
    cooldown_minutes: int = 30
    escalation_score_delta: float = 10
    escalation_move_pct: float = 2.0
    min_minutes_between_notifications: int = 10


class DatabaseCfg(BaseModel):
    url: str = "sqlite:///data/stock_intel.db"
    persist_bars: bool = False


class AlertsCfg(BaseModel):
    sinks: List[str] = Field(default_factory=lambda: ["terminal", "json"])
    json_directory: str = "data/alerts"


class FeedCfg(BaseModel):
    name: str
    url: str
    tier: int = 2
    enabled: bool = True


class NewsCfg(BaseModel):
    enabled: bool = True
    user_agent: str = "stock-intelligence-research/0.2 (personal research; contact: see README)"
    timeout_seconds: float = 12.0
    respect_robots_txt: bool = True
    poll_feeds_every_minutes: int = 3
    feeds: List[FeedCfg] = Field(default_factory=list)
    google_news_enabled: bool = True
    google_news_rate_per_minute: int = 20
    gdelt_enabled: bool = False          # off: 0 useful results in 55 alert searches, 30 errors (07/08-Oct-2026)
    search_cooldown_minutes: int = 10        # after a search error (e.g. GDELT 429) skip that source this long
    gdelt_rate_per_minute: int = 10          # GDELT asks for at most ~1 request / 5 s
    lookback_hours: int = 24                  # search window before the move onset
    after_onset_minutes: int = 120            # also collect coverage after the onset
    max_articles_per_alert: int = 8
    aliases_file: str = "config/universe/aliases.yaml"
    dedup_similarity: float = 0.62            # headline similarity to merge into one EVENT
    dedup_window_hours: int = 18
    use_embeddings: str = "auto"              # auto | yes | no  (sentence-transformers optional)
    source_tiers: Dict[str, int] = Field(default_factory=dict)   # domain -> tier (1 best)


class FilingFeedCfg(BaseModel):
    name: str
    url: str
    category: str
    enabled: bool = True


class FilingsCfg(BaseModel):
    enabled: bool = True
    poll_every_minutes: int = 3                 # NSE feeds declare a 5-minute TTL
    rate_per_minute: int = 20
    lookback_hours: int = 48                    # filings window before the move onset
    after_onset_minutes: int = 120
    deals_enabled: bool = True
    bulk_deals_url: str = "https://nsearchives.nseindia.com/content/equities/bulk.csv"
    block_deals_url: str = "https://nsearchives.nseindia.com/content/equities/block.csv"
    deals_lookback_days: int = 3
    feeds: List[FilingFeedCfg] = Field(default_factory=list)


class AppConfig(BaseModel):
    markets: List[str] = Field(default_factory=lambda: ["NSE"])
    universe: UniverseCfg = UniverseCfg()
    filters: FiltersCfg = FiltersCfg()
    session: SessionCfg = SessionCfg()
    market_data: MarketDataCfg = MarketDataCfg()
    statistics: StatisticsCfg = StatisticsCfg()
    alert_thresholds: AlertThresholdsCfg = AlertThresholdsCfg()
    fast_watch: FastWatchCfg = FastWatchCfg()
    jump_score: JumpScoreCfg = JumpScoreCfg()
    onset: OnsetCfg = OnsetCfg()
    suppression: SuppressionCfg = SuppressionCfg()
    database: DatabaseCfg = DatabaseCfg()
    alerts: AlertsCfg = AlertsCfg()
    news: NewsCfg = NewsCfg()
    filings: FilingsCfg = FilingsCfg()

    def resolve_path(self, p: str) -> Path:
        path = Path(p)
        return path if path.is_absolute() else PROJECT_ROOT / path


def load_config(path: Optional[str | Path] = None, overrides: Optional[dict] = None) -> AppConfig:
    """Load YAML config, apply env overrides (DATABASE_URL) and optional dict overrides."""
    if load_dotenv is not None:
        load_dotenv(PROJECT_ROOT / ".env", override=False)
    cfg_path = Path(path) if path else DEFAULT_CONFIG_PATH
    raw = {}
    if cfg_path.exists():
        with open(cfg_path, "r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
    if overrides:
        raw = _deep_merge(raw, overrides)
    cfg = AppConfig.model_validate(raw)
    if os.getenv("DATABASE_URL"):
        cfg.database.url = os.environ["DATABASE_URL"]
    return cfg


def _deep_merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out
