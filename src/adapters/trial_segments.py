"""Single-pass sink for a synthetic tuning transfer. Never touches user files."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

from hdmi_transfer.core.protocols.fountain import FountainDecoder
from hdmi_transfer.domain.protocol_manifest import SEG_SEEDS_9, SEG_SEEDS_11, SEG_SEEDS_44
from hdmi_transfer.core.protocols.segmented import (
    DEFAULT_SEGMENT_SIZE, WRAP_PREFIX_SIZE, SegmentedFrame, TransferHeader, segment_k,
)


# The same permutation maps a wire seed back to its one-based position.
def _seed_swap(seeds: tuple[int, ...]) -> dict[int, int]:
    return {v: w for i, seed in enumerate(seeds, 1) for v, w in ((i, seed), (seed, i))}


_SEED_SWAP = {9: _seed_swap(SEG_SEEDS_9), 11: _seed_swap(SEG_SEEDS_11), 44: _seed_swap(SEG_SEEDS_44)}


def trial_seed(k: int, value: int) -> int:
    return _SEED_SWAP.get(k, {}).get(value, value)


@dataclass(frozen=True)
class TrialResult:
    name: str
    size: int
    sha256: str
    save_path: str = ""
    is_folder: bool = False
    file_count: int = 1


class TrialSegments:
    """Segment store and partial for exactly one expected transfer.

    The normal decoder verifies each wrapped segment before write_segment.
    Measure the last seed needed, excluding the redundant tail, duplicates,
    and time waiting for the sender to poll the receiver.
    """

    def __init__(self, transfer_id: int) -> None:
        self.transfer_id = transfer_id
        self.header: TransferHeader
        self._digest = hashlib.sha256()
        self._size = 0
        self._seeds: dict[int, set[int]] = {}
        self._chunks: dict[int, int] = {}
        self.samples: list[dict[str, int]] = []
        self._worst: set[int] = set()
        self._payload_size = 0
        self._rs = False
        self.aligned = False
        self.paired = False
        self._second: bytes | None = None

    def observe(self, frame: SegmentedFrame) -> bool:
        meta = frame.data or frame.header
        if not meta or meta.transfer_id != self.transfer_id or not 1 <= meta.segment_count <= 8:
            return False
        d = frame.data
        if d and d.segment_index not in self.done:
            self._rs = d.rs
            position = d.seed if d.rs else trial_seed(d.k, d.seed)
            if d.segment_index >= d.segment_count or not 1 <= position <= 20000:
                return False
            self._payload_size = len(frame.payload)
            self._chunks[d.segment_index] = d.k
            self._seeds.setdefault(d.segment_index, set()).add(position)
        return True

    def open(self, header: TransferHeader) -> TrialSegments:
        self.header = header
        return self

    def find(self, transfer_id: int) -> None:
        return None

    def list_complete(self) -> list:
        return []

    @property
    def done(self) -> frozenset[int]:
        complete = frozenset(range(len(self.samples)))
        return complete if self._second is None else complete | {1}

    def write_segment(self, index: int, content: bytes | memoryview) -> None:
        if self.paired and index == 1 and not self.samples:
            # At most one verified segment waits for the file prefix.
            self._second = bytes(content)
            return
        if index != len(self.samples):
            raise ValueError("Missing segment during tuning")
        seeds = self._seeds.pop(index)
        if not self._worst or len(seeds) / max(seeds) < len(self._worst) / max(self._worst):
            self._worst = seeds
        self.samples.append({"chunks": self._chunks.pop(index), "last_seed": max(seeds),
                             "unique": len(seeds)})
        # Exclude the stream manifest from the file checksum and useful rate.
        offset = max(0, self.header.manifest_size - index * self.header.segment_size)
        payload = memoryview(content)[offset:]
        self._digest.update(payload)
        self._size += len(payload)
        if self._second is not None:
            second, self._second = self._second, None
            self.write_segment(1, second)

    def is_complete(self) -> bool:
        return len(self.samples) == self.header.segment_count

    def next_missing(self) -> int | None:
        return None if self.is_complete() else len(self.samples)

    def project_full_segment(self) -> dict[str, int] | None:
        """Replay the worst observed loss pattern at the production chunk count.

        Only the seeds and K determine matrix rank. A one-byte payload
        exercises the same peeling and elimination rules without allocating
        a second 32 MiB file. This estimates overhead, never throughput.
        """
        if not self._worst or not self._payload_size:
            return None
        chunks = segment_k(DEFAULT_SEGMENT_SIZE, self._payload_size)
        if self.aligned:
            chunks = max(1, (DEFAULT_SEGMENT_SIZE + WRAP_PREFIX_SIZE) // self._payload_size)
        if chunks > 4096:
            return None
        decoder = None if self._rs else FountainDecoder(chunks, 1)
        received = 0
        period = max(self._worst)
        for seed in range(1, 2 * chunks + 1):
            if (seed - 1) % period + 1 in self._worst:
                received += 1
                if decoder is not None:
                    decoder.add_droplet(trial_seed(chunks, seed), b"\x00")
                if (received >= chunks if decoder is None else decoder.is_complete()):
                    return {"chunks": chunks, "last_seed": seed}
        return None

    def finalize(self) -> TrialResult:
        if not self.is_complete() or self._size != self.header.total_size - self.header.manifest_size:
            raise ValueError("Incomplete trial")
        return TrialResult(self.header.name, self._size, self._digest.hexdigest())
