"""Unix socket IPC server, client, and CLI tests."""

from __future__ import annotations

import socket
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from copper_launcher.cli import main as cli_main
from copper_launcher.core.ipc import (
    IPCConnectionError,
    IPCServer,
    send_request,
    socket_path,
)


def _start(server: IPCServer) -> IPCServer:
    if hasattr(server, "start"):
        server.start()
    elif hasattr(server, "serve_forever"):
        import threading

        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
    else:  # pragma: no cover - alternative construction
        raise AssertionError("IPCServer has no start/serve_forever method")
    return server


def _stop(server: IPCServer) -> None:
    for name in ("stop", "shutdown", "close"):
        method = getattr(server, name, None)
        if callable(method):
            try:
                method()
            except Exception:
                pass


def _payload(response):
    if isinstance(response, dict) and "ok" in response:
        assert response["ok"] is True, response
        return response.get("result", response)
    return response


def _handlers(calls: list):
    def record(name):
        def handler(params=None, **kwargs):
            payload = params if params is not None else kwargs
            calls.append((name, payload))
            return {"command": name, "params": payload}

        return handler

    return {name: record(name) for name in ("run", "stop", "status", "profile", "show", "quit")}


def test_socket_path_uses_xdg_runtime_dir(isolated_user_env):
    path = Path(socket_path())
    assert path.parent == isolated_user_env["runtime_dir"]
    assert path.name == "copper-launcher.sock"


def test_ipc_roundtrip_commands_and_permissions(tmp_path):
    sock = tmp_path / "copper.sock"
    calls: list = []
    server = _start(IPCServer(path=sock, handlers=_handlers(calls)))
    try:
        assert sock.exists()
        assert stat.S_IMODE(sock.stat().st_mode) == 0o600

        assert _payload(send_request("status", socket_path=sock, timeout=2.0))["command"] == "status"
        assert (
            _payload(
                send_request("run", socket_path=sock, timeout=2.0, args=["lmstudio"])
            )["command"]
            == "run"
        )
        assert _payload(send_request("stop", socket_path=sock, timeout=2.0, id="lmstudio"))[
            "command"
        ] == "stop"
        assert _payload(send_request("profile", socket_path=sock, timeout=2.0, name="Dev"))[
            "command"
        ] == "profile"
        assert _payload(send_request("show", socket_path=sock, timeout=2.0))["command"] == "show"
        assert _payload(send_request("quit", socket_path=sock, timeout=2.0))["command"] == "quit"
    finally:
        _stop(server)

    names = [name for name, _params in calls]
    assert names == ["status", "run", "stop", "profile", "show", "quit"]
    assert "lmstudio" in str(dict(calls)["run"])
    assert "Dev" in str(dict(calls)["profile"])


def test_unknown_command_returns_error(tmp_path):
    sock = tmp_path / "unknown.sock"
    server = _start(IPCServer(path=sock, handlers={"status": lambda params=None: {"ok": 1}}))
    try:
        try:
            response = send_request("does-not-exist", socket_path=sock, timeout=2.0)
        except Exception as exc:  # server may return an error envelope or raise
            assert "unknown" in str(exc).lower() or "command" in str(exc).lower()
        else:
            assert isinstance(response, dict)
            assert response.get("ok") is False or "error" in response
    finally:
        _stop(server)


def test_stale_socket_is_replaced(tmp_path):
    sock_path = tmp_path / "stale.sock"
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stale.bind(str(sock_path))
    stale.close()
    assert sock_path.exists()

    calls: list = []
    server = _start(IPCServer(path=sock_path, handlers=_handlers(calls)))
    try:
        payload = _payload(send_request("status", socket_path=sock_path, timeout=2.0))
        assert payload["command"] == "status"
    finally:
        _stop(server)


def test_client_without_server_raises_connection_error(tmp_path):
    missing = tmp_path / "missing.sock"
    with pytest.raises(IPCConnectionError):
        send_request("status", socket_path=missing, timeout=0.5)


def test_cli_help_needs_no_qt_and_returns_zero(capsys):
    assert cli_main(["--help"]) == 0
    captured = capsys.readouterr()
    text = (captured.out + captured.err).lower()
    assert "usage" in text or "copper" in text

    repo = Path(__file__).resolve().parents[1]
    code = (
        "import sys; sys.modules['PySide6'] = None; "
        "from copper_launcher.cli import main; raise SystemExit(main(['--help']))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd="/tmp",
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(repo)},
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert "usage" in (result.stdout + result.stderr).lower()


def test_cli_talks_to_running_server(tmp_path, capsys):
    sock = tmp_path / "cli.sock"
    calls: list = []
    server = _start(IPCServer(path=sock, handlers=_handlers(calls)))
    try:
        assert cli_main(["--socket", str(sock), "status"]) == 0
        out = capsys.readouterr().out
        assert out.strip()
        assert calls[-1][0] == "status"

        assert cli_main(["--socket", str(sock), "run", "lmstudio"]) == 0
        assert calls[-1][0] == "run"
        assert "lmstudio" in str(calls[-1][1])

        assert cli_main(["--socket", str(sock), "stop", "lmstudio"]) == 0
        assert calls[-1][0] == "stop"
        assert "lmstudio" in str(calls[-1][1])

        assert cli_main(["--socket", str(sock), "profile", "Dev"]) == 0
        assert calls[-1][0] == "profile"
        assert "Dev" in str(calls[-1][1])

        assert cli_main(["--socket", str(sock), "show"]) == 0
        assert calls[-1][0] == "show"
        assert cli_main(["--socket", str(sock), "quit"]) == 0
        assert calls[-1][0] == "quit"
    finally:
        _stop(server)


def test_cli_reports_connection_failure(tmp_path, capsys):
    missing = tmp_path / "missing.sock"
    assert cli_main(["--socket", str(missing), "status"]) == 1
    captured = capsys.readouterr()
    assert (captured.out + captured.err).strip()


def test_tray_module_imports_without_display():
    import importlib

    module = importlib.import_module("copper_launcher.ui.tray")
    assert module is not None
