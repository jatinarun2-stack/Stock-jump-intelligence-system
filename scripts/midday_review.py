"""MID-DAY MARKET INTELLIGENCE REVIEW - "aaj market abhi tak kaisa chal raha hai?"

  python scripts/midday_review.py                 # now (Kite scanner database data/kite.db)
  python scripts/midday_review.py --big 3         # 'big mover' = 3% instead of 4%

Safe to run next to the running scanner, any time of the day:
  * reads data/kite.db read-only (scan health, alerts, catalysts) and data/kite_alerts/early_<date>.csv
  * ONE live-price request per 500 stocks to Kite (quote/ohlc API) - uses today's login token
  * writes only the report text to data/reports/midday_<date>_<HHMM>.txt
No orders, no buy/sell signals - a description of what happened so far.
"""
import _bootstrap  # noqa: F401
import argparse
import io
import os
import sqlite3
import sys
import time
from pathlib import Path

import pandas as pd

from app import midday as M
from app.config import load_config
from app.data.market.kite import INDEX_NAMES, IST, InstrumentMap, TokenStore
from app.scanner import load_universe

INDICES = ["NIFTY50", "NIFTY_BANK", "NIFTY_MIDCAP_100", "NIFTY_IT", "NIFTY_AUTO", "NIFTY_PHARMA", "NIFTY_FMCG",
           "NIFTY_METAL", "NIFTY_ENERGY", "NIFTY_REALTY", "NIFTY_PSU_BANK", "NIFTY_INFRA", "NIFTY_MEDIA"]

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
os.system("")     # Windows console: enable colours

OUT = io.StringIO()


def say(s: str = "", color: str = ""):
    codes = {"h": "\033[1;36m", "g": "\033[32m", "r": "\033[31m", "y": "\033[33m", "b": "\033[1m"}
    print(f"{codes.get(color, '')}{s}\033[0m" if color else s)
    OUT.write(s + "\n")


def head(title: str):
    say("")
    say("=" * 100, "h")
    say(f"  {title}", "h")
    say("=" * 100, "h")


def table(df: pd.DataFrame, rows: int = 40):
    if df is None or df.empty:
        say("   (kuch nahi)")
        return
    with pd.option_context("display.width", 200, "display.max_columns", 30, "display.max_colwidth", 40):
        for line in df.head(rows).to_string().splitlines():
            say("   " + line)


def pct(x, d=2):
    try:
        return f"{float(x):+.{d}f}%"
    except (TypeError, ValueError):
        return "-"


def kite_quotes(cfg, symbols):
    """ticker -> ohlc quote from Kite (None if not logged in)."""
    api_key = os.environ.get("KITE_API_KEY", "").strip()
    token = TokenStore(cfg.resolve_path(cfg.market_data.kite.token_file)).load()
    if not api_key or not token:
        return None, "Kite login nahi mila (pehle scanner_kite.ps1 chalao - woh roz login karta hai)."
    from kiteconnect import KiteConnect
    kite = KiteConnect(api_key=api_key, timeout=20)
    kite.set_access_token(token)
    now = pd.Timestamp.now(tz=IST)
    imap = InstrumentMap.load(kite, cfg.resolve_path("data"), now.date())
    sym = {t: imap.quote_symbol(t) for t in symbols}
    sym = {t: s for t, s in sym.items() if s}
    out, items = {}, list(sym.items())
    for i in range(0, len(items), 500):
        chunk = items[i:i + 500]
        for attempt in range(3):
            try:
                res = kite.ohlc([s for _, s in chunk])
                break
            except Exception as exc:
                if attempt == 2:
                    return (out or None), f"Kite price request fail: {exc}"
                time.sleep(1.5)
        for t, s in chunk:
            if s in res:
                out[t] = res[s]
        time.sleep(1.1)                       # quote API: 1 request / second
    return out, ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="data/kite.db")
    ap.add_argument("--big", type=float, default=4.0, help="%% day move that counts as a big mover")
    a = ap.parse_args()
    cfg = load_config()
    now = pd.Timestamp.now(tz=IST)
    day = now.date().isoformat()
    uni = load_universe(cfg)

    say(f"MID-DAY MARKET REVIEW  ·  {now:%d %b %Y  %H:%M}  ·  sirf jaankari - koi buy/sell signal nahi", "b")

    # ------------------------------------------------------------------ live prices
    quotes, msg = kite_quotes(cfg, list(uni["ticker"]) + INDICES)
    if msg:
        say(f"   ! {msg}", "y")
    quotes = quotes or {}
    m = M.stock_moves({t: q for t, q in quotes.items() if t not in INDEX_NAMES}, uni)
    ltp = dict(zip(m["ticker"], m["ltp"])) if not m.empty else {}

    # ------------------------------------------------------------------ 1. market pulse
    head("1. MARKET ABHI TAK")
    nifty = M.index_row(quotes.get("NIFTY50"))
    b = M.breadth(m)
    if b.get("n"):
        say(f"   Mood: {M.mood(b, nifty['day_pct'] if nifty else None)}", "b")
        say("")
        rows = []
        for ix in INDICES:
            r = M.index_row(quotes.get(ix))
            if r:
                pos = "high ke paas" if r["range_pos"] >= 0.8 else "low ke paas" if r["range_pos"] <= 0.2 else "beech mein"
                rows.append({"index": INDEX_NAMES[ix], "level": round(r["ltp"], 1), "day": pct(r["day_pct"]),
                             "open se": pct(r["from_open_pct"]), "din ki range mein": pos})
        table(pd.DataFrame(rows).set_index("index") if rows else None)
        say("")
        say(f"   Breadth ({b['n']} stocks): upar {b['adv']}  ·  neeche {b['dec']}  ·  flat {b['flat']}"
            f"   → {b['adv_pct']:.0f}% stocks upar", "g" if b["adv_pct"] >= 55 else "r" if b["adv_pct"] <= 45 else "")
        say(f"   Median stock {pct(b['median'])}  ·  +2% se zyada: {b['up2']}  ·  -2% se zyada: {b['dn2']}"
            f"  ·  +5%: {b['up5']}  ·  -5%: {b['dn5']}")
        say(f"   Din ke high ke paas: {b['near_high']} stocks  ·  din ke low ke paas: {b['near_low']} stocks"
            f"  ·  open se upar: {b['rising_from_open']}/{b['n']}")
        say("")
        say("   Sab se zyada upar:", "g")
        table(m.nlargest(8, "day_pct")[["ticker", "sector", "ltp", "day_pct", "from_open_pct"]]
              .round(2).set_index("ticker"))
        say("   Sab se zyada neeche:", "r")
        table(m.nsmallest(8, "day_pct")[["ticker", "sector", "ltp", "day_pct", "from_open_pct"]]
              .round(2).set_index("ticker"))

        head("2. SECTORS (median move of our universe stocks)")
        table(M.sector_table(m))
    else:
        say("   Live prices nahi mile - market section skip.", "y")

    # ------------------------------------------------------------------ database (read-only)
    dbp = cfg.resolve_path(a.db)
    if not Path(dbp).exists():
        say(f"\n   ! {dbp} nahi mila - scanner aaj chala?", "y")
        return save(cfg, now)
    con = sqlite3.connect(Path(dbp).resolve().as_uri() + "?mode=ro", uri=True, timeout=20)
    q = lambda sql, p=(): pd.read_sql_query(sql, con, params=p)      # noqa: E731
    runs = q("SELECT as_of, duration_ms, errors FROM scan_runs WHERE as_of LIKE ?", (day + "%",))
    alerts = q("SELECT alert_id, ticker, direction, first_detected, catalyst_status, payload FROM alerts "
               "WHERE trade_date = ? ORDER BY first_detected", (day,))
    fr = q("SELECT alert_id, return_pct FROM alert_updates WHERE action='new' AND alert_id LIKE ?",
           (f"%-{day.replace('-', '')}-%",))
    det = q("SELECT ticker, status FROM detections WHERE as_of LIKE ?", (day + "%",))
    news_n = q("SELECT COUNT(*) n FROM news WHERE published_ts LIKE ?", (day + "%",))["n"].iloc[0]
    fil_n = q("SELECT COUNT(*) n FROM filings WHERE published_ts LIKE ?", (day + "%",))["n"].iloc[0]
    con.close()

    # ------------------------------------------------------------------ 3. scanner health
    head("3. SCANNER KI SEHAT")
    h = M.scan_health(runs, now)
    if not h["scans"]:
        say("   Aaj abhi tak koi scan nahi hua.", "y")
    else:
        age = h["age_min"].total_seconds() / 60
        alive = age <= 3 or now.time() > pd.Timestamp("15:31").time()
        say(f"   Scans: {h['scans']}  ·  aakhri scan {h['last']:%H:%M} "
            f"({'chal raha hai' if alive else f'{age:.0f} min se koi scan nahi - scanner window dekho!'})",
            "g" if alive else "r")
        say(f"   Chhoote minutes: {len(h['missing'])}" + (f" ({', '.join(h['missing'][:12])})" if h["missing"] else "")
            + f"  ·  DATA STALE: {h['stale']}", "g" if len(h["missing"]) <= 3 and not h["stale"] else "y")
        say(f"   Speed: median {h['median_s']} s  ·  90% scans {h['p90_s']} s ke andar  ·  60 s se lambe: {h['slow']}",
            "g" if h["median_s"] <= 20 else "y")
        bh = h["by_hour"].rename(columns={"count": "scans", "median": "median_s", "max": "max_s"})
        bh.index = [f"{i:02d}:00" for i in bh.index]
        table(bh)

    # ------------------------------------------------------------------ 4. alerts so far
    head("4. ALERTS ABHI TAK - alert ke baad move chala ya wapas aaya?")
    say(f"   (after_alert_% = alert wale price se ab tak, alert ki direction mein. + = move chalta raha)")
    f = M.alert_followthrough(alerts, dict(zip(fr["alert_id"], fr["return_pct"])), ltp) if not alerts.empty else pd.DataFrame()
    if f.empty:
        say("   Aaj abhi tak koi alert nahi.")
    else:
        s = M.summary(f)
        up, dn = int((f["dir"] == "UP").sum()), int((f["dir"] == "DN").sum())
        say(f"   Alerts: {len(f)} (UP {up} · DOWN {dn})")
        if s["n"]:
            say(f"   Move chalta raha: {s['cont']}/{s['n']} ({s['cont_pct']}%)  ·  median {pct(s['median'])}"
                f"  ·  average {pct(s['mean'])}", "g" if s["median"] > 0 else "r")
            f["time_bucket"] = f["time"].map(M.time_bucket)
            say("\n   Catalyst ke hisaab se:", "b")
            table(M.group_stats(f, "catalyst"))
            say("\n   Time ke hisaab se:", "b")
            table(M.group_stats(f, "time_bucket"))
            say("\n   Direction:", "b")
            table(M.group_stats(f, "dir"))
            cols = ["time", "ticker", "dir", "move_at_alert_%", "after_alert_%", "day_%_now", "catalyst_text"]
            say("\n   Sab se achha chale (alert ke baad):", "g")
            table(f.nlargest(6, "after_alert_%")[cols].set_index("time"))
            say("   Sab se zyada wapas aaye:", "r")
            table(f.nsmallest(6, "after_alert_%")[cols].set_index("time"))
        hm = f[f["catalyst"] == "HIGH/MED"]
        if not hm.empty:
            say("\n   Aaj ke HIGH/MED catalyst alerts:", "b")
            table(hm[["time", "ticker", "dir", "after_alert_%", "catalyst_text"]].set_index("time"), rows=30)
    say(f"\n   Aaj ki news: {news_n} articles  ·  NSE filings: {fil_n}")

    # ------------------------------------------------------------------ 5. early warnings
    head("5. EARLY WARNINGS (⚡) ABHI TAK")
    ef = cfg.resolve_path(f"data/kite_alerts/early_{day}.csv")
    if Path(ef).exists() and ltp:
        e = M.early_followthrough(pd.read_csv(ef), ltp)
        v = e["after_%"].dropna()
        if len(v):
            say(f"   Warnings: {len(e)}  ·  move chalta raha: {(v > 0).sum()}/{len(v)} ({(v > 0).mean() * 100:.0f}%)"
                f"  ·  median {pct(v.median())}")
            al = set(f["ticker"]) if not f.empty else set()
            say(f"   Inme se baad mein full alert bhi bana: {e['ticker'].isin(al).sum()}")
        else:
            say("   Warnings hain, par abhi ka price nahi mila.")
    else:
        say("   Aaj ki early warning file nahi mili (ya live prices nahi).")

    # ------------------------------------------------------------------ 6. missed movers
    head(f"6. BADE MOVERS (±{a.big:g}% ya zyada) JINPE ALERT NAHI BANA")
    rank = {"alert": 3, "candidate": 2, "market_wide": 1}
    best = {}
    for t, st_ in det.itertuples(index=False):
        if rank.get(st_, 0) > rank.get(best.get(t), 0):
            best[t] = st_
    mm = M.missed_movers(m, set(alerts["ticker"]) if not alerts.empty else set(), best, a.big)
    if mm.empty:
        say("   Koi nahi - saare bade movers pe alert bana (ya koi bada mover nahi).", "g")
    else:
        table(mm[["ticker", "sector", "day_pct", "from_open_pct", "scanner_status"]].round(2).set_index("ticker"), rows=15)
        say("   (candidate = scanner ne dekha par alert threshold paar nahi hua; market_wide = poora market/sector "
            "hil raha tha)")
    save(cfg, now)


def save(cfg, now):
    out = cfg.resolve_path(f"data/reports/midday_{now:%Y-%m-%d_%H%M}.txt")
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(OUT.getvalue(), encoding="utf-8")
    say(f"\nSaved: {out}")


if __name__ == "__main__":
    main()
