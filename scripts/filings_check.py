"""Phase 3 tools - NSE filings and bulk/block deals.

  python scripts/filings_check.py --probe              # do the NSE feeds work from this PC?
  python scripts/filings_check.py --latest             # fetch now; show recent filings for universe companies
  python scripts/filings_check.py --deals              # fetch today's bulk/block deal files
  python scripts/filings_check.py --ticker INFY --at "2026-10-07 10:30"   # filings/deals around a move
"""
import _bootstrap  # noqa: F401
import argparse

import pandas as pd

from app.config import load_config
from app.data.news.base import NewsError
from app.database.repository import Repository
from app.intelligence.filings_service import FilingsService
from app.scanner import load_universe


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--latest", action="store_true")
    ap.add_argument("--deals", action="store_true")
    ap.add_argument("--ticker")
    ap.add_argument("--at", help="move start time (IST), default now")
    ap.add_argument("--hours", type=int, default=24)
    a = ap.parse_args()
    cfg = load_config()
    uni = load_universe(cfg)
    repo = Repository(cfg.database.url)
    svc = FilingsService(cfg, uni, repo=repo)
    tz = cfg.session.timezone
    print(f"universe: {len(uni)} stocks ({cfg.universe.file})")

    if a.probe:
        print(f"\n{'feed':28s} {'status':8s} detail")
        print("-" * 90)
        for f in cfg.filings.feeds:
            if not f.enabled:
                print(f"{f.name:28s} {'off':8s} disabled in config")
                continue
            try:
                items = svc.provider.fetch_feed(f.model_dump())
                newest = max((i.published_ts for i in items if i.published_ts is not None), default=None)
                ours = sum(1 for i in items if svc.resolver.resolve(i))
                age = f", newest {newest.tz_convert(tz):%d-%b %H:%M}" if newest is not None else ""
                print(f"{f.name:28s} {'OK':8s} {len(items)} items{age}; {ours} about universe companies")
            except NewsError as exc:
                print(f"{f.name:28s} {'FAILED':8s} {str(exc)[:70]}")
        svc.deals_provider.latest()
        for kind, st in svc.deals_provider.status.items():
            print(f"{('NSE ' + kind + ' deals'):28s} {'OK' if st.startswith('ok') else 'FAILED':8s} {st}")

    if a.latest:
        n = svc.poll()
        print(f"\nstored {n} new filing(s); {svc.last_unresolved} filing(s) were for companies outside the universe")
        for k, v in svc.provider.status.items():
            print(f"  {k:28s} {v}")
        end = pd.Timestamp.now(tz="UTC")
        rows = []
        for t in uni["ticker"]:
            rows += repo.filings_for(t, end - pd.Timedelta(hours=a.hours), end)
        print(f"\nFilings for universe companies, last {a.hours} h:")
        for f in sorted(rows, key=lambda f: f.published_ts)[-40:]:
            print(f"  {f.published_ts.tz_convert(tz):%d-%b %H:%M}  {f.ticker:12s} {f.subject[:40]:40s} {f.description[:60]}")
        if not rows:
            print("  (none)")

    if a.deals:
        n = svc.refresh_deals()
        print(f"\nstored {n} new bulk/block deal(s) for universe companies")
        for k, v in svc.deals_provider.status.items():
            print(f"  {k:6s} {v}")

    if a.ticker:
        svc.poll()
        at = pd.Timestamp(a.at, tz=tz) if a.at else pd.Timestamp.now(tz=tz)
        ctx = svc.filings_context(a.ticker, at, min(at + pd.Timedelta(hours=2), pd.Timestamp.now(tz=tz)))
        print(f"\nFilings for {a.ticker} around {at:%d-%b-%Y %H:%M} IST "
              f"(window {ctx['window']['from'][:16]} → {ctx['window']['to'][:16]})")
        for f in ctx["filings"]:
            print(f"  {pd.Timestamp(f['published']):%d-%b %H:%M}  [{f['timing_text']}]  {f['subject']}")
            print(f"      {f['description'][:150]}")
            print(f"      {f['url']}")
        for d in ctx["deals"]:
            print(f"  {d['kind'].upper()} DEAL {d['trade_date']}: {d['client']} {d['side']} {d['quantity']:,.0f} "
                  f"@ ₹{d['price']:,.2f} (₹{d['value_cr']:,.1f} Cr)")
        if ctx["status"] == "NONE_FOUND":
            print("  (nothing found)\n  Note: NSE feeds carry only recent items, so the system can only show filings it\n"
                  "  has stored. Keep run_scanner.py (or --latest) running and history builds up.")
        print("\n" + ctx["note"])

    if not (a.probe or a.latest or a.deals or a.ticker):
        ap.print_help()


if __name__ == "__main__":
    main()
