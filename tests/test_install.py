import json
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "changes, expected",
    [
        ({}, 0),
        ({"watchdog": 0}, 0),
        ({"mode": "emergency"}, 0),
        ({"watchdog_ok": None}, 1),
        ({"watchdog_ok": False}, 1),
        ({"write_ok": False}, 1),
        ({"sensor_ok": False}, 1),
        ({"dry_run": True}, 1),
        ({"mode": "off"}, 1),
        ({"level": None}, 1),
        ({"updated": 99}, 1),
    ],
)
def test_installer_readiness(changes, expected):
    status = {
        "updated": 100, "level": 3, "mode": "ac", "watchdog": 60,
        "write_ok": True, "watchdog_ok": True, "sensor_ok": True,
    }
    # Exercise only the final decision, with a fresh CLI result and active unit.
    installer = (Path(__file__).parents[1] / "install.sh").read_text()
    decision = installer[installer.index("status_ok=0\n"):]
    setup = """
set -euo pipefail
start_ts=100
config_dir=unused
fan_control_off=""
wrapper=fake_status
snapshot=$1
fake_status() { echo "$snapshot"; }
systemctl() { return 0; }
"""
    result = subprocess.run(
        ["bash", "-c", setup + decision, "test", json.dumps(status | changes)],
        capture_output=True, text=True,
    )
    assert result.returncode == expected, result.stderr
    assert ("Installed and running." in result.stdout) == (expected == 0)
