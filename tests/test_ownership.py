"""Process ownership, undo records, log retention, and notification settings."""

from __future__ import annotations

import os
import time

import psutil

from copper_launcher.core.ownership import ProcessOwnership
from copper_launcher.core.process import ProcessManager, prepare_log, prune_logs, trim_log
from copper_launcher.core.state import LauncherState


class FakeProc:
    def __init__(self, create_time: float, status: str = "running") -> None:
        self._create_time = create_time
        self._status = status

    def create_time(self) -> float:
        return self._create_time

    def status(self) -> str:
        return self._status


def _factory(procs: dict[int, FakeProc]):
    def make(pid: int):
        if pid not in procs:
            raise psutil.NoSuchProcess(pid)
        return procs[pid]

    return make


def test_ownership_records_rejects_reused_pid_and_persists(tmp_path):
    path = tmp_path / "owned.json"
    procs = {101: FakeProc(100.0)}
    ownership = ProcessOwnership(path=path, proc_factory=_factory(procs))
    run_id = ownership.begin_run()
    entry = ownership.record(run_id, {"key": "alpha", "name": "Alpha"}, 101)
    assert entry is not None and entry.pid == 101
    assert ownership.has_undoable()
    assert [item.pid for item in ownership.last_run_entries()] == [101]

    # A different start time means the PID was reused; it is not ours any more.
    procs[101] = FakeProc(200.0)
    assert ownership.last_run_entries() == []
    assert ownership.has_undoable() is False

    procs[102] = FakeProc(300.0)
    ownership.record(run_id, {"key": "alpha", "name": "Alpha"}, 102)
    reloaded = ProcessOwnership(path=path, proc_factory=_factory(procs))
    assert [item.pid for item in reloaded.live_entries(key="alpha")] == [102]
    empty_run = reloaded.begin_run()
    assert empty_run != run_id
    assert reloaded.last_run_entries() == []
    assert reloaded.has_undoable() is False
    reloaded.record(run_id, {"key": "alpha", "name": "Alpha"}, 102)
    assert [item.pid for item in reloaded.live_entries(key="alpha")] == [102]
    reloaded.forget([102])
    assert reloaded.live_entries() == []
    assert not reloaded.has_undoable()


def test_ownership_skips_dead_and_missing_processes(tmp_path):
    procs = {5: FakeProc(50.0, status=psutil.STATUS_ZOMBIE)}
    ownership = ProcessOwnership(
        path=tmp_path / "owned.json",
        proc_factory=_factory(procs),
    )
    run_id = ownership.begin_run()
    assert ownership.record(run_id, {"key": "z"}, 5) is not None
    assert ownership.live_entries() == []
    assert ownership.record(run_id, {"key": "missing"}, 999) is None


def test_process_manager_shares_ownership_with_run(tmp_path):
    ownership = ProcessOwnership(path=tmp_path / "owned.json")
    manager = ProcessManager(log_root=tmp_path, ownership=ownership)
    run_id = manager.begin_run()
    assert run_id
    app = {"key": "self", "name": "Test Process"}
    entry = manager.record_spawn(app, os.getpid())
    assert entry is not None
    assert [item.pid for item in ownership.live_entries(key="self")] == [os.getpid()]
    ownership.forget([os.getpid()])
    assert ownership.last_run_entries() == []


def test_log_retention_prunes_old_files_and_trims_large_logs(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    old = logs / "old.log"
    old.write_text("old data\n", encoding="utf-8")
    old_time = time.time() - 40 * 86400
    os.utime(old, (old_time, old_time))

    removed = prune_logs(logs, now=time.time())
    assert old in removed
    assert not old.exists()

    big = logs / "app.log"
    big.write_text("x" * 2000 + "\nrecent tail marker\n", encoding="utf-8")
    trim_log(big, max_bytes=200)
    text = big.read_text(encoding="utf-8")
    assert len(text.encode("utf-8")) <= 200
    assert "recent tail marker" in text

    path = prepare_log({"key": "app"}, log_root=logs)
    assert path == big
    assert "--- launch " in path.read_text(encoding="utf-8")


def test_notification_setting_persists(tmp_path):
    sequence_path = tmp_path / "config" / "sequence.json"
    state = LauncherState(apps=[], sequence_path=sequence_path)
    assert state.notifications is True
    assert state.set_notifications(False) is None
    reloaded = LauncherState(apps=[], sequence_path=sequence_path)
    assert reloaded.notifications is False
    assert reloaded.set_notifications(True) is None
    assert LauncherState(apps=[], sequence_path=sequence_path).notifications is True
