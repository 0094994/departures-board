"""Mock data source: LDBWS-shaped JSON that evolves between polls, so the board's flap animation
can be built and reviewed before the Rail Data Marketplace key arrives.

It emits the same dict shape the real provider will, and goes through the real parser.
Replaced by RdmLdbProvider once M0 has confirmed the live endpoint.
"""
from __future__ import annotations

import random
import threading
from datetime import datetime, timedelta

from .parser import parse_board

# (place, calling_points_after, operator, operator_code)
_DESTS = [
    ("Newcastle", ["Darlington", "Durham", "Newcastle"], "LNER", "GR"),
    ("London Kings Cross", ["Doncaster", "Peterborough", "London Kings Cross"], "LNER", "GR"),
    ("Hull", ["Selby", "Hull"], "Northern", "NT"),
    ("Leeds", ["Church Fenton", "Leeds"], "Northern", "NT"),
    ("Scarborough", ["Malton", "Seamer", "Scarborough"], "TransPennine Express", "TP"),
    ("Manchester Airport", ["Leeds", "Huddersfield", "Manchester Airport"], "TransPennine Express", "TP"),
]

_NOTICES = [
    "<p>Trains between York and Leeds may be <strong>delayed</strong> by up to 15 minutes "
    "due to a signalling fault.</p>",
    "<p>Engineering work this weekend: some services will be replaced by a <a href='#'>replacement "
    "bus</a>.</p>",
]
_REASONS = ["a signalling problem", "a shortage of train crew", "an earlier fault with this train",
            "congestion"]


class MockProvider:
    """fetch(crs, kind, dest_crs) -> Board. `mutate` controls how much changes per poll."""

    is_mock = True

    def __init__(self, seed=None, now=None, mutate=True):
        self.rng = random.Random(seed)
        self._now = now or datetime.now
        self.mutate = mutate
        self._state = {}      # (kind, key) -> dict of mutable fields
        self._polls = 0
        self._anchor = None
        self._lock = threading.Lock()

    # -- helpers --------------------------------------------------------
    def _base_times(self, now):
        """(slot, time) for the next 10 services. Slots are anchored to the first poll, so a train
        keeps its identity (and state) as the clock advances and drops off once it has left."""
        if self._anchor is None:
            self._anchor = now.replace(second=0, microsecond=0)
        cutoff = now.replace(second=0, microsecond=0) - timedelta(minutes=1)
        slots = [(i, self._anchor + timedelta(minutes=4 + 7 * i + (i % 3))) for i in range(150)]
        return [(i, t) for i, t in slots if t >= cutoff][:10]

    def _evolve(self, key, base):
        st = self._state.setdefault(key, {"late": 0, "cancelled": False,
                                          "platform": str(self.rng.randint(1, 4)),
                                          "reason": None, "unknown": False})
        if self.mutate and self._polls > 1:
            roll = self.rng.random()
            if roll < 0.08 and not st["cancelled"]:
                st["late"] += self.rng.choice([2, 3, 5, 8])
                st["reason"] = self.rng.choice(_REASONS)
            elif roll < 0.11 and not st["cancelled"]:
                st["cancelled"], st["reason"] = True, self.rng.choice(_REASONS)
            elif roll < 0.15:
                st["platform"] = str(self.rng.randint(1, 4))
            elif roll < 0.18 and st["late"]:
                st["late"] = 0
        return st

    # -- the "API" ------------------------------------------------------
    def raw(self, crs, kind="departures", dest_crs=""):
        """The LDBWS-shaped dict, before parsing."""
        with self._lock:
            return self._raw(crs, kind, dest_crs)

    def _raw(self, crs, kind, dest_crs):
        self._polls += 1
        now = self._now()
        sched_key, exp_key = ("std", "etd") if kind == "departures" else ("sta", "eta")
        place_key = "destination" if kind == "departures" else "origin"
        services = []
        for i, t in self._base_times(now):
            place, calling, op, code = _DESTS[(i + (3 if kind == "arrivals" else 0)) % len(_DESTS)]
            if dest_crs and dest_crs.upper() not in _calling_codes(calling):
                continue
            key = (kind, i)
            st = self._evolve(key, t)
            item = {"serviceID": f"MOCK{kind[0]}{t:%H%M}{i}", sched_key: f"{t:%H:%M}",
                    place_key: [{"locationName": place}], "operator": op, "operatorCode": code,
                    "platform": st["platform"], "isCancelled": st["cancelled"]}
            if st["cancelled"]:
                item[exp_key], item["cancelReason"] = "Cancelled", st["reason"]
            elif st["late"]:
                item[exp_key] = f"{t + timedelta(minutes=st['late']):%H:%M}"
                item["delayReason"] = st["reason"]
            else:
                item[exp_key] = "On time"
            services.append(item)
        data = {"generatedAt": now.isoformat(timespec="seconds"), "locationName": _name(crs),
                "crs": crs.upper(), "trainServices": services}
        if self._polls % 6 < 3:
            data["nrccMessages"] = [{"value": m} for m in _NOTICES]
        return data

    def fetch(self, crs, kind="departures", dest_crs=""):
        return parse_board(self.raw(crs, kind, dest_crs), kind)


def _name(crs):
    from .stations import find, load_stations
    s = find(load_stations(), crs)
    return s.name if s else crs.upper()


def _calling_codes(calling):
    from .stations import load_stations
    names = {s.name: s.crs for s in load_stations()}
    return {names.get(c, c[:3].upper()) for c in calling}
