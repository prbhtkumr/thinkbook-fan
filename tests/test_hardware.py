from dataclasses import replace

from thinkbook_fan.config import default_config
from thinkbook_fan.hardware import Hardware


def make_hardware(tmp_path):
    fan = tmp_path / "fan"
    fan.write_text("old\n")
    config = default_config()
    config = replace(config, paths=replace(config.paths, fan=str(fan)))
    return Hardware(config), fan


def test_set_watchdog_and_level(tmp_path):
    hardware, fan = make_hardware(tmp_path)
    hardware.set_watchdog(60)
    assert fan.read_text() == "watchdog 60\n"
    hardware.set_watchdog(0)
    assert fan.read_text() == "watchdog 0\n"
    hardware.write_level(3)
    assert fan.read_text() == "level 3\n"

    try:
        hardware.set_watchdog(121)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError")


def test_thermal_zones_are_found_by_type(tmp_path):
    from dataclasses import replace

    from thinkbook_fan.config import default_config
    from thinkbook_fan.hardware import Hardware

    root = tmp_path / "thermal"
    for index, (kind, milli) in enumerate(
        [("iwlwifi_1", 99000), ("TCPU", 61000), ("x86_pkg_temp", 64000)]
    ):
        zone = root / f"thermal_zone{index}"
        zone.mkdir(parents=True)
        (zone / "type").write_text(kind + "\n")
        (zone / "temp").write_text(f"{milli}\n")
    config = default_config()
    paths = replace(
        config.paths,
        thermal_root=str(root),
        hwmon_root=str(tmp_path / "none"),
    )
    temps = Hardware(replace(config, paths=paths)).read_temperatures()
    assert temps["package"] == 64.0
    assert temps["tcpu"] == 61.0


def test_find_zone_recovers_when_zone_appears_later(tmp_path):
    root = tmp_path / "thermal"
    root.mkdir()
    config = default_config()
    paths = replace(
        config.paths,
        thermal_root=str(root),
        hwmon_root=str(tmp_path / "none"),
    )
    hw = Hardware(replace(config, paths=paths))
    assert hw.find_zone("TCPU") is None
    zone = root / "thermal_zone2"
    zone.mkdir()
    (zone / "type").write_text("TCPU\n")
    (zone / "temp").write_text("55000\n")
    assert hw.find_zone("TCPU") == str(zone / "temp")


def test_power_supply_ignores_device_batteries_and_checks_mains(tmp_path):
    ps = tmp_path / "power_supply"
    dev = ps / "hidpp_battery_0"
    dev.mkdir(parents=True)
    (dev / "type").write_text("Battery\n")
    (dev / "scope").write_text("Device\n")
    (dev / "capacity").write_text("5\n")
    (dev / "status").write_text("Full\n")

    bat = ps / "BAT0"
    bat.mkdir()
    (bat / "type").write_text("Battery\n")
    (bat / "scope").write_text("System\n")
    (bat / "capacity").write_text("80\n")
    (bat / "status").write_text("Discharging\n")

    ac = ps / "AC0"
    ac.mkdir()
    (ac / "type").write_text("Mains\n")
    (ac / "online").write_text("1\n")

    config = default_config()
    paths = replace(
        config.paths,
        power_supply=str(ps),
        ac_online=str(ps / "ACAD" / "online"),
    )
    hw = Hardware(replace(config, paths=paths))
    assert hw.battery_capacity() == 80
    assert hw.on_ac() is True

    (ac / "online").write_text("0\n")
    assert hw.on_ac() is False


def test_battery_capacity_skips_unreadable_first_battery(tmp_path):
    ps = tmp_path / "power_supply"
    bat0 = ps / "BAT0"
    bat0.mkdir(parents=True)
    (bat0 / "type").write_text("Battery\n")
    (bat0 / "scope").write_text("System\n")

    bat1 = ps / "BAT1"
    bat1.mkdir()
    (bat1 / "type").write_text("Battery\n")
    (bat1 / "scope").write_text("System\n")
    (bat1 / "capacity").write_text("15\n")

    config = default_config()
    paths = replace(config.paths, power_supply=str(ps))
    hw = Hardware(replace(config, paths=paths))
    assert hw.battery_capacity() == 15
