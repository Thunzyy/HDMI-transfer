"""Exercise IEEE syndrome reversal across table windows and strip boundaries."""

import random
import zlib

import pytest
from hdmi_transfer.core.protocols.zone_crc import correct_single_bit


@pytest.mark.parametrize("size", [1, 23, 1024, 1025, 194393, 242993, 972001])
def test_one_bit_correction_preserves_the_original_buffer(size):
    source = random.Random(72).randbytes(size)
    for position in {0, 7, size * 8 - 1, size * 4, min(size * 8 - 1, 8192)}:
        damaged = bytearray(source)
        damaged[position // 8] ^= 1 << (position % 8)
        actual = zlib.crc32(damaged)
        assert correct_single_bit(memoryview(damaged), actual, zlib.crc32(source)) == source
        assert zlib.crc32(damaged) == actual


def test_multibit_corruption_remains_an_erasure():
    source = bytes(243000)
    actual = zlib.crc32(source)
    for damaged in (b"\x03" + source[1:], b"\x01" + source[2:] + b"\x80"):
        assert correct_single_bit(memoryview(damaged), zlib.crc32(damaged), actual) is None
    assert correct_single_bit(memoryview(source), actual, actual) is None
    assert correct_single_bit(memoryview(bytes((1 << 20) + 1)), 0, 1) is None
