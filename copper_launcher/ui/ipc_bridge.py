"""Qt bridge between the Qt-free IPC server and the running GUI.

IPC requests arrive on the server thread. Every handler that touches widgets
or launcher state is marshalled onto the GUI thread with a queued Qt signal and
waits for the result, so the UI is never mutated from another thread.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import QApplication

from ..core import ipc
from ..linux_desktop import raise_window

LOGGER = logging.getLogger(__name__)

STATUS_KEYS = {
    "Verified Running": "running",
    "Launching...": "starting",
    "Checking...": "starting",
    "Failed": "errored",
    "Pending": "stopped",
    "Skipped": "stopped",
}


class _GuiInvoker(QObject):
    """Run a callable on the GUI thread and return its result."""

    invoke_requested = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.invoke_requested.connect(self._execute, Qt.ConnectionType.QueuedConnection)

    def _execute(self, callback: Callable[[], None]) -> None:
        callback()

    def call(self, fn: Callable[[], Any], timeout: float = 6.0) -> Any:
        app = QApplication.instance()
        if app is None or QThread.currentThread() == self.thread():
            return fn()
        done = threading.Event()
        box: dict[str, Any] = {}

        def wrapper() -> None:
            try:
                box["value"] = fn()
            except BaseException as exc:  # noqa: BLE001 - re-raised on caller thread
                box["error"] = exc
            finally:
                done.set()

        self.invoke_requested.emit(wrapper)
        if not done.wait(timeout):
            raise TimeoutError("The launcher window did not answer IPC in time")
        if "error" in box:
            raise box["error"]
        return box.get("value")


def _profile_name(state: Any) -> str | None:
    if state is None:
        return None
    value = getattr(state, "active_profile", None)
    if callable(value):
        try:
            value = value()
        except Exception:
            LOGGER.debug("active_profile() failed", exc_info=True)
            value = None
    if value:
        return str(value)
    getter = getattr(state, "get_active_profile", None)
    if callable(getter):
        try:
            return str(getter())
        except Exception:
            LOGGER.debug("get_active_profile() failed", exc_info=True)
            return None
    return None


def _profile_names(state: Any) -> list[str]:
    if state is None:
        return []
    getter = getattr(state, "list_profiles", None)
    if callable(getter):
        try:
            names = getter()
            if names:
                return [str(name) for name in names]
        except Exception:
            LOGGER.debug("list_profiles() failed", exc_info=True)
    store = getattr(state, "profile_store", None)
    if callable(store):
        store = store()
    getter = getattr(store, "list_profiles", None)
    if callable(getter):
        try:
            return [str(name) for name in getter()]
        except Exception:
            LOGGER.debug("profile store list failed", exc_info=True)
    return []


def _pinned_items(state: Any, window: Any = None) -> list[str]:
    for source in (state, window):
        if source is None:
            continue
        for attr in ("pinned", "pinned_sequences", "pinned_items"):
            value = getattr(source, attr, None)
            if value:
                return [str(item) for item in value]
    return []


def _looks_like_name(value: str, name: str) -> bool:
    """Heuristic: a returned string that equals the name is not an error."""
    return value == name or value == ""


class LauncherIPCController:
    """Implement IPC commands against the running window and state."""

    def __init__(self, window: Any, state: Any = None) -> None:
        self.window = window
        self.state = state if state is not None else getattr(window, "state", None)
        self._invoker = _GuiInvoker()
        self.server: ipc.IPCServer | None = None

    # -- helpers ---------------------------------------------------------
    def _apps(self) -> list[dict]:
        apps = getattr(self.state, "apps", None)
        if apps is None:
            apps = getattr(self.window, "apps", None)
        return list(apps or [])

    def _resolve_indices(self, targets: list[Any]) -> list[int]:
        apps = self._apps()
        resolved: list[int] = []
        unknown: list[str] = []
        for target in targets:
            matched: int | None = None
            text = str(target)
            if isinstance(target, int) or text.lstrip("-").isdigit():
                try:
                    candidate = int(target)
                except (TypeError, ValueError):
                    candidate = -1
                if 0 <= candidate < len(apps):
                    matched = candidate
            if matched is None:
                lowered = text.casefold()
                for index, app in enumerate(apps):
                    names = {
                        str(app.get("key", "")).casefold(),
                        str(app.get("name", "")).casefold(),
                        str(app.get("short", "")).casefold(),
                    }
                    if lowered in names:
                        matched = index
                        break
            if matched is None:
                unknown.append(text)
            elif matched not in resolved:
                resolved.append(matched)
        if unknown:
            raise ValueError(f"Unknown sequence target: {', '.join(unknown)}")
        return resolved

    def _switch_profile(self, name: str) -> None:
        state = self.state
        window = self.window
        if state is None and window is None:
            raise RuntimeError("Profiles are not available.")
        names = _profile_names(state)
        if names and name not in names:
            raise ValueError(
                f"Unknown profile '{name}'. Available profiles: {', '.join(names)}"
            )
        changed = False
        if state is not None and hasattr(state, "switch_profile"):
            result = state.switch_profile(name)
            if result is False:
                raise ValueError(f"Profile '{name}' could not be switched")
            if isinstance(result, str) and result and not _looks_like_name(result, name):
                available = _profile_names(state)
                if result not in available and result not in {name, "ok"}:
                    raise ValueError(result)
            changed = True
        elif window is not None and hasattr(window, "switch_profile"):
            result = window.switch_profile(name)
            if result is False:
                raise ValueError(f"Profile '{name}' could not be switched")
            changed = True
        if not changed:
            raise RuntimeError("Profiles are not available in this launcher.")
        if window is not None:
            for method_name in ("apply_profile", "on_profile_changed"):
                method = getattr(window, method_name, None)
                if callable(method):
                    try:
                        method(name)
                    except Exception:
                        LOGGER.debug("Profile refresh hook failed", exc_info=True)
                    break
            rebuild = getattr(window, "rebuild_pipeline", None)
            if callable(rebuild):
                try:
                    rebuild()
                except Exception:
                    LOGGER.debug("Could not rebuild window after profile switch", exc_info=True)

    def _stop_all(self) -> None:
        window = self.window
        handled = False
        for method_name in ("stop_sequence", "stop_all", "stop_all_steps"):
            method = getattr(window, method_name, None)
            if callable(method):
                method()
                handled = True
                break
        if not handled:
            worker = getattr(window, "_launch", None)
            if worker is not None and hasattr(worker, "isRunning") and worker.isRunning():
                worker.cancel()
                handled = True
        if not handled and self.state is not None:
            for attr in ("tracked_processes", "managed_processes"):
                tracked = getattr(self.state, attr, None)
                if isinstance(tracked, dict):
                    for handle in list(tracked.values()):
                        stop = getattr(handle, "stop", None) or getattr(
                            handle, "terminate", None
                        )
                        if callable(stop):
                            stop()
                    handled = True
                    break
        if not handled:
            raise RuntimeError("No running sequence to stop.")

    def _stop_one(self, target: str) -> None:
        window = self.window
        for method_name in ("stop_step", "stop_sequence_step", "stop_managed"):
            method = getattr(window, method_name, None)
            if callable(method):
                method(target)
                return
        for source in (self.state, window):
            if source is None:
                continue
            for attr in ("tracked_processes", "managed_processes", "_managed"):
                tracked = getattr(source, attr, None)
                if isinstance(tracked, dict) and target in tracked:
                    handle = tracked[target]
                    stop = getattr(handle, "stop", None) or getattr(handle, "terminate", None)
                    if callable(stop):
                        stop()
                        return
        raise RuntimeError(
            f"Step '{target}' cannot be stopped: this window has no step stop handler."
        )

    # -- IPC command handlers -------------------------------------------
    def cmd_status(self, params: dict) -> dict:
        del params

        def snapshot() -> dict:
            apps = self._apps()
            cards = getattr(self.window, "cards", []) or []
            step_status = getattr(self.window, "step_statuses", None) or getattr(
                self.window, "step_states", None
            )
            worker = getattr(self.window, "_launch", None)
            busy = bool(getattr(self.window, "_busy", False))
            if worker is not None and hasattr(worker, "isRunning"):
                try:
                    busy = busy or bool(worker.isRunning())
                except RuntimeError:
                    LOGGER.debug("Launch worker already deleted", exc_info=True)
            sequence: list[dict] = []
            for index, app in enumerate(apps):
                status_text = ""
                if index < len(cards):
                    status_text = str(getattr(cards[index], "status_text", "") or "")
                if isinstance(step_status, dict):
                    override = step_status.get(app.get("key"))
                    if override:
                        status_text = str(override)
                if not status_text:
                    status_text = "Pending"
                state_name = STATUS_KEYS.get(status_text)
                if state_name is None:
                    lowered = status_text.casefold()
                    if "verified" in lowered or lowered == "running":
                        state_name = "running"
                    elif "launch" in lowered or "check" in lowered or "start" in lowered:
                        state_name = "starting"
                    elif "fail" in lowered or "error" in lowered:
                        state_name = "errored"
                    else:
                        state_name = "stopped"
                detail = ""
                if index < len(cards):
                    detail = str(getattr(cards[index], "detail_text", "") or "")
                sequence.append(
                    {
                        "index": index,
                        "key": app.get("key", ""),
                        "name": app.get("name", ""),
                        "status": status_text,
                        "state": state_name,
                        "detail": detail,
                        "running": state_name in {"running", "starting"},
                    }
                )
            return {
                "pid": os.getpid(),
                "running": busy,
                "state": "busy" if busy else "idle",
                "active_profile": _profile_name(self.state),
                "profiles": _profile_names(self.state),
                "sequence": sequence,
                "pinned": _pinned_items(self.state, self.window),
            }

        return self._invoker.call(snapshot)

    def cmd_run(self, params: dict) -> dict:
        profile = params.get("profile")
        dry_run = bool(params.get("dry_run"))
        targets = params.get("sequence") or params.get("targets") or params.get("steps")
        if isinstance(targets, (str, int)):
            targets = [targets]
        targets = list(targets or [])

        def action() -> dict:
            window = self.window
            if getattr(window, "_closing", False):
                raise RuntimeError("The launcher is closing.")
            worker = getattr(window, "_launch", None)
            if getattr(window, "_busy", False) or (
                worker is not None and hasattr(worker, "isRunning") and worker.isRunning()
            ):
                raise RuntimeError("A launch is already in progress.")
            if profile:
                self._switch_profile(str(profile))
            run_targets = list(targets)
            if run_targets:
                names = _profile_names(self.state)
                if not profile and len(run_targets) == 1:
                    candidate = str(run_targets[0])
                    if candidate in names:
                        self._switch_profile(candidate)
                        run_targets = []
            apps = self._apps()
            indices: list[int] = []
            if run_targets:
                indices = self._resolve_indices(run_targets)
                if not indices:
                    raise ValueError("No matching sequence steps to run.")
            if dry_run:
                runner = getattr(window, "run_dry_run", None)
                if not callable(runner):
                    raise RuntimeError("Dry-run mode is not available in this window.")
                runner(indices if run_targets else None)
                selected = indices if run_targets else list(range(len(apps)))
                return {
                    "dry_run": True,
                    "steps": [
                        apps[i].get("key", str(i)) for i in selected if 0 <= i < len(apps)
                    ],
                    "profile": _profile_name(self.state),
                }
            if run_targets:
                if len(indices) == len(apps):
                    starter = getattr(window, "start_sequence", None)
                    if callable(starter):
                        starter()
                    else:
                        self._start_indices(indices)
                elif len(indices) == 1:
                    launcher = getattr(window, "launch_one", None)
                    if callable(launcher):
                        launcher(indices[0])
                    else:
                        self._start_indices(indices)
                else:
                    launch_indices = getattr(window, "launch_indices", None)
                    if callable(launch_indices):
                        launch_indices(indices)
                    else:
                        self._start_indices(indices)
            else:
                starter = getattr(window, "start_sequence", None)
                if not callable(starter):
                    if not apps:
                        raise RuntimeError("The launch sequence is empty.")
                    self._start_indices(list(range(len(apps))))
                else:
                    starter()
            started = (
                [apps[i].get("key", str(i)) for i in indices if 0 <= i < len(apps)]
                if run_targets
                else [app.get("key", "") for app in apps]
            )
            return {"started": started, "profile": _profile_name(self.state)}

        return self._invoker.call(action)

    def _start_indices(self, indices: list[int]) -> None:
        start = getattr(self.window, "_start_launch", None)
        if not callable(start):
            raise RuntimeError(  # noqa: TRY004 - runtime capability error, not a type error
                "The launcher window cannot start a sequence."
            )
        apps = self._apps()
        label = "Launch sequence"
        if len(indices) == 1 and 0 <= indices[0] < len(apps):
            label = str(apps[indices[0]].get("name", label))
        start(list(indices), label)

    def cmd_stop(self, params: dict) -> dict:
        target = params.get("id")
        if target is None:
            target = params.get("target")
        if target is None:
            target = params.get("step")
        target_text = "all" if target in (None, "", "all", "*") else str(target)

        def action() -> dict:
            if target_text == "all":
                self._stop_all()
                return {"stopped": "all"}
            self._stop_one(target_text)
            return {"stopped": target_text}

        return self._invoker.call(action)

    def cmd_profile(self, params: dict) -> dict:
        name = params.get("name") or params.get("profile")

        def action() -> dict:
            if not name:
                return {
                    "active_profile": _profile_name(self.state),
                    "profiles": _profile_names(self.state),
                }
            self._switch_profile(str(name))
            return {
                "profile": str(name),
                "active_profile": _profile_name(self.state) or str(name),
                "profiles": _profile_names(self.state),
            }

        return self._invoker.call(action)

    def cmd_show(self, params: dict) -> dict:
        del params

        def action() -> dict:
            shown = raise_window(self.window)
            return {"shown": bool(shown)}

        return self._invoker.call(action)

    def cmd_quit(self, params: dict) -> dict:
        del params

        def action() -> dict:
            self._quit()

        try:
            self._invoker.call(action)
        except Exception:  # noqa: BLE001 - fallback when the GUI loop is unavailable
            self._quit()
        return {"quitting": True}

    def _quit(self) -> None:
        window = self.window
        if window is not None:
            close = getattr(window, "request_quit", None) or getattr(window, "close", None)
            if callable(close):
                try:
                    close()
                except RuntimeError:
                    LOGGER.debug("Window already deleted during quit", exc_info=True)
        app = QApplication.instance()
        if app is not None and QTimer is not None:
            QTimer.singleShot(80, app.quit)
            if self.server is not None:
                QTimer.singleShot(150, self.server.stop)
        elif self.server is not None:
            self.server.stop()


def attach_ipc(
    window: Any,
    state: Any = None,
    path: Path | str | None = None,
) -> ipc.IPCServer | None:
    """Create the IPC controller/server for a window and start listening.

    Returns the running ``IPCServer`` or ``None`` if the socket is already in
    use (for example a second instance).
    """
    controller = LauncherIPCController(window, state)
    server = ipc.IPCServer(path, controller=controller)
    controller.server = server
    try:
        server.start()
    except ipc.IPCAddressInUseError as exc:
        LOGGER.warning("%s", exc)
        return None
    except ipc.IPCError as exc:
        LOGGER.warning("IPC server could not start: %s", exc)
        return None
    try:
        window.ipc_server = server
        window.ipc_controller = controller
    except (AttributeError, RuntimeError):
        LOGGER.debug("Window does not accept IPC attributes", exc_info=True)
    app = QApplication.instance()
    if app is not None and hasattr(app, "aboutToQuit"):
        try:
            app.aboutToQuit.connect(server.stop)
        except (RuntimeError, TypeError):
            LOGGER.debug("Could not connect aboutToQuit", exc_info=True)
    return server
