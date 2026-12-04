"""Chooses the board data source. RdmLdbProvider is the only code that touches the network.

The endpoint form, header name and parameter names come from the build spec's "community reports" and
are UNVERIFIED until milestone M0 has been run against the product's Specification tab. The URLs are
config values (`departures_url`, `arrivals_url`) so M0 can correct them without a code change.
"""
from __future__ import annotations

import logging

import requests

from . import __version__
from .config import resolve_api_key, resolve_arrivals_key
from .errors import AuthError, BackoffError, FeedError, NotConfiguredError
from .mock import MockProvider
from .parser import parse_board

log = logging.getLogger("departures_board")

USER_AGENT = f"departures-board/{__version__} (personal station board)"
MAX_TIME_WINDOW_MIN = 120          # LDBWS caps timeWindow at 120 minutes
_BOARD_KEYS = ("trainServices", "locationName", "generatedAt", "nrccMessages")


def _unwrap(data):
    """Some gateways wrap the StationBoard in a single result object; find the board either way."""
    if not isinstance(data, dict) or any(k in data for k in _BOARD_KEYS):
        return data
    for v in data.values():
        if isinstance(v, dict) and any(k in v for k in _BOARD_KEYS):
            return v
    return data


class RdmLdbProvider:
    is_mock = False

    def __init__(self, api_key, departures_url, arrivals_url="", rows=20, time_window_min=90,
                 session=None, timeout=15, arrivals_api_key=None):
        self.api_key = api_key
        # each Rail Data Marketplace product has its own consumer key
        self.keys = {"departures": api_key, "arrivals": arrivals_api_key or api_key}
        self.urls = {"departures": departures_url, "arrivals": arrivals_url}
        self.rows = rows
        self.time_window_min = int(min(MAX_TIME_WINDOW_MIN, max(1, time_window_min)))
        self.session = session or requests.Session()
        self.timeout = timeout

    def _request_params(self, kind, dest_crs):
        params = {"numRows": self.rows, "timeWindow": self.time_window_min}
        if dest_crs:
            params["filterCrs"] = dest_crs.upper()
            params["filterType"] = "to" if kind == "departures" else "from"
        return params

    def raw(self, crs, kind="departures", dest_crs=""):
        template = self.urls.get(kind)
        if not template:
            raise NotConfiguredError(f"No {kind} URL configured (set {kind}_url under [trains.api]).")
        url = template.format(crs=crs.upper())
        try:
            r = self.session.get(url, params=self._request_params(kind, dest_crs), timeout=self.timeout,
                                 headers={"x-apikey": self.keys.get(kind) or self.api_key, "User-Agent": USER_AGENT,
                                          "Accept": "application/json"})
        except requests.Timeout as e:
            raise FeedError(f"timed out: {e}") from e
        except requests.RequestException as e:
            raise FeedError(f"connection problem: {e}") from e
        code = r.status_code
        if code in (401, 403):
            hint = (" (the arrivals product has its own consumer key: set RDM_ARRIVALS_API_KEY)"
                    if kind == "arrivals" else "")
            raise AuthError(f"HTTP {code}: key rejected, not subscribed to this product, or lapsed{hint}")
        if code == 429 or code >= 500:
            raise BackoffError(f"HTTP {code}")
        if code >= 400:
            raise FeedError(f"HTTP {code}: {r.text[:120]!r}")
        try:
            return _unwrap(r.json())
        except ValueError as e:
            raise FeedError("response was not valid JSON") from e

    def fetch(self, crs, kind="departures", dest_crs=""):
        data = self.raw(crs, kind, dest_crs)
        if not isinstance(data, dict):
            raise FeedError("unexpected response shape")
        if data.get("generatedAt"):
            log.debug("board generatedAt %s", data["generatedAt"])
        return parse_board(data, kind)


def make_board_provider(cfg):
    if cfg.mock:
        return MockProvider()
    return RdmLdbProvider(resolve_api_key(cfg), cfg.departures_url, cfg.arrivals_url,
                          time_window_min=cfg.lookahead_min, arrivals_api_key=resolve_arrivals_key(cfg))
