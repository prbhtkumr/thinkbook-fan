from thinkbook_fan.cli import build_parser


def test_config_is_accepted_before_and_after_subcommands():
    parser = build_parser()
    assert parser.parse_args(["--config", "a.toml", "run"]).config == "a.toml"
    assert parser.parse_args(["run", "--config", "b.toml"]).config == "b.toml"
    assert parser.parse_args(["status", "--config", "c.toml"]).config == "c.toml"


def test_cleanup_command_restores_fan(monkeypatch):
    from thinkbook_fan import cli
    from thinkbook_fan.config import default_config

    calls = []

    class FakeHardware:
        def __init__(self, config):
            pass

        def fan_available(self):
            return True

        def set_watchdog(self, seconds):
            calls.append(("watchdog", seconds))

        def restore_auto(self):
            calls.append(("auto", None))

    monkeypatch.setattr(cli, "Hardware", FakeHardware)
    monkeypatch.setattr(cli, "load_config", lambda path: default_config())
    assert cli.main(["cleanup"]) == 0
    assert calls == [("auto", None), ("watchdog", 0)]


def test_cleanup_keeps_watchdog_when_restore_auto_fails(monkeypatch):
    from thinkbook_fan import cli
    from thinkbook_fan.config import default_config

    calls = []

    class PartialFailHardware:
        def __init__(self, config):
            pass

        def fan_available(self):
            return True

        def set_watchdog(self, seconds):
            calls.append(("watchdog", seconds))

        def restore_auto(self):
            calls.append(("auto", None))
            raise OSError("cannot restore auto")

    monkeypatch.setattr(cli, "Hardware", PartialFailHardware)
    monkeypatch.setattr(cli, "load_config", lambda path: default_config())
    assert cli.main(["cleanup"]) == 1
    assert calls == [("auto", None)]


def test_cleanup_warns_when_service_status_is_fresh(tmp_path, monkeypatch, capsys):
    import time
    from dataclasses import replace

    from thinkbook_fan import cli
    from thinkbook_fan.config import default_config
    from thinkbook_fan.control import ControlFiles

    config = default_config()
    config = replace(config, paths=replace(config.paths, state_dir=str(tmp_path / "run")))
    control = ControlFiles(config)
    control.write_status({"level": 3, "mode": "ac", "updated": int(time.time())})

    class FakeHardware:
        def __init__(self, cfg):
            pass

        def fan_available(self):
            return True

        def set_watchdog(self, seconds):
            pass

        def restore_auto(self):
            pass

    monkeypatch.setattr(cli, "Hardware", FakeHardware)
    monkeypatch.setattr(cli, "load_config", lambda path: config)
    assert cli.main(["cleanup"]) == 0
    assert "service is running" in capsys.readouterr().err

    control.write_status({"mode": "ac", "updated": int(time.time()), "dry_run": True})
    assert cli.main(["cleanup"]) == 0
    assert "service is running" not in capsys.readouterr().err


def test_status_warns_and_exits_one_when_stale(tmp_path, monkeypatch, capsys):
    import time
    from dataclasses import replace

    from thinkbook_fan import cli
    from thinkbook_fan.config import default_config
    from thinkbook_fan.control import ControlFiles

    config = default_config()
    config = replace(config, paths=replace(config.paths, state_dir=str(tmp_path / "run")))
    control = ControlFiles(config)
    control.write_status({"level": 3, "mode": "ac", "updated": int(time.time()) - 30})
    monkeypatch.setattr(cli, "load_config", lambda path: config)
    assert cli.main(["status"]) == 1
    assert "older than 15 seconds" in capsys.readouterr().err


def test_status_scales_freshness_to_poll_seconds_and_handles_bad_timestamp(tmp_path, monkeypatch, capsys):
    import time
    from dataclasses import replace

    from thinkbook_fan import cli
    from thinkbook_fan.config import default_config
    from thinkbook_fan.control import ControlFiles

    config = default_config()
    config = replace(
        config,
        paths=replace(config.paths, state_dir=str(tmp_path / "run")),
        daemon=replace(config.daemon, poll_seconds=10.0),
    )
    control = ControlFiles(config)
    control.write_status({"level": 3, "mode": "ac", "updated": int(time.time()) - 20})
    monkeypatch.setattr(cli, "load_config", lambda path: config)
    assert cli.main(["status"]) == 0

    control.write_status({"level": 3, "mode": "ac", "updated": 10**309})
    assert cli.main(["status"]) == 1
    out = capsys.readouterr()
    assert "updated: unknown" in out.out
    assert "older than 30 seconds" in out.err

    assert cli.main(["status", "--json"]) == 1
    out = capsys.readouterr()
    assert "older than 30 seconds" in out.err


def test_status_honors_published_poll_when_cli_uses_default_config(tmp_path, monkeypatch):
    import time
    from dataclasses import replace

    from thinkbook_fan import cli
    from thinkbook_fan.config import default_config
    from thinkbook_fan.control import ControlFiles

    config = default_config()
    config = replace(config, paths=replace(config.paths, state_dir=str(tmp_path / "run")))
    control = ControlFiles(config)
    control.write_status({"level": 3, "mode": "ac", "poll": 10, "updated": int(time.time()) - 20})
    monkeypatch.setattr(cli, "load_config", lambda path: config)
    assert cli.main(["status"]) == 0


def test_doctor_reports_ok_and_problems_without_writing_state(tmp_path, monkeypatch, capsys):
    import json
    from dataclasses import replace

    from thinkbook_fan import cli
    from thinkbook_fan.config import default_config

    fan = tmp_path / "fan"
    fan.write_text("level 3\n")
    thermal = tmp_path / "thermal"
    zone = thermal / "thermal_zone0"
    zone.mkdir(parents=True)
    (zone / "type").write_text("x86_pkg_temp\n")
    (zone / "temp").write_text("50000\n")

    state_dir = tmp_path / "run"
    config = default_config()
    config = replace(
        config,
        paths=replace(
            config.paths,
            fan=str(fan),
            state_dir=str(state_dir),
            thermal_root=str(thermal),
            hwmon_root=str(tmp_path / "no_hwmon"),
            power_supply=str(tmp_path / "no_ps"),
            ac_online=str(tmp_path / "no_ac"),
        ),
    )
    monkeypatch.setattr(cli, "load_config", lambda path: config)
    assert cli.main(["doctor", "--json"]) == 0
    assert not state_dir.exists()
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["sensors"]["selected"] == 50.0

    # A successful simulation writes fresh state but never takes control.
    assert cli.main(["run", "--dry-run", "--once"]) == 0
    before = (state_dir / "state").read_bytes()
    assert cli.main(["doctor", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["service"] == {"running": False, "mode": None, "health": None}
    assert (state_dir / "state").read_bytes() == before
    assert cli.main(["status", "--json"]) == 0
    snapshot = json.loads(capsys.readouterr().out)
    assert snapshot.pop("dry_run") is True
    (state_dir / "state").write_text(json.dumps(snapshot))
    assert cli.main(["doctor", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["service"]["running"] is True

    # Missing fan fails doctor with exit 1.
    fan.unlink()
    assert cli.main(["doctor"]) == 1
    assert "fan interface not present" in capsys.readouterr().out


def test_status_displays_degraded_health(tmp_path, monkeypatch, capsys):
    import time
    from dataclasses import replace

    from thinkbook_fan import cli
    from thinkbook_fan.config import default_config
    from thinkbook_fan.control import ControlFiles

    config = default_config()
    config = replace(config, paths=replace(config.paths, state_dir=str(tmp_path / "run")))
    control = ControlFiles(config)
    control.write_status(
        {
            "level": None,
            "mode": "ac",
            "write_ok": False,
            "sensor_ok": True,
            "watchdog_ok": True,
            "updated": int(time.time()),
        }
    )
    monkeypatch.setattr(cli, "load_config", lambda path: config)
    assert cli.main(["status"]) == 0
    assert "health:  fan write failed" in capsys.readouterr().out


def test_cleanup_command_reports_failure(monkeypatch):
    from thinkbook_fan import cli
    from thinkbook_fan.config import default_config

    class FailHardware:
        def __init__(self, config):
            pass

        def fan_available(self):
            return True

        def set_watchdog(self, seconds):
            raise OSError("no fan interface")

        def restore_auto(self):
            raise OSError("no fan interface")

    monkeypatch.setattr(cli, "Hardware", FailHardware)
    monkeypatch.setattr(cli, "load_config", lambda path: default_config())
    assert cli.main(["cleanup"]) == 1


def test_cleanup_command_rejects_a_missing_fan(monkeypatch):
    from thinkbook_fan import cli
    from thinkbook_fan.config import default_config

    calls = []

    class MissingHardware:
        def __init__(self, config):
            pass

        def fan_available(self):
            return False

        def set_watchdog(self, seconds):
            calls.append("watchdog")

        def restore_auto(self):
            calls.append("auto")

    monkeypatch.setattr(cli, "Hardware", MissingHardware)
    monkeypatch.setattr(cli, "load_config", lambda path: default_config())
    assert cli.main(["cleanup"]) == 1
    assert calls == []
