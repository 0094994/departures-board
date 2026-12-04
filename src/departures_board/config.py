from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

from .window import DAYS, to_minutes, validate_range

DEFAULT_URL_TEMPLATE = ("https://www.realtimetrains.co.uk/search/detailed/"
                        "gb-nr:{home_crs}/{date}/{time_from}-{time_to}")
# Confirmed against the Live Departure Board product's Specification tab (milestone M0, 2026-11-20).
DEFAULT_DEPARTURES_URL = ("https://api1.raildata.org.uk/1010-live-departure-board-dep1_2/LDBWS/api/"
                          "20220120/GetDepartureBoard/{crs}")
# The Arrivals product's URL, from its own page (the {crs} on the end is assumed, as for departures).
DEFAULT_ARRIVALS_URL = ("https://api1.raildata.org.uk/1010-live-arrival-board-arr/LDBWS/api/"
                        "20220120/GetArrBoardWithDetails/{crs}")
API_KEY_HELP = ("No Rail Data Marketplace key found. Register at raildata.org.uk, subscribe to the "
                "Live Departure Board product, copy the Consumer key from its Specification tab, and "
                "put it in the RDM_API_KEY environment variable (or api_key under [trains]). "
                "Use --mock to try the app with invented trains.")


class ConfigError(Exception):
    pass


@dataclass
class Config:
    # [home]: used only to pick the nearest stations (never IP or GPS)
    lat: float = 0.0
    lon: float = 0.0
    # [trains]
    home_crs: str = ""            # empty = nearest station to [home]
    dest_crs: str = ""            # empty = no destination filter
    api_key: str = ""             # or the RDM_API_KEY environment variable
    arrivals_api_key: str = ""    # arrivals is a separate product with its own key (RDM_ARRIVALS_API_KEY)
    mock: bool = False            # use invented trains instead of the live feed
    # [trains.api]
    departures_url: str = DEFAULT_DEPARTURES_URL
    arrivals_url: str = DEFAULT_ARRIVALS_URL   # empty = arrivals unavailable on live data
    # [trains.board]
    board_poll_interval_s: float = 30
    style: str = "split_flap"
    # [trains.alerts]
    alerts_enabled: bool = False
    alerts_poll_interval_s: float = 60
    lookahead_min: float = 90
    delay_threshold_min: float = 5
    forget_after_min: float = 30
    briefing_time: str = "07:00"
    alert_on_platform_change: bool = True
    mute_engineering_notices: bool = True
    # [trains.window]
    window_days: list = field(default_factory=lambda: ["mon", "tue", "wed", "thu", "fri"])
    window_morning: list = field(default_factory=lambda: ["06:30", "09:30"])
    window_evening: list = field(default_factory=lambda: ["16:00", "19:00"])
    # [trains.output]
    board_url_template: str = DEFAULT_URL_TEMPLATE
    # [output]
    desktop_notifications: bool = True
    log_file: str = "alerts.jsonl"
    play_sound: bool = False
    quiet_when_gaming: bool = True
    quiet_processes: list = field(default_factory=list)
    # command line only
    dry_run: bool = False
    verbose: bool = False


def resolve_api_key(cfg):
    """The environment variable wins over the config file."""
    return (os.environ.get("RDM_API_KEY") or cfg.api_key or "").strip()


def resolve_arrivals_key(cfg):
    """Arrivals has its own consumer key; fall back to the departures key if none is set."""
    return (os.environ.get("RDM_ARRIVALS_API_KEY") or cfg.arrivals_api_key or "").strip() or resolve_api_key(cfg)


def _table(d, key):
    v = d.get(key, {})
    return v if isinstance(v, dict) else {}


def load_config(path):
    """Load a TOML file into a Config. A missing path returns defaults."""
    cfg = Config()
    if path is None:
        return cfg
    p = Path(path)
    if not p.exists():
        raise ConfigError(f"Config file not found: {p}\nCopy config.example.toml to config.toml and edit it.")
    try:
        data = tomllib.loads(p.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"Could not parse {p}: {e}")

    def take(table, mapping):
        for key, attr in mapping.items():
            if key in table:
                setattr(cfg, attr, table[key])

    take(_table(data, "home"), {"lat": "lat", "lon": "lon"})
    trains = _table(data, "trains")
    take(trains, {"home_crs": "home_crs", "dest_crs": "dest_crs", "api_key": "api_key",
                  "arrivals_api_key": "arrivals_api_key", "mock": "mock"})
    take(_table(trains, "api"), {"departures_url": "departures_url", "arrivals_url": "arrivals_url"})
    take(_table(trains, "board"), {"poll_interval_s": "board_poll_interval_s", "style": "style"})
    take(_table(trains, "alerts"), {
        "enabled": "alerts_enabled", "poll_interval_s": "alerts_poll_interval_s",
        "lookahead_min": "lookahead_min", "delay_threshold_min": "delay_threshold_min",
        "forget_after_min": "forget_after_min", "briefing_time": "briefing_time",
        "alert_on_platform_change": "alert_on_platform_change",
        "mute_engineering_notices": "mute_engineering_notices"})
    take(_table(trains, "window"), {"days": "window_days", "morning": "window_morning",
                                    "evening": "window_evening"})
    take(_table(trains, "output"), {"board_url_template": "board_url_template"})
    take(_table(data, "output"), {k: k for k in ("desktop_notifications", "log_file", "play_sound",
                                                 "quiet_when_gaming", "quiet_processes")})
    cfg.home_crs = str(cfg.home_crs).strip().upper()
    cfg.dest_crs = str(cfg.dest_crs).strip().upper()
    for k in ("window_days", "window_morning", "window_evening", "quiet_processes"):
        setattr(cfg, k, [str(x) for x in getattr(cfg, k)])
    return cfg


def save_config(cfg, path):
    """Write cfg to a TOML file (atomically). Comments in an existing file are replaced."""
    q = json.dumps

    def arr(xs):
        return "[" + ", ".join(q(str(x)) for x in xs) + "]"

    def b(v):
        return "true" if v else "false"

    text = f"""[home]
lat = {cfg.lat!r}          # decimal degrees, used only to find your nearest stations
lon = {cfg.lon!r}          # decimal degrees

[trains]
home_crs = {q(cfg.home_crs)}   # empty = nearest station to [home]; or a 3-letter CRS code
dest_crs = {q(cfg.dest_crs)}   # empty = no destination filter
api_key = {q(cfg.api_key)}   # or set RDM_API_KEY (preferred); never commit this file
arrivals_api_key = {q(cfg.arrivals_api_key)}   # arrivals is a separate product; or set RDM_ARRIVALS_API_KEY
mock = {b(cfg.mock)}   # true = invented trains, no network

[trains.api]
departures_url = {q(cfg.departures_url)}
arrivals_url = {q(cfg.arrivals_url)}

[trains.board]
poll_interval_s = {cfg.board_poll_interval_s!r}   # minimum 15
style = {q(cfg.style)}   # "split_flap" or "plain"

[trains.alerts]
enabled = {b(cfg.alerts_enabled)}   # background alerts, off by default
poll_interval_s = {cfg.alerts_poll_interval_s!r}   # minimum 15
lookahead_min = {cfg.lookahead_min!r}
delay_threshold_min = {cfg.delay_threshold_min!r}   # minimum 1
forget_after_min = {cfg.forget_after_min!r}
briefing_time = {q(cfg.briefing_time)}   # daily summary of the next 3 services on watch days; "" disables
alert_on_platform_change = {b(cfg.alert_on_platform_change)}
mute_engineering_notices = {b(cfg.mute_engineering_notices)}

[trains.window]   # only used when alerts are enabled; HH:MM, start before end
days = {arr(cfg.window_days)}
morning = {arr(cfg.window_morning)}
evening = {arr(cfg.window_evening)}

[trains.output]
board_url_template = {q(cfg.board_url_template)}

[output]
desktop_notifications = {b(cfg.desktop_notifications)}
log_file = {q(cfg.log_file)}   # empty string disables
play_sound = {b(cfg.play_sound)}
quiet_when_gaming = {b(cfg.quiet_when_gaming)}   # suppress toasts during fullscreen games / presentations
quiet_processes = {arr(cfg.quiet_processes)}   # extra exe names that mute toasts
"""
    p = Path(path)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_bytes(text.encode("utf-8"))
    tmp.replace(p)


def apply_overrides(cfg, **overrides):
    """Apply non-None overrides (CLI flags) on top of a Config."""
    names = {f.name for f in fields(Config)}
    for k, v in overrides.items():
        if v is not None:
            if k not in names:
                raise KeyError(k)
            setattr(cfg, k, v)
    return cfg


def validate(cfg, require_key=True):
    """Raise ConfigError listing every problem found.

    require_key: refuse to start with a blank API key (unless mock data is on), saying where to get one.
    """
    errs = []
    num = (int, float)
    for name, lo, hi in (("lat", -90, 90), ("lon", -180, 180)):
        v = getattr(cfg, name)
        if not isinstance(v, num) or isinstance(v, bool) or not lo <= v <= hi:
            errs.append(f"{name} must be between {lo} and {hi} (got {v!r}).")
    if require_key and not cfg.mock and not resolve_api_key(cfg):
        errs.append(API_KEY_HELP)
    home, dest = cfg.home_crs.strip().upper(), cfg.dest_crs.strip().upper()
    for name, code in (("home_crs", home), ("dest_crs", dest)):
        if code and not (len(code) == 3 and code.isascii() and code.isalpha()):
            errs.append(f"{name} must be exactly three letters (got {code!r}).")
    if home and home == dest:
        errs.append("home_crs and dest_crs must not be the same station.")
    if cfg.style not in ("split_flap", "plain"):
        errs.append(f'board style must be "split_flap" or "plain" (got {cfg.style!r}).')
    for name, v in (("board poll_interval_s", cfg.board_poll_interval_s),
                    ("alerts poll_interval_s", cfg.alerts_poll_interval_s)):
        if not isinstance(v, num) or v < 15:
            errs.append(f"{name} must be at least 15 (got {v!r}).")
    if not isinstance(cfg.delay_threshold_min, num) or cfg.delay_threshold_min < 1:
        errs.append(f"delay_threshold_min must be at least 1 (got {cfg.delay_threshold_min!r}).")
    for name in ("lookahead_min", "forget_after_min"):
        v = getattr(cfg, name)
        if not isinstance(v, num) or v <= 0:
            errs.append(f"{name} must be a positive number (got {v!r}).")
    bt = str(cfg.briefing_time).strip()
    if bt and to_minutes(bt) is None:
        errs.append(f"briefing_time must be HH:MM or empty (got {cfg.briefing_time!r}).")
    bad_days = [d for d in cfg.window_days if str(d).lower()[:3] not in DAYS]
    if bad_days:
        errs.append(f"window days must be from {DAYS} (got {bad_days!r}).")
    errs += validate_range("morning", cfg.window_morning)
    errs += validate_range("evening", cfg.window_evening)
    if cfg.alerts_enabled and not (cfg.window_morning or cfg.window_evening):
        errs.append("alerts are enabled but no watch window is set.")
    if "{home_crs}" not in cfg.board_url_template:
        errs.append("board_url_template must contain {home_crs}.")
    if "{crs}" not in cfg.departures_url:
        errs.append("departures_url must contain {crs}.")
    if cfg.arrivals_url and "{crs}" not in cfg.arrivals_url:
        errs.append("arrivals_url must contain {crs} (or be empty).")
    if errs:
        raise ConfigError("\n".join(errs))
    return cfg
