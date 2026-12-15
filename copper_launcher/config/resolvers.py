"""Discovery and command resolution for built-in and custom programs."""

from __future__ import annotations

import glob
import os
import shlex
import shutil
import subprocess
import threading
from pathlib import Path

from .constants import (
    BRAVE_CANDIDATES,
    BRAVE_EXECUTABLE,
    CLINE_CANDIDATES,
    CLINE_EXECUTABLE,
    CURSOR_CANDIDATES,
    CURSOR_EXECUTABLE,
    CURSOR_GLOBS,
    LEMONADE_EXECUTABLE,
    LEMONADE_GLOBS,
    LEMONADE_PORT,
    LM_STUDIO_EXECUTABLE,
    LM_STUDIO_FLATPAK_ID,
    LM_STUDIO_GLOBS,
    OLLAMA_EXECUTABLE,
    YOUTUBE_MUSIC_EXECUTABLE,
    YOUTUBE_MUSIC_FLATPAKS,
    ZCODE_CANDIDATES,
    ZCODE_EXECUTABLE,
    desktop_file_dirs,
)

_RESOLVED: dict[str, tuple[list[str] | None, list[str]]] = {}
_RESOLVED_LOCK = threading.RLock()


def clear_resolved_cache(key: str | None = None) -> None:
    with _RESOLVED_LOCK:
        if key is None:
            _RESOLVED.clear()
        else:
            _RESOLVED.pop(key, None)


def _which(name: str) -> str | None:
    if not name:
        return None
    path = Path(name).expanduser()
    if path.is_absolute() or name.startswith("."):
        return str(path) if path.is_file() else None
    return shutil.which(name)


def _first_existing(candidates: list[str]) -> str | None:
    for candidate in candidates:
        found = _which(candidate)
        if found:
            return found
    return None


def _glob_matches(patterns: list[str]) -> list[str]:
    found: list[str] = []
    for pattern in patterns:
        found.extend(sorted(glob.glob(os.path.expanduser(pattern))))
    return found


def _flatpak_installed(app_id: str) -> bool:
    flatpak = shutil.which("flatpak")
    if not flatpak:
        return False
    try:
        result = subprocess.run(
            [flatpak, "info", app_id],
            capture_output=True,
            text=True,
            timeout=8,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _desktop_entries():
    for root in desktop_file_dirs():
        if not root.is_dir():
            continue
        yield from root.glob("*.desktop")


def _parse_desktop(path: Path) -> tuple[str | None, list[str]]:
    name = None
    exec_line = None
    in_entry = False
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None, []
    for raw in lines:
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            in_entry = line == "[Desktop Entry]"
            continue
        if not in_entry or not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key == "Name" and name is None:
            name = value.strip()
        elif key == "Exec" and exec_line is None:
            exec_line = value.strip()
    if not exec_line:
        return name, []
    try:
        parts = shlex.split(exec_line)
    except ValueError:
        parts = exec_line.split()
    argv = [part for part in parts if part and not part.startswith("%")]
    return name, argv


def _remember_match_tokens(app: dict, argv: list[str]) -> None:
    for token in argv:
        if token.startswith("--app-id=") and token not in app["cmd_contains"]:
            app["cmd_contains"].append(token)


def _resolve_lmstudio() -> tuple[list[str] | None, list[str]]:
    notes: list[str] = []
    if LM_STUDIO_EXECUTABLE:
        notes.append(LM_STUDIO_EXECUTABLE)
        found = _which(LM_STUDIO_EXECUTABLE)
        if found:
            return [found], notes
    for match in _glob_matches(LM_STUDIO_GLOBS):
        notes.append(match)
        return [match], notes
    for name in ("lm-studio", "lmstudio"):
        notes.append(name)
        found = shutil.which(name)
        if found:
            return [found], notes
    notes.append(f"flatpak:{LM_STUDIO_FLATPAK_ID}")
    if _flatpak_installed(LM_STUDIO_FLATPAK_ID):
        return ["flatpak", "run", LM_STUDIO_FLATPAK_ID], notes
    lms = shutil.which("lms")
    notes.append("lms")
    if lms:
        return [lms, "server", "start"], notes
    return None, notes


def _resolve_ollama() -> tuple[list[str] | None, list[str]]:
    notes = [OLLAMA_EXECUTABLE or "ollama"]
    found = _which(OLLAMA_EXECUTABLE or "ollama")
    if not found:
        return None, notes
    return [found, "serve"], notes


def _resolve_lemonade() -> tuple[list[str] | None, list[str]]:
    notes: list[str] = []
    port = str(LEMONADE_PORT)
    if LEMONADE_EXECUTABLE:
        notes.append(LEMONADE_EXECUTABLE)
        found = _which(LEMONADE_EXECUTABLE)
        if found:
            return [found, "--port", port], notes
    for match in _glob_matches(LEMONADE_GLOBS):
        notes.append(match)
        return [match, "--port", port], notes
    lemond = shutil.which("lemond")
    notes.append("lemond")
    if lemond:
        return [lemond, "--port", port], notes
    server = shutil.which("lemonade-server")
    notes.append("lemonade-server")
    if server:
        return [server, "serve", "--port", port], notes
    return None, notes


def _resolve_youtube() -> tuple[list[str] | None, list[str]]:
    notes: list[str] = []
    if YOUTUBE_MUSIC_EXECUTABLE:
        notes.append(YOUTUBE_MUSIC_EXECUTABLE)
        if Path(YOUTUBE_MUSIC_EXECUTABLE).expanduser().is_file() or shutil.which(
            YOUTUBE_MUSIC_EXECUTABLE
        ):
            argv = shlex.split(os.path.expanduser(YOUTUBE_MUSIC_EXECUTABLE))
            return argv, notes
    for name in ("youtube-music", "youtube-music-desktop"):
        notes.append(name)
        found = shutil.which(name)
        if found:
            return [found], notes
    desktop_hits: list[list[str]] = []
    for path in _desktop_entries():
        name, argv = _parse_desktop(path)
        if name == "YouTube Music" and argv:
            notes.append(str(path))
            desktop_hits.append(argv)
    if desktop_hits:
        preferred = next(
            (
                argv
                for argv in desktop_hits
                if any(part.startswith("--app-id=") for part in argv)
            ),
            desktop_hits[0],
        )
        return preferred, notes
    for app_id in YOUTUBE_MUSIC_FLATPAKS:
        notes.append(f"flatpak:{app_id}")
        if _flatpak_installed(app_id):
            return ["flatpak", "run", app_id], notes
    return None, notes


def _resolve_from_candidates(
    override: str,
    candidates: list[str],
    globs_list: list[str] | None = None,
) -> tuple[list[str] | None, list[str]]:
    notes: list[str] = []
    if override:
        notes.append(override)
        found = _which(override)
        if found:
            return [found], notes
    for match in _glob_matches(globs_list or []):
        notes.append(match)
        return [match], notes
    for candidate in candidates:
        notes.append(candidate)
        found = _which(candidate)
        if found:
            return [found], notes
    return None, notes


RESOLVERS = {
    "lmstudio": _resolve_lmstudio,
    "ollama": _resolve_ollama,
    "lemonade": _resolve_lemonade,
    "youtube": _resolve_youtube,
    "brave": lambda: _resolve_from_candidates(BRAVE_EXECUTABLE, BRAVE_CANDIDATES),
    "cursor": lambda: _resolve_from_candidates(
        CURSOR_EXECUTABLE, CURSOR_CANDIDATES, CURSOR_GLOBS
    ),
    "cline": lambda: _resolve_from_candidates(CLINE_EXECUTABLE, CLINE_CANDIDATES),
    "zcode": lambda: _resolve_from_candidates(ZCODE_EXECUTABLE, ZCODE_CANDIDATES),
}


def _resolve_command_string(command: str) -> tuple[list[str] | None, list[str]]:
    command = (command or "").strip()
    if not command:
        return None, ["(empty command)"]
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        return None, [f"{command} ({exc})"]
    return (argv or None), [command]


def resolved_command(
    app: dict, refresh: bool = False
) -> tuple[list[str] | None, list[str]]:
    key = app["key"]
    if not refresh:
        with _RESOLVED_LOCK:
            cached = _RESOLVED.get(key)
        if cached is not None:
            return cached
    if app.get("custom"):
        argv, notes = _resolve_command_string(app.get("command", ""))
    else:
        resolver = RESOLVERS.get(key)
        if resolver is None:
            argv, notes = None, [f"unknown built-in program: {key}"]
        else:
            argv, notes = resolver()
    if argv:
        _remember_match_tokens(app, argv)
    with _RESOLVED_LOCK:
        _RESOLVED[key] = (argv, notes)
    return argv, notes
