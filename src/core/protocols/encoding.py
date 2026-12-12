"""Multi-level bits-per-channel encoding/decoding helpers.

Shared by both sequential and fountain protocols.
"""

from __future__ import annotations

import numpy as np
from numba import njit

# Pre-computed encode levels and decode thresholds for each bpc setting.
# Encode levels: the pixel values used to represent each N-bit symbol.
# Decode thresholds: midpoints between levels for np.digitize.

ENCODE_LEVELS: dict[int, np.ndarray] = {
    1: np.array([0, 255], dtype=np.uint8),
    2: np.array([0, 85, 170, 255], dtype=np.uint8),
    3: np.array([0, 36, 73, 109, 146, 182, 219, 255], dtype=np.uint8),
    4: np.arange(0, 256, 17, dtype=np.uint8),
    5: np.rint(np.linspace(0, 255, 32)).astype(np.uint8),
}

DECODE_THRESHOLDS: dict[int, np.ndarray] = {
    1: np.array([128], dtype=np.uint8),
    2: np.array([43, 128, 213], dtype=np.uint8),
    3: np.array([18, 55, 91, 128, 164, 200, 237], dtype=np.uint8),
    4: np.arange(9, 255, 17, dtype=np.uint8),
    # HDMI range conversion shifted captured RGB555 levels down. A
    # two-level bias also keeps all 32 exact source levels distinct.
    5: np.ceil((np.arange(31) + 0.5) * 255 / 31 - 2).astype(np.uint8),
}


# Quantize the 256 possible channel values once per frame. The endpoints
# depend on HDMI range conversion, so the lookup must follow the input.
_CHANNELS = np.arange(256, dtype=np.float32)
_SYMBOL_BITS = {
    n: np.unpackbits(np.arange(1 << n, dtype=np.uint8)[:, None], axis=1)[:, -n:].copy()
    for n in (2, 3, 5)
}


def _channel_levels(flat: np.ndarray) -> np.ndarray:
    """Match the 0.5/99.5 percentiles, including fractional ranks, in one pass."""
    cumulative = np.bincount(flat, minlength=256).cumsum()
    ranks = np.array([0.005, 0.995]) * (flat.size - 1)
    left = np.floor(ranks)
    lower = cumulative.searchsorted(left, side="right")
    upper = cumulative.searchsorted(np.ceil(ranks), side="right")
    lo, hi = (lower + (upper - lower) * (ranks - left)).tolist()
    span = hi - lo
    if span < 160.0 or (lo <= 4.0 and hi >= 251.0):
        return _CHANNELS
    return ((_CHANNELS - lo) * (255.0 / span)).clip(0, 255).astype(np.uint8)


def bytes_to_pixels(
    data: bytes,
    blocks_per_frame: int,
    rows: int,
    cols: int,
    bpc: int,
) -> np.ndarray:
    """Convert raw bytes to a (rows, cols, 3) uint8 pixel grid.

    Each block encodes 3*bpc bits (bpc bits per R/G/B channel).
    """
    levels = ENCODE_LEVELS[bpc]
    total_values = blocks_per_frame * 3  # one value per channel per block

    byte_arr = np.frombuffer(data, dtype=np.uint8)
    bits = np.unpackbits(byte_arr)

    total_bits = total_values * bpc
    if len(bits) < total_bits:
        bits = np.pad(bits, (0, total_bits - len(bits)), "constant")

    if bpc == 1:
        values = bits[:total_bits]
    else:
        # Group bits into bpc-sized chunks and convert to integer symbols
        bit_groups = bits[:total_bits].reshape(-1, bpc)
        # MSB first: [b0, b1] for bpc=2 → b0*2 + b1
        weights = (1 << np.arange(bpc - 1, -1, -1)).astype(np.uint8)
        values = (bit_groups * weights).sum(axis=1).astype(np.uint8)

    # Map symbol values to pixel levels
    pixel_values = levels[values].reshape(rows, cols, 3)
    return pixel_values


@njit(nogil=True, cache=True)
def _pack_rgb444(grid: np.ndarray, symbols: np.ndarray) -> np.ndarray:
    """Pack two adjacent RGB pixels into three bytes, even on a strided BGR view."""
    rows, cols = grid.shape[:2]
    packed = np.empty(rows * cols * 3 // 2, dtype=np.uint8)
    i = 0
    for y in range(rows):
        for x in range(0, cols, 2):
            packed[i] = (symbols[grid[y, x, 0]] << 4) | symbols[grid[y, x, 1]]
            packed[i + 1] = (symbols[grid[y, x, 2]] << 4) | symbols[grid[y, x + 1, 0]]
            packed[i + 2] = (symbols[grid[y, x + 1, 1]] << 4) | symbols[grid[y, x + 1, 2]]
            i += 3
    return packed


@njit(nogil=True, cache=True)
def _pack_rgb555(grid: np.ndarray, symbols: np.ndarray) -> np.ndarray:
    """Append 15 bits per RGB pixel, padding only the last byte."""
    rows, cols = grid.shape[:2]
    packed = np.empty((rows * cols * 15 + 7) // 8, dtype=np.uint8)
    i = bits = word = 0
    for y in range(rows):
        for x in range(cols):
            rgb = ((symbols[grid[y, x, 0]] << 10)
                   | (symbols[grid[y, x, 1]] << 5)
                   | symbols[grid[y, x, 2]])
            word = (word << 15) | rgb
            bits += 15
            bits -= 8
            packed[i] = word >> bits
            i += 1
            if bits >= 8:
                bits -= 8
                packed[i] = word >> bits
                i += 1
    if bits:
        packed[i] = word << (8 - bits)
    return packed


@njit(nogil=True, cache=True)
def _pack_rgb545(grid: np.ndarray, rb: np.ndarray, green: np.ndarray) -> np.ndarray:
    """Pack groups of four 14-bit pixels into seven big-endian bytes."""
    rows, cols = grid.shape[:2]
    packed = np.empty(rows * cols * 7 // 4, dtype=np.uint8)
    i = 0
    for y in range(rows):
        for x in range(0, cols, 4):
            word = 0
            for j in range(4):
                word = ((word << 14) | (rb[grid[y, x + j, 0]] << 9)
                        | (green[grid[y, x + j, 1]] << 5) | rb[grid[y, x + j, 2]])
            for j in range(7):
                packed[i + j] = word >> (48 - 8 * j)
            i += 7
    return packed


def _matches_545(grid: np.ndarray, rb: np.ndarray, green: np.ndarray, magic: int) -> bool:
    # Only segmented frames can use this layout. A 555 preflight always
    # retains its usual format. Check the full tag before packing the image.
    first = grid[0, 0]
    tag = ((int(rb[first[0]]) << 11) | (int(green[first[1]]) << 7)
           | (int(rb[first[2]]) << 2) | (int(rb[grid[0, 1, 0]]) >> 3))
    return tag == magic


def warmup_dense_rgb(bpc: int) -> None:
    """Compile the strided capture path before the first dense frame arrives."""
    if bpc == 5:
        lut = np.zeros(256, dtype=np.uint8)
        _pack_rgb545(np.zeros((2, 4, 3), dtype=np.uint8)[..., ::-1], lut, lut)
    pack = _pack_rgb555 if bpc == 5 else _pack_rgb444
    pack(np.zeros((2, 2, 3), dtype=np.uint8)[..., ::-1], np.zeros(256, dtype=np.uint8))


def pixels_to_bytes(sampled_grid: np.ndarray, bpc: int) -> bytes:
    """Convert a (rows, cols, 3) uint8 sampled pixel grid back to bytes.

    Applies multi-level quantization based on bpc, then packs to bytes.
    The input grid should already be in RGB order (caller flips BGR→RGB).
    """
    return bytes(pixels_to_buffer(sampled_grid, bpc))


def pixels_to_buffer(
    sampled_grid: np.ndarray, bpc: int, *, rgb545_magic: int | None = None,
) -> bytes | memoryview:
    """Expose the fresh packed buffer for CRC checks without copying a whole frame."""
    thresholds = DECODE_THRESHOLDS[bpc]
    if bpc in (4, 5) and sampled_grid.size:
        # Estimate range on a subgrid. Expanding a full 1080p image into
        # individual bits would cost 24 MiB of scratch space per frame.
        sample = sampled_grid
        if sampled_grid.ndim >= 2:
            step = max(1, sampled_grid.shape[1] // 240)
            sample = sampled_grid[::step, ::step]
        levels = _channel_levels(sample.reshape(-1))
        lut = np.digitize(levels, thresholds).astype(np.uint8)
        if bpc == 5:
            if sampled_grid.ndim == 3 and sampled_grid.shape[2] == 3:
                if rgb545_magic is not None and sampled_grid.shape[1] % 4 == 0:
                    green = np.digitize(levels, DECODE_THRESHOLDS[4]).astype(np.uint8)
                    if _matches_545(sampled_grid, lut, green, rgb545_magic):
                        return memoryview(_pack_rgb545(sampled_grid, lut, green)).toreadonly()
                return memoryview(_pack_rgb555(sampled_grid, lut)).toreadonly()
            return np.packbits(_SYMBOL_BITS[bpc][lut[sampled_grid.reshape(-1)]]).tobytes()
        if sampled_grid.ndim == 3 and sampled_grid.shape[2] == 3 and not sampled_grid.shape[1] % 2:
            return memoryview(_pack_rgb444(sampled_grid, lut)).toreadonly()
        values = lut[sampled_grid.reshape(-1)]
        return ((values[::2] << 4) | np.pad(values[1::2], (0, len(values) % 2))).tobytes()
    flat = sampled_grid.reshape(-1)
    if bpc == 1:
        return np.packbits(flat > thresholds[0]).tobytes()
    if not flat.size:
        return b""
    levels = _channel_levels(flat)
    lut = _SYMBOL_BITS[bpc][np.digitize(levels, thresholds)]
    # Values are bytes, so all indices are in range. Avoid a temporary
    # int64 symbol array the size of the full sampled grid.
    bits = np.take(lut, flat, axis=0, mode="clip")
    return np.packbits(bits).tobytes()
