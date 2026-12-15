"""Pluggable readiness gates for sequence steps.

A readiness gate answers one question: is the thing we just started ready?
The module is Qt-free and every external probe is injectable so it can be
tested without touching real ports, processes or HTTP servers.
"""

from __future__ import annotations

import re
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable

import requests

from ..config.constants import HTTP_TIMEOUT_SEC
from . import probes
from .runner import CancellationToken


class ReadinessError(ValueError):
    """A readiness gate specification is invalid."""


class ReadinessGate(ABC):
    """A single condition that must become true within a timeout."""

    description = "ready"
    timeout: float | None = None

    @abstractmethod
    def check(self) -> bool:
        """Return True when the gate is currently satisfied."""

    def wait(
        self,
        timeout: float,
        token: CancellationToken | None = None,
        poll_interval: float = 0.2,
        on_poll: Callable[[], None] | None = None,
    ) -> bool:
        """Poll ``check`` until it is True, the timeout expires, or cancelled."""
        if timeout is None or timeout < 0:
            timeout = 0.0
        poll_interval = max(float(poll_interval), 0.01)
        deadline = time.monotonic() + float(timeout)
        while True:
            if token is not None and token.cancelled:
                return False
            if on_poll is not None:
                try:
                    on_poll()
                except Exception:  # noqa: BLE001, S110 - poll hooks must not break waiting
                    pass
            if self.check():
                return True
            if token is not None and token.cancelled:
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            wait_for = min(poll_interval, remaining)
            if token is not None:
                if token.wait(wait_for):
                    return False
            else:
                time.sleep(wait_for)


class TcpPortGate(ReadinessGate):
    """Wait until a TCP port accepts connections."""

    def __init__(
        self,
        port: int,
        host: str = "127.0.0.1",
        *,
        connect: Callable[[int], bool] | None = None,
        timeout: float | None = None,
    ):
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ReadinessError("TCP readiness gate needs a port from 1 to 65535")
        self.port = port
        self.host = host
        self._connect = connect
        self.timeout = timeout
        self.description = f"TCP port {port} on {host}"

    def check(self) -> bool:
        if self._connect is not None:
            try:
                return bool(self._connect(self.port))
            except OSError:
                return False
        if self.host not in {"127.0.0.1", "localhost", "::1"}:
            import socket

            try:
                with socket.create_connection((self.host, self.port), timeout=0.25):
                    return True
            except OSError:
                return False
        return probes.port_connects(self.port)


class HttpHealthGate(ReadinessGate):
    """Wait until an HTTP health endpoint returns a successful response."""

    def __init__(
        self,
        port: int,
        path: str = "/",
        host: str = "127.0.0.1",
        *,
        probe: Callable[[int, str], bool] | None = None,
        timeout: float | None = None,
    ):
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ReadinessError("HTTP readiness gate needs a port from 1 to 65535")
        if not isinstance(path, str) or not path:
            raise ReadinessError("HTTP readiness gate needs a path")
        self.port = port
        self.path = path if path.startswith("/") else "/" + path
        self.host = host
        self._probe = probe
        self.timeout = timeout
        self.description = f"HTTP {self.host}:{self.port}{self.path}"

    def check(self) -> bool:
        if self._probe is not None:
            try:
                return bool(self._probe(self.port, self.path))
            except Exception:  # noqa: BLE001 - a failing probe means not ready
                return False
        if self.host in {"127.0.0.1", "localhost"}:
            return probes.http_ok(self.port, self.path)
        try:
            response = requests.get(
                f"http://{self.host}:{self.port}{self.path}",
                timeout=HTTP_TIMEOUT_SEC,
            )
        except requests.RequestException:
            return False
        return bool(response.ok)


class ProcessAliveGate(ReadinessGate):
    """Wait until a PID or a matching process name is alive."""

    def __init__(
        self,
        *,
        pid: int | None = None,
        name: str | None = None,
        is_alive: Callable[[], bool] | None = None,
        timeout: float | None = None,
    ):
        if pid is None and name is None and is_alive is None:
            raise ReadinessError("Process readiness gate needs a pid, a name or a checker")
        if pid is not None and (
            isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0
        ):
            raise ReadinessError("Process readiness gate needs a positive pid")
        self.pid = pid
        self.name = name
        self._is_alive = is_alive
        self.timeout = timeout
        self.description = (
            f"process pid {pid}" if pid is not None else f"process {name or 'checker'}"
        )

    def check(self) -> bool:
        if self._is_alive is not None:
            try:
                return bool(self._is_alive())
            except Exception:  # noqa: BLE001
                return False
        if self.pid is not None:
            import psutil

            try:
                proc = psutil.Process(self.pid)
                return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
            except (psutil.Error, OSError):
                return False
        # Fall back to matching by process name using the same rules the
        # launcher uses for built-in programs.
        app = {
            "basenames": [self.name] if self.name else [],
            "cmd_contains": [self.name] if self.name else [],
            "cmd_excludes": ["--type=", "copper_launcher.py"],
        }
        return probes.process_matches(app)


class StdoutRegexGate(ReadinessGate):
    """Wait for a regular expression to appear in a process's stdout."""

    def __init__(
        self,
        pattern: str,
        *,
        output: Callable[[], str] | None = None,
        timeout: float | None = None,
    ):
        if not isinstance(pattern, str) or not pattern:
            raise ReadinessError("stdout regex readiness gate needs a pattern")
        try:
            self.pattern = re.compile(pattern)
        except re.error as exc:
            raise ReadinessError(f"Invalid readiness regex {pattern!r}: {exc}") from None
        self.raw_pattern = pattern
        self._output = output
        self._buffer = ""
        self._lock = threading.Lock()
        self.timeout = timeout
        self.description = f"stdout matches /{pattern}/"

    def feed(self, text: str) -> None:
        """Append process output to the internal buffer."""
        if not text:
            return
        with self._lock:
            self._buffer += text

    def clear(self) -> None:
        with self._lock:
            self._buffer = ""

    @property
    def buffer(self) -> str:
        with self._lock:
            return self._buffer

    def check(self) -> bool:
        text = self.buffer
        if self._output is not None:
            try:
                extra = self._output()
            except Exception:  # noqa: BLE001
                extra = ""
            if extra:
                self.feed(extra)
                text = self.buffer
        return self.pattern.search(text) is not None


_GATE_TYPES = {
    "tcp": "tcp",
    "port": "tcp",
    "port_open": "tcp",
    "tcp_port": "tcp",
    "http": "http",
    "http_ok": "http",
    "http_health": "http",
    "process": "process",
    "process_alive": "process",
    "pid": "process",
    "stdout": "regex",
    "stdout_regex": "regex",
    "regex": "regex",
    "regex_match": "regex",
}


def _parse_port(value, field_name: str) -> int:
    if isinstance(value, bool):
        raise ReadinessError(f"{field_name} must be a port from 1 to 65535")
    try:
        port = int(value)
    except (TypeError, ValueError):
        raise ReadinessError(f"{field_name} must be a port from 1 to 65535") from None
    if not 1 <= port <= 65535:
        raise ReadinessError(f"{field_name} must be a port from 1 to 65535")
    return port


def _parse_timeout(value, field_name: str = "timeout") -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ReadinessError(f"{field_name} must be a positive number of seconds")
    if value <= 0:
        raise ReadinessError(f"{field_name} must be a positive number of seconds")
    return float(value)


def _build_one_gate(
    entry,
    *,
    port: int | None = None,
    pid: int | None = None,
    output: Callable[[], str] | None = None,
) -> ReadinessGate:
    if not isinstance(entry, dict):
        raise ReadinessError("Each readiness gate must be an object")
    kind_raw = entry.get("type", entry.get("kind"))
    if not isinstance(kind_raw, str) or kind_raw.strip().lower() not in _GATE_TYPES:
        raise ReadinessError(
            f"Unknown readiness gate type {kind_raw!r}; expected tcp, http, process or stdout_regex"
        )
    kind = _GATE_TYPES[kind_raw.strip().lower()]
    timeout = _parse_timeout(entry.get("timeout"), "readiness timeout")

    if kind == "tcp":
        gate_port = entry.get("port", port)
        if gate_port is None:
            raise ReadinessError("TCP readiness gate requires a port")
        gate_port = _parse_port(gate_port, "readiness port")
        host = entry.get("host", "127.0.0.1")
        if not isinstance(host, str) or not host:
            raise ReadinessError("readiness host must be text")
        return TcpPortGate(gate_port, host, timeout=timeout)

    if kind == "http":
        gate_port = entry.get("port", port)
        if gate_port is None:
            raise ReadinessError("HTTP readiness gate requires a port")
        gate_port = _parse_port(gate_port, "readiness port")
        path = entry.get("path", "/")
        if not isinstance(path, str) or not path:
            raise ReadinessError("HTTP readiness gate requires a path")
        host = entry.get("host", "127.0.0.1")
        if not isinstance(host, str) or not host:
            raise ReadinessError("readiness host must be text")
        return HttpHealthGate(gate_port, path, host, timeout=timeout)

    if kind == "process":
        gate_pid = entry.get("pid", pid)
        name = entry.get("name") or entry.get("process")
        if gate_pid is None and not name and pid is None:
            raise ReadinessError("Process readiness gate requires pid or name")
        if gate_pid is not None:
            if isinstance(gate_pid, bool) or not isinstance(gate_pid, int) or gate_pid <= 0:
                raise ReadinessError("Process readiness gate pid must be a positive integer")
            return ProcessAliveGate(pid=gate_pid, timeout=timeout)
        if not isinstance(name, str) or not name.strip():
            raise ReadinessError("Process readiness gate name must be text")
        return ProcessAliveGate(name=name.strip(), timeout=timeout)

    pattern = entry.get("pattern", entry.get("regex"))
    if not isinstance(pattern, str) or not pattern:
        raise ReadinessError("stdout regex readiness gate requires a pattern")
    return StdoutRegexGate(pattern, output=output, timeout=timeout)


def build_readiness_gates(
    spec,
    *,
    port: int | None = None,
    pid: int | None = None,
    output: Callable[[], str] | None = None,
) -> list[ReadinessGate]:
    """Build gates from an app's ``readiness`` extension field.

    ``spec`` may be one gate spec dict, a list of gate spec dicts, or None.
    """
    if not spec:
        return []
    entries = spec if isinstance(spec, list) else [spec]
    gates: list[ReadinessGate] = []
    for entry in entries:
        gates.append(_build_one_gate(entry, port=port, pid=pid, output=output))
    return gates


def wait_for_gates(
    gates: list[ReadinessGate],
    timeout: float,
    token: CancellationToken | None = None,
    poll_interval: float = 0.2,
    on_poll: Callable[[], None] | None = None,
) -> bool:
    """Wait for every gate. Each gate may override the timeout with its own."""
    for gate in gates:
        gate_timeout = gate.timeout if gate.timeout is not None else timeout
        if not gate.wait(
            gate_timeout,
            token=token,
            poll_interval=poll_interval,
            on_poll=on_poll,
        ):
            return False
    return True


def wait_for_readiness(
    spec,
    timeout: float,
    token: CancellationToken | None = None,
    *,
    port: int | None = None,
    pid: int | None = None,
    output: Callable[[], str] | None = None,
    poll_interval: float = 0.2,
    on_poll: Callable[[], None] | None = None,
) -> bool:
    """Parse ``spec`` and wait for all gates to become ready."""
    gates = build_readiness_gates(spec, port=port, pid=pid, output=output)
    return wait_for_gates(
        gates,
        timeout,
        token=token,
        poll_interval=poll_interval,
        on_poll=on_poll,
    )


__all__ = [
    "HttpHealthGate",
    "ProcessAliveGate",
    "ReadinessError",
    "ReadinessGate",
    "StdoutRegexGate",
    "TcpPortGate",
    "build_readiness_gates",
    "wait_for_gates",
    "wait_for_readiness",
]

