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
            status = control.read_status()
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
    print(f"command: {status.get('commanded')}")
    print(f"watchdog:{status.get('watchdog')}")
    if status.get("dry_run"):
        print("dry run: yes")
    print(f"updated: {when}")
