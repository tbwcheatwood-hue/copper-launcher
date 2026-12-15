"""System tray integration for Copper Launcher.

Uses ``QSystemTrayIcon`` which talks to the StatusNotifierItem / AppIndicator
host on Linux desktops. When no tray host is available (headless session,
minimal window manager, test environment), the controller degrades to a safe
no-op instead of failing.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from typing import Any

from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from ..config.paths import asset_path

LOGGER = logging.getLogger(__name__)

PINNED_ACTIONS = {
    "launch": ("Launch Sequence", "run"),
    "run": ("Launch Sequence", "run"),
    "recheck": ("Re-check", "recheck"),
    "show": ("Show Window", "show"),
    "quit": ("Quit", "quit"),
}


def is_available() -> bool:
    """True when a Qt system tray host is available."""
    if QApplication.instance() is None:
        return False
    try:
        return bool(QSystemTrayIcon.isSystemTrayAvailable())
    except Exception:
        LOGGER.debug("Tray availability probe failed", exc_info=True)
        return False


def should_minimize_to_tray(state: Any = None) -> bool:
    """Read the minimize-to-tray preference from state or the environment."""
    value = getattr(state, "minimize_to_tray", None)
    if value is None:
        settings = getattr(state, "settings", None)
        if settings is not None:
            value = getattr(settings, "minimize_to_tray", None)
    if value is not None:
        return bool(value)
    env = os.environ.get("COPPER_LAUNCHER_MINIMIZE_TO_TRAY", "").strip().lower()
    return env in {"1", "true", "yes", "on"}


def pinned_entries(state: Any = None, window: Any = None) -> list[str]:
    for source in (state, window):
        if source is None:
            continue
        for attr in ("pinned", "pinned_sequences", "pinned_items"):
            value = getattr(source, attr, None)
            if value:
                return [str(item) for item in value]
    return []


def _profile_names(state: Any) -> list[str]:
    if state is None:
        return []
    getter = getattr(state, "list_profiles", None)
    if callable(getter):
        try:
            return [str(name) for name in getter()]
        except Exception:
            LOGGER.debug("Profile listing failed", exc_info=True)
            return []
    store = getattr(state, "profile_store", None)
    if callable(store):
        store = store()
    getter = getattr(store, "list_profiles", None)
    if callable(getter):
        try:
            return [str(name) for name in getter()]
        except Exception:
            LOGGER.debug("Profile store listing failed", exc_info=True)
    return []


def _profile_name(state: Any) -> str | None:
    if state is None:
        return None
    value = getattr(state, "active_profile", None)
    if callable(value):
        try:
            value = value()
        except Exception:
            LOGGER.debug("active_profile() failed", exc_info=True)
            value = None
    if value:
        return str(value)
    getter = getattr(state, "get_active_profile", None)
    if callable(getter):
        try:
            return str(getter())
        except Exception:
            LOGGER.debug("get_active_profile() failed", exc_info=True)
            return None
    return None


class TrayController:
    """Own the tray icon, its context menu and the window toggle behaviour."""

    def __init__(
        self,
        window: Any = None,
        state: Any = None,
        callbacks: dict[str, Callable] | None = None,
        parent: Any = None,
        pinned: list[str] | None = None,
    ) -> None:
        self.window = window
        self.state = state if state is not None else getattr(window, "state", None)
        self.callbacks = dict(callbacks or {})
        self._pinned_override = list(pinned) if pinned is not None else None
        self._menu: QMenu | None = None
        self._tray: QSystemTrayIcon | None = None
        self._available = False
        if QApplication.instance() is None:
            return
        try:
            self._available = bool(QSystemTrayIcon.isSystemTrayAvailable())
        except Exception:
            LOGGER.debug("Tray availability probe failed", exc_info=True)
            self._available = False
        if not self._available:
            return
        try:
            tray = QSystemTrayIcon(self._load_icon(), parent)
            tray.setToolTip("Copper Launcher")
            tray.activated.connect(self._on_activated)
            self._tray = tray
            self._rebuild_menu()
            tray.setContextMenu(self._menu)
        except Exception:
            LOGGER.debug("Could not create system tray icon", exc_info=True)
            self._tray = None
            self._available = False

    @property
    def available(self) -> bool:
        return self._available and self._tray is not None

    def is_available(self) -> bool:
        return self.available

    def _load_icon(self) -> QIcon:
        icon_path = asset_path("copper-launcher.png")
        if not icon_path.is_file():
            icon_path = asset_path("copper-launcher.svg")
        if icon_path.is_file():
            icon = QIcon(str(icon_path))
            if not icon.isNull():
                return icon
        return QIcon()

    # -- lifecycle ------------------------------------------------------
    def show(self) -> bool:
        if not self.available:
            return False
        self._tray.show()
        return True

    def hide(self) -> None:
        if self._tray is not None:
            self._tray.hide()

    def set_window(self, window: Any) -> None:
        self.window = window
        if self.state is None:
            self.state = getattr(window, "state", None)
        self.update_menu()

    def set_state(self, state: Any) -> None:
        self.state = state
        self.update_menu()

    def _notifications_enabled(self) -> bool:
        if self.state is None:
            return True
        return bool(getattr(self.state, "notifications", True))

    def set_notifications(self, enabled: bool) -> None:
        state = self.state
        error = None
        setter = getattr(state, "set_notifications", None)
        if callable(setter):
            error = setter(bool(enabled))
        elif state is not None:
            try:
                state.notifications = bool(enabled)
            except (AttributeError, TypeError):
                pass
        if error:
            self._call_window(("append_log",), f"Could not save notification setting: {error}")
        self.update_menu()

    def notify(
        self,
        title: str,
        message: str,
        timeout_ms: int = 3500,
        *,
        warning: bool = False,
    ) -> None:
        if not self.available or not self._notifications_enabled():
            return
        try:
            if hasattr(self._tray, "supportsMessages") and self._tray.supportsMessages():
                icon = (
                    QSystemTrayIcon.MessageIcon.Warning
                    if warning
                    else QSystemTrayIcon.MessageIcon.Information
                )
                self._tray.showMessage(title, message, icon, timeout_ms)
            else:
                self._tray.showMessage(title, message)
        except Exception:
            LOGGER.debug("Tray notification failed", exc_info=True)

    # -- window and actions --------------------------------------------
    def show_window(self) -> None:
        handler = self.callbacks.get("show")
        if callable(handler):
            handler()
            return
        window = self.window
        if window is None:
            return
        try:
            from ..linux_desktop import raise_window

            raise_window(window)
        except Exception:
            LOGGER.debug("raise_window failed; falling back to show()", exc_info=True)
            show = getattr(window, "show", None)
            if callable(show):
                show()

    def hide_window(self) -> None:
        handler = self.callbacks.get("hide")
        if callable(handler):
            handler()
            return
        if self.window is not None:
            hide = getattr(self.window, "hide", None)
            if callable(hide):
                try:
                    hide()
                except Exception:
                    LOGGER.debug("Window hide failed", exc_info=True)

    def toggle_window(self) -> None:
        handler = self.callbacks.get("toggle")
        if callable(handler):
            handler()
            return
        window = self.window
        visible = False
        if window is not None:
            is_visible = getattr(window, "isVisible", None)
            if callable(is_visible):
                try:
                    visible = bool(is_visible())
                except Exception:
                    LOGGER.debug("Window visibility check failed", exc_info=True)
        if visible:
            self.hide_window()
        else:
            self.show_window()

    def hide_to_tray(self) -> bool:
        if not self.available:
            return False
        self.hide_window()
        self.notify("Copper Launcher", "Still running in the system tray.")
        return True

    def maybe_minimize_to_tray(self, event: Any = None) -> bool:
        """Hide instead of closing when minimize-to-tray is on. Returns True if hidden."""
        if not self.available or not should_minimize_to_tray(self.state):
            return False
        if event is not None and hasattr(event, "ignore"):
            event.ignore()
        return self.hide_to_tray()

    def _call_window(self, method_names: tuple[str, ...], *args: Any) -> Any:
        window = self.window
        if window is None:
            return None
        for name in method_names:
            method = getattr(window, name, None)
            if callable(method):
                try:
                    return method(*args)
                except Exception:
                    LOGGER.debug("Tray action %s failed", name, exc_info=True)
                    return None
        return None

    def launch_sequence(self) -> None:
        handler = self.callbacks.get("run") or self.callbacks.get("launch")
        if callable(handler):
            handler()
            return
        self._call_window(("start_sequence",))

    def recheck(self) -> None:
        handler = self.callbacks.get("recheck")
        if callable(handler):
            handler()
            return
        self._call_window(("recheck",), True, True)

    def switch_profile(self, name: str) -> None:
        handler = self.callbacks.get("profile")
        if callable(handler):
            handler(name)
            return
        state = self.state
        if state is not None and hasattr(state, "switch_profile"):
            try:
                state.switch_profile(name)
            except Exception as exc:  # noqa: BLE001 - report to user via tray
                LOGGER.warning("Profile switch to %s failed: %s", name, exc)
                self.notify("Copper Launcher", f"Profile '{name}' could not be selected.")
                return
        window = self.window
        if window is not None:
            apply_profile = getattr(window, "apply_profile", None)
            if callable(apply_profile):
                try:
                    apply_profile(name)
                except Exception:  # noqa: BLE001 - report to user via tray
                    LOGGER.debug("Could not refresh window after profile switch", exc_info=True)
            else:
                self._call_window(("rebuild_pipeline",))
        self.update_menu()

    def run_pinned(self, item: str) -> None:
        handler = self.callbacks.get("pinned")
        if callable(handler):
            handler(item)
            return
        action = PINNED_ACTIONS.get(item.lower())
        if action is not None:
            kind = action[1]
            if kind == "run":
                self.launch_sequence()
            elif kind == "recheck":
                self.recheck()
            elif kind == "show":
                self.show_window()
            elif kind == "quit":
                self.quit()
            return
        apps = list(getattr(self.state, "apps", []) or [])
        for index, app in enumerate(apps):
            names = {
                str(app.get("key", "")).casefold(),
                str(app.get("name", "")).casefold(),
            }
            if item.casefold() in names:
                self._call_window(("launch_one",), index)
                return
        self.notify("Copper Launcher", f"Pinned item '{item}' was not found.")

    def quit(self) -> None:
        handler = self.callbacks.get("quit")
        if callable(handler):
            handler()
            return
        window = self.window
        if window is not None:
            close = getattr(window, "request_quit", None) or getattr(window, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    LOGGER.debug("Window close failed", exc_info=True)
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def set_pinned(self, pinned: list[str]) -> None:
        self._pinned_override = list(pinned)
        self.update_menu()

    def _pinned(self) -> list[str]:
        if self._pinned_override is not None:
            return list(self._pinned_override)
        return pinned_entries(self.state, self.window)

    # -- menu -----------------------------------------------------------
    def _on_activated(self, reason: Any) -> None:
        trigger = QSystemTrayIcon.ActivationReason.Trigger
        double = QSystemTrayIcon.ActivationReason.DoubleClick
        if reason in (trigger, double):
            self.toggle_window()

    def _add_action(
        self,
        menu: QMenu,
        label: str,
        callback: Callable,
        *,
        checkable: bool = False,
        checked: bool = False,
    ) -> QAction:
        action = QAction(label, menu)
        if checkable:
            action.setCheckable(True)
            action.setChecked(checked)
        action.triggered.connect(lambda _checked=False, cb=callback: cb())
        menu.addAction(action)
        return action

    def _rebuild_menu(self) -> None:
        if QApplication.instance() is None:
            self._menu = None
            return
        menu = QMenu()
        window = self.window
        visible = False
        if window is not None:
            is_visible = getattr(window, "isVisible", None)
            if callable(is_visible):
                try:
                    visible = bool(is_visible())
                except Exception:
                    LOGGER.debug("Window visibility check failed", exc_info=True)
        self._add_action(menu, "Hide Window" if visible else "Show Window", self.toggle_window)
        menu.addSeparator()
        self._add_action(menu, "Launch Sequence", self.launch_sequence)
        self._add_action(menu, "Re-check", self.recheck)
        self._add_action(
            menu,
            "Desktop Notifications",
            lambda: self.set_notifications(not self._notifications_enabled()),
            checkable=True,
            checked=self._notifications_enabled(),
        )

        profiles = _profile_names(self.state)
        if profiles:
            menu.addSeparator()
            submenu = menu.addMenu("Profiles")
            active = _profile_name(self.state)
            for name in profiles:
                self._add_action(
                    submenu,
                    name,
                    lambda chosen=name: self.switch_profile(chosen),
                    checkable=True,
                    checked=(name == active),
                )

        pinned = self._pinned()
        if pinned:
            menu.addSeparator()
            pinned_menu = menu.addMenu("Pinned")
            apps = list(getattr(self.state, "apps", []) or [])
            for item in pinned:
                label = item
                lowered = item.casefold()
                if lowered in PINNED_ACTIONS:
                    label = PINNED_ACTIONS[lowered][0]
                else:
                    for app in apps:
                        if lowered in {
                            str(app.get("key", "")).casefold(),
                            str(app.get("name", "")).casefold(),
                        }:
                            label = str(app.get("name") or item)
                            break
                self._add_action(
                    pinned_menu,
                    label,
                    lambda chosen=item: self.run_pinned(chosen),
                )

        menu.addSeparator()
        self._add_action(menu, "Quit", self.quit)
        self._menu = menu

    def update_menu(self) -> None:
        if not self.available:
            return
        self._rebuild_menu()
        try:
            self._tray.setContextMenu(self._menu)
        except Exception:
            LOGGER.debug("Could not update tray menu", exc_info=True)


def install_tray(
    window: Any = None,
    state: Any = None,
    callbacks: dict[str, Callable] | None = None,
) -> TrayController | None:
    """Attach a tray icon to the window when a tray host is available."""
    controller = TrayController(window=window, state=state, callbacks=callbacks)
    if not controller.available:
        return None
    controller.show()
    if window is not None:
        try:
            window.tray = controller
        except (AttributeError, RuntimeError):
            LOGGER.debug("Window does not accept tray attribute", exc_info=True)
    return controller
