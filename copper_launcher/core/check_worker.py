"""Background system check worker."""

from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from ..config.constants import PENDING, VERIFIED
from ..config.resolvers import resolved_command
from .probes import detail_line, inspect_app, is_verified, listening_ports, telemetry_snapshot
from .runner import CancellationToken


class SystemCheckWorker(QThread):
    log_line = Signal(str)
    telemetry_ready = Signal(object)
    statuses_ready = Signal(object)

    def __init__(
        self,
        apps: list[dict] | None = None,
        *,
        refresh: bool = False,
        announce: bool = False,
        token: CancellationToken | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.apps = list(apps) if apps is not None else []
        self.refresh = refresh
        self.announce = announce
        self.token = token or CancellationToken()

    def cancel(self) -> None:
        self.token.cancel()

    def run(self) -> None:
        try:
            ports = listening_ports()
            snapshot = telemetry_snapshot(ports, self.apps)
            rows = []
            if self.announce:
                self.log_line.emit(
                    f"Pre-flight {snapshot['cpu']}, {snapshot['ram']}, {snapshot['gpu']}."
                )
            for index, app in enumerate(self.apps):
                if self.token.cancelled:
                    return
                if self.refresh:
                    argv, notes = resolved_command(app, refresh=True)
                    if self.announce:
                        if argv:
                            self.log_line.emit(f"{app['name']} command: {' '.join(argv)}")
                        else:
                            self.log_line.emit(
                                f"{app['name']} executable not found. Searched: {', '.join(notes)}"
                            )
                probe = inspect_app(app, ports)
                status = VERIFIED if is_verified(app, probe) else PENDING
                rows.append((index, status, detail_line(app, probe)))
                if self.announce:
                    self.log_line.emit(f"{app['name']}: {probe.summary}")
            self.telemetry_ready.emit(snapshot)
            self.statuses_ready.emit(rows)
        except Exception as exc:  # keep the UI thread alive
            self.log_line.emit(f"System check failed: {exc}")
            self.telemetry_ready.emit({})
            self.statuses_ready.emit([])
