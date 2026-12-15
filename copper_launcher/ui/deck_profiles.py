"""Profile selector, profile import/export dialog and telemetry badge bridge."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..config.profiles import (
    ImportResult,
    ProfileError,
    ProfileStore,
    ProfileValidationError,
)
from ..core.monitor import TelemetryMonitor
from .theme import polish


class ProfileSelector(QWidget):
    """Profile dropdown that emits ``profile_changed`` on user selection."""

    profile_changed = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._profiles: list[str] = []
        self._active = ""
        self._updating = False
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.label = QLabel("PROFILE")
        self.label.setObjectName("profileLabel")
        self.combo = QComboBox()
        self.combo.setMinimumWidth(140)
        self.combo.setAccessibleName("Active profile")
        self.combo.setAccessibleDescription("Choose the active launcher profile")
        self.combo.setToolTip("Switch the active launcher profile")
        self.combo.currentTextChanged.connect(self._on_text_changed)
        layout.addWidget(self.label)
        layout.addWidget(self.combo)

    def set_profiles(self, names: list[str], active: str) -> None:
        self._updating = True
        try:
            self._profiles = [str(name) for name in names]
            self.combo.clear()
            for name in self._profiles:
                self.combo.addItem(name)
            if not self._profiles:
                self._active = ""
                self.combo.setEnabled(False)
                return
            self.combo.setEnabled(True)
            target = active if active in self._profiles else self._profiles[0]
            index = self._profiles.index(target)
            self.combo.setCurrentIndex(index)
            self._active = target
        finally:
            self._updating = False

    def profiles(self) -> list[str]:
        return list(self._profiles)

    def set_current(self, name: str) -> None:
        if name not in self._profiles:
            return
        self._updating = True
        try:
            self.combo.setCurrentIndex(self._profiles.index(name))
            self._active = name
        finally:
            self._updating = False

    def current_profile(self) -> str:
        if not self._profiles:
            return ""
        return self.combo.currentText()

    def _on_text_changed(self, text: str) -> None:
        if self._updating or not text or text == self._active:
            return
        self._active = text
        self.profile_changed.emit(text)


class ProfileImportExportDialog(QDialog):
    """Dialog with human-readable error feedback for profile bundles."""

    exported = Signal(str)
    profiles_imported = Signal(list)
    import_failed = Signal(list)

    def __init__(self, store: ProfileStore | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store if store is not None else ProfileStore()
        self.setWindowTitle("Import / Export Profiles")
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        title = QLabel("PROFILE BUNDLES")
        title.setObjectName("deckLabel")
        layout.addWidget(title)

        hint = QLabel(
            "Export every profile to one JSON or YAML file, or import a validated bundle."
        )
        hint.setObjectName("subtitleLabel")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        path_row = QHBoxLayout()
        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText("/path/to/profiles.json")
        self.browse_export_button = QPushButton("Export as...")
        self.browse_export_button.clicked.connect(self._choose_export_path)
        self.browse_import_button = QPushButton("Choose file...")
        self.browse_import_button.clicked.connect(self._choose_import_path)
        path_row.addWidget(self.path_edit, stretch=1)
        path_row.addWidget(self.browse_export_button)
        path_row.addWidget(self.browse_import_button)
        layout.addLayout(path_row)

        option_row = QHBoxLayout()
        self.overwrite_check = QCheckBox("Overwrite existing profiles on import")
        option_row.addWidget(self.overwrite_check)
        option_row.addStretch(1)
        layout.addLayout(option_row)

        action_row = QHBoxLayout()
        self.export_button = QPushButton("Export profiles")
        self.import_button = QPushButton("Import profiles")
        self.close_button = QPushButton("Close")
        self.export_button.clicked.connect(self._on_export_clicked)
        self.import_button.clicked.connect(self._on_import_clicked)
        self.close_button.clicked.connect(self.reject)
        action_row.addWidget(self.export_button)
        action_row.addWidget(self.import_button)
        action_row.addStretch(1)
        action_row.addWidget(self.close_button)
        layout.addLayout(action_row)

        self.feedback = QLabel("")
        self.feedback.setObjectName("profileFeedback")
        self.feedback.setWordWrap(True)
        self.feedback.setVisible(False)
        layout.addWidget(self.feedback)

    # -- feedback ------------------------------------------------------

    def set_feedback(self, text: str, *, error: bool = False) -> None:
        self.feedback.setText(text)
        self.feedback.setVisible(bool(text))
        polish(self.feedback, "tone", "error" if error else "ok")
        self.feedback.setToolTip(text)

    # -- direct API (also used by headless tests) ----------------------

    def export_to(self, path: str | Path) -> Path | None:
        target = str(path).strip()
        if not target:
            self.set_feedback("Choose a file path before exporting.", error=True)
            return None
        try:
            written = self.store.export_bundle(Path(target).expanduser())
        except (ProfileError, OSError, ValueError) as exc:
            self.set_feedback(self._format_error(exc), error=True)
            return None
        self.path_edit.setText(str(written))
        self.set_feedback(f"Exported profiles to {written}.", error=False)
        self.exported.emit(str(written))
        return written

    def import_from(
        self, path: str | Path, *, overwrite: bool | None = None
    ) -> ImportResult | None:
        target = str(path).strip()
        if not target:
            self.set_feedback("Choose a file path before importing.", error=True)
            return None
        replace = self.overwrite_check.isChecked() if overwrite is None else overwrite
        try:
            result = self.store.import_bundle(Path(target).expanduser(), overwrite=replace)
        except ProfileValidationError as exc:
            self.set_feedback(self._format_error(exc), error=True)
            self.import_failed.emit(list(exc.errors))
            return None
        except (ProfileError, OSError, ValueError) as exc:
            self.set_feedback(self._format_error(exc), error=True)
            self.import_failed.emit([str(exc)])
            return None
        self.set_feedback(
            "Imported profiles: " + (", ".join(result.imported) or "(none)") + ".",
            error=False,
        )
        self.profiles_imported.emit(list(result.imported))
        return result

    @staticmethod
    def _format_error(exc: Exception) -> str:
        if isinstance(exc, ProfileValidationError):
            if len(exc.errors) == 1:
                return exc.errors[0]
            return "\n".join(f"• {message}" for message in exc.errors)
        return str(exc)

    # -- button handlers ----------------------------------------------

    def _on_export_clicked(self) -> None:
        path = self.path_edit.text().strip()
        if not path:
            path = self._choose_export_path()
        if path:
            self.export_to(path)

    def _on_import_clicked(self) -> None:
        path = self.path_edit.text().strip()
        if not path:
            path = self._choose_import_path()
        if path:
            self.import_from(path)

    def _choose_export_path(self) -> str:
        path, _selected = QFileDialog.getSaveFileName(
            self,
            "Export profiles",
            self.path_edit.text() or "copper-launcher-profiles.json",
            "JSON files (*.json);;YAML files (*.yaml *.yml)",
        )
        if path:
            self.path_edit.setText(path)
        return path

    def _choose_import_path(self) -> str:
        path, _selected = QFileDialog.getOpenFileName(
            self,
            "Import profiles",
            self.path_edit.text(),
            "Profile bundles (*.json *.yaml *.yml);;All files (*)",
        )
        if path:
            self.path_edit.setText(path)
        return path


class TelemetryBadgeController(QObject):
    """Bridge the background :class:`TelemetryMonitor` to Qt signals.

    Samples are delivered from a background thread.  ``sample_ready`` is a Qt
    signal, so connections to GUI slots are queued safely on the GUI thread.
    """

    sample_ready = Signal(str, object)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        proc_factory=None,
        runner=None,
    ):
        super().__init__(parent)
        self._last_samples: dict[str, dict] = {}
        kwargs: dict = {"on_sample": self._relay}
        if proc_factory is not None:
            kwargs["proc_factory"] = proc_factory
        if runner is not None:
            kwargs["runner"] = runner
        self.monitor = TelemetryMonitor(**kwargs)

    def _relay(self, key: str, sample: dict) -> None:
        self._last_samples[key] = sample
        self.sample_ready.emit(key, sample)

    def configure(self, apps: list[dict]) -> None:
        self.monitor.configure(apps)

    def start(self) -> None:
        self.monitor.start()

    def stop(self, timeout: float = 2.0) -> None:
        self.monitor.stop(timeout=timeout)

    def set_pid(self, key: str, pid: int | None) -> None:
        self.monitor.set_pid(key, pid)

    def poll_once(self, key: str) -> dict | None:
        return self.monitor.poll_once(key)

    def last_sample(self, key: str) -> dict | None:
        return self._last_samples.get(key)

    def is_running(self) -> bool:
        return self.monitor.is_running


__all__ = [
    "ProfileImportExportDialog",
    "ProfileSelector",
    "TelemetryBadgeController",
]
