"""Process launch, tracking, teardown, log tailing and process manager facade."""

from __future__ import annotations

import os
import shlex
import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from ..config.constants import LOG_MAX_AGE_DAYS, LOG_MAX_BYTES
from ..config.paths import log_dir
from ..config.resolvers import resolved_command
from .ownership import ProcessOwnership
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


def prune_logs(
    directory: Path,
    *,
    max_age_days: float = LOG_MAX_AGE_DAYS,
    now: float | None = None,
) -> list[Path]:
    """Remove log files older than ``max_age_days`` and return their paths."""
    directory = Path(directory)
    current = time.time() if now is None else now
    cutoff = current - max(float(max_age_days), 0.0) * 86400
    removed: list[Path] = []
    try:
        candidates = list(directory.glob("*.log"))
    except OSError:
        return removed
    for path in candidates:
        try:
            if path.stat().st_mtime >= cutoff:
                continue
            path.unlink()
            removed.append(path)
        except OSError:
            continue
    return removed


def trim_log(path: Path, max_bytes: int = LOG_MAX_BYTES) -> None:
    """Keep only the most recent part of a log file when it grows too large."""
    path = Path(path)
    if max_bytes <= 0:
        return
    try:
        size = path.stat().st_size
    except OSError:
        return
    if size <= max_bytes:
        return
    keep = max(max_bytes // 2, 1)
    try:
        with path.open("rb") as handle:
            handle.seek(size - keep)
            data = handle.read()
        if b"\n" in data:
            data = data.split(b"\n", 1)[1]
        with path.open("wb") as handle:
            handle.write(data)
    except OSError:
        return


def prepare_log(app: dict, log_root: Path | None = None) -> Path:
    directory = Path(log_root) if log_root is not None else log_dir()
    directory.mkdir(parents=True, exist_ok=True)
    prune_logs(directory)
    path = directory / f"{app['key']}.log"
    trim_log(path)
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
            check=False,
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


def _group_alive(pgid: int, pid: int, killpg, is_alive=None) -> bool:
    if is_alive is not None:
        try:
            return bool(is_alive())
        except Exception:  # noqa: BLE001 - treat checker failures as gone
            return False
    # A zombie leader still answers signal 0, so inspect the members and
    # ignore zombie processes when deciding whether the group is alive.
    try:
        import psutil

        saw_member = False
        for proc in psutil.process_iter(["pid", "status"]):
            try:
                if os.getpgid(proc.pid) != pgid:
                    continue
            except (psutil.Error, OSError):
                continue
            try:
                status = proc.info.get("status")
            except (psutil.Error, OSError):
                continue
            saw_member = True
            if status != psutil.STATUS_ZOMBIE:
                return True
        if saw_member:
            return False
    except Exception:  # noqa: BLE001, S110 - fall back to signal 0 probing
        pass
    try:
        killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def terminate_process_group(
    pid: int,
    grace_sec: float = 5.0,
    token=None,
    *,
    killpg=None,
    getpgid=None,
    kill=None,
    is_alive: Callable[[], bool] | None = None,
    clock=None,
    sleep=None,
) -> bool:
    """Stop a process group: SIGTERM, wait up to ``grace_sec``, then SIGKILL.

    Returns True when the process (group) is gone. Every OS primitive can be
    injected for tests. Child processes in the same process group are killed
    together so nothing is left orphaned.
    """
    if pid is None or isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    killpg = killpg or os.killpg
    getpgid = getpgid or os.getpgid
    kill = kill or os.kill
    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    try:
        pgid = int(getpgid(pid))
    except (OSError, ProcessLookupError):
        pgid = pid
    if pgid <= 0:
        pgid = pid

    def alive() -> bool:
        return _group_alive(pgid, pid, killpg, is_alive)

    def send(sig: int) -> bool:
        try:
            killpg(pgid, sig)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            pass
        try:
            kill(pid, sig)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            return False

    if not alive():
        return True
    send(signal.SIGTERM)
    if not alive():
        return True
    grace = max(float(grace_sec), 0.0)
    deadline = clock() + grace
    while alive():
        if token is not None and getattr(token, "cancelled", False):
            break
        now = clock()
        if now >= deadline:
            break
        sleep(min(0.05, max(deadline - now, 0.0)))
    if not alive():
        return True
    send(signal.SIGKILL)
    # Give the kernel a short moment to reap the group after SIGKILL.
    for _ in range(10):
        if not alive():
            return True
        sleep(0.05)
    return not alive()


class ManagedProcess:
    """A tracked child process whose output is streamed line by line."""

    def __init__(
        self,
        argv: list[str],
        process,
        *,
        key: str | None = None,
        log_path: Path | None = None,
        on_output: Callable[[str], None] | None = None,
    ):
        self.argv = list(argv)
        self.process = process
        self.key = key or (Path(self.argv[0]).name if self.argv else "")
        self.log_path = Path(log_path) if log_path is not None else None
        self._on_output = on_output
        self._lock = threading.Lock()
        self._lines: list[str] = []
        self._log_handle = None
        self._reader: threading.Thread | None = None
        self._closed = False
        if self.log_path is not None:
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                self._log_handle = self.log_path.open("a", encoding="utf-8")
            except OSError:
                self._log_handle = None
        self._start_reader()

    @property
    def pid(self) -> int:
        return int(getattr(self.process, "pid", 0) or 0)

    @property
    def pgid(self) -> int:
        pid = self.pid
        if pid <= 0:
            return pid
        try:
            return os.getpgid(pid)
        except (OSError, ProcessLookupError):
            return pid

    @property
    def running(self) -> bool:
        return self.process.poll() is None

    def poll(self):
        return self.process.poll()

    def wait(self, timeout: float | None = None):
        try:
            return self.process.wait(timeout=timeout)
        except TypeError:
            # Some simple fakes do not accept a timeout keyword.
            return self.process.wait()

    def output(self) -> str:
        with self._lock:
            return "\n".join(self._lines)

    def output_lines(self) -> list[str]:
        with self._lock:
            return list(self._lines)

    def _emit_line(self, line: str) -> None:
        with self._lock:
            self._lines.append(line)
        if self._log_handle is not None:
            try:
                self._log_handle.write(line + "\n")
                self._log_handle.flush()
            except OSError:
                pass
        if self._on_output is not None:
            try:
                self._on_output(line)
            except Exception:  # noqa: BLE001, S110 - callbacks must not kill the reader
                pass

    def _start_reader(self) -> None:
        stdout = getattr(self.process, "stdout", None)
        if stdout is None:
            return

        def read_loop() -> None:
            try:
                while True:
                    try:
                        line = stdout.readline()
                    except (OSError, ValueError):
                        break
                    if not line:
                        break
                    if isinstance(line, bytes):
                        line = line.decode("utf-8", errors="replace")
                    self._emit_line(line.rstrip("\r\n"))
            finally:
                self.close()

        self._reader = threading.Thread(
            target=read_loop,
            name=f"copper-log-{self.key or self.pid}",
            daemon=True,
        )
        self._reader.start()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            handle = self._log_handle
            self._log_handle = None
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass

    def terminate(self, grace_sec: float = 5.0, token=None) -> bool:
        ok = terminate_process_group(self.pid, grace_sec=grace_sec, token=token)
        if not ok:
            try:
                self.process.kill()
            except (OSError, AttributeError):
                pass
        try:
            self.process.wait(timeout=0.5)
        except Exception:  # noqa: BLE001, S110 - already dead or fake process
            pass
        return ok


class ProcessManager:
    """Facade over command resolution, process probing, logs and spawning."""

    def __init__(
        self,
        log_root: Path | None = None,
        ownership: ProcessOwnership | None = None,
    ):
        self.log_root = Path(log_root) if log_root is not None else None
        self.ownership = ownership
        self._run_id: str | None = None
        self._run_lock = threading.Lock()
        self._tracked: dict[str, ManagedProcess] = {}
        self._tracked_lock = threading.Lock()

    def begin_run(self) -> str | None:
        """Start a logical run so every spawned process can be undone later."""
        if self.ownership is None:
            return None
        run_id = self.ownership.begin_run()
        with self._run_lock:
            self._run_id = run_id
        return run_id

    def record_spawn(self, app: dict, pid: int):
        if self.ownership is None:
            return None
        with self._run_lock:
            run_id = self._run_id
        if not run_id:
            return None
        return self.ownership.record(run_id, app, pid)

    def resolve(self, app: dict, refresh: bool = False) -> tuple[list[str] | None, list[str]]:
        return resolved_command(app, refresh=refresh)

    def prepare_log(self, app: dict) -> Path:
        return prepare_log(app, self.log_root)

    def spawn(self, argv: list[str], log_path: Path) -> tuple[bool, int]:
        return spawn_detached(argv, log_path)

    def spawn_tracked(
        self,
        argv: list[str],
        log_path: Path | None = None,
        on_output: Callable[[str], None] | None = None,
        popen_factory: Callable | None = None,
        *,
        key: str | None = None,
        cwd: str | Path | None = None,
    ) -> ManagedProcess:
        """Start a child in its own process group and stream its output."""
        argv = normalize_argv(list(argv))
        factory = popen_factory or subprocess.Popen
        kwargs = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "stdin": subprocess.DEVNULL,
            "text": True,
            "errors": "replace",
            "bufsize": 1,
            "start_new_session": True,
        }
        home = str(Path.home())
        kwargs["cwd"] = str(cwd) if cwd is not None else (home if Path(home).is_dir() else None)
        process = factory(argv, **kwargs)
        managed = ManagedProcess(
            argv,
            process,
            key=key,
            log_path=log_path,
            on_output=on_output,
        )
        if key:
            with self._tracked_lock:
                old = self._tracked.get(key)
                self._tracked[key] = managed
            if old is not None and old is not managed:
                old.terminate(grace_sec=2.0)
        return managed

    def tracked(self, key: str) -> ManagedProcess | None:
        with self._tracked_lock:
            return self._tracked.get(key)

    def tracked_processes(self) -> dict[str, ManagedProcess]:
        with self._tracked_lock:
            return dict(self._tracked)

    def stop_tracked(self, key: str, grace_sec: float = 5.0, token=None) -> bool:
        with self._tracked_lock:
            managed = self._tracked.get(key)
        if managed is None:
            return False
        ok = managed.terminate(grace_sec=grace_sec, token=token)
        with self._tracked_lock:
            if self._tracked.get(key) is managed:
                self._tracked.pop(key, None)
        return ok

    def stop_all(self, grace_sec: float = 5.0) -> None:
        with self._tracked_lock:
            managed_list = list(self._tracked.values())
            self._tracked.clear()
        for managed in managed_list:
            managed.terminate(grace_sec=grace_sec)

    def inspect(self, app: dict, ports: set[int] | None = None) -> Probe:
        return inspect_app(app, ports)

    def is_verified(self, app: dict, probe: Probe) -> bool:
        return is_verified(app, probe)

    def command_exists(self, argv: list[str]) -> bool:
        return command_exists(argv)

    def normalize_argv(self, argv: list[str]) -> list[str]:
        return normalize_argv(argv)
