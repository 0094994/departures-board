import json
from dataclasses import replace
from datetime import datetime

import pytest

from departures_board.config import Config, ConfigError, load_config, save_config, validate
from departures_board.alerts import board_url, build_alert
from departures_board.errors import AuthError, BackoffError, FeedError
from departures_board.models import Board, Notice, Service, Status
from departures_board.parser import parse_status
from departures_board.service import AlertService
from departures_board.tracker import Change, ServiceSnapshot
from departures_board.window import WatchWindow

TUE_0800 = datetime(2026, 11, 17, 8, 0)      # a Tuesday


def svc(sid="A", std="07:42", etd="On time", platform="3", cancelled=False, place="Leeds", reason=None):
    status, late = parse_status(std, etd, cancelled)
    return Service(sid, std, place, platform, status, late, etd, "LNER", "GR", reason)


def board(services, notices=()):
    return Board("departures", "York", "YRK", "2026-11-17T08:00:00", list(services),
                 [Notice(n) for n in notices])


class Scripted:
    """A provider that replays boards, or raises, one per fetch."""
    def __init__(self, *items):
        self.items = list(items)
        self.calls = 0

    def fetch(self, crs, kind="departures", dest=""):
        self.calls += 1
        item = self.items.pop(0) if len(self.items) > 1 else self.items[0]
        if isinstance(item, Exception):
            raise item
        return item


class Sink:
    def __init__(self):
        self.sent = []

    def send(self, alert):
        self.sent.append(alert)


def make(provider, tmp_path=None, **cfg_over):
    cfg_over.setdefault("briefing_time", "")      # off unless a test asks for it
    cfg = Config(lat=53.96, lon=-1.08, home_crs="YRK", alerts_enabled=True, **cfg_over)
    sink = Sink()
    s = AlertService(cfg, provider, sink, state_path=(tmp_path / "st.json") if tmp_path else None,
                           clock=lambda: 1000.0, now_fn=lambda: TUE_0800)
    return s, sink


# --- alert text -------------------------------------------------------------
def snap(status=Status.ON_TIME, late=0, platform="3", reason=None, expected=""):
    return ServiceSnapshot("A", "07:42", status, late, platform, reason, "Leeds", "GR", expected)


def alert(kind, prev, cur, **kw):
    return build_alert(Change(kind, prev, cur), home_crs="YRK", now=TUE_0800, **kw)


def test_alert_text_matches_spec():
    a = alert("delayed", snap(), snap(Status.DELAYED, 8, reason="signalling problem"))
    assert a.title == "07:42 to Leeds now 8 min late"
    assert a.body == "was on time. Platform 3. Reason: signalling problem"
    nxt = snap().__class__("B", "07:58", Status.ON_TIME, 0, "3", None, "Leeds", "GR")
    a = alert("cancelled", snap(), snap(Status.CANCELLED, reason="a shortage of train crew"), next_service=nxt)
    assert a.title == "07:42 to Leeds cancelled"
    assert a.body == "Reason: a shortage of train crew. Next: 07:58 (on time)"
    a = alert("reinstated", snap(Status.CANCELLED), snap(Status.DELAYED, 7, expected="07:49"))
    assert (a.title, a.body) == ("07:42 to Leeds reinstated", "Expected 07:49, platform 3")
    a = alert("recovered", snap(Status.DELAYED, 8), snap())
    assert (a.title, a.body) == ("07:42 to Leeds back on time", "was 8 min late")
    a = alert("platform_change", snap(platform="3"), snap(platform="5"))
    assert a.title == "07:42 to Leeds: platform 3 to 5" and a.body == "Now on time"
    assert a.source == "trains" and a.key


def test_click_through_url():
    url = board_url("https://x/{home_crs}/{date}/{time_from}-{time_to}", "YRK", "07:42", TUE_0800)
    assert url == "https://x/YRK/2026-11-17/0732-0812"
    assert board_url("https://x/{bogus}", "YRK", "07:42", TUE_0800).startswith("https://www.realtimetrains")


# --- watch window -----------------------------------------------------------
def test_window_open_closed_and_next():
    w = WatchWindow.from_config(["mon", "tue", "wed", "thu", "fri"], ["06:30", "09:30"], ["16:00", "19:00"])
    assert w.is_open(datetime(2026, 11, 17, 7, 0))
    assert not w.is_open(datetime(2026, 11, 17, 5, 0))
    assert not w.is_open(datetime(2026, 11, 17, 10, 0))
    assert not w.is_open(datetime(2026, 11, 21, 7, 0))          # Saturday
    assert w.describe_next(datetime(2026, 11, 17, 10, 0)) == "Trains: next check 16:00 Tue"
    assert w.describe_next(datetime(2026, 11, 20, 20, 0)) == "Trains: next check 06:30 Mon"


def test_window_validation():
    with pytest.raises(ConfigError, match="start before"):
        validate(Config(lat=1, lon=1, mock=True, window_morning=["09:30", "06:30"]))
    with pytest.raises(ConfigError, match="HH:MM"):
        validate(Config(lat=1, lon=1, mock=True, window_evening=["6pm", "7pm"]))
    with pytest.raises(ConfigError, match="at least 15"):
        validate(Config(lat=1, lon=1, mock=True, alerts_poll_interval_s=10))
    with pytest.raises(ConfigError, match="at least 1"):
        validate(Config(lat=1, lon=1, mock=True, delay_threshold_min=0))


def test_alert_config_round_trip(tmp_path):
    p = tmp_path / "c.toml"
    c = Config(lat=1, lon=1, mock=True, alerts_enabled=True, delay_threshold_min=7,
               window_days=["sat"], window_morning=["08:00", "09:00"],
               window_evening=[], mute_engineering_notices=False)
    save_config(c, p)
    r = load_config(p)
    assert (r.alerts_enabled, r.delay_threshold_min, r.window_days,
            r.window_morning, r.window_evening, r.mute_engineering_notices) == \
        (True, 7, ["sat"], ["08:00", "09:00"], [], False)
    assert Config().alerts_enabled is False        # off by default


# --- service ------------------------------------------------------------------
def test_change_produces_exactly_one_toast_and_never_repeats(tmp_path):
    prov = Scripted(board([svc()]), board([svc(etd="07:52")]), board([svc(etd="07:52")]))
    s, sink = make(prov)
    assert s.poll_once() == []                                # first sight, on time
    assert len(s.poll_once()) == 1 and s.poll_once() == []
    assert len(sink.sent) == 1 and sink.sent[0].title == "07:42 to Leeds now 10 min late"


def test_cancellation_alert_names_next_service():
    prov = Scripted(board([svc(), svc("B", std="07:58")]),
                    board([svc(etd="Cancelled", cancelled=True, reason="crew"), svc("B", std="07:58")]))
    s, sink = make(prov)
    s.poll_once()
    s.poll_once()
    assert sink.sent[0].body == "Reason: crew. Next: 07:58 (on time)"


def test_notice_alert_once_and_engineering_muted():
    b = board([svc()], notices=["Engineering work on Sunday.", "Delays due to a signal failure."])
    s, sink = make(Scripted(b))
    s.poll_once()
    s.poll_once()
    assert [a.title for a in sink.sent] == ["Disruption at York"]
    assert "signal failure" in sink.sent[0].body


def test_disabled_or_outside_window_makes_no_api_calls():
    prov = Scripted(board([svc()]))
    s, _ = make(prov)
    s.cfg = replace(s.cfg, alerts_enabled=False)
    assert s.poll_once() == [] and prov.calls == 0
    s.cfg = replace(s.cfg, alerts_enabled=True)
    s.now_fn = lambda: datetime(2026, 11, 17, 10, 0)          # between windows
    s.poll_once()
    s.now_fn = lambda: datetime(2026, 11, 21, 7, 0)           # Saturday
    s.poll_once()
    assert prov.calls == 0
    s.ignore_window = True
    s.poll_once()
    assert prov.calls == 1


def test_apply_disabling_stops_polling():
    prov = Scripted(board([svc()]))
    s, _ = make(prov)
    s.poll_once()
    s.apply(replace(s.cfg, alerts_enabled=False))
    s.poll_once()
    assert prov.calls == 1
    assert s.status_text() == "Trains alerts: off"


def test_outage_causes_no_spurious_alerts_and_one_warning():
    ok = board([svc(etd="07:52")])
    prov = Scripted(ok, *[FeedError("timeout")] * 7, ok)
    s, sink = make(prov)
    s.poll_once()
    assert len(sink.sent) == 1                                # the one genuine delay alert
    for _ in range(7):
        s.poll_once()
    unreachable = [a for a in sink.sent if a.key == "unreachable"]
    assert len(unreachable) == 1                              # once at the 5th failure, not every poll
    s.poll_once()                                             # back, unchanged
    assert len([a for a in sink.sent if a.key != "unreachable"]) == 1
    assert s.failures == 0
    assert any("restored" in m for _, m in s.messages)


def test_auth_error_alerts_once_and_stops_until_config_changes():
    prov = Scripted(AuthError("403"), board([svc()]))
    s, sink = make(prov)
    s.poll_once()
    s.poll_once()
    s.poll_once()
    assert prov.calls == 1 and len(sink.sent) == 1 and sink.sent[0].key == "auth-error"
    assert "key problem" in s.status_text()
    s.apply(s.cfg)                                            # key changed in Settings
    s.poll_once()
    assert prov.calls == 2


def test_backoff_steps_and_reset():
    prov = Scripted(*[BackoffError("429")] * 5, board([svc()]))
    s, _ = make(prov)
    waits = []
    for _ in range(5):
        s.poll_once()
        waits.append(s.next_extra_wait)
    assert waits == [120, 240, 480, 900, 900]
    s.poll_once()
    assert s.next_extra_wait == 0


def test_state_file_survives_restart_without_realerting(tmp_path):
    b = board([svc(etd="07:52")], notices=["Delays due to a signal failure."])
    s, sink = make(Scripted(b), tmp_path)
    s.poll_once()
    assert len(sink.sent) == 2
    s.stop()
    s2, sink2 = make(Scripted(b), tmp_path)
    s2.poll_once()
    assert sink2.sent == []
    assert json.loads((tmp_path / "st.json").read_text())["tracked"]


def test_service_thread_polls_and_stops_cleanly(tmp_path):
    import time
    prov = Scripted(board([svc()]))
    s, _ = make(prov)
    s.provider.is_mock = True
    s.start()
    time.sleep(0.5)
    assert prov.calls >= 1
    s.apply(replace(s.cfg, alerts_enabled=False))
    time.sleep(0.3)
    n = prov.calls
    time.sleep(0.5)
    assert prov.calls == n
    s.stop()


# --- daily briefing -----------------------------------------------------------
from departures_board.window import briefing_due  # noqa: E402

DAYS5 = ["mon", "tue", "wed", "thu", "fri"]


def test_briefing_due_rules():
    t = lambda d, h, m: datetime(2026, 11, d, h, m)          # 17 Nov 2026 is a Tuesday
    assert briefing_due(t(17, 7, 0), "07:00", DAYS5, None)
    assert briefing_due(t(17, 8, 30), "07:00", DAYS5, None)      # first poll after the time still counts
    assert not briefing_due(t(17, 6, 59), "07:00", DAYS5, None)  # too early
    assert not briefing_due(t(17, 9, 0), "07:00", DAYS5, None)   # stale: more than 2 h late
    assert not briefing_due(t(17, 7, 5), "07:00", DAYS5, "2026-11-17")   # already sent today
    assert briefing_due(t(17, 7, 5), "07:00", DAYS5, "2026-11-16")
    assert not briefing_due(t(21, 7, 5), "07:00", DAYS5, None)   # Saturday
    assert not briefing_due(t(17, 7, 5), "", DAYS5, None)        # empty disables


def test_briefing_text_matches_spec():
    from departures_board.alerts import build_briefing
    svcs = [svc("A", "07:42", "On time", "3"), svc("B", "07:58", "08:03", "3"),
            svc("C", "08:12", "Cancelled", None, cancelled=True), svc("D", "08:30")]
    a = build_briefing(svcs, home_name="York", dest_name="Leeds", now=TUE_0800)
    assert a.title == "Trains to Leeds this morning"
    assert a.body.splitlines() == ["07:42 on time P3", "07:58 5 late P3", "08:12 cancelled"]
    assert a.source == "trains" and a.key == "briefing:2026-11-17"
    assert build_briefing([], home_name="York", dest_name="", now=TUE_0800).title ==         "Trains from York this morning"
    assert "No services" in build_briefing([], home_name="X", dest_name="", now=TUE_0800).body


def test_briefing_sent_once_even_with_no_changes():
    s, sink = make(Scripted(board([svc(), svc("B", std="07:58")])), briefing_time="07:00",
                   dest_crs="LDS")
    s.poll_once()
    s.poll_once()
    s.poll_once()
    briefs = [a for a in sink.sent if a.key.startswith("briefing")]
    assert len(briefs) == 1 and len(sink.sent) == 1
    assert len(briefs[0].body.splitlines()) == 2                 # two services, two lines


def test_briefing_not_resent_after_restart_but_sent_next_day(tmp_path):
    b = board([svc()])
    s, sink = make(Scripted(b), tmp_path, briefing_time="07:00")
    s.poll_once()
    s.stop()
    assert len(sink.sent) == 1
    s2, sink2 = make(Scripted(b), tmp_path, briefing_time="07:00")
    s2.poll_once()
    assert sink2.sent == []                                      # same day, restored flag
    s2.now_fn = lambda: datetime(2026, 11, 18, 7, 30)            # Wednesday
    s2.poll_once()
    assert [a.key for a in sink2.sent] == ["briefing:2026-11-18"]


def test_briefing_disabled_by_blank_time_and_config_validation(tmp_path):
    s, sink = make(Scripted(board([svc()])))                     # helper default: blank
    s.poll_once()
    assert sink.sent == []
    with pytest.raises(ConfigError, match="briefing_time"):
        validate(Config(lat=1, lon=1, mock=True, briefing_time="7am"))
    validate(Config(lat=1, lon=1, mock=True, briefing_time=""))
    p = tmp_path / "c.toml"
    save_config(Config(lat=1, lon=1, mock=True, briefing_time="06:45"), p)
    assert load_config(p).briefing_time == "06:45"
    assert Config().briefing_time == "07:00"
