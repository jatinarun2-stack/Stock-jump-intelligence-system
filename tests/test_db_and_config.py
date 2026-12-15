import json

import pandas as pd
import pytest
import yaml

from app.config import load_config
from app.database.repository import Repository
from app.database import schema


def test_schema_creates_all_tables():
    repo = Repository("sqlite:///:memory:")
    expected = {"stocks", "company_metadata", "price_data", "volume_profiles", "scan_runs", "detections",
                "alerts", "alert_updates", "provider_health", "news", "filings", "events", "catalysts",
                "evidence", "fno_data"}
    assert expected <= set(schema.metadata.tables)
    from sqlalchemy import inspect
    assert expected <= set(inspect(repo.engine).get_table_names())


def test_alert_upsert_is_idempotent():
    repo = Repository("sqlite:///:memory:")
    row = dict(alert_id="X-20260929-UP", ticker="X", trade_date="2026-09-29", direction=1,
               first_detected=pd.Timestamp("2026-09-29 10:38", tz="Asia/Kolkata"),
               last_updated=pd.Timestamp("2026-09-29 10:38", tz="Asia/Kolkata"), onset_ts=None,
               peak_score=80, last_score=80, peak_move_pct=5, last_move_pct=5, n_updates=0,
               n_notifications=1, status="open", catalyst_status="NOT_ANALYSED", payload={"a": float("nan")})
    repo.upsert_alert(row)
    repo.upsert_alert({**row, "n_updates": 3})
    df = repo.get_alerts("2026-09-29")
    assert len(df) == 1 and df.iloc[0]["n_updates"] == 3
    assert df.iloc[0]["payload"] == {"a": None}                 # NaN made JSON-safe


def test_yaml_thresholds_change_behaviour(tmp_path):
    base = yaml.safe_load(open(load_config.__globals__["DEFAULT_CONFIG_PATH"]))
    base["alert_thresholds"]["jump_score"] = 55
    base["jump_score"]["ramps"]["price_abnormality"] = {"floor": 2.0, "cap": 6.0}
    p = tmp_path / "c.yaml"
    p.write_text(yaml.safe_dump(base))
    cfg = load_config(p)
    assert cfg.alert_thresholds.jump_score == 55
    assert cfg.jump_score.ramps["price_abnormality"].cap == 6.0


def test_bad_ramp_rejected():
    with pytest.raises(ValueError):
        load_config(overrides={"jump_score": {"ramps": {"price_abnormality": {"floor": 5, "cap": 1}}}})


def test_env_overrides_database(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h/db")
    assert load_config().database.url == "postgresql://u:p@h/db"


def test_json_sink_utf8_atomic_and_recovers_from_empty_file(tmp_path, monkeypatch):
    """Regression (07-Oct-2026, Windows): writing '₹' with the default cp1252 code page failed mid-write,
    leaving 0-byte alert files that then broke every later update."""
    import locale
    from app.alerts.formatter import JSONSink
    sink = JSONSink(tmp_path)
    (tmp_path / "X-20261007-UP.json").write_bytes(b"")                 # the corrupt file seen on Windows
    p = {"alert_id": "X-20261007-UP", "as_of": "t1", "action": "new", "jump_score": 80, "return_pct": 2.1,
         "note": "Price ₹1,266.20 − move ▲"}
    # simulate a Windows default encoding: any write without encoding= would raise here
    real_write = type(tmp_path).write_text

    def strict_write(self, data, encoding=None, *a, **k):
        assert encoding == "utf-8", "file written without explicit UTF-8"
        return real_write(self, data, encoding=encoding, *a, **k)
    monkeypatch.setattr(type(tmp_path), "write_text", strict_write)
    sink.send(p)
    sink.send({**p, "as_of": "t2", "action": "update"})
    data = json.loads((tmp_path / "X-20261007-UP.json").read_text(encoding="utf-8"))
    assert data["note"].startswith("Price ₹") and [h["as_of"] for h in data["history"]] == ["t1", "t2"]
    assert (tmp_path / "X-20261007-UP.json.corrupt").exists()
    assert not list(tmp_path.glob("*.tmp"))
