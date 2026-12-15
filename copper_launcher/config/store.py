"""Atomic JSON/YAML persistence and corrupt-config recovery."""

from __future__ import annotations

import copy
import json
import logging
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from .catalog import DEFAULT_APPS
from .paths import sequence_path
from .schema import ConfigError, SchemaError, deserialize_sequence, serialize_sequence

LOGGER = logging.getLogger(__name__)


def atomic_write_text(path: Path, text: str) -> None:
    """Write text atomically: temp file in the same directory, fsync, os.replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, data: Any, *, indent: int = 2) -> None:
    atomic_write_text(path, json.dumps(data, indent=indent) + "\n")


def _require_yaml():
    try:
        import yaml  # type: ignore
    except ImportError as exc:
        raise ConfigError(
            "PyYAML is not installed. Use a .json config file or install PyYAML."
        ) from exc
    return yaml


def atomic_write_yaml(path: Path, data: Any) -> None:
    yaml = _require_yaml()
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    atomic_write_text(path, text)


def _is_yaml_path(path: Path) -> bool:
    return path.suffix.lower() in {".yaml", ".yml"}


def load_config_file(path: Path) -> Any:
    """Load JSON or YAML config data."""
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    if _is_yaml_path(path):
        yaml = _require_yaml()
        try:
            return yaml.safe_load(text)
        except Exception as exc:  # yaml.YAMLError (optional dependency)
            raise ConfigError(f"Could not parse YAML {path}: {exc}") from exc
    try:
        return json.loads(text)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Could not parse JSON {path}: {exc}") from exc


def save_config_file(path: Path, data: Any) -> None:
    path = Path(path)
    if _is_yaml_path(path):
        atomic_write_yaml(path, data)
    else:
        atomic_write_json(path, data)


def backup_corrupt(path: Path) -> Path | None:
    """Copy a corrupt config file aside with a timestamped name."""
    path = Path(path)
    if not path.is_file():
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    candidate = path.with_name(f"{path.name}.corrupt-{stamp}")
    counter = 1
    while candidate.exists():
        candidate = path.with_name(f"{path.name}.corrupt-{stamp}-{counter}")
        counter += 1
    try:
        shutil.copy2(path, candidate)
    except OSError:
        return None
    return candidate


def _defaults() -> list[dict]:
    return [copy.deepcopy(app) for app in DEFAULT_APPS]


def load_sequence(
    path: Path | None = None,
    *,
    on_warning=None,
) -> list[dict]:
    """Return the saved launch order, or the built-in lineup when nothing is saved.

    A corrupt config file is copied aside as ``<name>.corrupt-<timestamp>`` and
    the built-in lineup is recovered.
    """
    target = Path(path) if path is not None else sequence_path()

    def warn(message: str) -> None:
        LOGGER.warning(message)
        if on_warning is not None:
            on_warning(message)

    if not target.is_file():
        return _defaults()
    try:
        raw = load_config_file(target)
        return deserialize_sequence(raw, strict=False, on_warning=warn)
    except (OSError, ConfigError, SchemaError, ValueError) as exc:
        backup = backup_corrupt(target)
        if backup is not None:
            warn(f"Config file {target} was corrupt; backed up to {backup} and restored defaults. ({exc})")
        else:
            warn(f"Config file {target} was corrupt; restored defaults. ({exc})")
        return _defaults()


def save_sequence(items: list[dict], path: Path | None = None) -> str | None:
    """Atomically save the sequence. Returns an error message or None."""
    target = Path(path) if path is not None else sequence_path()
    payload = serialize_sequence(items)
    try:
        atomic_write_json(target, payload)
    except OSError as exc:
        return str(exc)
    return None
