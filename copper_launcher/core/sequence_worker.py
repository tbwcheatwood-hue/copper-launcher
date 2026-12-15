"""Qt worker wrapper around the Qt-free sequence engine."""

from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from ..config.constants import LAUNCH_GAP_SEC
from .process import ProcessManager
from .runner import CancellationToken
from .sequence import SequenceCallbacks, SequenceResult, SequentialSequenceEngine


class LaunchWorker(QThread):
    log_line = Signal(str)
    status = Signal(int, str)
    progress = Signal(int, int)
    finished_ok = Signal(bool)
    notified = Signal(str)

    def __init__(
        self,
        indices: list[int],
        apps: list[dict] | None = None,
        *,
        stop_on_failure: bool = False,
        launch_gap_sec: float = LAUNCH_GAP_SEC,
        token: CancellationToken | None = None,
        dry_run: bool = False,
        process_manager: ProcessManager | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.indices = list(indices)
        self.apps = apps if apps is not None else []
        self.stop_on_failure = stop_on_failure
        self.launch_gap_sec = launch_gap_sec
        self.token = token or CancellationToken()
        self.dry_run = bool(dry_run)
        self.process_manager = process_manager
        self.result: SequenceResult | None = None

    def cancel(self) -> None:
        self.token.cancel()

    def run(self) -> None:
        callbacks = SequenceCallbacks(
            log=self.log_line.emit,
            status=self.status.emit,
            progress=self.progress.emit,
            notify=self.notified.emit,
        )
        engine = SequentialSequenceEngine(
            self.apps,
            self.process_manager,
            stop_on_failure=self.stop_on_failure,
            launch_gap_sec=self.launch_gap_sec,
        )
        self.result = engine.run(
            self.indices,
            callbacks,
            self.token,
            dry_run=self.dry_run,
        )
        self.finished_ok.emit(self.result.success)


SequenceWorker = LaunchWorker
