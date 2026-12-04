import io
import json

from departures_board import notify
from departures_board.alert import Alert


def alert():
    return Alert(title="07:42 to Leeds cancelled", body="Reason: crew", url="http://x", key="k")


def test_jsonl_records_source_and_key(tmp_path):
    notify.JsonlNotifier(tmp_path / "l.jsonl").send(alert())
    rec = json.loads((tmp_path / "l.jsonl").read_text())
    assert rec["source"] == "trains" and rec["key"] == "k" and rec["title"].startswith("07:42")


def test_console_prints_title_body_url():
    out = io.StringIO()
    notify.ConsoleNotifier(out=out).send(alert())
    assert "07:42 to Leeds cancelled: Reason: crew http://x" in out.getvalue()


def test_desktop_is_silent_when_quiet_but_others_still_log(tmp_path, monkeypatch):
    sent = []
    d = notify.DesktopNotifier()
    d._send = sent.append
    monkeypatch.setattr(notify, "windows_quiet_state", lambda: True)
    multi = notify.MultiNotifier([d, notify.JsonlNotifier(tmp_path / "l.jsonl")])
    multi.send(alert())
    assert sent == [] and (tmp_path / "l.jsonl").exists()          # no toast, still logged
    monkeypatch.setattr(notify, "windows_quiet_state", lambda: False)
    multi.send(alert())
    assert len(sent) == 1


def test_mute_for_an_hour_suppresses_toasts(monkeypatch):
    import time
    sent = []
    d = notify.DesktopNotifier(quiet_when_gaming=False)
    d._send = sent.append
    d.mute_until = time.monotonic() + 60
    d.send(alert())
    assert sent == []
    d.mute_until = 0
    d.send(alert())
    assert len(sent) == 1


def test_one_failing_sink_does_not_silence_the_rest(tmp_path):
    class Boom:
        def send(self, a):
            raise RuntimeError("no")
    notify.MultiNotifier([Boom(), notify.JsonlNotifier(tmp_path / "l.jsonl")]).send(alert())
    assert (tmp_path / "l.jsonl").exists()
