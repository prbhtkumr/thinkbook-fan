#!/usr/bin/env bash
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
    echo "Run as root: sudo ./install.sh" >&2
    exit 1
fi

here="$(cd "$(dirname "$0")" && pwd)"
app_dir="/opt/thinkbook-fan/app"
wrapper="/usr/local/bin/thinkbook-fan"
config_dir="/etc/thinkbook-fan"
service="/etc/systemd/system/thinkbook-fan.service"

if ! /usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    echo "thinkbook-fan needs /usr/bin/python3 3.11 or newer." >&2
    echo "Found: $(/usr/bin/python3 --version 2>&1 || echo none)" >&2
    exit 1
fi

if [ ! -d "$here/thinkbook_fan" ]; then
    echo "Run install.sh from a thinkbook-fan checkout." >&2
    exit 1
fi

for other in thinkfan.service nbfc_service.service fan2go.service; do
    if systemctl is-active --quiet "$other" 2>/dev/null; then
        echo "warning: $other is running. Two fan daemons must not control the same fan." >&2
        echo "Stop and disable it first: sudo systemctl disable --now $other" >&2
        exit 1
    fi
done

fan_path="/proc/acpi/ibm/fan"
if [ -f "$config_dir/config.toml" ]; then
    if ! fan_path="$(PYTHONPATH="$here" /usr/bin/python3 -P -c '
import sys
from thinkbook_fan.config import ConfigError, load_config
try:
    cfg = load_config(sys.argv[1])
except ConfigError as exc:
    print(f"error: invalid configuration: {exc}", file=sys.stderr)
    sys.exit(1)
print(cfg.paths.fan)
' "$config_dir/config.toml")"; then
        exit 1
    fi
fi
case "$fan_path" in
    /*) ;;
    *) fan_path="/$fan_path" ;;
esac

echo "Installing module options"
install -Dm644 "$here/etc/modprobe.d/thinkbook-fan.conf" /etc/modprobe.d/thinkbook-fan.conf
install -Dm644 "$here/etc/modules-load.d/thinkbook-fan.conf" /etc/modules-load.d/thinkbook-fan.conf

fan_control_off=""
if [ "$fan_path" = "/proc/acpi/ibm/fan" ]; then
    fan_param=/sys/module/thinkpad_acpi/parameters/fan_control
    modprobe thinkpad_acpi 2>/dev/null || true
    if [ "$(cat "$fan_param" 2>/dev/null)" != "Y" ]; then
        if ! modinfo thinkpad_acpi >/dev/null 2>&1; then
            echo "warning: thinkpad_acpi is not installed for the running kernel. Reboot to enable fan_control=1." >&2
            fan_control_off=1
        else
            echo "Reloading thinkpad_acpi with fan_control=1"
            if ! { modprobe -r thinkpad_acpi && modprobe thinkpad_acpi; }; then
                echo "warning: could not reload thinkpad_acpi. Reboot to enable fan_control=1." >&2
            fi
        fi
    fi
    if [ ! -e "$fan_path" ] || [ -d "$fan_path" ]; then
        if [ -n "$fan_control_off" ]; then
            echo "error: $fan_path is not available yet because thinkpad_acpi is not loaded for the running kernel. Reboot, then re-run install.sh." >&2
        else
            echo "error: $fan_path is missing or not a file. This laptop does not expose the thinkpad_acpi fan interface." >&2
        fi
        exit 1
    elif [ "$(cat "$fan_param" 2>/dev/null)" != "Y" ]; then
        echo "warning: fan_control is still off. The service cannot write the fan until you reboot." >&2
        fan_control_off=1
    fi
else
    if [ ! -e "$fan_path" ] || [ -d "$fan_path" ]; then
        echo "error: configured fan interface $fan_path is missing or not a file." >&2
        exit 1
    fi
fi

echo "Stopping the older bundled service if present"
systemctl disable --now thinkbook-fan-curve.service 2>/dev/null || true
systemctl stop thinkbook-fan.service 2>/dev/null || true

echo "Installing the application to $app_dir"
rm -rf "$app_dir"
install -d "$app_dir"
tar -C "$here" \
    --exclude=__pycache__ \
    -cf - thinkbook_fan | tar -C "$app_dir" --no-same-owner --no-same-permissions -xf -
chown -R root:root "$app_dir"
chmod -R a+rX,go-w "$app_dir"

echo "Installing the CLI wrapper"
cat > "$wrapper" <<'WRAPPER'
#!/bin/sh
export PYTHONPATH="/opt/thinkbook-fan/app"
exec /usr/bin/python3 -P -m thinkbook_fan "$@"
WRAPPER
chmod 755 "$wrapper"

echo "Installing the configuration"
install -d -m 755 "$config_dir"
if [ ! -e "$config_dir/config.toml" ]; then
    install -m 644 "$here/examples/config.toml" "$config_dir/config.toml"
    echo "Installed the default configuration"
else
    echo "Keeping the existing configuration"
    /usr/bin/python3 -c '
import re, sys, tomllib
from pathlib import Path

path = Path(sys.argv[1])
old_pkg = "/sys/class/thermal/thermal_zone7/temp"
old_tcpu = "/sys/class/thermal/thermal_zone8/temp"
try:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
except (OSError, tomllib.TOMLDecodeError):
    sys.exit(0)
paths = data.get("paths")
if not isinstance(paths, dict):
    sys.exit(0)
if paths.get("package_zone") == old_pkg and paths.get("tcpu_zone") == old_tcpu:
    text = path.read_text(encoding="utf-8")
    empty = chr(34) * 2
    dq = chr(34)
    sq = chr(39)
    updated = re.sub(
        r"^(\s*package_zone\s*=\s*)(?:" + re.escape(dq + old_pkg + dq) + "|" + re.escape(sq + old_pkg + sq) + ")",
        lambda m: m.group(1) + empty,
        text,
        flags=re.MULTILINE,
    )
    updated = re.sub(
        r"^(\s*tcpu_zone\s*=\s*)(?:" + re.escape(dq + old_tcpu + dq) + "|" + re.escape(sq + old_tcpu + sq) + ")",
        lambda m: m.group(1) + empty,
        updated,
        flags=re.MULTILINE,
    )
    if updated != text:
        parsed = tomllib.loads(updated)
        new_paths = parsed.get("paths", {})
        if new_paths.get("package_zone") == "" and new_paths.get("tcpu_zone") == "":
            path.write_text(updated, encoding="utf-8")
            print("Migrated the old 0.2.0 thermal_zone7/thermal_zone8 defaults to automatic discovery")
' "$config_dir/config.toml"
fi

echo "Installing the service"
install -Dm644 "$here/systemd/thinkbook-fan.service" "$service"
systemctl daemon-reload
systemctl reset-failed thinkbook-fan.service 2>/dev/null || true
start_ts="$(date +%s)"
systemctl enable --now thinkbook-fan.service || true

sleep 3
echo
echo "Service status"
systemctl --no-pager --full status thinkbook-fan.service || true
echo
echo "Daemon status"
status_ok=0
if "$wrapper" status --config "$config_dir/config.toml"; then
    if "$wrapper" status --config "$config_dir/config.toml" --json 2>/dev/null | /usr/bin/python3 -c '
import json, math, sys
start_ts = int(sys.argv[1])
data = json.load(sys.stdin)
if not isinstance(data, dict):
    sys.exit(1)
updated = data.get("updated")
level = data.get("level")
ok = (
    data.get("mode") in ("ac", "default", "power-save", "pin", "emergency")
    and not data.get("dry_run")
    and all(data.get(key) is True for key in ("write_ok", "watchdog_ok", "sensor_ok"))
    and isinstance(level, int)
    and not isinstance(level, bool)
    and 0 <= level <= 7
    and isinstance(updated, (int, float))
    and not isinstance(updated, bool)
    and math.isfinite(updated)
    and updated >= start_ts
)
sys.exit(0 if ok else 1)
' "$start_ts"; then
        status_ok=1
    fi
fi

if [ -n "$fan_control_off" ]; then
    echo "Installed, but fan control is not active yet. Reboot, then check:" >&2
    echo "  sudo thinkbook-fan status" >&2
    exit 1
elif systemctl is-active --quiet thinkbook-fan.service && [ "$status_ok" -eq 1 ]; then
    echo "Installed and running."
    echo "Config:  $config_dir/config.toml"
    echo "Logs:    journalctl -u thinkbook-fan.service -f"
else
    echo "The service is inactive or has not reported fresh, healthy fan control. Check the journal:" >&2
    echo "  journalctl -u thinkbook-fan.service -n 50 --no-pager" >&2
    exit 1
fi
