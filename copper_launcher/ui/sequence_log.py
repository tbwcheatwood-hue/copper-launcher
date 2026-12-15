"""Live per-step log panes and Start/Stop/Restart controls.

Each step gets a collapsible pane that renders its output in JetBrains Mono.
The panel and panes construct headlessly (``QT_QPA_PLATFORM=offscreen``).
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .fonts import make_mono_font

_COLORS = {
    "idle": "#6B7280",
    "running": "#7A9E7E",
    "stopped": "#9AA3B2",
    "errored": "#F0C9C9",
}


class StepLogPane(QFrame):
    """One collapsible step log with Start, Stop and Restart controls."""

    def __init__(self, key: str, name: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.key = key
        self.name = name
        self._collapsed = False
        self._running = False
        self.setObjectName("stepLogPane")
        self.setFrameShape(QFrame.Shape.NoFrame)

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(6)
        self.toggle_button = QToolButton()
        self.toggle_button.setText("▾")
        self.toggle_button.setCheckable(True)
        self.toggle_button.setChecked(True)
        self.toggle_button.setAutoRaise(True)
        self.toggle_button.setAccessibleName(f"Collapse or expand {name} log")
        self.toggle_button.setToolTip("Collapse or expand this step's log")
        self.toggle_button.clicked.connect(self._on_toggle)
        header.addWidget(self.toggle_button)

        self.status_dot = QLabel("●")
        self.status_dot.setObjectName("stepStatusDot")
        self.status_dot.setStyleSheet(f"color: {_COLORS['idle']};")
        header.addWidget(self.status_dot)

        self.title_label = QLabel(name)
        self.title_label.setObjectName("stepLogTitle")
        header.addWidget(self.title_label, stretch=1)

        self.start_button = QPushButton("Start")
        self.start_button.setObjectName("stepStartButton")
        self.start_button.setAccessibleName(f"Start {name}")
        self.start_button.setToolTip(f"Start {name}")
        header.addWidget(self.start_button)

        self.stop_button = QPushButton("Stop")
        self.stop_button.setObjectName("stepStopButton")
        self.stop_button.setAccessibleName(f"Stop {name}")
        self.stop_button.setToolTip(f"Stop {name}")
        header.addWidget(self.stop_button)

        self.restart_button = QPushButton("Restart")
        self.restart_button.setObjectName("stepRestartButton")
        self.restart_button.setAccessibleName(f"Restart {name}")
        self.restart_button.setToolTip(f"Restart {name}")
        header.addWidget(self.restart_button)
        root.addLayout(header)

        self.body = QWidget()
        body_layout = QVBoxLayout(self.body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("logView")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        self.log_view.setMinimumHeight(96)
        self.log_view.setMaximumHeight(180)
        self.log_view.setFont(make_mono_font(10))
        self.log_view.setPlaceholderText("No output yet.")
        body_layout.addWidget(self.log_view)
        root.addWidget(self.body)

    @property
    def collapsed(self) -> bool:
        return self._collapsed

    @property
    def running(self) -> bool:
        return self._running

    def _on_toggle(self, checked: bool) -> None:
        self.set_collapsed(not checked)

    def set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = bool(collapsed)
        self.body.setVisible(not self._collapsed)
        self.toggle_button.setChecked(not self._collapsed)
        self.toggle_button.setText("▸" if self._collapsed else "▾")

    def toggle_collapsed(self) -> None:
        self.set_collapsed(not self._collapsed)

    def append_line(self, text: str) -> None:
        if text is None:
            return
        self.log_view.appendPlainText(str(text))

    def append_log(self, text: str) -> None:
        self.append_line(text)

    def set_text(self, text: str) -> None:
        self.log_view.setPlainText(str(text or ""))

    def clear(self) -> None:
        self.log_view.clear()

    def set_running(self, running: bool) -> None:
        self._running = bool(running)
        self.set_status("running" if running else "stopped")

    def set_status(self, state: str) -> None:
        color = _COLORS.get(state, _COLORS["idle"])
        self.status_dot.setStyleSheet(f"color: {color};")
        self.status_dot.setProperty("state", state)

    def set_name(self, name: str) -> None:
        self.name = name
        self.title_label.setText(name)
        self.toggle_button.setAccessibleName(f"Collapse or expand {name} log")
        self.start_button.setAccessibleName(f"Start {name}")
        self.stop_button.setAccessibleName(f"Stop {name}")
        self.restart_button.setAccessibleName(f"Restart {name}")


class SequenceLogPanel(QWidget):
    """A stack of per-step log panes with request signals for each step key."""

    start_requested = Signal(str)
    stop_requested = Signal(str)
    restart_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("sequenceLogPanel")
        self.panes: dict[str, StepLogPane] = {}
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(6)
        self.caption = QLabel("STEP LOGS")
        self.caption.setObjectName("logCaption")
        self.caption.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self._layout.addWidget(self.caption)
        self._stretch_added = False

    def _ensure_stretch(self) -> None:
        if not self._stretch_added:
            self._layout.addStretch(1)
            self._stretch_added = True

    def add_step(self, key: str, name: str) -> StepLogPane:
        existing = self.panes.get(key)
        if existing is not None:
            existing.set_name(name)
            return existing
        if self._stretch_added:
            # Insert before the trailing stretch item.
            self._layout.removeItem(self._layout.itemAt(self._layout.count() - 1))
            self._stretch_added = False
        pane = StepLogPane(key, name)
        pane.start_button.clicked.connect(lambda _checked=False, k=key: self.start_requested.emit(k))
        pane.stop_button.clicked.connect(lambda _checked=False, k=key: self.stop_requested.emit(k))
        pane.restart_button.clicked.connect(
            lambda _checked=False, k=key: self.restart_requested.emit(k)
        )
        self.panes[key] = pane
        self._layout.addWidget(pane)
        self._ensure_stretch()
        return pane

    def remove_step(self, key: str) -> None:
        pane = self.panes.pop(key, None)
        if pane is None:
            return
        self._layout.removeWidget(pane)
        pane.deleteLater()

    def clear(self) -> None:
        for key in list(self.panes):
            self.remove_step(key)

    def pane(self, key: str) -> StepLogPane | None:
        return self.panes.get(key)

    def append_log(self, key: str, text: str) -> None:
        pane = self.panes.get(key)
        if pane is None:
            pane = self.add_step(key, key)
        pane.append_line(text)

    def set_step_running(self, key: str, running: bool) -> None:
        pane = self.panes.get(key)
        if pane is not None:
            pane.set_running(running)

    def set_step_state(self, key: str, state: str) -> None:
        pane = self.panes.get(key)
        if pane is not None:
            pane.set_status(state)

    def step_keys(self) -> list[str]:
        return list(self.panes)


__all__ = ["SequenceLogPanel", "StepLogPane"]
