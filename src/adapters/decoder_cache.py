"""Bounded session-only overflow for unfinished segmented Fountain decoders.

Only raw, fixed-width rows go to temporary files. Seed sets and equation
indices stay in memory, so a file can never specify allocations or indices.
Unlike verified segments, nothing here survives a receiver restart.
"""

from __future__ import annotations

import tempfile
import zlib
from array import array
from collections import OrderedDict
from collections.abc import Callable
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import BinaryIO

import numpy as np
from hdmi_transfer.application.segmented_receive import LiveDecoder, PartialTransferPort
from hdmi_transfer.core.protocols.fountain import FountainDecoder
from hdmi_transfer.core.protocols.reed_solomon import ReedSolomonDecoder
from hdmi_transfer.core.protocols.segmented import TransferHeader

MAX_ENTRIES = 64
MAX_BYTES = 2 * 1024**3
HEADROOM = 64 * 1024**2


@dataclass
class _Entry:
    file: BinaryIO
    header: TransferHeader
    k: int
    width: int
    seeds: array
    solved: array
    equations: list[array]
    crc: int
    rs: bool = False
    masks: dict[int, int] | None = None

    @property
    def size(self) -> int:
        return (len(self.solved) + len(self.equations)) * self.width

    def close(self) -> None:
        with suppress(OSError):
            self.file.close()


def _remaining(partial: PartialTransferPort) -> int:
    h, done = partial.header, partial.done
    if h.segment_count - 1 in done:
        return (h.segment_count - len(done)) * h.segment_size
    return h.total_size - len(done) * h.segment_size


class DecoderCache:
    def __init__(self, root: Path, free_space: Callable[[Path], int]) -> None:
        self._root = root
        self._free_space = free_space
        self._entries: OrderedDict[tuple[int, int], _Entry] = OrderedDict()
        self.saved = 0
        self.restored = 0

    def put(self, partial: PartialTransferPort, index: int, live: LiveDecoder) -> None:
        """Spill a decoder if both disk and metadata budgets permit it."""
        d = live.decoder
        key = partial.header.transfer_id, index
        previous = self._entries.pop(key, None)
        if previous is not None:
            previous.close()
        # Bound metadata even if a long-running loop delivers redundant rows.
        if len(live.seen_seeds) > 65536:
            return
        residual = [] if isinstance(d, ReedSolomonDecoder) else [
            (indices, data) for indices, data in d.droplets if indices
        ]
        if len(residual) > 4096 or sum(len(s) for s, _ in residual) > 65536:
            return
        size = (len(d.chunks) + len(residual)) * d.payload_size
        if not 0 < size <= MAX_BYTES:
            return
        try:
            if self._free_space(self._root) < size + _remaining(partial) + HEADROOM:
                return
            used = sum(entry.size for entry in self._entries.values())
            while len(self._entries) >= MAX_ENTRIES or used + size > MAX_BYTES:
                _, oldest = self._entries.popitem(last=False)
                used -= oldest.size
                oldest.close()
            with ExitStack() as cleanup:
                stream = cleanup.enter_context(
                    tempfile.TemporaryFile(dir=self._root, prefix="decoder-"),
                )
                crc = 0
                for row in chain(d.chunks.values(), (data for _, data in residual)):
                    if stream.write(row) != d.payload_size:
                        return
                    crc = zlib.crc32(row, crc)
                stream.flush()
                self._entries[key] = _Entry(
                    stream, partial.header, d.K, d.payload_size,
                    array("I", live.seen_seeds), array("H", d.chunks),
                    [array("H", indices) for indices, _ in residual], crc,
                    isinstance(d, ReedSolomonDecoder),
                    d.masks if isinstance(d, ReedSolomonDecoder) else None,
                )
                cleanup.pop_all()  # The entry now owns the handle.
                self.saved += 1
        except (OSError, ValueError, OverflowError):
            return  # A missed spill simply needs more frames next pass.

    def take(
        self, header: TransferHeader, index: int, k: int, payload_size: int,
    ) -> LiveDecoder | None:
        entry = self._entries.pop((header.transfer_id, index), None)
        if entry is None:
            return None
        try:
            if (header, k, payload_size) != (entry.header, entry.k, entry.width):
                return None
            entry.file.seek(0)
            crc = 0

            def read_row() -> np.ndarray:
                nonlocal crc
                row = np.empty(payload_size, dtype=np.uint8)
                if entry.file.readinto(row) != payload_size:
                    raise OSError("Truncated decoder cache")
                crc = zlib.crc32(row, crc)
                return row

            decoder: FountainDecoder | ReedSolomonDecoder
            chunks = {i: read_row() for i in entry.solved}
            if entry.rs:
                decoder = ReedSolomonDecoder(k, payload_size, entry.masks is not None)
                decoder.chunks = chunks
                decoder.masks = entry.masks
            else:
                decoder = FountainDecoder(k, payload_size)
                decoder.chunks = chunks
                for indices in entry.equations:
                    decoder.add_residual(set(indices), read_row())
            if crc != entry.crc or entry.file.read(1):
                return None
            self.restored += 1
            return LiveDecoder(decoder, set(entry.seeds))
        except (OSError, ValueError):
            return None
        finally:
            entry.close()

    def forget(self, transfer_id: int) -> None:
        for key in [key for key in self._entries if key[0] == transfer_id]:
            self._entries.pop(key).close()

    def close(self) -> None:
        for entry in self._entries.values():
            entry.close()
        self._entries.clear()
