"""Main Copper Launcher window."""

from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QIcon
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
from ..core.sequence_worker import LaunchWorker
from ..core.state import LauncherState
from .deck import AppCard
from .sequence_editor import SequenceDialog
from .theme import STYLESHEET, polish
from .widgets import DetentToggle, GlowSwitch, Sparkle, UtilityKeycap


class CopperLauncher(QWidget):
    def __init__(self, state: LauncherState | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.state = state if state is not None else LauncherState()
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
        self._busy = False
        self.cards: list[AppCard] = []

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
        tool_row.addWidget(self.recheck_button)
        tool_row.addWidget(self.sequence_button)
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
        deck_layout.addWidget(self.launch_button)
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
        root.addWidget(log_frame)

        for warning in self.state.warnings:
            self.append_log(warning)

        self._timer = QTimer(self)
        self._timer.setInterval(TELEMETRY_INTERVAL_MS)
        self._timer.timeout.connect(lambda: self.recheck(refresh=False, announce=False))
        self._timer.start()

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
            self.cards.append(card)
            self._host_layout.addWidget(card)
        self._host_layout.addStretch(1)
        if not self._busy:
            self._set_controls_enabled(True)

    def _start_launch(self, indices: list[int], label: str) -> None:
        if self._closing or self._busy:
            self.append_log("A launch is already in progress.")
            return
        self._busy = True
        self._set_controls_enabled(False)
        self.progress.setRange(0, len(indices))
        self.progress.setValue(0)
        self.step_label.setText(label)
        self.set_badge("Launching", "busy")
        self.append_log(f"Starting {label}.")
        worker = LaunchWorker(
            indices,
            apps=self.state.apps,
            stop_on_failure=self.state.stop_on_failure,
            launch_gap_sec=self.state.launch_gap_sec,
            parent=self,
        )
        worker.log_line.connect(self.append_log)
        worker.status.connect(self._on_launch_status)
        worker.progress.connect(self._on_progress)
        worker.finished.connect(self._on_launch_thread_done)
        worker.start()
        self._launch = worker
        if indices and 0 <= indices[0] < len(self.cards):
            self.scroll.ensureWidgetVisible(self.cards[indices[0]])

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
        self.scroll.ensureWidgetVisible(self.cards[index])
        if status in {CHECKING, LAUNCHING} and index < len(self.state.apps):
            self.step_label.setText(f"{self.state.apps[index]['name']} · {status}")

    def _on_launch_thread_done(self) -> None:
        if self._closing:
            return
        self._busy = False
        self._set_controls_enabled(True)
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

    def _set_controls_enabled(self, enabled: bool) -> None:
        self.launch_button.setEnabled(enabled)
        self.recheck_button.setEnabled(enabled)
        self.sequence_button.setEnabled(enabled)
        self.telemetry_toggle.setEnabled(enabled)
        self.halt_toggle.setEnabled(enabled)
        self.log_latch.setEnabled(enabled)
        for card in self.cards:
            card.launch_button.setEnabled(enabled)
            card.remove_button.setEnabled(enabled)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._closing = True
        self._timer.stop()
        for worker in (self._check, self._launch):
            if worker and worker.isRunning():
                worker.cancel()
                worker.wait(4000)
        event.accept()
