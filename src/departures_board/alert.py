"""The alert passed to notifiers."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone


def _now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Alert:
    title: str
    body: str
    url: str = ""
    source: str = "trains"
    key: str = ""           # stable id for dedupe and the missed-alert list
    timestamp: str = field(default_factory=_now_iso)
