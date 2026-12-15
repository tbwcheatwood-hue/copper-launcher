"""Mutable launcher state shared by the UI, engine and future IPC/tray layers."""

from __future__ import annotations

import json
from pathlib import Path

from ..config.constants import LAUNCH_GAP_SEC
from ..config.profiles import ProfileStore
from ..config.resolvers import clear_resolved_cache
from ..config.store import atomic_write_json, load_sequence, save_sequence


class LauncherState:
    """Holds the live sequence and related settings for one app instance."""

    def __init__(
        self,
        apps: list[dict] | None = None,
        *,
        sequence_path: Path | None = None,
        stop_on_failure: bool = False,
        launch_gap_sec: float = LAUNCH_GAP_SEC,
        autoload: bool = True,
    ):
        self.sequence_path = Path(sequence_path) if sequence_path is not None else None
        self.warnings: list[str] = []
        if apps is not None:
            self.apps: list[dict] = list(apps)
        elif autoload:
            self.apps = load_sequence(self.path(), on_warning=self.warnings.append)
        else:
            self.apps = []
        self.stop_on_failure = stop_on_failure
        self.launch_gap_sec = launch_gap_sec
        self.minimize_to_tray = False
        self.notifications = True
        self.pinned: list[str] = ["launch", "recheck"]
        self._profile_store: ProfileStore | None = None
        self._load_settings()

    def path(self) -> Path:
        from ..config.paths import sequence_path

        return self.sequence_path if self.sequence_path is not None else sequence_path()

    def save(self) -> str | None:
        return save_sequence(self.apps, self.path())

    def _settings_path(self) -> Path:
        return self.path().parent / "settings.json"

    def _load_settings(self) -> None:
        path = self._settings_path()
        if not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            return
        if isinstance(data, dict) and isinstance(data.get("notifications"), bool):
            self.notifications = data["notifications"]

    def set_notifications(self, enabled: bool) -> str | None:
        self.notifications = bool(enabled)
        path = self._settings_path()
        data: dict = {}
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, UnicodeDecodeError):
                loaded = None
            if isinstance(loaded, dict):
                data = dict(loaded)
        data["notifications"] = self.notifications
        try:
            atomic_write_json(path, data)
        except OSError as exc:
            return str(exc)
        return None

    def reload(self) -> None:
        self.warnings.clear()
        loaded = load_sequence(self.path(), on_warning=self.warnings.append)
        self.apps[:] = loaded
        clear_resolved_cache()

    def replace(self, apps: list[dict]) -> None:
        self.apps[:] = list(apps)
        clear_resolved_cache()

    def remove(self, index: int) -> dict | None:
        if not (0 <= index < len(self.apps)):
            return None
        removed = self.apps.pop(index)
        clear_resolved_cache(removed.get("key"))
        return removed

    def clear_cache(self) -> None:
        clear_resolved_cache()

    # ------------------------------------------------------------------
    # Profiles
    # ------------------------------------------------------------------

    def profile_store(self) -> ProfileStore:
        """Return the profile store for this state, seeding defaults lazily."""

        if self._profile_store is None:
            if self.sequence_path is not None:
                sequence_file = self.path()
                store = ProfileStore(
                    base_dir=sequence_file.parent / "profiles",
                    sequence_path=sequence_file,
                )
            else:
                store = ProfileStore()
            store.ensure_defaults()
            self._profile_store = store
        return self._profile_store

    def list_profiles(self) -> list[str]:
        return self.profile_store().list_profiles()

    def active_profile(self) -> str:
        return self.profile_store().get_active_profile()

    def switch_profile(self, name: str) -> list[dict]:
        """Hot-switch to another profile, update apps and persist the sequence."""

        store = self.profile_store()
        apps = store.switch_profile(name)
        self.apps[:] = apps
        clear_resolved_cache()
        return list(self.apps)
