"""Built-in program catalog and constructors."""

from __future__ import annotations

import copy
import shlex
import uuid
from pathlib import Path

from .constants import (
    BRAVE_CANDIDATES,
    CLINE_CANDIDATES,
    CURSOR_CANDIDATES,
    CURSOR_GLOBS,
    LEMONADE_ALT_PORTS,
    LEMONADE_PORT,
    LM_STUDIO_PORT,
    OLLAMA_PORT,
    VERIFY_TIMEOUT_SEC,
    YOUTUBE_MUSIC_APP_ID,
    ZCODE_CANDIDATES,
)


def _app(
    key: str,
    name: str,
    short: str,
    mark: str,
    process_label: str,
    verify: str,
    port: int | None = None,
    alt_ports: list[int] | None = None,
    http_path: str | None = None,
    basenames: list[str] | None = None,
    cmd_contains: list[str] | None = None,
    cmd_excludes: list[str] | None = None,
    timeout: int = VERIFY_TIMEOUT_SEC,
) -> dict:
    detail_bits = []
    if port:
        detail_bits.append(f"port {port}")
    detail_bits.append(process_label)
    return {
        "key": key,
        "name": name,
        "short": short,
        "mark": mark,
        "process_label": process_label,
        "detail": " · ".join(detail_bits),
        "verify": verify,
        "port": port,
        "alt_ports": list(alt_ports or []),
        "http_path": http_path,
        "basenames": list(basenames or []),
        "cmd_contains": list(cmd_contains or []),
        "cmd_excludes": list(cmd_excludes or []),
        "timeout": timeout,
    }


# Built-in catalog. The live sequence is loaded from sequence.json and can drop
# these or add custom programs.
DEFAULT_APPS: list[dict] = [
    _app(
        "lmstudio",
        "LM Studio",
        "LM",
        "LM",
        "lm-studio",
        "process_or_port",
        port=LM_STUDIO_PORT,
        http_path="/v1/models",
        basenames=["lm-studio", "lmstudio", "LM-Studio"],
        cmd_contains=["ai.lmstudio.lm-studio", "LM-Studio", "lm-studio", "lmstudio"],
        cmd_excludes=["--type="],
        timeout=25,
    ),
    _app(
        "ollama",
        "Ollama",
        "Ollama",
        "Ol",
        "ollama",
        "http",
        port=OLLAMA_PORT,
        http_path="/api/tags",
        basenames=["ollama"],
        cmd_contains=["ollama serve"],
        timeout=20,
    ),
    _app(
        "lemonade",
        "Lemonade",
        "Lemon",
        "Le",
        "lemond",
        "process_or_port",
        port=LEMONADE_PORT,
        alt_ports=LEMONADE_ALT_PORTS,
        basenames=["lemond", "lemonade-server"],
        cmd_contains=["lemonade-server", "lemond"],
        timeout=20,
    ),
    _app(
        "youtube",
        "YouTube Music",
        "Music",
        "YT",
        "youtube-music",
        "process",
        basenames=["youtube-music", "youtube-music-desktop"],
        cmd_contains=[
            f"--app-id={YOUTUBE_MUSIC_APP_ID}",
            "music.youtube.com",
        ],
        cmd_excludes=["--type="],
        timeout=15,
    ),
    _app(
        "brave",
        "Brave",
        "Brave",
        "Br",
        "brave-browser",
        "process",
        basenames=["brave", "brave-browser", "brave-browser-stable"],
        cmd_excludes=["--type=", "--app-id="],
        timeout=15,
    ),
    _app(
        "cursor",
        "Cursor",
        "Cursor",
        "Cu",
        "cursor",
        "process",
        basenames=["cursor"],
        cmd_contains=["/usr/share/cursor/cursor", "cursor.AppImage"],
        cmd_excludes=["--type=", "copper_launcher.py"],
        timeout=20,
    ),
    _app(
        "cline",
        "Cline",
        "Cline",
        "Cl",
        "cline-app",
        "process",
        basenames=["cline-app"],
        cmd_contains=["/usr/bin/cline-app"],
        cmd_excludes=["--type="],
        timeout=20,
    ),
    _app(
        "zcode",
        "ZCode",
        "ZCode",
        "ZC",
        "zcode",
        "process",
        basenames=["zcode", "ZCode"],
        cmd_contains=["/opt/ZCode/zcode"],
        cmd_excludes=["--type="],
        timeout=20,
    ),
]


def default_sequence() -> list[dict]:
    """Return a deep copy of the built-in lineup."""
    return [copy.deepcopy(app) for app in DEFAULT_APPS]


def clone_builtin(key: str) -> dict | None:
    for app in DEFAULT_APPS:
        if app["key"] == key:
            return copy.deepcopy(app)
    return None


# Backwards-compatible private alias.
_clone_builtin = clone_builtin


def make_custom_app(
    *,
    name: str,
    command: str,
    process: str = "",
    port: int | None = None,
    verify: str = "process",
    http_path: str = "",
    key: str | None = None,
) -> dict:
    """Build a user-added program. `command` is a shell-style argument string."""
    name = name.strip() or "Program"
    command = command.strip()
    process_name = process.strip()
    if not process_name:
        argv, _notes = _split_command(command)
        process_name = Path(argv[0]).name if argv else name
    if verify not in {"process", "process_or_port", "http"}:
        verify = "process"
    mark = "".join(part[0] for part in name.split()[:2] if part).upper()[:2] or "Pr"
    app = _app(
        key or f"custom-{uuid.uuid4().hex[:8]}",
        name,
        name.split()[0][:10],
        mark,
        process_name,
        verify,
        port=port,
        http_path=http_path.strip() or ("/" if verify == "http" else None),
        basenames=[process_name],
        cmd_contains=[process_name],
        cmd_excludes=["--type="],
    )
    app["custom"] = True
    app["command"] = command
    return app


def _split_command(command: str) -> tuple[list[str] | None, list[str]]:
    command = (command or "").strip()
    if not command:
        return None, ["(empty command)"]
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        return None, [f"{command} ({exc})"]
    return (argv or None), [command]
