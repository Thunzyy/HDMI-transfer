"""Single-owner Fountain reconstruction behind a bounded queue of CRC-checked frames."""

from __future__ import annotations

import os
import queue
import threading
import time
from collections.abc import Callable

from hdmi_transfer.core.protocols.base import FrameResult


def _free_memory() -> int | None:
    """Snapshot available physical memory once per capture, never per frame."""
    try:
        if os.name == "nt":
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                    ("physical", ctypes.c_uint64), ("available", ctypes.c_uint64),
                    ("remaining", ctypes.c_uint64 * 5),
                ]

            status = MemoryStatus()
            status.length = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return status.available
        elif hasattr(os, "sysconf"):
            return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, AttributeError):
        pass
    return None


def _queue_capacity(frame_bytes: int) -> int:
    # Queue slots are allocated on demand. A larger ceiling gives dense
    # captures room to ride out transient disk stalls without buffering video.
    mib = 1 << 20
    try:
        limit = int(os.environ.get("HDMI_TRANSFER_QUEUE_MIB", "0"))
    except ValueError:
        limit = 0
    if not 32 <= limit <= 1024:
        available = _free_memory()
        limit = max(32, min(384, available // (16 * mib))) if available else 128
    return max(1, min(2048, limit * mib // frame_bytes))


def segment_write_budget() -> int:
    """By default allow at most one eighth of available RAM for verified segments."""
    mib = 1 << 20
    try:
        override = int(os.environ.get("HDMI_TRANSFER_WRITE_MIB", "-1"))
    except ValueError:
        override = -1
    if 0 <= override <= 1024:
        return override * mib
    available = _free_memory()
    if not available or available < 1024 * mib:
        return 0
    return min(640 * mib, available // 8)


class FountainPipeline:
    """Let capture continue through elimination, segment hashing and disk flushes.

    Queue payload bytes, never full video images. Apply backpressure at the
    memory limit and keep FIFO order, including headers and out-of-order resumes.
    """

    def __init__(
        self, process: Callable[[FrameResult, int], bool], frame_bytes: int,
        *, idle: Callable[[], bool] | None = None,
    ):
        self._idle = idle
        capacity = _queue_capacity(frame_bytes)
        self._frames: queue.Queue[tuple[FrameResult, int] | None] = queue.Queue(capacity)
        self._process = process
        self._thread = threading.Thread(target=self._consume, name="fountain-reconstruction")
        self._abort = threading.Event()
        self.finished = threading.Event()
        self._error: Exception | None = None
        self.completed = False
        self._last_inline = None
        self._submitted = self._repeated = self._coalesced = 0
        self._queue_peak = self._queue_wait_ns = 0

    @property
    def capacity(self) -> int:
        return self._frames.maxsize

    def stats(self) -> dict[str, int | float]:
        """Producer counters. A repeated row can still be useful to a decoder."""
        return {
            "submitted": self._submitted,
            "repeated_inline": self._repeated,
            "coalesced_inline": self._coalesced,
            "queue_capacity": self.capacity,
            "peak_queue": self._queue_peak,
            "queue_wait_ms": round(self._queue_wait_ns / 1e6, 2),
        }

    def _consume(self) -> None:
        try:
            while True:
                try:
                    item = self._frames.get(timeout=0.05 if self._idle else None)
                except queue.Empty:
                    if self._idle and self._idle():
                        self.completed = True
                        return
                    continue
                if item is None or self._abort.is_set():
                    return
                if self._process(*item):
                    self.completed = True
                    return
        except Exception as exc:
            self._error = exc
        finally:
            self.finished.set()

    def _put(self, item: tuple[FrameResult, int] | None) -> bool:
        while not self.finished.is_set():
            try:
                self._frames.put(item, timeout=0.05)
                return True
            except queue.Full:
                continue
        return False

    def submit(self, result: FrameResult, captured: int) -> None:
        # A 60 Hz capture can repeat a 3 MiB droplet many times while
        # the sender reads ahead. Keep space for new repair equations
        # during disk flushes, without retaining a second payload here.
        frame = result.segmented if result is not None else None
        identity = (frame.header, frame.data, len(frame.payload)) if (
            frame and frame.header and frame.data
        ) else None
        if identity and identity == self._last_inline:
            self._repeated += 1
            if not self._frames.empty():
                self._coalesced += 1
                return
        self._last_inline = identity
        if self.finished.is_set():
            return
        # The consumer can only free slots. Count time spent waiting for
        # space separately from time spent sampling and decoding pixels.
        depth = self._frames.qsize()
        blocked = depth == self.capacity
        if blocked:
            start = time.perf_counter_ns()
        accepted = self._put((result, captured))
        if blocked:
            self._queue_wait_ns += time.perf_counter_ns() - start
        if accepted:
            self._submitted += 1
            self._queue_peak = max(self._queue_peak, min(self.capacity, depth + 1))

    def __enter__(self) -> FountainPipeline:
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        if exc_type is not None:
            self._abort.set()
        self._put(None)
        self._thread.join()
        if self._error is not None and exc_type is None:
            raise self._error
