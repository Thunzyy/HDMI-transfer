"""Fountain-code (LT-code) encoding protocol implementation.

Implements FountainProtocol (3-bit-per-block RGB binary encoding with LT-code
redundancy) and FountainDecoder (hybrid BP + GE decoder) behind the
``EncodingProtocol`` ABC defined in ``base.py``.

Each block encodes 3 bits (one per R/G/B channel, each either 0 or 255),
matching the same 3bpp pattern used by SequentialProtocol.  This gives
12,150 bytes per frame (12,134 payload in v2) -- a 3x capacity increase over the
original 1bpp (4,050 bytes / 4,038 payload) encoding.

Migrated from the monolithic ``receiver_fountain.py`` -- all logic is
functionally identical, but now uses the shared ``hdmi_transfer.core.prng.PRNG``
class and the canonical ``hdmi_transfer.core.config`` constants.
"""

from __future__ import annotations

import struct
import time
import zlib

import numpy as np

from hdmi_transfer.core import config
from hdmi_transfer.core.config import DEFAULT_PROFILE, ResolutionProfile
from hdmi_transfer.core.prng import PRNG
from hdmi_transfer.core.protocols.fountain_tuning import DEFAULT_FOUNTAIN_TUNING
from hdmi_transfer.core.protocols.base import EncodingProtocol, FrameResult
from hdmi_transfer.core.protocols.degree import robust_soliton_cdf, sample_degree
from hdmi_transfer.core.protocols.xor_ops import xor_into

# ---------------------------------------------------------------------------
# Fountain-specific constants (protocol-level, not in config.py)
# ---------------------------------------------------------------------------

# Legacy v1: magic(2) + seed(4) + K(2)
FOUNT_HEADER_V1_FMT: str = ">HIH"
FOUNT_HEADER_V1_PRE_CRC: int = struct.calcsize(FOUNT_HEADER_V1_FMT)  # 8
FOUNT_HEADER_V1_SIZE: int = FOUNT_HEADER_V1_PRE_CRC + 4  # + crc32

# v2 (current): magic(2) + seed(4) + K(2) + max_droplets(4)
FOUNT_MAGIC_V2: int = (config.FOUNTAIN_MAGIC + 1) & 0xFFFF
FOUNT_HEADER_V2_FMT: str = ">HIHI"
FOUNT_HEADER_V2_PRE_CRC: int = struct.calcsize(FOUNT_HEADER_V2_FMT)  # 12
FOUNT_CRC_SIZE: int = 4
FOUNT_HEADER_V2_SIZE: int = FOUNT_HEADER_V2_PRE_CRC + FOUNT_CRC_SIZE  # 16

# Current sender header (v2) aliases.
FOUNT_HEADER_CURRENT_FMT: str = FOUNT_HEADER_V2_FMT
FOUNT_HEADER_CURRENT_PRE_CRC: int = FOUNT_HEADER_V2_PRE_CRC
FOUNT_HEADER_CURRENT_SIZE: int = FOUNT_HEADER_V2_SIZE

# 3bpp: 3 bits per block (RGB binary), same as sequential protocol
FOUNTAIN_BYTES_PER_FRAME: int = (config.ROWS * config.COLS * 3) // 8  # 12150
PAYLOAD_SIZE: int = FOUNTAIN_BYTES_PER_FRAME - FOUNT_HEADER_CURRENT_SIZE  # 12134 (v2)

# GE fallback safeguards for large transfers.
_GE_MAX_TOTAL_CHUNKS = DEFAULT_FOUNTAIN_TUNING.ge_max_total_chunks
_GE_MAX_UNKNOWNS = DEFAULT_FOUNTAIN_TUNING.ge_max_unknowns
_GE_INTERVAL_UNKNOWN_THRESHOLD = (
    DEFAULT_FOUNTAIN_TUNING.ge_interval_unknown_threshold
)
_GE_MIN_INTERVAL_S = DEFAULT_FOUNTAIN_TUNING.ge_min_interval_s
_GE_PROGRESS_MIN_GAIN_FLOOR = DEFAULT_FOUNTAIN_TUNING.ge_progress_min_gain_floor
_GE_PROGRESS_MIN_GAIN_DIVISOR = (
    DEFAULT_FOUNTAIN_TUNING.ge_progress_min_gain_divisor
)


# ---------------------------------------------------------------------------
# FountainDecoder -- hybrid BP + Gaussian elimination decoder
# ---------------------------------------------------------------------------

class FountainDecoder:
    """Incremental LT-code decoder using hybrid BP + GE.

    Primary decoding path is belief-propagation (peeling).  When BP stalls
    (no degree-1 droplets remain), Gaussian elimination in GF(2) is
    attempted on the unresolved droplet system to recover remaining chunks.

    Accepts fountain droplets (seed + XOR'd payload), reconstructs the
    original *K* chunks.
    """

    def __init__(self, total_chunks: int, payload_size: int) -> None:
        self.K: int = total_chunks
        self.payload_size: int = payload_size
        self.chunks: dict[int, np.ndarray] = {}
        self.droplets: list[list] = []
        self.chunk_to_droplets: dict[int, list] = {
            i: [] for i in range(self.K)
        }
        self._last_ge_attempt_s: float = 0.0
        self._last_ge_unknown: int | None = None
        self._last_ge_unresolved: int | None = None

    # -- public API ----------------------------------------------------------

    def add_droplet(self, seed: int, data: bytes | bytearray) -> None:
        """Ingest one fountain droplet identified by *seed*."""
        prng = PRNG(seed)

        # Robust Soliton Distribution for degree selection
        cdf = robust_soliton_cdf(self.K)
        degree = sample_degree(cdf, prng)

        # Safety cap: degree cannot exceed K
        degree = min(degree, self.K)

        indices: set[int] = set()
        while len(indices) < degree:
            idx = prng.next() % self.K
            indices.add(idx)

        # A new systematic droplet is already solved. Its immutable source
        # can be retained without a copy, including when it unblocks GE.
        if len(indices) == 1 and next(iter(indices)) in self.chunks:
            return
        current_data = np.frombuffer(data, dtype=np.uint8)
        if len(indices) > 1 or not isinstance(data, bytes):
            current_data = current_data.copy()

        # On-the-fly peeling: XOR out already-known chunks
        new_indices: set[int] = set()

        for idx in indices:
            if idx in self.chunks:
                xor_into(current_data, self.chunks[idx])
            else:
                new_indices.add(idx)

        if not new_indices:
            return  # Redundant droplet -- all chunks already known

        if len(new_indices) == 1:
            found_idx = new_indices.pop()
            self.resolve_chunk(found_idx, current_data)
        else:
            self.add_residual(new_indices, current_data)

        # Auto-trigger GE when BP stalls and enough equations exist
        if not self.is_complete():
            self.try_gaussian_elimination()

    def add_residual(self, indices: set[int], data: np.ndarray) -> None:
        """Register a peeled equation of two or more still unknown chunks."""
        entry: list = [indices, data]
        self.droplets.append(entry)
        for idx in indices:
            self.chunk_to_droplets[idx].append(entry)

    def resolve_chunk(self, chunk_idx: int, chunk_data: np.ndarray) -> None:
        """Record a recovered chunk and propagate via peeling."""
        if chunk_idx in self.chunks:
            return

        self.chunks[chunk_idx] = chunk_data

        affected_droplets = self.chunk_to_droplets[chunk_idx]
        for droplet in affected_droplets:
            indices, data = droplet
            if chunk_idx in indices:
                indices.remove(chunk_idx)
                xor_into(data, chunk_data)
                if len(indices) == 1:
                    next_idx = indices.pop()
                    self.resolve_chunk(next_idx, data)

    def is_complete(self) -> bool:
        """Return ``True`` when all *K* chunks have been recovered."""
        return len(self.chunks) == self.K

    def get_file_data(self) -> bytearray:
        """Concatenate recovered chunks in order, zero-filling gaps."""
        # join accepts contiguous NumPy buffers directly and allocates once.
        missing = b"" if self.is_complete() else bytes(self.payload_size)
        return bytearray().join(self.chunks.get(i, missing) for i in range(self.K))

    # -- Gaussian elimination fallback ---------------------------------------

    def try_gaussian_elimination(self) -> None:
        """Attempt GE if enough unresolved equations exist.

        Lightweight check: only invokes the full GE solver when the
        number of unresolved droplets is at least as large as the number
        of unknown chunks (necessary condition for solvability).
        """
        if self.is_complete():
            return

        # Safety cap: avoid pathological GE cost on large transfers.
        if self.K > _GE_MAX_TOTAL_CHUNKS:
            return

        n_unknown = self.K - len(self.chunks)
        n_unresolved = sum(1 for d in self.droplets if len(d[0]) > 0)

        # GE cost grows rapidly with unknowns; keep it for small residual systems.
        if n_unknown > _GE_MAX_UNKNOWNS:
            return

        # Throttle repeated GE attempts only for medium-sized residual systems.
        # Keep tiny systems aggressive to preserve low-overhead behavior.
        now = time.monotonic()
        if n_unknown > _GE_INTERVAL_UNKNOWN_THRESHOLD:
            if now - self._last_ge_attempt_s < _GE_MIN_INTERVAL_S:
                return

            if self._last_ge_unknown is not None and self._last_ge_unresolved is not None:
                unresolved_gain = n_unresolved - self._last_ge_unresolved
                # If unknown set didn't shrink and unresolved equations barely grew,
                # a new GE attempt is unlikely to add value.
                min_gain = max(
                    _GE_PROGRESS_MIN_GAIN_FLOOR,
                    n_unknown // _GE_PROGRESS_MIN_GAIN_DIVISOR,
                )
                if n_unknown >= self._last_ge_unknown and unresolved_gain < min_gain:
                    return

            self._last_ge_attempt_s = now
            self._last_ge_unknown = n_unknown
            self._last_ge_unresolved = n_unresolved

        if n_unresolved >= n_unknown:
            self.gaussian_elimination_fallback()

    def gaussian_elimination_fallback(self) -> bool:
        """Solve unresolved droplets via GF(2) Gaussian elimination.

        Collects all droplets with remaining unknown indices, builds a
        binary coefficient matrix and data matrix, row-reduces in GF(2),
        and back-substitutes to recover unknown chunks.

        Returns ``True`` if any new chunks were resolved, ``False``
        otherwise (e.g. underdetermined system or no unresolved work).
        """
        # Eliminate on packed coefficients first. A second bitset records
        # which original droplets to XOR, avoiding repeated 24 KiB payload
        # operations on dependent equations and unsuccessful attempts.
        unresolved = sorted(
            ((indices, data) for indices, data in self.droplets if indices),
            key=lambda row: len(row[0]),
        )
        unknowns = {idx for indices, _ in unresolved for idx in indices} - self.chunks.keys()
        if not unknowns or len(unresolved) < len(unknowns):
            return False

        columns = sorted(unknowns)
        bits = {idx: 1 << col for col, idx in enumerate(columns)}
        pivots: dict[int, tuple[int, int]] = {}
        # Number independent rows only, so duplicate droplets never
        # increase the bitset width or the payload snapshot size.
        basis = []
        for indices, data in unresolved:
            mask = sum(bits.get(idx, 0) for idx in indices)
            sources = 1 << len(basis)
            while mask:
                col = mask.bit_length() - 1
                if col not in pivots:
                    basis.append((indices, data))
                    pivots[col] = mask, sources
                    break
                other, recipe = pivots[col]
                mask ^= other
                sources ^= recipe
            if len(pivots) == len(columns):
                break

        # Substitute in ascending pivot order. Retain free variables so
        # they can cancel even when the matrix is rank deficient.
        solved = {}
        for col in sorted(pivots):
            mask, sources = pivots[col]
            mask ^= 1 << col
            remaining = mask
            while remaining:
                lower = remaining.bit_length() - 1
                remaining ^= 1 << lower
                if lower in pivots:
                    other, recipe = pivots[lower]
                    mask ^= other
                    sources ^= recipe
            pivots[col] = mask | (1 << col), sources
            if not mask:
                solved[columns[col]] = sources

        if not solved:
            return False

        # Peeling mutates droplets in place. Snapshot the source
        # equations before propagating the first recovered chunk.
        payloads = []
        for indices, data in basis:
            payload = data.copy()
            for idx in indices:
                if idx in self.chunks:
                    payload ^= self.chunks[idx]
            payloads.append(payload)

        # Prefer chunks that immediately unlock other two-term equations.
        def peeling_gain(idx: int) -> int:
            return sum(len(d[0]) == 2 for d in self.chunk_to_droplets[idx])

        for idx in sorted(solved, key=peeling_gain, reverse=True):
            if idx in self.chunks:
                continue
            sources = solved[idx]
            chunk = np.zeros(self.payload_size, dtype=np.uint8)
            while sources:
                row = sources.bit_length() - 1
                xor_into(chunk, payloads[row])
                sources ^= 1 << row
            self.resolve_chunk(idx, chunk)
        return True


# ---------------------------------------------------------------------------
# FountainProtocol -- EncodingProtocol implementation
# ---------------------------------------------------------------------------

class FountainProtocol(EncodingProtocol):
    """3-bit-per-block fountain (LT-code) encoding protocol.

    Each frame carries a single fountain droplet:
      - Header v2: magic(2) + seed(4) + K(2) + max_droplets(4) + crc32(4)
        = 16 bytes
      - Header v1 (legacy decode): magic(2) + seed(4) + K(2) + crc32(4)
        = 12 bytes
      - Payload: XOR'd chunk data (size depends on profile)
      - Total: packed as bits (3 bits per block, RGB)

    Parameters
    ----------
    profile:
        Optional ``ResolutionProfile`` controlling spatial dimensions and
        capacity.  Defaults to ``DEFAULT_PROFILE`` (1080p/240fps) for full
        backward compatibility.
    """

    def __init__(self, profile: ResolutionProfile | None = None) -> None:
        self._profile = profile or DEFAULT_PROFILE
        # Recompute payload sizes from profile
        self._total_bytes: int = self._profile.bits_per_frame // 8
        self._payload_size: int = self._total_bytes - FOUNT_HEADER_CURRENT_SIZE

    # -- ABC properties ------------------------------------------------------

    @property
    def name(self) -> str:
        return "fountain"

    @property
    def bytes_per_frame(self) -> int:
        return self._payload_size

    # -- encode --------------------------------------------------------------

    def encode_frame(
        self,
        data: bytes,
        frame_index: int,
        total_frames: int,
        **kwargs: object,
    ) -> np.ndarray:
        """Encode *data* into a 3-bit-per-block fountain frame.

        Uses the same RGB binary encoding as SequentialProtocol: each block
        carries 3 bits (one per R/G/B channel, 0 or 255).

        Parameters
        ----------
        data:
            Payload bytes (up to ``PAYLOAD_SIZE``).
        frame_index:
            Logical frame index (used as seed fallback).
        total_frames:
            Total chunk count *K* written into the header.
        seed:
            Explicit seed for the droplet (keyword-only). Defaults to
            *frame_index* when not supplied.
        expected_droplets:
            Optional sender-advertised upper bound on droplets for this
            transfer. ``0`` means unbounded/looping stream.
        """
        seed: int = int(kwargs.get("seed", frame_index))
        expected_droplets = int(kwargs.get("expected_droplets", 0))
        if expected_droplets < 0:
            expected_droplets = 0
        expected_droplets = min(expected_droplets, 0xFFFFFFFF)

        # Build pre-CRC header v2:
        # magic(2) + seed(4) + K(2) + max_droplets(4)
        header_pre_crc = struct.pack(
            FOUNT_HEADER_V2_FMT,
            FOUNT_MAGIC_V2,
            seed,
            total_frames,
            expected_droplets,
        )

        # CRC32 over pre-CRC header + payload
        crc = zlib.crc32(header_pre_crc + data) & 0xFFFFFFFF
        crc_bytes = struct.pack(">I", crc)

        # Full frame bytes: header_pre_crc + crc + payload
        frame_bytes = header_pre_crc + crc_bytes + data

        # Pad to exactly total_bytes if payload is short
        if len(frame_bytes) < self._total_bytes:
            frame_bytes += b"\x00" * (self._total_bytes - len(frame_bytes))

        # Convert bytes to pixel grid using multi-bpc encoding
        from hdmi_transfer.core.protocols.encoding import bytes_to_pixels
        blocks_grid = bytes_to_pixels(
            frame_bytes, self._profile.blocks_per_frame,
            self._profile.rows, self._profile.cols,
            self._profile.bits_per_channel,
        )

        # Scale up to full resolution via nearest-neighbour (np.repeat)
        frame_img = np.repeat(
            np.repeat(blocks_grid, self._profile.block_size, axis=0),
            self._profile.block_size,
            axis=1,
        )
        # Safety trim to exact profile dimensions
        frame_img = frame_img[: self._profile.height, : self._profile.width, :]
        # Flip RGB→BGR for OpenCV/pygame display (they expect BGR channel order)
        return frame_img[..., ::-1]

    # -- decode --------------------------------------------------------------

    def decode_frame(self, sampled_grid: np.ndarray) -> FrameResult:
        """Decode a sampled block grid into a ``FrameResult``.

        Uses 3bpp decoding (threshold all 3 RGB channels):
          1. Flatten grid, threshold all channels > 128 to get 3 bits/block
          2. Pack bits to bytes
          3. Parse fountain header (v2 or legacy v1)
          4. Verify CRC32
        """
        # OpenCV captures in BGR order; flip to RGB to match the sender's
        # bit packing (R channel = first bit, G = second, B = third).
        from hdmi_transfer.core.protocols.encoding import pixels_to_bytes
        rgb_grid = sampled_grid[..., ::-1]
        raw_bytes = pixels_to_bytes(rgb_grid, self._profile.bits_per_channel)

        # Need at least the smallest supported header (legacy v1)
        if len(raw_bytes) < FOUNT_HEADER_V1_SIZE:
            return FrameResult(
                data=None, frame_type=None, frame_index=None,
                total_frames=None, is_valid=False,
            )

        try:
            magic = struct.unpack(">H", raw_bytes[:2])[0]
            seed: int
            K: int
            max_frames: int | None
            pre_crc_len: int
            header_size: int

            if magic == FOUNT_MAGIC_V2:
                if len(raw_bytes) < FOUNT_HEADER_V2_SIZE:
                    return FrameResult(
                        data=None, frame_type=None, frame_index=None,
                        total_frames=None, is_valid=False,
                    )
                _, seed, K, max_frames = struct.unpack(
                    FOUNT_HEADER_V2_FMT,
                    raw_bytes[:FOUNT_HEADER_V2_PRE_CRC],
                )
                pre_crc_len = FOUNT_HEADER_V2_PRE_CRC
                header_size = FOUNT_HEADER_V2_SIZE
            elif magic == config.FOUNTAIN_MAGIC:
                _, seed, K = struct.unpack(
                    FOUNT_HEADER_V1_FMT,
                    raw_bytes[:FOUNT_HEADER_V1_PRE_CRC],
                )
                max_frames = None
                pre_crc_len = FOUNT_HEADER_V1_PRE_CRC
                header_size = FOUNT_HEADER_V1_SIZE
            else:
                return FrameResult(
                    data=None, frame_type=None, frame_index=None,
                    total_frames=None, is_valid=False,
                )

            # Extract stored CRC
            stored_crc = struct.unpack(
                ">I", raw_bytes[pre_crc_len:header_size],
            )[0]

            payload = raw_bytes[header_size:]

            # Verify CRC32 over pre-CRC header + payload
            computed_crc = (
                zlib.crc32(raw_bytes[:pre_crc_len] + payload)
                & 0xFFFFFFFF
            )
            if computed_crc != stored_crc:
                return FrameResult(
                    data=None, frame_type=None, frame_index=None,
                    total_frames=None, is_valid=False,
                )

            return FrameResult(
                data=payload,
                frame_type=None,
                frame_index=seed,
                total_frames=K,
                is_valid=True,
                max_frames=max_frames,
            )

        except Exception:
            return FrameResult(
                data=None, frame_type=None, frame_index=None,
                total_frames=None, is_valid=False,
            )
