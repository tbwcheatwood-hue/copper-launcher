"""Telemetry monitor and custom poller tests."""

from __future__ import annotations

import os
import subprocess
import time

import pytest

from copper_launcher.core.monitor import (
    TelemetryMonitor,
    process_resources,
    run_custom_poller,
    telemetry_config,
)


def test_telemetry_config_normalizes_shapes():
    disabled = telemetry_config({"key": "x"})
    assert disabled["enabled"] is False

    enabled = telemetry_config({"key": "x", "telemetry": True})
    assert enabled["enabled"] is True
    assert enabled["interval_sec"] > 0

    custom = telemetry_config(
        {
            "key": "x",
            "telemetry": {
                "command": "echo 42",
                "interval_sec": 2.5,
                "timeout_sec": 0.5,
                "pid": 123,
            },
        }
    )
    assert custom["command"] == "echo 42"
    assert custom["interval_sec"] == pytest.approx(2.5)
    assert custom["timeout_sec"] == pytest.approx(0.5)
    assert custom["pid"] == 123

    alias = telemetry_config(
        {"key": "x", "telemetry_command": "printf up", "telemetry_interval_sec": 3}
    )
    assert alias["command"] == "printf up"
    assert alias["interval_sec"] == pytest.approx(3)

    sanitized = telemetry_config(
        {"key": "x", "telemetry": {"interval_sec": -1, "timeout_sec": "bad"}}
    )
    assert sanitized["interval_sec"] > 0
    assert sanitized["timeout_sec"] > 0


def test_process_resources_for_current_process():
    sample = process_resources(os.getpid())
    assert sample is not None
    assert sample["pid"] == os.getpid()
    assert float(sample["cpu"]) >= 0.0
    assert float(sample["ram_mb"]) >= 0.0


def test_process_resources_for_missing_pid_is_safe():
    assert process_resources(999999999) is None


def test_run_custom_poller_success_failure_and_timeout():
    captured = {}

    def fake_run(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        command = args[0] if args else kwargs.get("command")
        if isinstance(command, (list, tuple)):
            command = " ".join(command)
        if "fail" in str(command):
            return subprocess.CompletedProcess(command, 2, "", "boom")
        if "slow" in str(command):
            raise subprocess.TimeoutExpired(command, kwargs.get("timeout", 1))
        return subprocess.CompletedProcess(command, 0, "42\n", "")

    ok = run_custom_poller("echo 42", timeout_sec=1.0, run=fake_run)
    assert ok["ok"] is True and "42" in ok["output"]
    assert "args" in captured and "kwargs" in captured

    failed = run_custom_poller("fail-now", timeout_sec=1.0, run=fake_run)
    assert failed["ok"] is False
    assert "boom" in str(failed).lower() or "error" in str(failed).lower()

    timed_out = run_custom_poller("slow-now", timeout_sec=0.2, run=fake_run)
    assert timed_out["ok"] is False
    assert "tim" in str(timed_out.get("error", "")).lower()


def test_run_custom_poller_rejects_empty_command():
    result = run_custom_poller("", timeout_sec=1.0, run=lambda *a, **k: None)
    assert result["ok"] is False
    assert result["output"] == ""


def test_telemetry_monitor_async_delivery_without_subprocess():
    samples: list = []

    def fake_runner(*args, **kwargs):
        return subprocess.CompletedProcess(args[0] if args else "echo 42", 0, "42\n", "")

    monitor = TelemetryMonitor(
        on_sample=lambda key, sample: samples.append(sample),
        runner=fake_runner,
    )
    monitor.configure(
        [
            {
                "key": "alpha",
                "telemetry": {
                    "command": "echo 42",
                    "interval_sec": 0.05,
                    "timeout_sec": 1.0,
                },
            }
        ]
    )
    monitor.start()
    start = time.monotonic()
    deadline = start + 1.5
    while time.monotonic() < deadline and not samples:
        time.sleep(0.01)
    elapsed = time.monotonic() - start
    try:
        monitor.stop()
    finally:
        assert monitor.is_running is False
    assert samples, "TelemetryMonitor did not deliver a sample"
    assert elapsed < 1.5
    assert "42" in str(samples[0])
