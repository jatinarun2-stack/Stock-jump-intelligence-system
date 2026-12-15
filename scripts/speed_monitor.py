"""Live scan-speed chart for both scanners - opens in the browser and refreshes itself.

  python scripts/speed_monitor.py              # today, refresh every 20 s
  python scripts/speed_monitor.py --date 2026-10-15

Read-only: opens the databases in read-only mode, writes one HTML file
(data/reports/speed_live.html). Uses almost no CPU, so it never slows the scanners.
"""
import argparse
import html
import os
import sqlite3
import statistics
import sys
import time
import webbrowser
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCANNERS = [("Kite", ROOT / "data" / "kite.db", "#2f81f7"), ("Yahoo", ROOT / "data" / "stock_intel.db", "#e3863b")]
OUT = ROOT / "data" / "reports" / "speed_live.html"
LIMIT_S = 60          # a scan must finish inside its minute
OPEN_M, CLOSE_M = 9 * 60 + 15, 15 * 60 + 30


def low_priority():
    try:
        if os.name == "nt":
            import ctypes
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x00004000)
        else:
            os.nice(10)
    except Exception:
        pass


def load(db: Path, day: str):
    """[(minute_of_day, seconds, n_alerts, stale, started_at)] for that day's scans."""
    if not db.exists():
        return []
    try:
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5)
        rows = con.execute("SELECT as_of, duration_ms, n_alerts, errors, started_at FROM scan_runs "
                           "WHERE as_of LIKE ? ORDER BY as_of", (day + "%",)).fetchall()
        con.close()
    except sqlite3.Error:
        return []
    out = {}
    for as_of, ms, n, err, started in rows:
        if ms is None:
            continue
        hh, mm = int(as_of[11:13]), int(as_of[14:16])
        out[hh * 60 + mm] = (hh * 60 + mm, ms / 1000.0, n or 0, bool(err and "STALE" in err), started)
    return sorted(out.values())


def stats(rows, now_m):
    if not rows:
        return None
    last = rows[-1]
    recent = [r[1] for r in rows if r[0] >= now_m - 15] or [last[1]]
    return {"last_t": f"{last[0] // 60:02d}:{last[0] % 60:02d}", "last_s": last[1],
            "med15": statistics.median(recent), "med_day": statistics.median(r[1] for r in rows),
            "slow": sum(r[1] > LIMIT_S for r in rows), "stale": sum(r[3] for r in rows),
            "alerts": sum(r[2] for r in rows), "n": len(rows), "behind": now_m - last[0]}


def colour(sec):
    return "ok" if sec < 20 else ("warn" if sec < 45 else "bad")


def chart(series, ymax):
    W, H, L, R, T, B = 1100, 380, 48, 16, 14, 30
    pw, ph = W - L - R, H - T - B
    x = lambda m: L + (m - OPEN_M) / (CLOSE_M - OPEN_M) * pw
    y = lambda s: T + ph - min(s, ymax) / ymax * ph
    g = []
    for s in range(0, int(ymax) + 1, 10 if ymax <= 80 else 20):
        g.append(f'<line x1="{L}" x2="{W - R}" y1="{y(s):.1f}" y2="{y(s):.1f}" class="grid"/>'
                 f'<text x="{L - 6}" y="{y(s) + 4:.1f}" class="ax" text-anchor="end">{s}s</text>')
    for h in range(10, 16):
        g.append(f'<line x1="{x(h * 60):.1f}" x2="{x(h * 60):.1f}" y1="{T}" y2="{T + ph}" class="grid"/>'
                 f'<text x="{x(h * 60):.1f}" y="{H - 8}" class="ax" text-anchor="middle">{h}:00</text>')
    g.append(f'<line x1="{L}" x2="{W - R}" y1="{y(LIMIT_S):.1f}" y2="{y(LIMIT_S):.1f}" class="limit"/>'
             f'<text x="{W - R - 4}" y="{y(LIMIT_S) - 5:.1f}" class="lim" text-anchor="end">60 s limit - '
             f'above this, minutes get skipped</text>')
    for name, rows, col in series:
        pts, segs, prev = [], [], None
        for m, s, *_ in rows:
            if prev is not None and m - prev > 3 and pts:
                segs.append(pts)
                pts = []
            pts.append(f"{x(m):.1f},{y(s):.1f}")
            prev = m
        if pts:
            segs.append(pts)
        for p in segs:
            g.append(f'<polyline points="{" ".join(p)}" fill="none" stroke="{col}" stroke-width="1.8" '
                     f'stroke-linejoin="round"/>')
        last_lab = -99
        for m, s, n, stale, _ in rows:
            if stale:
                g.append(f'<circle cx="{x(m):.1f}" cy="{y(s):.1f}" r="3.5" fill="none" stroke="#f85149"/>')
            if s > ymax and m - last_lab >= 20:          # label off-scale spikes, not overlapping
                last_lab = m
                g.append(f'<text x="{x(m):.1f}" y="{T + 10}" class="lim" text-anchor="middle">{s:.0f}s</text>')
    return f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="scan seconds per minute">{"".join(g)}</svg>'


def render(day, refresh):
    now = datetime.now(IST)
    now_m = now.hour * 60 + now.minute if day == now.strftime("%Y-%m-%d") else CLOSE_M
    data = [(n, load(db, day), col) for n, db, col in SCANNERS]
    allv = [r[1] for _, rows, _ in data for r in rows]
    ymax = max(70.0, min(150.0, (statistics.quantiles(allv, n=50)[-1] * 1.15) if len(allv) > 50 else 70.0))
    cards = []
    for name, rows, col in data:
        st = stats(rows, now_m)
        if st is None:
            cards.append(f'<div class="card"><div class="h"><span class="dot" style="background:{col}"></span>'
                         f'Scanner {name}</div><div class="big muted">no scans {html.escape(day)}</div></div>')
            continue
        live = day == now.strftime("%Y-%m-%d") and OPEN_M <= now_m <= CLOSE_M
        beh = (f'<span class="{"bad" if st["behind"] > 3 else "ok"}">{st["behind"]} min behind clock</span>'
               if live else "market closed")
        cards.append(
            f'<div class="card"><div class="h"><span class="dot" style="background:{col}"></span>Scanner {name}'
            f'<span class="sub">last scan {st["last_t"]} · {beh}</span></div>'
            f'<div class="row"><div><div class="big {colour(st["last_s"])}">{st["last_s"]:.1f}s</div>'
            f'<div class="lbl">last scan</div></div>'
            f'<div><div class="big {colour(st["med15"])}">{st["med15"]:.1f}s</div><div class="lbl">median, last 15 min</div></div>'
            f'<div><div class="big">{st["med_day"]:.1f}s</div><div class="lbl">median today</div></div>'
            f'<div><div class="big {"bad" if st["slow"] else "ok"}">{st["slow"]}</div><div class="lbl">scans &gt; 60 s</div></div>'
            f'<div><div class="big {"bad" if st["stale"] else "ok"}">{st["stale"]}</div><div class="lbl">data-stale minutes</div></div>'
            f'<div><div class="big">{st["alerts"]}</div><div class="lbl">alerts</div></div></div></div>')
    legend = " ".join(f'<span class="leg"><span class="dot" style="background:{c}"></span>{n}</span>'
                      for n, _, c in data)
    return f"""<!doctype html><html><head><meta charset="utf-8">
<meta http-equiv="refresh" content="{refresh}"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Scan Speed</title><style>
body{{margin:0;background:#0d1117;color:#e6edf3;font:14px/1.4 Segoe UI,system-ui,sans-serif;padding:16px 20px}}
h1{{font-size:18px;margin:0 0 4px}} .muted,.sub,.lbl,.ax,.note{{color:#8b949e}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:12px;margin:12px 0}}
.card{{background:#161b22;border:1px solid #30363d;border-radius:8px;padding:12px 14px}}
.h{{font-weight:600;display:flex;align-items:center;gap:8px}} .sub{{font-weight:400;margin-left:auto;font-size:12px}}
.row{{display:grid;grid-template-columns:repeat(6,1fr);gap:6px;margin-top:8px}}
.big{{font-size:22px;font-weight:600;font-variant-numeric:tabular-nums}} .lbl{{font-size:11px}}
.ok{{color:#3fb950}} .warn{{color:#d29922}} .bad{{color:#f85149}}
.dot{{display:inline-block;width:10px;height:10px;border-radius:50%}} .leg{{margin-right:14px;display:inline-flex;gap:6px;align-items:center}}
.chart{{background:#161b22;border:1px solid #30363d;border-radius:8px;padding:10px}}
svg{{width:100%;height:auto}} .grid{{stroke:#21262d}} .ax{{fill:#8b949e;font-size:11px}}
.limit{{stroke:#f85149;stroke-dasharray:5 4}} .lim{{fill:#f85149;font-size:11px}} .note{{font-size:12px;margin-top:8px}}
</style></head><body>
<h1>Scan speed - {html.escape(day)}</h1>
<div class="muted">updated {now:%H:%M:%S} · refreshes every {refresh} s · green &lt; 20 s, yellow &lt; 45 s, red slower</div>
<div class="cards">{"".join(cards)}</div>
<div class="chart"><div>{legend}<span class="leg"><span class="dot" style="border:1px solid #f85149"></span>data stale</span></div>
{chart(data, ymax)}</div>
<div class="note">Seconds each 1-minute scan took. Normal: Kite 5-15 s, Yahoo 20-35 s. A sudden step up for both
usually means the laptop slowed down (charger out, battery saver, another heavy app).</div>
</body></html>"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=datetime.now(IST).strftime("%Y-%m-%d"))
    ap.add_argument("--refresh", type=int, default=20)
    ap.add_argument("--once", action="store_true", help="write the page once and exit")
    a = ap.parse_args()
    low_priority()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    opened = False
    while True:
        tmp = OUT.with_suffix(".tmp")
        tmp.write_text(render(a.date, a.refresh), encoding="utf-8")
        os.replace(tmp, OUT)
        if not opened and not a.once:
            webbrowser.open(OUT.as_uri())
            print(f"speed chart: {OUT}  (keep this window open; Ctrl+C to stop)")
            opened = True
        if a.once:
            print(OUT)
            return
        time.sleep(a.refresh)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
