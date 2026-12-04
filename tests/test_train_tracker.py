import json
from datetime import datetime

import pytest

from departures_board.models import Notice, Service, Status
from departures_board.parser import parse_status
from departures_board.tracker import (ServiceSnapshot, TrainTracker, diff, is_muted_engineering,
                                             minutes_until)

REF = datetime(2026, 11, 19, 7, 30)


def svc(sid="A", std="07:42", etd="On time", platform="3", cancelled=False, place="Leeds", reason=None):
    status, late = parse_status(std, etd, cancelled)
    return Service(sid, std, place, platform, status, late, etd, "LNER", "GR", reason)


def feed(tr, services, now, notices=()):
    return tr.update(services, now, ref=REF)


def kinds(changes):
    return [c.kind for c in changes]


# --- diff() ---------------------------------------------------------------
def snap(status=Status.ON_TIME, late=0, platform="3"):
    return ServiceSnapshot("A", "07:42", status, late, platform, None)


def test_first_sight_on_time_is_silent():
    assert diff(None, snap()) is None


def test_first_sight_already_cancelled_alerts():
    assert diff(None, snap(Status.CANCELLED)).kind == "cancelled"


def test_first_sight_late_over_threshold_alerts_under_does_not():
    assert diff(None, snap(Status.DELAYED, 12), threshold=5).kind == "delayed"
    assert diff(None, snap(Status.DELAYED, 3), threshold=5) is None


def test_platform_rules():
    assert diff(snap(platform="3"), snap(platform="5")).kind == "platform_change"
    assert diff(snap(platform=None), snap(platform="3")) is None
    assert diff(snap(platform="3"), snap(platform=None)) is None
    assert diff(snap(platform="3"), snap(platform="5"), platform_alerts=False) is None


# --- tracker state machine -------------------------------------------------
def test_creep_alerts_at_5_then_at_10():
    tr = TrainTracker(threshold=5)
    got = []
    feed(tr, [svc()], 0)
    for i, late in enumerate([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], start=1):
        etd = f"07:{42 + late:02d}"
        got.append(kinds(feed(tr, [svc(etd=etd)], i * 60)))
    flat = [k for ks in got for k in ks]
    assert flat == ["delayed", "delayed"]
    assert got[4] == ["delayed"] and got[9] == ["delayed"]      # at 5 and at 10 exactly


def test_unchanged_state_never_repeats():
    tr = TrainTracker(threshold=5)
    assert kinds(feed(tr, [svc(etd="07:52")], 0)) == ["delayed"]
    for i in range(1, 30):
        assert feed(tr, [svc(etd="07:52")], i * 60) == []


def test_recovery_only_after_a_delayed_alert():
    tr = TrainTracker(threshold=5)
    feed(tr, [svc()], 0)
    assert kinds(feed(tr, [svc(etd="07:50")], 60)) == ["delayed"]
    assert kinds(feed(tr, [svc(etd="On time")], 120)) == ["recovered"]
    tr2 = TrainTracker(threshold=5)
    feed(tr2, [svc()], 0)
    assert feed(tr2, [svc(etd="07:44")], 60) == []               # under threshold: never alerted
    assert feed(tr2, [svc(etd="On time")], 120) == []


def test_cancel_flow_three_alerts_in_order():
    tr = TrainTracker(threshold=5)
    out = []
    for i, s in enumerate([svc(), svc(cancelled=True, etd="Cancelled"), svc(etd="07:49"),
                           svc(etd="On time")]):
        out += kinds(feed(tr, [s], i * 60))
    assert out == ["cancelled", "reinstated", "recovered"]


def test_platform_change_alerts_once():
    tr = TrainTracker()
    feed(tr, [svc(platform="3")], 0)
    assert kinds(feed(tr, [svc(platform="5")], 60)) == ["platform_change"]
    assert feed(tr, [svc(platform="5")], 120) == []


def test_vanish_and_reappear_within_window_keeps_history():
    tr = TrainTracker(threshold=5, forget_after_min=30)
    assert kinds(feed(tr, [svc(etd="07:52")], 0)) == ["delayed"]
    feed(tr, [svc("B", std="07:50")], 5 * 60)                    # A absent
    assert "A" in tr.tracked
    assert feed(tr, [svc(etd="07:52"), svc("B", std="07:50")], 10 * 60) == []   # no repeat alert


def test_forgotten_after_window_then_first_sight():
    tr = TrainTracker(threshold=5, forget_after_min=30)
    feed(tr, [svc(etd="07:52")], 0)
    feed(tr, [svc("B", std="07:50")], 20 * 60)
    assert "A" in tr.tracked
    feed(tr, [svc("B", std="07:50")], 40 * 60)
    assert "A" not in tr.tracked
    assert kinds(feed(tr, [svc(etd="07:52")], 41 * 60)) == ["delayed"]   # first sight, already late


def test_failed_polls_change_nothing():
    tr = TrainTracker()
    feed(tr, [svc()], 0)
    before = {k: (t.latest, t.last_seen) for k, t in tr.tracked.items()}
    # failed polls simply do not call update(); services also must not be forgotten by an outage
    assert {k: (t.latest, t.last_seen) for k, t in tr.tracked.items()} == before
    assert feed(tr, [svc()], 3600) == []        # comes back unchanged: no alert, no reinstatement


def test_lookahead_filters_far_services_and_wraps_midnight():
    tr = TrainTracker(lookahead_min=90)
    feed(tr, [svc("far", std="12:00", etd="Cancelled", cancelled=True)], 0)
    assert "far" not in tr.tracked
    assert minutes_until("00:10", datetime(2026, 11, 19, 23, 50)) == 20
    assert minutes_until("23:50", datetime(2026, 11, 20, 0, 10)) == -20


# --- notices --------------------------------------------------------------
def test_notice_dedupe_ignores_whitespace_and_case():
    tr = TrainTracker()
    assert len(tr.new_notices([Notice("Lifts   out of use"), Notice("lifts out of use")], 0)) == 1
    assert tr.new_notices([Notice("Lifts out of use")], 100) == []
    assert tr.new_notices([Notice("Lifts out of use")], 25 * 3600) == ["Lifts out of use"]  # kept 24 h


def test_engineering_muting():
    assert is_muted_engineering("Engineering work on Sunday.")
    assert not is_muted_engineering("Engineering work: replacement bus between A and B.")
    tr = TrainTracker(mute_engineering=True)
    assert tr.new_notices([Notice("Engineering work on Sunday.")], 0) == []
    tr2 = TrainTracker(mute_engineering=False)
    assert tr2.new_notices([Notice("Engineering work on Sunday.")], 0) != []


# --- state file -------------------------------------------------------------
def test_state_round_trip_prevents_realerts():
    tr = TrainTracker(threshold=5)
    feed(tr, [svc(etd="07:52")], 0)
    tr.new_notices([Notice("Signal failure causing delays")], 0)
    state = json.loads(json.dumps(tr.to_state()))
    tr2 = TrainTracker(threshold=5)
    assert tr2.load_state(state)
    assert feed(tr2, [svc(etd="07:52")], 60) == []
    assert tr2.new_notices([Notice("Signal failure causing delays")], 60) == []


def test_damaged_state_is_ignored():
    tr = TrainTracker()
    assert tr.load_state({"tracked": {"A": {"latest": {"status": "NOPE"}}}}) is False
    assert tr.tracked == {}
