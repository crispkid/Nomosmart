"""CHG-527 ASYNCDB527-001: run blocking (database) work from async code without holding up the event loop."""
from __future__ import annotations

from typing import Callable, TypeVar

import anyio
from starlette.concurrency import run_in_threadpool

T = TypeVar("T")


async def run_blocking(func: Callable[..., T], *args, **kwargs) -> T:
    """Run `func` in the thread pool and wait for it, even when the request is being cancelled (D527-02).

    The shield matters when a client leaves: the stream is cancelled, and its handler still has to record the
    cancellation. Without it the thread-pool call checks for cancellation first and never runs `func`.
    """
    with anyio.CancelScope(shield=True):
        return await run_in_threadpool(func, *args, **kwargs)
