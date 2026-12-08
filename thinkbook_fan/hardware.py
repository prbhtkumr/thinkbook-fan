"""Hardware access for the fan, temperature sensors, and power state."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .config import Config


def read_int(path: str | os.PathLike[str]) -> int | None:
    try:
        with open(path) as handle:
            return int(handle.read().strip())
    except (OSError, ValueError):
        return None


def read_string(path: str | os.PathLike[str]) -> str:
    try:
        with open(path) as handle:
            return handle.read().strip()
    except OSError:
        return ""


PACKAGE_ZONE_TYPE = "x86_pkg_temp"
TCPU_ZONE_TYPE = "TCPU"


class Hardware:
    def __init__(self, config: Config):
        self.config = config
        self.paths = config.paths
        self._zone_cache: dict[str, str | None] = {}

    def find_zone(self, zone_type: str) -> str | None:
        """Return the temp path of the first thermal zone with this type."""
        cached = self._zone_cache.get(zone_type)
        if cached is not None and read_string(os.path.join(os.path.dirname(cached), "type")) == zone_type:
            return cached
        found = None
        try:
            entries = sorted(os.listdir(self.paths.thermal_root))
        except OSError:
            entries = []
        for entry in entries:
            if not entry.startswith("thermal_zone"):
                continue
            base = os.path.join(self.paths.thermal_root, entry)
            if read_string(os.path.join(base, "type")) == zone_type:
                found = os.path.join(base, "temp")
                break
        if found is not None:
            self._zone_cache[zone_type] = found
        else:
            self._zone_cache.pop(zone_type, None)
        return found

    def zone_path(self, configured: str, zone_type: str) -> str | None:
        return configured or self.find_zone(zone_type)

    # ------------------------------------------------------------------ fan
    def fan_available(self) -> bool:
        return Path(self.paths.fan).exists()

    def write_level(self, level: int) -> None:
        with open(self.paths.fan, "w") as handle:
            handle.write(f"level {level}\n")

    def set_watchdog(self, seconds: int) -> None:
        seconds = int(seconds)
        if seconds != 0 and not 1 <= seconds <= 120:
            raise ValueError("watchdog must be 0 or between 1 and 120 seconds")
        with open(self.paths.fan, "w") as handle:
            handle.write(f"watchdog {seconds}\n")

    def restore_auto(self) -> None:
        with open(self.paths.fan, "w") as handle:
            handle.write("level auto\n")

    # ------------------------------------------------------------ temperature
    def read_temperatures(self) -> dict[str, Any]:
        cores: list[float] = []
        package: float | None = None
        tcpu: float | None = None

        try:
            hwmons = os.listdir(self.paths.hwmon_root)
        except OSError:
            hwmons = []
        for entry in hwmons:
            base = os.path.join(self.paths.hwmon_root, entry)
            if read_string(os.path.join(base, "name")) != "coretemp":
                continue
            try:
                files = os.listdir(base)
            except OSError:
                continue
            for name in files:
                if not name.startswith("temp") or not name.endswith("_input"):
                    continue
                millideg = read_int(os.path.join(base, name))
                if millideg is None:
                    continue
                value = millideg / 1000.0
                if name == "temp1_input":
                    package = value if package is None else max(package, value)
                else:
                    cores.append(value)

        package_path = self.zone_path(self.paths.package_zone, PACKAGE_ZONE_TYPE)
        package_zone = read_int(package_path) if package_path else None
        if package_zone is not None:
            value = package_zone / 1000.0
            package = value if package is None else max(package, value)

        tcpu_path = self.zone_path(self.paths.tcpu_zone, TCPU_ZONE_TYPE)
        tcpu_zone = read_int(tcpu_path) if tcpu_path else None
        if tcpu_zone is not None:
            tcpu = tcpu_zone / 1000.0

        return {"cores": cores, "package": package, "tcpu": tcpu}

    def select_temp(self, mode: str, temps: dict[str, Any]) -> float | None:
        cores = temps.get("cores") or []
        package = temps.get("package")
        tcpu = temps.get("tcpu")

        values = list(cores)
        if package is not None:
            values.append(package)
        if tcpu is not None:
            values.append(tcpu)
        max_all = max(values) if values else None

        if mode == "max-core" and cores:
            return max(cores)
        if mode == "avg-core" and cores:
            return sum(cores) / len(cores)
        if mode == "package" and package is not None:
            return package
        return max_all

    # ------------------------------------------------------------------ power
    def _is_system_battery(self, base: str) -> bool:
        if read_string(os.path.join(base, "type")) != "Battery":
            return False
        return read_string(os.path.join(base, "scope")) != "Device"

    def battery_capacity(self) -> int | None:
        try:
            supplies = sorted(os.listdir(self.paths.power_supply))
        except OSError:
            return None
        for entry in supplies:
            base = os.path.join(self.paths.power_supply, entry)
            if not self._is_system_battery(base):
                continue
            capacity = read_int(os.path.join(base, "capacity"))
            if capacity is not None:
                return capacity
        return None

    def platform_profile(self) -> str:
        return read_string(self.paths.platform_profile)

    def power_state(self, ac: bool) -> str:
        if ac:
            return "ac"
        capacity = self.battery_capacity()
        if self.platform_profile() == "low-power" or (
            capacity is not None and capacity <= self.config.daemon.low_battery_percent
        ):
            return "power-save"
        return "default"

    def on_ac(self) -> bool:
        configured = read_int(self.paths.ac_online)
        if configured is not None:
            return configured == 1
        try:
            supplies = sorted(os.listdir(self.paths.power_supply))
        except OSError:
            return False
        saw_mains = False
        for entry in supplies:
            base = os.path.join(self.paths.power_supply, entry)
            if read_string(os.path.join(base, "type")) != "Mains":
                continue
            online = read_int(os.path.join(base, "online"))
            if online is None:
                continue
            saw_mains = True
            if online == 1:
                return True
        if saw_mains:
            return False
        for entry in supplies:
            base = os.path.join(self.paths.power_supply, entry)
            if not self._is_system_battery(base):
                continue
            status = read_string(os.path.join(base, "status"))
            if status in ("Charging", "Full", "Not charging"):
                return True
        return False
