"""Tray app: the departures board is the main window; Settings opens from the tray."""
from __future__ import annotations

import logging
import queue
import tkinter as tk
from dataclasses import replace
from pathlib import Path
from tkinter import messagebox, ttk

from . import autostart
from .board import BoardWindow
from .config import ConfigError, load_config, save_config, validate
from .provider import make_board_provider
from .service import AlertService
from .stations import label_for, load_stations, station_choices
from .window import format_range, parse_range

log = logging.getLogger("departures_board")
MUTEX_NAME = "Local\\DeparturesBoard"
REFRESH_MS = 2000


def make_icon_image(size=64):
    """A tiny amber-on-black departures board."""
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2, 6, 61, 57), radius=7, fill=(14, 12, 8, 255), outline=(255, 176, 0, 255), width=3)
    for i, w in enumerate((38, 30, 42, 24)):
        y = 14 + i * 10
        d.rectangle((10, y, 10 + w, y + 5), fill=(255, 176, 0, 255))
        d.rectangle((52, y, 54, y + 5), fill=(94, 224, 138, 255) if i % 2 == 0 else (255, 77, 66, 255))
    return img.resize((size, size))


def default_config_path():
    root = Path(__file__).resolve().parents[2] / "config.toml"
    return root if root.exists() else Path.cwd() / "config.toml"


class SettingsWindow:
    def __init__(self, app):
        self.app = app
        c = app.cfg
        self.win = tk.Toplevel(app.root)
        self.win.title("Departures Board settings")
        self.win.protocol("WM_DELETE_WINDOW", self.win.withdraw)
        self.vars = {}
        f = ttk.Frame(self.win, padding=12)
        f.pack(fill="both", expand=True)
        left = ttk.LabelFrame(f, text="Station and data", padding=8)
        right = ttk.LabelFrame(f, text="Alerts (optional)", padding=8)
        bottom = ttk.LabelFrame(f, text="Notifications", padding=8)
        left.grid(row=0, column=0, sticky="nw", padx=(0, 12))
        right.grid(row=0, column=1, sticky="nw")
        bottom.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(10, 0))

        self.stations = load_stations()
        self.choices = station_choices(self.stations, c.lat, c.lon)
        self._entry(left, 0, "Home latitude (for nearest stations)", "lat", c.lat)
        self._entry(left, 1, "Home longitude", "lon", c.lon)
        ttk.Label(left, text="Station (pick one, or type a CRS code)").grid(row=2, column=0, sticky="w", pady=3)
        self.vars["home_crs"] = tk.StringVar(value=label_for(self.stations, self.choices, c.home_crs))
        self.station_box = ttk.Combobox(left, textvariable=self.vars["home_crs"], width=32,
                                        values=list(self.choices))
        self.station_box.grid(row=2, column=1, sticky="w", padx=8)
        self._entry(left, 3, "Calling at (CRS, blank = all)", "dest_crs", c.dest_crs)
        self._check(left, 4, "Use invented trains (mock data, no key needed)", "mock", c.mock)
        self._entry(left, 5, "Rail Data key (or set RDM_API_KEY)", "api_key", c.api_key, show="*")
        self._entry(left, 6, "Arrivals key (or RDM_ARRIVALS_API_KEY)", "arrivals_api_key", c.arrivals_api_key,
                    show="*")
        ttk.Label(left, text="Board style").grid(row=7, column=0, sticky="w", pady=3)
        self.vars["style"] = tk.StringVar(value=c.style)
        ttk.Combobox(left, textvariable=self.vars["style"], values=["split_flap", "plain"],
                     state="readonly", width=12).grid(row=7, column=1, sticky="w", padx=8)
        self._entry(left, 8, "Board refresh (s, min 15)", "board_poll_interval_s", c.board_poll_interval_s)

        self._check(right, 0, "Background alerts (delays, cancellations, platform changes)",
                    "alerts_enabled", c.alerts_enabled, span=True)
        rows = [("Alert when this many minutes later", "delay_threshold_min", c.delay_threshold_min),
                ("Check every (s, min 15)", "alerts_poll_interval_s", c.alerts_poll_interval_s),
                ("Look ahead (min)", "lookahead_min", c.lookahead_min),
                ("Daily briefing at (HH:MM, blank = off)", "briefing_time", c.briefing_time),
                ("Watch days (mon, tue, ...)", "window_days", ", ".join(c.window_days)),
                ("Morning window (06:30-09:30)", "window_morning", format_range(c.window_morning)),
                ("Evening window (16:00-19:00)", "window_evening", format_range(c.window_evening))]
        for i, (label, key, val) in enumerate(rows, start=1):
            self._entry(right, i, label, key, val, width=16)
        self._check(right, 8, "Alert on platform changes", "alert_on_platform_change",
                    c.alert_on_platform_change, span=True)
        self._check(right, 9, "Mute engineering-works-only notices", "mute_engineering_notices",
                    c.mute_engineering_notices, span=True)

        self.autostart_shown = autostart.is_enabled()
        self._check(bottom, 0, "Show desktop notifications", "desktop_notifications", c.desktop_notifications, span=True)
        self._check(bottom, 1, "Mute during fullscreen games / presentations", "quiet_when_gaming",
                    c.quiet_when_gaming, span=True)
        self._entry(bottom, 2, "Also mute while these run (game.exe, ...)", "quiet_processes",
                    ", ".join(c.quiet_processes), width=30)
        self._check(bottom, 3, "Start with Windows", "autostart", self.autostart_shown, span=True)

        self.msg = tk.StringVar()
        btns = ttk.Frame(f)
        btns.grid(row=2, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Button(btns, text="Save and apply", command=self.save).pack(side="left")
        ttk.Label(btns, textvariable=self.msg).pack(side="left", padx=10)
        self.win.withdraw()

    # --- widgets -------------------------------------------------------
    def _entry(self, parent, row, label, key, val, width=34, show=None):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=3)
        self.vars[key] = tk.StringVar(value=str(val))
        ttk.Entry(parent, textvariable=self.vars[key], width=width, show=show or "").grid(
            row=row, column=1, sticky="w", padx=8)

    def _check(self, parent, row, label, key, val, span=False):
        self.vars[key] = tk.BooleanVar(value=bool(val))
        ttk.Checkbutton(parent, text=label, variable=self.vars[key]).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=2)

    def open(self):
        self.win.deiconify()
        self.win.lift()

    def sync_station(self, crs, dest):
        """The board's dropdown changed the default: keep this window's fields in step."""
        self.vars["home_crs"].set(label_for(self.stations, self.choices, crs))
        self.vars["dest_crs"].set(dest)

    # --- save ----------------------------------------------------------
    def _station_crs(self, text):
        text = text.strip()
        return self.choices[text] if text in self.choices else text.upper()

    def save(self):
        v = self.vars

        def num(key):
            try:
                return float(v[key].get())
            except ValueError:
                raise ConfigError(f"{key} must be a number.")

        def items(key, lower=False):
            parts = [p.strip() for p in v[key].get().split(",") if p.strip()]
            return [p.lower() for p in parts] if lower else parts

        try:
            cfg = replace(
                self.app.cfg, lat=num("lat"), lon=num("lon"), home_crs=self._station_crs(v["home_crs"].get()),
                dest_crs=v["dest_crs"].get().strip().upper(), mock=v["mock"].get(),
                api_key=v["api_key"].get().strip(), arrivals_api_key=v["arrivals_api_key"].get().strip(),
                style=v["style"].get(),
                board_poll_interval_s=num("board_poll_interval_s"),
                alerts_enabled=v["alerts_enabled"].get(), delay_threshold_min=num("delay_threshold_min"),
                alerts_poll_interval_s=num("alerts_poll_interval_s"), lookahead_min=num("lookahead_min"),
                briefing_time=v["briefing_time"].get().strip(),
                window_days=items("window_days", lower=True),
                window_morning=parse_range(v["window_morning"].get()),
                window_evening=parse_range(v["window_evening"].get()),
                alert_on_platform_change=v["alert_on_platform_change"].get(),
                mute_engineering_notices=v["mute_engineering_notices"].get(),
                desktop_notifications=v["desktop_notifications"].get(),
                quiet_when_gaming=v["quiet_when_gaming"].get(), quiet_processes=items("quiet_processes"))
            validate(cfg)
        except ConfigError as e:
            messagebox.showerror("Invalid settings", str(e), parent=self.win)
            return
        try:
            save_config(cfg, self.app.cfg_path)
            want = v["autostart"].get()
            if want != self.autostart_shown:
                autostart.enable(self.app.cfg_path) if want else autostart.disable()
                self.autostart_shown = want
            elif want and not autostart.is_enabled():
                autostart.enable(self.app.cfg_path)   # ticked but missing: repair it
        except OSError as e:
            messagebox.showerror("Could not save", str(e), parent=self.win)
            return
        self.app.apply(cfg)
        self.choices = station_choices(self.stations, cfg.lat, cfg.lon)
        self.station_box.configure(values=list(self.choices))
        self.msg.set("Saved and applied.")
        self.win.after(4000, lambda: self.msg.set(""))


class App:
    def __init__(self, cfg, cfg_path, minimized=False, board_only=False):
        self.cfg, self.cfg_path = cfg, Path(cfg_path)
        self.board_only = board_only
        self.icon = None
        self.jobs = queue.Queue()                  # callables from the tray thread, run on the Tk thread
        self.root = tk.Tk()
        self.root.withdraw()
        self.provider = make_board_provider(cfg)
        self.alerts = AlertService(cfg, self.provider, state_path=self.cfg_path.with_name("alert-state.json"))
        self.alerts.use_cfg_notifier()
        self.board = BoardWindow(self.root, cfg, state_path=self.cfg_path.with_name("board-window.json"),
                                 provider=self.provider, on_station_change=self._station_changed)
        self.settings = SettingsWindow(self)
        self._start_tray()
        self.board.win.protocol("WM_DELETE_WINDOW", self.close_board)
        if not board_only:
            self.alerts.start()
        if not (minimized and self.icon is not None):
            self.board.open()
        self.root.after(200, self._pump)
        self.root.after(REFRESH_MS, self._refresh)

    # --- config changes ------------------------------------------------
    def apply(self, cfg):
        """Settings saved: take effect now, no restart."""
        self.cfg = cfg
        self.provider = make_board_provider(cfg)
        self.alerts.set_provider(self.provider)
        self.alerts.apply(cfg)
        self.alerts.use_cfg_notifier()
        self.board.set_provider(self.provider)
        self.board.apply_config(cfg)

    def _station_changed(self, crs):
        """The board's dropdown picked a station: save it as the default and keep everything in sync."""
        fresh = load_config(self.cfg_path) if self.cfg_path.exists() else replace(self.cfg)
        fresh = replace(fresh, home_crs=crs)         # a fresh copy, so command-line overrides aren't saved
        if crs and crs == fresh.dest_crs:
            fresh = replace(fresh, dest_crs="")
        validate(fresh, require_key=False)
        save_config(fresh, self.cfg_path)
        self.cfg = replace(self.cfg, home_crs=fresh.home_crs, dest_crs=fresh.dest_crs)
        self.alerts.apply(self.cfg)
        self.settings.sync_station(self.cfg.home_crs, self.cfg.dest_crs)
        return "Saved as your default station."

    # --- tray ----------------------------------------------------------
    def _start_tray(self):
        try:
            import pystray
        except ImportError:
            return
        run = lambda fn: (lambda icon, item: self.jobs.put(fn))
        menu = pystray.Menu(
            pystray.MenuItem("Open board", run(self.show_board), default=True),
            pystray.MenuItem("Settings...", run(self.settings.open)),
            pystray.MenuItem("Pause alerts", run(self.toggle_pause), checked=lambda i: self.alerts.paused),
            pystray.MenuItem("Mute notifications for 1 hour", run(self.toggle_mute),
                             checked=lambda i: time_muted(self.alerts)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", run(self.quit)))
        self.icon = pystray.Icon("departures-board", make_icon_image(), "Departures Board", menu)
        self.icon.run_detached()

    def _pump(self):
        try:
            while True:
                self.jobs.get_nowait()()
        except queue.Empty:
            pass
        self.root.after(200, self._pump)

    def _refresh(self):
        try:
            if self.icon is not None:
                text = "Departures Board"
                if self.cfg.alerts_enabled and not self.board_only:
                    text += ": " + self.alerts.status_text()
                self.icon.title = text[:127]
        except Exception:
            log.exception("refresh failed")
        self.root.after(REFRESH_MS, self._refresh)

    # --- actions -------------------------------------------------------
    def show_board(self):
        self.board.open()

    def close_board(self):
        if self.icon is not None:
            self.board.close()         # closes to the tray
        else:
            self.quit()

    def toggle_pause(self):
        self.alerts.set_paused(not self.alerts.paused)

    def toggle_mute(self):
        self.alerts.mute_for(0 if time_muted(self.alerts) else 3600)

    def quit(self):
        if self.icon is not None:
            self.icon.stop()
        self.alerts.stop()
        self.board.destroy()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def time_muted(alerts):
    import time
    return time.monotonic() < alerts.mute_until


def already_running():
    import sys
    if sys.platform != "win32":
        return False
    import ctypes
    ctypes.windll.kernel32.CreateMutexW(None, False, MUTEX_NAME)
    return ctypes.windll.kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS
