"""File-based control and status interface.

The layout under the state directory is intentionally compatible with the
Plasma widget:

    pin         optional integer level
    min-level   integer floor
    curves      ac=NAME / default=NAME / power-save=NAME
    input       temperature input mode
    state       JSON status written by the daemon
"""

from __future__ import annotations

import fcntl
import grp
import json
import os
import stat
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .config import INPUT_MODES, POWER_STATES, Config

MAX_CONTROL_BYTES = 4096
MAX_STATUS_BYTES = 65536


class ControlFiles:
    def __init__(self, config: Config):
        self.config = config
        self.dir = Path(config.paths.state_dir)
        self.pin_path = self.dir / "pin"
        self.min_path = self.dir / "min-level"
        self.curves_path = self.dir / "curves"
        self.input_path = self.dir / "input"
        self.status_path = self.dir / "state"
        self.curves_lock_path = self.dir / ".curves.lock"
        self._curve_lock = threading.Lock()

    # ------------------------------------------------------------------ setup
    def _resolve_group_gid(self) -> int | None:
        group = self.config.paths.state_group
        if not group:
            return None
        try:
            return grp.getgrnam(group).gr_gid
        except KeyError:
            return None

    def ensure(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        group = self.config.paths.state_group
        is_root = os.geteuid() == 0
        gid = self._resolve_group_gid() if group else None
        if group and gid is not None:
            try:
                os.chmod(self.dir, 0o2775)
            except OSError:
                pass
            if is_root:
                try:
                    os.chown(self.dir, 0, gid)
                except OSError:
                    pass
        else:
            try:
                os.chmod(self.dir, 0o755)
            except OSError:
                pass
            if is_root:
                try:
                    os.chown(self.dir, 0, 0)
                except OSError:
                    pass
            self._revoke_group_access(is_root=is_root)

    def _revoke_group_access(self, *, is_root: bool = False) -> None:
        for path in (
            self.pin_path,
            self.min_path,
            self.curves_path,
            self.input_path,
            self.status_path,
            self.curves_lock_path,
        ):
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            except OSError:
                continue
            try:
                info = os.fstat(fd)
                if stat.S_ISREG(info.st_mode):
                    if is_root:
                        os.fchown(fd, 0, 0)
                    os.fchmod(fd, 0o644)
            except OSError:
                pass
            finally:
                os.close(fd)

    # ------------------------------------------------------------------ files
    def _read_text(self, path: Path, limit: int = MAX_CONTROL_BYTES) -> str:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return ""
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                return ""
            with os.fdopen(fd, "rb") as handle:
                fd = -1
                data = handle.read(limit + 1)
        except OSError:
            return ""
        finally:
            if fd >= 0:
                os.close(fd)
        if len(data) > limit:
            return ""
        return data.decode("utf-8", "replace").strip()

    def _read_int(self, path: Path) -> int | None:
        try:
            return int(self._read_text(path))
        except ValueError:
            return None

    def _write(self, path: Path, text: str, mode: int) -> None:
        self.ensure()
        fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=self.dir)
        try:
            group = self.config.paths.state_group
            is_root = os.geteuid() == 0
            gid = self._resolve_group_gid() if group else None
            allow_group = bool(group) and gid is not None
            effective_mode = mode if allow_group else (mode & ~0o022)
            os.fchmod(fd, effective_mode)
            if is_root:
                os.fchown(fd, 0, gid if allow_group else 0)
            with os.fdopen(fd, "w") as handle:
                fd = -1
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, path)
        except BaseException:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
        finally:
            if fd >= 0:
                os.close(fd)

    def _remove(self, path: Path) -> None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise OSError(f"cannot remove {path}: {exc}") from exc

    # ------------------------------------------------------------------ pin
    def read_pin(self) -> int | None:
        value = self._read_int(self.pin_path)
        if value is None or not 0 <= value <= self.config.levels.maximum:
            return None
        return value

    def set_pin(self, level: int) -> int:
        level = int(level)
        if not 0 <= level <= self.config.levels.maximum:
            raise ValueError(
                f"level must be between 0 and {self.config.levels.maximum}"
            )
        self._write(self.pin_path, str(level), 0o664)
        return level

    def clear_pin(self) -> None:
        self._remove(self.pin_path)

    # ------------------------------------------------------------------ floor
    def read_min(self) -> int:
        value = self._read_int(self.min_path)
        levels = self.config.levels
        if value is None:
            return levels.default_min
        return max(levels.minimum, min(levels.maximum, value))

    def set_min(self, level: int) -> int:
        level = int(level)
        levels = self.config.levels
        if not levels.minimum <= level <= levels.maximum:
            raise ValueError(
                f"minimum level must be between {levels.minimum} and {levels.maximum}"
            )
        self._write(self.min_path, str(level), 0o664)
        return level

    # ------------------------------------------------------------------ curves
    def read_curves(self) -> dict[str, str]:
        curves = dict(self.config.power)
        for line in self._read_text(self.curves_path).splitlines():
            key, separator, value = line.partition("=")
            if not separator:
                continue
            key = key.strip()
            value = value.strip()
            if key in POWER_STATES and value in self.config.curves:
                curves[key] = value
        return curves

    @contextmanager
    def _file_lock(self, lock_path: Path) -> Iterator[None]:
        self.ensure()
        group = self.config.paths.state_group
        is_root = os.geteuid() == 0
        gid = self._resolve_group_gid() if group else None
        allow_group = bool(group) and gid is not None
        lock_mode = 0o664 if allow_group else 0o644
        fd = -1
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, lock_mode)
            try:
                os.fchmod(fd, lock_mode)
            except OSError:
                pass
            if is_root:
                try:
                    os.fchown(fd, 0, gid if allow_group else 0)
                except OSError:
                    pass
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError as exc:
            if fd >= 0:
                os.close(fd)
            raise OSError(f"cannot lock {lock_path}: {exc}") from exc
        try:
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(fd)

    def set_curve(self, state: str, curve: str) -> str:
        if state not in POWER_STATES:
            raise ValueError(f"state must be one of: {', '.join(POWER_STATES)}")
        if curve not in self.config.curves:
            raise ValueError(f"unknown curve: {curve}")
        with self._curve_lock, self._file_lock(self.curves_lock_path):
            curves = self.read_curves()
            curves[state] = curve
            text = "".join(f"{name}={curves[name]}\n" for name in POWER_STATES)
            self._write(self.curves_path, text, 0o664)
        return curve

    # ------------------------------------------------------------------ input
    def read_input(self) -> str:
        value = self._read_text(self.input_path)
        if value in INPUT_MODES:
            return value
        return self.config.temperature_input

    def set_input(self, mode: str) -> str:
        if mode not in INPUT_MODES:
            raise ValueError(f"input must be one of: {', '.join(INPUT_MODES)}")
        self._write(self.input_path, mode, 0o664)
        return mode

    # ------------------------------------------------------------------ status
    def read_status(self) -> dict[str, Any] | None:
        text = self._read_text(self.status_path, MAX_STATUS_BYTES)
        if not text:
            return None
        try:
            data = json.loads(text)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def write_status(self, data: dict[str, Any]) -> None:
        text = json.dumps(data, separators=(",", ":"))
        self._write(self.status_path, text, 0o644)
