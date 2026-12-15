"""F&O / COMMODITY / CURRENCY DATA CHECK - does this Kite login give futures & options data?

  python scripts/fno_check.py

Read-only, ~10 API requests, ~20 seconds, safe next to the running scanner. Nothing is written except
Kite's instrument lists in data/ (cached for the day), no orders. Checks:
  1. NFO instrument list: index + stock futures, options (expiries, count)
  2. live quotes WITH open interest: NIFTY near-month future, one stock future, ATM Nifty call + put
  3. basis: future vs spot (premium %, and annualised cost of carry)
  4. today's 1-minute candles WITH open interest for the stock future (needed for OI research)
  5. MCX (crude oil, gold) and CDS (USDINR) quotes - only if your account gets those segments
"""
import _bootstrap  # noqa: F401
import os
import sys
import time
from datetime import date

import pandas as pd

from app.config import load_config
from app.data.market.kite import IST, TokenStore

OK, BAD, INFO = "[ OK ]", "[FAIL]", "[info]"
STOCK = "RELIANCE"


def naive(ts):
    return pd.Timestamp(ts).tz_convert(IST).tz_localize(None).to_pydatetime()


def nearest(df: pd.DataFrame, today: date) -> pd.DataFrame:
    df = df[pd.to_datetime(df["expiry"]).dt.date >= today]
    return df.sort_values("expiry")


def front_future(nfo: pd.DataFrame, name: str, today: date):
    f = nearest(nfo[(nfo["name"] == name) & (nfo["instrument_type"] == "FUT")], today)
    return f.iloc[0] if len(f) else None


def carry(spot: float, fut: float, expiry, today: date):
    days = max((pd.Timestamp(expiry).date() - today).days, 1)
    prem = (fut / spot - 1) * 100
    return prem, prem * 365 / days, days


def quote_line(sym: str, q: dict) -> str:
    oi = q.get("oi")
    ts = q.get("last_trade_time") or q.get("timestamp")
    return (f"{sym:32s} LTP {q.get('last_price', 0):>12,.2f}" + (f"   OI {oi:>14,.0f}" if oi else "")
            + (f"   ({pd.Timestamp(ts):%d-%b %H:%M})" if ts else ""))


def main():
    cfg = load_config()
    api_key = os.environ.get("KITE_API_KEY", "").strip()
    token = TokenStore(cfg.resolve_path(cfg.market_data.kite.token_file)).load()
    if not api_key or not token:
        sys.exit(f"{BAD} Kite login nahi mila - pehle scanner_kite.ps1 ya kite_login.py chalao")
    from kiteconnect import KiteConnect
    kite = KiteConnect(api_key=api_key, timeout=20)
    kite.set_access_token(token)
    now = pd.Timestamp.now(tz=IST)
    today = now.date()
    cache = cfg.resolve_path("data")

    def instruments(ex):
        f = cache / f"kite_instruments_{ex}_{today}.csv"
        if f.exists():
            return pd.read_csv(f)
        rows = kite.instruments(ex)
        df = pd.DataFrame(rows)
        if len(df):
            df[["instrument_token", "tradingsymbol", "name", "expiry", "strike", "instrument_type", "segment",
                "lot_size", "exchange"]].to_csv(f, index=False)
            for old in cache.glob(f"kite_instruments_{ex}_*.csv"):
                if old != f:
                    try:
                        old.unlink()
                    except OSError:
                        pass
        return df

    # 1. instrument list ------------------------------------------------------------------------------
    try:
        nfo = instruments("NFO")
        fut = nfo[nfo["instrument_type"] == "FUT"]
        opt = nfo[nfo["instrument_type"].isin(["CE", "PE"])]
        print(f"{OK} 1. NFO list: {fut['name'].nunique()} futures underlyings ({len(fut)} contracts), "
              f"{len(opt):,} option contracts, expiries {sorted(fut['expiry'].astype(str).unique())[:3]}")
    except Exception as exc:
        sys.exit(f"{BAD} 1. NFO instrument list nahi mila: {exc}")
    time.sleep(0.4)

    # 2. quotes with OI ----------------------------------------------------------------------------------
    nifty_f, stock_f = front_future(nfo, "NIFTY", today), front_future(nfo, STOCK, today)
    syms = {}
    if nifty_f is not None:
        syms["NIFTY fut"] = f"NFO:{nifty_f['tradingsymbol']}"
    if stock_f is not None:
        syms[f"{STOCK} fut"] = f"NFO:{stock_f['tradingsymbol']}"
    syms["NIFTY spot"], syms[f"{STOCK} spot"] = "NSE:NIFTY 50", f"NSE:{STOCK}"
    q = {}
    try:
        q = kite.quote(*syms.values())
    except Exception as exc:
        print(f"{BAD} 2. quote request failed: {exc}")
    time.sleep(1.1)
    spot = q.get("NSE:NIFTY 50", {}).get("last_price")
    if spot and nifty_f is not None:
        o = nearest(nfo[(nfo["name"] == "NIFTY") & nfo["instrument_type"].isin(["CE", "PE"])], today)
        if len(o):
            exp = o["expiry"].iloc[0]
            o = o[o["expiry"] == exp]
            atm = o.iloc[(o["strike"] - spot).abs().argsort()]["strike"].iloc[0]
            for typ in ("CE", "PE"):
                r = o[(o["strike"] == atm) & (o["instrument_type"] == typ)]
                if len(r):
                    syms[f"NIFTY {atm:.0f} {typ} ({exp})"] = f"NFO:{r['tradingsymbol'].iloc[0]}"
            try:
                q.update(kite.quote(*[s for k, s in syms.items() if "CE" in k or "PE" in k]))
            except Exception as exc:
                print(f"{BAD} 2. option quote failed: {exc}")
            time.sleep(1.1)
    got_oi = False
    for k, s in syms.items():
        if s in q:
            print(f"{OK} 2. {quote_line(k, q[s])}")
            got_oi |= bool(q[s].get("oi"))
        else:
            print(f"{BAD} 2. {k}: no quote")
    print(f"{OK if got_oi else BAD} 2. open interest in quotes: {'yes' if got_oi else 'NO'}")

    # 3. basis ---------------------------------------------------------------------------------------------
    for name, f_row, spot_sym in (("NIFTY", nifty_f, "NSE:NIFTY 50"), (STOCK, stock_f, f"NSE:{STOCK}")):
        fs = f"NFO:{f_row['tradingsymbol']}" if f_row is not None else None
        if fs in q and spot_sym in q and q[spot_sym].get("last_price"):
            prem, ann, days = carry(q[spot_sym]["last_price"], q[fs]["last_price"], f_row["expiry"], today)
            if abs(prem) > 10:
                print(f"{BAD} 3. {name} basis {prem:+.1f}% - implausible, spot/future mapping check karo")
                continue
            print(f"{OK} 3. {name} basis: future {prem:+.2f}% vs spot, {days} days to expiry "
                  f"= {ann:+.1f}% a year cost of carry")

    # 4. minute candles with OI ---------------------------------------------------------------------------------
    if stock_f is not None:
        try:
            start = now.normalize() - pd.Timedelta(days=5)
            rows = kite.historical_data(int(stock_f["instrument_token"]), naive(start), naive(now), "minute", oi=True)
            m = pd.DataFrame(rows)
            if len(m) and "oi" in m:
                last = m.iloc[-1]
                print(f"{OK} 4. {stock_f['tradingsymbol']} minute candles with OI: {len(m)} bars, last "
                      f"{pd.Timestamp(last['date']):%d-%b %H:%M} close {last['close']:,.2f} OI {last['oi']:,.0f}")
            else:
                print(f"{BAD} 4. minute candles came without OI")
        except Exception as exc:
            print(f"{BAD} 4. minute candles with OI failed: {exc}")
        time.sleep(0.4)

    # 5. commodities / currency ------------------------------------------------------------------------------
    for ex, names in (("MCX", ["CRUDEOIL", "GOLD"]), ("CDS", ["USDINR"])):
        try:
            ins = instruments(ex)
            syms5 = []
            for n in names:
                f = nearest(ins[(ins["name"] == n) & (ins["instrument_type"] == "FUT")], today)
                if len(f):
                    syms5.append(f"{ex}:{f['tradingsymbol'].iloc[0]}")
            if not syms5:
                print(f"{INFO} 5. {ex}: koi future nahi mila")
                continue
            q5 = kite.quote(*syms5)
            time.sleep(1.1)
            for s in syms5:
                print(f"{OK if s in q5 else BAD} 5. {quote_line(s, q5.get(s, {})) if s in q5 else s + ': no quote'}")
        except Exception as exc:
            print(f"{INFO} 5. {ex}: data nahi mila ({exc}) - shayad yeh segment aapke account/plan mein nahi")
    print("\ndone. Read-only: koi order nahi, koi database change nahi.")


if __name__ == "__main__":
    main()
