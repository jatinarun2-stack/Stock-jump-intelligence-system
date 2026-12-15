"""Phase 2 news tests - fully offline (fixtures + httpx.MockTransport).
Fixture headlines are invented test data, not real articles."""
from pathlib import Path

import httpx
import pandas as pd
import pytest

from app.config import load_config
from app.data.news.base import NewsError, normalize_url, tier_for
from app.data.news.gdelt import GDELTProvider, parse_gdelt
from app.data.news.http import PoliteClient, RobotsDisallowed
from app.data.news.rss import GoogleNewsProvider, PublisherRSSProvider, parse_feed
from app.intelligence.dedup import Deduplicator, headline_similarity
from app.intelligence.entity_match import EntityMatcher
from app.intelligence.news_search import NewsService
from app.scanner import load_universe

FIX = Path(__file__).parent / "fixtures"
TZ = "Asia/Kolkata"


@pytest.fixture(scope="module")
def ncfg():
    return load_config(overrides={"alerts": {"sinks": []}})


@pytest.fixture(scope="module")
def uni(ncfg):
    return load_universe(ncfg)


@pytest.fixture(scope="module")
def matcher(ncfg, uni):
    return EntityMatcher(uni, ncfg.resolve_path(ncfg.news.aliases_file))


def mock_client(routes: dict, robots: str = "User-agent: *\nAllow: /\n", counter: dict = None) -> PoliteClient:
    def handler(request: httpx.Request):
        if counter is not None:
            counter[request.url.host] = counter.get(request.url.host, 0) + 1
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=robots)
        for key, (status, body) in routes.items():
            if key in str(request.url):
                return httpx.Response(status, text=body)
        return httpx.Response(404, text="not found")
    c = PoliteClient("test-agent", transport=httpx.MockTransport(handler), max_retries=0,
                     default_rate_per_minute=6000)
    return c


# ------------------------------------------------------------------ basics
def test_url_normalisation():
    a = normalize_url("https://www.moneycontrol.com/news/x-123.html?utm_source=gdelt&utm_medium=x#top")
    b = normalize_url("https://moneycontrol.com/news/x-123.html/")
    assert a == b
    assert normalize_url("https://m.economictimes.com/a/amp/123.cms") == normalize_url("https://economictimes.com/a/123.cms")
    assert normalize_url("https://site.com/p?id=7&utm_campaign=z") == "https://site.com/p?id=7"


def test_source_tiers(ncfg):
    t = ncfg.news.source_tiers
    assert tier_for("www.nseindia.com".replace("www.", ""), t) == 1
    assert tier_for("economictimes.indiatimes.com", t) == 2
    assert tier_for("randomblog.in", t) == 3


def test_parse_publisher_feed():
    items = parse_feed((FIX / "et_markets.xml").read_text())
    assert len(items) == 4
    first = items[0]
    assert first["published"] == pd.Timestamp("2026-10-06 07:50", tz="UTC")     # 13:20 IST
    assert "Nestle India" in first["title"]


# ------------------------------------------------------------------ entity matching
@pytest.mark.parametrize("text,expected", [
    ("Nestle India shares jump 3% after price hike", ["NESTLEIND"]),
    ("SBI Life Insurance Q2 premium growth beats estimates", []),           # excluded entity
    ("SBI raises lending rates; SBI Life unaffected", ["SBIN"]),             # real SBI mention outside exclusion
    ("ITC Hotels gets new chairman", ["ITCHOTELS"]),                       # its own listed company, not ITC
    ("ITC to demerge another vertical", ["ITC"]),
    ("Switchgear stocks in focus", []),                                       # 'itc' inside a word
    ("Tech Mahindra wins deal; Mahindra & Mahindra sales up", ["TECHM", "M&M"]),
    ("Reliance Power shares hit upper circuit", ["RPOWER"]),              # not RELIANCE
    ("Reliance Industries, Tata Steel lead gains", ["RELIANCE", "TATASTEEL"]),
    ("Dr. Reddy's recalls batch in US", ["DRREDDY"]),
    ("HUL and Hindustan Unilever price hikes", ["HINDUNILVR"]),
])
def test_entity_matching(matcher, text, expected):
    assert sorted(matcher.match(text)) == sorted(expected)


def test_snippet_used_only_when_headline_has_no_company(matcher):
    # market wrap headline names nobody → snippet mentions count
    assert matcher.match_item("Sensex ends flat", "Kotak Mahindra Bank was among top gainers") == ["KOTAKBANK"]
    # headline names a company → 'also mentioned' snippet companies are ignored
    assert matcher.match_item("Nestle India hikes prices", "Britannia also gained") == ["NESTLEIND"]


# ------------------------------------------------------------------ dedup
def test_headline_similarity_and_clustering():
    from app.data.news.base import NewsItem
    t = pd.Timestamp("2026-10-06 07:40", tz="UTC")
    mk = lambda h, u, m: NewsItem(h, u, "s", "d", t + pd.Timedelta(minutes=m), "rss")  # noqa: E731
    items = [mk("Nestle India hikes prices across portfolio; stock rallies", "https://a.com/1", 0),
             mk("Nestle India announces price hike across product portfolio", "https://b.com/2", 3),
             mk("Nestle India hikes prices across portfolio; stock rallies", "https://a.com/1?utm_source=x", 5),
             mk("Nestle India Q2 results: profit rises 12%", "https://c.com/3", 10)]
    assert headline_similarity(items[0].headline, items[1].headline) > 0.62
    clusters = Deduplicator(0.62, 18, embeddings="no").cluster(items, "NESTLEIND")
    sizes = sorted(len(c) for c in clusters)
    assert sizes == [1, 2]                                   # price-hike story (2 urls) + results story
    assert len({i.event_id for c in clusters for i in c}) == 2


# ------------------------------------------------------------------ providers (mocked HTTP)
def test_google_news_provider_strips_publisher_and_filters_window(ncfg):
    c = mock_client({"news.google.com/rss/search": (200, (FIX / "google_nestle.xml").read_text())})
    gp = GoogleNewsProvider(c, ncfg.news.source_tiers, 6000)
    start, end = pd.Timestamp("2026-10-05 07:43", tz="UTC"), pd.Timestamp("2026-10-06 09:43", tz="UTC")
    res = gp.search('"Nestle India"', start, end)
    assert len(res) == 4                                     # the August article is outside the window
    mc = [r for r in res if r.source == "Moneycontrol"][0]
    assert mc.headline == "Nestle India hikes prices across portfolio; stock rallies"
    assert mc.domain == "moneycontrol.com" and mc.source_tier == 2


def test_gdelt_provider_and_errors(ncfg):
    c = mock_client({"api.gdeltproject.org": (200, (FIX / "gdelt_nestle.json").read_text())})
    g = GDELTProvider(c, ncfg.news.source_tiers, 6000)
    res = g.search('"Nestle India"', pd.Timestamp("2026-10-05", tz="UTC"), pd.Timestamp("2026-10-07", tz="UTC"))
    assert len(res) == 2 and res[0].ts_kind == "first_seen"
    assert res[0].published_ts == pd.Timestamp("2026-10-06 08:00", tz="UTC")
    with pytest.raises(NewsError):
        parse_gdelt("Please limit requests to one every 5 seconds or contact us.")


def test_robots_txt_is_respected():
    c = mock_client({"example.com/feed": (200, "<rss/>")}, robots="User-agent: *\nDisallow: /feed\n")
    with pytest.raises(RobotsDisallowed):
        c.get("https://example.com/feed")


def test_dead_feed_does_not_break_polling(ncfg, uni):
    c = mock_client({"good.com/rss": (200, (FIX / "et_markets.xml").read_text()), "dead.com/rss": (404, "")})
    feeds = [{"name": "Good", "url": "https://good.com/rss", "tier": 2},
             {"name": "Dead", "url": "https://dead.com/rss", "tier": 2}]
    p = PublisherRSSProvider(c, feeds, ncfg.news.source_tiers)
    items = p.latest()
    assert len(items) == 4 and p.status["Dead"].startswith("failed")


# ------------------------------------------------------------------ service: timeline around a move
def _service(ncfg, uni, counter=None):
    c = mock_client({"news.google.com/rss/search": (200, (FIX / "google_nestle.xml").read_text()),
                     "api.gdeltproject.org": (200, (FIX / "gdelt_nestle.json").read_text()),
                     "feed.test/rss": (200, (FIX / "et_markets.xml").read_text())}, counter=counter)
    feed = PublisherRSSProvider(c, [{"name": "ET Markets", "url": "https://feed.test/rss", "tier": 2}],
                                ncfg.news.source_tiers)
    return NewsService(ncfg, uni, repo=None, feed_provider=feed,
                       search_providers=[GoogleNewsProvider(c, ncfg.news.source_tiers, 6000),
                                         GDELTProvider(c, ncfg.news.source_tiers, 6000)])


def test_news_context_timeline(ncfg, uni):
    svc = _service(ncfg, uni)
    assert svc.poll_feeds() == 3          # Nestle, ITC demerger, wrap (Kotak via snippet); SBI Life dropped
    onset = pd.Timestamp("2026-10-06 13:13", tz=TZ)
    ctx = svc.news_context("NESTLEIND", onset, onset + pd.Timedelta(minutes=30))
    assert ctx["status"] == "FOUND"
    ev = ctx["events"]
    first = ev[0]
    # the price-hike story: Business Standard 13:08 IST is the earliest → 5 min BEFORE the onset
    assert first["timing"] == "before_onset" and first["minutes_from_onset"] == -5.0
    assert "price" in first["headline"].lower() and first["n_sources"] >= 3
    # the 'Nestle global CEO' Reuters item does not mention Nestle INDIA → excluded
    assert all("global CEO" not in e["headline"] for e in ev)
    # coverage after the onset is listed after the pre-onset events
    timings = [e["timing"] for e in ev]
    assert timings == sorted(timings, key=lambda x: x != "before_onset")
    assert "Phase 4" in ctx["note"]


def test_news_context_none_found(ncfg, uni):
    svc = _service(ncfg, uni)
    onset = pd.Timestamp("2026-10-06 11:00", tz=TZ)
    ctx = svc.news_context("WIPRO", onset, onset + pd.Timedelta(minutes=10))
    assert ctx["status"] == "NONE_FOUND" and ctx["events"] == []
    assert set(ctx["providers"]) == {"google_news", "gdelt"}


def test_news_persisted_and_events_stored(ncfg, uni):
    from app.database.repository import Repository
    repo = Repository("sqlite:///:memory:")
    svc = _service(ncfg, uni)
    svc.repo = repo
    svc.poll_feeds()
    onset = pd.Timestamp("2026-10-06 13:13", tz=TZ)
    ctx = svc.news_context("NESTLEIND", onset, onset + pd.Timedelta(minutes=30))
    assert repo.count("news") >= 6 and repo.count("events") == ctx["n_events"]
    again = svc.news_context("NESTLEIND", onset, onset + pd.Timedelta(minutes=30), search=False)
    assert again["n_events"] == ctx["n_events"]                 # reproducible from storage alone


# ------------------------------------------------------------------ scanner integration
class _StubNews:
    def __init__(self, fail=False):
        self.fail, self.calls = fail, []

    def news_context(self, ticker, onset, as_of):
        self.calls.append((ticker, onset, as_of))
        if self.fail:
            raise RuntimeError("network down")
        return {"status": "FOUND", "window": {}, "providers": {"google_news": "ok (2 matched)"},
                "n_articles": 2, "n_events": 1, "note": "Related news only",
                "events": [{"event_id": "X-1", "headline": "Company wins large order", "first_published":
                            onset.isoformat(), "minutes_from_onset": -4.0, "timing": "before_onset",
                            "timing_text": "4 min BEFORE the move began", "timestamp_quality": "publisher timestamp",
                            "n_sources": 2, "sources": ["Economic Times", "Mint"], "best_tier": 2,
                            "urls": ["https://example.com/a"]}]}


@pytest.mark.parametrize("fail", [False, True])
def test_scanner_attaches_news_and_survives_failures(ncfg, uni, fail):
    from datetime import date, timedelta
    from app.alerts.formatter import render_terminal
    from app.data.market.synthetic import InjectedEvent, SyntheticMarket, SyntheticProvider
    from app.scanner import Scanner
    from app.utils.time import SessionCalendar
    cal = SessionCalendar(ncfg.session)
    d = date(2026, 9, 29)
    m = SyntheticMarket(uni, cal, d - timedelta(days=150), d, intraday_days=8, seed=3,
                        events=[InjectedEvent("company", d, "11:00", 0.07, "TATAPOWER", volume_multiple=6)])
    stub = _StubNews(fail)
    sc = Scanner(ncfg, SyntheticProvider(m), uni, sinks=[], calendar=cal, news_service=stub)
    notes = []
    for k in range(0, 8):
        notes += sc.scan(cal.session_open(d).replace(hour=11, minute=k)).notifications
    tp = [n for n in notes if n["ticker"] == "TATAPOWER"]
    assert tp, "alert expected"
    p = tp[0]
    assert stub.calls and stub.calls[0][0] == "TATAPOWER"
    text = render_terminal(p)
    if fail:
        assert p["news"]["status"] == "ERROR" and "lookup failed" in text
    else:
        assert p["news"]["status"] == "FOUND"
        assert any(e["source_type"] == "news_media" for e in p["evidence"])
        assert "4 min BEFORE the move began" in text and "NOT yet judged" in text
        assert p["catalyst"]["status"] in ("HIGH", "MEDIUM", "LOW") and "Why is it moving?" in text
    if fail:
        assert p["catalyst"]["status"] == "NONE_FOUND"     # news lookup failed: nothing invented


def test_rate_limit_backoff_honours_retry_after(monkeypatch):
    import app.data.news.http as h
    sleeps = []
    monkeypatch.setattr(h.time, "sleep", lambda s: sleeps.append(s))
    calls = {"n": 0}

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "7"}, text="slow down")
        if calls["n"] == 2:
            return httpx.Response(429, text="slow down")
        return httpx.Response(200, text="ok")
    c = PoliteClient("t", transport=httpx.MockTransport(handler), max_retries=2, default_rate_per_minute=6000)
    assert c.get("https://api.example.org/q").text == "ok"
    assert sleeps == [7.0, 40.0]                 # Retry-After honoured, then long 429 back-off


def test_config_disables_disallowed_and_dead_sources(ncfg):
    feeds = {f.name: f.enabled for f in ncfg.news.feeds}
    assert feeds["CNBC-TV18 Market"] is False and feeds["Moneycontrol Business"] is False
    assert ncfg.news.google_news_enabled is False
    assert sum(feeds.values()) >= 6


def test_search_source_cooldown_after_error():
    """A throttled search source is skipped for a while instead of slowing every alert."""
    import pandas as pd
    from app.config import load_config
    from app.data.news.base import NewsError
    from app.intelligence.news_search import NewsService
    from app.scanner import load_universe

    class Boom:
        name = "gdelt"
        calls = 0

        def search(self, *a, **k):
            Boom.calls += 1
            raise NewsError("HTTP 429 from api.gdeltproject.org")

    class NoFeeds:
        status = {}

        def latest(self):
            return []
    cfg = load_config()
    svc = NewsService(cfg, load_universe(cfg), feed_provider=NoFeeds(), search_providers=[Boom()])
    now = pd.Timestamp.now(tz="UTC")
    svc.search_ticker("TATAPOWER", now - pd.Timedelta(hours=2), now)
    svc.search_ticker("TATAPOWER", now - pd.Timedelta(hours=2), now)
    assert Boom.calls == 1
    assert svc.last_status["gdelt"].startswith("skipped")
