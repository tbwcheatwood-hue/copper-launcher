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


def _resource_file(relative: str) -> Path | None:
    """Locate a file under ``copper_launcher/assets`` using importlib.resources."""
    try:
        resource = resources.files("copper_launcher").joinpath("assets", *Path(relative).parts)
    except (ModuleNotFoundError, FileNotFoundError, TypeError):
        return None
    try:
        candidate = Path(str(resource))
    except (TypeError, ValueError):
        return None
    if candidate.is_file():
        return candidate
    return None


def asset_path(name: str) -> Path:
    """Locate a bundled asset such as an icon, regardless of the working directory."""
    path = Path(name).expanduser()
    if path.is_absolute():
        return path
    packaged = _resource_file(name)
    candidates = [
        packaged,
        project_root() / name,
        package_dir() / name,
        package_dir() / "assets" / name,
    ]
    for candidate in candidates:
        if candidate is not None and candidate.exists():
            return candidate
    if packaged is not None:
        return packaged
    fallback_assets = _package_assets_dir()
    if fallback_assets is not None:
        return fallback_assets / name
    return package_dir() / "assets" / name


def fonts_dir() -> Path:
    """Locate the directory that holds the bundled TTF files."""
    candidates = [
        _package_assets_dir() / "fonts" if _package_assets_dir() is not None else None,
        project_root() / "fonts",
        package_dir() / "fonts",
        package_dir() / "assets" / "fonts",
    ]
    for candidate in candidates:
        if candidate is not None and candidate.is_dir() and any(candidate.glob("*.ttf")):
            return candidate
    fallback_assets = _package_assets_dir()
    if fallback_assets is not None:
        return fallback_assets / "fonts"
    return package_dir() / "assets" / "fonts"
