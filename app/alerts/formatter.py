"""Alert payload (JSON, evidence-first) and terminal rendering.

Phase 1 never infers WHY a stock moved. The catalyst block says
NOT_ANALYSED until Phases 2–4 add evidence.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

from app.database.repository import _clean

DISCLAIMERS = [
    "Information/research tool only; not investment advice; no buy/sell signal is generated.",
    "Return decomposition is a statistical attribution (beta model), not a catalyst.",
]


def _fmt_money(x: Optional[float]) -> str:
    return "n/a" if x is None else f"₹{x:,.2f}"


def build_payload(snap: Dict, event, action: str, news: Optional[Dict] = None,
                  filings: Optional[Dict] = None) -> Dict:
    pm, vm, dec, js = snap["price"], snap["volume"], snap["decomposition"], snap["jump"]
    src = snap.get("data_source", "unknown")
    ts = pm["last_bar_ts"]
    evidence: List[Dict] = [
        {"claim": f"Last traded price {pm['price']:.2f}, {pm['ret_prev_close_pct']:+.2f}% vs previous close "
                  f"{pm['prev_close']:.2f}", "source": src, "source_type": "market_data", "timestamp": ts},
        {"claim": f"Most abnormal move: {pm['move_pct']:+.2f}% over "
                  f"{'the day' if pm['anchor'] == 'day' else 'the last ' + pm['anchor']} (return z {pm['day_z']:+.2f} day, "
                  f"max window z {max((abs(z) for z in pm['window_z'].values() if z is not None), default=0):.1f})",
         "source": src, "source_type": "derived_statistic", "timestamp": ts},
        {"claim": f"Cumulative volume {vm['cum_volume']:,.0f} = {vm['volume_multiple']:.1f}× typical for this "
                  f"time of day ({vm['method']} profile)", "source": src, "source_type": "market_data", "timestamp": ts},
    ]
    if dec.get("market_ret_pct") is not None:
        evidence.append({"claim": f"Benchmark {dec['market_ret_pct']:+.2f}% ({dec['market_source']})",
                         "source": src, "source_type": "market_data", "timestamp": ts})
    if dec.get("sector_ret_pct") is not None:
        evidence.append({"claim": f"Sector {dec['sector_ret_pct']:+.2f}% ({dec['sector_source']})",
                         "source": src, "source_type": "market_data", "timestamp": ts})

    payload = {
        "alert_id": event.alert_id, "action": action, "as_of": snap["as_of"],
        "ticker": snap["ticker"], "name": snap.get("name"), "exchange": snap.get("exchange", "NSE"),
        "sector": snap.get("sector"),
        "price": pm["price"], "prev_close": pm["prev_close"], "return_pct": pm["ret_prev_close_pct"],
        "abnormal_move_pct": pm["move_pct"], "abnormal_move_anchor": pm["anchor"],
        "company_specific_move_pct": snap.get("company_move_pct"),
        "direction": "UP" if event.direction > 0 else "DOWN",
        "intraday_high": pm["day_high"], "intraday_low": pm["day_low"], "day_open": pm["day_open"],
        "gap_pct": pm["gap_pct"], "vwap": pm["vwap"], "dist_vwap_pct": pm["dist_vwap_pct"],
        "dist_high_pct": pm["dist_high_pct"],
        "window_returns_pct": pm["window_returns_pct"], "window_z": pm["window_z"],
        "return_zscore": pm["day_z"], "atr_move": pm["atr_move"], "atr": (snap.get("daily") or {}).get("atr"),
        "volume_multiple": vm["volume_multiple"], "volume_z": vm["volume_z"],
        "effective_volume_multiple": snap.get("effective_volume_multiple"),
        "recent_volume_multiple": vm["recent_multiple"], "recent_volume_multiples": vm["recent_multiples"],
        "volume_method": vm["method"],
        "market_cap_cr": snap.get("market_cap_cr"), "adv_value_cr": snap["daily"]["adv_value_cr"],
        "jump_score": js["score"], "jump_components": js["components"], "missing_components": js["missing"],
        "triggers": snap["gate"]["triggers"],
        "decomposition": dec,
        "classification": {"company_specific": dec["share_company"], "sector": dec["share_sector"],
                           "market": dec["share_market"], "method": "beta decomposition (statistical)"},
        "timing": {"price_onset": snap.get("price_onset"), "volume_onset": snap.get("volume_onset"),
                   "first_detected": event.first_detected, "last_updated": event.last_updated,
                   "n_updates": event.n_updates},
        "catalyst": {"status": "NOT_ANALYSED", "category": None, "description": None, "confidence": None,
                     "note": "Catalyst classification arrives in Phase 4. No reason is inferred."},
        "news": news or {"status": "NOT_SEARCHED", "events": []},
        "filings": filings or {"status": "NOT_SEARCHED", "filings": [], "deals": []},
        "evidence": evidence + [
            {"claim": f"News ({e['timing_text']}): \"{e['headline']}\" - {', '.join(e['sources'][:3])}"
                      + (f" +{e['n_sources'] - 3} more" if e['n_sources'] > 3 else ""),
             "source": e["sources"][0] if e["sources"] else "news", "source_type": "news_media",
             "source_tier": e["best_tier"], "url": e["urls"][0] if e["urls"] else None,
             "timestamp": e["first_published"], "relevance": "unclassified (Phase 4)"}
            for e in (news or {}).get("events", [])] + [
            {"claim": f"Exchange filing ({f['timing_text']}): {f['subject']} - {f['description'][:160]}",
             "source": f["exchange"], "source_type": "exchange_filing", "source_tier": 1, "url": f["url"],
             "timestamp": f["published"], "relevance": "unclassified (Phase 4)"}
            for f in (filings or {}).get("filings", [])] + [
            {"claim": f"{d['kind'].title()} deal {d['trade_date']}: {d['client']} {d['side']} "
                      f"{d['quantity']:,.0f} shares @ ₹{d['price']:,.2f} (₹{d['value_cr']:,.1f} Cr)",
             "source": "NSE", "source_type": "exchange_deal_file", "source_tier": 1, "url": None,
             "timestamp": d["trade_date"], "relevance": "unclassified (Phase 4)"}
            for d in (filings or {}).get("deals", [])],
        "disclaimers": DISCLAIMERS,
    }
    return _clean(payload)


from app.detection.quality import render_history, render_quality  # noqa: E402,F401
from app.intelligence.catalyst import render_catalyst  # noqa: E402


def render_terminal(p: Dict) -> str:
    arrow = "▲" if p["direction"] == "UP" else "▼"
    head = {"new": "🚨 UNUSUAL STOCK MOVE", "escalate": "⏫ MOVE EXTENDING"}.get(p["action"], "UPDATE")
    day = p.get("return_pct")
    if day is not None and p.get("abnormal_move_anchor") not in (None, "day"):
        if p["direction"] == "UP" and day < 0:
            head += f"  (BOUNCE - stock still {day:+.1f}% on the day)"
        elif p["direction"] != "UP" and day > 0:
            head += f"  (PULLBACK - stock still {day:+.1f}% on the day)"
    if p.get("scan_mode") == "catchup":
        head = f"[CATCH-UP · happened at {pd.Timestamp(p['as_of']):%H:%M}] " + head
    elif p.get("printed_at"):
        head = (f"[{pd.Timestamp(p['printed_at']):%H:%M:%S} · data to {pd.Timestamp(p['as_of']):%H:%M}"
                f" · lag {p.get('lag_minutes', 0):.1f} min] " + head)
    w = p["window_returns_pct"]
    wr = "  ".join(f"{k}m {v:+.2f}%" for k, v in w.items() if v is not None)
    d = p["decomposition"]
    t = p["timing"]
    fmt_t = lambda x: pd.Timestamp(x).strftime("%H:%M") if x else "n/a"  # noqa: E731
    lines = [
        "═" * 64,
        f"{head}   [{p['alert_id']}]",
        f"{p.get('name') or p['ticker']}  ({p['exchange']}: {p['ticker']})   sector: {p.get('sector') or 'n/a'}",
        "─" * 64,
        f"Price: {_fmt_money(p['price'])}   Day: {p['return_pct']:+.2f}% vs prev close {_fmt_money(p['prev_close'])}",
        f"Abnormal move: {arrow} {p['abnormal_move_pct']:+.2f}% "
        f"({'since previous close' if p['abnormal_move_anchor'] == 'day' else 'in last ' + p['abnormal_move_anchor']})",
        f"Day range: {_fmt_money(p['intraday_low'])} – {_fmt_money(p['intraday_high'])}   Gap: {p['gap_pct']:+.2f}%   "
        f"vs VWAP: {p['dist_vwap_pct']:+.2f}%",
        *_window_lines(p),
        *_atr_lines(p),
        f"Volume: {p['volume_multiple']:.1f}× normal for time of day (cumulative, z {p['volume_z']:+.1f}); "
        f"recent {' / '.join(f'{k}m {v:.1f}×' for k, v in (p['recent_volume_multiples'] or {}).items() if v is not None)}"
        f"  [{p['volume_method']} profile]",
        f"Return z-score: {p['return_zscore']:+.2f}   ATR move: {p['atr_move']:+.2f}   Jump Score: {p['jump_score']:.0f}/100"
        + (f"  (missing: {', '.join(p['missing_components'])})" if p["missing_components"] else ""),
        f"Market: {_pct(d.get('market_ret_pct'))}   Sector: {_pct(d.get('sector_ret_pct'))} ({d.get('sector_source')})   "
        f"Excess vs sector: {_pct(d.get('excess_vs_sector_pct'))}",
        f"Attribution (statistical): company {p['classification']['company_specific']:.0%} · "
        f"sector {p['classification']['sector']:.0%} · market {p['classification']['market']:.0%}",
        f"Timing: price onset {fmt_t(t['price_onset'])} · volume onset {fmt_t(t['volume_onset'])} · "
        f"detected {fmt_t(t['first_detected'])}",
        f"Triggers: {'; '.join(p['triggers'])}",
    ]
    q = render_history(p)          # replaced the A/B/C grade line (no edge in the 43-day back-test)
    if q:
        lines.append(q)
    lines += _filing_lines(p.get("filings") or {})
    lines += _news_lines(p.get("news") or {})
    lines += render_catalyst(p.get("catalyst")) + ["═" * 64]
    return "\n".join(lines)


def _filing_lines(fl: Dict) -> list:
    st = fl.get("status")
    if st in (None, "NOT_SEARCHED"):
        return []
    if st == "ERROR":
        return [f"Exchange filings: lookup failed ({fl.get('error', '')[:80]})"]
    if st == "NONE_FOUND":
        return ["Exchange filings: none for this company in the window (and no recent bulk/block deals)"]
    out = ["Exchange filings (NSE - primary source; NOT yet judged as the cause):"]
    for f in fl.get("filings", [])[:5]:
        t = pd.Timestamp(f["published"]).strftime("%d-%b %H:%M")
        desc = f["description"] if len(f["description"]) <= 110 else f["description"][:109] + "…"
        out.append(f"  • {t}  [{f['timing_text']}]  {f['subject']}")
        out.append(f"      {desc}")
    for d in fl.get("deals", [])[:4]:
        out.append(f"  • {d['kind'].upper()} DEAL {d['trade_date']}: {d['client'][:40]} {d['side']} "
                   f"{d['quantity']:,.0f} sh @ ₹{d['price']:,.2f} (₹{d['value_cr']:,.1f} Cr)")
    return out


def _news_lines(n: Dict) -> list:
    st = n.get("status")
    if st in (None, "NOT_SEARCHED"):
        return []
    if st == "ERROR":
        return [f"News: lookup failed ({n.get('error', '')[:80]})"]
    if st == "NONE_FOUND":
        provs = ", ".join(f"{k}: {v}" for k, v in (n.get("providers") or {}).items())
        return [f"News: nothing found mentioning this company in the search window ({provs or 'stored feeds only'})"]
    out = ["News found (related - NOT yet judged as the cause):"]
    for e in n.get("events", [])[:5]:
        t = pd.Timestamp(e["first_published"]).strftime("%d-%b %H:%M")
        more = f" (+{e['n_sources'] - 1} more source{'s' if e['n_sources'] > 2 else ''})" if e["n_sources"] > 1 else ""
        hl = e["headline"] if len(e["headline"]) <= 90 else e["headline"][:89] + "…"
        out.append(f"  • {t}  [{e['timing_text']}]  T{e['best_tier']} {e['sources'][0]}{more}")
        out.append(f"      {hl}")
    return out


# --------------------------------------------------------------------------- visual blocks
GREEN, RED, DIM, BOLD, RESET = "\033[32m", "\033[31m", "\033[2m", "\033[1m", "\033[0m"
BAR_WIDTH = 12


def _col(txt: str, up: bool) -> str:
    return f"{GREEN if up else RED}{txt}{RESET}"


def _wins(p: Dict):
    out = []
    for k, v in (p.get("window_returns_pct") or {}).items():
        try:
            out.append((int(k), float(v)))
        except (TypeError, ValueError):
            continue
    return sorted(out)


def _trend_word(w) -> str:
    """Plain-language read of the windows: short (<=15 min) vs longer (30-60 min)."""
    short = [v for k, v in w if k <= 15]
    long_ = [v for k, v in w if k >= 30]
    s = max(short, key=abs) if short else 0.0
    l_ = max(long_, key=abs) if long_ else 0.0
    if abs(s) < 0.3 and abs(l_) < 0.3:
        return "FLAT - no clear direction in the last hour"
    if s >= 0.3 and l_ >= 0.3:
        return _col("RISING - up in the short AND longer windows", True)
    if s <= -0.3 and l_ <= -0.3:
        return _col("FALLING - down in the short AND longer windows", False)
    if s >= 0.3 and l_ <= -0.3:
        return _col("TURNING UP - rising now after a fall (bounce?)", True)
    if s <= -0.3 and l_ >= 0.3:
        return _col("TURNING DOWN - falling now after a rise (pullback?)", False)
    if abs(s) >= 0.3:
        return _col(f"{'RISING' if s > 0 else 'FALLING'} in the last few minutes", s > 0)
    return _col(f"{'UP' if l_ > 0 else 'DOWN'} over the hour, quiet now", l_ > 0)


def _window_lines(p: Dict) -> List[str]:
    """Move per time window as a bar centred on zero: red to the left = falling, green to the right =
    rising. Bar length = size of the move (full bar = the largest window move shown)."""
    w = _wins(p)
    if not w:
        return []
    # fixed scale so a 0.2% wiggle never looks like a big move: full bar = 2% (or the biggest move if larger)
    biggest = max(2.0, max(abs(v) for _, v in w))
    lines = [f"Move by time window (left/red = falling, right/green = rising; full bar = {biggest:.1f}%):"]
    for k, v in w:
        n = max(1, round(abs(v) / biggest * BAR_WIDTH)) if abs(v) >= 0.05 else 0
        bar = "█" * n
        left = (_col(bar.rjust(BAR_WIDTH), False) if v < 0 else " " * BAR_WIDTH)
        right = (_col(bar.ljust(BAR_WIDTH), True) if v > 0 else " " * BAR_WIDTH)
        arrow = "▲" if v > 0.05 else "▼" if v < -0.05 else "•"
        lines.append(f"  {k:>3}m {arrow} {v:+6.2f}%  {left}│{right}")
    lines.append(f"  Trend: {_trend_word(w)}")
    return lines


def _atr_lines(p: Dict) -> List[str]:
    atr, price = p.get("atr"), p.get("price")
    if not atr or not price or atr <= 0:
        return [f"ATR move: {p.get('atr_move', 0):+.2f} ATR (ATR value n/a)"] if p.get("atr_move") is not None else []
    pc, hi, lo = p.get("prev_close"), p.get("intraday_high"), p.get("intraday_low")
    move_atr = (price - pc) / atr if pc else p.get("atr_move")
    rng = (hi - lo) / atr if hi and lo else None
    used = f" · today's range {rng:.1f} ATR" + (" (bigger than a normal full day)" if rng and rng > 1 else "") \
        if rng is not None else ""
    return [f"ATR (14 days): {_fmt_money(atr)} = {atr / price * 100:.1f}% of price · move so far "
            f"{move_atr:+.1f} ATR{used}",
            f"  1 ATR from here: {_col('▲ ' + _fmt_money(price + atr), True)}   "
            f"{_col('▼ ' + _fmt_money(price - atr), False)}   "
            f"½ ATR: ▲ {_fmt_money(price + atr / 2)} / ▼ {_fmt_money(price - atr / 2)}"]


def _pct(x):
    return "n/a" if x is None else f"{x:+.2f}%"


class TerminalSink:
    def __init__(self, printer=print):
        self.printer = printer

    def send(self, payload: Dict) -> None:
        self.printer(render_terminal(payload))


class JSONSink:
    def __init__(self, directory: str | Path):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)

    def send(self, payload: Dict) -> None:
        """Write the alert as UTF-8 JSON (₹ and other symbols need UTF-8; Windows' default code page
        cannot encode them). Written to a temp file first and then swapped in, so a crash can never leave
        a half-written/empty file. An unreadable old file is kept aside as *.corrupt and history restarts."""
        path = self.dir / f"{payload['alert_id']}.json"
        history = []
        if path.exists():
            try:
                history = json.loads(path.read_text(encoding="utf-8")).get("history", [])
            except (ValueError, UnicodeDecodeError, OSError):
                try:
                    path.replace(path.with_suffix(".json.corrupt"))
                except OSError:
                    pass
        history.append({"as_of": payload["as_of"], "action": payload["action"],
                        "jump_score": payload["jump_score"], "return_pct": payload["return_pct"]})
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({**payload, "history": history}, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
