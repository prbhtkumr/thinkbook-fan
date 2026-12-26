# Changelog

## 0.3.0 - 2026-12-25

- Apply raised minimum levels on the next poll, including after a reload
- Require fresh, healthy fan control for installer success and ignore simulated
  status when checking service activity in `doctor` and `cleanup`
- Publish backward-compatible control health and metadata fields (`write_ok`,
  `watchdog_ok`, `sensor_ok`, `max`, `curves`, `available_curves`) in the
  status JSON, and write fresh degraded status on sensor loss
- Add live configuration reload on `SIGHUP` (`systemctl reload thinkbook-fan`),
  rejecting invalid UTF-8, malformed TOML, numeric overflows, and `paths.fan`
  changes while keeping the active configuration, and clamping immediately when
  `levels.max` is lowered
- Add read-only `thinkbook-fan doctor [--json]` to verify hardware, sensors,
  power supplies, state directory permissions, and service health without
  modifying runtime state
- Validate `/etc/thinkbook-fan/config.toml` with `load_config()` in
  `install.sh` before stopping an active service
- Add cross-process `fcntl.flock` locking (`.curves.lock`) around curve updates
  in `ControlFiles.set_curve()`

## 0.2.1 - 2026-12-08

- Find the package and TCPU thermal zones by type instead of fixed zone
  numbers; the old defaults had the two zones swapped, and `install.sh`
  migrates that exact 0.2.0 pair to automatic discovery while preserving
  custom overrides
- Avoid caching missing thermal zones permanently, ignore peripheral device
  batteries, and scan `Mains` power supplies when `ACAD` is absent
- Restore `level auto` before disabling the EC watchdog on shutdown,
  `cleanup`, and the systemd fallback, and restore `level auto` when
  temperature readings disappear
- Re-arm the EC watchdog only after a successful fan level write, on its own
  refresh timer so stepping levels still re-arms it while failed writes allow
  watchdog expiry
- Warn once when no temperature can be read instead of logging only at debug
- Log a failed fan write once, with a `fan_control=1` hint, instead of every
  poll
- Enforce `daemon.poll_seconds <= daemon.refresh_seconds`, publish `poll` in
  the status JSON, and scale `thinkbook-fan status` staleness accordingly
- `thinkbook-fan status` warns and exits 1 on a stale status file and handles
  invalid timestamps safely
- `thinkbook-fan cleanup` warns when the service is still running
- Revoke group write access on the state directory and control files when
  `paths.state_group = ""`
- `install.sh` checks for Python 3.11, refuses to run alongside thinkfan,
  NBFC, or fan2go, preflights the configured fan path before stopping the
  service, reloads `thinkpad_acpi` with `fan_control=1`, verifies a fresh
  daemon status, installs only the package, and no longer passes the caller's
  `PYTHONPATH` to the root CLI
- Document that `daemon.safety_c` has no separate effect, who can control
  the fan through the state group, and the virtualenv `ExecStopPost` path
- Use an SPDX license expression in `pyproject.toml`

## 0.2.0 - 2026-11-16

- Install the application root-owned so the service never imports user-writable
  code
- Write control files atomically and with the configured group, and reject
  symlinks, FIFOs, and oversized files, and tolerate invalid UTF-8
- Set the state directory setgid so group members can replace control files
- Clamp curve levels to `levels.max`
- Allow an empty `paths.state_group`
- Reject non-finite and out-of-range numeric configuration values
- Skip `./config.toml` for the root CLI and stop the wrapper from adding the
  working directory to `sys.path`
- Let the emergency temperature override a pin and report `mode: emergency`
- Keep `min`, `commanded`, and `watchdog` in the shutdown status
- Add a `thinkbook-fan cleanup` command and use it in `ExecStopPost`, with a
  fallback to the default fan path
- Add systemd sandboxing and a managed runtime directory
- Limit the CI token to read-only repository contents, pin actions by commit,
  add a Dependabot configuration, and test Python 3.14

## 0.1.0 - 2026-11-14

- Standalone fan curve service for ThinkPad and ThinkBook hardware using
  `thinkpad_acpi`
- AC, battery, and low power curve selection
- Configurable curves, temperature input, paths, and minimum fan level 0 to 7
- Manual pin and unpin through the CLI or the state files
- EC watchdog set at startup, refreshed by level writes, disabled on clean stop
- `min`, `commanded`, and `watchdog` status fields
- Systemd unit, module files, source installer, and uninstaller
- File interface compatible with the ThinkBook Fan Plasma widget
- Write-only fan control on hardware that does not expose fan read-back
