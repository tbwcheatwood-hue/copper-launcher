"""Control deck tiles/components (dynamic app status tiles)."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..config.constants import CHECKING, FAILED, LAUNCHING, PENDING, VERIFIED
from .fonts import make_mono_font
from .theme import polish
from .widgets import Monogram, UtilityKeycap, load_app_icon

LIVE_RUNNING = "running"
LIVE_STOPPED = "stopped"
LIVE_STARTING = "starting"
LIVE_ERRORED = "errored"
LIVE_STATES = (LIVE_RUNNING, LIVE_STOPPED, LIVE_STARTING, LIVE_ERRORED)

LEGACY_TO_LIVE = {
    VERIFIED: LIVE_RUNNING,
    PENDING: LIVE_STOPPED,
    CHECKING: LIVE_STARTING,
    LAUNCHING: LIVE_STARTING,
    FAILED: LIVE_ERRORED,
}

LIVE_TO_STATUS = {
    LIVE_RUNNING: VERIFIED,
    LIVE_STOPPED: PENDING,
    LIVE_STARTING: LAUNCHING,
    LIVE_ERRORED: FAILED,
}

STATE_LABELS = {
    LIVE_RUNNING: "Running",
    LIVE_STOPPED: "Stopped",
    LIVE_STARTING: "Starting",
    LIVE_ERRORED: "Errored",
}


def normalize_live_state(value: str | None) -> str:
    """Map a live state or a legacy status text to a canonical live state."""

    if not value:
        return LIVE_STOPPED
    lowered = str(value).strip().lower()
    if lowered in LIVE_STATES:
        return lowered
    if value in LEGACY_TO_LIVE:
        return LEGACY_TO_LIVE[value]
    if lowered in {"verified running", "verified", "ok", "active"}:
        return LIVE_RUNNING
    if lowered in {"checking...", "launching...", "pending start"}:
        return LIVE_STARTING
    if lowered in {"failed", "error", "needs attention"}:
        return LIVE_ERRORED
    if any(word in lowered for word in ("fail", "error", "errored")):
        return LIVE_ERRORED
    if any(word in lowered for word in ("launch", "check", "start")):
        return LIVE_STARTING
    if any(word in lowered for word in ("run", "verif", "active", "ok")):
        return LIVE_RUNNING
    return LIVE_STOPPED


class AppCard(QFrame):
    launch_clicked = Signal(int)
    remove_clicked = Signal(int)

    def __init__(self, index: int, app: dict, parent: QWidget | None = None):
        super().__init__(parent)
        self.index = index
        self.app = app
        self.status_text = PENDING
        self.state = LIVE_STOPPED
        self.telemetry_text = ""
        self.setObjectName("appCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumHeight(84)
        patina = index % 2 == 1
        polish(self, "patina", "true" if patina else "false")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 12)
        layout.setSpacing(12)
        icon = load_app_icon(str(app.get("icon") or ""))
        if icon is not None:
            badge = QLabel()
            badge.setFixedSize(40, 40)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setPixmap(icon.pixmap(32, 32))
            badge.setAccessibleName(f"{app['name']} icon")
            layout.addWidget(badge)
        else:
            layout.addWidget(Monogram(app["mark"], patina=patina))

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        title = QLabel(app["name"])
        title.setObjectName("cardTitle")
        self.detail_lbl = QLabel(app["detail"])
        self.detail_lbl.setObjectName("cardDetail")
        text_col.addWidget(title)
        text_col.addWidget(self.detail_lbl)
        self.telemetry_lbl = QLabel("")
        self.telemetry_lbl.setObjectName("telemetryBadge")
        self.telemetry_lbl.setFont(make_mono_font(10))
        self.telemetry_lbl.setVisible(False)
        text_col.addWidget(self.telemetry_lbl)
        layout.addLayout(text_col, stretch=1)

        self.state_dot = QLabel()
        self.state_dot.setObjectName("stateDot")
        self.state_dot.setFixedSize(10, 10)
        self.state_dot.setToolTip("Stopped")
        polish(self.state_dot, "state", LIVE_STOPPED)
        layout.addWidget(self.state_dot, alignment=Qt.AlignmentFlag.AlignVCenter)

        self.status_lbl = QLabel(PENDING)
        self.status_lbl.setObjectName("statusPill")
        self.status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_lbl.setMinimumWidth(148)
        self.status_lbl.setProperty("state", LIVE_STOPPED)
        layout.addWidget(self.status_lbl)

        self.launch_button = UtilityKeycap("Launch", "⏎")
        self.launch_button.setAccessibleName(f"Launch {app['name']}")
        self.launch_button.clicked.connect(lambda: self.launch_clicked.emit(self.index))
        layout.addWidget(self.launch_button)

        self.remove_button = UtilityKeycap("Remove", "×")
        self.remove_button.setAccessibleName(f"Remove {app['name']}")
        self.remove_button.clicked.connect(lambda: self.remove_clicked.emit(self.index))
        layout.addWidget(self.remove_button)

    def _apply_live_state(self, state: str) -> None:
        self.state = state
        self.state_dot.setToolTip(STATE_LABELS.get(state, state.title()))
        polish(self.state_dot, "state", state)
        polish(self.status_lbl, "state", state)

    def set_detail(self, text: str) -> None:
        self.detail_lbl.setText(text)

    def set_state(self, state: str) -> None:
        """Set the tile state: running, stopped, starting or errored."""

        live = normalize_live_state(state)
        display = LIVE_TO_STATUS.get(live, PENDING)
        self.status_text = display
        self.status_lbl.setText(display)
        self._apply_live_state(live)

    def set_status(self, text: str) -> None:
        """Set a legacy status pill text while keeping the live state in sync."""

        self.status_text = text
        self.status_lbl.setText(text)
        live = LEGACY_TO_LIVE.get(text) or normalize_live_state(text)
        self._apply_live_state(live)

    def set_telemetry(self, text: str | None) -> None:
        """Show or hide the optional live telemetry badge."""

        cleaned = (text or "").strip()
        self.telemetry_text = cleaned
        self.telemetry_lbl.setText(cleaned)
        self.telemetry_lbl.setVisible(bool(cleaned))


__all__ = [
    "LIVE_ERRORED",
    "LIVE_RUNNING",
    "LIVE_STARTING",
    "LIVE_STATES",
    "LIVE_STOPPED",
    "AppCard",
    "normalize_live_state",
]
