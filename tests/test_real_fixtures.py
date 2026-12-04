"""Tests against REAL responses captured from the Rail Data Marketplace on 2026-11-20 (milestone M0):
board_normal = Victoria, board_delays = Leeds, board_cancelled = Waterloo, board_notices = Manchester."""
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from departures_board.config import Config
from departures_board.models import Status
from departures_board.parser import (clean_reason, normalise_notice, parse_board, parse_generated_at,
                                     to_local_naive)
from departures_board.provider import RdmLdbProvider
from departures_board.service import AlertService

FX = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FX / f"{name}.json").read_text(encoding="utf-8"))


def board(name):
    return parse_board(load(name))


def statuses(b):
    return Counter(s.status for s in b.services)


# --- all four fixtures parse ------------------------------------------------------
def test_normal_board_all_on_time_with_real_shape():
    b = board("board_normal")
    assert b.station_name == "London Victoria" and b.crs == "VIC"
    assert len(b.services) == 20 and statuses(b) == {Status.ON_TIME: 20}
    assert all(s.scheduled and s.place and s.service_id for s in b.services)
    assert any(s.platform is None for s in b.services) and any(s.platform for s in b.services)


def test_delays_board_has_times_and_delayed_without_estimate():
    b = board("board_delays")
    c = statuses(b)
    assert c[Status.DELAYED] == 4 and c[Status.DELAYED_UNKNOWN] == 1 and c[Status.ON_TIME] == 14
    late = [s for s in b.services if s.status is Status.DELAYED]
    assert all(s.minutes_late > 0 and ":" in s.expected for s in late)
    assert all(s.status_text.startswith("Exp ") for s in late)
    unknown = next(s for s in b.services if s.status is Status.DELAYED_UNKNOWN)
    assert unknown.minutes_late == 0 and unknown.status_text == "Delayed"


def test_cancelled_board_cleans_reasons_to_just_the_cause():
    b = board("board_cancelled")
    cancelled = [s for s in b.services if s.status is Status.CANCELLED]
    assert len(cancelled) == 2 and all(s.expected == "Cancelled" for s in cancelled)
    assert {s.reason for s in cancelled} == {"a fault with the signalling system"}
    assert statuses(b)[Status.DELAYED_UNKNOWN] == 1


def test_notices_board_strips_html_and_entities():
    b = board("board_notices")
    assert len(b.notices) == 3
    for n in b.notices:
        assert "<" not in n.text and "&nbsp;" not in n.text and "\xa0" not in n.text
        assert "  " not in n.text and n.text == n.text.strip()
    assert any("Altrincham" in n.text and "delayed, revised or cancelled" in n.text for n in b.notices)
    assert any(n.text.endswith("National Rail website.") for n in b.notices)


def test_notice_key_is_capital_V_on_the_live_feed():
    raw = load("board_notices")["nrccMessages"][0]
    assert "Value" in raw and "value" not in raw                # why the parser must be case tolerant
    assert board("board_notices").notices                       # regression: used to come back empty


def test_every_fixture_parses_and_boards_without_notices_are_ok():
    for name in ("board_normal", "board_delays", "board_cancelled", "board_notices"):
        b = board(name)
        assert b.services and b.station_name and b.generated_at
    assert load("board_delays").get("nrccMessages") in (None, [])   # no notices key content: still valid
    assert board("board_delays").notices == []


# --- reasons, entities and timestamps ---------------------------------------------
@pytest.mark.parametrize("raw,clean", [
    ("This service has been cancelled because of a fault with the signalling system",
     "a fault with the signalling system"),
    ("This service has been delayed by a fault with barriers at a level crossing",
     "a fault with barriers at a level crossing"),
    ("This service has been cancelled because of a member of train crew being unavailable",
     "a member of train crew being unavailable"),
    ("This train has been revised en route because of flooding", "flooding"),
    ("This service has been cancelled", "This service has been cancelled"),   # no cause: untouched
    ("Flooding near the station", "Flooding near the station"),
    ("", None),
])
def test_clean_reason(raw, clean):
    assert clean_reason(raw) == clean


def test_normalise_notice_handles_any_entity():
    assert normalise_notice("<p>Fares&nbsp;rise &pound;5 &amp; more&#33;</p>") == "Fares rise £5 & more!"


def test_generated_at_real_format_parses_on_python_310_too():
    dt = parse_generated_at(load("board_normal")["generatedAt"])
    assert dt is not None and dt.tzinfo is not None and dt.utcoffset() == timedelta(0)
    assert parse_generated_at("2026-11-20T10:49:36.5552495+00:00").minute == 49     # 7 fractional digits
    assert parse_generated_at("2026-11-20T10:49:36.5+00:00").second == 36
    assert parse_generated_at("2026-11-20T10:49:36Z").hour == 10
    assert parse_generated_at("2026-11-20T10:49:36").tzinfo is None
    assert parse_generated_at("garbage") is None and parse_generated_at(None) is None


def test_feed_utc_time_converts_to_local_so_bst_is_not_an_hour_out():
    summer = parse_generated_at("2026-07-20T10:49:36.1234567+00:00")
    assert to_local_naive(summer, timezone(timedelta(hours=1))).hour == 11          # BST
    assert to_local_naive(summer, timezone.utc).hour == 10
    naive = datetime(2026, 7, 20, 10, 49)
    assert to_local_naive(naive) == naive and to_local_naive(None) is None


# --- through the real client and the alert logic ----------------------------------
class Resp:
    def __init__(self, data, status=200):
        self.status_code, self._d, self.text = status, data, ""

    def json(self):
        return self._d


class Session:
    def __init__(self, data):
        self.data, self.calls = data, []

    def get(self, url, params=None, timeout=None, headers=None):
        self.calls.append((url, params, headers))
        return Resp(self.data)


def test_provider_parses_a_real_response():
    s = Session(load("board_cancelled"))
    p = RdmLdbProvider("K", "https://x/{crs}", session=s)
    b = p.fetch("WAT")
    assert b.crs == "WAT" and len([x for x in b.services if x.status is Status.CANCELLED]) == 2


def test_real_cancelled_board_alerts_once_per_change_and_never_repeats():
    prov = Session(load("board_cancelled"))
    p = RdmLdbProvider("K", "https://x/{crs}", session=prov)
    sent = []

    class Sink:
        def send(self, a):
            sent.append(a)

    cfg = Config(lat=51.5, lon=-0.1, home_crs="WAT", alerts_enabled=True, briefing_time="",
                 lookahead_min=720)
    svc = AlertService(cfg, p, Sink(), clock=lambda: 1000.0, ignore_window=True,
                       now_fn=lambda: datetime(2026, 11, 20, 10, 50))
    first = svc.poll_once()
    cancels = [a for a in first if a.title.endswith("cancelled")]
    assert len(cancels) == 2
    assert all(a.title.endswith("to Chessington South cancelled") for a in cancels)
    assert all(a.body.startswith("Reason: a fault with the signalling system.") for a in cancels)
    assert any(a.title.endswith("now delayed") or " delayed" in a.title for a in first)    # "Delayed", no estimate
    assert any(a.title.startswith("Disruption at") for a in first)                         # a notice
    assert all(a.url.startswith("https://www.realtimetrains.co.uk/") for a in first)
    n = len(sent)
    assert svc.poll_once() == [] and len(sent) == n          # same board again: nothing new


# --- ARRIVALS: real responses captured 2026-11-20 (Waterloo, Manchester Piccadilly) -------------------
def arr(name):
    return parse_board(load(name), "arrivals")


def test_arrivals_use_sta_eta_and_origin():
    b = arr("board_arrivals_cancelled")
    assert b.kind == "arrivals" and b.crs == "WAT" and len(b.services) == 20
    assert all(s.scheduled and ":" in s.scheduled for s in b.services)          # from "sta", not "std"
    raw = load("board_arrivals_cancelled")["trainServices"][0]
    assert "sta" in raw and "std" not in raw and "origin" in raw
    assert b.services[0].place == raw["origin"][0]["locationName"]              # place = origin for arrivals


def test_arrivals_cancellations_delays_and_cleaned_reasons():
    b = arr("board_arrivals_cancelled")
    cancelled = [s for s in b.services if s.status is Status.CANCELLED]
    assert len(cancelled) == 2 and {s.place for s in cancelled} == {"Chessington South", "Dorking"}
    assert {s.reason for s in cancelled} == {"a fault with the signalling system"}
    late = next(s for s in b.services if s.place == "Weymouth & Poole")           # two origins joined
    assert late.status is Status.DELAYED and late.minutes_late == 9
    assert late.reason == "an operational incident earlier in its journey"
    assert statuses(b)[Status.ON_TIME] == 11


def test_arrivals_delayed_without_estimate_keeps_its_reason():
    b = arr("board_arrivals_delays")
    unknown = [s for s in b.services if s.status is Status.DELAYED_UNKNOWN]
    assert len(unknown) == 1 and unknown[0].place == "Carmarthen" and unknown[0].status_text == "Delayed"
    assert unknown[0].reason == "the train departing late to maintain customer connections"
    assert len(b.notices) == 3 and all("<" not in n.text for n in b.notices)


def test_arrivals_through_the_client_use_the_arrivals_url_filter_and_key():
    s = Session(load("board_arrivals_delays"))
    p = RdmLdbProvider("DEPKEY", "https://x/dep/{crs}", "https://x/arr/{crs}", session=s,
                       arrivals_api_key="ARRKEY")
    b = p.fetch("MAN", "arrivals", "LDS")
    url, params, headers = s.calls[0]
    assert url == "https://x/arr/MAN" and params["filterType"] == "from" and params["filterCrs"] == "LDS"
    assert headers["x-apikey"] == "ARRKEY"
    assert b.kind == "arrivals" and len(b.services) == 20
