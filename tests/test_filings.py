"""Phase 3 tests - offline. Fixtures copy the REAL NSE formats (verified 07-Oct-2026);
the company events in them are invented test data."""
import subprocess
import sys
from pathlib import Path

import httpx
import pandas as pd
import pytest

from app.config import load_config
from app.data.filings.nse import (NSEDealsProvider, NSEFilingsProvider, SymbolResolver, norm_company,
                                  parse_deals_csv, parse_nse_feed, parse_nse_time)
from app.data.news.http import PoliteClient
from app.database.repository import Repository
from app.intelligence.filings_service import FilingsService
from app.scanner import load_universe

FIX = Path(__file__).parent / "fixtures"
TZ = "Asia/Kolkata"


@pytest.fixture(scope="module")
def cfg():
    return load_config(overrides={"alerts": {"sinks": []}})


@pytest.fixture(scope="module")
def uni(cfg):
    return load_universe(cfg)


def client(routes):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        for k, body in routes.items():
            if k in str(req.url):
                return httpx.Response(200, text=body)
        return httpx.Response(404)
    return PoliteClient("t", transport=httpx.MockTransport(handler), max_retries=0, default_rate_per_minute=6000)


def service(cfg, uni, repo=None):
    c = client({"Online_announcements.xml": (FIX / "nse_announcements.xml").read_text(),
                "Corporate_action.xml": (FIX / "nse_corp_actions.xml").read_text(),
                "bulk.csv": (FIX / "nse_bulk.csv").read_text(),
                "block.csv": (FIX / "nse_block_empty.csv").read_text()})
    feeds = [{"name": "NSE Announcements", "category": "announcement",
              "url": "https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml"},
             {"name": "NSE Corporate Actions", "category": "corporate_action",
              "url": "https://nsearchives.nseindia.com/content/RSS/Corporate_action.xml"}]
    return FilingsService(cfg, uni, repo=repo, provider=NSEFilingsProvider(c, feeds, 6000),
                          deals_provider=NSEDealsProvider(c, "https://nsearchives.nseindia.com/content/equities/bulk.csv",
                                                          "https://nsearchives.nseindia.com/content/equities/block.csv"))


def test_time_and_name_parsing():
    assert parse_nse_time("07-Oct-2026 07:52:27") == pd.Timestamp("2026-10-07 07:52:27", tz=TZ)
    assert parse_nse_time("24-Sep-2026 15:20") == pd.Timestamp("2026-09-24 15:20", tz=TZ)
    assert norm_company("Inox Green Energy Services Limited") == norm_company("Inox Green Energy Services Ltd.")
    assert norm_company("Infosys Limited - Ex-Date: 09-Oct-2026") == "infosys"


def test_parse_feed_and_subjects():
    items = parse_nse_feed((FIX / "nse_announcements.xml").read_text(), "announcement", "NSE Announcements")
    assert len(items) == 4
    assert items[0].company == "Nestle India Limited" and items[0].subject == "Press Release"
    assert items[1].subject == "Bagging/Receiving of orders/contracts"
    ca = parse_nse_feed((FIX / "nse_corp_actions.xml").read_text(), "corporate_action", "CA")
    assert ca[0].subject == "Dividend - Rs 21 Per Share"


def test_symbol_resolution(uni):
    r = SymbolResolver(uni)
    items = parse_nse_feed((FIX / "nse_announcements.xml").read_text(), "announcement", "x")
    got = [r.resolve(i) for i in items]
    assert got == ["NESTLEIND", "TATAPOWER", None, "KOTAKBANK"]     # Inox not in universe; Kotak via name
    ca = parse_nse_feed((FIX / "nse_corp_actions.xml").read_text(), "corporate_action", "x")
    assert r.resolve(ca[0]) == "INFY"                               # name with '- Ex-Date' suffix


def test_deals_parsing():
    d = parse_deals_csv((FIX / "nse_bulk.csv").read_text(), "bulk")
    assert len(d) == 3 and d[0].ticker == "NESTLEIND" and d[0].side == "BUY"
    assert round(d[0].value_cr, 1) == 159.0
    assert parse_deals_csv((FIX / "nse_block_empty.csv").read_text(), "block") == []


@pytest.mark.parametrize("use_repo", [False, True])
def test_filings_context_timeline(cfg, uni, use_repo):
    repo = Repository("sqlite:///:memory:") if use_repo else None
    svc = service(cfg, uni, repo)
    assert svc.poll() == 4 and svc.last_unresolved == 1
    assert svc.poll() == 0                                           # no duplicates on re-poll
    assert svc.refresh_deals() == 2                                  # AHCL not in universe
    onset = pd.Timestamp("2026-10-06 13:13", tz=TZ)
    ctx = svc.filings_context("NESTLEIND", onset, onset + pd.Timedelta(minutes=30))
    assert ctx["status"] == "FOUND"
    f = ctx["filings"][0]
    assert f["subject"] == "Press Release" and f["timing"] == "before_onset"
    assert f["minutes_from_onset"] == pytest.approx(-10.8, abs=0.1)
    assert [d["side"] for d in ctx["deals"]] == ["BUY", "SELL"]       # newest first
    none = svc.filings_context("WIPRO", onset, onset + pd.Timedelta(minutes=30))
    assert none["status"] == "NONE_FOUND"


def test_alert_shows_filings(cfg, uni):
    from app.alerts.formatter import build_payload, render_terminal
    svc = service(cfg, uni)
    svc.poll(); svc.refresh_deals()
    onset = pd.Timestamp("2026-10-06 13:13", tz=TZ)
    ctx = svc.filings_context("NESTLEIND", onset, onset + pd.Timedelta(minutes=30))
    # reuse a real payload shape from a quick synthetic alert
    from datetime import date, timedelta
    from app.data.market.synthetic import InjectedEvent, SyntheticMarket, SyntheticProvider
    from app.scanner import Scanner
    from app.utils.time import SessionCalendar
    cal = SessionCalendar(cfg.session)
    d = date(2026, 10, 6)
    m = SyntheticMarket(uni, cal, d - timedelta(days=150), d, intraday_days=8, seed=5,
                        events=[InjectedEvent("company", d, "13:13", 0.06, "NESTLEIND", volume_multiple=6)])

    class Stub:
        def filings_context(self, t, o, a):
            return ctx
    sc = Scanner(cfg, SyntheticProvider(m), uni, sinks=[], calendar=cal, filings_service=Stub())
    notes = []
    for k in range(13, 22):
        notes += sc.scan(cal.session_open(d).replace(hour=13, minute=k)).notifications
    p = [n for n in notes if n["ticker"] == "NESTLEIND"][0]
    # later minute-by-minute updates keep the filings context (regression: it used to be dropped)
    upd = sc.scan(cal.session_open(d).replace(hour=13, minute=25))
    alive = [s_ for s_ in upd.by_status("alert") if s_["ticker"] == "NESTLEIND"]
    if alive:
        ev_id = p["alert_id"]
        assert sc._ctx_cache[ev_id][1] is ctx
    text = render_terminal(p)
    assert "Exchange filings (NSE - primary source" in text and "Press Release" in text
    assert "BULK DEAL" in text
    kinds = {e["source_type"] for e in p["evidence"]}
    assert {"exchange_filing", "exchange_deal_file"} <= kinds
    assert p["catalyst"]["status"] in ("HIGH", "MEDIUM", "LOW", "NONE_FOUND")
    assert "Why is it moving?" in text


def test_build_universe_rows():
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    import build_universe as bu
    df = bu.build_rows((FIX / "ind_nifty500list.csv").read_text())
    assert list(df["ticker"]) == ["360ONE", "ABB", "ACC", "ACMESOLAR", "INFY"]   # PP series dropped
    infy = df[df.ticker == "INFY"].iloc[0]
    assert infy["sector"] == "IT" and infy["sector_index"] == "NIFTY_IT"
    assert df[df.ticker == "ACC"].iloc[0]["sector_index"] == ""
