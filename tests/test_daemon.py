from dataclasses import replace

from thinkbook_fan.config import default_config
from thinkbook_fan.control import ControlFiles
from thinkbook_fan.daemon import FanDaemon


class FakeHardware:
    def __init__(self, temp=50.0, ac=True):
        self.temp = temp
        self.ac = ac
        self.levels = []
        self.auto = False
        self.watchdog = None

    def fan_available(self):
        return True

    def write_level(self, level):
        self.levels.append(level)

    def set_watchdog(self, seconds):
        self.watchdog = seconds

    def restore_auto(self):
        self.auto = True

    def read_temperatures(self):
        return {"cores": [self.temp], "package": self.temp, "tcpu": self.temp}

    def select_temp(self, mode, temps):
        return self.temp

    def on_ac(self):
        return self.ac

    def power_state(self, ac):
        return "ac" if ac else "default"


def make_daemon(tmp_path, temp=50.0, min_level=None, pin=None, once=False, dry_run=False, watchdog=60):
    config = default_config()
    paths = replace(config.paths, state_dir=str(tmp_path / "run"))
    daemon_config = replace(config.daemon, watchdog_seconds=watchdog)
    config = replace(config, paths=paths, daemon=daemon_config)
    control = ControlFiles(config)
    control.ensure()
    if min_level is not None:
        control.set_min(min_level)
    if pin is not None:
        control.set_pin(pin)
    hardware = FakeHardware(temp=temp)
    daemon = FanDaemon(config, control, hardware, once=once, dry_run=dry_run)
    return daemon, control, hardware


def test_default_floor_keeps_level_three(tmp_path):
    daemon, control, hardware = make_daemon(tmp_path)
    status = daemon.iteration()
    assert hardware.levels == [3]
    assert status["level"] == 3
    assert status["mode"] == "ac"
    assert control.read_status()["level"] == 3


def test_zero_floor_allows_level_zero(tmp_path):
    daemon, _, hardware = make_daemon(tmp_path, min_level=0)
    status = daemon.iteration()
    assert hardware.levels == [0]
    assert status["level"] == 0


def test_raised_floor_applies_on_the_next_poll(tmp_path):
    daemon, control, hardware = make_daemon(tmp_path, min_level=0)
    daemon.iteration()
    control.set_min(5)
    status = daemon.iteration()
    assert hardware.levels == [0, 5]
    assert status["commanded"] == status["level"] == status["min"] == 5


def test_pin_takes_priority(tmp_path):
    daemon, _, hardware = make_daemon(tmp_path, min_level=0, pin=5)
    status = daemon.iteration()
    assert hardware.levels == [5]
    assert status["pin"] == 5
    assert status["mode"] == "pin"


def test_pin_jumps_to_level(tmp_path):
    daemon, control, hardware = make_daemon(tmp_path, min_level=0)
    daemon.iteration()
    control.set_pin(5)
    daemon.iteration()
    assert hardware.levels == [0, 5]


def test_emergency_jumps_to_max(tmp_path):
    daemon, _, hardware = make_daemon(tmp_path, temp=95.0)
    status = daemon.iteration()
    assert hardware.levels == [7]
    assert status["level"] == 7


def test_run_once_writes_status(tmp_path):
    daemon, control, hardware = make_daemon(tmp_path, once=True)
    assert daemon.run() == 0
    assert hardware.levels == [3]
    assert hardware.watchdog == 60
    assert hardware.auto is False
    status = control.read_status()
    assert status["level"] == 3
    assert status["commanded"] == 3
    assert status["watchdog"] == 60
    assert status["min"] == 3


def test_dry_run_does_not_touch_fan(tmp_path):
    daemon, control, hardware = make_daemon(tmp_path, once=True, dry_run=True)
    assert daemon.run() == 0
    assert hardware.levels == []
    assert hardware.watchdog is None
    status = control.read_status()
    assert status["level"] == 3
    assert status["dry_run"] is True


def test_watchdog_can_be_disabled(tmp_path):
    daemon, _, hardware = make_daemon(tmp_path, once=True, watchdog=0)
    assert daemon.run() == 0
    assert hardware.watchdog is None


def test_shutdown_disables_watchdog_and_restores_auto(tmp_path):
    daemon, control, hardware = make_daemon(tmp_path)
    hardware.watchdog = 60
    daemon._shutdown()
    assert hardware.watchdog == 0
    assert hardware.auto is True
    assert control.read_status()["mode"] == "off"


def test_curve_levels_are_clamped_to_max(tmp_path):
    config = default_config()
    paths = replace(config.paths, state_dir=str(tmp_path / "run"))
    levels = replace(config.levels, maximum=4)
    config = replace(config, paths=paths, levels=levels)
    control = ControlFiles(config)
    control.ensure()
    hardware = FakeHardware(temp=84.0)
    daemon = FanDaemon(config, control, hardware, once=True)
    status = daemon.iteration()
    assert hardware.levels == [4]
    assert status["level"] == 4


def test_emergency_overrides_pin(tmp_path):
    daemon, _, hardware = make_daemon(tmp_path, temp=92.0, min_level=0, pin=2)
    status = daemon.iteration()
    assert hardware.levels == [7]
    assert status["level"] == 7
    assert status["mode"] == "emergency"
    assert status["pin"] == 2


def test_shutdown_status_keeps_the_schema(tmp_path):
    daemon, control, _ = make_daemon(tmp_path)
    daemon.hardware.watchdog = 60
    daemon._shutdown()
    status = control.read_status()
    assert status["min"] == 3
    assert status["commanded"] is None
    assert status["watchdog"] == 0


def test_refresh_rearms_watchdog(tmp_path):
    daemon, control, hardware = make_daemon(tmp_path)
    daemon.iteration()
    hardware.watchdog = 0
    daemon.last_write = 0.0
    daemon.iteration()
    assert hardware.watchdog == 60


def test_write_failure_is_logged_once(tmp_path, caplog):
    daemon, control, hardware = make_daemon(tmp_path)

    def fail(level):
        raise OSError("Operation not permitted")

    hardware.write_level = fail
    with caplog.at_level("ERROR", logger="thinkbook_fan.daemon"):
        for _ in range(3):
            daemon.iteration()
    assert sum("fan write failed" in r.message for r in caplog.records) == 1


def test_missing_temperature_warns_once(tmp_path, caplog):
    daemon, control, hardware = make_daemon(tmp_path)
    hardware.select_temp = lambda mode, temps: None
    with caplog.at_level("WARNING", logger="thinkbook_fan.daemon"):
        for _ in range(3):
            assert daemon.iteration() is None
    assert sum("no temperature reading" in r.message for r in caplog.records) == 1


def test_missing_temperature_restores_auto_after_manual_write(tmp_path):
    daemon, _, hardware = make_daemon(tmp_path, min_level=0, watchdog=0)
    daemon.iteration()
    assert daemon.current == 0
    hardware.select_temp = lambda mode, temps: None
    assert daemon.iteration() is None
    assert hardware.auto is True
    assert daemon.current is None


def test_failed_refresh_write_does_not_rearm_watchdog(tmp_path):
    daemon, _, hardware = make_daemon(tmp_path)
    daemon.iteration()
    hardware.watchdog = None
    daemon.last_write = 0.0
    daemon.last_watchdog = 0.0

    def fail(level):
        raise OSError("Operation not permitted")

    hardware.write_level = fail
    daemon.iteration()
    assert hardware.watchdog is None


def test_stepping_level_rearms_watchdog_when_due(tmp_path):
    daemon, control, hardware = make_daemon(tmp_path, min_level=0)
    daemon.iteration()
    hardware.watchdog = 0
    daemon.last_watchdog = 0.0
    control.set_pin(5)
    daemon.iteration()
    assert hardware.levels[-1] == 5
    assert hardware.watchdog == 60


def test_shutdown_keeps_watchdog_when_restore_auto_fails(tmp_path):
    daemon, _, hardware = make_daemon(tmp_path)
    hardware.watchdog = 60

    def fail_auto():
        raise OSError("cannot restore auto")

    hardware.restore_auto = fail_auto
    daemon._shutdown()
    assert hardware.watchdog == 60


def test_watchdog_rearms_on_steady_target_after_recent_step(tmp_path):
    daemon, _, hardware = make_daemon(tmp_path, min_level=0)
    daemon.iteration()
    hardware.watchdog = 0
    # Simulate a recent level write, but overdue watchdog refresh.
    daemon.last_watchdog = 0.0
    daemon.iteration()
    assert hardware.watchdog == 60


def test_sensor_loss_after_ac_transition_still_restores_auto(tmp_path):
    daemon, _, hardware = make_daemon(tmp_path, min_level=0, watchdog=0)
    daemon.iteration()
    assert daemon.manual_active is True

    # AC changes and the transition write fails, clearing daemon.current.
    hardware.ac = False

    def fail_once(level):
        raise OSError("transient")

    hardware.write_level = fail_once
    daemon.iteration()
    assert daemon.current is None
    assert daemon.manual_active is True

    # Sensors disappear: must still restore auto because manual write is active.
    hardware.select_temp = lambda mode, temps: None
    assert daemon.iteration() is None
    assert hardware.auto is True
    assert daemon.manual_active is False


def test_emergency_above_safety_still_reports_present_pin(tmp_path):
    daemon, _, hardware = make_daemon(tmp_path, temp=96.0, min_level=0, pin=2)
    status = daemon.iteration()
    assert status["mode"] == "emergency"
    assert status["level"] == 7
    assert status["pin"] == 2


def test_persistent_watchdog_failure_does_not_hammer_level_writes(tmp_path):
    daemon, _, hardware = make_daemon(tmp_path, min_level=0)

    def fail_wd(seconds):
        raise OSError("unsupported")

    hardware.set_watchdog = fail_wd
    daemon.iteration()
    daemon.iteration()
    daemon.iteration()
    assert len(hardware.levels) == 1


def test_early_boot_arms_watchdog_when_prepare_failed(tmp_path, monkeypatch):
    from thinkbook_fan import daemon as daemon_mod

    monkeypatch.setattr(daemon_mod, "_clock", lambda: 5.0)
    daemon, _, hardware = make_daemon(tmp_path, min_level=0)
    assert daemon.last_watchdog is None
    daemon.iteration()
    assert hardware.watchdog == 60


def test_resume_jump_flushes_history_and_refreshes_fan(tmp_path, monkeypatch):
    from thinkbook_fan import daemon as daemon_mod

    now = [100.0]
    monkeypatch.setattr(daemon_mod, "_clock", lambda: now[0])
    daemon, _, hardware = make_daemon(tmp_path, temp=50.0, min_level=0)
    daemon.iteration()
    assert len(hardware.levels) == 1
    assert daemon.temp_history == [50.0]

    # Simulate 600s suspend/resume jump.
    now[0] = 700.0
    hardware.temp = 40.0
    daemon.iteration()
    assert daemon.temp_history == [40.0]
    assert len(hardware.levels) == 2


def test_resume_gap_capped_by_watchdog_flushes_history_for_emergency(tmp_path, monkeypatch):
    from thinkbook_fan import daemon as daemon_mod

    now = [100.0]
    monkeypatch.setattr(daemon_mod, "_clock", lambda: now[0])
    config = default_config()
    config = replace(
        config,
        paths=replace(config.paths, state_dir=str(tmp_path / "run")),
        daemon=replace(config.daemon, poll_seconds=28.0, refresh_seconds=30.0, watchdog_seconds=60),
    )
    control = ControlFiles(config)
    control.ensure()
    control.set_min(0)
    hardware = FakeHardware(temp=40.0)
    daemon = FanDaemon(config, control, hardware)
    daemon.iteration()
    now[0] = 128.0
    daemon.iteration()
    assert daemon.temp_history == [40.0, 40.0]

    # 75s gap exceeds 60s watchdog; old samples must be flushed immediately.
    now[0] = 203.0
    hardware.temp = 98.0
    status = daemon.iteration()
    assert daemon.temp_history == [98.0]
    assert status["mode"] == "emergency"
    assert status["level"] == 7


def test_sensor_loss_writes_fresh_degraded_status(tmp_path):
    daemon, control, hardware = make_daemon(tmp_path, min_level=0, watchdog=0)
    daemon.iteration()
    hardware.select_temp = lambda mode, temps: None
    assert daemon.iteration() is None
    status = control.read_status()
    assert status["sensor_ok"] is False
    assert status["mode"] == "firmware"
    assert status["level"] is None
    assert status["max"] == 7


def test_status_reports_write_failure_and_curve_metadata(tmp_path):
    daemon, control, hardware = make_daemon(tmp_path, min_level=0)

    def fail(level):
        raise OSError("EPERM")

    hardware.write_level = fail
    status = daemon.iteration()
    assert status["write_ok"] is False
    assert status["sensor_ok"] is True
    assert status["max"] == 7
    assert status["curves"]["ac"] == "auto"
    assert "aggressive" in status["available_curves"]


def test_reload_config_updates_valid_and_rejects_invalid(tmp_path):
    from thinkbook_fan.config import load_config

    cfg_path = tmp_path / "config.toml"
    state_dir = tmp_path / "run"
    paths = f'[paths]\nstate_dir = "{state_dir}"\n'
    cfg_path.write_text(paths + "[levels]\nmin = 0\nmax = 6\ndefault_min = 2\n")
    config = load_config(cfg_path)
    control = ControlFiles(config)
    hardware = FakeHardware(temp=50.0)
    daemon = FanDaemon(config, control, hardware)
    assert daemon.config.levels.maximum == 6

    cfg_path.write_text(paths + "[levels]\nmin = 0\nmax = 5\ndefault_min = 2\n")
    assert daemon.reload_config() is True
    assert daemon.control.dir == state_dir
    assert daemon.config.levels.maximum == 5

    # Invalid TOML and invalid UTF-8 must be rejected without dropping active config.
    cfg_path.write_text(paths + "[levels]\nmin = 6\nmax = 3\n")
    assert daemon.reload_config() is False
    assert daemon.config.levels.maximum == 5

    cfg_path.write_bytes(b"\xff\xfe")
    assert daemon.reload_config() is False
    assert daemon.config.levels.maximum == 5

    # Changing paths.fan requires a restart and must be rejected on live reload.
    cfg_path.write_text(paths + 'fan = "/tmp/other-fan"\n')
    assert daemon.reload_config() is False
    assert daemon.config.paths.fan == config.paths.fan

    # Lowering levels.max below current immediately clamps on the next iteration.
    cfg_path.write_text(paths + "[levels]\nmin = 0\nmax = 4\ndefault_min = 0\n")
    hardware.temp = 88.0
    daemon.current = 7
    assert daemon.reload_config() is True
    assert daemon.control.dir == state_dir
    status = daemon.iteration()
    assert control.read_status() == status
    assert status["max"] == 4
    assert status["level"] == 4
    assert status["commanded"] == 4

    cfg_path.write_text(paths + "[levels]\nmin = 6\nmax = 7\ndefault_min = 6\n")
    daemon.reload_requested.set()
    status = daemon.iteration()
    assert status["min"] == status["level"] == 6
    assert control.read_status() == status


def test_sensor_loss_restore_failure_reports_write_ok_false(tmp_path):
    daemon, control, hardware = make_daemon(tmp_path, min_level=0, watchdog=0)
    daemon.iteration()

    def fail_auto():
        raise OSError("EIO")

    hardware.restore_auto = fail_auto
    hardware.select_temp = lambda mode, temps: None
    assert daemon.iteration() is None
    status = control.read_status()
    assert status["mode"] == "error"
    assert status["sensor_ok"] is False
    assert status["write_ok"] is False


def test_shutdown_status_reflects_failed_restore_and_includes_poll(tmp_path):
    daemon, control, hardware = make_daemon(tmp_path)
    hardware.watchdog = 60

    def fail_auto():
        raise OSError("cannot restore auto")

    hardware.restore_auto = fail_auto
    daemon._shutdown()
    status = control.read_status()
    assert status["mode"] == "error"
    assert status["watchdog"] == 60
    assert status["poll"] == 2.0
