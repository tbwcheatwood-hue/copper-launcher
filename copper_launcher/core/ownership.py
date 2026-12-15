"""Track processes started by Copper Launcher so stops touch only owned PIDs."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

import psutil

from ..config.paths import state_dir
from ..config.store import atomic_write_json

LOGGER = logging.getLogger(__name__)

OWNERSHIP_FILE = "owned_processes.json"
ENTRY_MAX_AGE_SEC = 7 * 24 * 60 * 60
ENTRY_MAX_COUNT = 200


@dataclass(frozen=True)
class OwnedProcess:
    key: str
    name: str
    pid: int
    create_time: float
    run_id: str
    started_at: float

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: object) -> OwnedProcess | None:
        if not isinstance(raw, dict):
            return None
        try:
            pid = int(raw["pid"])
            create_time = float(raw["create_time"])
            started_at = float(raw.get("started_at", time.time()))
            key = str(raw.get("key") or "")
            name = str(raw.get("name") or key)
            run_id = str(raw.get("run_id") or "")
        except (KeyError, TypeError, ValueError):
            return None
        if pid <= 0 or not run_id:
            return None
        return cls(
            key=key,
            name=name,
            pid=pid,
            create_time=create_time,
            run_id=run_id,
            started_at=started_at,
        )


class ProcessOwnership:
    """Remember launcher-started processes with PID and start time."""

    def __init__(
        self,
        path: Path | None = None,
        *,
        max_age_sec: float = ENTRY_MAX_AGE_SEC,
        max_entries: int = ENTRY_MAX_COUNT,
        proc_factory=None,
    ) -> None:
        self.path = Path(path) if path is not None else state_dir() / OWNERSHIP_FILE
        self._max_age_sec = float(max_age_sec)
        self._max_entries = max(int(max_entries), 1)
        self._proc_factory = proc_factory or psutil.Process
        self._lock = threading.RLock()
        self._entries: list[OwnedProcess] = []
        self.last_run_id: str | None = None
        self._load()

    def begin_run(self) -> str:
        run_id = uuid.uuid4().hex
        with self._lock:
            self.last_run_id = run_id
            self._save()
        return run_id

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            import json

            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            LOGGER.debug("Could not read ownership file %s", self.path, exc_info=True)
            return
        if not isinstance(raw, dict):
            return
        entries: list[OwnedProcess] = []
        raw_entries = raw.get("entries")
        if isinstance(raw_entries, list):
            for item in raw_entries:
                entry = OwnedProcess.from_dict(item)
                if entry is not None:
                    entries.append(entry)
        self._entries = self._trim(entries)
        last_run = raw.get("last_run_id")
        self.last_run_id = str(last_run) if isinstance(last_run, str) and last_run else None

    def _trim(self, entries: list[OwnedProcess], now: float | None = None) -> list[OwnedProcess]:
        now = time.time() if now is None else now
        cutoff = now - self._max_age_sec
        kept = [entry for entry in entries if entry.started_at >= cutoff]
        if len(kept) > self._max_entries:
            kept = kept[-self._max_entries :]
        return kept

    def _save(self) -> None:
        payload = {
            "entries": [entry.to_dict() for entry in self._entries],
            "last_run_id": self.last_run_id,
        }
        try:
            atomic_write_json(self.path, payload)
        except OSError:
            LOGGER.warning("Could not save process ownership to %s", self.path, exc_info=True)

    def _create_time(self, pid: int) -> float | None:
        try:
            proc = self._proc_factory(pid)
            return float(proc.create_time())
        except (psutil.Error, OSError, TypeError, ValueError, AttributeError):
            return None

    def record(
        self,
        run_id: str,
        app: dict,
        pid: int,
        *,
        create_time: float | None = None,
    ) -> OwnedProcess | None:
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            return None
        if not run_id:
            return None
        started = self._create_time(pid) if create_time is None else float(create_time)
        if started is None:
            return None
        key = str(app.get("key") or "")
        entry = OwnedProcess(
            key=key,
            name=str(app.get("name") or key),
            pid=pid,
            create_time=started,
            run_id=run_id,
            started_at=time.time(),
        )
        with self._lock:
            self._entries = [item for item in self._entries if item.pid != pid]
            self._entries.append(entry)
            self._entries = self._trim(self._entries)
            self.last_run_id = run_id
            self._save()
        return entry

    def _is_live(self, entry: OwnedProcess) -> bool:
        try:
            proc = self._proc_factory(entry.pid)
            create_time = float(proc.create_time())
            status_fn = getattr(proc, "status", None)
            status = status_fn() if callable(status_fn) else None
        except (psutil.Error, OSError, TypeError, ValueError, AttributeError):
            return False
        if status == psutil.STATUS_ZOMBIE:
            return False
        return abs(create_time - entry.create_time) <= 1.0

    def live_entries(
        self,
        *,
        key: str | None = None,
        run_id: str | None = None,
    ) -> list[OwnedProcess]:
        with self._lock:
            now = time.time()
            cutoff = now - self._max_age_sec
            live: list[OwnedProcess] = []
            for entry in self._entries:
                if entry.started_at < cutoff:
                    continue
                if not self._is_live(entry):
                    continue
                live.append(entry)
            if live != self._entries:
                self._entries = live
                self._save()
        if key is not None:
            live = [entry for entry in live if entry.key == key]
        if run_id is not None:
            live = [entry for entry in live if entry.run_id == run_id]
        return live

    def last_run_entries(self) -> list[OwnedProcess]:
        with self._lock:
            run_id = self.last_run_id
        if not run_id:
            return []
        return self.live_entries(run_id=run_id)

    def has_undoable(self) -> bool:
        return bool(self.last_run_entries())

    def forget(self, pids: list[int] | set[int]) -> None:
        targets = set(pids)
        if not targets:
            return
        with self._lock:
            before = len(self._entries)
            self._entries = [entry for entry in self._entries if entry.pid not in targets]
            if len(self._entries) != before:
                self._save()

    def forget_entries(self, entries: list[OwnedProcess]) -> None:
        self.forget([entry.pid for entry in entries])
