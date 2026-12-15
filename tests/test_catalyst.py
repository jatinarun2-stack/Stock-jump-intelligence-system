"""Phase 4 catalyst classification - evidence only, never invented."""
from app.intelligence.catalyst import classify, classify_filing, classify_headline, render_catalyst


def snap(move=5.0, d=1, price=100.0, as_of="2026-10-16T10:30:00+05:30"):
    return {"as_of": as_of, "direction": d,
            "price": {"move_pct": move * d, "price": price, "prev_close": price / (1 + move * d / 100),
                      "move_direction": d}}


def filing(subject, desc="", minutes=-10, category="announcement"):
    return {"exchange": "NSE", "category": category, "subject": subject, "description": desc,
            "published": "2026-10-16T10:15:00+05:30", "minutes_from_onset": minutes,
            "timing": "before_onset" if minutes < 0 else "after_onset", "timing_text": f"{abs(minutes)} min",
            "url": "https://nsearchives.nseindia.com/x.pdf", "source_tier": 1}


def test_filing_categories():
    assert classify_filing("Outcome of Board Meeting", "has submitted the Unaudited Financial Results for Q2") == "RESULTS"
    assert classify_filing("Board Meeting Intimation", "to consider and approve the financial results") == "RESULTS_DATE"
    assert classify_filing("Bagging/Receiving of orders/contracts (Sub-para 4-Para B)") == "ORDER_WIN"
    assert classify_filing("Copy of Newspaper Publication", "Unaudited Financial Results") == "ROUTINE"
    assert classify_filing("ESOP/ESOS/ESPS", "grant of options") == "ROUTINE"
    assert classify_filing("General Updates", "completion of acquisition of BBY Services") == "M_AND_A"


def test_headline_noise_is_not_a_catalyst():
    assert classify_headline("Stocks to watch: TCS, Infosys, Wipro") == ""
    assert classify_headline("Gallantt Ispat shares rally 14% today: What's fuelling surge?") == ""
    assert classify_headline("Titan shares fall 4% after Q2 business update") == "RESULTS"
    assert classify_headline("L&T Finance Q2 net profit rises 33% to Rs 975 crore") == "RESULTS"


def test_results_filed_just_before_move_is_high():
    c = classify(snap(), filings={"filings": [filing("Outcome of Board Meeting",
                                                     "submitted the Unaudited Financial Results", -7)], "deals": []})
    assert c["status"] == "HIGH" and c["category"] == "RESULTS"
    assert "FINANCIAL RESULTS" in "\n".join(render_catalyst(c))


def test_nothing_found_is_said_plainly():
    c = classify(snap(), news={"events": []}, filings={"filings": [filing("Trading Window-XBRL")], "deals": []})
    assert c["status"] == "NONE_FOUND" and c["top"] is None
    assert "NO CATALYST FOUND" in render_catalyst(c)[0]


def test_vague_update_is_only_possible():
    c = classify(snap(), filings={"filings": [filing("General Updates", "informed the Exchange", -5)], "deals": []})
    assert c["status"] == "LOW"


def test_ex_dividend_explains_a_fall_on_record_date():
    f = filing("Interim Dividend - Rs 5 Per Share", "SERIES:EQ |PURPOSE:INTERIM DIVIDEND - RS 5 PER SHARE "
               "|RECORD DATE:16-Oct-2026", -2000, category="corporate_action")
    c = classify(snap(move=4.0, d=-1, price=100.0), filings={"filings": [f], "deals": []})
    assert c["category"] == "EX_DIVIDEND" and c["status"] in ("HIGH", "MEDIUM")
    c = classify(snap(move=4.0, d=1, price=100.0), filings={"filings": [f], "deals": []})
    assert c["status"] == "NONE_FOUND"                # a dividend does not explain a RISE


def test_filing_plus_news_confirms():
    n = {"events": [{"headline": "KEC International bags orders worth Rs 1,200 crore", "minutes_from_onset": -5,
                     "timing_text": "5 min before", "best_tier": 2, "sources": ["ET"], "n_sources": 1, "urls": ["u"],
                     "first_published": "2026-10-16T10:20:00+05:30"}]}
    c = classify(snap(), news=n, filings={"filings": [filing("Bagging/Receiving of orders/contracts", "", -9)],
                                          "deals": []})
    assert c["category"] == "ORDER_WIN" and c["top"]["independence"] == 1.0 and c["status"] == "HIGH"
    assert "_multi" not in c["top"]


def test_late_filing_is_picked_up_by_recheck(capsys):
    """Companies often file after the move started: the alert is re-checked at +15/+30/+60 min."""
    from datetime import date, timedelta

    import pandas as pd

    from app.config import load_config
    from app.data.market.synthetic import InjectedEvent, SyntheticMarket, SyntheticProvider
    from app.database.repository import Repository
    from app.scanner import Scanner, load_universe
    from app.utils.time import SessionCalendar
    cfg = load_config(overrides={"alerts": {"sinks": []}})
    cal = SessionCalendar(cfg.session)
    uni = load_universe(cfg)
    d = date(2026, 10, 6)
    m = SyntheticMarket(uni, cal, d - timedelta(days=150), d, intraday_days=8, seed=5,
                        events=[InjectedEvent("company", d, "11:05", 0.06, "TATAPOWER", volume_multiple=6)])
    state = {"late": False}

    class Stub:
        def filings_context(self, t, onset, as_of):
            if not state["late"] or t != "TATAPOWER":
                return {"status": "NONE_FOUND", "filings": [], "deals": []}
            return {"status": "FOUND", "deals": [], "filings": [{
                "exchange": "NSE", "category": "announcement", "subject": "Bagging/Receiving of orders/contracts",
                "description": "order worth Rs 900 crore", "published": "2026-10-06T11:12:00+05:30",
                "minutes_from_onset": 7.0, "timing": "after_onset", "timing_text": "7 min after the move began",
                "url": "u", "source_tier": 1}]}
    repo = Repository("sqlite:///:memory:")
    sc = Scanner(cfg, SyntheticProvider(m), uni, repo=repo, sinks=[], calendar=cal, mode="live",
                 filings_service=Stub())
    notes = []
    for k in range(5, 12):
        notes += sc.scan(cal.session_open(d).replace(hour=11, minute=k)).notifications
    p = [n for n in notes if n["ticker"] == "TATAPOWER"][0]
    assert p["catalyst"]["status"] == "NONE_FOUND"
    state["late"] = True
    first = pd.Timestamp(p["timing"]["first_detected"])
    out = sc.recheck_catalysts(first + pd.Timedelta(minutes=16))
    assert out and out[0]["catalyst"]["category"] == "ORDER_WIN"
    assert "CATALYST UPDATE" in capsys.readouterr().out
    al = repo.get_alerts()
    assert set(al["catalyst_status"]) & {"HIGH", "MEDIUM", "LOW"}
    assert sc.recheck_catalysts(first + pd.Timedelta(minutes=17)) == []      # no duplicate update
