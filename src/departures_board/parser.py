"""LDBWS-shaped JSON -> Board. Pure functions: no network, no UI.

Built against the shape in the spec's Data source table; to be re-checked against real fixtures in M0.
"""
from __future__ import annotations

import html
import logging
import re
from datetime import datetime

from .models import Board, Notice, Service, Status

log = logging.getLogger("departures_board")

_TAG = re.compile(r"<[^>]*>")
_WS = re.compile(r"\s+")
_HHMM = re.compile(r"^(\d{1,2}):(\d{2})$")


def normalise_notice(value):
    """Strip HTML tags and collapse whitespace."""
    text = html.unescape(_TAG.sub(" ", value or ""))      # &nbsp; &amp; &pound; ... all handled
    text = _WS.sub(" ", text).strip()                      # \xa0 counts as whitespace here
    return re.sub(r"\s+([.,;:!?])", lambda m: m.group(1), text)


_REASON_LEAD = re.compile(
    r"^\s*this\s+\w+\s+(?:has been|was|is|will be)\s+\w+(?:\s+\w+){0,3}?\s+"
    r"(?:because of|due to|by|owing to)\s+(?=\S)", re.IGNORECASE)


def clean_reason(text):
    """The feed gives whole sentences ("This service has been cancelled because of a fault with the
    signalling system"); keep just the cause so alerts read "Reason: a fault with the signalling system"."""
    text = (text or "").strip()
    return _REASON_LEAD.sub("", text, count=1) or text or None


def parse_generated_at(text):
    """The feed's generatedAt, e.g. 2026-11-20T10:49:36.5552495+00:00 (7 fractional digits, UTC offset).
    Python 3.10's fromisoformat only takes 3 or 6 digits, so normalise first. None if unparseable."""
    if not text:
        return None
    t = str(text).strip().replace("Z", "+00:00")
    t = re.sub(r"\.(\d+)", lambda m: "." + m.group(1)[:6].ljust(6, "0"), t, count=1)
    try:
        return datetime.fromisoformat(t)
    except ValueError:
        return None


def to_local_naive(dt, tz=None):
    """An aware datetime as naive local time (rail times are local). `tz` overrides the PC's zone."""
    if dt is None or dt.tzinfo is None:
        return dt
    return dt.astimezone(tz).replace(tzinfo=None)


def _minutes(hhmm):
    m = _HHMM.match(hhmm or "")
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def parse_status(scheduled, expected, is_cancelled=False):
    """Reduce (std, etd) to (Status, minutes_late). Unknown strings are logged, never raised."""
    if is_cancelled or (expected or "").strip().lower() == "cancelled":
        return Status.CANCELLED, 0
    e = (expected or "").strip()
    if e.lower() == "on time":
        return Status.ON_TIME, 0
    if e.lower() == "delayed":
        return Status.DELAYED_UNKNOWN, 0
    a, b = _minutes(scheduled), _minutes(e)
    if a is not None and b is not None:
        late = (b - a) % 1440          # handles the midnight wrap (23:55 -> 00:05 = 10)
        if late > 720:                 # "earlier than scheduled": treat as on time, not 23h late
            return Status.ON_TIME, 0
        return (Status.DELAYED, late) if late > 0 else (Status.ON_TIME, 0)
    log.warning("Unrecognised expected-time value %r", expected)
    return Status.UNKNOWN, 0


def _place(item, kind):
    key = "destination" if kind == "departures" else "origin"
    places = item.get(key) or []
    names = [p.get("locationName", "") for p in places if isinstance(p, dict)]
    return " & ".join(n for n in names if n) or "?"


def parse_service(item, kind="departures"):
    sched_key, exp_key = ("std", "etd") if kind == "departures" else ("sta", "eta")
    scheduled = item.get(sched_key) or ""
    expected = item.get(exp_key) or ""
    status, late = parse_status(scheduled, expected, bool(item.get("isCancelled")))
    reason = item.get("cancelReason") if status is Status.CANCELLED else item.get("delayReason")
    platform = item.get("platform")
    return Service(
        service_id=str(item.get("serviceID") or f"{scheduled}-{_place(item, kind)}"),
        scheduled=scheduled, place=_place(item, kind),
        platform=str(platform) if platform not in (None, "") else None,
        status=status, minutes_late=late, expected=expected,
        operator=item.get("operator") or "", operator_code=item.get("operatorCode") or "",
        reason=clean_reason(reason) if reason else None)


def _notice_value(m):
    """nrccMessages items are {"Value": "<html>"} on the live feed; tolerate any key casing."""
    if isinstance(m, dict):
        for k, v in m.items():
            if str(k).lower() == "value":
                return v
        return ""
    return str(m)


def parse_board(data, kind="departures"):
    """Parse a StationBoard dict. Missing or malformed pieces degrade to an empty/partial board."""
    data = data if isinstance(data, dict) else {}
    items = data.get("trainServices") or []
    services = []
    for item in items:
        if isinstance(item, dict):
            try:
                services.append(parse_service(item, kind))
            except Exception:  # one bad row must not blank the board
                log.exception("Skipping unparseable service row")
    seen, notices = set(), []
    for m in data.get("nrccMessages") or []:
        text = normalise_notice(_notice_value(m))
        if text and text.lower() not in seen:
            seen.add(text.lower())
            notices.append(Notice(text))
    return Board(kind=kind, station_name=data.get("locationName") or "", crs=data.get("crs") or "",
                 generated_at=data.get("generatedAt") or "", services=services, notices=notices)
