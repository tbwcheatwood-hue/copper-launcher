"""Sequence engine tests: readiness gates, retries, teardown and dry-run."""

from __future__ import annotations

import os
import signal
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from copper_launcher.core.probes import Probe
from copper_launcher.core.process import ProcessManager, terminate_process_group
from copper_launcher.core.readiness import (
    HttpHealthGate,
    ProcessAliveGate,
    StdoutRegexGate,
    TcpPortGate,
    build_readiness_gates,
    wait_for_gates,
    wait_for_readiness,
)
from copper_launcher.core.runner import CancellationToken
from copper_launcher.core.sequence import (
    SequenceCallbacks,
    SequenceResult,
    SequentialSequenceEngine,
    evaluate_condition,
    parse_failure_policy,
)


class FakeProcessManager:
    """In-memory ProcessManager stand-in with optional failure and barrier hooks."""

    def __init__(self, tmp_path, *, fail_keys=(), barrier=None):
        self.tmp_path = tmp_path
        self.fail_keys = set(fail_keys)
        self.barrier = barrier
        self.spawn_calls: list[str] = []
        self.succeeded: set[str] = set()
        self.serialized = False
        self._lock = threading.Lock()
        self._active = 0
        self.max_active = 0
        self.probe_calls = 0

    def resolve(self, app, refresh=False):
        return [f"cmd-{app['key']}"], [f"cmd-{app['key']}"]

    def prepare_log(self, app):
        return self.tmp_path / f"{app['key']}.log"

    def spawn(self, argv, log_path):
        key = argv[0].removeprefix("cmd-")
        with self._lock:
            self.spawn_calls.append(key)
            self._active += 1
            self.max_active = max(self.max_active, self._active)
        try:
            if self.barrier is not None:
                try:
                    self.barrier.wait(timeout=2.0)
                except threading.BrokenBarrierError:
                    self.serialized = True
            if key in self.fail_keys:
                return False, 0
            with self._lock:
                self.succeeded.add(key)
            return True, 4000 + len(self.spawn_calls)
        finally:
            with self._lock:
                self._active -= 1

    def inspect(self, app, ports=None):
        self.probe_calls += 1
        return Probe(running=False, port_open=False, open_port=None, http_ok=False, summary="probe")

    def is_verified(self, app, probe):
        return app["key"] in self.succeeded

    def command_exists(self, argv):
        return True

    def normalize_argv(self, argv):
        return list(argv)


def _app(key, **extra):
    app = {
        "key": key,
        "name": key.title(),
        "short": key,
        "mark": "XX",
        "process_label": key,
        "verify": "process",
        "port": None,
        "alt_ports": [],
        "http_path": None,
        "basenames": [key],
        "cmd_contains": [key],
        "cmd_excludes": [],
        "timeout": 0.2,
    }
    app.update(extra)
    return app


class _OkHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, format, *args):  # noqa: A002
        return


def test_tcp_gate_wait_success_and_timeout():
    state = {"open": False, "calls": 0}

    def connect(*args, **kwargs):
        state["calls"] += 1
        return state["open"]

    gate = TcpPortGate(12345, connect=connect)
    assert wait_for_gates([gate], timeout=0.05) is False
    assert state["calls"] >= 1

    state["open"] = True
    assert wait_for_gates([gate], timeout=0.5) is True


def test_process_alive_and_stdout_regex_gates():
    alive = {"value": False}
    gate = ProcessAliveGate(pid=4321, is_alive=lambda: alive["value"])
    assert wait_for_gates([gate], timeout=0.05) is False
    alive["value"] = True
    assert wait_for_gates([gate], timeout=0.5) is True

    output = {"text": "starting\n"}
    regex_gate = StdoutRegexGate("(?i)ready|listening", output=lambda: output["text"])
    assert wait_for_gates([regex_gate], timeout=0.05) is False
    output["text"] += "SERVER READY on 1234\n"
    assert wait_for_gates([regex_gate], timeout=0.5) is True


def test_http_health_gate_against_local_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _OkHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        gate = HttpHealthGate(port, "/health")
        assert wait_for_gates([gate], timeout=2.0) is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_build_readiness_gates_and_readiness_helper():
    gates = build_readiness_gates(
        [
            {"type": "tcp", "port": 1234},
            {"type": "http", "port": 1234, "path": "/health"},
            {"type": "process", "pid": 42},
            {"type": "stdout_regex", "pattern": "ready"},
        ]
    )
    assert [type(gate) for gate in gates] == [
        TcpPortGate,
        HttpHealthGate,
        ProcessAliveGate,
        StdoutRegexGate,
    ]
    assert wait_for_readiness([{"type": "process", "pid": os.getpid()}], timeout=1.0) is True


def test_wait_for_gates_respects_cancelled_token():
    token = CancellationToken(cancelled=True)
    gate = TcpPortGate(12345, connect=lambda *a, **k: True)
    assert wait_for_gates([gate], timeout=1.0, token=token) is False


def test_parse_failure_policy_variants():
    abort = parse_failure_policy("abort")
    assert abort.action == "abort"
    assert abort.max_attempts == 1
    cont = parse_failure_policy("continue")
    assert cont.action == "continue"
    notify = parse_failure_policy("notify")
    assert notify.action == "notify"
    retry = parse_failure_policy({"action": "retry", "max_attempts": 4, "backoff_sec": 0.01})
    assert retry.action == "retry"
    assert retry.max_attempts == 4
    assert retry.backoff_sec == pytest.approx(0.01)
    with pytest.raises(ValueError):
        parse_failure_policy("explode")
    with pytest.raises(ValueError):
        parse_failure_policy({"action": "retry", "max_attempts": 0})


def test_evaluate_condition_unknown_rejected():
    assert evaluate_condition({"type": "command_exists", "command": "true"}) is True
    assert evaluate_condition({"type": "command_exists", "command": "copper-no-such-cmd-xyz"}) is False
    with pytest.raises(ValueError):
        evaluate_condition({"type": "nope"})


def test_dry_run_previews_without_spawning(tmp_path):
    apps = [_app("alpha"), _app("beta", on_failure="continue")]

    class NoSpawnManager(FakeProcessManager):
        def spawn(self, argv, log_path):
            raise AssertionError("dry-run must not spawn processes")

        def prepare_log(self, app):
            raise AssertionError("dry-run must not prepare log files")

    manager = NoSpawnManager(tmp_path)
    engine = SequentialSequenceEngine(apps, process_manager=manager, launch_gap_sec=0)
    result = engine.run(dry_run=True)
    assert isinstance(result, SequenceResult)
    assert result.success is True
    assert result.dry_run is True
    assert len(result.plan) == 2
    names = [item.get("name") or item.get("key") for item in result.plan]
    assert names == ["Alpha", "Beta"]
    assert all(
        item.get("argv") == [f"cmd-{key}"]
        for item, key in zip(result.plan, ["alpha", "beta"], strict=True)
    )


def test_retry_policy_attempts_max_attempts(tmp_path):
    apps = [_app("flaky", on_failure={"action": "retry", "max_attempts": 3, "backoff_sec": 0})]
    manager = FakeProcessManager(tmp_path, fail_keys={"flaky"})
    logs: list[str] = []
    callbacks = SequenceCallbacks(log=logs.append)
    engine = SequentialSequenceEngine(apps, process_manager=manager, launch_gap_sec=0)
    result = engine.run(callbacks=callbacks)
    assert result.success is False
    assert manager.spawn_calls.count("flaky") == 3
    assert result.outcomes[0].attempts == 3
    assert result.outcomes[0].success is False


def test_on_failure_abort_and_continue(tmp_path):
    abort_apps = [_app("bad", on_failure="abort"), _app("good")]
    abort_manager = FakeProcessManager(tmp_path, fail_keys={"bad"})
    abort_result = SequentialSequenceEngine(
        abort_apps, process_manager=abort_manager, launch_gap_sec=0
    ).run()
    assert abort_result.success is False
    assert "good" not in abort_manager.spawn_calls
    assert len(abort_result.outcomes) == 1

    continue_apps = [_app("bad", on_failure="continue"), _app("good")]
    continue_manager = FakeProcessManager(tmp_path, fail_keys={"bad"})
    continue_result = SequentialSequenceEngine(
        continue_apps, process_manager=continue_manager, launch_gap_sec=0
    ).run()
    assert continue_result.success is False
    assert continue_manager.spawn_calls == ["bad", "good"]
    assert len(continue_result.outcomes) == 2
    assert continue_result.outcomes[1].success is True


def test_condition_skips_step(tmp_path):
    apps = [
        _app(
            "gated",
            condition={"type": "command_exists", "command": "copper-no-such-cmd-xyz"},
        ),
        _app("always"),
    ]
    manager = FakeProcessManager(tmp_path)
    result = SequentialSequenceEngine(apps, process_manager=manager, launch_gap_sec=0).run()
    assert result.success is True
    assert "gated" not in manager.spawn_calls
    assert manager.spawn_calls == ["always"]
    assert result.outcomes[0].skipped is True


def test_parallel_stage_runs_concurrently(tmp_path):
    barrier = threading.Barrier(2)
    manager = FakeProcessManager(tmp_path, barrier=barrier)
    apps = [_app("one", stage=1), _app("two", stage=1)]
    result = SequentialSequenceEngine(apps, process_manager=manager, launch_gap_sec=0).run()
    assert result.success is True
    assert manager.serialized is False
    assert manager.max_active >= 2
    assert sorted(manager.spawn_calls) == ["one", "two"]


def test_terminate_process_group_sends_term_then_kill(monkeypatch):
    signals: list[tuple[int, int]] = []
    alive = {"value": True}
    pid = os.getpid()
    monkeypatch.setattr(os, "getpgid", lambda _pid: pid)

    def fake_killpg(pgid, sig):
        signals.append((pgid, sig))
        if sig == signal.SIGKILL:
            alive["value"] = False

    monkeypatch.setattr(os, "killpg", fake_killpg)
    ok = terminate_process_group(
        pid, grace_sec=0.02, is_alive=lambda: alive["value"]
    )
    assert ok is True
    sent = [sig for _pgid, sig in signals]
    assert signal.SIGTERM in sent
    assert signal.SIGKILL in sent
    assert all(pgid == pid for pgid, _sig in signals)


def test_process_manager_exposes_tracked_teardown_api(tmp_path):
    manager = ProcessManager(log_root=tmp_path)
    assert callable(getattr(manager, "spawn_tracked", None))
    assert callable(getattr(manager, "stop_tracked", None))
