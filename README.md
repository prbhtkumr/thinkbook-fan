# thinkbook-fan

[![tests](https://github.com/prbhtkumr/thinkbook-fan/actions/workflows/test.yml/badge.svg)](https://github.com/prbhtkumr/thinkbook-fan/actions/workflows/test.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A small, standalone fan curve service for Lenovo ThinkPad and ThinkBook laptops
that expose the `thinkpad_acpi` fan level interface. It has no desktop
dependencies. Use it from a terminal, a systemd service, or scripts.

The [ThinkBook Fan widget](https://github.com/prbhtkumr/thinkbook-fan-widget)
is one optional client. The service and its state files are useful without
Plasma, KDE, or any graphical session.

## Features

- AC, battery, and low power aware fan curves
- Balanced, Power Save, and Aggressive presets, with custom curve tables
- Selectable temperature input: maximum core, average core, package, or all sensors
- Configurable minimum fan level from 0 to 7
- Manual pin and unpin, with a temperature safety override
- Smoothing over a short temperature window
- EC watchdog
- CLI and a stable file interface
- File based state that is compatible with the Plasma widget
- Systemd unit and module configuration included

## Hardware

This is not a generic laptop fan daemon. It controls the fan through
`thinkpad_acpi` and `/proc/acpi/ibm/fan`, and requires `fan_control=1`. That
interface is used by many ThinkPads and some ThinkBooks. Machines using hwmon
PWM fans or vendor-specific EC drivers are not supported.

See [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md) for the tested hardware and
limitations. Tested on a Lenovo ThinkBook 15 G2 ITL with an i5-1135G7. The
service reads Intel `coretemp` and finds the `x86_pkg_temp` and `TCPU` thermal
zones by type, and reads AC state from `ACAD` with a battery status fallback.
For another model, override them in `[paths]` and review the curve thresholds
and the emergency temperature. The automatic sensor reader currently looks for `coretemp`;
AMD sensors such as `k10temp` are not read automatically. If no temperature
can be read, the service logs a warning and leaves the fan to firmware control. Fan RPM and actual
EC level read-back are not exposed on this model, so the service is write-only.

## Install

### Quick install from a checkout

```bash
sudo ./install.sh
```

The installer checks the Python version, refuses to run while `thinkfan`,
NBFC, or fan2go is active, and reloads `thinkpad_acpi` with `fan_control=1`
if it is loaded without it. If the module cannot be reloaded, it asks you to
reboot. The installer reports success only after the active service publishes
a fresh level with healthy sensor, fan write and watchdog status. A disabled
watchdog is allowed. If a configured watchdog fails, installation exits
with an error and leaves the service running for diagnosis.

This installs the application under `/opt/thinkbook-fan/app`, adds
`/usr/local/bin/thinkbook-fan`, installs a default configuration at
`/etc/thinkbook-fan/config.toml` if none exists, installs the module and
service files, disables the older bundled service if present, and enables
`thinkbook-fan.service`. The installed tree is root-owned and not group
writable, so the service never imports code from a user-writable path.

Check it with:

```bash
systemctl status thinkbook-fan.service
sudo thinkbook-fan status
sudo journalctl -u thinkbook-fan.service -f
```

Remove it with:

```bash
sudo ./uninstall.sh
```

The configuration file is kept. The older `thinkbook-fan-curve.service` is
left disabled, so you can re-enable it if you need to roll back:

```bash
sudo systemctl enable --now thinkbook-fan-curve.service
```

### Package install

Requirements:

- Linux with the `thinkpad_acpi` module
- Python 3.11 or newer at `/usr/bin/python3` for the quick install

From a checkout:

```bash
python3 -m venv .venv
.venv/bin/pip install .
.venv/bin/thinkbook-fan --help
```

For a system service, install the package where the unit can find it, or edit
the unit to point at your virtualenv. A common layout is:

```bash
sudo mkdir -p /opt/thinkbook-fan
sudo cp -a . /opt/thinkbook-fan/app
sudo chown -R root:root /opt/thinkbook-fan/app
sudo chmod -R go-w /opt/thinkbook-fan/app
sudo python3 -m venv /opt/thinkbook-fan/venv
sudo /opt/thinkbook-fan/venv/bin/pip install /opt/thinkbook-fan/app
```

The wheel also installs the example configuration, systemd unit, and module
files under `<prefix>/share/thinkbook-fan`.

Then edit the service unit's `ExecStart` and `ExecStopPost` to point at your virtualenv binary:

```ini
ExecStart=/opt/thinkbook-fan/venv/bin/thinkbook-fan run --config /etc/thinkbook-fan/config.toml
ExecStopPost=-/usr/bin/timeout 5 /bin/sh -c '/opt/thinkbook-fan/venv/bin/thinkbook-fan cleanup --config /etc/thinkbook-fan/config.toml >/dev/null 2>&1 || { echo "level auto" > /proc/acpi/ibm/fan && echo "watchdog 0" > /proc/acpi/ibm/fan; }'
```

Stop any other fan curve service first. Two daemons must not write the same
fan interface. If you previously used the service bundled with the widget,
the state files and the widget keep working after you switch.

Install the configuration, module files, and service:

```bash
sudo install -Dm644 examples/config.toml /etc/thinkbook-fan/config.toml
sudo install -Dm644 etc/modprobe.d/thinkbook-fan.conf /etc/modprobe.d/thinkbook-fan.conf
sudo install -Dm644 etc/modules-load.d/thinkbook-fan.conf /etc/modules-load.d/thinkbook-fan.conf
sudo install -Dm644 systemd/thinkbook-fan.service /etc/systemd/system/thinkbook-fan.service
sudo systemctl daemon-reload
sudo systemctl enable --now thinkbook-fan
```

Reload the module after installing the options file:

```bash
sudo modprobe -r thinkpad_acpi
sudo modprobe thinkpad_acpi
```

A reboot also works. Check the fan interface:

```bash
cat /proc/acpi/ibm/fan
```

## Configuration

The service reads `config.toml` from `--config`, `THINKBOOK_FAN_CONFIG`,
`./config.toml`, or `/etc/thinkbook-fan/config.toml`. When the CLI runs as
root, it skips `./config.toml` and requires `--config` or the environment
variable for a checkout file. If no file exists, the built-in defaults are
used.

The example configuration documents every option. Important sections:

- `[paths]`: fan, state, sensor, and power supply paths
- `[daemon]`: polling, smoothing, hysteresis, emergency and safety temperatures, and the EC watchdog
- `[levels]`: minimum, maximum, and default floor
- `[temperature]`: default temperature input
- `[curves.*]`: threshold and level pairs
- `[power]`: which curve to use on AC, battery, and low power

Curve points are written highest threshold first:

```toml
[curves.auto]
points = [[88, 7], [81, 6], [74, 5], [66, 4], [0, 0]]
```

The configured minimum level is a floor over every curve and pin. Raising it
takes effect on the next poll, including after a reload. The default
is 3. Level 0 stops the fan. The service still runs the fan at maximum at the
emergency temperature.

## CLI

The CLI writes the control files directly. Changes are picked up by the daemon
within one poll interval.

```bash
thinkbook-fan status
thinkbook-fan status --json
thinkbook-fan pin 4
thinkbook-fan unpin
thinkbook-fan min 3
thinkbook-fan curve ac aggressive
thinkbook-fan curve default power-save
thinkbook-fan input package
thinkbook-fan config
thinkbook-fan doctor
thinkbook-fan doctor --json
thinkbook-fan cleanup
```

Reload configuration without stopping fan control:

```bash
sudo systemctl reload thinkbook-fan.service
```

Run the service:

```bash
sudo thinkbook-fan run --config /etc/thinkbook-fan/config.toml
```

Test without touching the fan:

```bash
thinkbook-fan run --dry-run --once
```

Dry runs write simulated status to the configured state directory. Use
`thinkbook-fan doctor` for a read-only check while the service is running.
`doctor` estimates service activity from fresh status and ignores simulated
readings, as does the running-service warning in `cleanup`.

A non-dry one-shot run applies the level once and exits with the fan watchdog
armed, so the level holds until the watchdog expires. Use
`thinkbook-fan cleanup` to disable the watchdog and restore `level auto`
immediately. While the service is running, `cleanup` only lasts until the
service's next refresh, which sets the watchdog again. Stop the service to
keep firmware control.

## Interfaces

The service has no network listener. Use the CLI and the files in the state
directory. `systemctl` manages the process lifecycle, and the journal holds the
logs. This keeps the root daemon small and avoids exposing a remote control
surface. The Plasma widget uses the same files.

## File interface

The state directory is shared with the Plasma widget:

```text
/run/thinkbook-fan/
  pin          optional integer level
  min-level    integer floor
  curves       ac=NAME, default=NAME, power-save=NAME
  input        max-core, avg-core, package, or max-all
  state        JSON status written by the daemon
```

The status file contains:

```json
{
  "level": 3,
  "mode": "ac",
  "curve": "auto",
  "state": "ac",
  "min": 3,
  "max": 7,
  "curves": {
    "ac": "auto",
    "default": "auto",
    "power-save": "power-save"
  },
  "available_curves": ["aggressive", "auto", "power-save"],
  "input": "max-all",
  "temp": 45,
  "control": 45,
  "ac": true,
  "pin": null,
  "commanded": 3,
  "watchdog": 60,
  "poll": 2,
  "write_ok": true,
  "watchdog_ok": true,
  "sensor_ok": true,
  "updated": 1794498018
}
```

`mode` is `pin`, `emergency`, `ac`, `default`, `power-save`, `firmware`, `error`, or `off`. `pin` is the effective
pinned level when a pin is present. `min` and `max` are the applied minimum and configured maximum levels.
`write_ok`, `watchdog_ok`, and `sensor_ok` report control health separately from status freshness.
`commanded` is the level the daemon requested. `thinkbook-fan status` warns
and exits with status 1 when the file is older than `max(15, 3 * poll_seconds)`
seconds. Files are written atomically.
The directory is setgid and group writable when `paths.state_group` is set and
the service runs as root, so group members can replace the control files.
Set `paths.state_group = ""` to disable group access. Fan RPM and the actual
EC level are not read back on this model, so the service is write-only and
those fields are not present.

The `thinkpad_acpi` fan watchdog defaults to 60 seconds. If the daemon stops
writing, the driver returns the fan to firmware automatic control. This was
verified on the tested model by freezing the daemon and watching the driver
log. The daemon restores `level auto` before disabling the watchdog on clean
shutdown. The unit runs `thinkbook-fan cleanup` on stop and falls back to
writing the default fan path if the command fails. Not every model exposes the
watchdog command; check the service log. See
[docs/COMPATIBILITY.md](docs/COMPATIBILITY.md) for the hardware limitation and
the fail-safe test.

## How it works

1. Read the selected temperature input.
2. Keep a short median window to reject spikes.
3. Pick the curve for AC, battery, or low power.
4. Apply the pinned level, or the curve level, with the minimum floor.
5. Step one level per poll within the current limits. Hysteresis avoids rapid
   changes. Pins apply immediately.
6. If the temperature reaches the emergency limit, use the maximum level.
7. Set the EC watchdog again and refresh the level periodically.
8. Write the status file.

## Safety

Level 0 stops the fan. Use a minimum of 3 unless you specifically want the fan
to stop at low temperatures. At the emergency temperature, 90 C by default,
the service runs the fan at the maximum level regardless of the pin or floor.
Review it for your machine. `daemon.safety_c` is kept for compatibility and has
no separate effect, because the emergency temperature already overrides a pin.

Anyone in `paths.state_group` (`users` by default) can pin a level or set the
minimum, including level 0, which stops the fan until the emergency
temperature is reached. On some distributions, such as openSUSE, every user is
in `users`. Set `state_group` to a dedicated group, or to `""` for root-only
control, if that is too broad.

This is unofficial software. Use it at your own risk.

## Development

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/pytest
```

The package has no runtime dependencies outside the Python standard library.
The tests use temporary directories and do not touch the fan.

Package layout:

- `config.py`: TOML loading and validation
- `curves.py`: curve evaluation and target stepping
- `control.py`: control and status files
- `hardware.py`: fan, sensors, and power state
- `daemon.py`: the control loop
- `cli.py`: command line interface

## License

MIT. See [LICENSE](LICENSE).
