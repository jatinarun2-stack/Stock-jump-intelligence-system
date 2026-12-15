"""Build a bigger stock universe from NSE's official index-constituent files.

  python scripts/build_universe.py                       # Nifty 500 → config/universe/nifty500.csv
  python scripts/build_universe.py --index nifty200
  python scripts/build_universe.py --activate            # also switch config.yaml to the new file

Source: NSE's published index-constituent CSV (an official download file, fetched once).
Refresh it monthly, since index constituents change.
"""
import _bootstrap  # noqa: F401
import argparse
import io
import re
import sys

import pandas as pd

from app.config import load_config
from app.data.news.base import NewsError
from app.data.news.http import PoliteClient

INDEX_FILES = {
    "nifty50": "ind_nifty50list.csv",
    "nifty100": "ind_nifty100list.csv",
    "nifty200": "ind_nifty200list.csv",
    "nifty500": "ind_nifty500list.csv",
    "midcap150": "ind_niftymidcap150list.csv",
    "smallcap250": "ind_niftysmallcap250list.csv",
}
BASE = "https://nsearchives.nseindia.com/content/indices/"

# NSE "Industry" → (short sector name, sector index usable on Yahoo or "" → peer median of the sector)
SECTORS = {
    "Information Technology": ("IT", "NIFTY_IT"),
    "Healthcare": ("Healthcare", "NIFTY_PHARMA"),
    "Financial Services": ("Financials", ""),
    "Automobile and Auto Components": ("Auto", ""),
    "Fast Moving Consumer Goods": ("FMCG", ""),
    "Metals & Mining": ("Metals", ""),
    "Oil Gas & Consumable Fuels": ("Energy", ""),
    "Power": ("Power", ""),
    "Capital Goods": ("Capital Goods", ""),
    "Chemicals": ("Chemicals", ""),
    "Construction": ("Construction", ""),
    "Construction Materials": ("Construction Materials", ""),
    "Consumer Durables": ("Consumer Durables", ""),
    "Consumer Services": ("Consumer Services", ""),
    "Realty": ("Realty", ""),
    "Telecommunication": ("Telecom", ""),
    "Media Entertainment & Publication": ("Media", ""),
    "Textiles": ("Textiles", ""),
    "Services": ("Services", ""),
    "Diversified": ("Diversified", ""),
    "Forest Materials": ("Forest Materials", ""),
}


def build_rows(raw: str) -> pd.DataFrame:
    """NSE index-constituent CSV text → universe DataFrame."""
    df = pd.read_csv(io.StringIO(raw))
    df.columns = [c.strip() for c in df.columns]
    df = df.rename(columns={"Company Name": "name", "Industry": "industry", "Symbol": "symbol",
                            "Series": "series", "ISIN Code": "isin"})
    df = df[df["series"].astype(str).str.strip() == "EQ"]
    rows = []
    for r in df.to_dict("records"):
        ind = str(r["industry"]).strip()
        sector, sidx = SECTORS.get(ind, (ind, ""))
        rows.append({"ticker": str(r["symbol"]).strip(), "name": str(r["name"]).strip(), "exchange": "NSE",
                     "sector": sector, "sector_index": sidx, "market_cap_cr": "", "isin": str(r["isin"]).strip()})
    return pd.DataFrame(rows).drop_duplicates("ticker").sort_values("ticker")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", default="nifty500", choices=sorted(INDEX_FILES))
    ap.add_argument("--activate", action="store_true", help="point config.yaml universe.file at the new CSV")
    a = ap.parse_args()
    cfg = load_config()
    client = PoliteClient(cfg.news.user_agent, cfg.news.timeout_seconds, cfg.news.respect_robots_txt)
    url = BASE + INDEX_FILES[a.index]
    try:
        raw = client.get(url).text
    except NewsError as exc:
        sys.exit(f"Could not download {url}: {exc}\nDownload it in a browser from niftyindices.com and save it as "
                 f"config/universe/{INDEX_FILES[a.index]}, then re-run with that file present.")
    out = build_rows(raw)
    path = cfg.resolve_path(f"config/universe/{a.index}.csv")
    out.to_csv(path, index=False)
    print(f"wrote {len(out)} stocks to {path}")
    print(out["sector"].value_counts().to_string())

    if a.activate:
        cpath = cfg.resolve_path("config/config.yaml")
        text = cpath.read_text(encoding="utf-8")
        new = re.sub(r"(?m)^(\s*file:\s*)config/universe/\S+", rf"\g<1>config/universe/{a.index}.csv", text, count=1)
        new = re.sub(r"(?m)^(\s*name:\s*)\S+(\s*# label only)", rf"\g<1>{a.index.upper()}\2", new, count=1)
        cpath.write_text(new, encoding="utf-8")
        print(f"config.yaml now uses config/universe/{a.index}.csv")


if __name__ == "__main__":
    main()
