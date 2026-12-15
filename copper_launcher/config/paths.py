"""Filesystem locations for config, state and bundled assets."""

from __future__ import annotations

import os
from pathlib import Path

APP_ID = "copper-launcher"


def package_dir() -> Path:
    """Directory of the ``copper_launcher`` package."""
    return Path(__file__).resolve().parent.parent


def project_root() -> Path:
    """Repository / installation root that holds the top-level assets."""
    return package_dir().parent


def config_dir() -> Path:
    """User config directory (``~/.config/copper-launcher`` by default)."""
    override = os.environ.get("COPPER_LAUNCHER_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / APP_ID


def state_dir() -> Path:
    """User state directory (``~/.local/state/copper-launcher`` by default)."""
    override = os.environ.get("COPPER_LAUNCHER_STATE_DIR")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "state"
    return base / APP_ID


def sequence_path() -> Path:
    return config_dir() / "sequence.json"


def profiles_dir() -> Path:
    return config_dir() / "profiles"


def log_dir() -> Path:
    return state_dir() / "logs"


def asset_path(name: str) -> Path:
    """Locate a bundled asset such as an icon, regardless of the working directory."""
    candidates = [
        project_root() / name,
        package_dir() / name,
        package_dir() / "assets" / name,
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0]


def fonts_dir() -> Path:
    """Locate the directory that holds the bundled TTF files."""
    candidates = [
        project_root() / "fonts",
        package_dir() / "fonts",
        package_dir() / "assets" / "fonts",
    ]
    for candidate in candidates:
        if candidate.is_dir() and any(candidate.glob("*.ttf")):
            return candidate
    return candidates[0]
