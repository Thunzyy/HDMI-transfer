"""Correct one bad bit in a strip whose expected CRC is itself protected.

For equal-length inputs the XOR of their CRCs is linear. Flipping the last
bit gives the reflected IEEE polynomial. Each earlier bit advances that
syndrome by one CRC step. A small table and an inverse jump avoid a
multi-million-entry lookup table per receiver.
"""

from __future__ import annotations

import zlib
from functools import lru_cache

_POLY = 0xEDB88320
_WINDOW = 8192
_MAX_STRIP = 1 << 20


def _apply(columns: list[int], value: int) -> int:
    result = 0
    while value:
        bit = value & -value
        result ^= columns[bit.bit_length() - 1]
        value ^= bit
    return result


@lru_cache(maxsize=1)
def _lookup() -> tuple[dict[int, int], list[list[int]]]:
    positions = {}
    syndrome = _POLY
    for bit in range(_WINDOW):
        positions[syndrome] = bit
        syndrome = (syndrome >> 1) ^ (_POLY if syndrome & 1 else 0)

    # Invert one reflected CRC step and square it to jump a whole window.
    inverse = [1 << i for i in range(1, 32)] + [((_POLY << 1) & 0xFFFFFFFF) | 1]
    for _ in range(_WINDOW.bit_length() - 1):
        inverse = [_apply(inverse, column) for column in inverse]
    jump = [[_apply(inverse, x << shift) for x in range(256)] for shift in range(0, 32, 8)]
    return positions, jump


def correct_single_bit(strip: memoryview, actual: int, expected: int) -> bytearray | None:
    """Return a checked copy or treat this strip as an erasure. Never change the input."""
    if not 0 < len(strip) <= _MAX_STRIP or actual == expected:
        return None
    positions, (a, b, c, d) = _lookup()
    syndrome = actual ^ expected
    for offset in range(0, len(strip) * 8, _WINDOW):
        bit = positions.get(syndrome)
        if bit is not None:
            distance = offset + bit
            if distance >= len(strip) * 8:
                return None
            copy = bytearray(strip)
            copy[-1 - distance // 8] ^= 128 >> (distance % 8)
            return copy if zlib.crc32(copy) == expected else None
        syndrome = a[syndrome & 255] ^ b[syndrome >> 8 & 255] ^ c[syndrome >> 16 & 255] ^ d[syndrome >> 24]
    return None
