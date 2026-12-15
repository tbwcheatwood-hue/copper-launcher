"""Static defaults and shared constants for Copper Launcher."""

from __future__ import annotations

from pathlib import Path

AUTO_START_FLAG = "--auto-start"
STOP_ON_FAILURE = False
VERIFY_TIMEOUT_SEC = 20
LAUNCH_GAP_SEC = 5
TELEMETRY_INTERVAL_MS = 2000
HTTP_TIMEOUT_SEC = 0.8
LOG_MAX_BYTES = 1_000_000
LOG_MAX_AGE_DAYS = 30

# Optional absolute overrides. Leave "" to auto-detect.
LM_STUDIO_EXECUTABLE = ""
OLLAMA_EXECUTABLE = ""
LEMONADE_EXECUTABLE = ""
YOUTUBE_MUSIC_EXECUTABLE = ""
BRAVE_EXECUTABLE = ""
CURSOR_EXECUTABLE = ""
CLINE_EXECUTABLE = ""
ZCODE_EXECUTABLE = ""

LM_STUDIO_PORT = 1234
OLLAMA_PORT = 11434
# Current `lemonade` builds default to 13305. The launcher binds LEMONADE_PORT
# and still treats 13305 as already-running so it does not start a second copy.
LEMONADE_PORT = 8000
LEMONADE_ALT_PORTS = [13305]

LM_STUDIO_FLATPAK_ID = "ai.lmstudio.lm-studio"
OLLAMA_SERVICE = "ollama"
# Brave PWA id for YouTube Music on this machine. A matching desktop file wins
# when its Exec line carries a different --app-id.
YOUTUBE_MUSIC_APP_ID = "cinhimbnkkaeohfgghhklpknlkffjgod"

LM_STUDIO_GLOBS = [
    "~/Applications/LM-Studio*.AppImage",
    "~/Applications/lm-studio*.AppImage",
    "~/Applications/LM Studio*.AppImage",
    "~/Downloads/LM-Studio*.AppImage",
    "~/Downloads/lm-studio*.AppImage",
    "~/Downloads/*LM*Studio*.AppImage",
    "~/.local/bin/LM-Studio*.AppImage",
    "~/.local/bin/lm-studio*.AppImage",
]
LEMONADE_GLOBS = [
    "~/Applications/lemonade*.AppImage",
    "~/Applications/Lemonade*.AppImage",
    "~/Downloads/lemonade*.AppImage",
    "~/Downloads/Lemonade*.AppImage",
]
CURSOR_GLOBS = [
    "~/Applications/cursor*.AppImage",
    "~/Applications/Cursor*.AppImage",
    "~/Downloads/cursor*.AppImage",
    "~/Downloads/Cursor*.AppImage",
]
YOUTUBE_MUSIC_FLATPAKS = [
    "app.ytmdesktop.ytmdesktop",
    "com.github.th_ch.youtube_music",
]
BRAVE_CANDIDATES = ["brave-browser", "brave-browser-stable", "brave"]
CURSOR_CANDIDATES = ["/usr/share/cursor/cursor", "cursor"]
CLINE_CANDIDATES = ["cline-app", "/usr/bin/cline-app"]
ZCODE_CANDIDATES = ["/opt/ZCode/zcode", "zcode"]


def desktop_file_dirs() -> list[Path]:
    """Application directories searched for .desktop entries."""
    home = Path.home()
    return [
        home / ".local/share/applications",
        Path("/usr/share/applications"),
        Path("/var/lib/flatpak/exports/share/applications"),
        home / ".local/share/flatpak/exports/share/applications",
    ]


PENDING = "Pending"
CHECKING = "Checking..."
LAUNCHING = "Launching..."
VERIFIED = "Verified Running"
FAILED = "Failed"

INSTALL_HELP = """\
Copper Launcher needs PySide6, psutil, and requests.

    python3 -m venv .venv
    .venv/bin/pip install -r requirements.txt
    .venv/bin/python copper_launcher.py
"""
