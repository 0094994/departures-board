import pytest

from departures_board.cli import build_config, build_parser
from departures_board.config import (Config, ConfigError, load_config, resolve_api_key, save_config,
                                     validate)


def ok(**kw):
    return Config(lat=53.96, lon=-1.08, mock=True, **kw)


def test_crs_validation():
    with pytest.raises(ConfigError, match="three letters"):
        validate(ok(home_crs="DH"))
    with pytest.raises(ConfigError, match="same"):
        validate(ok(home_crs="LDS", dest_crs="lds"))
    validate(ok(home_crs="LDS", dest_crs="KGX"))


def test_blank_key_refused_with_instructions_unless_mock(monkeypatch):
    monkeypatch.delenv("RDM_API_KEY", raising=False)
    with pytest.raises(ConfigError, match="raildata.org.uk"):
        validate(Config(lat=53.96, lon=-1.08))
    validate(Config(lat=53.96, lon=-1.08, mock=True))                      # mock needs no key
    validate(Config(lat=53.96, lon=-1.08, api_key="from-file"))
    monkeypatch.setenv("RDM_API_KEY", "from-env")
    validate(Config(lat=53.96, lon=-1.08))


def test_env_key_wins_over_config(monkeypatch):
    monkeypatch.setenv("RDM_API_KEY", " env-key ")
    assert resolve_api_key(Config(api_key="file-key")) == "env-key"
    monkeypatch.delenv("RDM_API_KEY")
    assert resolve_api_key(Config(api_key="file-key")) == "file-key"


def test_other_validation():
    with pytest.raises(ConfigError, match="at least 15"):
        validate(ok(alerts_poll_interval_s=10))
    with pytest.raises(ConfigError, match="at least 15"):
        validate(ok(board_poll_interval_s=5))
    with pytest.raises(ConfigError, match="at least 1"):
        validate(ok(delay_threshold_min=0))
    with pytest.raises(ConfigError, match="start before"):
        validate(ok(window_morning=["09:30", "06:30"]))
    with pytest.raises(ConfigError, match="HH:MM"):
        validate(ok(window_evening=["6pm", "7pm"]))
    with pytest.raises(ConfigError, match="briefing_time"):
        validate(ok(briefing_time="7am"))
    with pytest.raises(ConfigError, match="{home_crs}"):
        validate(ok(board_url_template="https://x"))
    with pytest.raises(ConfigError, match="{crs}"):
        validate(ok(departures_url="https://x"))
    with pytest.raises(ConfigError, match="lat"):
        validate(Config(lat=99, lon=0, mock=True))


def test_everything_round_trips(tmp_path):
    p = tmp_path / "c.toml"
    c = Config(lat=53.96, lon=-1.08, home_crs="YRK", dest_crs="KGX", api_key="k", mock=True,
               arrivals_url="https://x/{crs}", board_poll_interval_s=45, style="plain",
               alerts_enabled=True, delay_threshold_min=7, briefing_time="06:45",
               window_days=["sat"], window_morning=["08:00", "09:00"], window_evening=[],
               mute_engineering_notices=False, quiet_processes=["a.exe"], desktop_notifications=False)
    save_config(c, p)
    assert load_config(p) == c
    assert Config().alerts_enabled is False and Config().briefing_time == "07:00"


def test_cli_overrides(tmp_path):
    p = tmp_path / "c.toml"
    save_config(Config(lat=53.96, lon=-1.08, mock=True), p)
    cfg, path = build_config(build_parser().parse_args(
        ["--config", str(p), "--station", "lds", "--dest", "kgx", "--no-notify", "--dry-run"]))
    assert (cfg.home_crs, cfg.dest_crs) == ("LDS", "KGX")
    assert cfg.desktop_notifications is False and cfg.dry_run and path == p


def test_missing_config_file_is_a_clear_error(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.toml")


def test_arrivals_key_resolution_order(monkeypatch):
    from departures_board.config import resolve_arrivals_key
    monkeypatch.delenv("RDM_API_KEY", raising=False)
    monkeypatch.delenv("RDM_ARRIVALS_API_KEY", raising=False)
    c = Config(api_key="dep", arrivals_api_key="arr")
    assert resolve_arrivals_key(c) == "arr"
    assert resolve_arrivals_key(Config(api_key="dep")) == "dep"          # falls back to the departures key
    monkeypatch.setenv("RDM_ARRIVALS_API_KEY", " env-arr ")
    assert resolve_arrivals_key(c) == "env-arr"                          # environment wins


def test_arrivals_defaults_and_round_trip(tmp_path):
    c = Config()
    assert "{crs}" in c.arrivals_url and "arr" in c.arrivals_url
    p = tmp_path / "c.toml"
    save_config(Config(lat=1, lon=1, mock=True, arrivals_api_key="abc"), p)
    assert load_config(p).arrivals_api_key == "abc"
