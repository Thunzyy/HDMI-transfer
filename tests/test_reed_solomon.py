"""Recovery including SIMD tails, partial images and the unaccelerated install."""

from itertools import combinations

import numpy as np
import pytest
from hdmi_transfer.core.protocols import reed_solomon as rs


def _encoded(chunks, row):
    if row < len(chunks):
        return chunks[row].tobytes()
    coefficients = rs.INV[row ^ np.arange(len(chunks))]
    return np.bitwise_xor.reduce(rs.MUL[coefficients[:, None], chunks], axis=0).tobytes()


@pytest.mark.parametrize("fallback", [False, True])
def test_any_subset_of_rows_reconstructs(fallback, monkeypatch):
    if fallback:
        monkeypatch.setattr(rs, "NATIVE", None)
    rng = np.random.default_rng(328)
    chunks = rng.integers(256, size=(4, 67), dtype=np.uint8)
    rows = {r: _encoded(chunks, r) for r in (0, 1, 2, 3, 4, 5, 6, 254)}
    for subset in combinations(rows, 4):
        decoder = rs.ReedSolomonDecoder(4, 67)
        for row in reversed(subset):
            decoder.add_droplet(row + 1, rows[row])
        assert decoder.get_file_data() == chunks.tobytes()


@pytest.mark.parametrize("k", [1, 9, 11, 44, 64])
def test_zones_recover_without_a_single_wholly_intact_image(k):
    rng = np.random.default_rng(451)
    chunks = rng.integers(256, size=(k, 227), dtype=np.uint8)
    decoder = rs.ReedSolomonDecoder(k, 227, True)
    for row in range(k + 1):
        data = bytearray(_encoded(chunks, row))
        zone = row % 16
        data[zone * 227 // 16] ^= 11
        decoder.add_droplet(row + 1, bytes(data), 65535 ^ (1 << zone))
        if row < k:
            assert not decoder.is_complete()
    for row in range(k + 1, k + 1 + (k + 15) // 16):
        data = bytearray(_encoded(chunks, row))
        zone = row % 16
        data[zone * 227 // 16] ^= 11
        decoder.add_droplet(row + 1, bytes(data), 65535 ^ (1 << zone))
    assert decoder.get_file_data() == chunks.tobytes()


def test_zones_bound_retained_memory_and_require_all_strips():
    decoder = rs.ReedSolomonDecoder(9, 127, True)
    for seed in range(1, 256):
        decoder.add_droplet(seed, bytes(127), 65534)
        assert not decoder.is_complete()
    assert len(decoder.chunks) <= 2 * decoder.K + 2
    with pytest.raises(ValueError):
        decoder.get_file_data()
    for seed in (0, 256):
        with pytest.raises(ValueError):
            decoder.add_droplet(seed, bytes(127), 65535)
