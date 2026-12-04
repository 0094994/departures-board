"""The only module that writes output: console, desktop toast, JSONL log."""
from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import datetime
from typing import Protocol

from .alert import Alert


class Notifier(Protocol):
    def send(self, alert: Alert) -> None: ...


# SHQueryUserNotificationState values that mean "don't pop a toast":
# 2 busy (fullscreen app), 3 D3D fullscreen (games), 4 presentation mode, 6 quiet time.
_QUIET_STATES = {2, 3, 4, 6}


def windows_quiet_state():
    """True if Windows reports a fullscreen game/presentation/quiet time. False elsewhere."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        state = ctypes.c_int(0)
        if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0:
            return state.value in _QUIET_STATES
    except Exception:
        pass
    return False


def process_running(names):
    """True if any of the given executable names (e.g. 'eldenring.exe') is running."""
    wanted = {n.lower() for n in names if n}
    if not wanted or sys.platform != "win32":
        return False
    try:
        out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True,
                             timeout=10, creationflags=0x08000000).stdout.lower()
        return any(f'"{n}"' in out for n in wanted)
    except Exception:
        return False


class ConsoleNotifier:
    def __init__(self, play_sound=False, out=None):
        self.play_sound, self.out = play_sound, out or sys.stdout

    def send(self, alert):
        stamp = datetime.now().strftime("%H:%M:%S")
        print(f"[{stamp}] {alert.title}: {alert.body} {alert.url}", file=self.out, flush=True)
        if self.play_sound:
            self.out.write("\a")
            self.out.flush()


class JsonlNotifier:
    def __init__(self, path):
        self.path = path

    def send(self, alert):
        rec = {"timestamp": alert.timestamp, "source": alert.source, "key": alert.key,
               "title": alert.title, "body": alert.body, "url": alert.url}
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
            f.flush()


class DesktopNotifier:
    """winotify (click opens the board) on Windows, else plyer (no click), else silent."""

    def __init__(self, app_name="Departures Board", quiet_when_gaming=True, quiet_processes=()):
        self.app_name = app_name
        self.quiet_when_gaming = quiet_when_gaming
        self.quiet_processes = list(quiet_processes)
        self._warned = False
        self._send = self._pick_backend()

    def _pick_backend(self):
        if sys.platform == "win32":
            try:
                from winotify import Notification

                def send_win(alert):
                    Notification(app_id=self.app_name, title=alert.title, msg=alert.body,
                                 launch=alert.url, duration="short").show()
                return send_win
            except Exception:
                pass
        try:
            from plyer import notification

            def send_plyer(alert):
                notification.notify(title=alert.title, message=alert.body,
                                    app_name=self.app_name, timeout=10)
            return send_plyer
        except Exception:
            return None

    mute_until = 0.0  # time.monotonic() deadline set by the tray "mute" action

    def is_quiet(self):
        if time.monotonic() < self.mute_until:
            return True
        if not self.quiet_when_gaming:
            return False
        return windows_quiet_state() or process_running(self.quiet_processes)

    def send(self, alert):
        if self.is_quiet():
            return  # still logged by the other notifiers
        if self._send is None:
            return self._warn("no desktop notification backend available")
        try:
            self._send(alert)
        except Exception as e:
            self._warn(str(e))

    def _warn(self, why):
        if not self._warned:
            self._warned = True
            print(f"WARNING: desktop notifications unavailable ({why}); console only.")


class MultiNotifier:
    def __init__(self, notifiers):
        self.notifiers = notifiers

    def send(self, alert):
        for n in self.notifiers:
            try:
                n.send(alert)
            except Exception as e:  # one failing sink must not silence the others
                print(f"WARNING: notifier {type(n).__name__} failed: {e}")
