"""Local Unix domain socket IPC for Copper Launcher.

This module is Qt-free and uses only the standard library. The wire protocol is
newline-delimited JSON::

    {"command": "status"}
    {"ok": true, "result": {...}}
    {"ok": false, "error": "message"}

Each request may be sent on its own connection or several newline-delimited
requests may share one connection. Responses are written in order.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import stat
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Self

LOGGER = logging.getLogger(__name__)

APP_ID = "copper-launcher"
SOCKET_NAME = f"{APP_ID}.sock"
DEFAULT_TIMEOUT = 5.0
MAX_REQUEST_BYTES = 1024 * 1024


class IPCError(RuntimeError):
    """Base error for IPC failures."""


class IPCConnectionError(IPCError):
    """The IPC server could not be reached."""


class IPCProtocolError(IPCError):
    """The peer sent a malformed request or response."""


class IPCAddressInUseError(IPCError):
    """Another server is already listening on the requested socket path."""


def socket_path() -> Path:
    """Return the default IPC socket path.

    ``COPPER_LAUNCHER_SOCKET`` overrides everything. Otherwise the socket lives
    in ``$XDG_RUNTIME_DIR`` when that directory is usable, with a per-user
    ``/tmp`` fallback for environments that do not set it.
    """
    override = os.environ.get("COPPER_LAUNCHER_SOCKET")
    if override:
        return Path(override).expanduser()
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    if runtime_dir:
        candidate = Path(runtime_dir).expanduser()
        if candidate.is_dir() and os.access(candidate, os.W_OK | os.X_OK):
            return candidate / SOCKET_NAME
    user = os.getuid() if hasattr(os, "getuid") else "user"
    return Path("/tmp") / f"{APP_ID}-{user}.sock"


def normalize_path(path: Path | str | None) -> Path:
    return Path(path).expanduser() if path else socket_path()


def _recv_line(sock: socket.socket, limit: int = MAX_REQUEST_BYTES) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = sock.recv(4096)
        if not chunk:
            break
        newline = chunk.find(b"\n")
        if newline != -1:
            chunks.append(chunk[: newline + 1])
            break
        chunks.append(chunk)
        total += len(chunk)
        if total > limit:
            raise IPCProtocolError("Request is too large")
    return b"".join(chunks)


class IPCServer:
    """Unix socket server that dispatches JSON requests to handlers.

    ``handlers`` maps a command name to a callable that receives the request
    parameters (a dict without the ``command`` key). Alternatively a
    ``controller`` object may define ``cmd_<command>(params)`` methods. Unknown
    commands return an error response; exceptions in handlers are caught and
    returned as errors so one bad request cannot kill the server.
    """

    def __init__(
        self,
        path: Path | str | None = None,
        handlers: dict[str, Callable[[dict], Any]] | None = None,
        *,
        controller: Any | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.path = normalize_path(path)
        self.handlers = dict(handlers or {})
        self.controller = controller
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._started = False

    @property
    def running(self) -> bool:
        return self._started and self._thread is not None and self._thread.is_alive()

    def start(self) -> Path:
        """Bind the socket and start the accept loop on a daemon thread."""
        self._bind()
        self._thread = threading.Thread(
            target=self._accept_loop,
            name="copper-launcher-ipc",
            daemon=True,
        )
        self._thread.start()
        return self.path

    def serve_forever(self) -> None:
        """Bind (if needed) and serve in the current thread until stopped."""
        if self._sock is None:
            self._bind()
        self._accept_loop()

    def _bind(self) -> None:
        with self._lock:
            if self._sock is not None:
                return
            parent = self.path.parent
            parent.mkdir(parents=True, exist_ok=True)
            try:
                parent.chmod(0o700)
            except OSError:
                pass
            if self.path.exists() or self.path.is_symlink():
                try:
                    mode = self.path.lstat().st_mode
                except OSError:
                    mode = 0
                if not stat.S_ISSOCK(mode):
                    raise IPCAddressInUseError(
                        f"IPC path {self.path} exists and is not a socket"
                    )
                probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                probe.settimeout(0.3)
                try:
                    probe.connect(str(self.path))
                except (ConnectionRefusedError, FileNotFoundError, OSError):
                    try:
                        self.path.unlink()
                    except OSError as exc:
                        raise IPCAddressInUseError(
                            f"Could not remove stale socket {self.path}: {exc}"
                        ) from exc
                else:
                    raise IPCAddressInUseError(
                        f"Another Copper Launcher instance is already listening on {self.path}"
                    )
                finally:
                    probe.close()
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                server.bind(str(self.path))
                os.chmod(self.path, 0o600)
                server.listen(16)
                server.settimeout(0.2)
            except OSError as exc:
                server.close()
                raise IPCConnectionError(
                    f"Could not bind IPC socket {self.path}: {exc}"
                ) from exc
            self._sock = server
            self._stop_event.clear()
            self._started = True

    def _accept_loop(self) -> None:
        server = self._sock
        if server is None:
            return
        while not self._stop_event.is_set():
            try:
                conn, _addr = server.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            try:
                with conn:
                    conn.settimeout(self.timeout)
                    self._serve_connection(conn)
            except OSError:
                continue
        self._started = False

    def _serve_connection(self, conn: socket.socket) -> None:
        buffer = b""
        while not self._stop_event.is_set():
            try:
                chunk = conn.recv(4096)
            except (TimeoutError, OSError):
                break
            if not chunk:
                break
            buffer += chunk
            if len(buffer) > MAX_REQUEST_BYTES:
                response = {"ok": False, "error": "Request is too large"}
                self._write_response(conn, response)
                break
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                line = line.strip()
                if not line:
                    continue
                response = self._process_line(line)
                if not self._write_response(conn, response):
                    return
        # Tolerate a final request without a trailing newline.
        remainder = buffer.strip()
        if remainder and not self._stop_event.is_set():
            self._write_response(conn, self._process_line(remainder))

    def _write_response(self, conn: socket.socket, response: dict) -> bool:
        try:
            payload = json.dumps(response, default=str).encode("utf-8") + b"\n"
            conn.sendall(payload)
            return True
        except OSError:
            return False

    def _process_line(self, line: bytes) -> dict:
        try:
            request = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return {"ok": False, "error": f"Invalid JSON request: {exc}"}
        if not isinstance(request, dict):
            return {"ok": False, "error": "Request must be a JSON object"}
        return self.dispatch(request)

    def dispatch(self, request: dict) -> dict:
        """Dispatch one request dict and return a response dict."""
        command = request.get("command")
        if not isinstance(command, str) or not command:
            return {"ok": False, "error": "Missing 'command'"}
        params = {key: value for key, value in request.items() if key != "command"}
        nested = params.get("params")
        if isinstance(nested, dict):
            params = {**params, **nested}
            params.pop("params", None)
        try:
            result = self._invoke(command, params)
        except Exception as exc:  # noqa: BLE001 - reported over the socket
            LOGGER.debug("IPC command %s failed: %s", command, exc)
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "result": result}

    def _invoke(self, command: str, params: dict) -> Any:
        handler = self.handlers.get(command)
        if handler is not None:
            return handler(params)
        if self.controller is not None:
            method = getattr(self.controller, f"cmd_{command}", None)
            if callable(method):
                return method(params)
        if command == "ping":
            return {"pong": True, "pid": os.getpid(), "socket": str(self.path)}
        if command == "status":
            return {"pid": os.getpid(), "socket": str(self.path)}
        known = sorted(self.handlers)
        if self.controller is not None:
            known = sorted(
                set(known)
                | {
                    name[4:]
                    for name in dir(self.controller)
                    if name.startswith("cmd_") and callable(getattr(self.controller, name))
                }
            )
        raise ValueError(f"Unknown command '{command}'. Known commands: {', '.join(known)}")

    def stop(self, timeout: float = 2.0) -> None:
        """Stop the accept loop, close the socket, and remove the socket file."""
        self._stop_event.set()
        sock = self._sock
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        if sock is not None:
            try:
                if self.path.exists() and stat.S_ISSOCK(self.path.lstat().st_mode):
                    self.path.unlink()
            except OSError:
                pass
        self._sock = None
        self._thread = None
        self._started = False

    close = stop

    def __enter__(self) -> Self:
        if not self._started:
            self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()


def send_request(
    command: str,
    *,
    socket_path: Path | str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    params: dict | None = None,
    **arguments: Any,
) -> dict:
    """Send one command to the running app and return the decoded response."""
    path = normalize_path(socket_path)
    payload: dict[str, Any] = {"command": command}
    if isinstance(params, dict):
        payload.update(params)
    payload.update(arguments)
    payload = {key: value for key, value in payload.items() if value is not None}
    data = json.dumps(payload, default=str).encode("utf-8") + b"\n"
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(path))
        sock.sendall(data)
        raw = _recv_line(sock)
    except FileNotFoundError as exc:
        raise IPCConnectionError(
            f"Copper Launcher is not running (no socket at {path})."
        ) from exc
    except ConnectionRefusedError as exc:
        raise IPCConnectionError(
            f"Copper Launcher is not running (connection refused at {path})."
        ) from exc
    except TimeoutError as exc:
        raise IPCConnectionError(
            f"Copper Launcher did not answer within {timeout:.1f}s at {path}."
        ) from exc
    except OSError as exc:
        raise IPCConnectionError(f"IPC connection to {path} failed: {exc}") from exc
    finally:
        sock.close()
    if not raw.strip():
        raise IPCProtocolError("Copper Launcher closed the connection without a response")
    try:
        response = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IPCProtocolError(f"Invalid IPC response: {exc}") from exc
    if not isinstance(response, dict):
        raise IPCProtocolError("IPC response must be a JSON object")
    return response


def request(
    command: str,
    params: dict | None = None,
    *,
    socket_path: Path | str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict:
    """Convenience wrapper accepting a parameter dict."""
    return send_request(command, socket_path=socket_path, timeout=timeout, params=params)


def is_server_running(path: Path | str | None = None) -> bool:
    target = normalize_path(path)
    if not target.exists():
        return False
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(0.3)
    try:
        probe.connect(str(target))
        return True
    except OSError:
        return False
    finally:
        probe.close()
