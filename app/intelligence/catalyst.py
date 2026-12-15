"""Phase 4 - catalyst classification: WHY is the stock moving, and how sure are we?

Input  = the evidence already attached to an alert (NSE filings, bulk/block deals, news events).
Output = a ranked list of candidate catalysts with a 0-100 confidence and a label
         HIGH / MEDIUM / LOW, or NONE_FOUND when nothing material was found.

Rules (the spec): evidence first. A catalyst is only ever one of the attached documents, quoted
with its source and time - nothing is inferred or invented. Routine paperwork (certificates,
trading-window notices, newspaper copies, ESOP grants...) is never called a catalyst.

Confidence = 35% timing + 30% materiality + 15% source + 10% size-fit + 10% confirmation
(the five parts stored in the `catalysts` table).

Pure standard library on purpose: it is also run over the stored history for back-tests.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

# --------------------------------------------------------------------------- categories
# (key, display name, materiality 0..1)
CATEGORIES = {
    "RESULTS": ("Financial results", 1.0),
    "ORDER_WIN": ("Order / contract", 0.9),
    "M_AND_A": ("Merger / acquisition / stake sale", 0.85),
    "REGULATORY": ("Regulatory approval / action", 0.75),
    "EX_DIVIDEND": ("Ex-dividend (price adjusts by the dividend)", 0.9),
    "LEGAL": ("Litigation / order / penalty", 0.65),
    "FUND_RAISE": ("Fund raise / share issue", 0.6),
    "BUYBACK_BONUS_SPLIT": ("Buyback / bonus / split", 0.6),
    "DIVIDEND": ("Dividend declared", 0.5),
    "RATING": ("Credit rating", 0.45),
    "BROKER_VIEW": ("Broker upgrade / downgrade / target", 0.55),
    "STAKE_DEAL": ("Promoter / large-holder deal", 0.55),
    "BLOCK_DEAL": ("Bulk / block deal", 0.55),
    "MANAGEMENT": ("Management change", 0.4),
    "BUSINESS_UPDATE": ("Business update / agreement / launch", 0.4),
    "RESULTS_DATE": ("Results date announced", 0.15),
    "GENERAL_NEWS": ("News coverage", 0.3),
    "ROUTINE": ("Routine filing", 0.0),
}

_R = lambda p: re.compile(p, re.I)  # noqa: E731
# order matters: first match wins
FILING_RULES: List[Tuple[str, re.Pattern]] = [
    ("ROUTINE", _R(r"certificate under sebi|isin for debt|redemption|payment of interest|security cover|"
                   r"trading window|esop|esos|esps|newspaper|loss of share|duplicate.share|record date|"
                   r"regulation (7|6)\(|regulation 5[01]|regulation 27|regulation 74|shareholders? meeting|"
                   r"postal ballot|monitoring agency|utili[sz]ation of (issue )?proceeds|deviation|"
                   r"asset/liability|centrali[sz]ed database|audio recording|video recording|transcript|"
                   r"analyst|investor meet|con\. ?call|amendment to aoa|committee meeting|daily buy-back|"
                   r"buy-back update|compliance officer|company secretary|^others$")),
    ("RESULTS", _R(r"(un)?audited (standalone |consolidated )?financial results|financial results (for|of) the|"
                   r"submitted .{0,40}financial results|outcome of board meeting.{0,80}results|financial results updates")),
    ("RESULTS_DATE", _R(r"board meeting (intimation|to be held)|meeting date|to (inter-?alia )?consider and approve")),
    ("ORDER_WIN", _R(r"bagging|receiving of orders|award(ing|ed)? of (order|contract)|order(s)? (worth|valued|received)|"
                     r"letter of (award|intent)|\bLoA\b|contract(s)? (worth|received|from)")),
    ("M_AND_A", _R(r"acquisition|amalgamation|merger|scheme of arrangement|sale or disposal|demerger|stake sale|"
                   r"joint venture|restructuring|open offer|takeover")),
    ("REGULATORY", _R(r"key licen[cs]es|regulatory approval|usfda|us fda|\bfda\b|cdsco|warning letter|"
                      r"changed regulatory framework|import alert|establishment inspection|\bEIR\b|form 483")),
    ("LEGAL", _R(r"litigation|dispute|actions? (initiated|taken)|orders? passed|insolvency|penalty|"
                 r"show cause|supreme court|high court|tribunal|nclt|search and seizure|income tax")),
    ("FUND_RAISE", _R(r"\bqip\b|qualified institution|preferential|rights issue|fund raising|allotment of securities|"
                      r"issue of securities|alteration of capital|ncd|non-convertible")),
    ("BUYBACK_BONUS_SPLIT", _R(r"buy-?back|bonus|sub-?division|stock split|split of")),
    ("DIVIDEND", _R(r"dividend")),
    ("RATING", _R(r"credit rating|rating")),
    ("STAKE_DEAL", _R(r"substantial acquisition|sast|insider trading|pledge|encumbrance|promoter")),
    ("MANAGEMENT", _R(r"change in (director|management|kmp)|resignation|appointment|cessation|managing director|\bceo\b|\bcfo\b")),
    ("BUSINESS_UPDATE", _R(r"press release|product launch|agreement|tie.?up|arrangement|mou|general updates|updates|"
                           r"investor presentation|capacity|commission|plant|expansion")),
]

HEADLINE_RULES: List[Tuple[str, re.Pattern]] = [
    ("RESULTS", _R(r"\bq[1-4]\b|quarter(ly)? (results|profit|earnings)|net profit|profit (jumps|rises|falls|drops|surges|"
                   r"declines|up|down)|earnings|revenue (rises|falls|grows)|results|\bpat\b|ebitda")),
    ("ORDER_WIN", _R(r"\border(s)?\b.{0,30}(worth|win|wins|bags|secures|receives|gets)|(wins|bags|secures|bagged).{0,30}"
                     r"(order|contract|project)|contract worth|letter of award")),
    ("M_AND_A", _R(r"acquir|merger|amalgamat|stake (sale|buy|purchase)|buys .{0,20}stake|sells .{0,20}stake|takeover|"
                   r"open offer|demerger|joint venture")),
    ("BROKER_VIEW", _R(r"(ubs|nomura|jefferies|morgan stanley|goldman|clsa|motilal|kotak|jm financial|citi|"
                       r"macquarie|bernstein|hsbc|nuvama|emkay|icici securities|bofa|investec|elara|axis capital)"
                       r"\b.{0,25}\b(says|sees|bullish|bearish|maintains|raises|cuts|initiates|likes)|"
                       r"upgrade|downgrade|target price|price target|\bbuy\b rating|\bsell\b rating|overweight|"
                       r"underweight|outperform|underperform|initiates coverage|brokerage")),
    ("BLOCK_DEAL", _R(r"block deal|bulk deal|large trade|offload|stake via block")),
    ("REGULATORY", _R(r"usfda|us fda|\bfda\b|approval|warning letter|import alert|sebi (bans|order|probe)|licen[cs]e|"
                      r"cabinet approves|government approves|policy")),
    ("LEGAL", _R(r"\bcourt\b|tribunal|nclt|penalty|raid|probe|fraud|insolvency|lawsuit|tax demand")),
    ("FUND_RAISE", _R(r"\bqip\b|fund ?rais|rights issue|preferential issue|raises rs|raise rs")),
    ("BUYBACK_BONUS_SPLIT", _R(r"buyback|buy-back|bonus|stock split")),
    ("DIVIDEND", _R(r"dividend")),
    ("MANAGEMENT", _R(r"\bceo\b|\bmd\b|managing director|resign|appoint|steps down|chairman")),
    ("RATING", _R(r"credit rating|moody|crisil|icra|fitch|s&p")),
]

# market round-ups, technical-screen lists and previews name many companies but explain none
ROUNDUP = _R(r"live updates|\blive\b|stocks to watch|stocks? to buy|among \d+ (stocks|companies)|\d+ stocks (that|showing|"
             r"hitting|to|with)|top (gainers|losers)|52-week high|record high|\brsi\b|vwap|marubozu|\bema\b|"
             r"moving average|resistance|support level|technical|preview|ahead of (its |the )?(q[1-4]|results|earnings)|"
             r"buy, sell or hold|sensex|\bnifty\b|multibagger|what's fuelling|what is fuelling|should you")
RESULTS_TODAY = _R(r"results today|to announce (q[1-4] )?(results|earnings)|set to announce")
# "X shares rally 8% ..." describes the move itself; only the part after "after/on/as/despite" can name a cause
MOVE_WORDS = _R(r"\b(rall(y|ies)|surge[sd]?|jump(s|ed)?|soar(s|ed)?|zoom(s|ed)?|tank(s|ed)?|fall(s)?|fell|drop(s|ped)?|"
                r"slump(s|ed)?|plunge[sd]?|tumble[sd]?|crash(es|ed)?|sink(s)?|skid(s)?|climb(s|ed)?|gain(s|ed)?|"
                r"decline[sd]?|hit(s)? (upper|lower) circuit)\b")
CAUSE_SPLIT = _R(r"\b(after|on|as|despite|following|amid|post)\b")
# low-materiality categories can at most be a LOW ("possible") catalyst
LOW_CAP = 49.0

EXCHANGE_QUERY = _R(r"news verification|rumou?r verification|spurt in volume|price movement|clarification")


def classify_text(text: str, rules) -> str:
    for key, pat in rules:
        if pat.search(text or ""):
            return key
    return ""


def classify_headline(h: str) -> str:
    """Category of a news headline, or "" when it is market colour rather than company news."""
    h = h or ""
    if ROUNDUP.search(h):
        return "RESULTS_DATE" if RESULTS_TODAY.search(h) else ""
    if MOVE_WORDS.search(h):
        parts = CAUSE_SPLIT.split(h, maxsplit=1)
        if len(parts) < 3:
            return ""                                   # only describes the price move
        return classify_text(parts[-1], HEADLINE_RULES) or "GENERAL_NEWS"
    return classify_text(h, HEADLINE_RULES) or "GENERAL_NEWS"


def classify_filing(subject: str, description: str = "", category: str = "") -> str:
    subj, desc = (subject or ""), (description or "")
    if category == "board_meeting":
        return "RESULTS_DATE" if re.search(r"result", desc, re.I) else "ROUTINE"
    if category == "corporate_action":
        return "DIVIDEND" if re.search(r"dividend", subj + desc, re.I) else \
            ("BUYBACK_BONUS_SPLIT" if re.search(r"bonus|split|buy", subj + desc, re.I) else "ROUTINE")
    if category == "insider_trading" or category == "substantial_acquisition":
        return "STAKE_DEAL"
    # the subject is NSE's form name; the description says what actually happened
    key = classify_text(subj, FILING_RULES)
    if key == "ROUTINE":
        return key
    if key in ("", "BUSINESS_UPDATE"):          # a results-DATE notice stays a date notice
        k2 = classify_text(desc, FILING_RULES[1:])        # skip the routine list for the free text
        if k2 and not (k2 == "RESULTS_DATE" and key):
            key = k2
    return key or "BUSINESS_UPDATE"


# --------------------------------------------------------------------------- scoring
def _temporal(minutes_from_onset: Optional[float]) -> float:
    if minutes_from_onset is None:
        return 0.3
    m = float(minutes_from_onset)
    if m <= 0:                         # before the move started
        a = -m
        return 1.0 if a <= 60 else 0.85 if a <= 6 * 60 else 0.75 if a <= 20 * 60 else 0.45
    # after the onset: simultaneous dissemination is plausible, later = explanation / coverage
    return 0.6 if m <= 15 else 0.35 if m <= 60 else 0.15


def _label(conf: float) -> str:
    return "HIGH" if conf >= 70 else "MEDIUM" if conf >= 50 else "LOW" if conf >= 30 else "NONE"


def _dividend_pct(text: str, price: Optional[float]) -> Optional[float]:
    m = re.search(r"(?:rs\.?|re\.?|₹)\s*([\d.]+)\s*per (equity )?share", text or "", re.I)
    if not m or not price:
        return None
    try:
        return float(m.group(1)) / price * 100
    except ValueError:
        return None


def classify(snap: Dict, news: Optional[Dict] = None, filings: Optional[Dict] = None,
             trade_date: Optional[str] = None) -> Dict:
    """Catalyst verdict for one alert. `snap` needs price.move_pct / price.price / price.prev_close and
    the alert direction; news/filings are the contexts attached by Phases 2-3."""
    pm = snap.get("price", {}) or {}
    move = abs(float(pm.get("move_pct") or pm.get("ret_prev_close_pct") or 0.0))
    direction = 1 if (pm.get("move_direction") or snap.get("direction") or 1) > 0 else -1
    price = pm.get("price") or None
    day = trade_date or str(snap.get("as_of") or "")[:10]
    cands: List[Dict] = []

    for f in (filings or {}).get("filings", []) or []:
        subj, desc = f.get("subject", ""), f.get("description", "")
        key = classify_filing(subj, desc, f.get("category", ""))
        query = bool(EXCHANGE_QUERY.search(subj))
        if query:
            # exchange asked the company about the move / a news item: the news item itself is the hint
            cap = re.search(r"captioned\s+(.+?)(\. The response|$)", desc, re.I)
            key = classify_text(cap.group(1), HEADLINE_RULES) if cap else ""
            if not key:
                continue                      # "spurt in volume" query: a reaction, not a cause
        if key == "ROUTINE":
            continue
        if key == "DIVIDEND" and f.get("category") == "corporate_action":
            rd = re.search(r"RECORD DATE:\s*(\d{2}-\w{3}-\d{4})", desc, re.I)
            if rd and day and _same_day(rd.group(1), day):
                dp = _dividend_pct(subj + " " + desc, price)
                if direction < 0 and dp is not None and dp >= 0.3:
                    key = "EX_DIVIDEND"
                    desc = f"{desc} (dividend = {dp:.1f}% of the price; the price drops by it on the ex-date)"
                else:
                    continue                  # dividend paid out today but not the reason for this move
            else:
                continue                      # a future record date is not news today
        cands.append(_cand(key, "NSE filing" if not query else "NSE news verification", 1.0 if not query else 0.8,
                           f.get("minutes_from_onset"), f.get("timing_text", ""), subj, desc, f.get("url"),
                           f.get("published"), move))

    for d in (filings or {}).get("deals", []) or []:
        try:
            same = str(d.get("trade_date", ""))[:10] == day
        except Exception:
            same = False
        txt = (f"{d.get('kind', '').upper()} deal {d.get('trade_date')}: {d.get('client', '')} {d.get('side', '')} "
               f"{float(d.get('quantity') or 0):,.0f} sh @ ₹{float(d.get('price') or 0):,.2f}")
        c = _cand("BLOCK_DEAL", "NSE deal file", 0.9, 0 if same else -24 * 60, "same day" if same else "earlier day",
                  txt, "", None, d.get("trade_date"), move)
        side = str(d.get("side", "")).upper()
        if (side.startswith("B") and direction < 0) or (side.startswith("S") and direction > 0):
            c["penalty"] = 0.7                                   # deal side opposite to the move
        cands.append(c)

    for e in (news or {}).get("events", []) or []:
        key = classify_headline(e.get("headline", ""))
        if not key:
            continue
        tier = e.get("best_tier") or 3
        src = {1: 0.75, 2: 0.6}.get(tier, 0.45)
        cands.append(_cand(key, ", ".join((e.get("sources") or [])[:2]) or "news", src, e.get("minutes_from_onset"),
                           e.get("timing_text", ""), e.get("headline", ""), "", (e.get("urls") or [None])[0],
                           e.get("first_published"), move, n_sources=e.get("n_sources") or 1))

    # confirmation: the same category reported by an exchange document AND the media
    kinds: Dict[str, set] = {}
    for c in cands:
        kinds.setdefault(c["category"], set()).add("exchange" if c["source"].startswith("NSE") else "media")
    for c in cands:
        multi = c.pop("_multi", False)
        if len(kinds.get(c["category"], ())) >= 2 or multi:
            c["independence"] = 1.0
        c["confidence"] = _conf(c)
        c["label"] = _label(c["confidence"])
    cands.sort(key=lambda c: -c["confidence"])
    top = cands[0] if cands else None
    if top is None or top["label"] == "NONE":
        status, summary = "NONE_FOUND", "no material filing or news found for this move (so far)"
    else:
        status = top["label"]
        summary = f"{CATEGORIES[top['category']][0]}: {top['title'][:120]}"
    return {"status": status, "category": top["category"] if top and status != "NONE_FOUND" else None,
            "category_name": CATEGORIES[top["category"]][0] if top and status != "NONE_FOUND" else None,
            "confidence": top["confidence"] if top and status != "NONE_FOUND" else None,
            "description": summary, "top": top if status != "NONE_FOUND" else None,
            "candidates": cands[:6],
            "checked": {"filings": len((filings or {}).get("filings", []) or []),
                        "deals": len((filings or {}).get("deals", []) or []),
                        "news_events": len((news or {}).get("events", []) or [])},
            "note": "Rule-based match of the attached filings/news to the move; evidence only, nothing inferred."}


def _same_day(rd: str, day: str) -> bool:
    import datetime as _dt
    try:
        return _dt.datetime.strptime(rd, "%d-%b-%Y").date().isoformat() == day[:10]
    except ValueError:
        return False


def _cand(key, source, primary, minutes, timing_text, title, desc, url, published, move, n_sources=1) -> Dict:
    mat = CATEGORIES[key][1]
    size_fit = 1.0 if (mat >= 0.7 or move < 3) else 0.7 if move < 6 else 0.5
    return {"category": key, "category_name": CATEGORIES[key][0], "source": source, "title": title,
            "detail": (desc or "")[:240], "url": url, "published": published, "timing_text": timing_text,
            "minutes_from_onset": minutes,
            "temporal": round(_temporal(minutes), 3), "primary": primary, "relevance": mat,
            "magnitude": size_fit, "independence": 0.6, "_multi": n_sources >= 2}


def _conf(c: Dict) -> float:
    if c["relevance"] <= 0:
        return 0.0
    v = 100 * (0.35 * c["temporal"] + 0.30 * c["relevance"] + 0.15 * c["primary"] + 0.10 * c["magnitude"]
               + 0.10 * c["independence"])
    v *= c.get("penalty", 1.0)
    if c["relevance"] < 0.5:
        v = min(v, LOW_CAP)
    return round(v, 1)


def render_catalyst(cat: Optional[Dict]) -> List[str]:
    if not cat or cat.get("status") in (None, "NOT_ANALYSED"):
        return ["Why is it moving?  not analysed"]
    if cat["status"] == "ERROR" or not cat.get("top") and cat["status"] != "NONE_FOUND":
        return ["Why is it moving?  catalyst check failed - see filings/news above"]
    if cat["status"] == "NONE_FOUND":
        ch = cat.get("checked", {})
        return [f"Why is it moving?  NO CATALYST FOUND - checked {ch.get('filings', 0)} filing(s), "
                f"{ch.get('deals', 0)} deal(s), {ch.get('news_events', 0)} news item(s); unexplained so far "
                f"(sector flows / rumour / large orders?) - re-checked at +15/+30/+60 min"]
    t = cat["top"]
    word = {"HIGH": "", "MEDIUM": "likely - ", "LOW": "POSSIBLE, not confirmed - "}[cat["status"]]
    out = [f"Why is it moving?  {word}{t['category_name'].upper()}  [{cat['status']} {t['confidence']:.0f}/100]",
           f"   {t['source']} ({t['timing_text'] or 'time n/a'}): {t['title'][:110]}"]
    if t.get("url"):
        out.append(f"   {t['url']}")
    seen, others = {t["category"]}, []
    for c in cat.get("candidates", [])[1:]:
        if c["label"] != "NONE" and c["category"] not in seen:
            seen.add(c["category"])
            others.append(c)
    others = others[:2]
    for c in others:
        out.append(f"   also: {c['category_name']} [{c['label']} {c['confidence']:.0f}] - {c['title'][:80]}")
    return out


def snap_from_payload(p: Dict) -> Dict:
    """Minimal `snap` for classify() from a stored alert payload (back-tests, re-checks)."""
    d = 1 if p.get("direction") == "UP" else -1
    return {"as_of": p.get("as_of"), "direction": d,
            "price": {"move_pct": p.get("abnormal_move_pct"), "ret_prev_close_pct": p.get("return_pct"),
                      "price": p.get("price"), "prev_close": p.get("prev_close"), "move_direction": d}}
