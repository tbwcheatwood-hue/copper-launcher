"""Sequence editor dialog."""

from __future__ import annotations

import copy

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QVBoxLayout,
    QWidget,
)

from ..config.catalog import DEFAULT_APPS, clone_builtin, make_custom_app
from .theme import STYLESHEET
from .widgets import GlowSwitch, UtilityKeycap


class SequenceDialog(QDialog):
    """Add, remove, and reorder the programs launched in sequence."""

    def __init__(self, state, parent: QWidget | None = None):
        super().__init__(parent)
        self.state = state
        self.setWindowTitle("Launch sequence")
        self.setObjectName("root")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(STYLESHEET)
        self.resize(680, 720)
        self.items = [copy.deepcopy(app) for app in state.apps]

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)
        title = QLabel("Launch sequence")
        title.setObjectName("titleLabel")
        hint = QLabel("Add a built-in program, drop one, or type your own command.")
        hint.setObjectName("subtitleLabel")
        root.addWidget(title)
        root.addWidget(hint)

        self.list = QListWidget()
        self.list.setMinimumHeight(180)
        root.addWidget(self.list, stretch=1)

        order_row = QHBoxLayout()
        self.up_key = UtilityKeycap("Up", "↑")
        self.down_key = UtilityKeycap("Down", "↓")
        self.remove_key = UtilityKeycap("Remove")
        self.up_key.clicked.connect(lambda: self._move(-1))
        self.down_key.clicked.connect(lambda: self._move(1))
        self.remove_key.clicked.connect(self._remove_current)
        order_row.addWidget(self.up_key)
        order_row.addWidget(self.down_key)
        order_row.addWidget(self.remove_key)
        order_row.addStretch(1)
        root.addLayout(order_row)

        builtin_row = QHBoxLayout()
        self.catalog = QComboBox()
        self.add_builtin = UtilityKeycap("Add", "+")
        self.add_builtin.clicked.connect(self._add_builtin)
        builtin_row.addWidget(self.catalog, stretch=1)
        builtin_row.addWidget(self.add_builtin)
        root.addLayout(builtin_row)

        form = QFormLayout()
        form.setSpacing(8)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Notes")
        self.command_edit = QLineEdit()
        self.command_edit.setPlaceholderText("gedit notes.txt")
        self.process_edit = QLineEdit()
        self.process_edit.setPlaceholderText("process name, optional")
        self.port_edit = QLineEdit()
        self.port_edit.setPlaceholderText("optional port")
        self.http_edit = QLineEdit()
        self.http_edit.setPlaceholderText("/  or  /api/tags")
        self.verify_box = QComboBox()
        self.verify_box.addItem("Process is running", "process")
        self.verify_box.addItem("Process or port", "process_or_port")
        self.verify_box.addItem("HTTP check", "http")
        form.addRow("Name", self.name_edit)
        form.addRow("Command", self.command_edit)
        form.addRow("Process", self.process_edit)
        form.addRow("Port", self.port_edit)
        form.addRow("HTTP path", self.http_edit)
        form.addRow("Verify", self.verify_box)
        root.addLayout(form)

        self.form_note = QLabel("")
        self.form_note.setObjectName("subtitleLabel")
        root.addWidget(self.form_note)

        action_row = QHBoxLayout()
        self.add_custom = UtilityKeycap("Add program")
        self.restore_key = UtilityKeycap("Defaults")
        self.cancel_key = UtilityKeycap("Cancel")
        self.save_key = GlowSwitch("Save sequence")
        self.add_custom.clicked.connect(self._add_custom)
        self.restore_key.clicked.connect(self._restore)
        self.cancel_key.clicked.connect(self.reject)
        self.save_key.clicked.connect(self._save)
        action_row.addWidget(self.add_custom)
        action_row.addWidget(self.restore_key)
        action_row.addStretch(1)
        action_row.addWidget(self.cancel_key)
        action_row.addWidget(self.save_key)
        root.addLayout(action_row)
        self._reload(0)

    def _reload(self, select: int) -> None:
        self.list.clear()
        for index, app in enumerate(self.items, start=1):
            kind = "custom" if app.get("custom") else "built-in"
            port = f" · port {app['port']}" if app.get("port") else ""
            self.list.addItem(f"{index}. {app['name']}{port}  ({kind})")
        if self.items:
            self.list.setCurrentRow(max(0, min(select, len(self.items) - 1)))
        self._refill_catalog()

    def _refill_catalog(self) -> None:
        self.catalog.clear()
        present = {app["key"] for app in self.items}
        for app in DEFAULT_APPS:
            if app["key"] not in present:
                self.catalog.addItem(app["name"], app["key"])
        self.add_builtin.setEnabled(self.catalog.count() > 0)

    def _move(self, delta: int) -> None:
        row = self.list.currentRow()
        target = row + delta
        if row < 0 or target < 0 or target >= len(self.items):
            return
        self.items[row], self.items[target] = self.items[target], self.items[row]
        self._reload(target)

    def _remove_current(self) -> None:
        row = self.list.currentRow()
        if row < 0:
            return
        del self.items[row]
        self._reload(row)

    def _add_builtin(self) -> None:
        key = self.catalog.currentData()
        app = clone_builtin(str(key)) if key else None
        if not app:
            return
        self.items.append(app)
        self._reload(len(self.items) - 1)

    def _add_custom(self) -> None:
        name = self.name_edit.text().strip()
        command = self.command_edit.text().strip()
        verify = str(self.verify_box.currentData() or "process")
        port_text = self.port_edit.text().strip()
        port = None
        if port_text:
            if not port_text.isdigit() or not (1 <= int(port_text) <= 65535):
                self.form_note.setText("Port needs to be a number from 1 to 65535.")
                return
            port = int(port_text)
        if not name or not command:
            self.form_note.setText("Name and command are both required.")
            return
        if verify != "process" and port is None:
            self.form_note.setText("Process-or-port and HTTP checks need a port.")
            return
        self.items.append(
            make_custom_app(
                name=name,
                command=command,
                process=self.process_edit.text().strip(),
                port=port,
                verify=verify,
                http_path=self.http_edit.text().strip(),
            )
        )
        self.name_edit.clear()
        self.command_edit.clear()
        self.process_edit.clear()
        self.port_edit.clear()
        self.http_edit.clear()
        self.form_note.setText(f"Added {name}. Save the sequence to keep it.")
        self._reload(len(self.items) - 1)

    def _restore(self) -> None:
        self.items = [copy.deepcopy(app) for app in DEFAULT_APPS]
        self.form_note.setText("Defaults are back in the list. Save to apply them.")
        self._reload(0)

    def _save(self) -> None:
        self.state.replace(self.items)
        error = self.state.save()
        if error:
            self.form_note.setText(f"Could not save the sequence: {error}")
            return
        self.accept()
