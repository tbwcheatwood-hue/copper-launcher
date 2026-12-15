"""Application bootstrap and lifecycle for Copper Launcher.

Native PySide6 (Qt 6) desktop app. Use ``--auto-start`` to run the launch
sequence after the window opens and ``--smoke`` for a headless startup check.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from . import __version__
from .config.constants import AUTO_START_FLAG, INSTALL_HELP
from .core import ipc
from .core.state import LauncherState


def _parse_flags(args: list[str]) -> dict[str, bool]:
    return {
        "auto_start": AUTO_START_FLAG in args or "--auto-start" in args,
        "smoke": "--smoke" in args,
        "background": "--background" in args or "--daemon" in args,
        "minimize_to_tray": "--minimize-to-tray" in args,
    }


def _show_running_instance(path: Path | str | None = None) -> bool:
    """Ask an already running launcher window to show itself."""
    try:
        response = ipc.send_request("show", socket_path=path, timeout=1.5)
    except ipc.IPCError:
        return False
    return bool(response.get("ok"))


def _run_smoke(window, app) -> int:
    """Create the window, run one background check, then quit cleanly."""
    window.show()
    window.recheck(refresh=False, announce=False)
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        app.processEvents()
        worker = window._check
        if worker is not None and not worker.isRunning():
            app.processEvents()
            break
        time.sleep(0.02)
    worker = window._check
    if worker is not None and worker.isRunning():
        worker.cancel()
        worker.wait(1500)
        window.close()
        app.processEvents()
        sys.stderr.write("Copper Launcher smoke check timed out.\n")
        return 1
    window.close()
    app.processEvents()
    print("Copper Launcher smoke check passed.")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run Copper Launcher. ``argv`` excludes the program name."""
    args = list(sys.argv[1:] if argv is None else argv)
    if "--help" in args or "-h" in args:
        print(__doc__)
        return 0
    if "--version" in args:
        print(f"Copper Launcher {__version__}")
        return 0

    flags = _parse_flags(args)
    auto_start = flags["auto_start"]
    smoke = flags["smoke"]
    background = flags["background"]
    minimize_to_tray = flags["minimize_to_tray"]
    if smoke:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    try:
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication

        from .linux_desktop import configure_desktop_identity, configure_high_dpi
        from .ui.fonts import configure_app_font
        from .ui.ipc_bridge import attach_ipc
        from .ui.main_window import CopperLauncher
        from .ui.theme import apply_palette
        from .ui.tray import install_tray
    except ImportError:
        sys.stderr.write(INSTALL_HELP)
        return 1

    configure_high_dpi()
    configure_desktop_identity()
    qt_argv = [sys.argv[0]] if smoke else [sys.argv[0], *args]
    app = QApplication(qt_argv)
    configure_desktop_identity(app)
    app.setStyle("Fusion")
    configure_app_font(app)
    apply_palette(app)

    state = LauncherState()
    state.minimize_to_tray = bool(minimize_to_tray or background)
    window = CopperLauncher(state)
    ipc_server = attach_ipc(window, state)
    if ipc_server is None and _show_running_instance():
        window.close()
        return 0
    tray = install_tray(window, state)
    window.tray = tray

    if smoke:
        try:
            return _run_smoke(window, app)
        finally:
            if ipc_server is not None:
                ipc_server.stop()

    tray_available = bool(tray is not None and getattr(tray, "available", False))
    if background and tray_available:
        window.hide()
    else:
        window.show()
    QTimer.singleShot(250, lambda: window.recheck(refresh=True, announce=not auto_start))
    if auto_start:
        window.append_log("Auto-start is on. Launch sequence begins after the window is up.")
        QTimer.singleShot(700, window.start_sequence)
    return app.exec()
