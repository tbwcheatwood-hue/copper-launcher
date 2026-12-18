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
from ..core.discovery import (
    DesktopApp,
    RunningProcess,
    discover_desktop_apps,
    discover_running_processes,
    suggest_command,
)
from .theme import STYLESHEET
from .widgets import GlowSwitch, UtilityKeycap, load_app_icon


class SequenceDialog(QDialog):
    """Add, remove, and reorder the programs launched in sequence."""

    def __init__(self, state, parent: QWidget | None = None):
        super().__init__(parent)
        self.state = state
        self.setWindowTitle("Launch sequence")
        self.setObjectName("root")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(STYLESHEET)
        self.resize(760, 900)
        self.items = [copy.deepcopy(app) for app in state.apps]
        self._pending_icon = ""
        self._installed_apps: list[DesktopApp] = []
        self._running_processes: list[RunningProcess] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)
        title = QLabel("Launch sequence")
        title.setObjectName("titleLabel")
        hint = QLabel(
            "Add a built-in program, an installed app, a running process, or your own command."
        )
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

        installed_row = QHBoxLayout()
        self.installed_combo = QComboBox()
        self.installed_combo.setAccessibleName("Installed app picker")
        self.installed_combo.setToolTip("Search installed desktop apps")
        self._prepare_search_combo(self.installed_combo, "Search installed apps")
        self.installed_combo.activated.connect(self._fill_from_installed)
        self.use_installed = UtilityKeycap("Use app")
        self.use_installed.clicked.connect(self._fill_from_installed)
        installed_row.addWidget(QLabel("Installed app"))
        installed_row.addWidget(self.installed_combo, stretch=1)
        installed_row.addWidget(self.use_installed)
        root.addLayout(installed_row)

        process_row = QHBoxLayout()
        self.process_combo = QComboBox()
        self.process_combo.setAccessibleName("Running process picker")
        self.process_combo.setToolTip("Search running processes")
        self._prepare_search_combo(self.process_combo, "Search running processes")
        self.process_combo.activated.connect(self._fill_from_process)
        self.use_process = UtilityKeycap("Use process")
        self.use_process.clicked.connect(self._fill_from_process)
        process_row.addWidget(QLabel("Running process"))
        process_row.addWidget(self.process_combo, stretch=1)
        process_row.addWidget(self.use_process)
        root.addLayout(process_row)

        form = QFormLayout()
        form.setSpacing(8)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Notes")
        command_field = QWidget()
        command_layout = QHBoxLayout(command_field)
        command_layout.setContentsMargins(0, 0, 0, 0)
        command_layout.setSpacing(6)
        self.command_edit = QLineEdit()
        self.command_edit.setPlaceholderText("gedit notes.txt")
        self.command_edit.textEdited.connect(self._clear_pending_icon)
        self.detect_key = UtilityKeycap("Detect")
        self.detect_key.setToolTip("Fill fields from the command or an app name")
        self.detect_key.clicked.connect(self._detect)
        command_layout.addWidget(self.command_edit, stretch=1)
        command_layout.addWidget(self.detect_key)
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
        form.addRow("Command", command_field)
        form.addRow("Process", self.process_edit)
        form.addRow("Port", self.port_edit)
        form.addRow("HTTP path", self.http_edit)
        form.addRow("Verify", self.verify_box)
        root.addLayout(form)

        self.form_note = QLabel("")
        self.form_note.setObjectName("subtitleLabel")
        self.form_note.setWordWrap(True)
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
        self._load_installed_apps()
        self._load_running_processes()
        self._reload(0)

    @staticmethod
    def _prepare_search_combo(combo: QComboBox, placeholder: str) -> None:
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        line_edit = combo.lineEdit()
        if line_edit is not None:
            line_edit.setPlaceholderText(placeholder)
        completer = combo.completer()
        if completer is not None:
            completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            completer.setFilterMode(Qt.MatchFlag.MatchContains)

    def _load_installed_apps(self) -> None:
        self._installed_apps = discover_desktop_apps()
        self.installed_combo.clear()
        for app in self._installed_apps:
            icon = load_app_icon(app.icon)
            if icon is not None:
                self.installed_combo.addItem(icon, app.name, app)
            else:
                self.installed_combo.addItem(app.name, app)
        if not self._installed_apps:
            self.installed_combo.addItem("No installed apps found")
            self.installed_combo.setEnabled(False)
            self.use_installed.setEnabled(False)
            return
        self.installed_combo.setCurrentIndex(-1)
        self.installed_combo.setEditText("")

    def _load_running_processes(self) -> None:
        self._running_processes = discover_running_processes()
        self.process_combo.clear()
        for item in self._running_processes:
            label = f"{item.name} (pid {item.pid})"
            self.process_combo.addItem(label, item)
            self.process_combo.setItemData(
                self.process_combo.count() - 1, item.command, Qt.ItemDataRole.ToolTipRole
            )
        if not self._running_processes:
            self.process_combo.addItem("No running processes found")
            self.process_combo.setEnabled(False)
            self.use_process.setEnabled(False)
            return
        self.process_combo.setCurrentIndex(-1)
        self.process_combo.setEditText("")

    @staticmethod
    def _pick_choice(combo: QComboBox, items: list, choice) -> object | None:
        if isinstance(choice, int) and 0 <= choice < combo.count():
            data = combo.itemData(choice)
            if isinstance(data, (DesktopApp, RunningProcess)):
                return data
        text = combo.currentText().strip() if choice is None else str(choice).strip()
        if not text:
            data = combo.currentData()
            if isinstance(data, (DesktopApp, RunningProcess)):
                return data
            return None
        folded = text.casefold()
        index = combo.currentIndex()
        if 0 <= index < combo.count():
            data = combo.itemData(index)
            if (
                isinstance(data, (DesktopApp, RunningProcess))
                and combo.itemText(index).strip().casefold() == folded
            ):
                return data
        for item in items:
            if isinstance(item, RunningProcess):
                label = f"{item.name} (pid {item.pid})"
                if folded in {item.name.casefold(), label.casefold()}:
                    return item
            elif item.name.casefold() == folded:
                return item
        matches = [item for item in items if folded in item.name.casefold()]
        return matches[0] if matches else None

    def _fill_fields(
        self,
        *,
        name: str,
        command: str,
        process: str,
        port: int | None = None,
        http_path: str = "",
        verify: str = "process",
        icon: str = "",
    ) -> None:
        self.name_edit.setText(name)
        self.command_edit.setText(command)
        self.process_edit.setText(process)
        self.port_edit.setText(str(port) if port is not None else "")
        self.http_edit.setText(http_path)
        index = self.verify_box.findData(verify)
        if index >= 0:
            self.verify_box.setCurrentIndex(index)
        self._pending_icon = icon

    def _fill_from_installed(self, choice=None) -> None:
        app = self._pick_choice(self.installed_combo, self._installed_apps, choice)
        if not isinstance(app, DesktopApp):
            self.form_note.setText("Choose an installed app from the list.")
            return
        self._fill_fields(
            name=app.name,
            command=app.command,
            process=app.process,
            icon=app.icon,
        )
        self.form_note.setText(
            f"Filled from installed app {app.name}. Choose a check and click Add program."
        )

    def _fill_from_process(self, choice=None) -> None:
        item = self._pick_choice(self.process_combo, self._running_processes, choice)
        if not isinstance(item, RunningProcess):
            self.form_note.setText("Choose a running process from the list.")
            return
        name = self.name_edit.text().strip() or item.name
        self._fill_fields(name=name, command=item.command, process=item.process)
        self.form_note.setText(
            f"Filled from running process {item.process} (pid {item.pid})."
        )

    def _clear_pending_icon(self, _text: str = "") -> None:
        self._pending_icon = ""

    def _detect(self) -> None:
        text = self.command_edit.text().strip() or self.name_edit.text().strip()
        try:
            suggestion = suggest_command(text)
        except ValueError as exc:
            self.form_note.setText(str(exc))
            return
        if not self.name_edit.text().strip():
            self.name_edit.setText(suggestion.name)
        self.command_edit.setText(suggestion.command)
        self.process_edit.setText(suggestion.process)
        self.port_edit.setText(str(suggestion.port) if suggestion.port is not None else "")
        self.http_edit.setText(suggestion.http_path)
        if suggestion.port is not None:
            index = self.verify_box.findData(suggestion.verify)
            if index >= 0:
                self.verify_box.setCurrentIndex(index)
        self._pending_icon = suggestion.icon
        self.form_note.setText(suggestion.message)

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
                icon=self._pending_icon,
            )
        )
        added = name
        self.name_edit.clear()
        self.command_edit.clear()
        self.process_edit.clear()
        self.port_edit.clear()
        self.http_edit.clear()
        self._pending_icon = ""
        self.form_note.setText(f"Added {added}. Save the sequence to keep it.")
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
