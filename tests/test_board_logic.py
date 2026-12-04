import random
from datetime import datetime

import pytest

from departures_board import flap
from departures_board.mock import MockProvider
from departures_board.models import Status
from departures_board.parser import normalise_notice, parse_board, parse_status


# --- etd parsing ----------------------------------------------------------
@pytest.mark.parametrize("std,etd,cancelled,status,late", [
    ("07:42", "On time", False, Status.ON_TIME, 0),
    ("07:42", "Delayed", False, Status.DELAYED_UNKNOWN, 0),
    ("07:42", "Cancelled", False, Status.CANCELLED, 0),
    ("07:42", "07:50", False, Status.DELAYED, 8),
    ("23:55", "00:05", False, Status.DELAYED, 10),
    ("07:42", "banana", False, Status.UNKNOWN, 0),
    ("07:42", "On time", True, Status.CANCELLED, 0),
])
def test_parse_status(std, etd, cancelled, status, late):
    assert parse_status(std, etd, cancelled) == (status, late)


def test_parse_board_shape_and_notices():
    data = {"generatedAt": "2026-11-19T08:00:00", "locationName": "Leeds", "crs": "LDS",
            "nrccMessages": [{"value": "<p>Lifts  <b>out</b> of use .</p>"},
                             {"value": "Lifts out   of use."}],
            "trainServices": [
                {"serviceID": "a", "std": "08:05", "etd": "08:13", "platform": "2",
                 "destination": [{"locationName": "Edinburgh"}], "operator": "LNER", "delayReason": "x"},
                {"serviceID": "b", "std": "08:10", "etd": "Cancelled", "isCancelled": True,
                 "destination": [{"locationName": "York"}], "cancelReason": "crew"},
                "junk"]}
    b = parse_board(data)
    assert [s.service_id for s in b.services] == ["a", "b"]
    assert b.services[0].minutes_late == 8 and b.services[0].platform == "2"
    assert b.services[1].platform is None and b.services[1].reason == "crew"
    assert [n.text for n in b.notices] == ["Lifts out of use."]   # tags stripped, deduped


def test_parse_board_tolerates_garbage():
    assert parse_board(None).services == []
    assert parse_board({"trainServices": None}).services == []


def test_normalise_notice():
    assert normalise_notice("<p>A&nbsp;<i>b</i> .</p>") == "A b."


# --- flap logic -----------------------------------------------------------
def test_only_changed_cells_flagged():
    old = [["AAA", "BBB"], ["CCC", "DDD"]]
    new = [["AAA", "BXB"], ["CCC", "DDD"]]
    assert flap.changed_cells(old, new) == {(0, 1)}
    assert flap.changed_cells(old, old) == set()
    assert len(flap.changed_cells(None, new)) == 4


def test_flap_frames_settle_on_target_within_half_second():
    rng = random.Random(1)
    frames = flap.flap_frames("ON TIME    ", "CANCELLED  ", rng)
    assert frames[-1] == "CANCELLED  "
    assert len(frames) * flap.FRAME_MS < 500
    assert all(len(f) == 11 for f in frames)
    assert frames[0] != frames[-1]


def test_flap_frames_unchanged_cell_is_single_frame_and_spaces_do_not_flip():
    assert flap.flap_frames("ABC", "ABC") == ["ABC"]
    for f in flap.flap_frames("AB ", "XY ", random.Random(2)):
        assert f[2] == " "


def test_board_cells_padded_to_fixed_grid():
    b = parse_board({"trainServices": [{"serviceID": "a", "std": "08:05", "etd": "On time",
                                        "destination": [{"locationName": "A very long destination name"}]}]})
    grid = flap.board_cells(b.services)
    assert len(grid) == flap.ROWS
    assert all(len(cell) == w for row in grid for cell, (_, w) in zip(row, flap.COLUMNS))
    assert grid[0][1] == "A VERY LONG DESTINATIO"
    assert grid[5][0] == "     "


def test_status_classes():
    b = parse_board({"trainServices": [
        {"serviceID": "1", "std": "08:00", "etd": "On time", "destination": [{"locationName": "X"}]},
        {"serviceID": "2", "std": "08:00", "etd": "08:09", "destination": [{"locationName": "X"}]},
        {"serviceID": "3", "std": "08:00", "etd": "Cancelled", "destination": [{"locationName": "X"}]}]})
    assert [flap.status_class(s) for s in b.services] == [flap.OK, flap.LATE, flap.CANCELLED]


# --- mock provider --------------------------------------------------------
def test_mock_board_is_parseable_and_filterable():
    mp = MockProvider(seed=3, now=lambda: datetime(2026, 11, 19, 8, 0, 30))
    b = mp.fetch("YRK", "departures")
    assert len(b.services) == 10 and b.station_name == "York"
    assert all(s.status is Status.ON_TIME for s in b.services)  # first polls are stable
    filtered = mp.fetch("YRK", "departures", "KGX")
    assert filtered.services and all(s.place == "London Kings Cross" for s in filtered.services)
    arr = mp.fetch("YRK", "arrivals")
    assert arr.kind == "arrivals" and arr.services


def test_mock_evolves_over_polls():
    mp = MockProvider(seed=5, now=lambda: datetime(2026, 11, 19, 8, 0, 30))
    seen = set()
    for _ in range(60):
        seen |= {s.status for s in mp.fetch("YRK").services}
    assert Status.DELAYED in seen and Status.CANCELLED in seen
