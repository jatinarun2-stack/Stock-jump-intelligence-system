import pandas as pd

from app.alerts.suppression import EventManager

T = lambda hm: pd.Timestamp(f"2026-09-29 {hm}", tz="Asia/Kolkata")  # noqa: E731


def test_one_event_many_updates(cfg):
    em = EventManager(cfg.suppression)
    ev, a = em.process("XYZ", 1, T("10:38"), 72, 3.5, T("10:35"))
    assert a == "new" and ev.alert_id == "XYZ-20260929-UP"
    actions = [em.process("XYZ", 1, T(f"10:{m}"), 75, 4.0, None)[1] for m in range(39, 50)]
    assert set(actions) == {"update"}                    # 11 detections → no new alerts
    assert em.events[("XYZ", 1, "2026-09-29")].n_updates == 11
    assert ev.onset_ts == T("10:35")                     # onset frozen at first detection


def test_escalation_on_move_extension(cfg):
    em = EventManager(cfg.suppression)
    em.process("XYZ", 1, T("10:38"), 72, 3.5, None)
    big = 3.5 + cfg.suppression.escalation_move_pct + 0.1
    assert em.process("XYZ", 1, T("10:40"), 80, big, None)[1] == "update"    # < min interval: no spam
    assert em.process("XYZ", 1, T("10:48"), 80, big, None)[1] == "escalate"


def test_score_escalation_respects_cooldown(cfg):
    em = EventManager(cfg.suppression)
    em.process("XYZ", 1, T("10:38"), 70, 3.5, None)
    assert em.process("XYZ", 1, T("10:45"), 90, 3.6, None)[1] == "update"      # within cooldown
    assert em.process("XYZ", 1, T("11:15"), 90, 3.6, None)[1] == "escalate"    # cooled down


def test_reversal_is_a_new_event(cfg):
    em = EventManager(cfg.suppression)
    em.process("XYZ", 1, T("10:38"), 72, 3.5, None)
    ev, a = em.process("XYZ", -1, T("14:00"), 75, -3.0, None)
    assert a == "new" and ev.alert_id.endswith("-DN")


def test_restart_restores_events_from_database(cfg):
    from app.database.repository import Repository
    repo = Repository("sqlite:///:memory:")
    em = EventManager(cfg.suppression)
    ev, _ = em.process("XYZ", 1, T("10:38"), 72, 3.5, T("10:35"))
    repo.upsert_alert(ev.to_row({"x": 1}))
    # scanner restarts: a fresh EventManager is seeded from the DB
    em2 = EventManager(cfg.suppression)
    assert em2.restore(repo.get_alerts("2026-09-29").to_dict("records")) == 1
    ev2, action = em2.process("XYZ", 1, T("15:18"), 75, 3.8, None)
    assert action == "update"                                   # not announced again as 'new'
    assert ev2.first_detected == T("10:38")                     # original first-detected time kept
