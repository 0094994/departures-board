"""Drives the real BoardWindow headlessly (no screen capture) and checks what it displays."""
import tkinter as tk
from datetime import datetime

import pytest

from departures_board.config import Config
from departures_board import flap
from departures_board.board import BoardWindow
from departures_board.mock import MockProvider


@pytest.fixture
def win(tmp_path):
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    mp = MockProvider(seed=7, now=lambda: datetime(2026, 11, 19, 8, 0, 30))
    cfg = Config(lat=51.5014, lon=-0.1419, home_crs="YRK")   # home set to a station far from the coordinates
    w = BoardWindow(root, cfg, state_path=tmp_path / "w.json", provider=mp)
    w.win.geometry("900x600")
    w.open()
    root.update()
    yield root, w
    w.destroy()
    root.destroy()


def row_text(w, r):
    return [("".join(w.canvas.itemcget(t, "text") for t, _ in w.cells[(r, c)])) for c in range(len(flap.COLUMNS))]


def pump(root, ms):
    import time
    end = time.time() + ms / 1000
    while time.time() < end:
        root.update()
        time.sleep(0.01)


def test_board_shows_live_rows_after_first_poll(win):
    root, w = win
    pump(root, 1500)
    assert row_text(w, 0)[1].strip() == "NEWCASTLE"
    assert row_text(w, 0)[3].strip() == "ON TIME"
    assert w.canvas.itemcget(w.cells[(0, 3)][0][0], "fill") == "#5ee08a"   # green status only
    assert w.canvas.itemcget(w.cells[(0, 1)][0][0], "fill") == "#ffb000"   # amber elsewhere
    assert "Last updated" in w.status.get()


def test_only_changed_cells_animate(win):
    root, w = win
    pump(root, 1500)
    before = w.target
    # second board identical except row 2 platform
    board = w.board
    from dataclasses import replace
    svcs = list(board.services)
    svcs[2] = replace(svcs[2], platform="9")
    board.services = svcs
    w._render(board)
    assert len(w._jobs) > 0
    jobs_for_changed = len(w._jobs)
    # an unchanged re-render schedules no animation at all
    pump(root, 700)
    w._render(board)
    assert w._jobs == [] and jobs_for_changed <= flap.MAX_FRAMES
    assert row_text(w, 2)[2].strip() == "9"


def test_tabs_polling_stops_when_hidden_and_geometry_saved(win, tmp_path):
    root, w = win
    pump(root, 800)
    w.set_kind("arrivals")
    pump(root, 1200)
    assert w.kind == "arrivals" and w.board.kind == "arrivals"
    w.close()
    gen = w._poll_gen
    n = w.provider._polls
    pump(root, 800)
    assert w.provider._polls == n          # no polling while hidden
    assert (tmp_path / "w.json").exists()
    w.open()
    assert w._poll_gen > gen
    pump(root, 1200)
    assert w.provider._polls > n           # resumes on reopen


def test_poll_failure_keeps_board_and_reports_retry(win):
    root, w = win
    pump(root, 1500)
    shown = row_text(w, 0)
    w._handle(None, RuntimeError("boom"))
    assert row_text(w, 0) == shown
    assert "retrying" in w.status.get()


def test_plain_style_and_live_style_switch(win):
    root, w = win
    pump(root, 1200)
    from dataclasses import replace
    w.apply_config(replace(w.cfg, style="plain"))
    pump(root, 1500)
    assert len(w.tree.get_children()) == 10


def test_click_row_opens_realtime_trains_for_that_service(win):
    from types import SimpleNamespace
    root, w = win
    pump(root, 1500)
    opened = []
    w.open_url = opened.append
    svc = w.board.services[2]
    y = w.row_y0 + 2 * (w.th + 3) + w.th // 2           # the middle of row 3
    w._on_click(SimpleNamespace(x=50, y=y))
    assert len(opened) == 1
    url = opened[0]
    assert url.startswith("https://www.realtimetrains.co.uk/search/detailed/gb-nr:YRK/")
    h, m = (int(x) for x in svc.scheduled.split(":"))
    lo, hi = max(0, h * 60 + m - 10), min(1439, h * 60 + m + 30)
    assert url.endswith(f"{lo // 60:02d}{lo % 60:02d}-{hi // 60:02d}{hi % 60:02d}")


def test_click_outside_rows_or_blank_rows_does_nothing(win):
    from types import SimpleNamespace
    root, w = win
    pump(root, 1500)
    opened = []
    w.open_url = opened.append
    w._on_click(SimpleNamespace(x=50, y=2))                                   # header band
    w._on_click(SimpleNamespace(x=50, y=w.row_y0 + 10 * (w.th + 3) + 40))     # below the last row
    w.board.services = w.board.services[:3]                                   # rows 4..10 are blank tiles
    w._on_click(SimpleNamespace(x=50, y=w.row_y0 + 5 * (w.th + 3) + 5))
    assert opened == []


def test_browser_failure_is_reported_not_raised(win):
    from types import SimpleNamespace
    root, w = win
    pump(root, 1500)

    def boom(url):
        raise OSError("no browser")
    w.open_url = boom
    w._on_click(SimpleNamespace(x=50, y=w.row_y0 + 5))
    assert "Could not open the browser" in w.status.get()


def test_plain_table_double_click_opens_service(win):
    from dataclasses import replace
    from types import SimpleNamespace
    root, w = win
    w.apply_config(replace(w.cfg, style="plain"))
    pump(root, 1500)
    opened = []
    w.open_url = opened.append
    w.win.update()
    iid = w.tree.get_children()[1]
    bbox = w.tree.bbox(iid)
    w._on_tree_click(SimpleNamespace(x=bbox[0] + 5, y=bbox[1] + 3))
    assert len(opened) == 1 and "gb-nr:YRK" in opened[0]


def test_row_at_geometry():
    from departures_board import flap
    assert flap.row_at(5, 20, 30) is None
    assert flap.row_at(20, 20, 30) == 0
    assert flap.row_at(79, 20, 30) == 1
    assert flap.row_at(20 + 30 * 10, 20, 30) is None


# --- station dropdown on the board ------------------------------------------------
def test_dropdown_lists_auto_and_three_nearest_with_distances(win):
    root, w = win
    labels = list(w.station_box.cget("values"))
    assert labels[0] == "Automatic (nearest to home)" and len(labels) == 4
    assert all("(" in x and "km" in x for x in labels[1:])


def test_picking_a_station_switches_board_and_saves_default(win):
    root, w = win
    pump(root, 1200)
    saved = []
    w.on_station_change = lambda crs: saved.append(crs) or "Saved as your default station."
    nearest = list(w.choices)[1]                       # the nearest listed station
    w.station_var.set(nearest)
    w._station_picked()
    crs = w.choices[nearest]
    assert saved == [crs] and w.cfg.home_crs == crs
    assert "Saved as your default" in w.status.get()
    pump(root, 1200)
    assert w.board is not None and w.board.crs == crs          # now showing that station
    assert crs in w.win.title() or w.board.station_name


def test_automatic_saves_empty_and_unchanged_pick_saves_nothing(win):
    root, w = win
    saved = []
    w.on_station_change = lambda crs: saved.append(crs)
    w.station_var.set("Automatic (nearest to home)")
    w._station_picked()
    assert saved == [] or saved == [""]
    first = list(w.choices)[2]
    w.station_var.set(first)
    w._station_picked()
    w.station_var.set(first)
    w._station_picked()                                          # same again: no second save
    assert saved.count(w.choices[first]) == 1
    w.station_var.set("Automatic (nearest to home)")
    w._station_picked()
    assert saved[-1] == ""


def test_typed_crs_and_invalid_input(win):
    root, w = win
    saved = []
    w.on_station_change = lambda crs: saved.append(crs)
    w.station_var.set("xx")
    w._station_picked()
    assert saved == [] and "3-letter" in w.status.get()
    w.station_var.set("lds")
    w._station_picked()
    assert saved == ["LDS"]


def test_picking_the_filter_station_clears_the_filter(win):
    root, w = win
    w.dest = "LDS"
    w.dest_var.set("LDS")
    w.cfg = replace_cfg(w.cfg, dest_crs="LDS")
    w.set_station("LDS")
    assert w.dest == "" and w.cfg.dest_crs == "" and "cleared" in w.status.get()


def test_save_failure_is_reported_not_raised(win):
    root, w = win

    def boom(crs):
        raise OSError("disk full")
    w.on_station_change = boom
    w.set_station("LDS")
    assert "Could not save" in w.status.get() and w.cfg.home_crs == "LDS"


def replace_cfg(cfg, **kw):
    from dataclasses import replace
    return replace(cfg, **kw)


def test_app_saves_pick_to_config_and_syncs_settings(tmp_path):
    from departures_board import app as appmod
    from departures_board.config import Config, load_config, save_config
    cfgp = tmp_path / "config.toml"
    save_config(Config(lat=53.9583, lon=-1.0803, mock=True), cfgp)
    appmod.App._start_tray = lambda self: None
    try:
        a = appmod.App(load_config(cfgp), cfgp, minimized=False)
    except tk.TclError:
        pytest.skip("no display")
    try:
        b = a.board
        b.station_var.set(list(b.choices)[2])                    # the second-nearest
        b._station_picked()
        crs = b.cfg.home_crs
        assert crs and load_config(cfgp).home_crs == crs         # saved to the file
        assert a.cfg.home_crs == crs and a.alerts.cfg.home_crs == crs
        assert crs in a.settings.vars["home_crs"].get()          # Settings window follows
        assert "Saved as your default" in b.status.get()
    finally:
        a.alerts.stop()
        a.board.destroy()
        a.root.destroy()


def test_app_station_save_does_not_persist_command_line_overrides(tmp_path):
    from departures_board import app as appmod
    from departures_board.config import Config, load_config, save_config
    cfgp = tmp_path / "config.toml"
    save_config(Config(lat=53.96, lon=-1.08, mock=True, dest_crs="LDS", style="plain"), cfgp)
    live = load_config(cfgp)
    live.style = "split_flap"                                    # a one-off override, never saved
    live.home_crs = "NCL"
    appmod.App._start_tray = lambda self: None
    try:
        a = appmod.App(live, cfgp, minimized=False)
    except tk.TclError:
        pytest.skip("no display")
    try:
        assert a._station_changed("YRK") == "Saved as your default station."
        saved = load_config(cfgp)
        assert saved.home_crs == "YRK" and saved.style == "plain"    # override not written
        a._station_changed("LDS")                                    # same as the filter: filter cleared
        assert load_config(cfgp).dest_crs == ""
    finally:
        a.alerts.stop()
        a.board.destroy()
        a.root.destroy()


def test_provider_swap_changes_mock_badge(win):
    from departures_board.provider import RdmLdbProvider
    root, w = win
    assert w.mock_badge.winfo_ismapped() or w.mock_badge.winfo_manager() == "pack"
    w.set_provider(RdmLdbProvider("k", "https://x/{crs}"))
    assert w.mock_badge.winfo_manager() == ""


def test_board_shows_national_rail_attribution_link(win):
    root, w = win
    opened = []
    w.open_url = opened.append

    def labels(widget):
        for child in widget.winfo_children():
            yield child
            yield from labels(child)

    credit = [x for x in labels(w.win) if isinstance(x, tk.Label)
              and x.cget("text") == "Powered by National Rail Enquiries"]
    assert len(credit) == 1
    credit[0].event_generate("<Button-1>")
    root.update()
    assert opened == ["https://www.nationalrail.co.uk/"]
