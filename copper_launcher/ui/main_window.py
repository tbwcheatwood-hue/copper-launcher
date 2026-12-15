"""Main Copper Launcher window."""

from __future__ import annotations

import os
import time
from pathlib import Path

import psutil
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..config.constants import (
    CHECKING,
    FAILED,
    LAUNCHING,
    TELEMETRY_INTERVAL_MS,
    VERIFIED,
)
from ..config.paths import asset_path
from ..core.check_worker import SystemCheckWorker
from ..core.monitor import format_telemetry
from ..core.ownership import OwnedProcess, ProcessOwnership
from ..core.process import ProcessManager, terminate_process_group
from ..core.runner import TaskRunner
from ..core.sequence_worker import LaunchWorker
from ..core.state import LauncherState
from .deck import AppCard
from .deck_profiles import (
    ProfileImportExportDialog,
    ProfileSelector,
    TelemetryBadgeController,
)
from .sequence_editor import SequenceDialog
from .sequence_log import SequenceLogPanel
from .theme import STYLESHEET, polish
from .widgets import DetentToggle, GlowSwitch, Sparkle, UtilityKeycap


class _StopNotifier(QObject):
    finished = Signal(object)


class CopperLauncher(QWidget):
    def __init__(self, state: LauncherState | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.state = state if state is not None else LauncherState()
        self.ownership = ProcessOwnership()
        self.process_manager = ProcessManager(ownership=self.ownership)
        self.setObjectName("root")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setWindowTitle("Copper Launcher")
        icon_path = asset_path("copper-launcher.svg")
        if icon_path.is_file():
            self.setWindowIcon(QIcon(str(icon_path)))
        self.setMinimumSize(1100, 900)
        self.resize(1280, 1180)
        self.setStyleSheet(STYLESHEET)

        self._check: SystemCheckWorker | None = None
        self._launch: LaunchWorker | None = None
        self._closing = False
        self._force_close = False
        self._busy = False
        self._undo_available = False
        self._shortcut_actions: dict[str, QAction] = {}
        self.cards: list[AppCard] = []
        self._active_log_key: str | None = None
        self._pending_restart: int | None = None
        self._stop_notifier = _StopNotifier(self)
        self._stop_notifier.finished.connect(self._on_stop_finished)
        self._tasks = TaskRunner()

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        header = QFrame()
        header.setObjectName("headerCard")
        header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(16, 14, 16, 14)
        header_layout.setSpacing(12)
        header_layout.addWidget(Sparkle(icon_path))

        titles = QVBoxLayout()
        titles.setSpacing(0)
        title = QLabel("Copper Launcher")
        title.setObjectName("titleLabel")
        subtitle = QLabel("Post-startup check and sequential launch")
        subtitle.setObjectName("subtitleLabel")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        header_layout.addLayout(titles)
        header_layout.addStretch(1)

        self.badge = QLabel("Ready")
        self.badge.setObjectName("headerBadge")
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.setMinimumWidth(120)
        header_layout.addWidget(self.badge)
        root.addWidget(header)

        deck = QFrame()
        deck.setObjectName("deckCard")
        deck.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        deck_layout = QVBoxLayout(deck)
        deck_layout.setContentsMargins(14, 12, 14, 14)
        deck_layout.setSpacing(10)
        deck_label = QLabel("CONTROL DECK")
        deck_label.setObjectName("deckLabel")
        deck_layout.addWidget(deck_label)

        tool_row = QHBoxLayout()
        tool_row.setSpacing(8)
        self.recheck_button = UtilityKeycap("Re-check", "R")
        self.recheck_button.clicked.connect(lambda: self.recheck(refresh=True, announce=True))
        self.sequence_button = UtilityKeycap("Sequence", "S")
        self.sequence_button.clicked.connect(self.edit_sequence)
        self.dry_run_button = UtilityKeycap("Dry run", "D")
        self.dry_run_button.clicked.connect(self.run_dry_run)
        self.undo_button = UtilityKeycap("Undo run", "U")
        self.undo_button.setToolTip("Stop the programs started in the last run")
        self.undo_button.clicked.connect(self.undo_last_run)
        self.profile_selector = ProfileSelector()
        self.profile_selector.profile_changed.connect(self._on_profile_selected)
        self.profiles_button = UtilityKeycap("Profiles", "P")
        self.profiles_button.clicked.connect(self.edit_profiles)
        tool_row.addWidget(self.recheck_button)
        tool_row.addWidget(self.sequence_button)
        tool_row.addWidget(self.dry_run_button)
        tool_row.addWidget(self.profile_selector)
        tool_row.addWidget(self.profiles_button)
        tool_row.addStretch(1)
        self.telemetry_toggle = DetentToggle("Telemetry", checked=True, led="sage")
        self.halt_toggle = DetentToggle(
            "Halt on fail", checked=self.state.stop_on_failure, led="violet"
        )
        self.log_latch = DetentToggle("Terminal", checked=True, led="sage")
        self.telemetry_toggle.toggled.connect(self._on_telemetry_latch)
        self.halt_toggle.toggled.connect(self._on_halt_latch)
        self.log_latch.toggled.connect(self._on_log_latch)
        tool_row.addWidget(self.telemetry_toggle)
        tool_row.addWidget(self.halt_toggle)
        tool_row.addWidget(self.log_latch)
        deck_layout.addLayout(tool_row)

        self.launch_button = GlowSwitch("Launch Sequence")
        self.launch_button.clicked.connect(self.start_sequence)
        launch_row = QHBoxLayout()
        launch_row.addWidget(self.launch_button)
        launch_row.addStretch(1)
        launch_row.addWidget(self.undo_button, alignment=Qt.AlignmentFlag.AlignVCenter)
        deck_layout.addLayout(launch_row)
        root.addWidget(deck)

        telemetry = QFrame()
        telemetry.setObjectName("telemetryCard")
        telemetry.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        telemetry_row = QHBoxLayout(telemetry)
        telemetry_row.setContentsMargins(12, 8, 12, 8)
        telemetry_row.setSpacing(8)
        self.cpu_pill = self._make_pill("CPU —")
        self.fan_pill = self._make_pill("Fan —")
        polish(self.fan_pill, "tone", "patina")
        self.ram_pill = self._make_pill("RAM —")
        self.gpu_pill = self._make_pill("GPU —")
        telemetry_row.addWidget(self.cpu_pill)
        telemetry_row.addWidget(self.fan_pill)
        telemetry_row.addWidget(self.ram_pill)
        telemetry_row.addWidget(self.gpu_pill)
        self.port_pills: dict[str, QLabel] = {}
        self._telemetry_layout = telemetry_row
        telemetry_row.addStretch(1)
        self._rebuild_port_pills()
        root.addWidget(telemetry)

        progress_row = QHBoxLayout()
        progress_row.setSpacing(10)
        self.step_label = QLabel("Idle")
        self.step_label.setObjectName("stepLabel")
        self.progress = QProgressBar()
        self.progress.setRange(0, len(self.state.apps))
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        progress_row.addWidget(self.step_label)
        progress_row.addWidget(self.progress, stretch=1)
        root.addLayout(progress_row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        host = QWidget()
        host.setObjectName("cardHost")
        host_layout = QVBoxLayout(host)
        host_layout.setContentsMargins(0, 0, 2, 0)
        host_layout.setSpacing(10)
        self._host_layout = host_layout
        self._rebuild_cards()
        scroll.setWidget(host)
        scroll.viewport().setAutoFillBackground(False)
        self.scroll = scroll
        root.addWidget(scroll, stretch=1)

        log_frame = QFrame()
        log_frame.setObjectName("logFrame")
        log_frame.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        log_layout = QVBoxLayout(log_frame)
        log_layout.setContentsMargins(12, 8, 12, 10)
        log_layout.setSpacing(6)
        log_caption = QLabel("TERMINAL")
        log_caption.setObjectName("logCaption")
        log_layout.addWidget(log_caption)
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("logView")
        self.log_view.setReadOnly(True)
        self.log_view.setFixedHeight(112)
        self.log_view.setMaximumBlockCount(1500)
        self.log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.log_view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        log_layout.addWidget(self.log_view)
        self.log_panel = SequenceLogPanel()
        self.log_panel.setMaximumHeight(240)
        self.log_panel.start_requested.connect(self.start_step)
        self.log_panel.stop_requested.connect(self.stop_step)
        self.log_panel.restart_requested.connect(self.restart_step)
        log_layout.addWidget(self.log_panel)
        root.addWidget(log_frame)

        for warning in self.state.warnings:
            self.append_log(warning)

        self.telemetry_badges = TelemetryBadgeController(self)
        self.telemetry_badges.sample_ready.connect(self._on_telemetry_sample)
        self._configure_telemetry()
        self._rebuild_step_logs()
        self._refresh_profiles()

        self._timer = QTimer(self)
        self._timer.setInterval(TELEMETRY_INTERVAL_MS)
        self._timer.timeout.connect(lambda: self.recheck(refresh=False, announce=False))
        self._timer.start()
        self._install_shortcuts()
        self._refresh_undo_button()

    def _install_shortcuts(self) -> None:
        bindings = (
            ("R", self.recheck_button, lambda: self.recheck(refresh=True, announce=True)),
            ("S", self.sequence_button, self.edit_sequence),
            ("D", self.dry_run_button, self.run_dry_run),
            ("P", self.profiles_button, self.edit_profiles),
            ("U", self.undo_button, self.undo_last_run),
        )
        for letter, button, callback in bindings:
            action = QAction(self)
            action.setShortcut(QKeySequence(letter))
            action.triggered.connect(self._shortcut_handler(button, callback))
            self.addAction(action)
            self._shortcut_actions[letter] = action

    @staticmethod
    def _shortcut_handler(button, callback):
        def run() -> None:
            if button.isEnabled():
                callback()

        return run

    def _refresh_undo_button(self) -> None:
        try:
            self._undo_available = self.ownership.has_undoable()
        except Exception:  # noqa: BLE001 - undo state must not break the deck
            self._undo_available = False
        self.undo_button.setEnabled(self._undo_available and not self._busy)

    def _on_telemetry_latch(self, engaged: bool) -> None:
        if engaged:
            if not self._timer.isActive():
                self._timer.start()
            self.recheck(refresh=False, announce=False)
        else:
            self._timer.stop()

    def _on_halt_latch(self, engaged: bool) -> None:
        self.state.stop_on_failure = engaged
        self.append_log("Halt on failure is " + ("engaged." if engaged else "released."))

    def _on_log_latch(self, engaged: bool) -> None:
        self.log_view.setVisible(engaged)
        self.log_panel.setVisible(engaged)

    def _make_pill(self, text: str) -> QLabel:
        pill = QLabel(text)
        pill.setObjectName("pill")
        pill.setProperty("hot", "false")
        return pill

    def append_log(self, message: str) -> None:
        if self._closing:
            return
        stamp = time.strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"[{stamp}] {message}")
        key = self._route_log_step(message)
        if key and (
            self._busy
            or message.startswith("[dry-run]")
            or message.startswith("--- ")
        ):
            self.log_panel.append_log(key, f"[{stamp}] {message}")

    def _route_log_step(self, message: str) -> str | None:
        stripped = message.strip()
        if stripped.startswith("--- ") and stripped.endswith(" ---"):
            name = stripped[4:-4]
            for app in self.state.apps:
                if app.get("name") == name:
                    self._active_log_key = app.get("key")
                    break
        elif stripped.startswith("[dry-run] "):
            rest = stripped[len("[dry-run] ") :]
            if rest.startswith(" "):
                return self._active_log_key
            candidate = rest.split(":", 1)[0].strip()
            for app in self.state.apps:
                if app.get("name") == candidate:
                    self._active_log_key = app.get("key")
                    break
        return self._active_log_key

    def _refresh_profiles(self) -> None:
        try:
            names = self.state.list_profiles()
            active = self.state.active_profile()
        except Exception as exc:  # noqa: BLE001 - profile store failures stay visible
            names = []
            active = ""
            self.append_log(f"Profiles unavailable: {exc}")
        self.profile_selector.set_profiles(names, active)

    def _on_profile_selected(self, name: str) -> None:
        if self._closing:
            return
        if self._busy:
            self.append_log("Wait for the launch to finish before switching profiles.")
            self._refresh_profiles()
            return
        try:
            self.state.switch_profile(name)
        except Exception as exc:  # noqa: BLE001
            self.append_log(f"Profile switch failed: {exc}")
            self._refresh_profiles()
            return
        self.apply_profile(name)

    def apply_profile(self, name: str | None = None) -> None:
        if self._closing:
            return
        active = name or self.state.active_profile()
        self._refresh_profiles()
        if active:
            self.profile_selector.set_current(active)
        self.rebuild_pipeline()
        self.append_log(f"Active profile: {active}.")
        self.recheck(refresh=True, announce=True)

    def edit_profiles(self) -> None:
        if self._busy:
            self.append_log("Finish the launch before importing or exporting profiles.")
            return
        try:
            store = self.state.profile_store()
        except Exception as exc:  # noqa: BLE001
            self.append_log(f"Profiles unavailable: {exc}")
            return
        dialog = ProfileImportExportDialog(store, self)
        dialog.exported.connect(lambda path: self.append_log(f"Exported profiles to {path}."))
        dialog.profiles_imported.connect(self._on_profiles_imported)
        dialog.exec()

    def _on_profiles_imported(self, names: list) -> None:
        self.append_log("Imported profiles: " + ", ".join(str(name) for name in names) + ".")
        self._refresh_profiles()
        try:
            active = self.state.active_profile()
            self.state.switch_profile(active)
        except Exception as exc:  # noqa: BLE001
            self.append_log(f"Profile refresh failed: {exc}")
            return
        if not self._busy:
            self.apply_profile(active)

    def _configure_telemetry(self) -> None:
        try:
            self.telemetry_badges.configure(self.state.apps)
            self.telemetry_badges.start()
        except Exception as exc:  # noqa: BLE001 - telemetry must not stop the deck
            self.append_log(f"Telemetry monitor error: {exc}")

    def _on_telemetry_sample(self, key: str, sample: dict) -> None:
        if self._closing or not isinstance(sample, dict):
            return
        text = sample.get("text") or format_telemetry(sample)
        for card in self.cards:
            if card.app.get("key") == key:
                card.set_telemetry(text or None)
                card.telemetry_lbl.setToolTip(str(sample.get("error") or text or ""))
                break

    def _rebuild_step_logs(self) -> None:
        self.log_panel.clear()
        for app in self.state.apps:
            self.log_panel.add_step(app["key"], app["name"])

    def _index_for_key(self, key: str) -> int | None:
        for index, app in enumerate(self.state.apps):
            if app.get("key") == key:
                return index
        return None

    def start_step(self, key: str) -> None:
        index = self._index_for_key(key)
        if index is None:
            self.append_log(f"Step '{key}' is not in the sequence.")
            return
        self.launch_one(index)

    def stop_step(self, key: str) -> None:
        index = self._index_for_key(key)
        if index is None:
            self.append_log(f"Step '{key}' is not in the sequence.")
            return
        if self._launch is not None and self._launch.isRunning() and index in self._launch.indices:
            self._launch.cancel()
            self.append_log(f"Stopping {self.state.apps[index]['name']}.")
        self._submit_stop([key], restart=False)

    def restart_step(self, key: str) -> None:
        index = self._index_for_key(key)
        if index is None:
            self.append_log(f"Step '{key}' is not in the sequence.")
            return
        if self._launch is not None and self._launch.isRunning() and index in self._launch.indices:
            self._launch.cancel()
        self.append_log(f"Restarting {self.state.apps[index]['name']}.")
        self._submit_stop([key], restart=True)

    def stop_sequence(self) -> None:
        if self._closing:
            return
        if self._launch is not None and self._launch.isRunning():
            self._launch.cancel()
            self.append_log("Stopping the launch sequence.")
        keys = [app.get("key", "") for app in self.state.apps if app.get("key")]
        if keys:
            self._submit_stop(keys, restart=False)

    def _submit_stop(self, keys: list[str], *, restart: bool) -> None:
        entries: list[tuple[str, str, dict]] = []
        for key in keys:
            if not key:
                continue
            index = self._index_for_key(key)
            if index is None:
                continue
            app = self.state.apps[index]
            entries.append(
                (
                    key,
                    str(app.get("name") or key),
                    {
                        "basenames": list(app.get("basenames") or []),
                        "cmd_contains": list(app.get("cmd_contains") or []),
                        "cmd_excludes": list(app.get("cmd_excludes") or []),
                    },
                )
            )
            pane = self.log_panel.pane(key)
            if pane is not None:
                pane.set_status("stopped")
        if not entries:
            return
        stopped_keys = [key for key, _name, _spec in entries]
        self._tasks.submit(
            self._stop_worker,
            entries,
            restart,
            on_done=self._stop_notifier.finished.emit,
            on_error=lambda exc: self._stop_notifier.finished.emit(
                {
                    "keys": stopped_keys,
                    "restart": False,
                    "messages": [f"Stop failed: {exc}"],
                }
            ),
            name="copper-stop",
        )

    def _matching_pids(self, app: dict) -> list[int]:
        basenames = {str(name) for name in (app.get("basenames") or []) if name}
        contains = [str(token) for token in (app.get("cmd_contains") or []) if token]
        excludes = [str(token) for token in (app.get("cmd_excludes") or []) if token]
        own_pid = os.getpid()
        pids: list[int] = []
        for proc in psutil.process_iter(["pid", "name", "exe", "cmdline"]):
            try:
                info = proc.info
                pid = int(info.get("pid") or proc.pid)
                if pid == own_pid:
                    continue
                name = info.get("name") or ""
                exe = info.get("exe") or ""
                cmdline = info.get("cmdline") or []
            except (psutil.Error, OSError, TypeError, ValueError):
                continue
            blob = " ".join([name, exe, *[part for part in cmdline if part]])
            if "copper_launcher" in blob:
                continue
            if any(token in blob for token in excludes):
                continue
            base = Path(exe or name).name
            if base in basenames or name in basenames or any(token in blob for token in contains):
                pids.append(pid)
        return pids

    def _stop_worker(self, entries: list[tuple[str, str, dict]], restart: bool) -> dict:
        messages: list[str] = []
        keys: list[str] = []
        for key, name, spec in entries:
            keys.append(key)
            try:
                owned = self.ownership.live_entries(key=key)
            except Exception as exc:  # noqa: BLE001 - report to the user in the log
                messages.append(f"Could not read launcher process records for {name}: {exc}")
                owned = []
            owned_pids = {entry.pid for entry in owned}
            for entry in owned:
                try:
                    stopped = terminate_process_group(entry.pid, grace_sec=3.0)
                except Exception as exc:  # noqa: BLE001 - report to the user in the log
                    messages.append(f"Could not stop {name} (pid {entry.pid}): {exc}")
                    continue
                if stopped:
                    messages.append(f"Stopped {name} (pid {entry.pid}).")
                    self.ownership.forget([entry.pid])
                else:
                    messages.append(f"{name} (pid {entry.pid}) did not stop.")
            other: list[int] = []
            try:
                other = [
                    pid for pid in self._matching_pids(spec) if pid not in owned_pids
                ]
            except Exception as exc:  # noqa: BLE001 - report to the user in the log
                messages.append(f"Could not inspect other processes for {name}: {exc}")
            if not owned and not other:
                messages.append(f"No running process found for {name}.")
            elif not owned:
                pids_text = ", ".join(str(pid) for pid in other)
                messages.append(
                    f"No launcher-owned process for {name}. Left matching pid(s) {pids_text} alone."
                )
            elif other:
                pids_text = ", ".join(str(pid) for pid in other)
                messages.append(
                    f"Left other matching process(es) for {name} alone: pid {pids_text}."
                )
        return {"keys": keys, "restart": restart, "messages": messages}

    def undo_last_run(self) -> None:
        if self._closing:
            return
        if self._busy:
            self.append_log("Wait for the launch to finish before undoing.")
            return
        entries = self.ownership.last_run_entries()
        if not entries:
            self.append_log("Nothing from the last run is still running.")
            self._refresh_undo_button()
            return
        self.append_log(f"Undoing the last run for {len(entries)} program(s).")
        self.undo_button.setEnabled(False)
        self._tasks.submit(
            self._undo_worker,
            entries,
            on_done=self._stop_notifier.finished.emit,
            on_error=lambda exc: self._stop_notifier.finished.emit(
                {"keys": [], "restart": False, "messages": [f"Undo failed: {exc}"]}
            ),
            name="copper-undo",
        )

    def _undo_worker(self, entries: list[OwnedProcess]) -> dict:
        messages: list[str] = []
        keys: list[str] = []
        for entry in reversed(entries):
            keys.append(entry.key)
            try:
                stopped = terminate_process_group(entry.pid, grace_sec=3.0)
            except Exception as exc:  # noqa: BLE001 - report to the user in the log
                messages.append(f"Could not undo {entry.name} (pid {entry.pid}): {exc}")
                continue
            if stopped:
                messages.append(f"Undid {entry.name} (pid {entry.pid}).")
                self.ownership.forget([entry.pid])
            else:
                messages.append(f"{entry.name} (pid {entry.pid}) did not stop.")
        return {"keys": keys, "restart": False, "messages": messages}

    def _on_stop_finished(self, result: object) -> None:
        if self._closing or not isinstance(result, dict):
            return
        for message in result.get("messages") or []:
            self.append_log(str(message))
        self._refresh_undo_button()
        keys = list(result.get("keys") or [])
        if not result.get("restart"):
            return
        index = self._index_for_key(keys[0]) if keys else None
        if index is None:
            return
        if self._busy:
            self._pending_restart = index
            return
        self.launch_one(index)

    def set_badge(self, text: str, state: str) -> None:
        if self._closing:
            return
        self.badge.setText(text)
        polish(self.badge, "state", state)

    def recheck(self, refresh: bool = False, announce: bool = False) -> None:
        if self._closing or (self._check and self._check.isRunning()):
            return
        if announce:
            self.set_badge("Checking...", "busy")
            self.step_label.setText("Reading ports and processes")
        worker = SystemCheckWorker(
            self.state.apps, refresh=refresh, announce=announce, parent=self
        )
        worker.log_line.connect(self.append_log)
        worker.telemetry_ready.connect(self.apply_telemetry)
        worker.statuses_ready.connect(
            lambda rows, forced=announce: self.apply_statuses(rows, forced)
        )
        worker.start()
        self._check = worker

    def apply_telemetry(self, snapshot: dict) -> None:
        if self._closing or not snapshot:
            return
        self.cpu_pill.setText(snapshot["cpu"])
        self.cpu_pill.setToolTip(snapshot["cpu_tip"])
        self.ram_pill.setText(snapshot["ram"])
        self.ram_pill.setToolTip(snapshot["ram_tip"])
        self.fan_pill.setText(snapshot.get("fan", "Fan n/a"))
        self.fan_pill.setToolTip(snapshot.get("fan_tip", ""))
        polish(self.fan_pill, "hot", "true" if snapshot.get("fan_hot") else "false")
        self.gpu_pill.setText(snapshot["gpu"])
        self.gpu_pill.setToolTip(snapshot["gpu_tip"])
        polish(self.gpu_pill, "hot", "true" if snapshot["gpu"].endswith("%") else "false")
        by_key = {item["key"]: item for item in snapshot.get("ports") or []}
        for key, pill in self.port_pills.items():
            item = by_key.get(key)
            if not item:
                continue
            pill.setText(item["label"])
            pill.setToolTip(item["tip"])
            polish(pill, "hot", "true" if item["hot"] else "false")
        if not self._busy:
            self._refresh_badge()

    def apply_statuses(self, rows: list, force: bool) -> None:
        if self._closing or self._busy:
            return
        for row in rows:
            index, status = row[0], row[1]
            if not (0 <= index < len(self.cards)):
                continue
            detail = row[2] if len(row) > 2 else None
            if detail:
                self.cards[index].set_detail(detail)
            current = self.cards[index].status_text
            if not force and current in {CHECKING, LAUNCHING, FAILED}:
                continue
            self.cards[index].set_status(status)
        verified = sum(card.status_text == VERIFIED for card in self.cards)
        if not self._busy:
            self.progress.setRange(0, max(len(self.cards), 1))
            self.progress.setValue(verified)
            self.step_label.setText(
                f"{verified} / {len(self.cards)} verified" if self.cards else "Idle"
            )
        self._refresh_badge()
        if force:
            self.append_log("Pre-flight check finished.")

    def _refresh_badge(self) -> None:
        if self._busy:
            return
        texts = [card.status_text for card in self.cards]
        verified = sum(text == VERIFIED for text in texts)
        if texts and verified == len(texts):
            self.set_badge("All running", "ok")
        elif any(text == FAILED for text in texts):
            self.set_badge("Needs attention", "warn")
        elif any(text == CHECKING for text in texts):
            self.set_badge("Checking...", "busy")
        elif verified:
            self.set_badge(f"{verified} running", "ok")
        else:
            self.set_badge("Ready", "ready")

    def start_sequence(self) -> None:
        apps = self.state.apps
        if not apps:
            self.append_log("The launch sequence is empty. Use Sequence to add a program.")
            return
        self._start_launch(list(range(len(apps))), "Launch sequence")

    def launch_one(self, index: int) -> None:
        if not (0 <= index < len(self.state.apps)):
            return
        self._start_launch([index], self.state.apps[index]["name"])

    def remove_app(self, index: int) -> None:
        if self._busy:
            self.append_log("Wait for the launch to finish.")
            return
        if self._check and self._check.isRunning():
            self._check.cancel()
            self._check.wait(1500)
        removed = self.state.remove(index)
        if removed is None:
            return
        error = self.state.save()
        self.rebuild_pipeline()
        if error:
            self.append_log(f"Removed {removed['name']}, but the sequence file was not saved: {error}")
        else:
            self.append_log(f"Removed {removed['name']} from the sequence.")
        self.recheck(refresh=True, announce=False)

    def edit_sequence(self) -> None:
        if self._busy:
            self.append_log("Finish the launch before editing the sequence.")
            return
        if self._check and self._check.isRunning():
            self._check.cancel()
            self._check.wait(1500)
        dialog = SequenceDialog(self.state, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.rebuild_pipeline()
        self.append_log("Saved the launch sequence.")
        self.recheck(refresh=True, announce=True)

    def rebuild_pipeline(self) -> None:
        self._rebuild_port_pills()
        self._rebuild_cards()
        self._rebuild_step_logs()
        self._configure_telemetry()
        self.progress.setRange(0, max(len(self.state.apps), 1))
        self.progress.setValue(0)
        self._refresh_badge()

    def _rebuild_port_pills(self) -> None:
        for pill in self.port_pills.values():
            self._telemetry_layout.removeWidget(pill)
            pill.deleteLater()
        self.port_pills.clear()
        stretch_index = self._telemetry_layout.count() - 1
        insert_at = stretch_index
        for app in self.state.apps:
            if not app.get("port"):
                continue
            pill = self._make_pill(f"{app['short']} {app['port']}")
            self.port_pills[app["key"]] = pill
            self._telemetry_layout.insertWidget(insert_at, pill)
            insert_at += 1

    def _rebuild_cards(self) -> None:
        while self._host_layout.count():
            item = self._host_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self.cards.clear()
        if not self.state.apps:
            empty = QLabel("The sequence is empty. Press Sequence to add a program.")
            empty.setObjectName("subtitleLabel")
            self._host_layout.addWidget(empty)
        for index, app in enumerate(self.state.apps):
            card = AppCard(index, app)
            card.launch_clicked.connect(self.launch_one)
            card.remove_clicked.connect(self.remove_app)
            if hasattr(self, "telemetry_badges"):
                sample = self.telemetry_badges.last_sample(app["key"])
                if sample:
                    card.set_telemetry(sample.get("text") or format_telemetry(sample))
            self.cards.append(card)
            self._host_layout.addWidget(card)
        self._host_layout.addStretch(1)
        if not self._busy:
            self._set_controls_enabled(True)

    def run_dry_run(self, indices: list[int] | None = None) -> None:
        apps = self.state.apps
        selected = list(range(len(apps))) if indices is None else list(indices)
        if not selected:
            self.append_log("The launch sequence is empty. Use Sequence to add a program.")
            return
        self._start_launch(selected, "Dry run", dry_run=True)

    def launch_indices(self, indices: list[int]) -> None:
        if self._busy:
            self.append_log("A launch is already in progress.")
            return
        selected = [int(index) for index in indices if 0 <= int(index) < len(self.state.apps)]
        if not selected:
            self.append_log("No matching sequence steps to run.")
            return
        if len(selected) == 1:
            self.launch_one(selected[0])
            return
        label = f"Launch {len(selected)} steps"
        self._start_launch(selected, label)

    def _start_launch(self, indices: list[int], label: str, *, dry_run: bool = False) -> None:
        if self._closing or self._busy:
            self.append_log("A launch is already in progress.")
            return
        self._busy = True
        self._active_log_key = None
        self._set_controls_enabled(False)
        self.progress.setRange(0, len(indices))
        self.progress.setValue(0)
        self.step_label.setText(label)
        self.set_badge("Dry run" if dry_run else "Launching", "busy")
        self.append_log(f"Starting {label}.")
        for index in indices:
            if 0 <= index < len(self.state.apps):
                key = self.state.apps[index].get("key", "")
                pane = self.log_panel.pane(key)
                if pane is not None:
                    pane.clear()
                    pane.set_status("running" if dry_run else "starting")
        worker = LaunchWorker(
            indices,
            apps=self.state.apps,
            stop_on_failure=self.state.stop_on_failure,
            launch_gap_sec=self.state.launch_gap_sec,
            dry_run=dry_run,
            process_manager=self.process_manager,
            parent=self,
        )
        worker.log_line.connect(self.append_log)
        worker.status.connect(self._on_launch_status)
        worker.progress.connect(self._on_progress)
        worker.notified.connect(self._on_worker_notified)
        worker.finished.connect(self._on_launch_thread_done)
        worker.start()
        self._launch = worker
        if indices and 0 <= indices[0] < len(self.cards):
            self.scroll.ensureWidgetVisible(self.cards[indices[0]])

    def _on_worker_notified(self, message: str) -> None:
        text = str(message)
        self.append_log(f"Notification: {text}")
        self._notify_tray(text)

    def _notify_tray(self, message: str, *, warning: bool = False) -> None:
        tray = getattr(self, "tray", None)
        notify = getattr(tray, "notify", None)
        if not callable(notify):
            return
        try:
            notify("Copper Launcher", message, warning=warning)
        except TypeError:
            notify("Copper Launcher", message)
        except RuntimeError:
            pass

    def _on_progress(self, completed: int, total: int) -> None:
        if self._closing:
            return
        self.progress.setRange(0, max(total, 1))
        self.progress.setValue(completed)
        self.step_label.setText(f"{completed} / {total} complete")

    def _on_launch_status(self, index: int, status: str) -> None:
        if self._closing or index < 0 or index >= len(self.cards):
            return
        self.cards[index].set_status(status)
        if index < len(self.state.apps):
            key = self.state.apps[index].get("key", "")
            self._active_log_key = key
            pane = self.log_panel.pane(key)
            if pane is not None:
                if status == FAILED:
                    pane.set_status("errored")
                elif status in {CHECKING, LAUNCHING, VERIFIED, "Dry run"}:
                    pane.set_status("running")
                else:
                    pane.set_status("stopped")
        self.scroll.ensureWidgetVisible(self.cards[index])
        if status in {CHECKING, LAUNCHING} and index < len(self.state.apps):
            self.step_label.setText(f"{self.state.apps[index]['name']} · {status}")

    def _on_launch_thread_done(self) -> None:
        if self._closing:
            return
        dry_run = bool(self._launch and getattr(self._launch, "dry_run", False))
        self._busy = False
        self._active_log_key = None
        self._set_controls_enabled(True)
        for card in self.cards:
            key = card.app.get("key", "")
            pane = self.log_panel.pane(key)
            if pane is None:
                continue
            if card.status_text == FAILED:
                pane.set_status("errored")
            elif card.status_text in {VERIFIED, "Dry run"}:
                pane.set_status("running")
            else:
                pane.set_status("stopped")
        failed: list[str] = []
        if dry_run:
            self.set_badge("Dry run", "ok")
            self.append_log("Dry run finished.")
            self.step_label.setText("Dry run complete")
        else:
            failed = [card.app["name"] for card in self.cards if card.status_text == FAILED]
            if failed:
                self.set_badge("Needs attention", "warn")
                self.append_log("Finished with failures: " + ", ".join(failed) + ".")
            else:
                targeted = self._launch.indices if self._launch else []
                all_targeted_ok = all(
                    self.cards[i].status_text == VERIFIED
                    for i in targeted
                    if 0 <= i < len(self.cards)
                )
                if all_targeted_ok and all(card.status_text == VERIFIED for card in self.cards):
                    self.set_badge("All running", "ok")
                elif all_targeted_ok:
                    self.set_badge("Ready", "ok")
                else:
                    self.set_badge("Needs attention", "warn")
                self.append_log("Launch finished.")
            verified = sum(card.status_text == VERIFIED for card in self.cards)
            self.step_label.setText(f"{verified} / {len(self.cards)} verified")
            if failed:
                self._notify_tray(
                    "Launch finished with failures: " + ", ".join(failed) + ".",
                    warning=True,
                )
            else:
                self._notify_tray(f"Launch finished. {verified} / {len(self.cards)} verified.")
        self._refresh_undo_button()
        pending = self._pending_restart
        self._pending_restart = None
        if pending is not None:
            QTimer.singleShot(0, lambda index=pending: self.launch_one(index))

    def _set_controls_enabled(self, enabled: bool) -> None:
        self.launch_button.setEnabled(enabled)
        self.recheck_button.setEnabled(enabled)
        self.sequence_button.setEnabled(enabled)
        self.dry_run_button.setEnabled(enabled)
        self.undo_button.setEnabled(enabled and self._undo_available)
        self.profile_selector.setEnabled(enabled)
        self.profiles_button.setEnabled(enabled)
        self.telemetry_toggle.setEnabled(enabled)
        self.halt_toggle.setEnabled(enabled)
        self.log_latch.setEnabled(enabled)
        for card in self.cards:
            card.launch_button.setEnabled(enabled)
            card.remove_button.setEnabled(enabled)

    def request_quit(self) -> None:
        """Close for real, even when minimize-to-tray is enabled."""
        self._force_close = True
        self.close()

    def closeEvent(self, event) -> None:  # noqa: N802
        tray = getattr(self, "tray", None)
        if (
            not self._force_close
            and not self._closing
            and tray is not None
            and hasattr(tray, "maybe_minimize_to_tray")
        ):
            if tray.maybe_minimize_to_tray(event):
                return
        self._closing = True
        self._timer.stop()
        for worker in (self._check, self._launch):
            is_running = getattr(worker, "isRunning", None)
            if worker is None or not callable(is_running) or not is_running():
                continue
            cancel = getattr(worker, "cancel", None)
            if callable(cancel):
                cancel()
            wait = getattr(worker, "wait", None)
            if callable(wait):
                wait(4000)
        if hasattr(self, "telemetry_badges"):
            self.telemetry_badges.stop()
        server = getattr(self, "ipc_server", None)
        if server is not None:
            try:
                server.stop()
            except Exception:  # noqa: BLE001 - shutdown must finish
                pass
        if event is not None:
            event.accept()
