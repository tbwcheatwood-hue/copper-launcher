"""Process launch, log tailing and process manager facade."""

from __future__ import annotations

import shlex
import shutil
import subprocess
import time
from pathlib import Path

from ..config.catalog import default_sequence
from ..config.paths import log_dir
from ..config.resolvers import resolved_command
from .probes import (
    Probe,
    command_exists,
    inspect_app,
    is_verified,
    normalize_argv,
)


class LogTail:
    """Incrementally read lines appended to a log file."""

    def __init__(self, path: Path):
        self.path = Path(path)
        try:
            self.pos = self.path.stat().st_size
        except OSError:
            self.pos = 0

    def read_new(self) -> str:
        try:
            with self.path.open("r", encoding="utf-8", errors="replace") as handle:
                handle.seek(self.pos)
                data = handle.read()
                self.pos = handle.tell()
        except OSError:
            return ""
        return data


def prepare_log(app: dict, log_root: Path | None = None) -> Path:
    directory = Path(log_root) if log_root is not None else log_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{app['key']}.log"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f"\n--- launch {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
    return path


def spawn_detached(argv: list[str], log_path: Path) -> tuple[bool, int]:
    """Start a process that outlives this app and appends its output to log_path."""
    argv = normalize_argv(argv)
    command = " ".join(shlex.quote(part) for part in argv)
    script = f"(exec {command} >> {shlex.quote(str(log_path))} 2>&1 </dev/null) & echo $!"
    bash = shutil.which("bash") or "/bin/bash"
    try:
        result = subprocess.run(
            [bash, "-c", script],
            capture_output=True,
            text=True,
            timeout=5,
            cwd=str(Path.home()),
            start_new_session=True,
        )
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return False, 0
    if result.returncode != 0:
        return False, 0
    lines = result.stdout.strip().splitlines()
    pid_text = lines[-1].strip() if lines else ""
    pid = int(pid_text) if pid_text.isdigit() else 0
    return (pid > 0), pid


class ProcessManager:
    """Facade over command resolution, process probing, logs and spawning."""

    def __init__(self, log_root: Path | None = None):
        self.log_root = Path(log_root) if log_root is not None else None

    def resolve(self, app: dict, refresh: bool = False) -> tuple[list[str] | None, list[str]]:
        return resolved_command(app, refresh=refresh)

    def prepare_log(self, app: dict) -> Path:
        return prepare_log(app, self.log_root)

    def spawn(self, argv: list[str], log_path: Path) -> tuple[bool, int]:
        return spawn_detached(argv, log_path)

    def inspect(self, app: dict, ports: set[int] | None = None) -> Probe:
        return inspect_app(app, ports)

    def is_verified(self, app: dict, probe: Probe) -> bool:
        return is_verified(app, probe)

    def command_exists(self, argv: list[str]) -> bool:
        return command_exists(argv)

    def normalize_argv(self, argv: list[str]) -> list[str]:
        return normalize_argv(argv)

    def apps_or_default(self, apps: list[dict] | None) -> list[dict]:
        return apps if apps is not None else default_sequence()
