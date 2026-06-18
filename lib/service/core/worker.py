#!/usr/bin/env python3
"""worker.py — the single device worker for the async control service.

The control plane funnels EVERY operation that touches a non-thread-safe device
resource onto exactly one background thread:

  * the Xlib Display (xinput.py) — python-xlib's Display is not thread-safe and
    must be created AND used on the same thread,
  * the i3ipc Connection (sway.py) — likewise not thread-safe,
  * cv2 template matching (detect.py),
  * the grim/scrot capture subprocess + the PNG file writes (control.py),
  * the macro-record file handle (service.py's _REC).

`DEVICE_POOL` is a `ThreadPoolExecutor(max_workers=1)`, so all of the above run
serially on one owner thread — preserving the old "single owner, no races"
guarantee — while the asyncio HTTP layer stays free to accept and pipeline
concurrent clients. The event-loop thread must NEVER call into Xlib / i3ipc /
cv2 / grim directly; it always goes through `run_device(...)`.

Because the worker is a single thread, the lazy caches that back those resources
(`xinput.get()`'s module Display, `sway`'s module Connection) are safe AS LONG
AS they are only ever reached from inside a `run_device` job. `prime(fn)` exists
so startup can build them on the worker thread up front.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, TypeVar

T = TypeVar("T")

# Exactly one worker thread: serializes all device I/O (Xlib/i3ipc/cv2/grim/
# macro file), so concurrent HTTP requests can never touch the shared, non-
# thread-safe resources at the same time.
DEVICE_POOL: ThreadPoolExecutor = ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="sf-device"
)


async def run_device(fn: Callable[[], T]) -> T:
    """Run a device operation on the single worker thread and await its result.

    `fn` is a zero-arg callable (close over the args at the call site). It is the
    ONLY sanctioned way for the event loop to reach Xlib / i3ipc / cv2 / grim /
    the macro file — anything else races the worker thread.
    """
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(DEVICE_POOL, fn)


def prime(fn: Callable[[], T]) -> "asyncio.Future[T]":
    """Submit `fn` to the worker pool and return an awaitable, for startup work
    that must initialize device caches (the Xlib Display, the i3ipc Connection)
    ON the worker thread so they are only ever created and used there."""
    loop = asyncio.get_running_loop()
    return loop.run_in_executor(DEVICE_POOL, fn)
