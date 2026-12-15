"""Qt worker wrapper around the Qt-free sequence engine."""

from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from ..config.constants import LAUNCH_GAP_SEC
from .runner import CancellationToken
from .sequence import SequenceCallbacks, SequenceResult, SequentialSequenceEngine


class LaunchWorker(QThread):
    log_line = Signal(str)
    status = Signal(int, str)
    progress = Signal(int, int)
    finished_ok = Signal(bool)

    def __init__(
        self,
        indices: list[int],
        apps: list[dict] | None = None,
        *,
        stop_on_failure: bool = False,
        launch_gap_sec: float = LAUNCH_GAP_SEC,
        token: CancellationToken | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.indices = list(indices)
        self.apps = apps if apps is not None else []
        self.stop_on_failure = stop_on_failure
        self.launch_gap_sec = launch_gap_sec
        self.token = token or CancellationToken()
        self.result: SequenceResult | None = None

    def cancel(self) -> None:
        self.token.cancel()

    def run(self) -> None:
        callbacks = SequenceCallbacks(
            log=self.log_line.emit,
            status=self.status.emit,
            progress=self.progress.emit,
        )
        engine = SequentialSequenceEngine(
            self.apps,
            stop_on_failure=self.stop_on_failure,
            launch_gap_sec=self.launch_gap_sec,
        )
        self.result = engine.run(self.indices, callbacks, self.token)
        self.finished_ok.emit(self.result.success)


SequenceWorker = LaunchWorker
