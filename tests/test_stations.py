import logging

from departures_board.stations import find, load_stations, nearest, select_station

STATIONS = load_stations()
HOME = (51.5014, -0.1419)  # an example point in central London


def test_bundled_dataset_loads():
    assert len(STATIONS) > 2000
    assert find(STATIONS, "kgx").name.startswith("London Kings Cross")


def test_nearest_three_sorted_and_plausible():
    out = nearest(STATIONS, 53.9580, -1.0930)  # York station
    assert out[0][0].crs == "YRK"
    assert len(out) == 3
    assert out[0][1] < out[1][1] <= out[2][1]
    assert out[0][1] < 2


def test_unset_home_gives_no_candidates():
    assert nearest(STATIONS, 0.0, 0.0) == []
    assert select_station(STATIONS, 0.0, 0.0).crs is None


def test_manual_override_wins_regardless_of_distance():
    sel = select_station(STATIONS, *HOME, home_crs="kgx")
    assert sel.crs == "KGX" and sel.manual
    assert len(sel.candidates) == 3


def test_auto_preselects_nearest():
    sel = select_station(STATIONS, *HOME)
    assert sel.crs == sel.candidates[0][0].crs and not sel.manual


def test_bad_or_missing_file_never_crashes(tmp_path, caplog):
    with caplog.at_level(logging.WARNING, logger="departures_board"):
        assert load_stations(tmp_path / "nope.csv") == []
    bad = tmp_path / "bad.csv"
    bad.write_bytes(b"\xff\xfe garbage \x00\x01")
    assert load_stations(bad) == []
    assert "Could not load" in caplog.text or "no usable rows" in caplog.text


def test_malformed_rows_skipped(tmp_path):
    f = tmp_path / "s.csv"
    f.write_text("stationName,lat,long,crsCode\nGood,54.0,-1.0,GDD\nBad,x,y,BAD\nShort,1,1,AB\n")
    assert [s.crs for s in load_stations(f)] == ["GDD"]
