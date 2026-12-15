"""Palette, stylesheet and property polish helpers."""

from __future__ import annotations

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QWidget

from ..config.constants import CHECKING, FAILED, LAUNCHING, PENDING, VERIFIED

STYLESHEET = """
QWidget#root {
    background: #0E1015;
    color: #E7E9F2;
    font-family: Inter, "Noto Sans", sans-serif;
    font-size: 13px;
}
QLabel { background: transparent; color: #E7E9F2; }
QLabel#titleLabel { font-size: 22px; font-weight: 650; letter-spacing: 0.2px; }
QLabel#subtitleLabel, QLabel#cardDetail { color: #9AA3B2; font-size: 12px; }
QLabel#cardTitle { font-size: 15px; font-weight: 600; }
QLabel#deckLabel, QLabel#stepLabel, QLabel#logCaption {
    color: #7A9E7E;
    font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace;
    font-size: 11px;
    letter-spacing: 1.4px;
}
QFrame#headerCard, QFrame#telemetryCard, QFrame#logFrame, QFrame#appCard, QFrame#deckCard {
    background-color: #161922;
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 12px;
}
QLabel#pill, QLabel#statusPill, QLabel#headerBadge {
    font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace;
}
QLabel#pill {
    background-color: #0E1015;
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 8px;
    padding: 4px 10px;
    color: #C5C8D4;
    font-size: 11px;
}
QLabel#pill[hot="true"] {
    color: #D5E6D6;
    border: 1px solid #7A9E7E;
    background-color: #141C18;
}
QLabel#pill[tone="patina"] { color: #C9E0CC; border: 1px solid rgba(122, 158, 126, 0.45); }
QLabel#pill[tone="patina"][hot="true"] {
    color: #E7F4E8;
    border: 1px solid #7A9E7E;
    background: #18211C;
}
QLabel#headerBadge {
    border-radius: 8px;
    padding: 4px 10px;
    background: #0E1015;
    color: #C5C8D4;
    border: 1px solid rgba(255, 255, 255, 0.08);
}
QLabel#headerBadge[state="busy"] { color: #E4D9FF; border: 1px solid #9D7BFF; background: #161222; }
QLabel#headerBadge[state="ok"] { color: #D5E6D6; border: 1px solid #7A9E7E; background: #141C18; }
QLabel#headerBadge[state="warn"] { color: #F0C9C9; border: 1px solid #A86464; background: #221416; }
QLabel#statusPill {
    border-radius: 8px;
    padding: 4px 8px;
    font-size: 11px;
    background: #0E1015;
    color: #9AA3B2;
    border: 1px solid rgba(255, 255, 255, 0.08);
}
QLabel#statusPill[state="pending"], QLabel#statusPill[state="stopped"] { color: #9AA3B2; }
QLabel#statusPill[state="checking"], QLabel#statusPill[state="starting"] { color: #E4D9FF; border: 1px solid #9D7BFF; background: #161222; }
QLabel#statusPill[state="launching"] { color: #F4EEFF; border: 1px solid #9D7BFF; background: #241C38; }
QLabel#statusPill[state="verified"], QLabel#statusPill[state="running"] { color: #E7F4E8; border: 1px solid #7A9E7E; background: #18211C; }
QLabel#statusPill[state="failed"], QLabel#statusPill[state="errored"] { color: #F0C9C9; border: 1px solid #A86464; background: #221416; }
QLabel#stateDot {
    border-radius: 5px;
    background-color: #5A6270;
}
QLabel#stateDot[state="stopped"] { background-color: #5A6270; }
QLabel#stateDot[state="starting"] { background-color: #9D7BFF; }
QLabel#stateDot[state="running"] { background-color: #7A9E7E; }
QLabel#stateDot[state="errored"] { background-color: #A86464; }
QLabel#telemetryBadge {
    color: #B8C0D0;
    background-color: #0E1015;
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 6px;
    padding: 2px 6px;
}
QLabel#profileLabel {
    color: #7A9E7E;
    font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace;
    font-size: 11px;
    letter-spacing: 1.4px;
}
QLabel#profileFeedback { color: #9AA3B2; font-size: 12px; }
QLabel#profileFeedback[tone="ok"] { color: #D5E6D6; }
QLabel#profileFeedback[tone="error"] { color: #F0C9C9; }
QPlainTextEdit#logView {
    background: #0E1015;
    color: #D5D8E4;
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 8px;
    font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace;
    font-size: 12px;
    padding: 8px;
    selection-background-color: #9D7BFF;
    selection-color: #0E1015;
}
QProgressBar {
    background: #0E1015;
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 4px;
}
QProgressBar::chunk {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #9D7BFF, stop:1 #7A9E7E);
    border-radius: 3px;
}
QLineEdit, QComboBox, QListWidget {
    background: #0E1015;
    color: #E7E9F2;
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 8px;
    padding: 6px 8px;
    selection-background-color: #9D7BFF;
    selection-color: #0E1015;
    font-family: Inter, "Noto Sans", sans-serif;
}
QListWidget::item { padding: 6px 8px; border-radius: 6px; }
QListWidget::item:selected { background: #241C38; color: #E7E9F2; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView {
    background: #161922;
    color: #E7E9F2;
    selection-background-color: #241C38;
}
QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 4px 0; }
QScrollBar::handle:vertical { background: rgba(157, 123, 255, 0.45); border-radius: 4px; min-height: 28px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
"""

STATUS_STATE = {
    PENDING: "pending",
    CHECKING: "checking",
    LAUNCHING: "launching",
    VERIFIED: "verified",
    FAILED: "failed",
}


def polish(widget: QWidget, prop: str, value: str) -> None:
    widget.setProperty(prop, value)
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def apply_palette(app: QApplication) -> None:
    palette = app.palette()
    palette.setColor(QPalette.ColorRole.Window, QColor("#0E1015"))
    palette.setColor(QPalette.ColorRole.WindowText, QColor("#E7E9F2"))
    palette.setColor(QPalette.ColorRole.Base, QColor("#0E1015"))
    palette.setColor(QPalette.ColorRole.Text, QColor("#E7E9F2"))
    palette.setColor(QPalette.ColorRole.Button, QColor("#161922"))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor("#E7E9F2"))
    palette.setColor(QPalette.ColorRole.Highlight, QColor("#9D7BFF"))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#0E1015"))
    app.setPalette(palette)


# Backwards-compatible alias.
_apply_palette = apply_palette
