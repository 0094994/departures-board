"""Plain data types for the trains feature. No I/O."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class Status(Enum):
    ON_TIME = "on time"
    DELAYED = "delayed"
    DELAYED_UNKNOWN = "delayed, no estimate"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Service:
    """One row of a board. For arrivals, `place` is the origin."""
    service_id: str
    scheduled: str                  # HH:MM
    place: str                      # destination (departures) or origin (arrivals)
    platform: Optional[str]
    status: Status
    minutes_late: int
    expected: str                   # the ETD/ETA string as shown: "On time", "08:07", "Cancelled"...
    operator: str = ""
    operator_code: str = ""
    reason: Optional[str] = None

    @property
    def status_text(self):
        """What the board's status column shows."""
        if self.status is Status.ON_TIME:
            return "On time"
        if self.status is Status.CANCELLED:
            return "Cancelled"
        if self.status is Status.DELAYED:
            return f"Exp {self.expected}"
        if self.status is Status.DELAYED_UNKNOWN:
            return "Delayed"
        return "?"


@dataclass(frozen=True)
class Notice:
    text: str


@dataclass
class Board:
    kind: str                       # "departures" or "arrivals"
    station_name: str
    crs: str
    generated_at: str               # as supplied by the feed
    services: list = field(default_factory=list)
    notices: list = field(default_factory=list)
