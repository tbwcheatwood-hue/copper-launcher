"""Application bootstrap and lifecycle for Copper Launcher.

Native PySide6 (Qt 6) desktop app. Use ``--auto-start`` to run the launch
sequence after the window opens and ``--smoke`` for a headless startup check.
"""

from __future__ import annotations

import os
import sys
import time

from . import __version__
from .config.constants import AUTO_START_FLAG, INSTALL_HELP
from .core.state import LauncherState


def _parse_flags(args: list[str]) -> tuple[bool, bool]:
    auto_start = AUTO_START_FLAG in args or "--auto-start" in args
    smoke = "--smoke" in args
    return auto_start, smoke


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

    auto_start, smoke = _parse_flags(args)
    if smoke:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    try:
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication

        from .ui.fonts import configure_app_font
        from .ui.main_window import CopperLauncher
        from .ui.theme import apply_palette
    except ImportError:
        sys.stderr.write(INSTALL_HELP)
        return 1

    QApplication.setApplicationName("Copper Launcher")
    QApplication.setDesktopFileName("copper-launcher")
    qt_argv = [sys.argv[0]] if smoke else [sys.argv[0], *args]
    app = QApplication(qt_argv)
    app.setStyle("Fusion")
    configure_app_font(app)
    apply_palette(app)

    state = LauncherState()
    window = CopperLauncher(state)
    if smoke:
        return _run_smoke(window, app)

    window.show()
    QTimer.singleShot(250, lambda: window.recheck(refresh=True, announce=not auto_start))
    if auto_start:
        window.append_log("Auto-start is on. Launch sequence begins after the window is up.")
        QTimer.singleShot(700, window.start_sequence)
    return app.exec()
