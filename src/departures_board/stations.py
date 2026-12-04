"""Bundled station dataset and nearest-station lookup. No network, no IP geolocation."""
from __future__ import annotations

import csv
import logging
from dataclasses import dataclass
from pathlib import Path

from .geo import haversine_km

log = logging.getLogger("departures_board")

DATA_FILE = Path(__file__).parent / "data" / "stations.csv"


@dataclass(frozen=True)
class Station:
    crs: str
    name: str
    lat: float
    lon: float

    def label(self, distance_km=None):
        text = f"{self.name} ({self.crs})"
        return text if distance_km is None else f"{text}, {distance_km:.1f} km"


def load_stations(path=None):
    """Load the bundled CSV. A missing or bad file returns [] and logs a warning, never raises."""
    path = Path(path) if path else DATA_FILE
    stations = []
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                try:
                    crs = row["crsCode"].strip().upper()
                    if len(crs) != 3:
                        continue
                    stations.append(Station(crs, row["stationName"].strip(),
                                            float(row["lat"]), float(row["long"])))
                except (KeyError, ValueError, AttributeError):
                    continue  # skip a malformed row, keep the rest
    except (OSError, csv.Error, UnicodeDecodeError) as e:
        log.warning("Could not load station list %s: %s. Enter a CRS code manually.", path, e)
        return []
    if not stations:
        log.warning("Station list %s had no usable rows. Enter a CRS code manually.", path)
    return stations


def nearest(stations, lat, lon, n=3):
    """The n nearest stations as [(Station, km)], closest first. [] if home is unset."""
    if lat == 0.0 and lon == 0.0:
        return []
    ranked = sorted(((s, haversine_km(lat, lon, s.lat, s.lon)) for s in stations),
                    key=lambda t: t[1])
    return ranked[:n]


def find(stations, crs):
    crs = (crs or "").strip().upper()
    return next((s for s in stations if s.crs == crs), None)


AUTO_LABEL = "Automatic (nearest to home)"


def station_choices(stations, lat, lon, n=3):
    """Ordered {label: crs} for a station dropdown: automatic first, then the n nearest with distance.
    The automatic entry maps to "" (meaning: always use the nearest to home)."""
    choices = {AUTO_LABEL: ""}
    for st, km in nearest(stations, lat, lon, n):
        choices[st.label(km)] = st.crs
    return choices


def label_for(stations, choices, crs):
    """The text a dropdown should show for a saved CRS value."""
    crs = (crs or "").strip().upper()
    for label, value in choices.items():
        if value == crs:
            return label
    st = find(stations, crs)
    return st.label() if st else crs


@dataclass
class Selection:
    crs: str | None                 # the station to show; None = ask the user for a CRS code
    manual: bool                    # True when it came from config / --station
    candidates: list                # [(Station, km)] nearest three, for the settings dropdown


def select_station(stations, lat, lon, home_crs=""):
    """Manual home_crs always wins; otherwise preselect the nearest of the three."""
    candidates = nearest(stations, lat, lon)
    home_crs = (home_crs or "").strip().upper()
    if home_crs:
        return Selection(home_crs, True, candidates)
    if candidates:
        return Selection(candidates[0][0].crs, False, candidates)
    return Selection(None, False, candidates)
