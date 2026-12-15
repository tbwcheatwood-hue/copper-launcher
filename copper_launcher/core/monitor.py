"""Async per-tile telemetry monitoring (CPU %, RAM MB, custom pollers).

Everything in this module is Qt-free and safe to call from background threads.
Pollers never raise to the caller: failures are returned in the result dict.
"""

from __future__ import annotations

import logging
import shlex
import subprocess
import threading
import time
from collections.abc import Callable

import psutil

LOGGER = logging.getLogger(__name__)

DEFAULT_INTERVAL_SEC = 5.0
DEFAULT_TIMEOUT_SEC = 2.0
MIN_INTERVAL_SEC = 0.05
MAX_OUTPUT_CHARS = 80


def _as_positive_float(value, default: float, minimum: float | None = None) -> tuple[float, bool]:
    """Return (value, valid). Invalid values fall back to default."""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default, False
    result = float(value)
    if result <= 0:
        return default, False
    if minimum is not None and result < minimum:
        return minimum, True
    return result, True


def telemetry_config(app: dict) -> dict:
    """Normalize an app's optional telemetry extension into a config dict.

    Accepted forms::

        "telemetry": true
        "telemetry": {"command": "sensors | head -1", "interval_sec": 5}
        "telemetry": {"pid": 1234}
        "telemetry": {"pid": "auto", "command": "...", "timeout_sec": 2}

    Top-level ``telemetry_command`` / ``telemetry_interval_sec`` /
    ``telemetry_timeout_sec`` aliases are also accepted.
    """

    errors: list[str] = []
    raw = app.get("telemetry")
    raw_dict: dict = {}
    enabled = False
    command: str | None = None
    pid: int | str | None = None
    interval_sec = DEFAULT_INTERVAL_SEC
    timeout_sec = DEFAULT_TIMEOUT_SEC

    if isinstance(raw, bool):
        enabled = raw
    elif isinstance(raw, str):
        enabled = True
        command = raw.strip() or None
    elif isinstance(raw, dict):
        raw_dict = raw
        flag = raw.get("enabled", True)
        if isinstance(flag, bool):
            enabled = flag
        else:
            errors.append("telemetry.enabled must be true or false")
            enabled = True
    elif raw is not None:
        errors.append("telemetry must be true, false, text or an object")
        enabled = False

    if raw is None or isinstance(raw, bool):
        alias_command = app.get("telemetry_command")
        alias_interval = app.get("telemetry_interval_sec")
        alias_timeout = app.get("telemetry_timeout_sec")
        if alias_command is not None or alias_interval is not None or alias_timeout is not None:
            enabled = True
            raw_dict = {
                **({"command": alias_command} if alias_command is not None else {}),
                **({"interval_sec": alias_interval} if alias_interval is not None else {}),
                **({"timeout_sec": alias_timeout} if alias_timeout is not None else {}),
            }

    if raw_dict:
        raw_command = raw_dict.get("command")
        if raw_command is not None:
            if isinstance(raw_command, str):
                command = raw_command.strip() or command
            else:
                errors.append("telemetry.command must be text")
        if "pid" in raw_dict:
            raw_pid = raw_dict.get("pid")
            if raw_pid is None:
                pid = None
            elif raw_pid == "auto":
                pid = "auto"
            elif isinstance(raw_pid, bool):
                errors.append("telemetry.pid must be 'auto' or a positive integer")
            elif isinstance(raw_pid, int) and raw_pid > 0:
                pid = raw_pid
            elif isinstance(raw_pid, str) and raw_pid.strip().isdigit():
                numeric = int(raw_pid.strip())
                pid = numeric if numeric > 0 else None
                if numeric <= 0:
                    errors.append("telemetry.pid must be 'auto' or a positive integer")
            else:
                errors.append("telemetry.pid must be 'auto' or a positive integer")
        if "interval_sec" in raw_dict:
            interval_sec, ok = _as_positive_float(
                raw_dict.get("interval_sec"), DEFAULT_INTERVAL_SEC, MIN_INTERVAL_SEC
            )
            if not ok:
                errors.append("telemetry.interval_sec must be a positive number")
        if "timeout_sec" in raw_dict:
            timeout_sec, ok = _as_positive_float(
                raw_dict.get("timeout_sec"), DEFAULT_TIMEOUT_SEC, 0.05
            )
            if not ok:
                errors.append("telemetry.timeout_sec must be a positive number")

    if enabled and command is None and pid is None:
        # A bare ``telemetry: true`` tracks the managed PID when one is known.
        pid = "auto"

    return {
        "enabled": bool(enabled),
        "pid": pid,
        "command": command,
        "interval_sec": interval_sec,
        "timeout_sec": timeout_sec,
        "errors": errors,
    }


def process_resources(pid: int, *, proc_factory=None) -> dict | None:
    """Return CPU % and RSS memory in MB for one PID, or None when unavailable."""

    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    factory = proc_factory if proc_factory is not None else psutil.Process
    try:
        proc = factory(pid)
        cpu = proc.cpu_percent(interval=None)
        memory = proc.memory_info()
        ram_mb = float(memory.rss) / (1024.0 * 1024.0)
    except (psutil.Error, OSError, ValueError, TypeError, AttributeError):
        return None
    try:
        cpu_value = round(float(cpu or 0.0), 1)
    except (TypeError, ValueError):
        cpu_value = 0.0
    return {"pid": pid, "cpu": cpu_value, "ram_mb": round(ram_mb, 1)}


def run_custom_poller(
    command: str,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    *,
    run=None,
) -> dict:
    """Run a shell command once and return its first output line."""

    result: dict = {"ok": False, "output": "", "error": None, "returncode": None}
    if not isinstance(command, str) or not command.strip():
        result["error"] = "empty command"
        return result
    try:
        timeout = float(timeout_sec)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT_SEC
    if timeout <= 0:
        timeout = DEFAULT_TIMEOUT_SEC
    runner = run if run is not None else subprocess.run
    try:
        completed = runner(
            command,
            shell=True,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        result["error"] = f"timed out after {timeout:g}s"
        return result
    except OSError as exc:
        result["error"] = str(exc)
        return result
    except Exception as exc:  # noqa: BLE001 - custom pollers must never crash the UI
        result["error"] = str(exc)
        return result

    returncode = getattr(completed, "returncode", None)
    stdout = getattr(completed, "stdout", "") or ""
    stderr = getattr(completed, "stderr", "") or ""
    if isinstance(stdout, bytes):
        stdout = stdout.decode("utf-8", "replace")
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", "replace")
    output = _first_line(stdout)
    if returncode != 0:
        error_line = _first_line(stderr) or output
        result["output"] = _truncate(error_line)
        result["error"] = (
            error_line if error_line else f"exited with status {returncode}"
        )
        result["returncode"] = returncode
        return result
    result["ok"] = True
    result["output"] = _truncate(output)
    result["returncode"] = returncode
    return result


def _first_line(text: str) -> str:
    for line in str(text).splitlines():
        cleaned = line.strip()
        if cleaned:
            return cleaned
    return ""


def _truncate(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[: MAX_OUTPUT_CHARS - 1] + "…"


def format_telemetry(sample: dict) -> str:
    """Turn a sample into a compact badge string."""

    pieces: list[str] = []
    if sample.get("cpu") is not None:
        pieces.append(f"CPU {float(sample['cpu']):.0f}%")
    if sample.get("ram_mb") is not None:
        pieces.append(f"RAM {float(sample['ram_mb']):.0f} MB")
    if sample.get("output"):
        pieces.append(str(sample["output"]))
    if not pieces and sample.get("error"):
        pieces.append(str(sample["error"]))
    return " · ".join(pieces)[:120]


def sample_app(
    app: dict,
    pid: int | None = None,
    *,
    proc_factory=None,
    runner=None,
) -> dict:
    """Take one telemetry sample for an app step."""

    cfg = telemetry_config(app)
    key = str(app.get("key") or app.get("name") or "")
    sample: dict = {
        "key": key,
        "ok": False,
        "pid": None,
        "cpu": None,
        "ram_mb": None,
        "command": cfg["command"],
        "output": "",
        "error": None,
        "errors": list(cfg["errors"]),
        "text": "",
    }
    if not cfg["enabled"]:
        sample["error"] = "telemetry disabled"
        return sample

    want_pid = pid if pid is not None else cfg["pid"]
    if want_pid == "auto":
        want_pid = None
    if want_pid is not None:
        resources = process_resources(int(want_pid), proc_factory=proc_factory)
        if resources is None:
            sample["errors"].append(f"process {want_pid} is gone")
            sample["error"] = sample["error"] or f"process {want_pid} is gone"
        else:
            sample["pid"] = resources["pid"]
            sample["cpu"] = resources["cpu"]
            sample["ram_mb"] = resources["ram_mb"]
            sample["ok"] = True

    if cfg["command"]:
        polled = run_custom_poller(cfg["command"], cfg["timeout_sec"], run=runner)
        if polled["ok"]:
            sample["output"] = polled["output"]
            sample["ok"] = True
        else:
            sample["error"] = sample["error"] or polled["error"]
            if polled["error"]:
                sample["errors"].append(polled["error"])
        sample["returncode"] = polled["returncode"]

    if cfg["pid"] == "auto" and pid is None and not cfg["command"]:
        sample["error"] = sample["error"] or "no managed PID yet"

    sample["text"] = format_telemetry(sample)
    return sample


class TelemetryMonitor:
    """Poll per-app telemetry on background daemon threads.

    ``configure(apps)`` replaces the set of tracked apps.  A single worker
    thread samples due apps asynchronously and calls ``on_sample(key, sample)``.
    The worker never blocks the GUI thread.
    """

    def __init__(
        self,
        on_sample: Callable[[str, dict], None] | None = None,
        *,
        proc_factory=None,
        runner=None,
    ):
        self.on_sample = on_sample
        self._proc_factory = proc_factory
        self._runner = runner
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._apps: dict[str, dict] = {}
        self._configs: dict[str, dict] = {}
        self._due: dict[str, float] = {}
        self._pids: dict[str, int] = {}

    # -- configuration -------------------------------------------------

    def configure(self, apps: list[dict]) -> None:
        now = time.monotonic()
        with self._lock:
            new_apps: dict[str, dict] = {}
            new_configs: dict[str, dict] = {}
            new_due: dict[str, float] = {}
            for app in apps or []:
                cfg = telemetry_config(app)
                if not cfg["enabled"]:
                    continue
                key = str(app.get("key") or app.get("name") or id(app))
                new_apps[key] = app
                new_configs[key] = cfg
                old_cfg = self._configs.get(key)
                changed = (
                    old_cfg is None
                    or old_cfg.get("interval_sec") != cfg["interval_sec"]
                    or old_cfg.get("command") != cfg["command"]
                    or old_cfg.get("pid") != cfg["pid"]
                    or old_cfg.get("timeout_sec") != cfg["timeout_sec"]
                )
                new_due[key] = now if changed else self._due.get(key, now)
            self._apps = new_apps
            self._configs = new_configs
            self._due = new_due
        self._wake.set()

    def set_pid(self, key: str, pid: int | None) -> None:
        with self._lock:
            if pid is None:
                self._pids.pop(key, None)
            else:
                self._pids[key] = int(pid)
            if key in self._due:
                self._due[key] = time.monotonic()
        self._wake.set()

    def tracked_keys(self) -> list[str]:
        with self._lock:
            return list(self._configs)

    # -- polling -------------------------------------------------------

    def poll_once(self, key: str) -> dict | None:
        with self._lock:
            app = self._apps.get(key)
            cfg = self._configs.get(key)
            managed_pid = self._pids.get(key)
        if app is None or cfg is None:
            return None
        pid: int | None
        if cfg["pid"] == "auto":
            pid = managed_pid
        elif isinstance(cfg["pid"], int):
            pid = cfg["pid"]
        else:
            pid = managed_pid if cfg["command"] is None else None
        sample = sample_app(
            app,
            pid,
            proc_factory=self._proc_factory,
            runner=self._runner,
        )
        sample["key"] = key
        return sample

    def _next_wait(self) -> float:
        with self._lock:
            if not self._due:
                return 0.25
            nearest = min(self._due.values())
        delay = nearest - time.monotonic()
        if delay <= 0:
            return 0.0
        return min(max(delay, 0.01), 0.25)

    def _run(self) -> None:
        while not self._stop.is_set():
            now = time.monotonic()
            with self._lock:
                due_keys = [key for key, due in self._due.items() if due <= now]
            for key in due_keys:
                if self._stop.is_set():
                    break
                sample = self.poll_once(key)
                with self._lock:
                    cfg = self._configs.get(key)
                    if cfg is not None:
                        self._due[key] = time.monotonic() + cfg["interval_sec"]
                if sample is not None and self.on_sample is not None:
                    try:
                        self.on_sample(key, sample)
                    except Exception as exc:  # noqa: BLE001 - keep the polling thread alive
                        LOGGER.debug("Telemetry callback failed for %s: %s", key, exc)
            wait = self._next_wait()
            if wait <= 0:
                continue
            self._wake.wait(wait)
            self._wake.clear()
        self._wake.clear()

    # -- lifecycle -----------------------------------------------------

    @property
    def is_running(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    def start(self) -> None:
        if self.is_running:
            return
        self._stop.clear()
        self._wake.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="copper-launcher-telemetry",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._thread = None


def command_argv_preview(command: str) -> str:
    """Small helper used in tooltips/tests to show a parsed command."""

    try:
        return " ".join(shlex.split(command))
    except ValueError:
        return command


__all__ = [
    "DEFAULT_INTERVAL_SEC",
    "DEFAULT_TIMEOUT_SEC",
    "TelemetryMonitor",
    "command_argv_preview",
    "format_telemetry",
    "process_resources",
    "run_custom_poller",
    "sample_app",
    "telemetry_config",
]
