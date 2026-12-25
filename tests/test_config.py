import textwrap

import pytest

from thinkbook_fan.config import ConfigError, config_from_dict, default_config, load_config


def test_defaults_allow_zero_and_keep_default_floor():
    config = default_config()
    assert config.levels.minimum == 0
    assert config.levels.default_min == 3
    assert config.curves["auto"][-1] == (0, 0)
    assert config.power["power-save"] == "power-save"
    assert config.daemon.watchdog_seconds == 60


def test_load_custom_config(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        textwrap.dedent(
            """
            [levels]
            min = 0
            max = 7
            default_min = 0

            [temperature]
            input = "package"

            [curves.eco]
            points = [[70, 4], [0, 0]]

            [power]
            ac = "eco"
            """
        )
    )
    config = load_config(path)
    assert config.temperature_input == "package"
    assert config.curves["eco"] == ((70.0, 4), (0.0, 0))
    assert config.power["ac"] == "eco"


@pytest.mark.parametrize(
    "body, message",
    [
        ("[levels]\nmin = 5\nmax = 3\n", "levels"),
        ("[levels]\nmin = 0\nmax = 7\ndefault_min = 8\n", "default_min"),
        ("[temperature]\ninput = \"nope\"\n", "temperature.input"),
        ("[curves.x]\npoints = [[80, 8]]\n", "level"),
        ("[curves.x]\npoints = [[80, 4], [80, 5]]\n", "duplicate"),
        ("[power]\nac = \"missing\"\n", "defined curve"),
        ("[unknown]\nvalue = 1\n", "unknown"),
    ],
)
def test_invalid_configuration(body, message):
    with pytest.raises(ConfigError, match=message):
        config_from_dict(__import__("tomllib").loads(body))


def test_unknown_section_key():
    with pytest.raises(ConfigError, match="unknown key"):
        config_from_dict({"levels": {"minimum": 0}})


def test_empty_state_group_is_allowed():
    config = config_from_dict({"paths": {"state_group": ""}})
    assert config.paths.state_group == ""


def test_empty_path_is_still_rejected():
    with pytest.raises(ConfigError, match="non-empty"):
        config_from_dict({"paths": {"fan": ""}})


@pytest.mark.parametrize(
    "body",
    [
        "[daemon]\npoll_seconds = nan\n",
        "[daemon]\npoll_seconds = inf\n",
        f"[daemon]\npoll_seconds = {'9' * 310}\n",
        "[daemon]\npoll_seconds = 99999\n",
        "[daemon]\npoll_seconds = 40\nrefresh_seconds = 30\n",
        "[daemon]\npoll_seconds = 29.9\nrefresh_seconds = 30\nwatchdog_seconds = 60\n",
        "[daemon]\nrefresh_seconds = 99999\n",
        "[daemon]\ntemp_window = 5000\n",
        "[daemon]\nhysteresis_c = 100\n",
        "[daemon]\nemergency_c = 500\n",
        "[curves.x]\npoints = [[nan, 3]]\n",
        "[curves.x]\npoints = [[500, 3]]\n",
    ],
)
def test_invalid_numeric_ranges(body):
    with pytest.raises(ConfigError):
        config_from_dict(__import__("tomllib").loads(body))


def test_root_ignores_cwd_config(tmp_path, monkeypatch):
    import os

    from thinkbook_fan import config as config_module

    cwd_config = tmp_path / "config.toml"
    cwd_config.write_text("[levels]\ndefault_min = 0\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config_module, "SYSTEM_CONFIG", tmp_path / "missing.toml")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert load_config().levels.default_min == 3

    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    assert load_config().levels.default_min == 0
