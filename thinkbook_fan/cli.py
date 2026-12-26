"""Command line interface."""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import sys
import time
from datetime import datetime
from typing import Sequence

from . import __version__
from .config import INPUT_MODES, POWER_STATES, Config, ConfigError, load_config
from .control import ControlFiles
from .daemon import FanDaemon
from .hardware import Hardware

LOGGER = logging.getLogger("thinkbook_fan")
STALE_SECONDS = 15


def stale_seconds(config: Config | None = None, status: dict | None = None) -> float:
    poll = config.daemon.poll_seconds if config is not None else 0.0
    if isinstance(status, dict):
        raw_poll = _parse_timestamp(status.get("poll"))
        if raw_poll is not None and 0 < raw_poll <= 3600:
            poll = max(poll, raw_poll)
    return max(STALE_SECONDS, poll * 3)


def _parse_timestamp(value: object) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        ts = float(value)
    except (OverflowError, ValueError):
        return None
    return ts if math.isfinite(ts) else None


def status_is_fresh(status: dict | None, max_age: float = STALE_SECONDS) -> bool:
    if not status:
        return False
    updated = _parse_timestamp(status.get("updated"))
    if updated is None:
        return False
    return abs(time.time() - updated) <= max_age


def _service_status(control: ControlFiles) -> dict | None:
    status = control.read_status()
    if status and status.get("dry_run"):
        return None
    return status


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="thinkbook-fan",
        description="Fan curve service for ThinkBook laptops using thinkpad_acpi.",
    )
    parser.add_argument("--config", metavar="PATH", help="configuration file")

    def add_config_option(subparser):
        subparser.add_argument(
            "--config",
            metavar="PATH",
            default=argparse.SUPPRESS,
            help="configuration file",
        )
    parser.add_argument("--version", action="version", version=__version__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser("run", help="run the fan curve daemon")
    add_config_option(run)
    run.add_argument(
        "--dry-run",
        action="store_true",
        help="read sensors and write status, but do not touch the fan",
    )
    run.add_argument(
        "--once",
        action="store_true",
        help="run one control cycle and exit",
    )

    status = subparsers.add_parser("status", help="show the last status")
    add_config_option(status)
    status.add_argument("--json", action="store_true", help="print raw JSON")

    pin = subparsers.add_parser("pin", help="pin a fan level")
    add_config_option(pin)
    pin.add_argument("level", type=int)

    unpin = subparsers.add_parser("unpin", help="release the pinned level")
    add_config_option(unpin)

    curve = subparsers.add_parser("curve", help="select a curve for a power state")
    add_config_option(curve)
    curve.add_argument("state", choices=POWER_STATES)
    curve.add_argument("curve")

    temperature = subparsers.add_parser("input", help="select the temperature input")
    add_config_option(temperature)
    temperature.add_argument("mode", choices=INPUT_MODES)

    minimum = subparsers.add_parser("min", help="set the minimum fan level")
    add_config_option(minimum)
    minimum.add_argument("level", type=int)

    config_parser = subparsers.add_parser("config", help="print the effective configuration")
    add_config_option(config_parser)

    cleanup = subparsers.add_parser(
        "cleanup",
        help="disable the fan watchdog and restore firmware fan control",
    )
    add_config_option(cleanup)

    doctor = subparsers.add_parser(
        "doctor",
        help="check hardware, sensors, permissions, and service health (read-only)",
    )
    add_config_option(doctor)
    doctor.add_argument("--json", action="store_true", help="print raw JSON")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
        control = ControlFiles(config)

        if args.command == "run":
            logging.basicConfig(
                level=logging.INFO,
                format="%(asctime)s %(levelname)s %(message)s",
            )
            if not args.dry_run and hasattr(os, "geteuid") and os.geteuid() != 0:
                LOGGER.warning("run as root to write the fan, or use --dry-run")
            daemon = FanDaemon(config, control, dry_run=args.dry_run, once=args.once)
            return daemon.run()

        if args.command == "cleanup":
            hardware = Hardware(config)
            if not hardware.fan_available():
                print(
                    f"error: fan interface not present: {config.paths.fan}",
                    file=sys.stderr,
                )
                return 1
            failed = False
            restored = False
            try:
                hardware.restore_auto()
                restored = True
            except OSError as exc:
                print(f"error: cannot restore fan auto: {exc}", file=sys.stderr)
                failed = True
            if restored and config.daemon.watchdog_seconds > 0:
                try:
                    hardware.set_watchdog(0)
                except OSError as exc:
                    print(f"error: cannot disable fan watchdog: {exc}", file=sys.stderr)
                    failed = True
            status = _service_status(control)
            if status_is_fresh(status, stale_seconds(config, status)) and status.get("mode") != "off":
                print(
                    "warning: the service is running and resumes fan control and the "
                    "watchdog at its next refresh; stop it with systemctl to keep "
                    "firmware control",
                    file=sys.stderr,
                )
            return 1 if failed else 0

        if args.command == "status":
            status = control.read_status()
            if status is None:
                print("no status file; is the service running?", file=sys.stderr)
                return 1
            if args.json:
                print(json.dumps(status, indent=2))
            else:
                print_status(status)
            max_age = stale_seconds(config, status)
            if not status_is_fresh(status, max_age):
                age_label = int(max_age) if float(max_age).is_integer() else f"{max_age:g}"
                print(
                    f"warning: status is older than {age_label} seconds; "
                    "is the service running?",
                    file=sys.stderr,
                )
                return 1
            return 0

        if args.command == "pin":
            level = control.set_pin(args.level)
            print(f"pinned level {level}")
            return 0

        if args.command == "unpin":
            control.clear_pin()
            print("pin cleared")
            return 0

        if args.command == "curve":
            control.set_curve(args.state, args.curve)
            print(f"{args.state} curve set to {args.curve}")
            return 0

        if args.command == "input":
            control.set_input(args.mode)
            print(f"temperature input set to {args.mode}")
            return 0

        if args.command == "min":
            level = control.set_min(args.level)
            print(f"minimum fan level set to {level}")
            return 0

        if args.command == "config":
            print(json.dumps(config.public_dict(), indent=2))
            return 0

        if args.command == "doctor":
            report = run_doctor(config, control)
            if args.json:
                print(json.dumps(report, indent=2))
            else:
                print_doctor(report)
            return 0 if report["ok"] else 1

        parser.error("unknown command")
        return 2
    except (ConfigError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def print_status(status: dict) -> None:
    updated = _parse_timestamp(status.get("updated"))
    when = "unknown"
    if updated is not None:
        try:
            when = datetime.fromtimestamp(updated).strftime("%Y-%m-%d %H:%M:%S")
        except (OverflowError, OSError, ValueError):
            when = "unknown"
    print(f"level:   {status.get('level')}")
    print(f"mode:    {status.get('mode')}")
    print(f"curve:   {status.get('curve')}")
    print(f"state:   {status.get('state')}")
    print(f"input:   {status.get('input')}")
    print(f"temp:    {status.get('temp')}")
    print(f"control: {status.get('control')}")
    print(f"ac:      {status.get('ac')}")
    print(f"pin:     {status.get('pin')}")
    print(f"min:     {status.get('min')}")
    if "max" in status:
        print(f"max:     {status.get('max')}")
    print(f"command: {status.get('commanded')}")
    print(f"watchdog:{status.get('watchdog')}")
    health = status_health_summary(status)
    if health is not None:
        print(f"health:  {health}")
    if status.get("dry_run"):
        print("dry run: yes")
    print(f"updated: {when}")


def status_health_summary(status: dict) -> str | None:
    issues = []
    if status.get("sensor_ok") is False:
        issues.append("sensor unavailable")
    if status.get("write_ok") is False:
        issues.append("fan write failed")
    if status.get("watchdog_ok") is False:
        issues.append("watchdog refresh failed")
    if issues:
        return ", ".join(issues)
    if any(key in status for key in ("sensor_ok", "write_ok", "watchdog_ok")):
        return "ok"
    return None


def run_doctor(config: Config, control: ControlFiles) -> dict:
    hardware = Hardware(config)
    fan_path = config.paths.fan
    fan_exists = hardware.fan_available()
    fan_control: str | None = None
    if fan_path == "/proc/acpi/ibm/fan":
        try:
            with open("/sys/module/thinkpad_acpi/parameters/fan_control") as handle:
                fan_control = handle.read().strip()
        except OSError:
            fan_control = None

    temps = hardware.read_temperatures()
    selected_temp = hardware.select_temp(config.temperature_input, temps)
    ac = hardware.on_ac()
    power_state = hardware.power_state(ac)
    battery = hardware.battery_capacity()
    profile = hardware.platform_profile() or None

    state_dir_exists = control.dir.is_dir()
    state_dir_writable = (
        os.access(control.dir, os.W_OK | os.X_OK)
        if state_dir_exists
        else False
    )

    status = _service_status(control)
    status_fresh = status_is_fresh(status, stale_seconds(config, status)) if status else False
    service_running = bool(status_fresh and status and status.get("mode") != "off")

    problems: list[str] = []
    if not fan_exists:
        problems.append(f"fan interface not present: {fan_path}")
    elif fan_path == "/proc/acpi/ibm/fan" and fan_control != "Y":
        problems.append(
            "thinkpad_acpi fan_control is not enabled (expected Y in "
            "/sys/module/thinkpad_acpi/parameters/fan_control)"
        )
    if selected_temp is None:
        problems.append("no temperature reading available")

    return {
        "ok": len(problems) == 0,
        "problems": problems,
        "config": config.source or "built-in defaults",
        "fan": {
            "path": fan_path,
            "present": fan_exists,
            "fan_control": fan_control,
        },
        "sensors": {
            "input": config.temperature_input,
            "selected": selected_temp,
            "cores": temps.get("cores", []),
            "package": temps.get("package"),
            "tcpu": temps.get("tcpu"),
        },
        "power": {
            "ac": ac,
            "state": power_state,
            "battery_percent": battery,
            "platform_profile": profile,
        },
        "state_dir": {
            "path": str(control.dir),
            "exists": state_dir_exists,
            "writable": state_dir_writable,
            "group": config.paths.state_group,
        },
        "service": {
            "running": service_running,
            "mode": status.get("mode") if status else None,
            "health": status_health_summary(status) if status else None,
        },
    }


def print_doctor(report: dict) -> None:
    print(f"config:    {report['config']}")
    fan = report["fan"]
    fc = f" (fan_control={fan['fan_control']})" if fan["fan_control"] is not None else ""
    print(f"fan:       {fan['path']} [{'present' if fan['present'] else 'missing'}]{fc}")
    sensors = report["sensors"]
    sel = f"{sensors['selected']:.1f} C" if sensors["selected"] is not None else "none"
    print(f"sensors:   {sensors['input']} -> {sel} (cores={len(sensors['cores'])}, pkg={sensors['package']}, tcpu={sensors['tcpu']})")
    power = report["power"]
    print(f"power:     state={power['state']} ac={power['ac']} battery={power['battery_percent']} profile={power['platform_profile']}")
    sdir = report["state_dir"]
    print(f"state dir: {sdir['path']} [{'exists' if sdir['exists'] else 'missing'}, {'writable' if sdir['writable'] else 'read-only'}]")
    svc = report["service"]
    print(f"service:   {'running' if svc['running'] else 'not running'} (mode={svc['mode']}, health={svc['health']})")
    if report["problems"]:
        for item in report["problems"]:
            print(f"problem:   {item}")
    else:
        print("hardware:  ok")
        if svc["running"] and svc["health"] not in (None, "ok"):
            print(f"warning:   service health degraded ({svc['health']})")
