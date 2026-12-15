"""Replay past sessions through the live scanner.

  # synthetic market with known injected events → scored report
  python scripts/replay.py --source synthetic --days 10 --step 1

  # your own CSV history (see scripts/fetch_history.py) → alerts only
  python scripts/replay.py --source csv --dates 2026-09-24 2026-09-25
"""
import _bootstrap  # noqa: F401
import argparse
import json
import logging
from datetime import date, timedelta

from app.alerts.formatter import JSONSink, TerminalSink
from app.config import load_config
from app.data.market.factory import build_market_provider
from app.database.repository import Repository
from app.replay import default_scenario, evaluate_against_truth, replay_day
from app.scanner import Scanner, load_universe
from app.utils.time import SessionCalendar


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=["synthetic", "csv"], default="synthetic")
    ap.add_argument("--days", type=int, default=10, help="synthetic: sessions to replay")
    ap.add_argument("--dates", nargs="*", help="csv: ISO dates to replay")
    ap.add_argument("--step", type=int, default=1, help="minutes between scans")
    ap.add_argument("--config", default=None)
    ap.add_argument("--db", default="sqlite:///data/replay.db")
    ap.add_argument("--quiet", action="store_true", help="suppress terminal alerts")
    ap.add_argument("--report", default="data/replay_report.json")
    ap.add_argument("--no-events", action="store_true", help="synthetic: pure-noise market (false-positive test)")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--fat-tails", type=float, default=None, metavar="DF",
                    help="synthetic: Student-t shocks with DF degrees of freedom (e.g. 3)")
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    cfg = load_config(a.config)
    cal = SessionCalendar(cfg.session)
    uni = load_universe(cfg)
    repo = Repository(a.db)
    sinks = [JSONSink(cfg.resolve_path("data/replay_alerts"))] + ([] if a.quiet else [TerminalSink()])

    if a.source == "synthetic":
        from app.data.market.synthetic import SyntheticMarket, SyntheticProvider
        end = cal.previous_trading_day(date.today())
        days = cal.trading_days(end - timedelta(days=a.days * 2 + 7), end)[-a.days:]
        if a.days < 8 and not a.no_events:
            ap.error("the default scenario needs --days >= 8 (or use --no-events)")
        events, overrides = default_scenario(days) if not a.no_events else ([], {})
        mkt = SyntheticMarket(uni, cal, end - timedelta(days=200 + a.days), end, intraday_days=a.days + 20,
                              events=events, overrides=overrides, benchmark=cfg.universe.benchmark_index,
                              seed=a.seed, noise_df=a.fat_tails)
        provider = SyntheticProvider(mkt)
    else:
        cfg.market_data.providers = ["csv"]
        provider = build_market_provider(cfg, repo)
        days = [date.fromisoformat(d) for d in (a.dates or [])]
        if not days:
            ap.error("--dates required for csv replay")

    sc = Scanner(cfg, provider, uni, repo=repo, sinks=sinks, calendar=cal, mode="replay")
    results = []
    for d in days:
        rs = replay_day(sc, d, step_min=a.step)
        results.extend(rs)
        n = sum(len(r.notifications) for r in rs)
        print(f"{d}: {len(rs)} scans, {n} notifications, avg scan {sum(r.duration_ms for r in rs)/max(len(rs),1):.0f} ms")

    if a.source == "synthetic":
        rep = evaluate_against_truth(results, events, mkt, sc, days)
        print("\n=== REPLAY REPORT (synthetic ground truth) ===")
        for k, v in rep.to_dict().items():
            if k != "details":
                print(f"{k:42s} {v}")
        print("\nDetails:")
        for d in rep.details:
            print("  ", d)
        out = cfg.resolve_path(a.report)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(rep.to_dict(), indent=2, default=str), encoding="utf-8")
        print(f"\nreport written to {out}")


if __name__ == "__main__":
    main()
