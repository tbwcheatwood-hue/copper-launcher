"""Linux desktop integration helpers for X11 and Wayland.

The functions here are safe to import without a display. Qt is imported lazily
inside each function so CLI commands and tests stay headless.
"""

from __future__ import annotations

from typing import Any

APP_ID = "copper-launcher"
APP_NAME = "Copper Launcher"


def configure_high_dpi() -> None:
    """Request clean fractional HiDPI scaling. Call before QApplication exists."""
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QGuiApplication
    except ImportError:
        return
    try:
        rounding = Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        QGuiApplication.setHighDpiScaleFactorRoundingPolicy(rounding)
    except (AttributeError, RuntimeError, ValueError):
        pass


def configure_desktop_identity(app: Any = None) -> None:
    """Set the application name, desktop app id and WM_CLASS hints.

    ``copper-launcher`` matches ``copper-launcher.desktop`` (``StartupWMClass``)
    and the Wayland app id. Safe to call before or after QApplication creation.
    """
    try:
        from PySide6.QtGui import QGuiApplication
    except ImportError:
        return
    target = app if app is not None else QGuiApplication.instance()
    if target is None:
        QGuiApplication.setApplicationName(APP_ID)
        QGuiApplication.setApplicationDisplayName(APP_NAME)
        QGuiApplication.setDesktopFileName(APP_ID)
        return
    try:
        target.setApplicationName(APP_ID)
        target.setApplicationDisplayName(APP_NAME)
        target.setDesktopFileName(APP_ID)
    except (AttributeError, RuntimeError):
        pass
    try:
        from PySide6.QtCore import QCoreApplication

        QCoreApplication.setOrganizationName(APP_NAME)
        QCoreApplication.setOrganizationDomain("copper-launcher.local")
    except (ImportError, AttributeError, RuntimeError):
        pass


def raise_window(window: Any) -> bool:
    """Safely show, raise and focus the main window on Wayland or X11.

    Wayland compositors may refuse programmatic activation; we request focus
    without forcing geometry so the request never blocks or crashes the app.
    """
    if window is None:
        return False
    shown = False
    try:
        is_minimized = getattr(window, "isMinimized", None)
        if callable(is_minimized) and is_minimized():
            show_normal = getattr(window, "showNormal", None)
            if callable(show_normal):
                show_normal()
                shown = True
        is_visible = getattr(window, "isVisible", None)
        if callable(is_visible) and not is_visible():
            show = getattr(window, "show", None)
            if callable(show):
                show()
                shown = True
        for method_name in ("raise_", "activateWindow"):
            method = getattr(window, method_name, None)
            if callable(method):
                method()
                shown = True
    except (RuntimeError, AttributeError, TypeError):
        return shown
    # Wayland: ask the compositor to activate the surface; xdg-activation may
    # ignore this, which is acceptable and does not raise.
    try:
        handle_fn = getattr(window, "windowHandle", None)
        handle = handle_fn() if callable(handle_fn) else None
        if handle is not None and hasattr(handle, "requestActivate"):
            handle.requestActivate()
    except (RuntimeError, AttributeError):
        pass
    return shown

