from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path

from .config import ConfigError, apply_overrides, load_config, validate
from .errors import FeedError, NotConfiguredError
from .provider import make_board_provider
from .stations import load_stations, select_station


def build_parser():
    p = argparse.ArgumentParser(prog="departures_board",
                                description="A split-flap station departures board for Windows.")
    p.add_argument("--config", metavar="PATH", help="config file (default: ./config.toml)")
    p.add_argument("--station", metavar="CRS", help="station to show (overrides home_crs for this run)")
    p.add_argument("--dest", metavar="CRS", help="only services calling at this station")
    p.add_argument("--board-only", action="store_true", help="never run background alerts, even if enabled")
    p.add_argument("--alerts", action="store_true", help="run the background alerts in this console, no window")
    p.add_argument("--ignore-window", action="store_true", help="with --alerts: poll outside the watch window too")
    p.add_argument("--mock", action="store_true", help="use invented trains instead of the live feed")
    p.add_argument("--minimized", action="store_true", help="start hidden in the tray")
    p.add_argument("--dry-run", action="store_true", help="print the board and exit; no window, no notifications")
    p.add_argument("--no-notify", action="store_true", help="disable desktop notifications")
    p.add_argument("--verbose", action="store_true")
    return p


def resolve_config_path(arg):
    if arg:
        return Path(arg)
    local = Path("config.toml")
    if local.exists():
        return local
    root = Path(__file__).resolve().parents[2] / "config.toml"
    return root if root.exists() else None


def build_config(args):
    path = resolve_config_path(args.config)
    cfg = load_config(path)
    apply_overrides(cfg, home_crs=args.station.strip().upper() if args.station else None,
                    dest_crs=args.dest.strip().upper() if args.dest else None)
    if args.mock:
        cfg.mock = True
    if args.dry_run:
        cfg.dry_run = True
    if args.verbose:
        cfg.verbose = True
    if args.no_notify:
        cfg.desktop_notifications = False
    return validate(cfg), path


def dry_run(cfg):
    sel = select_station(load_stations(), cfg.lat, cfg.lon, cfg.home_crs)
    if not sel.crs:
        print("No station: set home_crs, set your home latitude/longitude, or pass --station CRS.")
        return 2
    provider = make_board_provider(cfg)
    if getattr(provider, "is_mock", False):
        print("(MOCK DATA: invented trains)")
    status = 0
    for kind in ("departures", "arrivals"):
        try:
            board = provider.fetch(sel.crs, kind, cfg.dest_crs)
        except FeedError as e:
            print(f"\n{kind.upper()}: {e}")
            if not isinstance(e, NotConfiguredError):
                status = 1
            continue
        print(f"\n{kind.upper()} {board.station_name} ({board.crs})"
              + (f", calling at {cfg.dest_crs}" if cfg.dest_crs else ""))
        for s in board.services:
            print(f"  {s.scheduled}  {s.place:<24} P{s.platform or '-':<3} {s.status_text:<11} {s.operator}")
        for n in board.notices:
            print(f"  NOTICE: {n.text}")
    return status


def run_alerts_console(cfg, cfg_path, ignore_window):
    from .service import AlertService
    cfg.alerts_enabled = True
    state = (Path(cfg_path).with_name("alert-state.json") if cfg_path else Path("alert-state.json"))
    svc = AlertService(cfg, make_board_provider(cfg), ignore_window=ignore_window, state_path=state)
    svc.use_cfg_notifier(console=True)
    print("Alerts running. Ctrl+C to stop.")
    svc.start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        svc.stop()
    return 0


def run_app(cfg, cfg_path, args):
    from . import app as appmod
    if appmod.already_running():
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, "Departures Board is already running. Look for its icon in "
                                            "the system tray (click ^ if hidden).", "Departures Board", 0x40)
        return 0
    path = Path(cfg_path) if cfg_path else appmod.default_config_path()
    os.chdir(path.resolve().parent)   # so a relative log_file lands beside config.toml
    a = appmod.App(cfg, path, minimized=args.minimized, board_only=args.board_only)
    a.run()
    return 0


def _show_error(text):
    """No console under pythonw: show the problem in a message box as well as stderr."""
    print(text, file=sys.stderr)
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, text[:1000], "Departures Board", 0x10)
        except Exception:
            pass


def main(argv=None):
    args = build_parser().parse_args(argv)
    for name in ("stdout", "stderr"):      # pythonw has no console: make print() harmless
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w"))
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    try:
        cfg, cfg_path = build_config(args)
    except ConfigError as e:
        _show_error(f"Config error:\n{e}")
        return 2
    logging.basicConfig(level=logging.DEBUG if cfg.verbose else logging.INFO,
                        **({} if args.dry_run or args.alerts else
                           {"filename": str((Path(cfg_path).resolve().parent if cfg_path else Path.cwd())
                                            / "departures-board.log")}),
                        format="%(asctime)s %(levelname)s %(message)s")
    if cfg.dry_run:
        return dry_run(cfg)
    if args.alerts:
        return run_alerts_console(cfg, cfg_path, args.ignore_window)
    return run_app(cfg, cfg_path, args)


if __name__ == "__main__":
    sys.exit(main())
