"""Scan-cycle orchestrator (Phase 1).

prepare_day(day)  → per-stock daily statistics, betas, volume profiles, liquidity filter
scan(as_of)       → fetch bars → price/volume metrics → relative strength → jump score
                    → gate → onset → suppression → sinks + DB
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from app.alerts.formatter import JSONSink, TerminalSink, build_payload
from app.alerts.suppression import EventManager
from app.analysis.relative_strength import Betas, decompose, estimate_betas, window_idio_z
from app.config import AppConfig
from app.data.market.base import MarketDataProvider, ProviderError, completed_bars
from app.database.repository import Repository
from app.detection.jump_score import ScoreInputs, compute_jump_score, evaluate_gate
from app.detection.onset import estimate_price_onset, estimate_volume_onset
from app.detection.quality import quality_grade
from app.intelligence.catalyst import classify as classify_catalyst, render_catalyst
from app.detection.price_anomaly import (DailyStats, compute_price_metrics, daily_stats, window_log_returns,
                                          window_sigma)
from app.detection.volume_anomaly import (VolumeProfile, build_volume_profile, compute_volume_metrics,
                                          default_profile)
from app.utils.time import SessionCalendar

log = logging.getLogger(__name__)


def load_universe(cfg: AppConfig) -> pd.DataFrame:
    df = pd.read_csv(cfg.resolve_path(cfg.universe.file), dtype={"isin": str})
    df["exchange"] = df.get("exchange", "NSE")
    if "market_cap_cr" not in df:
        df["market_cap_cr"] = np.nan
    return df


@dataclass
class StockContext:
    ticker: str
    meta: dict
    stats: Optional[DailyStats] = None
    betas: Optional[Betas] = None
    profile: Optional[VolumeProfile] = None
    eligible: bool = False
    filter_reasons: List[str] = field(default_factory=list)


@dataclass
class ScanResult:
    as_of: pd.Timestamp
    snapshots: List[dict]
    notifications: List[dict]
    n_scanned: int
    n_filtered: int
    duration_ms: float
    errors: List[str]

    def by_status(self, status: str) -> List[dict]:
        return [s for s in self.snapshots if s["gate"]["status"] == status]


class Scanner:
    def __init__(self, cfg: AppConfig, provider: MarketDataProvider, universe: pd.DataFrame,
                 repo: Optional[Repository] = None, sinks: Optional[list] = None,
                 calendar: Optional[SessionCalendar] = None, mode: str = "live", news_service=None,
                 filings_service=None):
        self.cfg, self.provider, self.repo, self.mode = cfg, provider, repo, mode
        self.news = news_service          # Phase 2: attaches related news to new/escalated alerts
        self.filings = filings_service    # Phase 3: attaches exchange filings / bulk-block deals
        self._ctx_cache: Dict[str, tuple] = {}
        self._quality: Dict[str, Optional[dict]] = {}
        self._catalyst: Dict[str, dict] = {}              # Phase 4: catalyst verdict per alert
        self._recheck: Dict[str, dict] = {}               # alerts whose catalyst is re-checked later
        self.universe = universe.reset_index(drop=True)
        self.cal = calendar or SessionCalendar(cfg.session)
        self.interval = cfg.market_data.bar_interval
        self.events = EventManager(cfg.suppression)
        self._bar_cache: Dict[str, pd.DataFrame] = {}    # live mode: today's bars, topped up each minute
        self._cache_day = None
        self._cache_full_at = None
        self._cache_inc_at = None
        if sinks is None:
            sinks = []
            if "terminal" in cfg.alerts.sinks:
                sinks.append(TerminalSink())
            if "json" in cfg.alerts.sinks:
                sinks.append(JSONSink(cfg.resolve_path(cfg.alerts.json_directory)))
        self.sinks = sinks
        self.ctx: Dict[str, StockContext] = {}
        self.day: Optional[date] = None
        self.bench = cfg.universe.benchmark_index
        self.sector_indices = sorted({s for s in self.universe.get("sector_index", pd.Series(dtype=str)).dropna()})
        self.index_prev_close: Dict[str, float] = {}
        if repo is not None:
            repo.upsert_stocks(self.universe)

    # ------------------------------------------------------------------ day prep
    def prepare_day(self, day: date) -> None:
        t0 = time.perf_counter()
        st = self.cfg.statistics
        prev = self.cal.previous_trading_day(day)
        start = prev - timedelta(days=int(st.lookback_days * 1.6) + 10)
        self.day = day
        self.events.reset_day(day.isoformat())
        if self.repo is not None:
            try:
                prev_alerts = self.repo.get_alerts(day.isoformat())
                n_restored = self.events.restore(prev_alerts.to_dict("records")) if len(prev_alerts) else 0
                if n_restored:
                    print(f"   restored {n_restored} alert event(s) already raised today (scanner restart)")
            except Exception as exc:  # never block startup
                log.warning("could not restore today's alerts: %r", exc)

        index_rets: Dict[str, pd.Series] = {}
        missing_idx: List[str] = []
        print(f"   preparing {day}: loading daily history and volume profiles for {len(self.universe)} stocks "
              f"(1-5 min for a large universe)...")
        for idx in [self.bench] + self.sector_indices:
            try:
                d = self.provider.get_daily(idx, start, prev)
                if d.index[-1].date() != prev:          # stale series: a wrong prev close is worse than none
                    raise ProviderError(f"{idx} daily data ends {d.index[-1].date()}, expected {prev}")
                index_rets[idx] = np.log(d["close"]).diff().dropna()
                self.index_prev_close[idx] = float(d["close"].iloc[-1])
            except ProviderError as exc:
                missing_idx.append(idx)
                log.info("index %s daily unavailable: %s", idx, exc)
        if missing_idx:
            print(f"   note: no data for index {', '.join(missing_idx)} - using the median of peer stocks "
                  f"in the universe as the sector/market benchmark instead (normal, not an error).")

        # profile history: previous sessions' intraday bars
        hist_days = self.cal.trading_days(prev - timedelta(days=st.volume_profile_max_days * 2), prev)
        hist_days = hist_days[-st.volume_profile_max_days:]
        hist_start = self.cal.session_open(hist_days[0]) if hist_days else None
        hist_end = self.cal.session_close(prev)

        f = self.cfg.filters
        self.ctx = {}
        all_daily = self.provider.get_daily_batch(list(self.universe["ticker"]), start, prev)
        no_daily = []
        for meta in self.universe.to_dict("records"):
            t = meta["ticker"]
            c = StockContext(ticker=t, meta=meta)
            self.ctx[t] = c
            daily = all_daily.get(t)
            if daily is None or daily.empty:
                c.filter_reasons.append("no_daily_data")
                no_daily.append(t)
                continue
            daily = daily[daily.index < pd.Timestamp(day)]
            c.stats = daily_stats(daily, st)
            if c.stats is None:
                c.filter_reasons.append("insufficient_daily_history")
                continue
            # --- liquidity / quality filters ---
            if c.stats.n_days < f.minimum_history_days:
                c.filter_reasons.append(f"history<{f.minimum_history_days}d")
            if c.stats.adv_shares < f.minimum_average_daily_volume:
                c.filter_reasons.append(f"adv<{f.minimum_average_daily_volume:,.0f}")
            if c.stats.adv_value_cr < f.minimum_average_daily_value_cr:
                c.filter_reasons.append(f"adv_value<₹{f.minimum_average_daily_value_cr}Cr")
            if c.stats.prev_close < f.minimum_price:
                c.filter_reasons.append(f"price<{f.minimum_price}")
            mc = meta.get("market_cap_cr")
            if mc is None or (isinstance(mc, float) and math.isnan(mc)):
                if not f.allow_unknown_market_cap:
                    c.filter_reasons.append("market_cap_unknown")
            elif mc < f.minimum_market_cap:
                c.filter_reasons.append(f"mcap<{f.minimum_market_cap}Cr")
            c.eligible = not c.filter_reasons
            if not c.eligible:
                continue
            sec_idx = meta.get("sector_index")
            c.betas = estimate_betas(c.stats.returns, index_rets.get(self.bench),
                                     index_rets.get(sec_idx) if isinstance(sec_idx, str) else None,
                                     c.stats.sigma_d)
        # time-of-day volume profiles: ONE batched history request for all eligible stocks
        eligible = [t for t, c in self.ctx.items() if c.eligible]
        hist: Dict[str, pd.DataFrame] = {}
        if hist_start is not None and eligible:
            try:
                hist = self.provider.get_intraday_batch(eligible, hist_start, hist_end, self.interval)
            except ProviderError as exc:
                log.warning("intraday history unavailable (%s); using default volume profiles", exc)
        self._repair_stale_prev_close(eligible, hist, all_daily, prev, day, index_rets)
        self._apply_official_prev_close()
        eligible = [t for t, c in self.ctx.items() if c.eligible]
        n_emp = 0
        for t in eligible:
            c = self.ctx[t]
            prof = build_volume_profile(hist.get(t), self.cal, st.volume_profile_min_days,
                                        st.volume_profile_max_days)
            n_emp += prof is not None
            c.profile = prof or default_profile(c.stats.adv_shares, c.stats.log_vol_sigma, self.cal.session_minutes)
            if self.repo is not None:
                self.repo.save_volume_profile(t, day.isoformat(), c.profile.method, c.profile.n_days,
                                              {"mean_log_cum": c.profile.mean_log_cum,
                                               "std_log_cum": c.profile.std_log_cum})
        if eligible and n_emp < len(eligible):
            log.warning("empirical volume profile for %d/%d stocks; others use the default U-shape "
                        "(needs >= %d past sessions of intraday data)", n_emp, len(eligible),
                        st.volume_profile_min_days)
        n_ok = sum(c.eligible for c in self.ctx.values())
        if no_daily:
            print(f"   note: no daily data for {len(no_daily)} stock(s), skipped today: {', '.join(no_daily[:12])}"
                  + (" ..." if len(no_daily) > 12 else ""))
        n_filt = sum(1 for c in self.ctx.values() if not c.eligible and "no_daily_data" not in c.filter_reasons)
        if n_filt:
            from collections import Counter
            why = Counter(r.split("<")[0].split(">")[0] for c in self.ctx.values() if not c.eligible
                          and "no_daily_data" not in c.filter_reasons for r in c.filter_reasons)
            print(f"   note: {n_filt} stock(s) filtered out by liquidity/price/history rules (config: filters): "
                  + ", ".join(f"{k} {v}" for k, v in why.most_common()))
            if self.repo is not None:
                log.info("filtered: %s", {t: c.filter_reasons for t, c in self.ctx.items() if not c.eligible})
        print(f"   ready: {n_ok}/{len(self.ctx)} stocks eligible, {n_emp} with empirical volume profiles "
              f"({(time.perf_counter() - t0):.0f}s)")
        log.info("prepared %s: %d/%d eligible in %.0f ms", day, n_ok, len(self.ctx),
                 (time.perf_counter() - t0) * 1000)

    def _apply_official_prev_close(self) -> None:
        """Use the exchange's official previous close when the data source provides one (Kite)."""
        official: Dict[str, float] = {}
        for p in getattr(self.provider, "providers", [self.provider]):
            official.update(getattr(p, "official_prev_close", {}) or {})
        if not official:
            return
        n, big = 0, []
        for t, c in self.ctx.items():
            v = official.get(t)
            if not c.eligible or c.stats is None or not v:
                continue
            old = c.stats.prev_close
            if old and abs(v / old - 1) > 0.20:          # implausible: keep ours, never trust blindly
                continue
            if old and abs(v / old - 1) > 0.005:
                big.append(f"{t} {old:,.2f}->{v:,.2f}")
            c.stats.prev_close = v
            n += 1
        for idx in list(self.index_prev_close):
            if official.get(idx):
                self.index_prev_close[idx] = official[idx]
        print(f"   previous close: official exchange close (Kite) used for {n} stocks"
              + (f"; differed >0.5% from Yahoo for {len(big)}: {', '.join(big[:6])}" if big else ""))

    def _repair_stale_prev_close(self, eligible, hist, all_daily, prev, day, index_rets) -> None:
        """Yahoo's daily series sometimes lacks the previous session's bar the next morning
        (seen 08-Oct-2026: BHARTIHEXA prev close shown as 06-Oct's 1,386.80 instead of 07-Oct's 1,477.90,
        so the day move read +10 % instead of +3 %). The previous close must come from the previous
        trading day: rebuild it from that day's 1-minute bars, or drop the stock for today."""
        st = self.cfg.statistics
        fixed, dropped = [], []
        for t in eligible:
            c = self.ctx[t]
            if c.stats.prev_date.date() == prev:
                continue                                        # daily series is up to date
            bars = hist.get(t)
            pbars = None
            if bars is not None and not bars.empty:
                loc = bars.index.tz_convert(self.cal.tz) if bars.index.tz is not None else bars.index
                pbars = bars[loc.date == prev]
            if pbars is not None and not pbars.empty:
                ic = float(pbars["close"].iloc[-1])
                row = pd.DataFrame({"open": [float(pbars["open"].iloc[0])], "high": [float(pbars["high"].max())],
                                    "low": [float(pbars["low"].min())], "close": [ic],
                                    "volume": [float(pbars["volume"].sum())]},
                                   index=pd.DatetimeIndex([pd.Timestamp(prev)]))
                d = all_daily[t]
                d = d[np.asarray(d.index.date) < prev]
                if d.index.tz is not None:
                    row.index = row.index.tz_localize(d.index.tz)
                stats = daily_stats(pd.concat([d[row.columns], row]), st)
                if stats is None:
                    continue
                old_pc = c.stats.prev_close
                c.stats = stats
                sec_idx = c.meta.get("sector_index")
                c.betas = estimate_betas(stats.returns, index_rets.get(self.bench),
                                         index_rets.get(sec_idx) if isinstance(sec_idx, str) else None,
                                         stats.sigma_d)
                fixed.append(f"{t} {old_pc:,.2f}->{ic:,.2f}")
            else:
                c.eligible = False
                c.filter_reasons.append("stale_prev_close")
                dropped.append(t)
        if fixed:
            print(f"   data check: previous close repaired from {prev} intraday bars for {len(fixed)} stock(s) "
                  f"(Yahoo daily data was stale): {', '.join(fixed[:8])}" + (" ..." if len(fixed) > 8 else ""))
        if dropped:
            print(f"   data check: no {prev} close available for {len(dropped)} stock(s), skipped today: "
                  f"{', '.join(dropped[:12])}" + (" ..." if len(dropped) > 12 else ""))

    def _today_bars(self, tickers, day_open, as_of) -> Dict[str, pd.DataFrame]:
        """Live mode: download the whole day once, then only the last few minutes each scan and merge.
        Re-downloading every stock's full day every minute made scans slower as the day went on
        (20 s at 10:40 -> 44-126 s by 11:40 on 08-Oct-2026). Replay/catch-up read the provider directly."""
        if self.mode != "live":
            return self.provider.get_intraday_batch(tickers, day_open, as_of, self.interval)
        if self._cache_day != as_of.date():
            self._bar_cache, self._cache_day = {}, as_of.date()
            self._cache_full_at = self._cache_inc_at = None
        refresh_every = pd.Timedelta(minutes=self.cfg.market_data.full_refresh_minutes)
        full = [t for t in tickers if t not in self._bar_cache]
        if self._cache_full_at is None or as_of - self._cache_full_at >= refresh_every \
                or (self._cache_inc_at is not None and as_of - self._cache_inc_at > pd.Timedelta(minutes=20)):
            full = list(tickers)                       # periodic full refresh heals any missed chunk
            self._cache_full_at = as_of
        inc = [t for t in tickers if t not in set(full)]
        if full:
            got = self.provider.get_intraday_batch(full, day_open, as_of, self.interval)
            self._bar_cache.update(got)
        if inc:
            since = max(day_open, as_of - pd.Timedelta(minutes=self.cfg.market_data.incremental_minutes))
            got = self.provider.get_intraday_batch(inc, since, as_of, self.interval)
            for t, df in got.items():
                old = self._bar_cache.get(t)
                if old is None or old.empty:
                    continue                           # needs a full fetch: picked up next scan
                m = pd.concat([old, df]).sort_index()
                self._bar_cache[t] = m[~m.index.duplicated(keep="last")]   # newest version of a revised bar
        self._cache_inc_at = as_of
        return {t: completed_bars(self._bar_cache[t], as_of, self.interval)
                for t in tickers if t in self._bar_cache}

    # ------------------------------------------------------------------ scan
    def scan(self, as_of: pd.Timestamp) -> ScanResult:
        as_of = self.cal.localize(as_of)
        if self.day != as_of.date():
            self.prepare_day(as_of.date())
        t0 = time.perf_counter()
        errors: List[str] = []
        run_id = None
        if self.repo is not None:
            run_id = self.repo.start_scan_run(started_at=pd.Timestamp.now(tz="UTC"), as_of=as_of, mode=self.mode,
                                              n_universe=len(self.ctx))
        eligible = [t for t, c in self.ctx.items() if c.eligible]
        day_open = self.cal.session_open(as_of.date())
        tm = {}                                   # 29-Oct-2026: where does a slow scan spend its time?
        _t = time.perf_counter()
        bars = self._today_bars(eligible, day_open, as_of)
        idx_bars = self._today_bars([self.bench] + self.sector_indices, day_open, as_of)
        tm["data_s"] = time.perf_counter() - _t
        _t = time.perf_counter()
        # Freshness guard: if even the newest bar of the whole universe is minutes old, the data
        # source has stopped (14-Oct-2026: Kite test froze at 14:35 and was scanned for an hour).
        stale = False
        if self.mode == "live" and bars and as_of >= day_open + pd.Timedelta(minutes=5):
            newest = max((b.index[-1] for b in bars.values() if b is not None and not b.empty), default=None)
            if newest is not None and as_of - (newest + pd.Timedelta(minutes=1)) > pd.Timedelta(minutes=3):
                stale = True
                msg = (f"DATA STALE: newest bar is {newest:%H:%M} - market data stopped updating; "
                       f"no alerts until it resumes")
                errors.append(msg)
                print(f"   !! {msg}")

        # ---- pass 1: per-stock price/volume metrics (peer medians need everyone's returns) ----
        st = self.cfg.statistics
        pms, vms = {}, {}
        for t in eligible:
            b = bars.get(t)
            if b is None or b.empty:
                errors.append(f"{t}: no intraday bars")
                continue
            c = self.ctx[t]
            try:
                pm = compute_price_metrics(b, c.stats, as_of, self.cal, st, self.interval,
                                           self.cfg.jump_score.window_z_discount)
                vm = compute_volume_metrics(b, c.profile, c.stats.adv_shares, as_of, self.cal,
                                            st.recent_volume_windows_minutes, self.interval)
            except Exception as exc:  # one bad stock must not kill the cycle
                log.exception("metrics failed for %s", t)
                errors.append(f"{t}: {exc!r}")
                continue
            if pm is not None and vm is not None:
                pms[t], vms[t] = pm, vm
        tm["metrics_s"] = time.perf_counter() - _t
        _t = time.perf_counter()
        self._lookup_s = 0.0
        day_ret = {t: pm.log_ret_day for t, pm in pms.items()}
        win_ret = {t: {w: (None if r is None else math.log1p(r / 100)) for w, r in pm.window_returns_pct.items()}
                   for t, pm in pms.items()}

        mkt = self._index_context(self.bench, idx_bars)
        if mkt is None and day_ret:
            mkt = (float(np.median(list(day_ret.values()))), _median_windows(win_ret.values()), "universe_median")
        sector_of = {t: self.ctx[t].meta.get("sector") for t in pms}

        # ---- pass 2: relative strength, score, gate, onset, suppression ----
        snapshots, notifications = [], []
        frac = self.cal.elapsed_fraction(as_of - pd.Timedelta(minutes=1))
        for t in pms:
            c = self.ctx[t]
            try:
                snap = self._evaluate(c, bars[t], pms[t], vms[t], as_of, mkt, day_ret, win_ret, sector_of,
                                      idx_bars, frac)
            except Exception as exc:
                log.exception("evaluation failed for %s", t)
                errors.append(f"{t}: {exc!r}")
                continue
            snapshots.append(snap)
            if snap["gate"]["status"] == "alert" and stale:
                snap["gate"]["status"] = "candidate"
                snap["gate"]["failed_checks"].append("data_stale")
            if snap["gate"]["status"] == "alert":
                note = self._handle_alert(snap)
                if note:
                    notifications.append(note)

        tm["evaluate_s"] = time.perf_counter() - _t - self._lookup_s
        tm["news_filings_s"] = self._lookup_s
        _t = time.perf_counter()
        if self.mode == "live" and self._recheck:
            try:
                self.recheck_catalysts(as_of)
            except Exception as exc:  # never let it stop the scan
                log.warning("catalyst re-check failed: %r", exc)
        tm["recheck_s"] = time.perf_counter() - _t
        _t = time.perf_counter()
        dur = (time.perf_counter() - t0) * 1000
        if self.repo is not None:
            keep = [s for s in snapshots if s["gate"]["status"] in ("alert", "candidate", "market_wide")]
            self.repo.insert_detections([{
                "scan_run_id": run_id, "ticker": s["ticker"], "as_of": as_of, "status": s["gate"]["status"],
                "jump_score": s["jump"]["score"], "direction": s["direction"],
                "return_pct": s["price"]["ret_prev_close_pct"], "volume_multiple": s["volume"]["volume_multiple"],
                "return_z": s["price"]["day_z"], "metrics": s} for s in keep])
            self.repo.finish_scan_run(run_id, n_scanned=len(snapshots), n_filtered=len(self.ctx) - len(eligible),
                                      n_candidates=sum(s["gate"]["status"] == "candidate" for s in snapshots),
                                      n_alerts=len(notifications), duration_ms=dur, errors=errors[:50])
        tm["db_s"] = time.perf_counter() - _t
        tm["alerts"] = len(notifications)
        self.last_timing = {k: (round(v, 2) if isinstance(v, float) else v) for k, v in tm.items()}
        return ScanResult(as_of, snapshots, notifications, len(snapshots), len(self.ctx) - len(eligible), dur, errors)

    # ------------------------------------------------------------------ helpers
    def _index_context(self, idx: Optional[str], idx_bars: Dict[str, pd.DataFrame]):
        """(day log return, window log returns, source) for an index, or None."""
        if not idx or idx not in idx_bars or idx not in self.index_prev_close:
            return None
        b = idx_bars[idx]
        b = b[b.index >= self.cal.session_open(b.index[-1].date())]
        if b.empty:
            return None
        pc = self.index_prev_close[idx]
        return (math.log(b["close"].iloc[-1] / pc), window_log_returns(b, self.cal, self.interval, pc),
                f"index:{idx}")

    def _evaluate(self, c: StockContext, b: pd.DataFrame, pm, vm, as_of, mkt, day_ret, win_ret, sector_of,
                  idx_bars, frac):
        st = self.cfg.statistics
        sec_idx = c.meta.get("sector_index")
        sec = self._index_context(sec_idx if isinstance(sec_idx, str) else None, idx_bars)
        if sec is None:
            peers = [t for t in day_ret if t != c.ticker and sector_of.get(t) == c.meta.get("sector")]
            if len(peers) >= 2:
                sec = (float(np.median([day_ret[t] for t in peers])),
                       _median_windows(win_ret[t] for t in peers), f"peer_median(n={len(peers)})")
        mkt_r, mkt_w, mkt_src = mkt if mkt else (None, None, "unavailable")
        sec_r, sec_w, sec_src = sec if sec else (None, None, "unavailable")
        dec = decompose(pm.log_ret_day, mkt_r, sec_r, c.betas, frac, mkt_src, sec_src)
        mos = self.cal.minute_of_session(pm.last_bar_ts)
        idio_wz, idio_wz_all, idio_eps = window_idio_z(win_ret[c.ticker], mkt_w, sec_w, c.betas,
                                             lambda sd, w: window_sigma(sd, w, mos, st))

        js = compute_jump_score(ScoreInputs(day_z=pm.day_z, max_window_z=pm.max_window_z(),
                                            volume_multiple=vm.volume_multiple,
                                            recent_volume_multiple=vm.recent_multiple, idio_z=dec.idio_z,
                                            idio_window_z=idio_wz,
                                            atr_move=pm.atr_move, direction=pm.direction), self.cfg.jump_score)
        # company-specific part of the ANCHOR move (day, or the window that is most abnormal)
        if pm.anchor == "day" or not idio_eps:
            company_pct, company_share = dec.company_component_pct, dec.share_company
        else:
            w = int(pm.anchor[:-1])
            company_pct, company_share = idio_eps.get(w) or max(idio_eps.values(), key=lambda v: abs(v[0]))
        gate = evaluate_gate(jump=js, move_magnitude_pct=pm.move_magnitude_pct(),
                             window_returns_pct=pm.window_returns_pct, day_z=pm.day_z,
                             volume_multiple=js.raw["volume_abnormality"], company_component_pct=company_pct,
                             th=self.cfg.alert_thresholds, company_share=company_share)
        cutoff = self.cfg.alert_thresholds.no_new_alerts_after
        if gate.status == "alert" and cutoff and f"{as_of:%H:%M}" > cutoff \
                and (c.ticker, pm.direction, as_of.date().isoformat()) not in self.events.events:
            # last minutes: closing-session volume makes ordinary moves look abnormal (08-Oct: 2 of 8 held)
            gate.status = "candidate"
            gate.failed_checks.append(f"late_session>{cutoff}")
        snap = {
            "ticker": c.ticker, "name": c.meta.get("name"), "exchange": c.meta.get("exchange", "NSE"),
            "sector": c.meta.get("sector"), "market_cap_cr": c.meta.get("market_cap_cr"),
            "as_of": as_of.isoformat(), "direction": pm.direction,
            "data_source": getattr(self.provider, "last_source", {}).get(c.ticker, self.provider.name),
            "price": pm.to_dict(), "volume": vm.to_dict(), "daily": c.stats.to_dict(), "betas": c.betas.to_dict(),
            "decomposition": dec.to_dict(), "jump": js.to_dict(), "gate": gate.to_dict(),
            "effective_volume_multiple": js.raw["volume_abnormality"],
            "idio_window_z": idio_wz_all, "company_move_pct": company_pct, "company_share": company_share,
        }
        if gate.status in ("alert", "candidate", "market_wide"):
            po = estimate_price_onset(b, c.stats.prev_close, as_of, self.cal, self.interval, c.stats.sigma_d,
                                      direction=pm.direction)
            vo = estimate_volume_onset(b, c.profile, as_of, self.cal, self.cfg.onset.volume_surge_multiple,
                                       search_from=(po - pd.Timedelta(minutes=30)) if po is not None else None,
                                       interval=self.interval)
            snap["price_onset"] = po.isoformat() if po is not None else None
            snap["volume_onset"] = vo.isoformat() if vo is not None else None
        return snap

    def _handle_alert(self, snap: dict) -> Optional[dict]:
        onset = pd.Timestamp(snap["price_onset"]) if snap.get("price_onset") else None
        ev, action = self.events.process(snap["ticker"], snap["direction"], pd.Timestamp(snap["as_of"]),
                                         snap["jump"]["score"], snap["price"]["move_pct"], onset)
        news_ctx = None
        _t_lookup = time.perf_counter()
        if self.news is not None and action in ("new", "escalate"):
            try:
                news_ctx = self.news.news_context(snap["ticker"], onset or pd.Timestamp(snap["as_of"]),
                                                  pd.Timestamp(snap["as_of"]))
            except Exception as exc:  # news must never block an alert
                log.warning("news lookup failed for %s: %r", snap["ticker"], exc)
                news_ctx = {"status": "ERROR", "error": repr(exc), "events": []}
        filings_ctx = None
        if self.filings is not None and action in ("new", "escalate"):
            try:
                filings_ctx = self.filings.filings_context(snap["ticker"], onset or pd.Timestamp(snap["as_of"]),
                                                           pd.Timestamp(snap["as_of"]))
            except Exception as exc:  # filings must never block an alert
                log.warning("filings lookup failed for %s: %r", snap["ticker"], exc)
                filings_ctx = {"status": "ERROR", "error": repr(exc), "filings": [], "deals": []}
        self._lookup_s = getattr(self, "_lookup_s", 0.0) + (time.perf_counter() - _t_lookup)
        # news/filings are looked up only on new/escalated alerts; minute-by-minute updates reuse the last
        # lookup so the stored payload (DB + JSON) never loses it
        if action in ("new", "escalate"):
            self._ctx_cache[ev.alert_id] = (news_ctx, filings_ctx)
        else:
            news_ctx, filings_ctx = self._ctx_cache.get(ev.alert_id, (None, None))
        payload = build_payload(snap, ev, action, news_ctx, filings_ctx)
        # quality grade is fixed at the first alert (what you knew then); later updates keep it
        if ev.alert_id not in self._quality:
            try:
                self._quality[ev.alert_id] = quality_grade(snap, news_ctx, filings_ctx)
            except Exception as exc:  # never block an alert
                log.warning("quality grade failed for %s: %r", snap["ticker"], exc)
                self._quality[ev.alert_id] = None
        payload["quality"] = self._quality.get(ev.alert_id)
        # Phase 4: why is it moving? (re-classified whenever the evidence is looked up again)
        if action in ("new", "escalate") or ev.alert_id not in self._catalyst:
            self._catalyst[ev.alert_id] = self._classify(snap, news_ctx, filings_ctx)
        payload["catalyst"] = self._catalyst[ev.alert_id]
        payload["scan_mode"] = self.mode
        if self.mode == "live":
            now = self.cal.now()
            payload["printed_at"] = now.isoformat()
            payload["lag_minutes"] = round((now - pd.Timestamp(snap["as_of"])).total_seconds() / 60, 1)
        if self.repo is not None:
            row = ev.to_row(payload)
            row["catalyst_status"] = (payload.get("catalyst") or {}).get("status", "NOT_ANALYSED")
            self.repo.upsert_alert(row)
            self.repo.insert_alert_update(ev.alert_id, snap["as_of"], snap["jump"]["score"],
                                          snap["price"]["ret_prev_close_pct"], action)
            if action in ("new", "escalate"):
                self._save_catalyst(ev.alert_id, payload.get("catalyst"))
        if self.mode == "live" and action == "new" and (payload.get("catalyst") or {}).get("status") in \
                ("NONE_FOUND", "LOW", "ERROR"):
            self._recheck[ev.alert_id] = {"snap": snap, "onset": onset, "payload": payload,
                                          "first": pd.Timestamp(snap["as_of"]), "done": set()}
        for sink in self.sinks:
            if action in ("new", "escalate") or isinstance(sink, JSONSink):
                try:
                    sink.send(payload)
                except Exception:  # pragma: no cover
                    log.exception("sink %s failed", type(sink).__name__)
        return payload if action in ("new", "escalate") else None


    # ------------------------------------------------------------------ Phase 4 helpers
    def _classify(self, snap: dict, news_ctx, filings_ctx) -> dict:
        try:
            return classify_catalyst(snap, news_ctx, filings_ctx, trade_date=str(snap.get("as_of", ""))[:10])
        except Exception as exc:  # the catalyst engine must never block an alert
            log.warning("catalyst classification failed for %s: %r", snap.get("ticker"), exc)
            return {"status": "ERROR", "error": repr(exc), "candidates": [], "description": None}

    def _save_catalyst(self, alert_id: str, cat: Optional[dict]) -> None:
        try:
            self.repo.replace_catalysts(alert_id, (cat or {}).get("candidates", []))
        except Exception as exc:
            log.warning("could not store catalysts for %s: %r", alert_id, exc)

    RECHECK_AT = (15, 30, 60)          # minutes after the first alert

    def recheck_catalysts(self, now: pd.Timestamp) -> List[dict]:
        """Companies often file 15-60 min AFTER the move started. Alerts without a (strong) catalyst are
        looked at again at +15/+30/+60 min using the filings/news stored since (no new web searches)."""
        out = []
        for aid, r in list(self._recheck.items()):
            age = (now - r["first"]).total_seconds() / 60
            due = [m for m in self.RECHECK_AT if age >= m and m not in r["done"]]
            if not due:
                if age > max(self.RECHECK_AT) + 5:
                    self._recheck.pop(aid, None)
                continue
            r["done"].update(due)
            snap = r["snap"]
            onset = r["onset"] or pd.Timestamp(snap["as_of"])
            news_ctx = filings_ctx = None
            try:
                if self.filings is not None:
                    filings_ctx = self.filings.filings_context(snap["ticker"], onset, now)
                if self.news is not None:
                    news_ctx = self.news.news_context(snap["ticker"], onset, now, search=False)
            except Exception as exc:
                log.warning("catalyst re-check lookup failed for %s: %r", snap["ticker"], exc)
                continue
            new = self._classify(snap, news_ctx, filings_ctx)
            old = self._catalyst.get(aid) or {}
            rank = {"HIGH": 3, "MEDIUM": 2, "LOW": 1}
            if rank.get(new.get("status"), 0) <= rank.get(old.get("status"), 0):
                continue
            self._catalyst[aid] = new
            p = dict(r["payload"])
            p["catalyst"], p["news"], p["filings"] = new, news_ctx or p.get("news"), filings_ctx or p.get("filings")
            p["catalyst_recheck"] = {"at": now.isoformat(), "minutes_after_alert": round(age)}
            r["payload"] = p
            if self.repo is not None:
                try:
                    self.repo.set_catalyst(aid, new.get("status"), p)
                    self._save_catalyst(aid, new)
                except Exception as exc:
                    log.warning("could not update catalyst for %s: %r", aid, exc)
            for sink in self.sinks:
                try:
                    if isinstance(sink, JSONSink):
                        sink.send(p)
                except Exception:  # pragma: no cover
                    log.exception("sink failed")
            lines = render_catalyst(new)
            print(f"\n🔎 CATALYST UPDATE [{now:%H:%M}] {snap['ticker']} "
                  f"({p.get('direction')}, alerted {r['first']:%H:%M}, +{round(age)} min)\n   " + "\n   ".join(lines))
            out.append({"alert_id": aid, "catalyst": new})
            if new.get("status") in ("HIGH", "MEDIUM"):
                self._recheck.pop(aid, None)
        return out


def _median_windows(dicts) -> Dict[int, Optional[float]]:
    dicts = list(dicts)
    out: Dict[int, Optional[float]] = {}
    for w in (dicts[0].keys() if dicts else []):
        vals = [d[w] for d in dicts if d.get(w) is not None]
        out[w] = float(np.median(vals)) if vals else None
    return out
