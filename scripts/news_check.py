"""Phase 2 news tools.

  python scripts/news_check.py --probe                       # which news sources work from this PC?
  python scripts/news_check.py --feeds                       # poll publisher feeds once, show matched articles
  python scripts/news_check.py --ticker NESTLEIND --at "2026-10-06 13:13"
        # what news existed around a move? (window: at-24h ... at+2h)
"""
import _bootstrap  # noqa: F401
import argparse
import logging
from collections import defaultdict

import pandas as pd

from app.config import load_config
from app.data.news.base import NewsError
from app.data.news.http import PoliteClient
from app.database.repository import Repository
from app.intelligence.news_search import NewsService
from app.scanner import load_universe


def probe(cfg, svc: NewsService):
    print(f"{'source':34s} {'status':10s} detail")
    print("-" * 90)
    client = svc.feed_provider.client
    for f in cfg.news.feeds:
        if not f.enabled:
            print(f"{f.name:34s} {'off':10s} disabled in config")
            continue
        try:
            items = svc.feed_provider.fetch_feed(f.model_dump())
            newest = max((i.published_ts for i in items if i.published_ts is not None), default=None)
            age_min = (pd.Timestamp.now(tz='UTC') - newest).total_seconds() / 60 if newest is not None else None
            if not items:
                status, detail = "EMPTY", "0 items - feed works but publishes nothing; disable it"
            elif age_min is not None and age_min > 3 * 24 * 60:
                status, detail = "STALE", f"{len(items)} items, newest {age_min / 1440:.0f} days old - feed abandoned; disable it"
            else:
                status = "OK"
                detail = f"{len(items)} items" + (f", newest {age_min:.0f} min old" if age_min is not None else "")
            print(f"{f.name:34s} {status:10s} {detail}")
        except NewsError as exc:
            print(f"{f.name:34s} {'FAILED':10s} {str(exc)[:60]}")
    end = pd.Timestamp.now(tz="UTC")
    if not cfg.news.google_news_enabled:
        print(f"{'google_news (search)':34s} {'off':10s} disabled in config (robots.txt disallows it)")
    for p in svc.search_providers:
        try:
            res = p.search('"Reliance Industries"', end - pd.Timedelta(days=3), end, 10)
            print(f"{p.name + ' (search)':34s} {'OK':10s} {len(res)} results for \"Reliance Industries\" (last 3 days)")
        except NewsError as exc:
            print(f"{p.name + ' (search)':34s} {'FAILED':10s} {str(exc)[:60]}")
    print("\nFAILED feeds: open the URL in a browser; if it is dead, find the publisher's current RSS link "
          "and update news.feeds in config/config.yaml (or set enabled: false).")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--feeds", action="store_true")
    ap.add_argument("--ticker")
    ap.add_argument("--at", help="move start time, IST, e.g. '2026-10-06 13:13' (default: now)")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO if a.verbose else logging.WARNING)
    cfg = load_config()
    uni = load_universe(cfg)
    repo = Repository(cfg.database.url)
    svc = NewsService(cfg, uni, repo=repo)

    if a.probe:
        probe(cfg, svc)
    if a.feeds:
        n = svc.poll_feeds()
        print(f"stored {n} new matched article(s)\n")
        for name, st in svc.last_status.items():
            print(f"  {name:32s} {st}")
        end = pd.Timestamp.now(tz="UTC")
        by = defaultdict(list)
        for t in uni["ticker"]:
            for it in repo.news_for(t, end - pd.Timedelta(hours=24), end):
                by[t].append(it)
        print("\nArticles about universe companies (last 24 h):")
        for t, items in sorted(by.items()):
            for it in sorted(items, key=lambda i: i.published_ts)[-3:]:
                print(f"  {t:11s} {it.published_ts.tz_convert(cfg.session.timezone):%d-%b %H:%M}  {it.source[:22]:22s} {it.headline[:80]}")
    if a.ticker:
        svc.poll_feeds()             # include whatever the publisher feeds currently carry
        at = pd.Timestamp(a.at, tz=cfg.session.timezone) if a.at else pd.Timestamp.now(tz=cfg.session.timezone)
        as_of = at + pd.Timedelta(minutes=cfg.news.after_onset_minutes)
        ctx = svc.news_context(a.ticker, at, min(as_of, pd.Timestamp.now(tz=cfg.session.timezone)))
        print(f"\nNews for {a.ticker} around {at:%d-%b-%Y %H:%M} IST  (window {ctx['window']['from'][:16]} → {ctx['window']['to'][:16]})")
        print("sources:", ", ".join(f"{k}: {v}" for k, v in ctx["providers"].items()) or "stored feeds only")
        print(f"{ctx['n_articles']} article(s) grouped into {ctx['n_events']} event(s)\n")
        for e in ctx["events"]:
            print(f"  {pd.Timestamp(e['first_published']):%d-%b %H:%M}  [{e['timing_text']}]  tier {e['best_tier']}  "
                  f"{e['n_sources']} source(s): {', '.join(e['sources'][:4])}")
            print(f"      {e['headline']}")
            print(f"      {e['urls'][0]}")
        if not ctx["events"]:
            print("  (nothing found)")
            print("  Note: publisher RSS feeds only carry their latest ~30-60 headlines, so for a PAST move only\n"
                  "  GDELT can look back. In live mode the feeds are polled every few minutes and stored, so\n"
                  "  news published before a move is already in the database when the alert fires.")
        print("\n" + ctx["note"])
    if not (a.probe or a.feeds or a.ticker):
        ap.print_help()


if __name__ == "__main__":
    main()
