"""Compatibility and load tests for higher-density HDMI grids."""

import threading
from itertools import combinations
from dataclasses import replace

import numpy as np
import pytest

from hdmi_transfer.adapters.fountain_pipeline import FountainPipeline
from hdmi_transfer.adapters.trial_segments import trial_seed
from hdmi_transfer.core.prng import choose_indices
from hdmi_transfer.core.protocols.fountain import FountainDecoder
from hdmi_transfer.core.protocols.segmented import build_droplet
from hdmi_transfer.application.preflight import build_calibration_frame, is_calibration_frame_valid
from hdmi_transfer.application.receive_geometry import sample_grid
from hdmi_transfer.core.config import PROFILES
from hdmi_transfer.core.protocols import get_protocol
from hdmi_transfer.core.protocols.encoding import DECODE_THRESHOLDS, pixels_to_bytes
from hdmi_transfer.core.protocols.segmented import DataFrameHeader, encode_data_frame_bytes


@pytest.mark.parametrize("bpc", [2, 3])
def test_byte_lookup_preserves_percentiles_and_thresholds(bpc):
    rng = np.random.default_rng(1281)
    for low, high in [(0, 256), (16, 236), (42, 211), (72, 196), (16, 176), (4, 252)]:
        for shape in [(3, 5, 3), (12, 72, 3), (180, 320, 3), (270, 480, 3)]:
            grid = rng.integers(low, high, size=shape, dtype=np.uint8)[..., ::-1]
            work = grid.astype(np.float32)
            lo, hi = float(np.percentile(work, 0.5)), float(np.percentile(work, 99.5))
            if hi - lo >= 160 and not (lo <= 4 and hi >= 251):
                work = ((work - lo) * (255.0 / (hi - lo))).clip(0, 255).astype(np.uint8)
            symbols = np.digitize(work.reshape(-1), DECODE_THRESHOLDS[bpc]).astype(np.uint8)
            bits = np.unpackbits(symbols[:, None], axis=1)[:, -bpc:]
            assert pixels_to_bytes(grid, bpc) == np.packbits(bits).tobytes()


@pytest.mark.parametrize("name,block", [("hd1", 1), ("hd2", 2), ("hd4", 4), ("hd6", 6), ("balanced", 8)])
@pytest.mark.parametrize("bpc", [1, 2, 3, 4])
def test_density_calibration_and_v3_roundtrip(name, block, bpc):
    profile = replace(PROFILES[name], bits_per_channel=bpc)
    assert profile.block_size == block
    pattern = build_calibration_frame(profile, 1)
    sampled = sample_grid(pattern, profile, (0, 0, 1.0, 1.0))
    decoded = get_protocol("sequential", profile=profile).decode_frame(sampled)
    assert is_calibration_frame_valid(sampled, profile, decoded)
    proto = get_protocol("segmented", profile=profile)
    payload = np.random.default_rng(91).bytes(proto.payload_size)
    raw = encode_data_frame_bytes(
        DataFrameHeader(9, 0, 2, 32 << 20, 1, 231), payload, profile.bits_per_frame // 8,
    )
    image = proto.encode_frame(b"", 0, 0, frame=raw)
    grid = sample_grid(image, profile, (0, 0, 1.0, 1.0))
    assert proto.decode_frame(grid).data == payload


def test_rgb444_full_and_limited_range_and_odd_width():
    symbols = np.arange(63, dtype=np.uint8).reshape(3, 7, 3) % 16
    expected = np.packbits(np.unpackbits(symbols.reshape(-1, 1), axis=1)[:, -4:]).tobytes()
    for lo, hi in [(0, 255), (16, 235)]:
        image = np.rint(symbols.astype(float) * (hi - lo) / 15 + lo).astype(np.uint8)
        assert pixels_to_bytes(image, 4) == expected
        even = np.tile(image, (1, 2, 1))
        expected_even = np.packbits(np.unpackbits(
            np.tile(symbols, (1, 2, 1)).reshape(-1, 1), axis=1)[:, -4:]).tobytes()
        assert pixels_to_bytes(even, 4) == expected_even


def test_eleven_chunks_are_systematic_and_recover_any_three_missing_frames():
    chunks = [bytes([n, 255 - n]) for n in range(11)]
    seeds = [trial_seed(11, n) for n in range(1, 17)]
    assert [choose_indices(seed, 11) for seed in seeds[:11]] == [{i} for i in range(11)]
    assert [trial_seed(11, s) for s in seeds] == list(range(1, 17))
    assert len({trial_seed(11, i) for i in range(1, 65536)}) == 65535
    droplets = [(seed, build_droplet(chunks, seed)) for seed in seeds]
    for missing in combinations(range(16), 3):
        decoder = FountainDecoder(11, 2)
        for i, (seed, data) in enumerate(droplets):
            if i not in missing:
                decoder.add_droplet(seed, data)
        assert decoder.is_complete(), missing
        assert bytes(decoder.get_file_data()) == b"".join(chunks)


def test_hd4_avoids_chroma_bleed_at_second_centre():
    profile = replace(PROFILES["hd4"], bits_per_channel=3)
    pattern = build_calibration_frame(profile, 1)
    pattern[2::4, 2::4] = 0
    grid = sample_grid(pattern, profile, (0, 0, 1.0, 1.0))
    decoded = get_protocol("sequential", profile=profile).decode_frame(grid)
    assert is_calibration_frame_valid(grid, profile, decoded)


def test_slow_segment_does_not_block_capture_or_reorder_frames():
    entered, release = threading.Event(), threading.Event()
    processed = []

    def consume(frame, number):
        if number == 1:
            entered.set()
            assert release.wait(3)
        processed.append(number)
        return number == 401

    with FountainPipeline(consume, 145800) as pipeline:
        pipeline.submit(None, 1)
        assert entered.wait(1)
        try:
            for number in range(2, 450):
                pipeline.submit(None, number)
            assert processed == []
        finally:
            release.set()
    assert processed == list(range(1, 402))
    assert pipeline.completed


def test_pipeline_propagates_decoder_failure_even_with_full_queue():
    def consume(frame, number):
        raise ValueError("Invalid trial")

    with pytest.raises(ValueError, match="Invalid trial"):
        with FountainPipeline(consume, 128 << 20) as pipeline:
            for n in range(5):
                pipeline.submit(None, n)
    assert pipeline.finished.is_set()
