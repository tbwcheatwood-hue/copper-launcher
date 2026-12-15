"""Sequence engine interface and the baseline sequential implementation.

This module is Qt-free so it can be tested headless and reused by CLI/IPC
callers. Callbacks are invoked synchronously on the engine thread; Qt workers
in ``sequence_worker.py`` marshal them to signals.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Callable

from ..config.constants import (
    CHECKING,
    FAILED,
    LAUNCH_GAP_SEC,
    LAUNCHING,
    OLLAMA_SERVICE,
    VERIFIED,
)
from .probes import inspect_app, is_verified, service_state
from .process import LogTail, ProcessManager
from .runner import CancellationToken


@dataclass
class SequenceCallbacks:
    """Callbacks emitted while a sequence runs."""

    log: Callable[[str], None] = lambda _message: None
    status: Callable[[int, str], None] = lambda _index, _status: None
    progress: Callable[[int, int], None] = lambda _completed, _total: None


@dataclass
class StepOutcome:
    index: int
    name: str
    success: bool
    status: str
    skipped: bool = False


@dataclass
class SequenceResult:
    success: bool
    outcomes: list[StepOutcome] = field(default_factory=list)
    cancelled: bool = False
    error: str | None = None


class SequenceEngine(ABC):
    """Interface for sequence execution strategies (readiness gates, DAG, ...)."""

    @abstractmethod
    def run(
        self,
        indices: list[int] | None = None,
        callbacks: SequenceCallbacks | None = None,
        token: CancellationToken | None = None,
    ) -> SequenceResult:
        """Execute the selected steps and return a structured result."""

    def plan(self, indices: list[int] | None = None) -> list[dict]:
        """Return a preview of the steps that would run."""
        raise NotImplementedError


class SequentialSequenceEngine(SequenceEngine):
    """Run steps one at a time, verifying each before moving on."""

    def __init__(
        self,
        apps: list[dict],
        process_manager: ProcessManager | None = None,
        *,
        stop_on_failure: bool = False,
        launch_gap_sec: float = LAUNCH_GAP_SEC,
    ):
        self.apps = apps
        self.process_manager = process_manager or ProcessManager()
        self.stop_on_failure = stop_on_failure
        self.launch_gap_sec = launch_gap_sec
        self._tail: LogTail | None = None

    def plan(self, indices: list[int] | None = None) -> list[dict]:
        selected = list(range(len(self.apps))) if indices is None else list(indices)
        preview: list[dict] = []
        for index in selected:
            if not (0 <= index < len(self.apps)):
                continue
            app = self.apps[index]
            argv, notes = self.process_manager.resolve(app, refresh=True)
            preview.append(
                {
                    "index": index,
                    "key": app["key"],
                    "name": app["name"],
                    "argv": list(argv) if argv else None,
                    "notes": list(notes),
                    "verify": app.get("verify"),
                    "timeout": app.get("timeout"),
                }
            )
        return preview

    def run(
        self,
        indices: list[int] | None = None,
        callbacks: SequenceCallbacks | None = None,
        token: CancellationToken | None = None,
    ) -> SequenceResult:
        callbacks = callbacks or SequenceCallbacks()
        token = token or CancellationToken()
        selected = list(range(len(self.apps))) if indices is None else list(indices)
        total = len(selected)
        result = SequenceResult(success=True)
        try:
            for step, index in enumerate(selected, start=1):
                if token.cancelled:
                    result.success = False
                    result.cancelled = True
                    break
                callbacks.progress(step - 1, total)
                outcome = self._run_one(index, callbacks, token)
                result.outcomes.append(outcome)
                if not outcome.success:
                    result.success = False
                    if self.stop_on_failure or token.cancelled:
                        if token.cancelled:
                            result.cancelled = True
                        break
                if step < total and not self._pause_between_launches(callbacks, token):
                    result.success = False
                    result.cancelled = token.cancelled
                    break
            if not token.cancelled:
                callbacks.progress(total, total)
        except Exception as exc:  # keep the caller alive
            result.success = False
            result.error = str(exc)
            callbacks.log(f"Launch sequence failed: {exc}")
        return result

    def _run_one(
        self, index: int, callbacks: SequenceCallbacks, token: CancellationToken
    ) -> StepOutcome:
        if not (0 <= index < len(self.apps)):
            return StepOutcome(index, "", False, FAILED)
        app = self.apps[index]
        name = app["name"]
        callbacks.status(index, CHECKING)
        callbacks.log(f"--- {name} ---")
        argv, notes = self.process_manager.resolve(app, refresh=True)
        if argv:
            callbacks.log("Command: " + " ".join(argv))
        else:
            callbacks.log("Executable not found. Searched: " + ", ".join(notes))
        probe = self.process_manager.inspect(app)
        callbacks.log(probe.summary)
        if self.process_manager.is_verified(app, probe):
            callbacks.status(index, VERIFIED)
            callbacks.log(f"{name} already running. Skipping launch.")
            return StepOutcome(index, name, True, VERIFIED, skipped=True)
        callbacks.status(index, LAUNCHING)
        if app["key"] == "ollama":
            ok, status = self._launch_ollama(app, index, argv, callbacks, token)
            return StepOutcome(index, name, ok, status)
        if not argv or not self.process_manager.command_exists(argv):
            import os

            if argv and os.sep in argv[0] and os.path.isfile(argv[0]):
                callbacks.log(f"{argv[0]} exists but is not executable.")
            callbacks.status(index, FAILED)
            callbacks.log(f"{name} could not be launched.")
            return StepOutcome(index, name, False, FAILED)
        ok, status = self._spawn_and_verify(app, index, argv, callbacks, token)
        return StepOutcome(index, name, ok, status)

    def _pause_between_launches(
        self, callbacks: SequenceCallbacks, token: CancellationToken
    ) -> bool:
        """Wait before the next program. False when the sequence is cancelled."""
        if self.launch_gap_sec <= 0:
            return not token.cancelled
        callbacks.log(f"Waiting {self.launch_gap_sec} seconds before the next program.")
        deadline = time.monotonic() + self.launch_gap_sec
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if token.wait(min(0.2, max(remaining, 0.0))):
                return False
        return not token.cancelled

    def _launch_ollama(
        self,
        app: dict,
        index: int,
        argv: list[str] | None,
        callbacks: SequenceCallbacks,
        token: CancellationToken,
    ) -> tuple[bool, str]:
        import subprocess

        state = service_state(OLLAMA_SERVICE)
        callbacks.log(f"systemd {OLLAMA_SERVICE}.service is {state}.")
        probe = self.process_manager.inspect(app)
        if probe.running or probe.port_open or state in {"active", "activating"}:
            callbacks.log(f"Waiting for HTTP {app['http_path']} on the existing service.")
            if self._wait_until_verified(app, index, callbacks, token):
                return True, VERIFIED
            callbacks.status(index, FAILED)
            callbacks.log("Ollama is present, but /api/tags did not succeed.")
            return False, FAILED
        try:
            result = subprocess.run(
                ["systemctl", "start", OLLAMA_SERVICE],
                capture_output=True,
                text=True,
                timeout=4,
            )
            message = (result.stderr or result.stdout or "").strip()
            if message:
                callbacks.log(message)
            if result.returncode == 0:
                callbacks.log(f"Started {OLLAMA_SERVICE}.service.")
                if self._wait_until_verified(app, index, callbacks, token):
                    return True, VERIFIED
                callbacks.status(index, FAILED)
                callbacks.log("ollama.service started, but /api/tags did not succeed.")
                return False, FAILED
        except (OSError, subprocess.TimeoutExpired) as exc:
            callbacks.log(f"systemctl start {OLLAMA_SERVICE} did not finish: {exc}")
        probe = self.process_manager.inspect(app)
        if probe.running or probe.port_open:
            if self._wait_until_verified(app, index, callbacks, token):
                return True, VERIFIED
            callbacks.status(index, FAILED)
            return False, FAILED
        if not argv or not self.process_manager.command_exists(argv):
            callbacks.status(index, FAILED)
            callbacks.log("ollama serve is not available.")
            return False, FAILED
        callbacks.log("Starting detached `ollama serve`.")
        return self._spawn_and_verify(app, index, argv, callbacks, token)

    def _spawn_and_verify(
        self,
        app: dict,
        index: int,
        argv: list[str],
        callbacks: SequenceCallbacks,
        token: CancellationToken,
    ) -> tuple[bool, str]:
        name = app["name"]
        log_path = self.process_manager.prepare_log(app)
        self._tail = LogTail(log_path)
        callbacks.log(f"Launching {' '.join(self.process_manager.normalize_argv(argv))}")
        callbacks.log(f"Logging to {log_path}")
        try:
            ok, pid = self.process_manager.spawn(argv, log_path)
        except Exception as exc:  # noqa: BLE001 - reported to the user
            callbacks.status(index, FAILED)
            callbacks.log(f"Failed to detach {name}: {exc}")
            return False, FAILED
        if not ok:
            callbacks.status(index, FAILED)
            callbacks.log(f"spawn returned failure for {name}.")
            return False, FAILED
        callbacks.log(f"Detached pid {pid}.")
        if self._wait_until_verified(app, index, callbacks, token):
            return True, VERIFIED
        self._drain_log(callbacks)
        callbacks.status(index, FAILED)
        callbacks.log(f"{name} was not verified within {app['timeout']}s.")
        return False, FAILED

    def _wait_until_verified(
        self,
        app: dict,
        index: int,
        callbacks: SequenceCallbacks,
        token: CancellationToken,
    ) -> bool:
        deadline = time.monotonic() + app["timeout"]
        while time.monotonic() < deadline:
            if token.cancelled:
                return False
            self._drain_log(callbacks)
            probe = inspect_app(app)
            if is_verified(app, probe):
                callbacks.status(index, VERIFIED)
                callbacks.log(f"{app['name']} verified. {probe.summary}")
                return True
            if token.wait(0.4):
                return False
        return False

    def _drain_log(self, callbacks: SequenceCallbacks) -> None:
        if not self._tail:
            return
        text = self._tail.read_new()
        for line in text.splitlines():
            cleaned = line.rstrip()
            if cleaned:
                callbacks.log(cleaned)
