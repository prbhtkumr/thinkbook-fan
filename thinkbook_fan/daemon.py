"""The fan curve loop."""

from __future__ import annotations

import logging
import signal
import threading
import time
from typing import Any

from .config import Config, ConfigError, load_config
from .control import ControlFiles
from .curves import compute_target, desired_level, median_window
from .hardware import Hardware

LOGGER = logging.getLogger("thinkbook_fan.daemon")


def _clock() -> float:
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.monotonic()


class FanDaemon:
    def __init__(
        self,
        config: Config,
        control: ControlFiles | None = None,
        hardware: Hardware | None = None,
        *,
        dry_run: bool = False,
        once: bool = False,
        logger: logging.Logger | None = None,
    ):
        self.config = config
        self.control = control or ControlFiles(config)
        self.hardware = hardware or Hardware(config)
        self.dry_run = dry_run
        self.once = once
        self.logger = logger or LOGGER
        self.stopping = threading.Event()
        self.reload_requested = threading.Event()

        self.current: int | None = None
        self.manual_active = False
        self.last_ac: bool | None = None
        self.last_write: float | None = None
        self.last_watchdog: float | None = None
        self.last_poll: float | None = None
        self.last_temp: float | None = None
        self.temp_history: list[float] = []
        self.last_input: str | None = None
        self.no_temp_warned = False
        self.write_failing = False
        self.watchdog_failing = False
        self.restore_failing = False

    # ------------------------------------------------------------------ loop
    def run(self) -> int:
        self.control.ensure()
        if not self.dry_run and not self.hardware.fan_available():
            self.logger.error("fan interface not present: %s", self.config.paths.fan)
            return 1
        if not self._prepare_fan():
            return 1

        if not self.once:
            self._install_signals()
        try:
            while not self.stopping.is_set():
                self.iteration()
                if self.once:
                    break
                self.stopping.wait(self.config.daemon.poll_seconds)
        finally:
            if not self.once:
                self._shutdown()
        return 0

    def reload_config(self) -> bool:
        """Reload configuration from disk on SIGHUP without dropping fan control."""
        if not self.config.source:
            self.logger.info("ignoring reload: running with built-in defaults")
            return False
        try:
            new_config = load_config(self.config.source)
        except (ConfigError, OSError) as exc:
            self.logger.error("configuration reload rejected: %s", exc)
            return False
        if new_config.paths.fan != self.config.paths.fan:
            self.logger.error(
                "configuration reload rejected: changing paths.fan requires a service restart"
            )
            return False
        old_watchdog = self.config.daemon.watchdog_seconds
        self.config = new_config
        if type(self.control) is ControlFiles:
            self.control = ControlFiles(new_config)
        else:
            self.control.config = new_config
        if type(self.hardware) is Hardware:
            self.hardware = Hardware(new_config)
        else:
            self.hardware.config = new_config
        try:
            self.control.ensure()
        except OSError as exc:
            self.logger.warning("cannot update state directory on reload: %s", exc)
        if new_config.daemon.watchdog_seconds != old_watchdog:
            self.last_watchdog = None
            if not self.dry_run and new_config.daemon.watchdog_seconds == 0:
                try:
                    self.hardware.set_watchdog(0)
                    self.watchdog_failing = False
                except OSError as exc:
                    self.logger.warning("cannot disable EC watchdog on reload: %s", exc)
        self.logger.info("reloaded configuration from %s", new_config.source)
        return True

    def iteration(self) -> dict[str, Any] | None:
        if self.reload_requested.is_set():
            self.reload_requested.clear()
            self.reload_config()

        control = self.control
        daemon_config = self.config.daemon

        now = _clock()
        resume_gap = max(daemon_config.refresh_seconds, daemon_config.poll_seconds * 2)
        if daemon_config.watchdog_seconds > 0:
            resume_gap = min(resume_gap, float(daemon_config.watchdog_seconds))
        if self.last_poll is not None and now - self.last_poll >= resume_gap:
            self.temp_history = []
            self.last_write = None
            self.last_watchdog = None
        self.last_poll = now

        input_mode = control.read_input()
        if input_mode != self.last_input:
            self.temp_history = []
            self.last_input = input_mode

        temp = self.hardware.select_temp(input_mode, self.hardware.read_temperatures())
        if temp is None:
            self.temp_history = []
            if not self.no_temp_warned:
                self.logger.warning(
                    "no temperature reading; the fan is left to firmware control. "
                    "Check the coretemp driver and the [paths] sensor settings"
                )
                self.no_temp_warned = True
            if self.manual_active:
                if self.dry_run:
                    self.current = None
                    self.manual_active = False
                    self.restore_failing = False
                else:
                    try:
                        self.hardware.restore_auto()
                        self.logger.info("restored fan level auto (no temperature reading)")
                        self.current = None
                        self.manual_active = False
                        self.restore_failing = False
                    except OSError as exc:
                        if not self.restore_failing:
                            self.logger.error("failed to restore fan auto: %s", exc)
                            self.restore_failing = True
                        else:
                            self.logger.debug("failed to restore fan auto: %s", exc)
            sensor_status = {
                "level": None if not self.manual_active else self.current,
                "mode": "firmware" if not self.manual_active else "error",
                "curve": None,
                "state": None,
                "min": control.read_min(),
                "max": self.config.levels.maximum,
                "curves": control.read_curves(),
                "available_curves": sorted(self.config.curves.keys()),
                "input": input_mode,
                "temp": None,
                "control": None,
                "ac": bool(self.hardware.on_ac()),
                "pin": control.read_pin(),
                "commanded": None,
                "watchdog": daemon_config.watchdog_seconds,
                "poll": daemon_config.poll_seconds,
                "write_ok": not self.write_failing and not self.restore_failing,
                "watchdog_ok": daemon_config.watchdog_seconds <= 0 or not self.watchdog_failing,
                "sensor_ok": False,
                "updated": int(time.time()),
            }
            if self.dry_run:
                sensor_status["dry_run"] = True
            try:
                control.write_status(sensor_status)
            except OSError as exc:
                self.logger.error("cannot write status: %s", exc)
            return None
        if self.no_temp_warned:
            self.logger.info("temperature reading restored")
            self.no_temp_warned = False

        self.last_temp = temp
        self.temp_history.append(temp)
        if len(self.temp_history) > daemon_config.temp_window:
            self.temp_history.pop(0)
        control_temp = median_window(self.temp_history, daemon_config.temp_window)

        ac = self.hardware.on_ac()
        state_name = self.hardware.power_state(ac)
        selected_curves = control.read_curves()
        curve_name = selected_curves.get(state_name, self.config.power[state_name])
        if curve_name not in self.config.curves:
            curve_name = self.config.power[state_name]
        curve = self.config.curves[curve_name]

        min_level = control.read_min()
        pin = control.read_pin()
        pin_active = pin is not None and control_temp < daemon_config.safety_c
        emergency = control_temp >= daemon_config.emergency_c
        max_level = self.config.levels.maximum

        if emergency:
            want = max_level
        elif pin_active:
            want = max(min_level, pin)
        else:
            want = max(min_level, desired_level(control_temp, curve))
        want = max(min_level, min(max_level, want))

        if ac != self.last_ac:
            self.current = None
            self.last_ac = ac

        target = compute_target(
            current=self.current,
            want=want,
            curve=curve,
            control_temp=control_temp,
            min_level=min_level,
            max_level=max_level,
            pin_active=pin_active,
            emergency=emergency,
            hysteresis_c=daemon_config.hysteresis_c,
        )

        now = _clock()
        need_level_refresh = self.current is not None and (
            self.last_write is None
            or now - self.last_write >= daemon_config.refresh_seconds
        )
        need_watchdog_rearm = daemon_config.watchdog_seconds > 0 and (
            self.last_watchdog is None
            or now - self.last_watchdog >= daemon_config.refresh_seconds
        )

        if target != self.current:
            self._apply_level(
                target,
                pin_active,
                emergency=emergency,
                rearm_watchdog=need_watchdog_rearm,
            )
        elif need_level_refresh or (self.current is not None and need_watchdog_rearm):
            self._apply_level(
                self.current,
                pin_active,
                emergency=emergency,
                refresh=True,
                rearm_watchdog=True,
            )

        if emergency:
            mode = "emergency"
        elif pin_active:
            mode = "pin"
        else:
            mode = state_name
        effective_pin = max(min_level, pin) if pin is not None else None
        status = {
            "level": self.current,
            "mode": mode,
            "curve": curve_name,
            "state": state_name,
            "min": min_level,
            "max": max_level,
            "curves": dict(selected_curves),
            "available_curves": sorted(self.config.curves.keys()),
            "input": input_mode,
            "temp": round(temp),
            "control": round(control_temp),
            "ac": bool(ac),
            "pin": effective_pin,
            "commanded": target,
            "watchdog": daemon_config.watchdog_seconds,
            "poll": daemon_config.poll_seconds,
            "write_ok": not self.write_failing,
            "watchdog_ok": daemon_config.watchdog_seconds <= 0 or not self.watchdog_failing,
            "sensor_ok": True,
            "updated": int(time.time()),
        }
        if self.dry_run:
            status["dry_run"] = True
        try:
            control.write_status(status)
        except OSError as exc:
            self.logger.error("cannot write status: %s", exc)
        return status

    def _apply_level(
        self,
        level: int,
        pin_active: bool,
        emergency: bool = False,
        refresh: bool = False,
        rearm_watchdog: bool = False,
    ) -> None:
        tag = " (emergency)" if emergency else (" (pin)" if pin_active else "")
        if self.dry_run:
            self.logger.info(
                "would set fan level %s%s%s",
                level,
                tag,
                " (refresh)" if refresh else "",
            )
            now = _clock()
            self.current = level
            self.manual_active = True
            self.last_write = now
            if rearm_watchdog:
                self.last_watchdog = now
            return
        try:
            self.hardware.write_level(level)
        except OSError as exc:
            if not self.write_failing:
                self.logger.error(
                    "fan write failed: %s. Check that thinkpad_acpi is loaded with "
                    "fan_control=1 (cat /sys/module/thinkpad_acpi/parameters/fan_control)",
                    exc,
                )
                self.write_failing = True
            else:
                self.logger.debug("fan write failed: %s", exc)
            return
        if self.write_failing:
            self.logger.info("fan writes restored")
            self.write_failing = False
        now = _clock()
        self.current = level
        self.manual_active = True
        self.last_write = now
        if rearm_watchdog:
            self._rearm_watchdog()
        if not refresh:
            self.logger.info("fan level -> %s%s", level, tag)

    def _rearm_watchdog(self) -> None:
        """Set the watchdog again so an external cleanup cannot leave it off."""
        seconds = self.config.daemon.watchdog_seconds
        if seconds <= 0:
            return
        self.last_watchdog = _clock()
        try:
            self.hardware.set_watchdog(seconds)
        except OSError as exc:
            if not self.watchdog_failing:
                self.logger.warning("cannot refresh EC watchdog: %s", exc)
                self.watchdog_failing = True
            else:
                self.logger.debug("cannot refresh EC watchdog: %s", exc)
            return
        if self.watchdog_failing:
            self.logger.info("EC watchdog refresh restored")
            self.watchdog_failing = False

    # ------------------------------------------------------------- lifecycle
    def _prepare_fan(self) -> bool:
        seconds = self.config.daemon.watchdog_seconds
        if seconds <= 0:
            self.logger.info("EC watchdog disabled")
            return True
        if self.dry_run:
            self.logger.info("would set EC watchdog to %s seconds", seconds)
            self.last_watchdog = _clock()
            return True
        try:
            self.hardware.set_watchdog(seconds)
            self.last_watchdog = _clock()
            self.logger.info("EC watchdog set to %s seconds", seconds)
        except OSError as exc:
            self.logger.warning("cannot set EC watchdog: %s", exc)
        return True

    def _install_signals(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            return

        def stop(_signum: int, _frame: Any) -> None:
            self.stopping.set()

        def reload_handler(_signum: int, _frame: Any) -> None:
            self.reload_requested.set()

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        if hasattr(signal, "SIGHUP"):
            signal.signal(signal.SIGHUP, reload_handler)

    def _shutdown(self) -> None:
        watchdog_seconds = self.config.daemon.watchdog_seconds
        restored = self.dry_run
        watchdog_disabled = self.dry_run or watchdog_seconds <= 0
        if not self.dry_run:
            try:
                self.hardware.restore_auto()
                self.logger.info("restored fan level auto")
                restored = True
                self.manual_active = False
            except OSError as exc:
                self.logger.error("failed to restore fan auto: %s", exc)
            if restored and watchdog_seconds > 0:
                try:
                    self.hardware.set_watchdog(0)
                    self.logger.info("EC watchdog disabled")
                    watchdog_disabled = True
                except OSError as exc:
                    self.logger.warning("failed to disable EC watchdog: %s", exc)

        status = {
            "level": None if restored else self.current,
            "mode": "off" if restored else "error",
            "curve": None,
            "state": None,
            "input": None,
            "temp": None if self.last_temp is None else round(self.last_temp),
            "control": None,
            "ac": bool(self.hardware.on_ac()),
            "pin": None,
            "min": self.control.read_min(),
            "max": self.config.levels.maximum,
            "commanded": None,
            "watchdog": 0 if watchdog_disabled else watchdog_seconds,
            "poll": self.config.daemon.poll_seconds,
            "write_ok": restored,
            "watchdog_ok": watchdog_disabled,
            "sensor_ok": self.last_temp is not None,
            "updated": int(time.time()),
        }
        try:
            self.control.write_status(status)
        except OSError as exc:
            self.logger.error("cannot write shutdown status: %s", exc)
