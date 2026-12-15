"""Local installation and desktop integration checks for ``copper-launcher doctor``."""

from __future__ import annotations

import json
import os
import stat
from dataclasses import asdict, dataclass
from pathlib import Path

from .config.paths import asset_path, config_dir, fonts_dir, sequence_path, state_dir
from .config.store import ConfigError, load_config_file
from .core import ipc

FONT_FILES = ("inter-400.ttf", "inter-600.ttf", "jb-400.ttf", "jb-500.ttf")


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    detail: str


def _writable_location(path: Path) -> tuple[bool, str]:
    probe = Path(path)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if not probe.exists():
        return False, f"{path} has no existing parent"
    if not os.access(probe, os.W_OK):
        return False, f"{path} is not writable ({probe} is read-only)"
    if path.exists():
        return True, f"{path} is writable"
    return True, f"{path} can be created under {probe}"


def _data_home() -> Path:
    value = os.environ.get("XDG_DATA_HOME")
    return Path(value).expanduser() if value else Path.home() / ".local" / "share"


def _config_home() -> Path:
    value = os.environ.get("XDG_CONFIG_HOME")
    return Path(value).expanduser() if value else Path.home() / ".config"


def _desktop_entry_path() -> Path | None:
    candidates = [
        _data_home() / "applications" / "copper-launcher.desktop",
        Path("/usr/share/applications/copper-launcher.desktop"),
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def _autostart_entry_path() -> Path:
    return _config_home() / "autostart" / "copper-launcher.desktop"


def check_storage() -> list[Check]:
    checks: list[Check] = []
    for label, path in (("Config directory", config_dir()), ("State directory", state_dir())):
        ok, detail = _writable_location(path)
        checks.append(Check(label, "ok" if ok else "fail", detail))
    return checks


def check_assets() -> Check:
    missing = [
        name
        for name in ("copper-launcher.png", "copper-launcher.svg")
        if not asset_path(name).is_file()
    ]
    fonts = fonts_dir()
    missing.extend(
        name for name in FONT_FILES if not (fonts / name).is_file()
    )
    if missing:
        return Check("Bundled assets", "fail", "Missing: " + ", ".join(missing))
    return Check("Bundled assets", "ok", f"Icons and fonts found in {fonts.parent}")


def check_sequence_file() -> Check:
    path = sequence_path()
    if not path.is_file():
        return Check("Sequence file", "ok", f"{path} not present; defaults will be used")
    try:
        data = load_config_file(path)
    except (OSError, ConfigError, UnicodeDecodeError) as exc:
        return Check("Sequence file", "fail", f"{path} cannot be read: {exc}")
    if not isinstance(data, (list, dict)):
        return Check("Sequence file", "fail", f"{path} is not a sequence or settings object")
    return Check("Sequence file", "ok", f"{path} can be parsed")


def check_socket() -> Check:
    path = Path(ipc.socket_path())
    ok, detail = _writable_location(path.parent)
    if path.exists():
        try:
            mode = stat.S_IMODE(path.stat().st_mode)
            detail += f"; socket exists with mode {mode:04o}"
            ok = ok and mode == 0o600
        except OSError as exc:
            detail += f"; socket could not be inspected: {exc}"
    else:
        detail += "; no launcher instance is running"
    return Check("IPC socket", "ok" if ok else "fail", detail)


def check_desktop_entries() -> list[Check]:
    checks: list[Check] = []
    entry = _desktop_entry_path()
    if entry is None:
        checks.append(
            Check(
                "Desktop entry",
                "warn",
                "Not installed (optional for source checkouts; run scripts/install.sh)",
            )
        )
    else:
        try:
            text = entry.read_text(encoding="utf-8")
        except OSError as exc:
            checks.append(Check("Desktop entry", "fail", f"{entry} cannot be read: {exc}"))
        else:
            missing = [
                field
                for field in ("Name=Copper Launcher", "Exec=", "Icon=")
                if field not in text
            ]
            if missing:
                checks.append(
                    Check(
                        "Desktop entry",
                        "warn",
                        f"{entry} is missing: " + ", ".join(missing),
                    )
                )
            else:
                checks.append(Check("Desktop entry", "ok", str(entry)))

    autostart = _autostart_entry_path()
    if not autostart.is_file():
        checks.append(Check("Autostart entry", "warn", f"{autostart} is not installed"))
    else:
        try:
            text = autostart.read_text(encoding="utf-8")
        except OSError as exc:
            checks.append(Check("Autostart entry", "fail", f"{autostart} cannot be read: {exc}"))
        else:
            if "--auto-start" in text and "Exec=" in text:
                checks.append(Check("Autostart entry", "ok", str(autostart)))
            else:
                checks.append(
                    Check("Autostart entry", "warn", f"{autostart} lacks --auto-start")
                )
    return checks


def check_display() -> Check:
    platform = os.environ.get("QT_QPA_PLATFORM", "").strip().lower()
    if platform in {"offscreen", "minimal"}:
        return Check("Display and tray", "ok", f"Headless check mode ({platform}); tray skipped")
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        return Check("Display and tray", "warn", "No DISPLAY or WAYLAND_DISPLAY set")
    try:
        from PySide6.QtWidgets import QApplication, QSystemTrayIcon
    except ImportError as exc:
        return Check("Display and tray", "fail", f"PySide6 is not installed: {exc}")
    try:
        _ = QApplication.instance() or QApplication([])
        tray = bool(QSystemTrayIcon.isSystemTrayAvailable())
    except Exception as exc:  # noqa: BLE001 - report Qt startup failures
        return Check("Display and tray", "warn", f"Qt could not query the tray: {exc}")
    if tray:
        return Check("Display and tray", "ok", "System tray host is available")
    return Check("Display and tray", "warn", "No system tray host is available")


def run_checks() -> list[Check]:
    checks = check_storage()
    checks.append(check_assets())
    checks.append(check_sequence_file())
    checks.append(check_socket())
    checks.extend(check_desktop_entries())
    checks.append(check_display())
    return checks


def run_doctor(*, as_json: bool = False) -> int:
    checks = run_checks()
    if as_json:
        print(json.dumps([asdict(check) for check in checks], indent=2))
    else:
        labels = {"ok": " OK ", "warn": "WARN", "fail": "FAIL"}
        for check in checks:
            print(f"[{labels.get(check.status, 'INFO')}] {check.name}: {check.detail}")
    return 1 if any(check.status == "fail" for check in checks) else 0
