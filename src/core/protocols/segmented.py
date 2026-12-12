"""Segmented Fountain (v3) frame codec, segment wrap and stream encoder.

A transfer is split into fixed-size segments.  Each segment is wrapped
(``[len u32][sha256][content]``) and fountain-coded independently so a
receiver can resume at segment granularity.  Every multi-byte field is
big-endian.

Data frame:   ``>HBQIIIIH`` (magic, kind, transfer_id, segment_index,
              segment_count, segment_size, seed, K) + CRC32 + payload.
Header frame: ``>HBQQIIIH`` (magic, kind, transfer_id, total_size,
              manifest_size, segment_size, segment_count, name_len)
              + name (UTF-8) + CRC32.
Inline frame: header fields followed by segment index, seed, K, name,
              CRC32 and droplet. CRC32 covers both metadata and payload.
"""

from __future__ import annotations

import hashlib
import struct
import zlib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np

from hdmi_transfer.core.config import DEFAULT_PROFILE, ResolutionProfile
from hdmi_transfer.core.prng import choose_indices
from hdmi_transfer.core.protocols.base import EncodingProtocol, FrameResult
from hdmi_transfer.core.protocols.zone_crc import correct_single_bit
from hdmi_transfer.domain.protocol_manifest import (
    SEG_INLINE_FIXED, SEG_INLINE_FMT, SEG_KIND_INLINE, SEG_KIND_RS, SEG_KIND_ZONED,
    SEG_RS_MAX_K, SEG_ZONE_COUNT, get_protocol_manifest,
)

_SPEC = get_protocol_manifest().segmented

SEGMENTED_MAGIC: int = _SPEC.magic
KIND_DATA: int = _SPEC.kind_data
KIND_HEADER: int = _SPEC.kind_header
DATA_HEADER_PRE_CRC: int = _SPEC.data_header_pre_crc
DATA_HEADER_SIZE: int = _SPEC.data_header_size
HEADER_FRAME_PRE_CRC: int = _SPEC.header_frame_pre_crc
DEFAULT_SEGMENT_SIZE: int = _SPEC.default_segment_size
MAX_CHUNKS: int = _SPEC.max_chunks
HEADER_INTERVAL_FRAMES: int = _SPEC.header_interval_frames

DATA_HEADER_FMT = ">HBQIIIIH"
HEADER_FRAME_FMT = ">HBQQIIIH"
MAX_NAME_BYTES = 1024
WRAP_PREFIX_SIZE = 36  # u32 length + 32-byte SHA-256


@dataclass(frozen=True)
class TransferHeader:
    transfer_id: int
    total_size: int
    manifest_size: int
    segment_size: int
    segment_count: int
    name: str


@dataclass(frozen=True)
class DataFrameHeader:
    transfer_id: int
    segment_index: int
    segment_count: int
    segment_size: int
    seed: int
    k: int
    rs: bool = False
    zones: int | None = None


@dataclass(frozen=True)
class SegmentedFrame:
    kind: Literal["data", "header"]
    data: DataFrameHeader | None
    header: TransferHeader | None
    payload: bytes


# ---------------------------------------------------------------------------
# Frame bytes
# ---------------------------------------------------------------------------

def _pad(frame: bytes, frame_size: int) -> bytes:
    if len(frame) > frame_size:
        raise ValueError(
            f"frame needs {len(frame)} bytes but frame_size is {frame_size}"
        )
    return frame + b"\x00" * (frame_size - len(frame))


def encode_data_frame_bytes(
    h: DataFrameHeader, payload: bytes, frame_size: int,
) -> bytes:
    pre = struct.pack(
        DATA_HEADER_FMT, SEGMENTED_MAGIC, KIND_DATA, h.transfer_id,
        h.segment_index, h.segment_count, h.segment_size, h.seed, h.k,
    )
    crc = zlib.crc32(pre + payload) & 0xFFFFFFFF
    return _pad(pre + struct.pack(">I", crc) + payload, frame_size)


def encode_header_frame_bytes(h: TransferHeader, frame_size: int) -> bytes:
    name = h.name.encode("utf-8")
    if len(name) > MAX_NAME_BYTES:
        raise ValueError("transfer name exceeds 1024 UTF-8 bytes")
    pre = struct.pack(
        HEADER_FRAME_FMT, SEGMENTED_MAGIC, KIND_HEADER, h.transfer_id,
        h.total_size, h.manifest_size, h.segment_size, h.segment_count,
        len(name),
    )
    crc = zlib.crc32(pre + name) & 0xFFFFFFFF
    return _pad(pre + name + struct.pack(">I", crc), frame_size)


def parse_frame_bytes(raw: bytes | memoryview, payload_size: int, *, magic: int = SEGMENTED_MAGIC) -> SegmentedFrame | None:
    """Parse a v3 frame; ``None`` on wrong magic/kind, bad CRC or lengths.

    Frames whose fields cannot describe a real transfer (``K < 1``, zero
    segment size or count, segment index out of range) are rejected too.
    """
    if len(raw) < 3:
        return None
    tag, kind = struct.unpack(">HB", raw[:3])
    if tag != magic:
        return None

    if kind in (SEG_KIND_INLINE, SEG_KIND_RS, SEG_KIND_ZONED):
        # payload_size is the legacy data capacity. Inline metadata replaces
        # the data prefix and is protected together with the whole droplet.
        if len(raw) != payload_size + DATA_HEADER_SIZE or len(raw) <= SEG_INLINE_FIXED:
            return None
        (_, _, tid, total, manifest_size, seg_size, seg_count, name_len,
         seg_idx, seed, k) = struct.unpack_from(SEG_INLINE_FMT, raw)
        end = SEG_INLINE_FIXED + name_len
        if (name_len > MAX_NAME_BYTES or end >= len(raw) or not 0 < k <= MAX_CHUNKS
                or not seg_size or seg_count != segment_count(total, seg_size)
                or seg_idx >= seg_count or not 0 < manifest_size <= total):
            return None
        length = min(seg_size, total - seg_idx * seg_size)
        rs = kind != SEG_KIND_INLINE
        if rs and (k > SEG_RS_MAX_K or not 1 <= seed <= 255):
            return None
        table = SEG_ZONE_COUNT * 4 if kind == SEG_KIND_ZONED else 0
        width = len(raw) - end - table
        if width < (SEG_ZONE_COUNT if table else 1) or k != segment_k(length, width):
            return None
        crc_at = end - 4
        (stored_crc,) = struct.unpack_from(">I", raw, crc_at)
        payload = memoryview(raw)[end + table:]
        prefix_crc = zlib.crc32(raw[:crc_at])
        zones = None
        if table:
            if zlib.crc32(raw[end:end + table], prefix_crc) != stored_crc:
                return None
            zones = 0
            parts: list[memoryview | bytearray] = []
            for z in range(SEG_ZONE_COUNT):
                part = payload[width * z // SEG_ZONE_COUNT:width * (z + 1) // SEG_ZONE_COUNT]
                expected = struct.unpack_from(">I", raw, end + z * 4)[0]
                actual = zlib.crc32(part)
                if actual != expected:
                    fixed = correct_single_bit(part, actual, expected)
                    if fixed is None:
                        parts.append(part)
                        continue
                    parts.append(fixed)
                else:
                    parts.append(part)
                zones |= 1 << z
            if not zones:
                return None
            # One immutable allocation even if several strips were corrected.
            payload = b"".join(parts)
        elif zlib.crc32(payload, prefix_crc) != stored_crc:
            return None
        try:
            name = bytes(raw[SEG_INLINE_FIXED - 4:crc_at]).decode("utf-8")
        except UnicodeDecodeError:
            return None
        return SegmentedFrame(
            kind="data", data=DataFrameHeader(tid, seg_idx, seg_count, seg_size, seed, k, rs, zones),
            header=TransferHeader(tid, total, manifest_size, seg_size, seg_count, name),
            # The decoder can retain a systematic droplet for several passes.
            # Make it immutable only after it has passed the CRC.
            payload=bytes(payload),
        )

    if kind == KIND_DATA:
        end = DATA_HEADER_SIZE + payload_size
        if len(raw) < end:
            return None
        pre = raw[:DATA_HEADER_PRE_CRC]
        (stored_crc,) = struct.unpack(">I", raw[DATA_HEADER_PRE_CRC:DATA_HEADER_SIZE])
        payload = raw[DATA_HEADER_SIZE:end]
        if zlib.crc32(payload, zlib.crc32(pre)) & 0xFFFFFFFF != stored_crc:
            return None
        _, _, tid, seg_idx, seg_count, seg_size, seed, k = struct.unpack(
            DATA_HEADER_FMT, pre,
        )
        if k < 1 or seg_size == 0 or seg_count == 0 or seg_idx >= seg_count:
            return None
        return SegmentedFrame(
            kind="data",
            data=DataFrameHeader(tid, seg_idx, seg_count, seg_size, seed, k),
            header=None,
            payload=bytes(payload),
        )

    if kind == KIND_HEADER:
        if len(raw) < HEADER_FRAME_PRE_CRC + 4:
            return None
        pre = raw[:HEADER_FRAME_PRE_CRC]
        _, _, tid, total, manifest_size, seg_size, seg_count, name_len = (
            struct.unpack(HEADER_FRAME_FMT, pre)
        )
        if name_len > MAX_NAME_BYTES or seg_count == 0 or seg_size == 0:
            return None
        name_end = HEADER_FRAME_PRE_CRC + name_len
        if len(raw) < name_end + 4:
            return None
        name_bytes = bytes(raw[HEADER_FRAME_PRE_CRC:name_end])
        (stored_crc,) = struct.unpack(">I", raw[name_end:name_end + 4])
        if zlib.crc32(name_bytes, zlib.crc32(pre)) & 0xFFFFFFFF != stored_crc:
            return None
        try:
            name = name_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return None
        return SegmentedFrame(
            kind="header",
            data=None,
            header=TransferHeader(
                tid, total, manifest_size, seg_size, seg_count, name,
            ),
            payload=b"",
        )

    return None


# ---------------------------------------------------------------------------
# Segment wrap and planning
# ---------------------------------------------------------------------------

def wrap_segment(content: bytes) -> bytes:
    return (
        struct.pack(">I", len(content))
        + hashlib.sha256(content).digest()
        + content
    )


def unwrap_segment(wrapped: bytes) -> bytes | None:
    """Return the content, or ``None`` if length or SHA-256 is wrong."""
    content = verified_segment_view(wrapped)
    return bytes(content) if content is not None else None


def verified_segment_view(wrapped: bytes | bytearray) -> memoryview | None:
    """Verify once and expose the content without copying a whole segment.

    The caller owns the backing buffer and must leave it unchanged.
    Padding after the declared length is outside the segment hash.
    """
    if len(wrapped) < WRAP_PREFIX_SIZE:
        return None
    (length,) = struct.unpack(">I", wrapped[:4])
    if len(wrapped) < WRAP_PREFIX_SIZE + length:
        return None
    digest = bytes(wrapped[4:WRAP_PREFIX_SIZE])
    content = memoryview(wrapped)[WRAP_PREFIX_SIZE:WRAP_PREFIX_SIZE + length].toreadonly()
    if hashlib.sha256(content).digest() != digest:
        return None
    return content


def plan_segment_size(payload_size: int) -> int:
    return min(DEFAULT_SEGMENT_SIZE, MAX_CHUNKS * payload_size - WRAP_PREFIX_SIZE)


def segment_count(total_size: int, segment_size: int) -> int:
    return max(1, -(-total_size // segment_size))


def compute_transfer_id(manifest: bytes, segment0_content: bytes) -> int:
    digest = hashlib.sha256(
        manifest + hashlib.sha256(segment0_content).digest()
    ).digest()
    return int.from_bytes(digest[:8], "big")


def segment_k(content_length: int, payload_size: int) -> int:
    return max(1, -(-(content_length + WRAP_PREFIX_SIZE) // payload_size))


def build_droplet(chunks: Sequence[bytes], seed: int) -> bytes:
    """XOR the chunks selected by ``choose_indices(seed, len(chunks))``."""
    indices = sorted(choose_indices(seed, len(chunks)))
    acc = np.frombuffer(chunks[indices[0]], dtype=np.uint8).copy()
    for i in indices[1:]:
        acc ^= np.frombuffer(chunks[i], dtype=np.uint8)
    return acc.tobytes()


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------

class SegmentedProtocol(EncodingProtocol):
    """Renders / parses v3 frames on the pixel grid."""

    def __init__(self, profile: ResolutionProfile | None = None) -> None:
        self._profile = profile or DEFAULT_PROFILE
        self._total_bytes: int = self._profile.bits_per_frame // 8
        self._payload_size: int = self._total_bytes - DATA_HEADER_SIZE

    @property
    def name(self) -> str:
        return "segmented"

    @property
    def bytes_per_frame(self) -> int:
        return self._payload_size

    @property
    def payload_size(self) -> int:
        return self._payload_size

    def encode_frame(
        self,
        data: bytes,
        frame_index: int,
        total_frames: int,
        *,
        frame: bytes,
        **kwargs: object,
    ) -> np.ndarray:
        """Render already-built frame bytes (see ``encode_*_frame_bytes``)."""
        from hdmi_transfer.core.protocols.encoding import bytes_to_pixels

        frame = _pad(frame, self._total_bytes)
        p = self._profile
        grid = bytes_to_pixels(
            frame, p.blocks_per_frame, p.rows, p.cols, p.bits_per_channel,
        )
        img = np.repeat(np.repeat(grid, p.block_size, axis=0), p.block_size, axis=1)
        img = img[: p.height, : p.width, :]
        return img[..., ::-1]

    def decode_frame(self, sampled_grid: np.ndarray) -> FrameResult:
        from hdmi_transfer.core.protocols.encoding import pixels_to_buffer

        invalid = FrameResult(
            data=None, frame_type=None, frame_index=None,
            total_frames=None, is_valid=False,
        )
        try:
            p = self._profile
            mixed = p.block_size == 1 and p.bits_per_channel == 5
            raw = pixels_to_buffer(
                sampled_grid[..., ::-1], p.bits_per_channel,
                rgb545_magic=SEGMENTED_MAGIC if mixed else None,
            )
            size = self._payload_size
            if mixed and len(raw) == p.blocks_per_frame * 14 // 8:
                size = len(raw) - DATA_HEADER_SIZE
            frame = parse_frame_bytes(raw, size)
        except Exception:
            return invalid
        if frame is None:
            return invalid
        if frame.kind == "data":
            assert frame.data is not None
            return FrameResult(
                data=frame.payload, frame_type=KIND_DATA,
                frame_index=frame.data.seed, total_frames=frame.data.k,
                is_valid=True, segmented=frame,
            )
        return FrameResult(
            data=b"", frame_type=KIND_HEADER, frame_index=None,
            total_frames=None, is_valid=True, segmented=frame,
        )


# ---------------------------------------------------------------------------
# Stream encoder (tests, loopback)
# ---------------------------------------------------------------------------

class SegmentedStreamEncoder:
    """Builds v3 frames for an in-memory stream.

    ``manifest_size`` is the length of the manifest prefix of *stream*; it is
    advertised in the header and feeds ``transfer_id``.
    """

    def __init__(
        self,
        stream: bytes,
        name: str,
        payload_size: int,
        segment_size: int | None = None,
        manifest_size: int = 0,
    ) -> None:
        self._stream = stream
        self._payload_size = payload_size
        seg_size = segment_size if segment_size is not None else plan_segment_size(payload_size)
        self._segment_size = seg_size
        count = segment_count(len(stream), seg_size)
        tid = compute_transfer_id(
            stream[:manifest_size], self._content(0),
        )
        self._header = TransferHeader(
            tid, len(stream), manifest_size, seg_size, count, name,
        )
        self._chunk_cache: dict[int, list[bytes]] = {}

    @property
    def header(self) -> TransferHeader:
        return self._header

    @property
    def segment_count(self) -> int:
        return self._header.segment_count

    def _content(self, index: int) -> bytes:
        s = self._segment_size
        return self._stream[index * s:(index + 1) * s]

    def k(self, index: int) -> int:
        return segment_k(len(self._content(index)), self._payload_size)

    def _chunks(self, index: int) -> list[bytes]:
        cached = self._chunk_cache.get(index)
        if cached is not None:
            return cached
        wrapped = wrap_segment(self._content(index))
        p = self._payload_size
        k = self.k(index)
        wrapped = wrapped.ljust(k * p, b"\x00")
        chunks = [wrapped[i * p:(i + 1) * p] for i in range(k)]
        self._chunk_cache = {index: chunks}  # keep one segment in memory
        return chunks

    def iter_segment_frames(
        self, index: int, count: int, frame_size: int, first_seed: int = 1,
    ) -> Iterator[bytes]:
        """Yield *count* frames: header at positions 0, 60, 120, ...; droplets otherwise."""
        chunks = self._chunks(index)
        k = len(chunks)
        h = self._header
        seed = first_seed
        for pos in range(count):
            if pos % HEADER_INTERVAL_FRAMES == 0:
                yield encode_header_frame_bytes(h, frame_size)
                continue
            dh = DataFrameHeader(
                h.transfer_id, index, h.segment_count, h.segment_size, seed, k,
            )
            yield encode_data_frame_bytes(
                dh, build_droplet(chunks, seed), frame_size,
            )
            seed += 1
