"""Control deck tiles/components (app cards)."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..config.constants import PENDING
from .theme import STATUS_STATE, polish
from .widgets import Monogram, UtilityKeycap


class AppCard(QFrame):
    launch_clicked = Signal(int)
    remove_clicked = Signal(int)

    def __init__(self, index: int, app: dict, parent: QWidget | None = None):
        super().__init__(parent)
        self.index = index
        self.app = app
        self.status_text = PENDING
        self.setObjectName("appCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumHeight(84)
        patina = index % 2 == 1
        polish(self, "patina", "true" if patina else "false")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 12)
        layout.setSpacing(12)
        layout.addWidget(Monogram(app["mark"], patina=patina))

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        title = QLabel(app["name"])
        title.setObjectName("cardTitle")
        self.detail_lbl = QLabel(app["detail"])
        self.detail_lbl.setObjectName("cardDetail")
        text_col.addWidget(title)
        text_col.addWidget(self.detail_lbl)
        layout.addLayout(text_col, stretch=1)

        self.status_lbl = QLabel(PENDING)
        self.status_lbl.setObjectName("statusPill")
        self.status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_lbl.setMinimumWidth(148)
        self.status_lbl.setProperty("state", "pending")
        layout.addWidget(self.status_lbl)

        self.launch_button = UtilityKeycap("Launch", "⏎")
        self.launch_button.clicked.connect(lambda: self.launch_clicked.emit(self.index))
        layout.addWidget(self.launch_button)

        self.remove_button = UtilityKeycap("Remove", "×")
        self.remove_button.clicked.connect(lambda: self.remove_clicked.emit(self.index))
        layout.addWidget(self.remove_button)

    def set_detail(self, text: str) -> None:
        self.detail_lbl.setText(text)

    def set_status(self, text: str) -> None:
        self.status_text = text
        self.status_lbl.setText(text)
        polish(self.status_lbl, "state", STATUS_STATE.get(text, "pending"))
