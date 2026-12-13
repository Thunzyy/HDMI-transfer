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
@pytest.mark.parametrize("bpc", [1, 2, 3, 4, 5])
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


def test_rgb555_strided_input_and_capture_bias():
    # Cover all RGB555 triplets plus a partial byte, with and without
    # limited range, using the same strided view as a BGR capture device.
    rgb = np.arange(32769)[:, None] >> [10, 5, 0] & 31
    symbols = rgb.reshape(3, -1, 3).astype(np.uint8)
    expected = np.packbits(np.unpackbits(symbols.reshape(-1, 1), axis=1)[:, -5:]).tobytes()
    for lo, hi, bias in [(0, 255, 0), (0, 255, -4), (16, 235, 0)]:
        image = np.rint(symbols.astype(float) * (hi - lo) / 31 + lo + bias).clip(0, 255)
        bgr = np.ascontiguousarray(image[..., ::-1], dtype=np.uint8)
        assert pixels_to_bytes(bgr[..., ::-1], 5) == expected
        assert pixels_to_bytes(bgr[..., ::-1].reshape(-1), 5) == expected


@pytest.mark.parametrize("k,checks", [
    (9, ((13, 3), (14, 4), (18, 5), (19, 6))),
    (11, ((16, 4), (20, 5), (21, 6))),
])
def test_dense_repair_rows_raise_distance_without_repeating_seeds(k, checks):
    # Exhaust every nonzero source word. For a binary linear code the
    # smallest encoded weight is the minimum distance, hence d-1 erasures.
    positions = range(1, checks[-1][0] + 1)
    seeds = [trial_seed(k, n) for n in positions]
    assert [trial_seed(k, seed) for seed in seeds] == list(positions)
    rows = [sum(1 << i for i in choose_indices(seed, k)) for seed in seeds]
    assert rows[:k] == [1 << i for i in range(k)]
    for count, distance in checks:
        weights = (sum((word & row).bit_count() % 2 for row in rows[:count])
                   for word in range(1, 1 << k))
        assert min(weights) == distance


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


def test_systematic_44_parity_distance_and_recorded_losses():
    seeds = [trial_seed(44, n) for n in range(1, 59)]
    indices = [choose_indices(s, 44) for s in seeds]
    assert indices[:44] == [{i} for i in range(44)]
    assert [trial_seed(44, s) for s in seeds] == list(range(1, 59))
    # In a systematic code, any r erasures are correctable iff every
    # subset of <= r parity-check columns has nonzero XOR.
    for count, erasures in ((53, 2), (55, 3)):
        checks = indices[44:count]
        columns = [sum(1 << i for i, row in enumerate(checks) if j in row) for j in range(44)]
        columns.extend(1 << i for i in range(len(checks)))
        assert 0 not in columns and len(set(columns)) == count
        if erasures == 3:
            assert not any(a ^ b in columns for a, b in combinations(columns, 2))

    # Real gaps on SentitoPC (one-based positions, first and seventh segments).
    chunks = [bytes([i + 1, i ^ 17]) for i in range(44)]
    for missing, budget in (({17, 21, 28, 32, 43}, 53),
                            ({1, 2, 5, 27, 31, 35, 38, 42, 49, 53}, 55)):
        decoder = FountainDecoder(44, 2)
        for pos, seed in enumerate(seeds[:budget], 1):
            if pos not in missing:
                decoder.add_droplet(seed, build_droplet(chunks, seed))
        assert decoder.is_complete()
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


def test_stalled_consumer_queues_each_inline_equation_once():
    from hdmi_transfer.core.protocols.base import FrameResult
    from hdmi_transfer.core.protocols.segmented import SegmentedFrame, TransferHeader

    entered, release = threading.Event(), threading.Event()
    processed = []

    def consume(result, number):
        if number == 1:
            entered.set()
            assert release.wait(3)
        processed.append(number)
        return False

    def frame(index, seed):
        header = TransferHeader(1, 200, 8, 100, 2, "demo.bin")
        data = DataFrameHeader(1, index, 2, 100, seed, 11)
        inline = SegmentedFrame("data", data, header, bytes(13))
        return FrameResult(inline.payload, 1, seed, 11, True, segmented=inline)

    with FountainPipeline(consume, 3 << 20) as pipeline:
        pipeline.submit(frame(0, 1), 1)
        assert entered.wait(1)
        try:
            pipeline.submit(frame(0, 2), 2)
            for n in range(3, 30):
                pipeline.submit(frame(0, 2), n)
            pipeline.submit(frame(1, 2), 30)
            pipeline.submit(frame(1, 3), 31)
        finally:
            release.set()
    assert processed == [1, 2, 30, 31]
    stats = pipeline.stats()
    assert stats["repeated_inline"] == stats["coalesced_inline"] == 27
    assert stats["peak_queue"] == 3
    assert stats["submitted"] == 4


def test_capture_queue_scales_with_free_memory_and_obeys_explicit_limit(monkeypatch):
    from hdmi_transfer.adapters import fountain_pipeline as pipeline

    mib = 1 << 20
    monkeypatch.delenv("HDMI_TRANSFER_QUEUE_MIB", raising=False)
    for free, slots in [(None, 32), (256 * mib, 8), (4096 * mib, 64), (16384 * mib, 96)]:
        monkeypatch.setattr(pipeline, "_free_memory", lambda value=free: value)
        assert pipeline._queue_capacity(4 * mib) == slots
    monkeypatch.setenv("HDMI_TRANSFER_QUEUE_MIB", "64")
    assert pipeline._queue_capacity(4 * mib) == 16
    assert pipeline._queue_capacity(1) == 2048
    monkeypatch.setenv("HDMI_TRANSFER_QUEUE_MIB", "bad")
    assert pipeline._queue_capacity(4 * mib) == 96


def test_write_budget_is_bounded_and_can_be_disabled(monkeypatch):
    from hdmi_transfer.adapters import fountain_pipeline as pipeline

    mib = 1 << 20
    monkeypatch.delenv("HDMI_TRANSFER_WRITE_MIB", raising=False)
    for free, limit in [(None, 0), (512, 0), (1024, 128), (4096, 512), (8192, 640)]:
        monkeypatch.setattr(pipeline, "_free_memory", lambda value=free: value and value * mib)
        assert pipeline.segment_write_budget() == limit * mib
    for value, limit in [("0", 0), ("96", 96), ("bad", 640), ("2048", 640)]:
        monkeypatch.setenv("HDMI_TRANSFER_WRITE_MIB", value)
        assert pipeline.segment_write_budget() == limit * mib


def test_pipeline_collects_idle_writes_without_another_frame():
    idle = threading.Event()

    def poll():
        idle.set()
        return True

    with FountainPipeline(lambda *_: False, 64, idle=poll) as pipeline:
        assert idle.wait(2)
        assert pipeline.finished.wait(2)
    assert pipeline.completed


def test_pipeline_propagates_decoder_failure_even_with_full_queue():
    def consume(frame, number):
        raise ValueError("Invalid trial")

    with pytest.raises(ValueError, match="Invalid trial"):
        with FountainPipeline(consume, 128 << 20) as pipeline:
            for n in range(5):
                pipeline.submit(None, n)
    assert pipeline.finished.is_set()


def test_dense_payload_is_immutable_and_does_not_alias_the_capture():
    from hdmi_transfer.core.protocols.encoding import pixels_to_buffer
    from hdmi_transfer.core.protocols.segmented import (
        DATA_HEADER_SIZE,
        parse_frame_bytes,
    )

    for bpc in (4, 5):
        source = np.zeros((8, 24, 3), dtype=np.uint8)
        packed = pixels_to_buffer(source, bpc)
        assert isinstance(packed, memoryview) and packed.readonly
        payload = bytes(len(packed) - DATA_HEADER_SIZE)
        frame = bytearray(encode_data_frame_bytes(
            DataFrameHeader(1, 0, 1, 123, 1, 1), payload, len(packed),
        ))
        parsed = parse_frame_bytes(memoryview(frame), len(payload))
        assert parsed is not None
        frame[-1] = 123
        assert type(parsed.payload) is bytes and parsed.payload == payload
        assert parse_frame_bytes(memoryview(frame), len(payload)) is None
