"""Sequence engine interface and the upgraded implementation.

Qt-free so it can be tested headless and reused by CLI/IPC callers. The engine
supports readiness gates, per-step failure policies (abort, continue, notify
and retry), conditional steps, parallel stage groups or ``depends_on`` DAGs,
process-group teardown and a validation-only dry-run mode.
"""

from __future__ import annotations

import copy
import os
import shlex
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

from ..config.constants import (
    CHECKING,
    FAILED,
    LAUNCH_GAP_SEC,
    LAUNCHING,
    OLLAMA_SERVICE,
    VERIFIED,
    VERIFY_TIMEOUT_SEC,
)
from . import probes
from .process import LogTail, ProcessManager
from .readiness import build_readiness_gates, wait_for_gates
from .runner import CancellationToken

SKIPPED = "Skipped"
DRY_RUN = "Dry run"

_FAILURE_ACTIONS = {"abort", "continue", "notify", "retry", "default"}
_FAILURE_EXHAUSTED = {"abort", "continue", "notify"}
_CONDITION_TYPES = {
    "port_open": "port_open",
    "tcp": "port_open",
    "tcp_port": "port_open",
    "http_ok": "http_ok",
    "http": "http_ok",
    "http_health": "http_ok",
    "process_running": "process_running",
    "process": "process_running",
    "command_exists": "command_exists",
    "command": "command_exists",
    "env": "env",
}


@dataclass
class SequenceCallbacks:
    """Callbacks emitted while a sequence runs."""

    log: Callable[[str], None] = lambda _message: None
    status: Callable[[int, str], None] = lambda _index, _status: None
    progress: Callable[[int, int], None] = lambda _completed, _total: None
    notify: Callable[[str], None] = lambda _message: None


class _SafeCallbacks:
    """Serialize callbacks from concurrent step threads."""

    def __init__(self, callbacks: SequenceCallbacks):
        self._callbacks = callbacks
        self._lock = threading.RLock()

    def log(self, message: str) -> None:
        with self._lock:
            self._callbacks.log(message)

    def status(self, index: int, status: str) -> None:
        with self._lock:
            self._callbacks.status(index, status)

    def progress(self, completed: int, total: int) -> None:
        with self._lock:
            self._callbacks.progress(completed, total)

    def notify(self, message: str) -> None:
        with self._lock:
            self._callbacks.notify(message)


@dataclass
class FailurePolicy:
    """How a failed step is handled."""

    action: str = "default"
    max_attempts: int = 1
    backoff_sec: float = 0.0
    on_exhausted: str | None = None


@dataclass
class StepOutcome:
    index: int
    name: str
    success: bool
    status: str
    skipped: bool = False
    attempts: int = 1
    error: str | None = None


@dataclass
class SequenceResult:
    success: bool
    outcomes: list[StepOutcome] = field(default_factory=list)
    cancelled: bool = False
    error: str | None = None
    dry_run: bool = False
    plan: list[dict] = field(default_factory=list)


@dataclass
class _StepRuntime:
    index: int
    app: dict
    log_path=None
    tail: LogTail | None = None
    buffer: str = ""


def parse_failure_policy(spec) -> FailurePolicy:
    """Validate and parse an app's ``on_failure`` extension field."""
    if spec is None or spec == "":
        return FailurePolicy(action="default")
    if isinstance(spec, str):
        action = spec.strip().lower()
        if action not in _FAILURE_ACTIONS:
            raise ValueError(
                "on_failure must be one of abort, continue, notify or retry"
            )
        return FailurePolicy(
            action=action,
            max_attempts=3 if action == "retry" else 1,
        )
    if not isinstance(spec, dict):
        raise ValueError("on_failure must be a policy name or an object")  # noqa: TRY004
    action_raw = spec.get("action", spec.get("policy", spec.get("type")))
    if action_raw is None:
        action = (
            "retry"
            if ("max_attempts" in spec or "backoff_sec" in spec)
            else "abort"
        )
    else:
        if not isinstance(action_raw, str):
            raise ValueError("on_failure action must be text")
        action = action_raw.strip().lower()
    if action not in _FAILURE_ACTIONS:
        raise ValueError(
            "on_failure action must be one of abort, continue, notify or retry"
        )
    max_attempts = spec.get("max_attempts", 3 if action == "retry" else 1)
    if isinstance(max_attempts, bool) or not isinstance(max_attempts, int):
        raise ValueError("on_failure max_attempts must be a positive integer")  # noqa: TRY004
    if max_attempts < 1:
        raise ValueError("on_failure max_attempts must be a positive integer")
    backoff_raw = spec.get("backoff_sec", 0.0)
    if isinstance(backoff_raw, bool) or not isinstance(backoff_raw, (int, float)):
        raise ValueError("on_failure backoff_sec must be a non-negative number")  # noqa: TRY004
    if backoff_raw < 0:
        raise ValueError("on_failure backoff_sec must be a non-negative number")
    exhausted_raw = spec.get("on_exhausted", spec.get("then", spec.get("fallback")))
    on_exhausted = None
    if exhausted_raw is not None:
        if not isinstance(exhausted_raw, str):
            raise ValueError("on_failure on_exhausted must be abort, continue or notify")
        on_exhausted = exhausted_raw.strip().lower()
        if on_exhausted not in _FAILURE_EXHAUSTED:
            raise ValueError("on_failure on_exhausted must be abort, continue or notify")
    return FailurePolicy(
        action=action,
        max_attempts=max_attempts,
        backoff_sec=float(backoff_raw),
        on_exhausted=on_exhausted,
    )


def _condition_port(spec: dict) -> int:
    value = spec.get("port")
    if isinstance(value, bool):
        raise ValueError("condition port must be from 1 to 65535")  # noqa: TRY004
    try:
        port = int(value)
    except (TypeError, ValueError):
        raise ValueError("condition port must be from 1 to 65535") from None
    if not 1 <= port <= 65535:
        raise ValueError("condition port must be from 1 to 65535")
    return port


def _validate_condition_spec(spec) -> dict:
    if spec is None:
        return {}
    if not isinstance(spec, dict):
        raise ValueError("condition must be an object")  # noqa: TRY004
    kind_raw = spec.get("type", spec.get("kind"))
    if not isinstance(kind_raw, str) or kind_raw.strip().lower() not in _CONDITION_TYPES:
        raise ValueError(
            "Unknown condition type; expected port_open, http_ok, "
            "process_running, command_exists or env"
        )
    kind = _CONDITION_TYPES[kind_raw.strip().lower()]
    normalized = dict(spec)
    normalized["type"] = kind
    if kind in {"port_open", "http_ok"}:
        _condition_port(spec)
        path = spec.get("path", "/")
        if not isinstance(path, str) or not path:
            raise ValueError("condition path must be text")
    elif kind == "process_running":
        app_key = spec.get("app")
        process_name = spec.get("process", spec.get("name"))
        if app_key is None and not process_name:
            raise ValueError("process_running condition needs an app key or process name")
        if app_key is not None and (not isinstance(app_key, str) or not app_key):
            raise ValueError("process_running app must be text")
        if process_name is not None and (
            not isinstance(process_name, str) or not process_name
        ):
            raise ValueError("process_running process must be text")
    elif kind == "command_exists":
        command = spec.get("command")
        if not isinstance(command, str) or not command.strip():
            raise ValueError("command_exists condition needs a command")
    elif kind == "env":
        name = spec.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError("env condition needs a variable name")
        equals = spec.get("equals")
        if equals is not None and not isinstance(equals, str):
            raise ValueError("env condition equals must be text")
    return normalized


def _validate_stage(value) -> None:
    if value is None:
        return
    if isinstance(value, bool):
        raise ValueError("stage must be an integer or non-empty text")  # noqa: TRY004
    if isinstance(value, int):
        return
    if isinstance(value, str) and value.strip():
        return
    raise ValueError("stage must be an integer or non-empty text")


def _validate_depends_on(value) -> None:
    if value is None:
        return
    if not isinstance(value, list):
        raise ValueError("depends_on must be a list of step keys")  # noqa: TRY004
    for entry in value:
        if not isinstance(entry, str) or not entry.strip():
            raise ValueError("depends_on entries must be non-empty step keys")


def evaluate_condition(spec, apps: list[dict] | None = None, context: dict | None = None) -> bool:
    """Evaluate a step's ``condition`` (or ``when``) extension field."""
    if spec is None:
        return True
    normalized = _validate_condition_spec(spec)
    kind = normalized["type"]
    context = context or {}
    if kind == "port_open":
        port = _condition_port(normalized)
        checker = context.get("port_open", probes.port_connects)
        try:
            return bool(checker(port))
        except OSError:
            return False
    if kind == "http_ok":
        port = _condition_port(normalized)
        path = normalized.get("path", "/")
        if not path.startswith("/"):
            path = "/" + path
        checker = context.get("http_ok", probes.http_ok)
        try:
            return bool(checker(port, path))
        except Exception:  # noqa: BLE001 - a failed probe is simply false
            return False
    if kind == "process_running":
        app_key = normalized.get("app")
        if app_key is not None:
            for app in apps or []:
                if app.get("key") == app_key:
                    return probes.process_matches(app)
            return False
        name = normalized.get("process", normalized.get("name"))
        probe_app = {
            "basenames": [name],
            "cmd_contains": [name],
            "cmd_excludes": ["--type=", "copper_launcher.py"],
        }
        return probes.process_matches(probe_app)
    if kind == "command_exists":
        command = normalized["command"].strip()
        try:
            argv = shlex.split(command)
        except ValueError:
            return False
        if not argv:
            return False
        return probes.command_exists(argv)
    if kind == "env":
        value = os.environ.get(normalized["name"])
        if "equals" in normalized and normalized["equals"] is not None:
            return value == normalized["equals"]
        return bool(value)
    return False


def validate_step_spec(app: dict) -> None:
    """Validate the execution extensions on one app dictionary."""
    if not isinstance(app, dict):
        raise ValueError("Sequence entry must be an object")  # noqa: TRY004
    parse_failure_policy(app.get("on_failure"))
    readiness = app.get("readiness")
    if readiness:
        # ``pid=1`` is a placeholder so a bare ``{"type": "process"}`` gate
        # (the process launched for this step) validates at plan time.
        build_readiness_gates(readiness, port=app.get("port"), pid=1)
    condition = app.get("condition", app.get("when"))
    if condition is not None:
        _validate_condition_spec(condition)
    if "stage" in app:
        _validate_stage(app.get("stage"))
    if "depends_on" in app:
        _validate_depends_on(app.get("depends_on"))
        own_key = app.get("key")
        if isinstance(app.get("depends_on"), list) and own_key in app["depends_on"]:
            raise ValueError(f"Step '{own_key}' must not depend on itself")


def validate_sequence_specs(apps: list[dict], indices: list[int] | None = None) -> None:
    """Validate selected steps including depends_on references and cycles."""
    selected = list(range(len(apps))) if indices is None else [
        index for index in indices if 0 <= index < len(apps)
    ]
    for index in selected:
        validate_step_spec(apps[index])
    known_keys = {app.get("key") for app in apps if isinstance(app, dict)}
    for index in selected:
        app = apps[index]
        for dep in app.get("depends_on") or []:
            if dep not in known_keys:
                raise ValueError(
                    f"Step '{app.get('key')}' depends on unknown step '{dep}'"
                )
    # Cycle detection on the selected sub-graph.
    selected_set = set(selected)
    key_map: dict[str, list[int]] = {}
    for index in selected:
        key_map.setdefault(apps[index].get("key"), []).append(index)
    deps: dict[int, set[int]] = {index: set() for index in selected}
    for index in selected:
        for dep_key in apps[index].get("depends_on") or []:
            for dep_index in key_map.get(dep_key, []):
                if dep_index == index:
                    raise ValueError(
                        f"Step '{apps[index].get('key')}' must not depend on itself"
                    )
                if dep_index in selected_set:
                    deps[index].add(dep_index)
    # Kahn's algorithm.
    indegree = {index: len(deps[index]) for index in selected}
    dependents: dict[int, list[int]] = {index: [] for index in selected}
    for index, deps_set in deps.items():
        for dep in deps_set:
            dependents[dep].append(index)
    queue = [index for index in selected if indegree[index] == 0]
    visited = 0
    while queue:
        node = queue.pop()
        visited += 1
        for nxt in dependents[node]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)
    if visited != len(selected):
        raise ValueError("Circular depends_on dependency in sequence")


class SequenceEngine(ABC):
    """Interface for sequence execution strategies (readiness gates, DAG, ...)."""

    @abstractmethod
    def run(
        self,
        indices: list[int] | None = None,
        callbacks: SequenceCallbacks | None = None,
        token: CancellationToken | None = None,
        dry_run: bool = False,
    ) -> SequenceResult:
        """Execute the selected steps and return a structured result."""

    def plan(self, indices: list[int] | None = None) -> list[dict]:
        """Return a preview of the steps that would run."""
        raise NotImplementedError


class SequentialSequenceEngine(SequenceEngine):
    """Run steps one at a time or as parallel groups/DAGs when configured."""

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
        self._runtimes: dict[int, _StepRuntime] = {}
        self._runtime_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Planning / validation
    # ------------------------------------------------------------------

    def _selected(self, indices: list[int] | None) -> list[int]:
        if indices is None:
            return list(range(len(self.apps)))
        return [index for index in indices if 0 <= index < len(self.apps)]

    def _build_plan(self, selected: list[int]) -> list[dict]:
        preview: list[dict] = []
        for index in selected:
            app = self.apps[index]
            argv, notes = self.process_manager.resolve(app, refresh=True)
            condition = app.get("condition", app.get("when"))
            preview.append(
                {
                    "index": index,
                    "key": app.get("key"),
                    "name": app.get("name"),
                    "argv": list(argv) if argv else None,
                    "command": " ".join(argv) if argv else None,
                    "notes": list(notes),
                    "verify": app.get("verify"),
                    "timeout": app.get("timeout"),
                    "readiness": copy.deepcopy(app.get("readiness")),
                    "on_failure": copy.deepcopy(app.get("on_failure")),
                    "condition": copy.deepcopy(condition),
                    "stage": app.get("stage"),
                    "depends_on": list(app.get("depends_on") or []),
                }
            )
        return preview

    def plan(self, indices: list[int] | None = None) -> list[dict]:
        selected = self._selected(indices)
        validate_sequence_specs(self.apps, selected)
        return self._build_plan(selected)

    # ------------------------------------------------------------------
    # Execution entry points
    # ------------------------------------------------------------------

    def run(
        self,
        indices: list[int] | None = None,
        callbacks: SequenceCallbacks | None = None,
        token: CancellationToken | None = None,
        dry_run: bool = False,
    ) -> SequenceResult:
        callbacks = _SafeCallbacks(callbacks or SequenceCallbacks())
        token = token or CancellationToken()
        selected = self._selected(indices)
        if dry_run:
            return self._run_dry(selected, callbacks)
        with self._runtime_lock:
            self._runtimes = {}
        begin_run = getattr(self.process_manager, "begin_run", None)
        if callable(begin_run):
            begin_run()
        result = SequenceResult(success=True)
        try:
            validate_sequence_specs(self.apps, selected)
        except ValueError as exc:
            result.success = False
            result.error = str(exc)
            callbacks.log(f"Invalid sequence: {exc}")
            return result
        if self._uses_scheduling(selected):
            try:
                if any(self.apps[index].get("depends_on") for index in selected):
                    self._run_dag(selected, callbacks, token, result)
                else:
                    self._run_stages(selected, callbacks, token, result)
            except Exception as exc:  # noqa: BLE001 - keep the caller alive
                result.success = False
                result.error = str(exc) if result.error is None else result.error
                callbacks.log(f"Launch sequence failed: {exc}")
            return result
        return self._run_sequential(selected, callbacks, token, result)

    def _run_dry(self, selected: list[int], callbacks: _SafeCallbacks) -> SequenceResult:
        result = SequenceResult(success=True, dry_run=True)
        try:
            validate_sequence_specs(self.apps, selected)
            plan = self._build_plan(selected)
        except ValueError as exc:
            result.success = False
            result.error = str(exc)
            callbacks.log(f"Dry run validation failed: {exc}")
            return result
        result.plan = plan
        for entry in plan:
            index = entry["index"]
            name = entry["name"]
            callbacks.log(f"[dry-run] {name}: {entry['command'] or 'executable not found'}")
            if entry.get("notes") and not entry.get("argv"):
                callbacks.log(f"[dry-run]   searched: {', '.join(entry['notes'])}")
            if entry.get("condition"):
                callbacks.log(f"[dry-run]   condition: {entry['condition']}")
            if entry.get("readiness"):
                callbacks.log(f"[dry-run]   readiness: {entry['readiness']}")
            if entry.get("on_failure"):
                callbacks.log(f"[dry-run]   on_failure: {entry['on_failure']}")
            if entry.get("stage") is not None:
                callbacks.log(f"[dry-run]   stage: {entry['stage']}")
            if entry.get("depends_on"):
                callbacks.log(f"[dry-run]   depends_on: {', '.join(entry['depends_on'])}")
            callbacks.status(index, DRY_RUN)
            result.outcomes.append(
                StepOutcome(index, name, True, DRY_RUN, skipped=True)
            )
        callbacks.progress(len(plan), len(plan))
        return result

    def _uses_scheduling(self, selected: list[int]) -> bool:
        for index in selected:
            app = self.apps[index]
            if app.get("stage") is not None:
                return True
            if app.get("depends_on"):
                return True
        return False

    def _run_sequential(
        self,
        selected: list[int],
        callbacks: _SafeCallbacks,
        token: CancellationToken,
        result: SequenceResult,
    ) -> SequenceResult:
        total = len(selected)
        try:
            for position, index in enumerate(selected, start=1):
                if token.cancelled:
                    result.success = False
                    result.cancelled = True
                    break
                callbacks.progress(position - 1, total)
                outcome, abort = self._execute_step(index, callbacks, token)
                result.outcomes.append(outcome)
                if not outcome.success:
                    result.success = False
                    if abort or token.cancelled:
                        if token.cancelled:
                            result.cancelled = True
                            abort = True
                        break
                if position < total and not self._pause_between_launches(callbacks, token):
                    result.success = False
                    result.cancelled = token.cancelled
                    break
            if not token.cancelled:
                callbacks.progress(total, total)
        except Exception as exc:  # noqa: BLE001 - keep the caller alive
            result.success = False
            result.error = str(exc)
            callbacks.log(f"Launch sequence failed: {exc}")
        return result

    def _run_stages(
        self,
        selected: list[int],
        callbacks: _SafeCallbacks,
        token: CancellationToken,
        result: SequenceResult,
    ) -> SequenceResult:
        groups = self._stage_groups(selected)
        total = len(selected)
        completed_count = 0
        processed: set[int] = set()
        abort = False
        max_workers = max(1, min(8, len(selected)))
        try:
            with ThreadPoolExecutor(
                max_workers=max_workers, thread_name_prefix="copper-step"
            ) as pool:
                for group_number, group in enumerate(groups):
                    if token.cancelled:
                        result.success = False
                        result.cancelled = True
                        break
                    if abort:
                        break
                    for index in group:
                        processed.add(index)
                    futures = {
                        pool.submit(self._execute_step, index, callbacks, token): index
                        for index in group
                    }
                    group_abort = False
                    for future in as_completed(futures):
                        index = futures[future]
                        try:
                            outcome, step_abort = future.result()
                        except Exception as exc:  # noqa: BLE001
                            app = self.apps[index]
                            outcome = StepOutcome(
                                index, app.get("name", ""), False, FAILED, error=str(exc)
                            )
                            callbacks.status(index, FAILED)
                            callbacks.log(f"{app.get('name', '')} failed: {exc}")
                            step_abort = self.stop_on_failure
                        result.outcomes.append(outcome)
                        completed_count += 1
                        callbacks.progress(completed_count, total)
                        if not outcome.success:
                            result.success = False
                            if step_abort or token.cancelled:
                                group_abort = True
                    if group_abort:
                        abort = True
                    if token.cancelled:
                        result.success = False
                        result.cancelled = True
                        break
                    has_more = group_number + 1 < len(groups)
                    if has_more and not abort and not self._pause_between_launches(
                        callbacks, token
                    ):
                        result.success = False
                        result.cancelled = token.cancelled
                        break
            remaining = [index for index in selected if index not in processed]
            if remaining and (abort or token.cancelled):
                self._mark_remaining_skipped(
                    remaining, result, callbacks, reason="sequence stopped"
                )
            if not token.cancelled:
                callbacks.progress(total, total)
        except Exception as exc:  # noqa: BLE001 - keep the caller alive
            result.success = False
            result.error = str(exc)
            callbacks.log(f"Launch sequence failed: {exc}")
        return result

    def _stage_groups(self, selected: list[int]) -> list[list[int]]:
        groups: dict[tuple, list[int]] = {}
        order: list[tuple] = []
        for index in selected:
            stage = self.apps[index].get("stage")
            key = ("stage", stage) if stage is not None else ("auto", index)
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(index)
        return [groups[key] for key in order]

    def _stage_ranks(self, selected: list[int]) -> dict[int, int]:
        has_stage = any(self.apps[index].get("stage") is not None for index in selected)
        if not has_stage:
            return {index: 0 for index in selected}
        ranks: dict[int, int] = {}
        for rank, group in enumerate(self._stage_groups(selected)):
            for index in group:
                ranks[index] = rank
        return ranks

    def _build_dependency_graph(self, selected: list[int]) -> dict[int, set[int]]:
        ranks = self._stage_ranks(selected)
        has_stage = len(set(ranks.values())) > 1 or any(
            self.apps[index].get("stage") is not None for index in selected
        )
        key_map: dict[str, list[int]] = {}
        for index in selected:
            key_map.setdefault(self.apps[index].get("key"), []).append(index)
        deps: dict[int, set[int]] = {index: set() for index in selected}
        for index in selected:
            app = self.apps[index]
            for dep_key in app.get("depends_on") or []:
                for dep_index in key_map.get(dep_key, []):
                    if dep_index == index:
                        raise ValueError(
                            f"Step '{app.get('key')}' must not depend on itself"
                        )
                    deps[index].add(dep_index)
            if has_stage:
                for other in selected:
                    if other != index and ranks[other] < ranks[index]:
                        deps[index].add(other)
        return deps

    def _run_dag(
        self,
        selected: list[int],
        callbacks: _SafeCallbacks,
        token: CancellationToken,
        result: SequenceResult,
    ) -> SequenceResult:
        deps = self._build_dependency_graph(selected)
        total = len(selected)
        pending: list[int] = list(selected)
        completed: dict[int, StepOutcome] = {}
        unsuccessful: set[int] = set()
        completed_count = 0
        abort = False
        max_workers = max(1, min(8, len(selected)))
        try:
            with ThreadPoolExecutor(
                max_workers=max_workers, thread_name_prefix="copper-step"
            ) as pool:
                while pending:
                    if token.cancelled:
                        result.success = False
                        result.cancelled = True
                        break
                    if abort:
                        break
                    ready = [
                        index
                        for index in pending
                        if all(dep in completed for dep in deps[index])
                    ]
                    if not ready:
                        result.success = False
                        result.error = "Circular depends_on dependency in sequence"
                        callbacks.log(result.error)
                        break
                    runnable: list[int] = []
                    for index in ready:
                        pending.remove(index)
                        app = self.apps[index]
                        if any(dep in unsuccessful for dep in deps[index]):
                            outcome = StepOutcome(
                                index,
                                app.get("name", ""),
                                False,
                                SKIPPED,
                                skipped=True,
                                error="dependency failed",
                            )
                            completed[index] = outcome
                            unsuccessful.add(index)
                            result.outcomes.append(outcome)
                            completed_count += 1
                            callbacks.status(index, SKIPPED)
                            callbacks.log(
                                f"Skipped {app.get('name', '')}: a dependency failed."
                            )
                            callbacks.progress(completed_count, total)
                        else:
                            runnable.append(index)
                    if not runnable:
                        continue
                    futures = {
                        pool.submit(self._execute_step, index, callbacks, token): index
                        for index in runnable
                    }
                    wave_abort = False
                    for future in as_completed(futures):
                        index = futures[future]
                        try:
                            outcome, step_abort = future.result()
                        except Exception as exc:  # noqa: BLE001
                            app = self.apps[index]
                            outcome = StepOutcome(
                                index, app.get("name", ""), False, FAILED, error=str(exc)
                            )
                            callbacks.status(index, FAILED)
                            callbacks.log(f"{app.get('name', '')} failed: {exc}")
                            step_abort = self.stop_on_failure
                        completed[index] = outcome
                        result.outcomes.append(outcome)
                        completed_count += 1
                        callbacks.progress(completed_count, total)
                        if not outcome.success:
                            unsuccessful.add(index)
                            result.success = False
                            if step_abort or token.cancelled:
                                wave_abort = True
                    if token.cancelled:
                        result.success = False
                        result.cancelled = True
                        break
                    if wave_abort:
                        abort = True
                    if pending and not abort and not self._pause_between_launches(
                        callbacks, token
                    ):
                        result.success = False
                        result.cancelled = token.cancelled
                        break
            if pending and (abort or token.cancelled):
                self._mark_remaining_skipped(
                    pending, result, callbacks, reason="sequence stopped"
                )
                pending.clear()
            if not token.cancelled:
                callbacks.progress(total, total)
        except Exception as exc:  # noqa: BLE001 - keep the caller alive
            result.success = False
            result.error = str(exc)
            callbacks.log(f"Launch sequence failed: {exc}")
        return result

    def _mark_remaining_skipped(
        self,
        indices: list[int],
        result: SequenceResult,
        callbacks: _SafeCallbacks,
        *,
        reason: str,
    ) -> None:
        for index in indices:
            if not (0 <= index < len(self.apps)):
                continue
            app = self.apps[index]
            outcome = StepOutcome(
                index,
                app.get("name", ""),
                False,
                SKIPPED,
                skipped=True,
                error=reason,
            )
            result.outcomes.append(outcome)
            callbacks.status(index, SKIPPED)
            callbacks.log(f"Skipped {app.get('name', '')}: {reason}.")

    # ------------------------------------------------------------------
    # Step execution
    # ------------------------------------------------------------------

    def _sleep(self, seconds: float, token: CancellationToken) -> bool:
        """Sleep for ``seconds``. Returns True when cancelled."""
        if seconds <= 0:
            return token.cancelled
        deadline = time.monotonic() + seconds
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return token.cancelled
            if token.wait(min(0.2, remaining)):
                return True

    def _execute_step(
        self, index: int, callbacks: _SafeCallbacks, token: CancellationToken
    ) -> tuple[StepOutcome, bool]:
        if not (0 <= index < len(self.apps)):
            return StepOutcome(index, "", False, FAILED, error="index out of range"), False
        app = self.apps[index]
        name = app.get("name", "")
        policy = parse_failure_policy(app.get("on_failure"))
        condition = app.get("condition", app.get("when"))
        if condition is not None:
            try:
                should_run = evaluate_condition(condition, apps=self.apps)
            except ValueError as exc:
                callbacks.log(f"{name}: invalid condition: {exc}")
                callbacks.status(index, FAILED)
                return StepOutcome(index, name, False, FAILED, error=str(exc)), True
            if not should_run:
                callbacks.log(f"{name} skipped: condition not met.")
                callbacks.status(index, SKIPPED)
                return (
                    StepOutcome(index, name, True, SKIPPED, skipped=True),
                    False,
                )
        attempts = policy.max_attempts if policy.action == "retry" else 1
        attempts = max(1, attempts)
        outcome: StepOutcome | None = None
        for attempt in range(1, attempts + 1):
            if token.cancelled:
                callbacks.log(f"{name}: cancelled before attempt {attempt}.")
                return (
                    StepOutcome(
                        index,
                        name,
                        False,
                        FAILED,
                        skipped=True,
                        attempts=max(attempt - 1, 0),
                        error="cancelled",
                    ),
                    True,
                )
            if attempt > 1:
                callbacks.log(
                    f"Retrying {name} (attempt {attempt}/{attempts}) "
                    f"after {policy.backoff_sec}s backoff."
                )
                if self._sleep(policy.backoff_sec, token):
                    return (
                        StepOutcome(
                            index,
                            name,
                            False,
                            FAILED,
                            skipped=True,
                            attempts=attempt - 1,
                            error="cancelled",
                        ),
                        True,
                    )
            outcome = self._run_one(index, callbacks, token)
            outcome.attempts = attempt
            if outcome.success:
                return outcome, False
            if policy.action != "retry" or attempt >= attempts:
                break
        assert outcome is not None
        abort = self._failure_decision(policy, outcome, callbacks)
        return outcome, abort

    def _failure_decision(
        self,
        policy: FailurePolicy,
        outcome: StepOutcome,
        callbacks: _SafeCallbacks,
    ) -> bool:
        """Apply a failure policy. Returns True when the sequence must stop."""
        message = f"{outcome.name} failed ({outcome.status})."
        if policy.action == "notify":
            callbacks.notify(message)
            callbacks.log(f"Notification: {message}")
            return False
        if policy.action == "abort":
            return True
        if policy.action == "continue":
            return False
        if policy.action == "retry":
            action = policy.on_exhausted
            if action is None:
                action = "abort" if self.stop_on_failure else "continue"
            if action == "abort":
                return True
            if action == "notify":
                callbacks.notify(message)
                callbacks.log(f"Notification: {message}")
            return False
        # Legacy default: stop only when the global Halt on fail latch is on.
        return self.stop_on_failure

    def _runtime(self, index: int) -> _StepRuntime:
        with self._runtime_lock:
            runtime = self._runtimes.get(index)
            if runtime is None:
                runtime = _StepRuntime(index, self.apps[index])
                self._runtimes[index] = runtime
            return runtime

    def _run_one(
        self, index: int, callbacks: _SafeCallbacks, token: CancellationToken
    ) -> StepOutcome:
        app = self.apps[index]
        name = app.get("name", "")
        try:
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
            if app.get("key") == "ollama":
                ok, status = self._launch_ollama(app, index, argv, callbacks, token)
                return StepOutcome(index, name, ok, status)
            if not argv or not self.process_manager.command_exists(argv):
                if argv and os.sep in argv[0] and os.path.isfile(argv[0]):
                    callbacks.log(f"{argv[0]} exists but is not executable.")
                callbacks.status(index, FAILED)
                callbacks.log(f"{name} could not be launched.")
                return StepOutcome(index, name, False, FAILED)
            ok, status = self._spawn_and_verify(app, index, argv, callbacks, token)
            return StepOutcome(index, name, ok, status)
        except Exception as exc:  # noqa: BLE001 - keep the sequence alive
            callbacks.log(f"{name} failed: {exc}")
            callbacks.status(index, FAILED)
            return StepOutcome(index, name, False, FAILED, error=str(exc))

    def _pause_between_launches(
        self, callbacks: _SafeCallbacks, token: CancellationToken
    ) -> bool:
        """Wait before the next program. False when the sequence is cancelled."""
        if self.launch_gap_sec <= 0:
            return not token.cancelled
        callbacks.log(f"Waiting {self.launch_gap_sec} seconds before the next program.")
        return not self._sleep(self.launch_gap_sec, token) and not token.cancelled

    def _launch_ollama(
        self,
        app: dict,
        index: int,
        argv: list[str] | None,
        callbacks: _SafeCallbacks,
        token: CancellationToken,
    ) -> tuple[bool, str]:
        import subprocess

        state = probes.service_state(OLLAMA_SERVICE)
        callbacks.log(f"systemd {OLLAMA_SERVICE}.service is {state}.")
        probe = self.process_manager.inspect(app)
        if probe.running or probe.port_open or state in {"active", "activating"}:
            callbacks.log(f"Waiting for HTTP {app['http_path']} on the existing service.")
            if self._wait_ready(app, index, callbacks, token, pid=None):
                return True, VERIFIED
            callbacks.status(index, FAILED)
            callbacks.log("Ollama is present, but /api/tags did not succeed.")
            return False, FAILED
        try:
            result = subprocess.run(
                ["systemctl", "start", OLLAMA_SERVICE],
                check=False,
                capture_output=True,
                text=True,
                timeout=4,
            )
            message = (result.stderr or result.stdout or "").strip()
            if message:
                callbacks.log(message)
            if result.returncode == 0:
                callbacks.log(f"Started {OLLAMA_SERVICE}.service.")
                if self._wait_ready(app, index, callbacks, token, pid=None):
                    return True, VERIFIED
                callbacks.status(index, FAILED)
                callbacks.log("ollama.service started, but /api/tags did not succeed.")
                return False, FAILED
        except (OSError, subprocess.TimeoutExpired) as exc:
            callbacks.log(f"systemctl start {OLLAMA_SERVICE} did not finish: {exc}")
        probe = self.process_manager.inspect(app)
        if probe.running or probe.port_open:
            if self._wait_ready(app, index, callbacks, token, pid=None):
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
        callbacks: _SafeCallbacks,
        token: CancellationToken,
    ) -> tuple[bool, str]:
        name = app["name"]
        runtime = self._runtime(index)
        log_path = self.process_manager.prepare_log(app)
        runtime.log_path = log_path
        runtime.tail = LogTail(log_path)
        runtime.buffer = ""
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
        record_spawn = getattr(self.process_manager, "record_spawn", None)
        if callable(record_spawn):
            record_spawn(app, pid)
        if self._wait_ready(app, index, callbacks, token, pid=pid):
            return True, VERIFIED
        self._drain_log(callbacks, index)
        callbacks.status(index, FAILED)
        callbacks.log(f"{name} was not verified within {self._timeout(app)}s.")
        return False, FAILED

    def _wait_ready(
        self,
        app: dict,
        index: int,
        callbacks: _SafeCallbacks,
        token: CancellationToken,
        *,
        pid: int | None,
    ) -> bool:
        readiness = app.get("readiness")
        if readiness:
            runtime = self._runtime(index)
            try:
                gates = build_readiness_gates(
                    readiness,
                    port=app.get("port"),
                    pid=pid,
                    output=lambda: runtime.buffer,
                )
            except ValueError as exc:
                callbacks.log(f"{app.get('name', '')}: invalid readiness gate: {exc}")
                return False
            for gate in gates:
                callbacks.log(f"Waiting for readiness: {gate.description}")
            def on_poll() -> None:
                self._drain_log(callbacks, index)

            ok = wait_for_gates(
                gates,
                self._timeout(app),
                token=token,
                on_poll=on_poll,
            )
            self._drain_log(callbacks, index)
            if ok:
                callbacks.status(index, VERIFIED)
                callbacks.log(
                    f"{app.get('name', '')} verified. Readiness gates passed."
                )
                return True
            if token.cancelled:
                callbacks.log(f"{app.get('name', '')}: readiness wait cancelled.")
                return False
            callbacks.log(f"{app.get('name', '')}: readiness gates timed out.")
            return False
        return self._wait_until_verified(app, index, callbacks, token)

    @staticmethod
    def _timeout(app: dict) -> float:
        value = app.get("timeout")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            return float(VERIFY_TIMEOUT_SEC)
        return float(value)

    def _wait_until_verified(
        self,
        app: dict,
        index: int,
        callbacks: _SafeCallbacks,
        token: CancellationToken,
    ) -> bool:
        deadline = time.monotonic() + self._timeout(app)
        while time.monotonic() < deadline:
            if token.cancelled:
                return False
            self._drain_log(callbacks, index)
            probe = self.process_manager.inspect(app)
            if self.process_manager.is_verified(app, probe):
                callbacks.status(index, VERIFIED)
                callbacks.log(f"{app['name']} verified. {probe.summary}")
                return True
            if token.wait(0.4):
                return False
        return False

    def _drain_log(self, callbacks: _SafeCallbacks, index: int) -> None:
        with self._runtime_lock:
            runtime = self._runtimes.get(index)
        if runtime is None or runtime.tail is None:
            return
        text = runtime.tail.read_new()
        if not text:
            return
        runtime.buffer += text
        for line in text.splitlines():
            cleaned = line.rstrip()
            if cleaned:
                callbacks.log(cleaned)


def dry_run_plan(
    apps: list[dict],
    indices: list[int] | None = None,
    process_manager: ProcessManager | None = None,
) -> list[dict]:
    """Validate and return the execution plan without spawning anything."""
    engine = SequentialSequenceEngine(
        apps,
        process_manager,
        launch_gap_sec=0,
    )
    return engine.plan(indices)


def run_sequence(
    apps: list[dict],
    indices: list[int] | None = None,
    callbacks: SequenceCallbacks | None = None,
    token: CancellationToken | None = None,
    *,
    dry_run: bool = False,
    stop_on_failure: bool = False,
    launch_gap_sec: float = 0.0,
    process_manager: ProcessManager | None = None,
) -> SequenceResult:
    """Convenience wrapper around :class:`SequentialSequenceEngine`."""
    engine = SequentialSequenceEngine(
        apps,
        process_manager,
        stop_on_failure=stop_on_failure,
        launch_gap_sec=launch_gap_sec,
    )
    return engine.run(indices, callbacks, token, dry_run=dry_run)
