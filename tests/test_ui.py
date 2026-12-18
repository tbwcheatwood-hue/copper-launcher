"""Offscreen Qt tests for window wiring, tray behavior, and shortcuts."""

from __future__ import annotations

import copy
import os
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QApplication, QWidget

from copper_launcher.config.catalog import DEFAULT_APPS
from copper_launcher.core.ownership import OwnedProcess
from copper_launcher.core.state import LauncherState
from copper_launcher.ui.deck_profiles import ProfileSelector
from copper_launcher.ui.ipc_bridge import _profile_names
from copper_launcher.ui.main_window import CopperLauncher
from copper_launcher.ui.tray import TrayController


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _window(apps: list[dict] | None = None) -> CopperLauncher:
    _app()
    config_dir = Path(os.environ["COPPER_LAUNCHER_CONFIG_DIR"])
    state = LauncherState(
        apps=apps if apps is not None else [copy.deepcopy(DEFAULT_APPS[0])],
        sequence_path=config_dir / "sequence.json",
    )
    return CopperLauncher(state)


def _close(window: CopperLauncher) -> None:
    window.request_quit()
    _app().processEvents()


class _Event:
    def __init__(self) -> None:
        self.ignored = False
        self.accepted = False

    def ignore(self) -> None:
        self.ignored = True

    def accept(self) -> None:
        self.accepted = True


class _FakeTray:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def maybe_minimize_to_tray(self, event) -> bool:
        event.ignore()
        return True

    def notify(self, title: str, message: str, timeout_ms: int = 3500, *, warning: bool = False):
        self.calls.append((title, message, warning))


class _FakeOwnership:
    def __init__(self, entries: list[OwnedProcess] | None = None) -> None:
        self.entries = list(entries or [])
        self.last = list(entries or [])
        self.forgotten: list[int] = []

    def live_entries(self, *, key=None, run_id=None):
        return [entry for entry in self.entries if key is None or entry.key == key]

    def last_run_entries(self):
        return list(self.last)

    def has_undoable(self) -> bool:
        return bool(self.last)

    def forget(self, pids) -> None:
        self.forgotten.extend(pids)
        self.entries = [entry for entry in self.entries if entry.pid not in set(pids)]
        self.last = [entry for entry in self.last if entry.pid not in set(pids)]


def test_main_canvas_has_no_step_log_panels():
    window = _window()
    try:
        assert not hasattr(window, "log_panel")
        assert window.findChildren(QWidget, "sequenceLogPanel") == []
        assert window.findChildren(QWidget, "stepLogPane") == []
        assert window.log_view is not None
    finally:
        _close(window)


def test_close_minimizes_to_tray_but_request_quit_really_closes():
    window = _window()
    try:
        window.tray = _FakeTray()
        event = _Event()
        window.closeEvent(event)
        assert event.ignored is True
        assert window._closing is False

        window.request_quit()
        _app().processEvents()
        assert window._closing is True
    finally:
        if not window._closing:
            _close(window)


def test_profile_selector_and_ipc_profile_fallback():
    selector = ProfileSelector()
    seen: list[str] = []
    selector.profile_changed.connect(seen.append)
    selector.set_profiles(["Default", "Dev"], "Default")
    selector.combo.setCurrentText("Dev")
    assert seen == ["Dev"]
    assert selector.current_profile() == "Dev"

    class Store:
        def list_profiles(self):
            return ["Default", "Dev"]

    class State:
        def profile_store(self):
            return Store()

    assert _profile_names(State()) == ["Default", "Dev"]


def test_stop_worker_stops_only_owned_processes_and_reports_others(monkeypatch):
    window = _window()
    try:
        owned = OwnedProcess(
            key="app",
            name="App",
            pid=200,
            create_time=1.0,
            run_id="run",
            started_at=1.0,
        )
        window.ownership = _FakeOwnership([owned])
        monkeypatch.setattr(window, "_matching_pids", lambda app: [200, 201])
        stopped: list[int] = []
        monkeypatch.setattr(
            "copper_launcher.ui.main_window.terminate_process_group",
            lambda pid, grace_sec=3.0: stopped.append(pid) or True,
        )
        result = window._stop_worker(
            [("app", "App", {"basenames": ["app"], "cmd_contains": [], "cmd_excludes": []})],
            False,
        )
        assert stopped == [200]
        assert any("Stopped App (pid 200)." in msg for msg in result["messages"])
        assert any("Left other matching process" in msg and "201" in msg for msg in result["messages"])
        assert window.ownership.forgotten == [200]
    finally:
        _close(window)


def test_stop_worker_reports_errors_and_leaves_unowned_processes(monkeypatch):
    window = _window()
    try:
        monkeypatch.setattr(window, "_matching_pids", lambda app: [301])
        window.ownership = _FakeOwnership([])
        result = window._stop_worker(
            [("app", "App", {"basenames": ["app"], "cmd_contains": [], "cmd_excludes": []})],
            False,
        )
        assert any("No launcher-owned process" in msg and "301" in msg for msg in result["messages"])

        owned = OwnedProcess(
            key="app", name="App", pid=301, create_time=1.0, run_id="run", started_at=1.0
        )
        window.ownership = _FakeOwnership([owned])

        def fail(pid, grace_sec=3.0):
            raise OSError("denied")

        monkeypatch.setattr("copper_launcher.ui.main_window.terminate_process_group", fail)
        result = window._stop_worker(
            [("app", "App", {"basenames": ["app"], "cmd_contains": [], "cmd_excludes": []})],
            False,
        )
        assert any("Could not stop App (pid 301): denied" in msg for msg in result["messages"])
    finally:
        _close(window)


def test_undo_last_run_stops_reverse_order_and_disables_button(monkeypatch):
    window = _window()
    try:
        entries = [
            OwnedProcess("app", "App", 10, 1.0, "run", 1.0),
            OwnedProcess("app", "App", 20, 1.0, "run", 2.0),
        ]
        window.ownership = _FakeOwnership(entries)
        window._refresh_undo_button()
        assert window.undo_button.isEnabled() is True
        stopped: list[int] = []
        monkeypatch.setattr(
            "copper_launcher.ui.main_window.terminate_process_group",
            lambda pid, grace_sec=3.0: stopped.append(pid) or True,
        )
        result = window._undo_worker(entries)
        assert stopped == [20, 10]
        assert any("Undid App (pid 20)." in msg for msg in result["messages"])
        assert window.ownership.forgotten == [20, 10]
        window._refresh_undo_button()
        assert window.undo_button.isEnabled() is False

        fresh = OwnedProcess("app", "App", 30, 1.0, "run2", 3.0)
        window.ownership = _FakeOwnership([fresh])
        window._refresh_undo_button()
        assert window.undo_button.isEnabled() is True
        window.undo_last_run()
        assert window.undo_button.isEnabled() is False
        window._tasks.join_all(timeout=1.0)
        _app().processEvents()
        assert "Undid App (pid 30)." in window.log_view.toPlainText()
        assert window.undo_button.isEnabled() is False

        window.state.set_notifications(True)
        window.undo_last_run()
        assert "Nothing from the last run is still running." in window.log_view.toPlainText()
    finally:
        _close(window)


def test_shortcuts_and_accessibility_names():
    window = _window()
    try:
        for letter in ("R", "S", "D", "P", "U"):
            action = window._shortcut_actions[letter]
            assert action.shortcut() == QKeySequence(letter)
        assert window.recheck_button.accessibleName() == "Re-check"
        assert window.launch_button.accessibleName() == "Launch Sequence"
        assert window.undo_button.accessibleName() == "Undo run"
        card = window.cards[0]
        assert card.launch_button.accessibleName() == f"Launch {card.app['name']}"
        assert card.remove_button.accessibleName() == f"Remove {card.app['name']}"
        assert window.profile_selector.combo.accessibleName() == "Active profile"
        assert window.telemetry_toggle.accessibleName() == "Telemetry"
        assert "currently on" in window.telemetry_toggle.accessibleDescription()
        assert window.undo_button.isEnabled() is False

        called: list[str] = []
        window.undo_button.setEnabled(True)
        handler = window._shortcut_handler(window.undo_button, lambda: called.append("run"))
        handler()
        assert called == ["run"]
        window.undo_button.setEnabled(False)
        handler()
        assert called == ["run"]
    finally:
        _close(window)


def test_launch_completion_and_worker_messages_notify_tray():
    window = _window()
    try:
        tray = _FakeTray()
        window.tray = tray
        card = window.cards[0]
        card.set_status("Verified Running")
        window._launch = SimpleNamespace(dry_run=False, indices=[0])
        window._on_launch_thread_done()
        assert any("Launch finished" in call[1] and call[2] is False for call in tray.calls)

        tray.calls.clear()
        window._launch = SimpleNamespace(dry_run=False, indices=[0])
        card.set_status("Failed")
        window._on_launch_thread_done()
        assert any("failures" in call[1] and call[2] is True for call in tray.calls)

        tray.calls.clear()
        window._on_worker_notified("Step needs attention")
        assert tray.calls == [("Copper Launcher", "Step needs attention", False)]
        assert "Notification: Step needs attention" in window.log_view.toPlainText()
    finally:
        _close(window)


def test_tray_notifications_setting_controls_notifications(tmp_path):
    _app()
    state = LauncherState(apps=[], sequence_path=tmp_path / "sequence.json")
    tray = TrayController.__new__(TrayController)
    tray.window = None
    tray.state = state
    tray.callbacks = {}
    tray._available = True
    tray._menu = None
    tray._pinned_override = None

    class FakeIcon:
        def __init__(self):
            self.shown: list[tuple] = []

        def supportsMessages(self):
            return True

        def showMessage(self, *args):
            self.shown.append(args)

        def setContextMenu(self, menu):
            self.menu = menu

    tray._tray = FakeIcon()
    tray.notify("Copper Launcher", "one")
    assert len(tray._tray.shown) == 1
    state.set_notifications(False)
    tray.notify("Copper Launcher", "two")
    assert len(tray._tray.shown) == 1
    tray.set_notifications(True)
    assert state.notifications is True
    tray.notify("Copper Launcher", "three", warning=True)
    assert len(tray._tray.shown) == 2
    assert tray._tray.shown[-1][2].name == "Warning"


def test_sequence_editor_pickers_detect_and_icon(monkeypatch):
    from copper_launcher.core.discovery import DesktopApp, RunningProcess
    from copper_launcher.ui import sequence_editor

    installed = [
        DesktopApp("Notes", "gedit notes.txt", "gedit", "org.gnome.Notes", "notes.desktop")
    ]
    processes = [RunningProcess("notes", 555, "notes", "notes --new")]
    monkeypatch.setattr(sequence_editor, "discover_desktop_apps", lambda: installed)
    monkeypatch.setattr(sequence_editor, "discover_running_processes", lambda: processes)
    dialog = sequence_editor.SequenceDialog(_window_state())
    try:
        dialog.installed_combo.setCurrentIndex(0)
        dialog._fill_from_installed()
        assert dialog.name_edit.text() == "Notes"
        assert dialog.command_edit.text() == "gedit notes.txt"
        assert dialog.process_edit.text() == "gedit"
        assert dialog._pending_icon == "org.gnome.Notes"

        dialog.process_combo.setCurrentIndex(0)
        dialog._fill_from_process()
        assert dialog.name_edit.text() == "Notes"
        assert dialog.command_edit.text() == "notes --new"
        assert dialog.process_edit.text() == "notes"
        assert dialog._pending_icon == ""

        dialog.command_edit.setText("copper-demo --port 9000")
        dialog.name_edit.clear()
        dialog._detect()
        assert dialog.name_edit.text() == "Copper Demo"
        assert dialog.process_edit.text() == "copper-demo"
        assert dialog.port_edit.text() == "9000"
        assert dialog.verify_box.currentData() == "process_or_port"

        dialog._add_custom()
        added = dialog.items[-1]
        assert added["custom"] is True
        assert added["name"] == "Copper Demo"
        assert added["port"] == 9000
    finally:
        dialog.reject()
        _app().processEvents()


def test_sequence_editor_installed_app_keeps_icon(monkeypatch):
    from copper_launcher.core.discovery import DesktopApp
    from copper_launcher.ui import sequence_editor

    monkeypatch.setattr(sequence_editor, "discover_desktop_apps", lambda: [])
    monkeypatch.setattr(sequence_editor, "discover_running_processes", lambda: [])
    dialog = sequence_editor.SequenceDialog(_window_state())
    try:
        dialog._installed_apps = [
            DesktopApp("Notes", "gedit", "gedit", "org.gnome.Notes", "notes.desktop")
        ]
        dialog._fill_fields(
            name="Notes",
            command="gedit",
            process="gedit",
            icon="org.gnome.Notes",
        )
        dialog._add_custom()
        assert dialog.items[-1]["icon"] == "org.gnome.Notes"
    finally:
        dialog.reject()
        _app().processEvents()


def _window_state():
    config_dir = Path(os.environ["COPPER_LAUNCHER_CONFIG_DIR"])
    return LauncherState(
        apps=[copy.deepcopy(DEFAULT_APPS[0])],
        sequence_path=config_dir / "sequence.json",
    )
