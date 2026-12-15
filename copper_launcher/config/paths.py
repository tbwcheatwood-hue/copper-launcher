"""Filesystem locations for config, state and bundled assets."""

from __future__ import annotations

import os
from importlib import resources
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


def _package_assets_dir() -> Path | None:
    """Return the installed ``copper_launcher/assets`` directory if it exists."""
    try:
        resource = resources.files("copper_launcher").joinpath("assets")
    except (ModuleNotFoundError, FileNotFoundError, TypeError):
        return None
    try:
        candidate = Path(str(resource))
    except (TypeError, ValueError):
        return None
    if candidate.is_dir():
        return candidate
    return None


def asset_path(name: str) -> Path:
    """Locate a bundled asset such as an icon, regardless of the working directory."""
    path = Path(name).expanduser()
    if path.is_absolute():
        return path
    assets = _package_assets_dir()
    candidates: list[Path] = []
    if assets is not None:
        candidates.append(assets / name)
    candidates.extend((project_root() / name, package_dir() / name))
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0]


def fonts_dir() -> Path:
    """Locate the directory that holds the bundled TTF files."""
    assets = _package_assets_dir()
    candidates: list[Path] = []
    if assets is not None:
        candidates.append(assets / "fonts")
    candidates.extend((project_root() / "fonts", package_dir() / "fonts"))
    for candidate in candidates:
        if candidate.is_dir() and any(candidate.glob("*.ttf")):
            return candidate
    return candidates[0]
