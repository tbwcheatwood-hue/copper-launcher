"""Core launcher logic (Qt-free unless a module explicitly imports PySide6)."""

from .probes import (
    Probe,
    command_exists,
    detail_line,
    fan_status,
    gpu_status,
    http_ok,
    inspect_app,
    is_verified,
    listening_ports,
    normalize_argv,
    port_connects,
    process_matches,
    service_state,
    telemetry_snapshot,
)
from .process import LogTail, ProcessManager, prepare_log, spawn_detached
from .runner import CancelledError, CancellationToken, TaskRunner
from .sequence import (
    SequenceCallbacks,
    SequenceEngine,
    SequenceResult,
    SequentialSequenceEngine,
    StepOutcome,
)
from .state import LauncherState

__all__ = [
    "CancelledError",
    "CancellationToken",
    "LauncherState",
    "LogTail",
    "Probe",
    "ProcessManager",
    "SequenceCallbacks",
    "SequenceEngine",
    "SequenceResult",
    "SequentialSequenceEngine",
    "StepOutcome",
    "TaskRunner",
    "command_exists",
    "detail_line",
    "fan_status",
    "gpu_status",
    "http_ok",
    "inspect_app",
    "is_verified",
    "listening_ports",
    "normalize_argv",
    "port_connects",
    "prepare_log",
    "process_matches",
    "service_state",
    "spawn_detached",
    "telemetry_snapshot",
]
