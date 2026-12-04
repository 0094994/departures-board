"""Background alerts service for trains. No tkinter here, so it can be tested.

Polls only while alerts are enabled AND inside the watch window. Disabling alerts stops all polling.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from .alert import Alert
from .notify import ConsoleNotifier, DesktopNotifier, JsonlNotifier, MultiNotifier
from .alerts import build_alert, build_briefing, build_notice_alert
from .errors import AuthError, BackoffError, FeedError
from .parser import parse_generated_at, to_local_naive
from .provider import make_board_provider
from .stations import find, load_stations, select_station
from .tracker import TrainTracker, minutes_until, snapshot_of
from .window import WatchWindow, briefing_due

log = logging.getLogger("departures_board")

BACKOFF_STEPS_S = (120, 240, 480, 900)     # 2, 4, 8 min, capped at 15
UNREACHABLE_AFTER = 5
MOCK_POLL_S = 8                            # the mock changes quickly; keeps demos watchable


def _window_of(cfg):
    return WatchWindow.from_config(cfg.window_days, cfg.window_morning,
                                   cfg.window_evening)


def build_notifier(cfg, console=False):
    """(notifier, desktop): console (optional), desktop toast and JSONL log."""
    parts, desktop = [], None
    if console:
        parts.append(ConsoleNotifier(play_sound=cfg.play_sound))
    if cfg.desktop_notifications:
        desktop = DesktopNotifier(quiet_when_gaming=cfg.quiet_when_gaming,
                                  quiet_processes=cfg.quiet_processes)
        parts.append(desktop)
    if cfg.log_file:
        parts.append(JsonlNotifier(cfg.log_file))
    return MultiNotifier(parts), desktop


class AlertService:
    def __init__(self, cfg, provider=None, notifier=None, state_path=None, clock=time.time,
                 now_fn=datetime.now, ignore_window=False):
        self.cfg = replace(cfg)
        self.provider = provider or make_board_provider(cfg)
        self.notifier = notifier
        self.desktop = None
        self.mute_until = 0.0
        self.state_path = Path(state_path) if state_path else None
        self.clock, self.now_fn = clock, now_fn
        self.ignore_window = ignore_window
        self.stations = load_stations()
        self.messages = deque(maxlen=50)
        self.recent = deque(maxlen=100)
        self.paused = False
        self.errored = None            # set on 401/403 until the config changes
        self.failures = 0
        self.backoff_i = 0
        self.next_extra_wait = 0.0
        self.polls = 0                 # successful polls, handy for tests and status
        self.last_ok = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self.tracker = self._new_tracker()
        self._load_state()

    # --- setup ---------------------------------------------------------
    def _new_tracker(self):
        c = self.cfg
        return TrainTracker(threshold=c.delay_threshold_min,
                            forget_after_min=c.forget_after_min,
                            lookahead_min=c.lookahead_min,
                            platform_alerts=c.alert_on_platform_change,
                            mute_engineering=c.mute_engineering_notices)

    def _log(self, msg):
        self.messages.append((time.time(), str(msg)))
        log.info("trains: %s", msg)

    def _load_state(self):
        if self.state_path and self.state_path.exists():
            try:
                self.tracker.load_state(json.loads(self.state_path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                self._log("state file unreadable, starting fresh")

    def save_state(self):
        if not self.state_path:
            return
        try:
            tmp = self.state_path.with_name(self.state_path.name + ".tmp")
            tmp.write_text(json.dumps(self.tracker.to_state()), encoding="utf-8")
            tmp.replace(self.state_path)
        except OSError as e:
            self._log(f"could not save state: {e}")

    # --- control -------------------------------------------------------
    def start(self):
        self._thread = threading.Thread(target=self._loop, name="trains-alerts", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=3)
        self.save_state()

    def apply(self, cfg, notifier=None):
        """Take a new validated config effect immediately. A changed key clears an auth error."""
        self.cfg = replace(cfg)
        t = self.tracker
        t.threshold = cfg.delay_threshold_min
        t.forget_after_s = cfg.forget_after_min * 60
        t.lookahead_min = cfg.lookahead_min
        t.platform_alerts = cfg.alert_on_platform_change
        t.mute_engineering = cfg.mute_engineering_notices
        if notifier is not None:
            self.notifier = notifier
        self.errored = None
        self.failures = self.backoff_i = 0
        self.next_extra_wait = 0.0
        self._wake.set()

    def set_provider(self, provider):
        """Swap the data source (mock <-> live); also clears any auth error from the old key."""
        self.provider = provider
        self.errored = None
        self.failures = self.backoff_i = 0
        self.next_extra_wait = 0.0
        self._wake.set()

    def use_cfg_notifier(self, console=False):
        self.notifier, self.desktop = build_notifier(self.cfg, console)
        if self.desktop:
            self.desktop.mute_until = self.mute_until

    def mute_for(self, seconds):
        self.mute_until = time.monotonic() + seconds if seconds else 0.0
        if self.desktop:
            self.desktop.mute_until = self.mute_until

    def set_paused(self, paused):
        self.paused = paused
        self._wake.set()

    # --- one poll ------------------------------------------------------
    def _active(self, now_dt):
        c = self.cfg
        return (c.alerts_enabled and not self.paused and self.errored is None
                and (self.ignore_window or _window_of(c).is_open(now_dt)))

    def home_crs(self):
        return select_station(self.stations, self.cfg.lat, self.cfg.lon, self.cfg.home_crs).crs

    def poll_once(self):
        """Poll if active. Returns the list of Alerts sent (empty if skipped, failed or no change)."""
        now_dt = self.now_fn()
        if not self._active(now_dt):
            return []
        crs = self.home_crs()
        if not crs:
            self._log("no home station set; choose one in Settings")
            return []
        try:
            board = self.provider.fetch(crs, "departures", self.cfg.dest_crs)
        except AuthError as e:
            self.errored = str(e) or "key rejected"
            self._notify(Alert("Rail data key rejected",
                               "The Rail Data Marketplace key was refused (401/403). Check it in "
                               "Settings; alerts are paused until it changes.",
                               source="trains", key="auth-error"))
            return []
        except BackoffError as e:
            self._failed(e)
            self.next_extra_wait = BACKOFF_STEPS_S[min(self.backoff_i, len(BACKOFF_STEPS_S) - 1)]
            self.backoff_i += 1
            self._log(f"backing off {self.next_extra_wait / 60:g} min: {e}")
            return []
        except Exception as e:         # timeouts, connection errors, bad JSON: keep state, continue
            self._failed(e)
            return []
        # success
        if self.failures >= UNREACHABLE_AFTER:
            self._log("rail data restored")
        self.failures = self.backoff_i = 0
        self.next_extra_wait = 0.0
        self.last_ok = self.clock()
        self.polls += 1
        return self._process(board, crs, now_dt)

    def _failed(self, e):
        self.failures += 1
        if self.failures == UNREACHABLE_AFTER:
            self._log(f"rail data unreachable ({e})")
            self._notify(Alert("Rail data unreachable",
                               f"{UNREACHABLE_AFTER} failed checks in a row: {e}",
                               source="trains", key="unreachable"))

    def _process(self, board, crs, now_dt):
        sent = []
        ref = to_local_naive(parse_generated_at(board.generated_at)) or now_dt   # feed time is UTC
        station = find(self.stations, crs)
        home_name = board.station_name or (station.name if station else crs)
        changes = self.tracker.update(board.services, self.clock(), ref=ref)
        snaps = [snapshot_of(s) for s in board.services]
        for ch in changes:
            nxt = None
            if ch.kind == "cancelled":
                nxt = next((s for s in snaps if s.service_id != ch.current.service_id
                            and s.status.name != "CANCELLED"
                            and (minutes_until(s.std, ref) or 0) >= (minutes_until(ch.current.std, ref) or 0)),
                           None)
            sent.append(build_alert(ch, home_crs=crs, now=now_dt, next_service=nxt,
                                    url_template=self.cfg.board_url_template))
        for text in self.tracker.new_notices(board.notices, self.clock()):
            sent.append(build_notice_alert(text, home_name=home_name, home_crs=crs, now=now_dt,
                                           url_template=self.cfg.board_url_template))
        if briefing_due(now_dt, self.cfg.briefing_time, self.cfg.window_days,
                        self.tracker.briefing_date):
            dest = find(self.stations, self.cfg.dest_crs)
            sent.append(build_briefing(board.services, home_name=home_name,
                                       dest_name=dest.name if dest else self.cfg.dest_crs,
                                       now=now_dt, lookahead_min=self.cfg.lookahead_min,
                                       home_crs=crs, url_template=self.cfg.board_url_template))
            self.tracker.briefing_date = now_dt.date().isoformat()
        for a in sent:
            self._notify(a)
        if sent:
            self.save_state()
        return sent

    def _notify(self, alert):
        self.recent.appendleft(alert)
        if self.notifier is not None:
            try:
                self.notifier.send(alert)
            except Exception:
                log.exception("trains notifier failed")

    # --- loop ----------------------------------------------------------
    def _interval(self):
        if getattr(self.provider, "is_mock", False):
            return MOCK_POLL_S
        return max(15.0, float(self.cfg.alerts_poll_interval_s))

    def _loop(self):
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                active = self._active(self.now_fn())
                if active:
                    self.poll_once()
            except Exception:
                log.exception("unexpected error in trains poll")
            if not self.cfg.alerts_enabled or self.paused or self.errored:
                self._wake.wait()      # nothing to do until settings change: no background polling
            elif not active:
                self._wake.wait(60)    # outside the window: re-check the clock each minute, no API calls
            else:
                self._wake.wait(max(1.0, max(self._interval(), self.next_extra_wait)
                                    - (time.monotonic() - t0)))
            self._wake.clear()

    # --- status for the GUI -------------------------------------------
    def status_text(self):
        c = self.cfg
        if not c.alerts_enabled:
            return "Trains alerts: off"
        if self.errored:
            return f"Trains: key problem ({self.errored})"
        if self.paused:
            return "Trains: paused"
        now = self.now_fn()
        if not self.ignore_window and not _window_of(c).is_open(now):
            return _window_of(c).describe_next(now)
        if self.failures:
            return f"Trains: data source problem ({self.failures} failed)"
        if self.last_ok is None:
            return "Trains: starting..."
        return f"Trains: OK, last check {time.strftime('%H:%M:%S', time.localtime(self.last_ok))}"
