"""Give up waiting for a call that has no time limit of its own, such as a name lookup."""
from __future__ import annotations

from collections.abc import Callable, Hashable
from concurrent.futures import Future
from contextvars import copy_context
import os
import threading
from typing import TypeVar


_Result = TypeVar("_Result")
_RUNNING: dict[Hashable, Future] = {}
_LOCK = threading.Lock()


def _start_empty() -> None:
    global _LOCK
    _LOCK = threading.Lock()
    _RUNNING.clear()


# A forked worker has none of its parent's threads, so it must not wait for a call or a lock of the parent.
os.register_at_fork(after_in_child=_start_empty)


def within(seconds: float, key: Hashable, call: Callable[[], _Result]) -> _Result:
    """The result of `call`, or TimeoutError after `seconds`.

    The call goes on in its own thread after that. Callers with the same key wait for the running call instead of
    starting another one, so an outage leaves at most one waiting thread per key, and the next attempt can use the
    answer that came too late for the first one.
    """
    with _LOCK:
        future = _RUNNING.get(key)
        if future is None:
            future = _RUNNING[key] = Future()
            context = copy_context()

            def run() -> None:
                try:
                    result, error = context.run(call), None
                except BaseException as exc:  # noqa: BLE001 - handed to the waiting callers
                    result, error = None, exc
                with _LOCK:
                    _RUNNING.pop(key, None)
                future.set_exception(error) if error is not None else future.set_result(result)

            try:
                threading.Thread(target=run, name="time-limited-call", daemon=True).start()
            except BaseException:
                _RUNNING.pop(key, None)
                raise
    return future.result(timeout=seconds)
