"""Practice book - its own SQLite file (data/practice/practice.db).

Completely separate from the scanner databases and from the risk engine's real book.
Tables: portfolios (name, strategy, rules, settings), settings (app state), trades, decisions
(take / skip with your reason), outcomes (report-card cache).

Multiple portfolios (27-Oct-2026): every trade / decision belongs to a portfolio. An older book is
migrated once on open: a backup copy is made first, then all old trades go to portfolio "Main".
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from dataclasses import asdict, fields
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

from app.practice.engine import PortfolioRules, PracticeSettings
from app.practice.feed import IST, PROJECT_ROOT

DEFAULT_PATH = PROJECT_ROOT / "data" / "practice" / "practice.db"
MAIN = "Main"

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS portfolios (
    name TEXT PRIMARY KEY, strategy TEXT, rules TEXT, settings TEXT, created_at TEXT,
    archived INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    portfolio TEXT DEFAULT 'Main',
    mode TEXT, session TEXT, scanner TEXT, day TEXT,
    alert_id TEXT, ticker TEXT, direction INTEGER,
    created_at TEXT,
    entry_ts TEXT, entry_price REAL, qty INTEGER,
    sl_initial REAL, sl REAL, target REAL,
    grade TEXT, catalyst_status TEXT, score_at_entry REAL, move_at_entry REAL,
    setup TEXT, reason TEXT,
    status TEXT DEFAULT 'open',
    exit_ts TEXT, exit_price REAL, exit_reason TEXT,
    gross_pnl REAL, charges REAL, net_pnl REAL, r_mult REAL, mfe_pct REAL, mae_pct REAL,
    lesson TEXT
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    portfolio TEXT DEFAULT 'Main',
    mode TEXT, session TEXT, scanner TEXT, day TEXT, alert_id TEXT, ticker TEXT,
    decision TEXT, reason TEXT, decided_at TEXT, clock_ts TEXT,
    UNIQUE(portfolio, session, alert_id)
);
CREATE TABLE IF NOT EXISTS outcomes (
    alert_id TEXT, scanner TEXT, plan TEXT, result TEXT,
    PRIMARY KEY (alert_id, scanner, plan)
);
"""


class PracticeStore:
    def __init__(self, path: Path = DEFAULT_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._migrate()
        with self._con() as c:
            c.executescript(SCHEMA)
        self._ensure_main()

    # ------------------------------------------------------------------ one-time upgrade
    def _cols(self, c, table: str) -> List[str]:
        return [r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()]

    def _migrate(self) -> None:
        """Old single-book file -> add the portfolio column (old rows = Main). Backup first."""
        if not self.path.exists():
            return
        con = sqlite3.connect(self.path, timeout=15)
        try:
            old_t = self._cols(con, "trades")
            old_d = self._cols(con, "decisions")
        finally:
            con.close()
        need_t = bool(old_t) and "portfolio" not in old_t
        need_d = bool(old_d) and "portfolio" not in old_d
        if not (need_t or need_d):
            return
        bak = self.path.with_name(f"{self.path.stem}_before_portfolios_{pd.Timestamp.now():%Y%m%d_%H%M%S}.db")
        shutil.copy2(self.path, bak)
        con = sqlite3.connect(self.path, timeout=15)
        try:
            with con:
                if need_t:
                    con.execute("ALTER TABLE trades ADD COLUMN portfolio TEXT DEFAULT 'Main'")
                    con.execute("UPDATE trades SET portfolio = 'Main' WHERE portfolio IS NULL")
                if need_d:   # the UNIQUE rule changes, so the small table is rebuilt
                    con.execute("ALTER TABLE decisions RENAME TO decisions_old")
                    con.execute("""CREATE TABLE decisions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, portfolio TEXT DEFAULT 'Main',
                        mode TEXT, session TEXT, scanner TEXT, day TEXT, alert_id TEXT, ticker TEXT,
                        decision TEXT, reason TEXT, decided_at TEXT, clock_ts TEXT,
                        UNIQUE(portfolio, session, alert_id))""")
                    con.execute("""INSERT INTO decisions (id, portfolio, mode, session, scanner, day, alert_id, ticker,
                        decision, reason, decided_at, clock_ts) SELECT id, 'Main', mode, session, scanner, day,
                        alert_id, ticker, decision, reason, decided_at, clock_ts FROM decisions_old""")
                    con.execute("DROP TABLE decisions_old")
        finally:
            con.close()
        self.migrated_backup = bak

    def _ensure_main(self) -> None:
        with self._con() as c:
            if c.execute("SELECT COUNT(*) FROM portfolios").fetchone()[0]:
                return
            row = c.execute("SELECT value FROM settings WHERE key='practice'").fetchone()
            c.execute("INSERT INTO portfolios (name, strategy, rules, settings, created_at) VALUES (?,?,?,?,?)",
                      (MAIN, "Pehla portfolio (purane saare trades isi mein hain)", json.dumps(asdict(PortfolioRules())),
                       row["value"] if row else json.dumps(asdict(PracticeSettings())),
                       pd.Timestamp.now(tz=IST).isoformat()))

    # ------------------------------------------------------------------ portfolios
    def portfolios(self, include_archived: bool = False) -> pd.DataFrame:
        q = "SELECT * FROM portfolios" + ("" if include_archived else " WHERE archived = 0")
        with self._con() as c:
            return pd.read_sql_query(q + " ORDER BY created_at", c)

    def portfolio_names(self, include_archived: bool = False) -> List[str]:
        return self.portfolios(include_archived)["name"].tolist()

    def create_portfolio(self, name: str, strategy: str = "", settings: Optional[PracticeSettings] = None,
                         rules: Optional[PortfolioRules] = None) -> str:
        name = (name or "").strip()
        if not name or len(name) > 40:
            raise ValueError("Naam 1-40 characters ka hona chahiye.")
        if name.lower() in (n.lower() for n in self.portfolio_names(include_archived=True)):
            raise ValueError(f"'{name}' naam ka portfolio pehle se hai.")
        with self._con() as c:
            c.execute("INSERT INTO portfolios (name, strategy, rules, settings, created_at) VALUES (?,?,?,?,?)",
                      (name, strategy or "", json.dumps(asdict(rules or PortfolioRules())),
                       json.dumps(asdict(settings or PracticeSettings())), pd.Timestamp.now(tz=IST).isoformat()))
        return name

    def update_portfolio(self, name: str, strategy: Optional[str] = None, archived: Optional[bool] = None) -> None:
        with self._con() as c:
            if strategy is not None:
                c.execute("UPDATE portfolios SET strategy = ? WHERE name = ?", (strategy, name))
            if archived is not None:
                if archived and name == MAIN:
                    raise ValueError("Main portfolio hide nahi ho sakta.")
                c.execute("UPDATE portfolios SET archived = ? WHERE name = ?", (1 if archived else 0, name))

    def portfolio_info(self, name: str) -> Dict[str, object]:
        with self._con() as c:
            row = c.execute("SELECT * FROM portfolios WHERE name = ?", (name,)).fetchone()
        return dict(row) if row else {}

    def load_rules(self, portfolio: str = MAIN) -> PortfolioRules:
        raw = self.portfolio_info(portfolio).get("rules")
        try:
            d = json.loads(raw) if raw else {}
            known = {f.name for f in fields(PortfolioRules)}
            return PortfolioRules(**{k: v for k, v in d.items() if k in known})
        except Exception:
            return PortfolioRules()

    def save_rules(self, r: PortfolioRules, portfolio: str = MAIN) -> None:
        with self._con() as c:
            c.execute("UPDATE portfolios SET rules = ? WHERE name = ?", (json.dumps(asdict(r)), portfolio))

    def _con(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, timeout=15)
        con.row_factory = sqlite3.Row
        return con

    # ------------------------------------------------------------------ settings
    def load_settings(self, portfolio: str = MAIN) -> PracticeSettings:
        raw_txt = self.portfolio_info(portfolio).get("settings")
        s = PracticeSettings()
        if raw_txt:
            try:
                raw = json.loads(raw_txt)
                known = {f.name for f in fields(PracticeSettings)}
                s = PracticeSettings(**{k: v for k, v in raw.items() if k in known})
            except Exception:
                pass
        return s

    def save_settings(self, s: PracticeSettings, portfolio: str = MAIN) -> None:
        with self._con() as c:
            c.execute("UPDATE portfolios SET settings = ? WHERE name = ?", (json.dumps(asdict(s)), portfolio))
            if portfolio == MAIN:   # keep the old key in step (older app versions read it)
                c.execute("INSERT OR REPLACE INTO settings(key, value) VALUES ('practice', ?)", (json.dumps(asdict(s)),))

    def get(self, key: str, default=None):
        with self._con() as c:
            row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def put(self, key: str, value) -> None:
        with self._con() as c:
            c.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)", (key, json.dumps(value)))

    # ------------------------------------------------------------------ sessions
    @staticmethod
    def new_session_id(mode: str, day: str) -> str:
        return f"{mode}-{day}-{uuid.uuid4().hex[:6]}"

    # ------------------------------------------------------------------ trades
    def add_trade(self, **kw) -> int:
        kw.setdefault("portfolio", MAIN)
        kw.setdefault("created_at", pd.Timestamp.now(tz=IST).isoformat())
        kw.setdefault("sl", kw.get("sl_initial"))
        for k in ("entry_ts",):
            if isinstance(kw.get(k), pd.Timestamp):
                kw[k] = kw[k].isoformat()
        cols = ", ".join(kw)
        q = ", ".join("?" for _ in kw)
        with self._con() as c:
            cur = c.execute(f"INSERT INTO trades ({cols}) VALUES ({q})", list(kw.values()))
            return int(cur.lastrowid)

    def update_trade(self, trade_id: int, **kw) -> None:
        if not kw:
            return
        kw = {k: (v.isoformat() if isinstance(v, pd.Timestamp) else v) for k, v in kw.items()}
        sets = ", ".join(f"{k} = ?" for k in kw)
        with self._con() as c:
            c.execute(f"UPDATE trades SET {sets} WHERE id = ?", list(kw.values()) + [trade_id])

    def delete_trade(self, trade_id: int) -> None:
        with self._con() as c:
            c.execute("DELETE FROM trades WHERE id = ?", (trade_id,))

    def trades(self, mode: Optional[str] = None, session: Optional[str] = None,
               status: Optional[str] = None, day: Optional[str] = None,
               portfolio: Optional[str] = None) -> pd.DataFrame:
        """portfolio=None -> all portfolios."""
        q, p = "SELECT * FROM trades WHERE 1=1", []
        for col, val in (("mode", mode), ("session", session), ("status", status), ("day", day),
                         ("portfolio", portfolio)):
            if val is not None:
                q += f" AND {col} = ?"
                p.append(val)
        with self._con() as c:
            df = pd.read_sql_query(q + " ORDER BY id", c, params=p)
        for col in ("entry_ts", "exit_ts"):
            if not df.empty:
                df[col] = pd.to_datetime(df[col], format="mixed", errors="coerce", utc=True).dt.tz_convert(IST)
        return df

    def realised_today(self, mode: str, session: Optional[str], day: str, portfolio: str = MAIN) -> float:
        df = self.trades(mode=mode, session=session if mode == "replay" else None, status="closed", day=day,
                         portfolio=portfolio)
        return float(df["net_pnl"].sum()) if not df.empty else 0.0

    def trades_count(self, mode: str, session: Optional[str], day: str, portfolio: str = MAIN) -> int:
        return len(self.trades(mode=mode, session=session if mode == "replay" else None, day=day,
                               portfolio=portfolio))

    # ------------------------------------------------------------------ decisions
    def decide(self, mode: str, session: str, scanner: str, day: str, alert_id: str, ticker: str,
               decision: str, reason: str = "", clock_ts: Optional[pd.Timestamp] = None,
               portfolio: str = MAIN) -> None:
        with self._con() as c:
            c.execute("INSERT OR REPLACE INTO decisions (portfolio, mode, session, scanner, day, alert_id, ticker, "
                      "decision, reason, decided_at, clock_ts) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (portfolio, mode, session, scanner, day, alert_id, ticker, decision, reason,
                       pd.Timestamp.now(tz=IST).isoformat(), clock_ts.isoformat() if clock_ts is not None else None))

    def decisions(self, session: Optional[str] = None, mode: Optional[str] = None,
                  portfolio: Optional[str] = None) -> pd.DataFrame:
        q, p = "SELECT * FROM decisions WHERE 1=1", []
        if portfolio is not None:
            q += " AND portfolio = ?"
            p.append(portfolio)
        if session is not None:
            q += " AND session = ?"
            p.append(session)
        if mode is not None:
            q += " AND mode = ?"
            p.append(mode)
        with self._con() as c:
            return pd.read_sql_query(q + " ORDER BY id", c, params=p)

    # ------------------------------------------------------------------ outcome cache
    def get_outcome(self, alert_id: str, scanner: str, plan: str) -> Optional[dict]:
        with self._con() as c:
            row = c.execute("SELECT result FROM outcomes WHERE alert_id=? AND scanner=? AND plan=?",
                            (alert_id, scanner, plan)).fetchone()
        return json.loads(row["result"]) if row else None

    def put_outcome(self, alert_id: str, scanner: str, plan: str, result: dict) -> None:
        with self._con() as c:
            c.execute("INSERT OR REPLACE INTO outcomes VALUES (?,?,?,?)",
                      (alert_id, scanner, plan, json.dumps(result, default=str)))
