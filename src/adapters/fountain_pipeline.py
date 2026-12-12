"""Single-owner Fountain reconstruction behind a bounded queue of CRC-checked frames."""

from __future__ import annotations

import queue
import threading
from collections.abc import Callable

from hdmi_transfer.core.protocols.base import FrameResult


class FountainPipeline:
    """Let capture continue through elimination, segment hashing and disk flushes.

    Queue payload bytes, never full video images. Apply backpressure at the
    memory limit and keep FIFO order, including headers and out-of-order resumes.
    """

    def __init__(self, process: Callable[[FrameResult, int], bool], frame_bytes: int):
        capacity = max(1, min(2048, (128 * 1024**2) // frame_bytes))
        self._frames: queue.Queue[tuple[FrameResult, int] | None] = queue.Queue(capacity)
        self._process = process
        self._thread = threading.Thread(target=self._consume, name="fountain-reconstruction")
        self._abort = threading.Event()
        self.finished = threading.Event()
        self._error: Exception | None = None
        self.completed = False
        self._last_inline = None

    def _consume(self) -> None:
        try:
            while True:
                item = self._frames.get()
                if item is None or self._abort.is_set():
                    return
                if self._process(*item):
                    self.completed = True
                    return
        except Exception as exc:
            self._error = exc
        finally:
            self.finished.set()

    def _put(self, item: tuple[FrameResult, int] | None) -> None:
        while not self.finished.is_set():
            try:
                self._frames.put(item, timeout=0.05)
                return
            except queue.Full:
                continue

    def submit(self, result: FrameResult, captured: int) -> None:
        # A 60 Hz capture can repeat a 3 MiB droplet many times while
        # the sender reads ahead. Keep space for new repair equations
        # during disk flushes, without retaining a second payload here.
        frame = result.segmented if result is not None else None
        identity = (frame.header, frame.data, len(frame.payload)) if (
            frame and frame.header and frame.data
        ) else None
        if identity and identity == self._last_inline and not self._frames.empty():
            return
        self._last_inline = identity
        self._put((result, captured))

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
