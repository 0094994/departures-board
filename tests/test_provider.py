import pytest
import requests

from departures_board.errors import AuthError, BackoffError, FeedError
from departures_board.provider import RdmLdbProvider, USER_AGENT, make_board_provider
from departures_board.config import Config
from departures_board.models import Status

BOARD = {"generatedAt": "2026-11-20T08:00:00", "locationName": "York", "crs": "YRK",
         "nrccMessages": [{"value": "<p>Delays <b>likely</b>.</p>"}],
         "trainServices": [
             {"serviceID": "a", "std": "08:05", "etd": "08:13", "platform": "2",
              "destination": [{"locationName": "Newcastle"}], "operator": "Northern", "operatorCode": "NT"},
             {"serviceID": "b", "std": "08:20", "etd": "Cancelled", "isCancelled": True,
              "destination": [{"locationName": "Leeds"}], "cancelReason": "crew"}]}


class Resp:
    def __init__(self, status=200, data=None, text=""):
        self.status_code, self._data, self.text = status, data, text

    def json(self):
        if self._data is None:
            raise ValueError("bad json")
        return self._data


class FakeSession:
    def __init__(self, *items):
        self.items, self.calls = list(items), []

    def get(self, url, params=None, timeout=None, headers=None):
        self.calls.append({"url": url, "params": params, "timeout": timeout, "headers": headers})
        item = self.items.pop(0) if len(self.items) > 1 else self.items[0]
        if isinstance(item, Exception):
            raise item
        return item


def make(*items, **kw):
    s = FakeSession(*items)
    return RdmLdbProvider("KEY123", "https://api/dep/{crs}", kw.pop("arrivals_url", ""), session=s, **kw), s


def test_request_shape_and_parsing():
    p, s = make(Resp(200, BOARD))
    board = p.fetch("yrk", "departures", "kgx")
    call = s.calls[0]
    assert call["url"] == "https://api/dep/YRK"
    assert call["params"] == {"numRows": 20, "timeWindow": 90, "filterCrs": "KGX", "filterType": "to"}
    assert call["headers"]["x-apikey"] == "KEY123" and call["headers"]["User-Agent"] == USER_AGENT
    assert call["timeout"]
    assert [x.place for x in board.services] == ["Newcastle", "Leeds"]
    assert board.services[0].minutes_late == 8 and board.services[1].status is Status.CANCELLED
    assert board.notices[0].text == "Delays likely."


def test_no_filter_params_when_no_destination_and_window_is_capped():
    p, s = make(Resp(200, BOARD), time_window_min=500)
    p.fetch("YRK")
    assert s.calls[0]["params"] == {"numRows": 20, "timeWindow": 120}


def test_arrivals_use_from_filter_and_need_a_url():
    p, s = make(Resp(200, BOARD), arrivals_url="https://api/arr/{crs}")
    p.fetch("YRK", "arrivals", "LDS")
    assert s.calls[0]["url"] == "https://api/arr/YRK" and s.calls[0]["params"]["filterType"] == "from"
    p2, _ = make(Resp(200, BOARD))
    with pytest.raises(FeedError, match="arrivals"):
        p2.fetch("YRK", "arrivals")


@pytest.mark.parametrize("status,exc", [(401, AuthError), (403, AuthError), (429, BackoffError),
                                        (500, BackoffError), (503, BackoffError), (404, FeedError),
                                        (400, FeedError)])
def test_status_codes_map_to_errors(status, exc):
    p, _ = make(Resp(status, text="nope"))
    with pytest.raises(exc) as e:
        p.fetch("YRK")
    assert type(e.value) is exc or isinstance(e.value, exc)
    if exc is FeedError:
        assert not isinstance(e.value, (AuthError, BackoffError))


def test_network_and_json_problems_are_feed_errors():
    for item in (requests.Timeout("slow"), requests.ConnectionError("down")):
        p, _ = make(item)
        with pytest.raises(FeedError):
            p.fetch("YRK")
    p, _ = make(Resp(200, None))
    with pytest.raises(FeedError, match="JSON"):
        p.fetch("YRK")


def test_wrapped_and_empty_boards():
    p, _ = make(Resp(200, {"GetDepBoardWithDetailsResult": BOARD}))
    assert len(p.fetch("YRK").services) == 2
    p, _ = make(Resp(200, {"generatedAt": "2026-11-20T08:00:00", "locationName": "X", "crs": "XXX"}))
    assert p.fetch("XXX").services == []                    # an empty board is valid, not an error


def test_factory_picks_provider_and_key(monkeypatch):
    monkeypatch.setenv("RDM_API_KEY", "envkey")
    assert make_board_provider(Config(mock=True)).is_mock
    live = make_board_provider(Config(api_key="filekey"))
    assert not live.is_mock and live.api_key == "envkey"


def test_each_product_uses_its_own_key():
    s = FakeSession(Resp(200, BOARD))
    p = RdmLdbProvider("DEPKEY", "https://api/dep/{crs}", "https://api/arr/{crs}", session=s,
                       arrivals_api_key="ARRKEY")
    p.fetch("YRK", "departures")
    p.fetch("YRK", "arrivals")
    assert s.calls[0]["headers"]["x-apikey"] == "DEPKEY"
    assert s.calls[1]["headers"]["x-apikey"] == "ARRKEY"


def test_arrivals_falls_back_to_the_departures_key_when_no_separate_key():
    s = FakeSession(Resp(200, BOARD))
    p = RdmLdbProvider("DEPKEY", "https://api/dep/{crs}", "https://api/arr/{crs}", session=s)
    p.fetch("YRK", "arrivals")
    assert s.calls[0]["headers"]["x-apikey"] == "DEPKEY"


def test_arrivals_auth_error_says_it_needs_its_own_key_and_not_the_key_itself():
    p = RdmLdbProvider("DEPKEY", "https://api/dep/{crs}", "https://api/arr/{crs}",
                       session=FakeSession(Resp(401)), arrivals_api_key="SECRETARR")
    with pytest.raises(AuthError) as e:
        p.fetch("YRK", "arrivals")
    assert "RDM_ARRIVALS_API_KEY" in str(e.value)
    assert "SECRETARR" not in str(e.value) and "DEPKEY" not in str(e.value)
    q = RdmLdbProvider("DEPKEY", "https://api/dep/{crs}", session=FakeSession(Resp(403)))
    with pytest.raises(AuthError) as e2:
        q.fetch("YRK", "departures")
    assert "RDM_ARRIVALS_API_KEY" not in str(e2.value)


def test_factory_passes_arrivals_key(monkeypatch):
    monkeypatch.delenv("RDM_API_KEY", raising=False)
    monkeypatch.delenv("RDM_ARRIVALS_API_KEY", raising=False)
    live = make_board_provider(Config(api_key="dep", arrivals_api_key="arr"))
    assert live.keys == {"departures": "dep", "arrivals": "arr"}
    monkeypatch.setenv("RDM_ARRIVALS_API_KEY", "envarr")
    assert make_board_provider(Config(api_key="dep", arrivals_api_key="arr")).keys["arrivals"] == "envarr"
