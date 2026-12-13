"""Segmented (v3) receive state machine.

Each segment is fountain-decoded on its own, checked against its SHA-256
(``verified_segment_view``) and handed to a segment store that keeps progress on
disk.  The store is reached only through :class:`SegmentStorePort`, so this
layer never imports adapters.  Any exception a store call raises becomes an
``error`` status.  A permanent one (:class:`PermanentTransferError` raised by
the store, or a bad manifest) ignores the transfer id for the rest of the
session; anything else (I/O, a file locked for a moment) only drops the
partial from this session's cache, so the next header frame reopens it.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Protocol

from hdmi_transfer.application.events import ReceiveEvent
from hdmi_transfer.core.file_handling.stream_manifest import ManifestError
from hdmi_transfer.core.protocols.fountain import FountainDecoder
from hdmi_transfer.core.protocols.reed_solomon import ReedSolomonDecoder
from hdmi_transfer.core.protocols.segmented import (
    DataFrameHeader,
    SegmentedFrame,
    TransferHeader,
    segment_k,
    verified_segment_view,
)

# Keep the eight most recently used decoders in RAM. The disk store can
# temporarily hold older ones so repair passes need only the missing droplets.
MAX_LIVE_DECODERS = 8
MAX_HELD_SEGMENTS = 2
# An already-received id is asked about again at most this often, so a
# "Receive again" in the history takes effect without restarting the receiver.
ALREADY_RECEIVED_RECHECK_S = 5.0


class PermanentTransferError(Exception):
    """A store failure that retrying cannot fix (no space, header mismatch...).

    Store implementations derive their permanent errors from this class; any
    other exception is treated as transient.
    """


def is_permanent(exc: BaseException) -> bool:
    return isinstance(exc, (PermanentTransferError, ManifestError))


class FinalizedTransferPort(Protocol):
    save_path: str
    name: str
    size: int
    sha256: str
    is_folder: bool
    file_count: int


class PartialTransferPort(Protocol):
    header: TransferHeader

    @property
    def done(self) -> frozenset[int]: ...

    def write_segment(self, index: int, content: bytes | memoryview) -> None: ...

    def is_complete(self) -> bool: ...

    def next_missing(self) -> int | None: ...

    def finalize(self) -> FinalizedTransferPort: ...


class SegmentStorePort(Protocol):
    """What the receiver needs from the on-disk segment store."""

    def open(self, header: TransferHeader) -> PartialTransferPort: ...

    def find(self, transfer_id: int) -> PartialTransferPort | None: ...

    def list_complete(self) -> list[PartialTransferPort]:
        """Partials whose every segment is on disk but that were never finalized."""
        ...


@dataclass
class LiveDecoder:
    decoder: FountainDecoder | ReedSolomonDecoder
    seen_seeds: set[int] = field(default_factory=set)


class DecoderCachePort(Protocol):
    """Optional session-local overflow. A miss always starts a fresh decoder."""

    def put(self, partial: PartialTransferPort, index: int, live: LiveDecoder) -> None: ...

    def take(
        self, header: TransferHeader, index: int, k: int, payload_size: int,
    ) -> LiveDecoder | None: ...

    def forget(self, transfer_id: int) -> None: ...

    def close(self) -> None: ...


@dataclass(frozen=True)
class _HeldSegment:
    content: bytes
    segment_count: int
    segment_size: int


def _hex(transfer_id: int) -> str:
    return f"{transfer_id:016x}"


def repair_code(transfer_id: int, count: int, done: frozenset[int], first: int | None) -> str | None:
    """One-based inclusive holes. A single missing suffix already has a resume number."""
    missing = count - len(done)
    if first is None or missing > 4096 or count - first == missing:
        return None
    ranges = []
    pos = first
    while pos < count:
        if pos in done:
            pos += 1
            continue
        start = pos + 1
        while pos < count and pos not in done:
            pos += 1
        ranges.append(str(start) if start == pos else f"{start}-{pos}")
        if len(ranges) > 32:
            return None
    code = f"R{_hex(transfer_id)[:6]}:" + ",".join(ranges)
    return code if ranges and len(code) <= 160 else None


def _segment_length(header: TransferHeader, index: int) -> int:
    return min(header.segment_size, header.total_size - index * header.segment_size)


class SegmentedReceive:
    """Turns parsed v3 frames into store writes and receive events."""

    def __init__(
        self,
        store: SegmentStorePort,
        *,
        is_completed: Callable[[int], bool] = lambda _id: False,
        progress_due: Callable[[bool], bool],
        clock: Callable[[], float] = time.monotonic,
        write_budget: int = 0,
    ) -> None:
        self._store = store
        self._is_completed = is_completed
        self._progress_due = progress_due
        self._clock = clock
        self._partials: dict[int, PartialTransferPort] = {}
        self._ignored: set[int] = set()
        # Already-received ids -> when is_completed() was last asked about them.
        self._already: dict[int, float] = {}
        # Done sets of partials found on disk before their header arrived.
        self._known_done: dict[int, frozenset[int]] = {}
        self._decoders: OrderedDict[tuple[int, int], LiveDecoder] = OrderedDict()
        factory = getattr(store, "new_decoder_cache", None)
        self._cache: DecoderCachePort | None = factory() if factory else None
        self._held: OrderedDict[tuple[int, int], _HeldSegment] = OrderedDict()
        self._current: tuple[int, int] | None = None
        self._started_at: float | None = None
        self._bytes_written = 0
        self.skipped_frames = 0
        # The reconstruction thread owns this FIFO. Only the head is ever
        # submitted to the executor, so a failed write cannot race its retry.
        if write_budget < 0:
            raise ValueError("write_budget must be nonnegative")
        self._write_budget = write_budget
        self._writer = ThreadPoolExecutor(1, thread_name_prefix="segment-write") if write_budget else None
        self._owner: PartialTransferPort | None = None
        self._pending: OrderedDict[int, bytes | memoryview] = OrderedDict()
        self._job: Future[None] | None = None
        self._queued_bytes = self._peak_bytes = self._wait_ns = 0

    def write_stats(self) -> dict[str, int | float]:
        return {
            "write_budget_bytes": self._write_budget,
            "pending_segments": len(self._pending),
            "peak_write_bytes": self._peak_bytes,
            "write_wait_ms": round(self._wait_ns / 1e6, 2),
        }

    def close(self) -> None:
        """Drain verified writes before releasing unfinished decoders."""
        if self._writer is not None:
            try:
                self.poll_writes(drain=True)
            finally:
                self._writer.shutdown()
                self._writer = None
                self._clear_writes()
        self._decoders.clear()
        self._held.clear()
        if self._cache is not None:
            self._cache.close()

    @property
    def live_segments(self) -> list[tuple[int, int]]:
        """(transfer_id, segment_index) of live decoders, least recently used first."""
        return list(self._decoders)

    @property
    def has_progress(self) -> bool:
        return bool(self._partials or self._decoders or self._held)

    def finalize_complete_partials(self) -> list[ReceiveEvent]:
        """Finish partials that got every segment before the receiver stopped.

        Called when a receiver starts: a stop between the last segment write and
        the end of finalize() must not leave the data in ``.partial`` forever.
        """
        try:
            found = self._store.list_complete()
        except Exception:  # noqa: BLE001 - retried by the next frame or start
            return []
        events: list[ReceiveEvent] = []
        for partial in found:
            if partial.header.transfer_id not in self._ignored:
                events.extend(self._complete(partial))
        return events

    def feed(self, frame: SegmentedFrame) -> list[ReceiveEvent]:
        if self._started_at is None:
            self._started_at = self._clock()
        events = self.poll_writes() if self._job is not None else []
        if events and (events[-1].kind == "complete" or events[-1].data.get("state") == "error"):
            return events
        if frame.header is not None:
            events.extend(self._on_header(frame.header))
        if frame.kind == "data" and frame.data is not None:
            # Opening the header can finalize a partial. Do not mix inline
            # frames from a conflicting header into a live or parked decoder.
            if frame.header is not None:
                active = self._partials.get(frame.data.transfer_id)
                if active is None or active.header != frame.header:
                    return events
            events.extend(self._on_data(frame.data, frame.payload))
        return events

    # -- header ---------------------------------------------------------
    def _on_header(self, header: TransferHeader) -> list[ReceiveEvent]:
        tid = header.transfer_id
        if tid in self._ignored or tid in self._partials:
            return []
        checked_at = self._already.get(tid)
        now = self._clock()
        if checked_at is not None and now - checked_at < ALREADY_RECEIVED_RECHECK_S:
            return []
        if self._is_completed(tid):
            announced = checked_at is not None
            self._forget(tid)
            self._already[tid] = now
            if announced:
                return []
            return [ReceiveEvent(kind="status", data={
                "state": "already_received",
                "transfer_id": _hex(tid),
                "name": header.name,
                "message": f"Already received: {header.name}",
            })]
        self._already.pop(tid, None)
        try:
            partial = self._store.open(header)
        except Exception as exc:  # noqa: BLE001 - any store failure stops this id
            return [self._fail(tid, header.name, exc)]
        self._partials[tid] = partial
        self._known_done.pop(tid, None)

        events = [ReceiveEvent(kind="status", data={
            "state": "receiving",
            **self._summary(partial),
        })]
        if self._owner is not None and self._owner.header == header and self._job is None:
            # A transient failure left verified bytes in RAM. Reopen first,
            # then replay them in order even if the sender has moved on.
            self._owner = partial
            self._start_write()
            events.extend(self.poll_writes(drain=True))
            if tid not in self._partials:
                return events
        for key in [k for k in self._held if k[0] == tid]:
            held = self._held.pop(key)
            if (held.segment_count, held.segment_size) != (
                header.segment_count, header.segment_size,
            ):
                continue
            if key[1] in partial.done:
                continue
            events.extend(self._store_segment(partial, key[1], held.content))
            if tid not in self._partials:  # failed or completed
                return events
        if self._owner is not partial and partial.is_complete():
            events.extend(self._complete(partial))
        return events

    # -- data -----------------------------------------------------------
    def _on_data(self, d: DataFrameHeader, payload: bytes) -> list[ReceiveEvent]:
        tid = d.transfer_id
        if tid in self._ignored or tid in self._already:
            return []
        key = (tid, d.segment_index)
        if self._owner is not None and self._owner.header.transfer_id == tid and d.segment_index in self._pending:
            # This also covers a retry waiting for a fresh header. Do not
            # decode a second copy into the pre-header holding area.
            self.skipped_frames += 1
            return []
        partial = self._partials.get(tid)
        if partial is not None:
            h = partial.header
            if (d.segment_count, d.segment_size) != (h.segment_count, h.segment_size):
                return []
            if d.k != segment_k(_segment_length(h, d.segment_index), len(payload)):
                return []
            if d.segment_index in partial.done:
                self.skipped_frames += 1
                return []
        else:
            found = self._find_before_header(tid)
            if found is not None and found.is_complete():
                # Every segment is on disk (stopped before finalize): finish it now.
                self._partials[tid] = found
                return self._complete(found)
            if key in self._held or d.segment_index in self._known_done[tid]:
                self.skipped_frames += 1
                return []

        def compatible(current: LiveDecoder) -> bool:
            dec = current.decoder
            if isinstance(dec, ReedSolomonDecoder):
                return d.rs and (dec.masks is None) == (d.zones is None)
            return not d.rs

        live = self._decoders.get(key)
        if live is not None and (
            not compatible(live) or
            live.decoder.K != d.k or live.decoder.payload_size != len(payload)
        ):
            del self._decoders[key]
            live = None
        if live is None:
            # Take before evicting so a full overflow cache never discards
            # the very segment the sender is repairing.
            if self._cache is not None and partial is not None:
                live = self._cache.take(partial.header, d.segment_index, d.k, len(payload))
            if len(self._decoders) >= MAX_LIVE_DECODERS:
                (old_tid, old_index), old = self._decoders.popitem(last=False)
                owner = self._partials.get(old_tid)
                if self._cache is not None and owner is not None:
                    self._cache.put(owner, old_index, old)
                del old  # Release the evicted payloads before decoding or writing.
            if live is None or not compatible(live):
                live = LiveDecoder(
                    ReedSolomonDecoder(d.k, len(payload), d.zones is not None)
                    if d.rs else FountainDecoder(d.k, len(payload))
                )
            self._decoders[key] = live
        else:
            self._decoders.move_to_end(key)
        self._current = key

        if isinstance(live.decoder, ReedSolomonDecoder):
            live.decoder.add_droplet(d.seed, payload, d.zones)
        elif d.seed not in live.seen_seeds:
            live.seen_seeds.add(d.seed)
            live.decoder.add_droplet(d.seed, payload)

        if not live.decoder.is_complete():
            if partial is not None and self._progress_due(False):
                return [self._progress(partial)]
            return []

        del self._decoders[key]
        content = verified_segment_view(live.decoder.get_file_data())
        if content is None:
            return []  # SHA-256 mismatch: the next frame starts a fresh decoder
        if partial is None:
            self._hold(key, d.segment_count, d.segment_size, content)
            return []
        if len(content) != _segment_length(partial.header, d.segment_index):
            return []
        return self._store_segment(partial, d.segment_index, content)

    def _find_before_header(self, tid: int) -> PartialTransferPort | None:
        """Look the id up on disk once per session; cache its done set.

        Returns the partial only on the first lookup, so a complete one is
        finished once; later calls return None and use the cached done set.
        """
        if tid in self._known_done:
            return None
        try:
            found = self._store.find(tid)
        except Exception:  # noqa: BLE001 - only an optimisation
            found = None
        self._known_done[tid] = found.done if found is not None else frozenset()
        return found

    def _hold(self, key: tuple[int, int], segment_count: int, segment_size: int,
              content: bytes | memoryview) -> None:
        if key not in self._held and len(self._held) >= MAX_HELD_SEGMENTS:
            self._held.popitem(last=False)
        # A deferred write outlives the decode call. Keep only the exact
        # bytes of the segment, without retaining its padded backing buffer.
        self._held[key] = _HeldSegment(bytes(content), segment_count, segment_size)

    @staticmethod
    def _retained_size(content: bytes | memoryview) -> int:
        # Count padding too. A short tail can retain a full decoded row.
        return len(content.obj) if isinstance(content, memoryview) else len(content)

    def _clear_writes(self) -> None:
        self._owner = None
        self._pending.clear()
        self._queued_bytes = 0
        self._job = None

    def _start_write(self) -> None:
        assert self._owner is not None and self._writer is not None
        index = next(iter(self._pending))
        self._job = self._writer.submit(self._owner.write_segment, index, self._pending[index])

    def poll_writes(self, *, drain: bool = False, wait: bool = False) -> list[ReceiveEvent]:
        """Collect disk results on the decoder thread. Only committed rows count."""
        partial = self._owner
        if partial is None or self._job is None or (not (drain or wait) and not self._job.done()):
            return []
        header = partial.header
        while self._job is not None:
            try:
                self._job.result()
            except Exception as exc:  # noqa: BLE001 - same store contract as synchronous writes
                self._job = None
                if is_permanent(exc):
                    self._clear_writes()
                return [self._fail(header.transfer_id, header.name, exc)]
            _, content = self._pending.popitem(last=False)
            self._queued_bytes -= self._retained_size(content)
            self._bytes_written += len(content)
            del content
            if not self._pending:
                self._clear_writes()
                try:
                    complete = partial.is_complete()
                except Exception as exc:  # noqa: BLE001 - handle store errors on this transfer
                    return [self._fail(header.transfer_id, header.name, exc)]
                if complete:
                    return self._complete(partial)
                break
            self._start_write()
            if not drain:
                break
        return [self._progress(partial)] if self._progress_due(True) else []

    def _store_segment(
        self, partial: PartialTransferPort, index: int, content: bytes | memoryview,
    ) -> list[ReceiveEvent]:
        tid = partial.header.transfer_id
        if self._writer is None:
            return self._write_sync(partial, index, content)
        events = []
        size = self._retained_size(content)
        if self._owner is not None and (self._owner is not partial or size > self._write_budget):
            events = self.poll_writes(drain=True)
            if tid not in self._partials or any(event.kind == "complete" for event in events):
                return events
        # A paused retry owns the budget until its next matching header.
        if size > self._write_budget or (self._owner is not None and self._owner is not partial):
            return events + self._write_sync(partial, index, content)

        while self._queued_bytes + size > self._write_budget or len(self._pending) >= 32:
            start = time.perf_counter_ns()
            assert self._job is not None
            # Wait for one slot, not the entire backlog.
            events.extend(self.poll_writes(wait=True))
            self._wait_ns += time.perf_counter_ns() - start
            if tid not in self._partials:
                if tid not in self._ignored:
                    h = partial.header
                    self._hold((tid, index), h.segment_count, h.segment_size, content)
                return events
        self._owner = partial
        self._pending[index] = content
        self._queued_bytes += size
        self._peak_bytes = max(self._queued_bytes, self._peak_bytes)
        if self._job is None:
            self._start_write()
        # Drain on the final verified segment, even if capture goes silent.
        done = partial.done
        count = partial.header.segment_count
        if len(done) + len(self._pending) >= count and len(done.union(self._pending)) == count:
            events.extend(self.poll_writes(drain=True))
        return events

    def _write_sync(
        self, partial: PartialTransferPort, index: int, content: bytes | memoryview,
    ) -> list[ReceiveEvent]:
        tid = partial.header.transfer_id
        try:
            partial.write_segment(index, content)
            complete = partial.is_complete()
        except Exception as exc:  # noqa: BLE001
            event = self._fail(tid, partial.header.name, exc)
            if not is_permanent(exc):  # keep the decoded bytes for the reopen
                h = partial.header
                self._hold((tid, index), h.segment_count, h.segment_size, content)
            return [event]
        self._bytes_written += len(content)
        if complete:
            return self._complete(partial)
        if self._progress_due(True):
            return [self._progress(partial)]
        return []

    # -- events ---------------------------------------------------------
    def _metrics(self, decoding_bytes: float | None = None) -> dict[str, float]:
        duration = max(0.0, self._clock() - self._started_at) if self._started_at is not None else 0.0
        # Exclude resumed segments. Live samples include verified writes in
        # flight and an estimate for the current segment, even for one-part files.
        size = float(self._bytes_written)
        if decoding_bytes is not None:
            size += sum(len(content) for content in self._pending.values()) + decoding_bytes
        # The first frame also starts the clock. Avoid a spike from dividing
        # its payload by a few microseconds, without suppressing short finals.
        rate = size / duration if duration > 0 and (decoding_bytes is None or duration >= 0.1) else 0
        return {
            "duration_s": round(duration, 2),
            "speed_kbps": round(rate / 1024, 1),
            "speed_mbps": round(rate * 8 / 1_000_000, 2),
        }

    def _summary(
        self, partial: PartialTransferPort, committed: frozenset[int] | None = None,
    ) -> dict[str, object]:
        h = partial.header
        indices = partial.done if committed is None else committed
        done = len(indices)
        return {
            "message": f"Receiving {h.name}: segment {done} / {h.segment_count} done",
            "protocol": "segmented",
            "transfer_id": _hex(h.transfer_id),
            "name": h.name,
            "total_size": h.total_size,
            "segment_count": h.segment_count,
            "segments_done": done,
            "next_missing_segment": next((i for i in range(h.segment_count) if i not in indices), None),
        }

    def _progress(self, partial: PartialTransferPort) -> ReceiveEvent:
        h = partial.header
        done = partial.done
        current_segment: int | None = None
        current_percent = 0.0
        if self._current is not None and self._current[0] == h.transfer_id:
            current_segment = self._current[1]
            live = self._decoders.get(self._current)
            if live is not None:
                current_percent = round(
                    (live.decoder.count() if isinstance(live.decoder, ReedSolomonDecoder)
                     else len(live.decoder.chunks)) / live.decoder.K * 100, 1,
                )
            elif current_segment in done:
                current_percent = 100.0
        decoding_bytes = 0.0
        if current_segment is not None and current_segment not in done:
            decoding_bytes = _segment_length(h, current_segment) * current_percent / 100
        data = self._summary(partial, done)
        data.update({
            **self._metrics(decoding_bytes),
            "repair_code": repair_code(h.transfer_id, h.segment_count, done, data["next_missing_segment"]),
            "decoded_indices": sorted(done),
            "total_chunks": h.segment_count,
            "current_segment": current_segment,
            "current_segment_percent": current_percent,
            "percent": round(len(done) / h.segment_count * 100, 1),
            "skipped_frames": self.skipped_frames,
        })
        return ReceiveEvent(kind="progress", data=data)

    def _complete(self, partial: PartialTransferPort) -> list[ReceiveEvent]:
        tid = partial.header.transfer_id
        try:
            result = partial.finalize()
        except Exception as exc:  # noqa: BLE001
            return [self._fail(tid, partial.header.name, exc)]
        self._ignore(tid)
        # Completion can precede the next progress tick, or occur on restart
        # without any progress event. Publish a full snapshot after finalize.
        header = partial.header
        count = header.segment_count
        return [ReceiveEvent(kind="complete", data={
            "segmented": True,
            "protocol": "segmented",
            "name": header.name,
            "total_size": header.total_size,
            "segment_count": count,
            "segments_done": count,
            "next_missing_segment": None,
            "repair_code": None,
            "decoded_indices": list(range(count)),
            "total_chunks": count,
            "current_segment": None,
            "current_segment_percent": 100.0,
            "percent": 100.0,
            "skipped_frames": self.skipped_frames,
            "filename": result.name,
            "size": result.size,
            "sha256": result.sha256,
            "sha256_ok": True,
            "save_path": result.save_path,
            "is_folder": result.is_folder,
            "file_count": result.file_count,
            "transfer_id": _hex(tid),
            **self._metrics(),
        })]

    def _fail(self, tid: int, name: str, exc: Exception) -> ReceiveEvent:
        permanent = is_permanent(exc)
        if permanent:
            self._ignore(tid)
        else:  # transient: the next header frame reopens the partial
            self._partials.pop(tid, None)
            self._known_done.pop(tid, None)
        message = f"Cannot receive {name}: {exc}"
        if not permanent:
            message += ". Retrying when the next header frame arrives."
        return ReceiveEvent(kind="status", data={
            "state": "error",
            "transfer_id": _hex(tid),
            "message": message,
            "retrying": not permanent,
        })

    def _ignore(self, tid: int) -> None:
        self._ignored.add(tid)
        self._forget(tid)

    def _forget(self, tid: int) -> None:
        """Drop everything this session holds for ``tid``."""
        if self._owner is not None and self._owner.header.transfer_id == tid and self._job is None:
            self._clear_writes()
        if self._cache is not None:
            self._cache.forget(tid)
        self._partials.pop(tid, None)
        self._known_done.pop(tid, None)
        for table in (self._decoders, self._held):
            for key in [k for k in table if k[0] == tid]:
                del table[key]
        if self._current is not None and self._current[0] == tid:
            self._current = None
