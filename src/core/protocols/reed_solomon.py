"""Systematic Cauchy Reed-Solomon over GF(2^8), polynomial 0x11d.

Wire seeds are 1-based. Rows 0..K-1 are the identity; each other row
has coefficients 1/(row XOR column). Any K distinct rows suffice.
"""

from __future__ import annotations

import ctypes
import sys
from functools import lru_cache
from pathlib import Path

import numpy as np
from hdmi_transfer.domain.protocol_manifest import SEG_RS_MAX_K, SEG_ZONE_COUNT
from numba import njit


def _load_native() -> ctypes.CDLL | None:
    name = {"win32": "hdmi_codec.dll", "darwin": "libhdmi_codec.dylib"}.get(
        sys.platform, "libhdmi_codec.so",
    )
    try:
        lib = ctypes.CDLL(str(Path(__file__).resolve().with_name(name)))
        ptr = ctypes.c_void_p
        lib.hdmi_madd.argtypes = [ptr, ptr, ctypes.c_size_t, ctypes.c_uint8, ctypes.c_bool]
        lib.hdmi_madd.restype = None
        lib.hdmi_pack.argtypes = [ptr, ptr, ptr, ctypes.c_size_t, ctypes.c_size_t]
        lib.hdmi_pack.restype = None
    except (OSError, AttributeError):
        return None
    return lib


NATIVE = _load_native()


def _tables() -> tuple[np.ndarray, np.ndarray]:
    exp = np.empty(510, dtype=np.uint8)
    log = np.zeros(256, dtype=np.int16)
    x = 1
    for i in range(255):
        log[x] = i
        exp[i] = exp[i + 255] = x
        x = (x << 1) ^ (0x11D if x & 128 else 0)
    mul = exp[log[:, None] + log]
    mul[0, :] = mul[:, 0] = 0
    return mul, exp[255 - log]


MUL, INV = _tables()


@njit(cache=True, nogil=True)
def _numba_madd(out: np.ndarray, src: np.ndarray, table: np.ndarray) -> None:
    for i in range(src.size):
        out[i] ^= table[src[i]]


def warmup_rs() -> None:
    """Compile both immutable wire rows and writable cache rows before capture."""
    if NATIVE is None:
        out = np.zeros(32, dtype=np.uint8)
        _numba_madd(out, np.frombuffer(bytes(32), dtype=np.uint8), MUL[2])
        _numba_madd(out, out.copy(), MUL[2])


def _madd(out: np.ndarray, src: np.ndarray, c: int) -> None:
    if c == 1:
        np.bitwise_xor(out, src, out=out)
    elif c and NATIVE is not None:
        NATIVE.hdmi_madd(out.ctypes.data, src.ctypes.data, src.size, c, True)
    elif c:
        _numba_madd(out, src, MUL[c])


@lru_cache(maxsize=128)
def _inverse(rows: tuple[int, ...]) -> np.ndarray:
    """Cache the inverse for each pattern of missing systematic rows."""
    k = len(rows)
    matrix = np.eye(k, dtype=np.uint8)
    cols = np.arange(k)
    for i, row in enumerate(rows):
        if row >= k:
            matrix[i] = INV[row ^ cols]
        else:
            matrix[i] = (cols == row)
    inverse = np.eye(k, dtype=np.uint8)
    # Sorted systematic rows first. Permute columns to put them on the diagonal.
    order = [r for r in rows if r < k] + [i for i in range(k) if i not in rows]
    matrix = matrix[:, order]
    for i in range(k):
        # Every square minor of the remaining Cauchy matrix is nonsingular.
        c = INV[matrix[i, i]]
        matrix[i] = MUL[c, matrix[i]]
        inverse[i] = MUL[c, inverse[i]]
        factors = matrix[:, i, None].copy()
        factors[i] = 0
        matrix ^= MUL[factors, matrix[i]]
        inverse ^= MUL[factors, inverse[i]]
    return inverse[np.argsort(order)]


class ReedSolomonDecoder:
    def __init__(self, k: int, payload_size: int, zoned: bool = False) -> None:
        if not 1 <= k <= SEG_RS_MAX_K or payload_size <= 0:
            raise ValueError("Invalid RS dimensions")
        self.K = k
        self.payload_size = payload_size
        self.chunks: dict[int, np.ndarray] = {}
        self.masks: dict[int, int] | None = {} if zoned else None

    def _slice(self, zone: int) -> slice:
        n = self.payload_size
        return slice(zone * n // SEG_ZONE_COUNT, (zone + 1) * n // SEG_ZONE_COUNT)

    def add_droplet(self, seed: int, payload: bytes, mask: int | None = None) -> None:
        if not 1 <= seed <= 255 or len(payload) != self.payload_size:
            raise ValueError("Invalid RS row")
        row = seed - 1
        data = np.frombuffer(payload, dtype=np.uint8)
        if self.masks is not None:
            if not mask or not 0 < mask < 1 << SEG_ZONE_COUNT:
                return
            old = self.masks.get(row, 0)
            if not mask & ~old:
                return
            if old & ~mask:
                data = data.copy()
                for z in range(SEG_ZONE_COUNT):
                    if old & ~mask & (1 << z):
                        part = self._slice(z)
                        data[part] = self.chunks[row][part]
            self.masks[row] = old | mask
            # Bound memory even on a permanently obscured strip of the screen.
            if len(self.masks) > 2 * self.K + 2:
                worst = min(self.masks, key=lambda r: self.masks[r].bit_count())
                del self.masks[worst]
                self.chunks.pop(worst, None)
                if worst == row:
                    return
        self.chunks[row] = data

    def count(self) -> int:
        if self.masks is None:
            return len(self.chunks)
        return min(sum(bool(m & (1 << z)) for m in self.masks.values())
                   for z in range(SEG_ZONE_COUNT))

    def is_complete(self) -> bool:
        return len(self.chunks) >= self.K and self.count() >= self.K

    def get_file_data(self) -> bytearray:
        if not self.is_complete():
            raise ValueError("Missing RS rows")
        result = bytearray(self.K * self.payload_size)
        out = np.frombuffer(result, dtype=np.uint8).reshape(self.K, -1)

        def recover(rows: tuple[int, ...], part: slice) -> None:
            for i in range(self.K):
                if i in rows:
                    out[i, part] = self.chunks[i][part]
                else:
                    for row, c in zip(rows, _inverse(rows)[i], strict=True):
                        _madd(out[i, part], self.chunks[row][part], int(c))

        # A clean image or a whole-frame loss needs only one matrix and
        # one pass over the full rows, even when zone CRCs are enabled.
        if self.masks is None:
            complete = list(self.chunks)
        else:
            complete = [r for r, m in self.masks.items() if m == (1 << SEG_ZONE_COUNT) - 1]
        if len(complete) >= self.K:
            recover(tuple(sorted(complete)[:self.K]), slice(None))
        else:
            for z in range(SEG_ZONE_COUNT):
                valid = sorted(r for r, m in self.masks.items() if m & (1 << z))
                recover(tuple(valid[:self.K]), self._slice(z))
        return result
