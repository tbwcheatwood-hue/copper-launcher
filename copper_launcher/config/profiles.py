"""Multi-profile storage, hot switching, bundle import/export and migration.

Profiles are stored as individual JSON files under
``~/.config/copper-launcher/profiles/`` (``config.paths.profiles_dir``).  A
small ``_active.json`` marker records the active profile.  Steps in a profile
use the same serialized entry shape as ``sequence.json`` so extension fields
(readiness gates, telemetry, failure policies, ...) are preserved.

The module is Qt-free so it can be used by the UI, the CLI and the IPC server.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .catalog import default_sequence
from .paths import profiles_dir
from .paths import sequence_path as default_sequence_path
from .schema import (
    ConfigError,
    SchemaError,
    deserialize_sequence,
    serialize_sequence,
    validate_sequence_entry,
)
from .store import (
    atomic_write_json,
    backup_corrupt,
    load_config_file,
    load_sequence,
    save_config_file,
    save_sequence,
)

SCHEMA_VERSION = 1
PROFILES_FORMAT = "copper-launcher-profiles"
DEFAULT_PROFILE_NAMES = ("Default", "Dev", "Gaming", "Homelab")
ACTIVE_MARKER = "_active.json"

BUILTIN_PROFILE_STEPS: dict[str, list[dict]] = {
    "Dev": [
        {"key": "lmstudio"},
        {"key": "ollama"},
        {"key": "lemonade"},
        {"key": "cursor"},
        {"key": "cline"},
    ],
    "Gaming": [
        {"key": "brave"},
        {"key": "youtube"},
    ],
    "Homelab": [
        {"key": "ollama"},
        {"key": "lemonade"},
        {"key": "lmstudio"},
        {"key": "zcode"},
    ],
}


class ProfileError(ValueError):
    """A profile operation failed."""


class ProfileValidationError(ProfileError):
    """Profile or bundle data did not pass validation."""

    def __init__(self, errors: list[str] | str):
        if isinstance(errors, str):
            errors = [errors]
        self.errors: list[str] = list(errors)
        super().__init__("; ".join(self.errors) if self.errors else "Invalid profile data")


@dataclass
class ImportResult:
    """Summary returned by :func:`import_bundle`."""

    imported: list[str] = field(default_factory=list)
    active_profile: str | None = None


def _validate_profile_name(name: Any, context: str = "profile") -> str:
    if not isinstance(name, str):
        raise ProfileValidationError(f"{context}: name must be text")
    if not name.strip():
        raise ProfileValidationError(f"{context}: name is required")
    if name != name.strip():
        raise ProfileValidationError(f"{context}: name must not start or end with spaces")
    if len(name) > 64:
        raise ProfileValidationError(f"{context}: name must be 64 characters or fewer")
    if any(char in name for char in ("/", "\\", "\x00")) or name.startswith((".", "_")):
        raise ProfileValidationError(
            f"{context}: name must not contain path separators or start with '.' or '_'"
        )
    return name


def _profile_filename(name: str) -> str:
    return quote(name, safe="") + ".json"


@dataclass
class Profile:
    """One named lineup of steps plus optional settings."""

    name: str
    steps: list[dict] = field(default_factory=list)
    settings: dict[str, Any] = field(default_factory=dict)
    description: str = ""
    schema_version: int = SCHEMA_VERSION

    def validate(self, *, context: str = "") -> None:
        prefix = f"{context}: " if context else ""
        errors: list[str] = []
        try:
            _validate_profile_name(self.name, f"{context or 'profile'}")
        except ProfileValidationError as exc:
            errors.extend(exc.errors)
        if isinstance(self.schema_version, bool) or not isinstance(self.schema_version, int):
            errors.append(f"{prefix}schema_version must be an integer")
        elif self.schema_version != SCHEMA_VERSION:
            errors.append(
                f"{prefix}unsupported schema_version {self.schema_version} "
                f"(expected {SCHEMA_VERSION})"
            )
        if not isinstance(self.steps, list):
            errors.append(f"{prefix}steps must be a list of sequence entries")
        else:
            for index, item in enumerate(self.steps):
                try:
                    if not isinstance(item, dict):
                        raise SchemaError("Each sequence entry must be an object")
                    validate_sequence_entry(item)
                except (SchemaError, ConfigError) as exc:
                    errors.append(f"{prefix}steps[{index}]: {exc}")
            if not errors:
                try:
                    deserialize_sequence(self.steps, strict=True)
                except (SchemaError, ConfigError) as exc:
                    errors.append(f"{prefix}{exc}")
        if not isinstance(self.settings, dict):
            errors.append(f"{prefix}settings must be an object")
        if not isinstance(self.description, str):
            errors.append(f"{prefix}description must be text")
        if errors:
            raise ProfileValidationError(errors)

    @classmethod
    def from_apps(
        cls,
        name: str,
        apps: list[dict],
        *,
        settings: dict[str, Any] | None = None,
        description: str = "",
    ) -> Profile:
        profile = cls(
            name=name,
            steps=serialize_sequence(apps),
            settings=dict(settings or {}),
            description=description,
        )
        profile.validate()
        return profile

    @classmethod
    def from_dict(cls, data: Any, *, fallback_name: str = "") -> Profile:
        if not isinstance(data, dict):
            raise ProfileValidationError("Profile must be an object")
        raw_name = data.get("name", fallback_name)
        steps = data.get("steps")
        if steps is None:
            steps = data.get("sequence", [])
        settings = data.get("settings", {})
        description = data.get("description", "")
        schema_version = data.get("schema_version", SCHEMA_VERSION)
        profile = cls(
            name=raw_name,
            steps=steps,
            settings=settings if settings is not None else {},
            description=description if description is not None else "",
            schema_version=schema_version,
        )
        profile.validate()
        return profile

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "schema_version": SCHEMA_VERSION,
            "steps": copy.deepcopy(self.steps),
            "settings": copy.deepcopy(self.settings),
        }

    def to_runtime_apps(self) -> list[dict]:
        self.validate()
        try:
            return deserialize_sequence(self.steps, strict=True)
        except (SchemaError, ConfigError) as exc:
            raise ProfileValidationError([str(exc)]) from exc


def _builtin_defaults(sequence_file: Path | None) -> dict[str, Profile]:
    profiles: dict[str, Profile] = {}
    sequence_apps: list[dict]
    if sequence_file is not None and Path(sequence_file).is_file():
        sequence_apps = load_sequence(sequence_file)
    else:
        sequence_apps = default_sequence()
    profiles["Default"] = Profile(
        name="Default",
        steps=serialize_sequence(sequence_apps),
        settings={"stop_on_failure": False},
        description="The main launch lineup.",
    )
    for name, steps in BUILTIN_PROFILE_STEPS.items():
        profiles[name] = Profile(
            name=name,
            steps=copy.deepcopy(steps),
            settings={"stop_on_failure": False},
            description=f"Built-in {name} profile.",
        )
    profiles["Dev"].settings = {"stop_on_failure": True}
    return profiles


def _strip_defaults(profiles: dict[str, Profile]) -> dict[str, Profile]:
    """Validate every seeded profile, dropping anything invalid."""

    valid: dict[str, Profile] = {}
    for name, profile in profiles.items():
        try:
            profile.validate()
        except ProfileValidationError:
            continue
        valid[name] = profile
    return valid


class ProfileStore:
    """Read, write and switch profiles on disk."""

    def __init__(
        self,
        base_dir: Path | None = None,
        sequence_path: Path | None = None,
    ):
        self.base_dir = Path(base_dir) if base_dir is not None else profiles_dir()
        self.sequence_path = (
            Path(sequence_path) if sequence_path is not None else default_sequence_path()
        )

    # ------------------------------------------------------------------
    # File discovery
    # ------------------------------------------------------------------

    def _profile_files(self) -> list[Path]:
        if not self.base_dir.is_dir():
            return []
        files: list[Path] = []
        for pattern in ("*.json", "*.yaml", "*.yml"):
            for path in sorted(self.base_dir.glob(pattern)):
                if path.name.startswith(("_", ".")):
                    continue
                if path.name == ACTIVE_MARKER:
                    continue
                files.append(path)
        return files

    def _target_path(self, name: str) -> Path:
        return self.base_dir / _profile_filename(name)

    def _find_file(self, name: str) -> Path | None:
        exact = self._target_path(name)
        if exact.is_file():
            return exact
        lowered = name.casefold()
        for path in self._profile_files():
            try:
                raw = load_config_file(path)
            except (ConfigError, OSError, ValueError):
                continue
            if isinstance(raw, dict) and str(raw.get("name", "")).casefold() == lowered:
                return path
            if path.stem.casefold() == lowered:
                return path
        return None

    def _read_profile_file(self, path: Path) -> Profile:
        try:
            raw = load_config_file(path)
        except (ConfigError, OSError, ValueError) as exc:
            raise ProfileValidationError(f"Could not read profile file {path.name}: {exc}") from exc
        try:
            return Profile.from_dict(raw, fallback_name=path.stem)
        except ProfileValidationError as exc:
            raise ProfileValidationError(
                [f"{path.name}: {message}" for message in exc.errors]
            ) from exc

    def _raw_names(self) -> list[str]:
        names: list[str] = []
        for path in self._profile_files():
            try:
                profile = self._read_profile_file(path)
            except ProfileValidationError:
                continue
            if profile.name not in names:
                names.append(profile.name)
        return names

    # ------------------------------------------------------------------
    # Public profile API
    # ------------------------------------------------------------------

    def ensure_defaults(self) -> None:
        """Seed the built-in profiles when they do not exist yet."""

        self.base_dir.mkdir(parents=True, exist_ok=True)
        defaults = _strip_defaults(_builtin_defaults(self.sequence_path))
        for name in DEFAULT_PROFILE_NAMES:
            profile = defaults.get(name)
            if profile is None:
                continue
            target = self._target_path(name)
            if target.is_file():
                try:
                    existing = self._read_profile_file(target)
                except ProfileValidationError:
                    backup_corrupt(target)
                    self._write_profile(profile)
                    continue
                if existing.name == name:
                    continue
                # A file for another profile lives at this path; never
                # overwrite it. The name lookup covers renamed files.
                if self._find_file(name) is not None:
                    continue
                continue
            self._write_profile(profile)
        self._ensure_active_marker()

    def _ensure_active_marker(self) -> None:
        marker = self.base_dir / ACTIVE_MARKER
        active: str | None = None
        if marker.is_file():
            try:
                raw = json.loads(marker.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("active_profile"), str):
                    active = raw["active_profile"]
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                active = None
        names = self._raw_names()
        if not names:
            return
        if active is None or active not in names:
            fallback = "Default" if "Default" in names else names[0]
            self._write_active_marker(fallback)

    def _write_active_marker(self, name: str) -> None:
        atomic_write_json(self.base_dir / ACTIVE_MARKER, {"active_profile": name})

    def _write_profile(self, profile: Profile) -> None:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self._target_path(profile.name), profile.to_dict())

    def list_profiles(self) -> list[str]:
        self.ensure_defaults()
        names = self._raw_names()
        order = {name: index for index, name in enumerate(DEFAULT_PROFILE_NAMES)}
        return sorted(names, key=lambda name: (order.get(name, len(order)), name.casefold()))

    def load_profile(self, name: str) -> Profile:
        _validate_profile_name(name)
        path = self._find_file(name)
        if path is None:
            raise ProfileError(f"Unknown profile '{name}'")
        return self._read_profile_file(path)

    def save_profile(self, profile: Profile) -> None:
        profile.validate()
        self._write_profile(profile)

    def delete_profile(self, name: str) -> None:
        _validate_profile_name(name)
        path = self._find_file(name)
        if path is None:
            raise ProfileError(f"Unknown profile '{name}'")
        existing = self._read_profile_file(path)
        if existing.name == self.get_active_profile():
            raise ProfileError(f"Cannot delete the active profile '{name}'")
        remaining = [item for item in self._raw_names() if item != existing.name]
        if not remaining:
            raise ProfileError("Cannot delete the last profile")
        path.unlink()

    def get_active_profile(self) -> str:
        self.ensure_defaults()
        marker = self.base_dir / ACTIVE_MARKER
        names = self._raw_names()
        if not names:
            return "Default"
        if marker.is_file():
            try:
                raw = json.loads(marker.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                raw = None
            if isinstance(raw, dict):
                candidate = raw.get("active_profile")
                if isinstance(candidate, str) and candidate in names:
                    return candidate
        return "Default" if "Default" in names else names[0]

    def set_active_profile(self, name: str) -> None:
        _validate_profile_name(name)
        # Raises ProfileError when the profile does not exist.
        self.load_profile(name)
        self._write_active_marker(name)

    def switch_profile(self, name: str) -> list[dict]:
        """Make ``name`` active, persist its steps and return runtime apps."""

        self.ensure_defaults()
        profile = self.load_profile(name)
        apps = profile.to_runtime_apps()
        error = save_sequence(apps, self.sequence_path)
        if error:
            raise ProfileError(f"Could not save the active sequence: {error}")
        self._write_active_marker(profile.name)
        return apps

    # ------------------------------------------------------------------
    # Import / export
    # ------------------------------------------------------------------

    def export_bundle(
        self,
        path: Path,
        *,
        profiles: list[str] | None = None,
        include_sequence: bool = True,
        settings: dict[str, Any] | None = None,
    ) -> Path:
        self.ensure_defaults()
        target = Path(path)
        selected = list(profiles) if profiles is not None else self.list_profiles()
        exported: dict[str, dict[str, Any]] = {}
        for name in selected:
            profile = self.load_profile(name)
            payload = profile.to_dict()
            payload.pop("name", None)
            payload["name"] = profile.name
            exported[profile.name] = payload
        bundle: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "exported_by": PROFILES_FORMAT,
            "active_profile": self.get_active_profile(),
            "profiles": exported,
            "settings": copy.deepcopy(settings) if isinstance(settings, dict) else {},
        }
        if include_sequence and self.sequence_path.is_file():
            try:
                sequence_apps = load_sequence(self.sequence_path)
                bundle["sequence"] = serialize_sequence(sequence_apps)
            except (OSError, ConfigError, SchemaError):
                pass
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            save_config_file(target, bundle)
        except (ConfigError, OSError) as exc:
            raise ProfileValidationError(f"Could not export profiles to {target}: {exc}") from exc
        return target

    def import_bundle(self, path: Path, *, overwrite: bool = False) -> ImportResult:
        source = Path(path)
        if not source.is_file():
            raise ProfileValidationError(f"Import file not found: {source}")
        try:
            raw = load_config_file(source)
        except (ConfigError, OSError, ValueError) as exc:
            raise ProfileValidationError(f"Could not read import file {source}: {exc}") from exc
        migrated = migrate_payload(raw)
        bundle = validate_bundle(migrated)

        existing = set(self._raw_names())
        conflicts = [name for name in bundle["profiles"] if name in existing]
        if conflicts and not overwrite:
            raise ProfileValidationError(
                [
                    f"Profile '{name}' already exists (use overwrite to replace it)"
                    for name in conflicts
                ]
            )

        profiles: dict[str, Profile] = {}
        for name, payload in bundle["profiles"].items():
            profile = Profile.from_dict(payload, fallback_name=name)
            profiles[name] = profile

        for profile in profiles.values():
            self._write_profile(profile)

        active = bundle.get("active_profile")
        if active and active in profiles:
            self._write_active_marker(active)
        return ImportResult(imported=list(profiles), active_profile=active)


# ----------------------------------------------------------------------
# Bundle migration, validation and module-level helpers
# ----------------------------------------------------------------------


def migrate_payload(data: Any) -> dict[str, Any]:
    """Migrate legacy profile payloads to the current bundle schema."""

    if isinstance(data, list):
        return {
            "schema_version": SCHEMA_VERSION,
            "exported_by": PROFILES_FORMAT,
            "active_profile": "Default",
            "profiles": {"Default": {"name": "Default", "steps": copy.deepcopy(data)}},
            "settings": {},
        }
    if not isinstance(data, dict):
        raise ProfileValidationError("Profile bundle must be a JSON/YAML object or list of steps")

    raw_version = data.get("schema_version", 0)
    if isinstance(raw_version, bool) or not isinstance(raw_version, int) or raw_version < 0:
        raise ProfileValidationError("schema_version must be a non-negative integer")
    if raw_version > SCHEMA_VERSION:
        raise ProfileValidationError(
            f"Unsupported schema_version {raw_version}; this version supports {SCHEMA_VERSION}"
        )

    if "profiles" not in data:
        if "steps" in data or "sequence" in data:
            name = data.get("name") or data.get("profile") or "Imported"
            if not isinstance(name, str) or not name.strip():
                raise ProfileValidationError("Single-profile payload needs a valid name")
            steps = data.get("steps")
            if steps is None:
                steps = data.get("sequence", [])
            profile = {
                "name": name,
                "steps": copy.deepcopy(steps),
                "settings": copy.deepcopy(data.get("settings", {})),
                "description": data.get("description", ""),
            }
            return {
                "schema_version": SCHEMA_VERSION,
                "exported_by": PROFILES_FORMAT,
                "active_profile": name,
                "profiles": {name: profile},
                "settings": {},
            }
        raise ProfileValidationError(
            "Unrecognized profile bundle: expected 'profiles' or a single profile with 'steps'"
        )

    raw_profiles = data.get("profiles")
    profiles: dict[str, Any] = {}
    if isinstance(raw_profiles, list):
        for item in raw_profiles:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                raise ProfileValidationError("Each profile in a list needs a name")
            profiles[item["name"]] = copy.deepcopy(item)
    elif isinstance(raw_profiles, dict):
        for key, item in raw_profiles.items():
            if not isinstance(key, str) or not key.strip():
                raise ProfileValidationError("Profile names must be non-empty text")
            if isinstance(item, list):
                profiles[key] = {"name": key, "steps": copy.deepcopy(item), "settings": {}}
            elif isinstance(item, dict):
                entry = copy.deepcopy(item)
                entry.setdefault("name", key)
                if "steps" not in entry and isinstance(entry.get("sequence"), list):
                    entry["steps"] = entry.pop("sequence")
                entry.setdefault("steps", [])
                entry.setdefault("settings", {})
                profiles[key] = entry
            else:
                raise ProfileValidationError(f"Profile '{key}' must be an object or list of steps")
    else:
        raise ProfileValidationError("'profiles' must be an object mapping names to profiles")

    active = data.get("active_profile", data.get("active"))
    if active is None and profiles:
        active = next(iter(profiles))
    settings = data.get("settings", {})
    migrated: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "exported_by": data.get("exported_by", PROFILES_FORMAT),
        "active_profile": active,
        "profiles": profiles,
        "settings": copy.deepcopy(settings) if isinstance(settings, dict) else settings,
    }
    if "sequence" in data:
        migrated["sequence"] = copy.deepcopy(data["sequence"])
    return migrated


def validate_bundle(data: Any) -> dict[str, Any]:
    """Validate a migrated bundle and return a normalized copy."""

    if not isinstance(data, dict):
        raise ProfileValidationError("Profile bundle must be an object")
    errors: list[str] = []
    version = data.get("schema_version", SCHEMA_VERSION)
    if isinstance(version, bool) or not isinstance(version, int) or version != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION}")

    raw_profiles = data.get("profiles")
    normalized_profiles: dict[str, dict[str, Any]] = {}
    if not isinstance(raw_profiles, dict) or not raw_profiles:
        errors.append("profiles must be a non-empty object mapping names to profiles")
        raw_profiles = {}

    for key, payload in raw_profiles.items():
        if not isinstance(key, str) or not key.strip():
            errors.append("profile names must be non-empty text")
            continue
        try:
            _validate_profile_name(key, "profiles")
        except ProfileValidationError as exc:
            errors.extend(exc.errors)
            continue
        if not isinstance(payload, dict):
            errors.append(f"profiles.{key}: profile must be an object")
            continue
        try:
            profile = Profile.from_dict(payload, fallback_name=key)
            if profile.name != key:
                errors.append(
                    f"profiles.{key}: profile name '{profile.name}' does not match its key"
                )
            else:
                normalized_profiles[key] = profile.to_dict()
        except ProfileValidationError as exc:
            errors.extend(f"profiles.{key}: {message}" for message in exc.errors)

    active = data.get("active_profile")
    if active is not None:
        if not isinstance(active, str) or not active.strip():
            errors.append("active_profile must be a non-empty string or null")
        elif active not in normalized_profiles and active not in raw_profiles:
            errors.append(f"active_profile '{active}' is not one of the profiles in the bundle")

    settings = data.get("settings", {})
    if settings is not None and not isinstance(settings, dict):
        errors.append("settings must be an object")

    if "sequence" in data and data["sequence"] is not None:
        try:
            deserialize_sequence(data["sequence"], strict=True)
        except (SchemaError, ConfigError) as exc:
            errors.append(f"sequence: {exc}")

    if errors:
        raise ProfileValidationError(errors)

    normalized: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "exported_by": data.get("exported_by", PROFILES_FORMAT),
        "active_profile": active,
        "profiles": normalized_profiles,
        "settings": copy.deepcopy(settings) if isinstance(settings, dict) else {},
    }
    if "sequence" in data and data["sequence"] is not None:
        normalized["sequence"] = copy.deepcopy(data["sequence"])
    return normalized


def export_bundle(
    path: Path,
    *,
    profiles: list[str] | None = None,
    include_sequence: bool = True,
    settings: dict[str, Any] | None = None,
    store: ProfileStore | None = None,
) -> Path:
    """Module-level convenience wrapper around :meth:`ProfileStore.export_bundle`."""

    active_store = store if store is not None else ProfileStore()
    return active_store.export_bundle(
        path,
        profiles=profiles,
        include_sequence=include_sequence,
        settings=settings,
    )


def import_bundle(
    path: Path,
    *,
    overwrite: bool = False,
    store: ProfileStore | None = None,
) -> ImportResult:
    """Module-level convenience wrapper around :meth:`ProfileStore.import_bundle`."""

    active_store = store if store is not None else ProfileStore()
    return active_store.import_bundle(path, overwrite=overwrite)


__all__ = [
    "ACTIVE_MARKER",
    "BUILTIN_PROFILE_STEPS",
    "DEFAULT_PROFILE_NAMES",
    "PROFILES_FORMAT",
    "SCHEMA_VERSION",
    "ImportResult",
    "Profile",
    "ProfileError",
    "ProfileStore",
    "ProfileValidationError",
    "export_bundle",
    "import_bundle",
    "migrate_payload",
    "validate_bundle",
]
