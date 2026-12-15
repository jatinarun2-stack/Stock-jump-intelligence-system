"""Map news headlines/snippets to tickers in the universe.

Rules (deliberately conservative - a wrong match is worse than a miss):
* company names are matched case-insensitively as whole words
* short symbols (TCS, SBI, ITC, HUL, RIL, M&M) are matched case-sensitively as whole words
* a mention that sits inside an `exclude` phrase ("SBI Life", "NTPC Green") does not count
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd
import yaml

SUFFIX = re.compile(r"\b(ltd\.?|limited|corporation|corp\.?|company|co\.?|inc\.?)$", re.I)


def _wb(term: str) -> str:
    """Whole-word regex that also works for terms containing & ' . -"""
    esc = re.escape(term).replace(r"\ ", r"\s+")
    return rf"(?<![A-Za-z0-9&]){esc}(?![A-Za-z0-9&])"


@dataclass
class CompanyPatterns:
    ticker: str
    names: List[str]
    symbols: List[str]
    excludes: List[str]
    name_re: Optional[re.Pattern] = None
    sym_re: Optional[re.Pattern] = None
    excl_re: Optional[re.Pattern] = None

    def compile(self):
        if self.names:
            self.name_re = re.compile("|".join(_wb(n) for n in sorted(self.names, key=len, reverse=True)), re.I)
        if self.symbols:
            self.sym_re = re.compile("|".join(_wb(s) for s in self.symbols))
        if self.excludes:
            self.excl_re = re.compile("|".join(_wb(e) for e in self.excludes), re.I)
        return self


class EntityMatcher:
    def __init__(self, universe: pd.DataFrame, aliases_path: Optional[str | Path] = None):
        aliases: Dict[str, dict] = {}
        if aliases_path and Path(aliases_path).exists():
            aliases = yaml.safe_load(Path(aliases_path).read_text(encoding="utf-8")) or {}
        self.companies: Dict[str, CompanyPatterns] = {}
        for rec in universe.to_dict("records"):
            t = rec["ticker"]
            a = aliases.get(t, {}) or {}
            names = list(a.get("names") or [])
            symbols = list(a.get("symbols") or [])
            if not names and "names" not in a:            # fall back to the CSV name
                base = SUFFIX.sub("", str(rec.get("name", ""))).strip().rstrip(".,")
                if base:
                    # very short all-caps names ("ACC", "ABB") behave like symbols: match case-sensitively
                    (symbols if (len(base) <= 5 and base.isupper()) else names).append(base)
            self.companies[t] = CompanyPatterns(t, names, symbols, list(a.get("exclude") or [])).compile()

    def query_terms(self, ticker: str) -> List[str]:
        """Phrases to use in search queries (longest, most specific first)."""
        c = self.companies[ticker]
        terms = sorted(c.names, key=len, reverse=True)[:2] + [s for s in c.symbols if len(s) >= 3][:1]
        return terms or [ticker]

    def match(self, text: str) -> List[str]:
        """Tickers mentioned in `text`. When one company's mention lies inside a longer mention of another
        company ("Bank of India" inside "State Bank of India"), only the longer one counts."""
        if not text:
            return []
        hits = []   # (start, end, ticker)
        for t, c in self.companies.items():
            spans = []
            for rx in (c.name_re, c.sym_re):
                if rx is not None:
                    spans += [m.span() for m in rx.finditer(text)]
            if not spans:
                continue
            if c.excl_re is not None:
                ex = [m.span() for m in c.excl_re.finditer(text)]
                spans = [s for s in spans if not any(e0 <= s[0] and s[1] <= e1 for e0, e1 in ex)]
            hits += [(s0, s1, t) for s0, s1 in spans]
        keep = set()
        for s0, s1, t in hits:
            inside_other = any(o0 <= s0 and s1 <= o1 and (o1 - o0) > (s1 - s0) and ot != t for o0, o1, ot in hits)
            if not inside_other:
                keep.add(t)
        return [t for t in self.companies if t in keep]

    def match_item(self, headline: str, snippet: str = "") -> List[str]:
        """Headline matches are trusted; snippet-only matches are added only when the headline names
        no company (avoids 'also mentioned' noise in market wrap-ups)."""
        hl = self.match(headline)
        return hl if hl else self.match(snippet)
