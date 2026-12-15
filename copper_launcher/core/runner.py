"""Small thread runner and cancellation tokens shared by background workers."""

from __future__ import annotations

import threading
from typing import Callable


class CancelledError(RuntimeError):
    """Raised when work is abandoned through its cancellation token."""


class CancellationToken:
    """Thread-safe cooperative cancellation flag."""

    def __init__(self, cancelled: bool = False):
        self._event = threading.Event()
        if cancelled:
            self._event.set()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def reset(self) -> None:
        self._event.clear()

    def wait(self, timeout: float | None = None) -> bool:
        """Wait until cancelled or timeout expires. Returns True when cancelled."""
        return self._event.wait(timeout)

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise CancelledError("Operation was cancelled")


class TaskRunner:
    """Run callables on daemon threads with optional cancellation tokens.

    Result callbacks run on the worker thread. GUI callers can connect Qt
    signals from their own worker object, or queue callbacks to the GUI thread.
    """

    def __init__(self) -> None:
        self._threads: list[threading.Thread] = []
        self._lock = threading.Lock()

    def submit(
        self,
        fn: Callable,
        *args,
        token: CancellationToken | None = None,
        on_done: Callable | None = None,
        on_error: Callable | None = None,
        name: str | None = None,
        **kwargs,
    ) -> CancellationToken:
        token = token or CancellationToken()

        def target() -> None:
            if token.cancelled:
                return
            try:
                result = fn(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001 - delivered to caller callback
                if on_error is not None:
                    on_error(exc)
                return
            if token.cancelled:
                return
            if on_done is not None:
                on_done(result)

        thread = threading.Thread(target=target, name=name, daemon=True)
        with self._lock:
            self._threads = [t for t in self._threads if t.is_alive()]
            self._threads.append(thread)
        thread.start()
        return token

    def join_all(self, timeout: float | None = None) -> None:
        with self._lock:
            threads = list(self._threads)
        for thread in threads:
            thread.join(timeout)
