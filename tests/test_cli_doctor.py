"""Doctor checks, single-instance handoff, and CLI coverage."""

from __future__ import annotations

import json

from copper_launcher.cli import main as cli_main


def test_doctor_command_reports_checks_and_json(capsys):
    assert cli_main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "Bundled assets" in out
    assert "Config directory" in out
    assert "Display and tray" in out
    assert "FAIL" not in out

    assert cli_main(["doctor", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert isinstance(data, list) and data
    names = {item["name"] for item in data}
    assert {"Bundled assets", "Config directory", "IPC socket"} <= names
    assert all(item["status"] in {"ok", "warn", "fail"} for item in data)


def test_doctor_fails_on_corrupt_sequence_file(capsys):
    from copper_launcher.config.paths import sequence_path

    path = sequence_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken", encoding="utf-8")
    assert cli_main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "[FAIL] Sequence file" in out


def test_show_running_instance_forwards_show(tmp_path):
    from copper_launcher.app import _show_running_instance
    from copper_launcher.core.ipc import IPCServer

    calls: list = []
    sock = tmp_path / "handoff.sock"
    server = IPCServer(path=sock, handlers={"show": lambda params: calls.append(params) or {"shown": True}})
    server.start()
    try:
        assert _show_running_instance(sock) is True
        assert len(calls) == 1
    finally:
        server.stop()
    assert _show_running_instance(tmp_path / "missing.sock") is False


def test_second_launch_hands_off_and_exits(monkeypatch, tmp_path):
    from copper_launcher import app as app_module
    from copper_launcher.core import ipc
    from copper_launcher.ui import ipc_bridge

    calls: list = []
    path = tmp_path / "running.sock"
    server = ipc.IPCServer(
        path=path,
        handlers={"show": lambda params: calls.append(params) or {"shown": True}},
    )
    server.start()
    monkeypatch.setenv("COPPER_LAUNCHER_SOCKET", str(path))
    monkeypatch.setattr(ipc_bridge, "attach_ipc", lambda window, state=None, path=None: None)
    try:
        assert app_module.main([]) == 0
        assert len(calls) == 1
    finally:
        server.stop()
