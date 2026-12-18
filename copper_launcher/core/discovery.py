"""Discover installed desktop apps, running processes, and command details."""

from __future__ import annotations

import os
import re
import shlex
import shutil
from dataclasses import dataclass
from pathlib import Path

import psutil

from ..config.constants import desktop_file_dirs

_FIELD_CODE_RE = re.compile(r"%[fFuUdDnNickvm]")
_FIELD_TOKENS = {
    "%f",
    "%F",
    "%u",
    "%U",
    "%d",
    "%D",
    "%n",
    "%N",
    "%i",
    "%c",
    "%k",
    "%v",
    "%m",
}
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


@dataclass(frozen=True)
class DesktopApp:
    name: str
    command: str
    process: str
    icon: str = ""
    desktop_id: str = ""


@dataclass(frozen=True)
class RunningProcess:
    name: str
    pid: int
    process: str
    command: str


@dataclass(frozen=True)
class CommandSuggestion:
    name: str
    command: str
    process: str
    port: int | None = None
    http_path: str = ""
    verify: str = "process"
    icon: str = ""
    message: str = ""


def _search_dirs(dirs=None) -> list[Path]:
    if dirs is not None:
        return [Path(item).expanduser() for item in dirs]
    candidates: list[Path] = []
    xdg_data = os.environ.get("XDG_DATA_HOME")
    if xdg_data:
        candidates.append(Path(xdg_data).expanduser() / "applications")
    for path in desktop_file_dirs():
        if path not in candidates:
            candidates.append(path)
    return candidates


def _parse_desktop_file(path: Path) -> dict[str, str]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    values: dict[str, str] = {}
    in_main = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_main = line == "[Desktop Entry]"
            continue
        if not in_main or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values.setdefault(key.strip(), value.strip())
    return values


def parse_desktop_exec(exec_line: str) -> str:
    """Turn a desktop entry Exec line into a runnable command string."""
    line = (exec_line or "").strip()
    if not line:
        return ""
    try:
        tokens = shlex.split(line)
    except ValueError:
        return ""
    cleaned: list[str] = []
    for token in tokens:
        if token in _FIELD_TOKENS:
            continue
        token = _FIELD_CODE_RE.sub("", token).replace("%%", "%")
        if token:
            cleaned.append(token)
    if cleaned and cleaned[0] == "env":
        cleaned = cleaned[1:]
        while cleaned and _ENV_ASSIGN_RE.match(cleaned[0]):
            cleaned = cleaned[1:]
    if not cleaned:
        return ""
    if cleaned[0].startswith("~"):
        cleaned[0] = str(Path(cleaned[0]).expanduser())
    return shlex.join(cleaned)


def _process_name(command: str) -> str:
    try:
        argv = shlex.split(command)
    except ValueError:
        return ""
    if not argv:
        return ""
    return Path(argv[0]).name or argv[0]


def discover_desktop_apps(dirs=None, *, limit: int = 300) -> list[DesktopApp]:
    """Read installed .desktop entries and return usable application entries."""
    apps: list[DesktopApp] = []
    seen_ids: set[str] = set()
    for base in _search_dirs(dirs):
        if not base.is_dir():
            continue
        try:
            paths = sorted(base.rglob("*.desktop"))
        except OSError:
            continue
        for path in paths:
            try:
                desktop_id = path.relative_to(base).as_posix()
            except ValueError:
                desktop_id = path.name
            if desktop_id in seen_ids:
                continue
            values = _parse_desktop_file(path)
            if values.get("Type", "Application") != "Application":
                continue
            if values.get("Hidden", "").casefold() in {"true", "1"}:
                continue
            if values.get("NoDisplay", "").casefold() in {"true", "1"}:
                continue
            name = values.get("Name", "").strip()
            command = parse_desktop_exec(values.get("Exec", ""))
            process = _process_name(command)
            if not name or not command or not process:
                continue
            seen_ids.add(desktop_id)
            apps.append(
                DesktopApp(
                    name=name,
                    command=command,
                    process=process,
                    icon=values.get("Icon", "").strip(),
                    desktop_id=desktop_id,
                )
            )
    apps.sort(key=lambda item: (item.name.casefold(), item.desktop_id.casefold()))
    return apps[:limit]


def discover_running_processes(*, limit: int = 150, proc_iter=None) -> list[RunningProcess]:
    """Return one entry per running process name, with its command line."""
    iterator = proc_iter or psutil.process_iter
    own_pid = os.getpid()
    found: dict[str, RunningProcess] = {}
    try:
        processes = iterator(["pid", "name", "exe", "cmdline"])
    except (OSError, psutil.Error):
        return []
    for proc in processes:
        try:
            info = proc.info
            pid = int(info.get("pid") or proc.pid)
            if pid == own_pid:
                continue
            name = str(info.get("name") or "")
            exe = str(info.get("exe") or "")
            cmdline = [str(part) for part in (info.get("cmdline") or []) if part]
        except (psutil.Error, OSError, TypeError, ValueError):
            continue
        blob = " ".join([name, exe, *cmdline])
        if "copper_launcher" in blob:
            continue
        if any("--type=" in part for part in cmdline):
            continue
        process = Path(exe or name).name or name
        if not process:
            continue
        dedupe = process.casefold()
        if dedupe in found:
            continue
        command = shlex.join(cmdline) if cmdline else shlex.join([exe or process])
        found[dedupe] = RunningProcess(
            name=name or process,
            pid=pid,
            process=process,
            command=command,
        )
    entries = sorted(found.values(), key=lambda item: (item.name.casefold(), item.pid))
    return entries[:limit]


def _resolved_executable(token: str) -> str | None:
    if "/" in token or token.startswith("~"):
        path = Path(token).expanduser()
        return str(path) if path.is_file() else None
    return shutil.which(token)


def _detect_port(text: str) -> int | None:
    patterns = (
        r"(?:--port|--listen-port|-p)(?:=|\s+)(\d{1,5})\b",
        r"\bPORT=(\d{1,5})\b",
        r"http\.server\s+(?:--bind\s+\S+\s+)?(\d{1,5})\b",
        r"localhost:(\d{1,5})\b",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            port = int(match.group(1))
            if 1 <= port <= 65535:
                return port
    return None


def _suggest_http_path(command: str, port: int | None) -> str:
    lowered = command.casefold()
    if "ollama" in lowered:
        return "/api/tags"
    if "lm-studio" in lowered or "lmstudio" in lowered:
        return "/v1/models"
    if "http.server" in lowered:
        return "/"
    return "/" if port is not None else ""


def _guess_name(process: str) -> str:
    cleaned = process.replace("-", " ").replace("_", " ").strip()
    return cleaned.title() if cleaned else "Program"


def suggest_command(text: str, *, desktop_apps: list[DesktopApp] | None = None) -> CommandSuggestion:
    """Suggest form fields from a command line or installed app name."""
    raw = (text or "").strip()
    if not raw:
        raise ValueError("Type a command or app name first.")
    try:
        argv = shlex.split(raw)
    except ValueError as exc:
        raise ValueError(f"Command has a quoting problem: {exc}") from exc
    if not argv:
        raise ValueError("Type a command or app name first.")

    desktop: DesktopApp | None = None
    resolved = _resolved_executable(argv[0])
    if resolved is None:
        apps = desktop_apps if desktop_apps is not None else discover_desktop_apps()
        folded = raw.casefold()
        exact = [app for app in apps if app.name.casefold() == folded]
        if exact:
            desktop = exact[0]
    if desktop is not None:
        raw = desktop.command
        try:
            argv = shlex.split(raw)
        except ValueError as exc:
            raise ValueError(f"Installed app command is invalid: {exc}") from exc
        resolved = _resolved_executable(argv[0]) if argv else None
        if not argv:
            raise ValueError("Installed app has no command.")
    if argv and argv[0].startswith("~"):
        argv[0] = str(Path(argv[0]).expanduser())
        raw = shlex.join(argv)

    first = argv[0] if argv else raw
    process = desktop.process if desktop is not None else Path(first).name or first
    if not process:
        process = "Program"
    command = shlex.join(argv) if argv else raw
    port = _detect_port(command)
    http_path = _suggest_http_path(command, port)
    verify = "process_or_port" if port is not None else "process"
    name = desktop.name if desktop is not None else _guess_name(process)
    icon = desktop.icon if desktop is not None else ""
    if desktop is not None:
        message = f"Filled from installed app {desktop.name}. Choose a check and click Add program."
    elif resolved is not None:
        message = "Filled the form from the command. Choose a check type."
    else:
        message = "Executable not found in PATH. Check the command; a process name is guessed."
    if port is not None:
        message += f" Port {port} suggested."
    return CommandSuggestion(
        name=name,
        command=command,
        process=process,
        port=port,
        http_path=http_path,
        verify=verify,
        icon=icon,
        message=message,
    )
