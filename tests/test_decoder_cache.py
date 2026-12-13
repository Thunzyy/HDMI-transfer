"""Spilling unfinished v3 segments must preserve decoding, never acknowledge them."""

import hashlib
import random
from dataclasses import replace

import pytest
from hdmi_transfer.adapters import decoder_cache
from hdmi_transfer.adapters.segment_store import SegmentStore
from hdmi_transfer.application.receive_session import ReceiveSession
from hdmi_transfer.application.segmented_receive import (
    MAX_LIVE_DECODERS,
    SegmentedReceive,
)
from hdmi_transfer.core.file_handling.stream_manifest import (
    ManifestEntry,
    encode_manifest,
)
from hdmi_transfer.core.protocols.segmented import (
    DATA_HEADER_SIZE,
    WRAP_PREFIX_SIZE,
    SegmentedStreamEncoder,
    parse_frame_bytes,
)
from hdmi_transfer.domain.protocol_manifest import SEG_SEEDS_11

PAYLOAD = 64
SEGMENT_SIZE = 11 * PAYLOAD - WRAP_PREFIX_SIZE


def _transfer(count):
    entry = ManifestEntry("test.bin", "file", 0, 1700000000000)
    size = count * SEGMENT_SIZE - len(encode_manifest([entry]))
    manifest = encode_manifest([replace(entry, size=size)])
    data = random.Random(42).randbytes(size)
    encoder = SegmentedStreamEncoder(
        manifest + data, entry.path, PAYLOAD, SEGMENT_SIZE, len(manifest),
    )
    return encoder, data


def _frame(encoder, index, seed_position):
    _, data = encoder.iter_segment_frames(
        index, 2, DATA_HEADER_SIZE + PAYLOAD, SEG_SEEDS_11[seed_position],
    )
    return parse_frame_bytes(data, PAYLOAD)


def _start(rx, encoder):
    header = next(encoder.iter_segment_frames(0, 1, DATA_HEADER_SIZE + PAYLOAD))
    rx.feed(parse_frame_bytes(header, PAYLOAD))


def _spill(rx, enc, count=1):
    _start(rx, enc)
    for i in range(MAX_LIVE_DECODERS + count):
        rx.feed(_frame(enc, i, 0))


def test_repair_only_after_24_incomplete_segments(tmp_path):
    enc, data = _transfer(24)
    store = SegmentStore(tmp_path)
    rx = SegmentedReceive(store, progress_due=lambda _: False)
    _start(rx, enc)
    # Omit source chunks 0 and 1. Parity 11 reduces to their XOR.
    for i in range(enc.segment_count):
        for pos in range(2, 12):
            rx.feed(_frame(enc, i, pos))
    assert len(rx.live_segments) == MAX_LIVE_DECODERS
    assert store.find(enc.header.transfer_id).done == frozenset()
    assert rx._cache.saved == 24 - MAX_LIVE_DECODERS
    # A repeated parity seed cannot add a second copy of the equation.
    rx.feed(_frame(enc, 0, 11))
    first = rx._decoders[enc.header.transfer_id, 0]
    assert first.seen_seeds == set(SEG_SEEDS_11[2:12])
    assert len(first.decoder.droplets) == 1
    # One additional source chunk per segment must suffice, even for the oldest.
    for i in range(enc.segment_count):
        events = rx.feed(_frame(enc, i, 0))
    assert [event.kind for event in events] == ["complete"]
    assert events[0].data["sha256"] == hashlib.sha256(data).hexdigest()
    assert (tmp_path / "test.bin").read_bytes() == data
    assert rx._cache.restored == rx._cache.saved
    assert not list((tmp_path / ".partial").iterdir())


@pytest.mark.parametrize("mismatch", ["header", "k", "payload"])
def test_cache_consumes_only_matching_identity_and_geometry(tmp_path, mismatch):
    enc, _ = _transfer(10)
    rx = SegmentedReceive(SegmentStore(tmp_path), progress_due=lambda _: False)
    _spill(rx, enc)
    h = enc.header
    cache = rx._cache
    saved = cache._entries[h.transfer_id, 0]
    assert cache.take(replace(h, transfer_id=0), 0, 11, PAYLOAD) is None
    assert cache.take(h, 1, 11, PAYLOAD) is None
    assert not saved.file.closed
    if mismatch == "header":
        h = replace(h, name="different.bin")
    assert cache.take(h, 0, 11 + (mismatch == "k"), PAYLOAD + (mismatch == "payload")) is None
    assert saved.file.closed
    assert cache.restored == 0


def test_cache_does_not_bypass_the_segment_checksum(tmp_path):
    enc, _ = _transfer(10)
    store = SegmentStore(tmp_path)
    rx = SegmentedReceive(store, progress_due=lambda _: False)
    _start(rx, enc)
    # A bad source row can have a valid cache CRC and still fail segment SHA.
    frame = _frame(enc, 0, 0)
    wrong = frame.payload[:-1] + bytes([frame.payload[-1] ^ 1])
    rx.feed(replace(frame, payload=wrong))
    for i in range(1, MAX_LIVE_DECODERS + 1):
        rx.feed(_frame(enc, i, 0))
    # Conflicting inline metadata cannot consume the parked state either.
    rx.feed(replace(frame, header=replace(enc.header, name="different.bin")))
    assert rx._cache.restored == 0
    for pos in range(1, 11):
        rx.feed(_frame(enc, 0, pos))
    assert rx._cache.restored == 1
    assert not store.find(enc.header.transfer_id).done
    for pos in range(11):
        rx.feed(_frame(enc, 0, pos))
    assert store.find(enc.header.transfer_id).done == {0}
    rx.close()


@pytest.mark.parametrize("error", ["truncated", "corrupt", "closed"])
def test_restore_failure_starts_fresh_and_accepts_retries(tmp_path, error):
    enc, _ = _transfer(10)
    store = SegmentStore(tmp_path)
    rx = SegmentedReceive(store, progress_due=lambda _: False)
    _spill(rx, enc)
    tid = enc.header.transfer_id
    file = rx._cache._entries[tid, 0].file
    if error == "truncated":
        file.truncate(1)
    elif error == "corrupt":
        file.seek(0)
        first = file.read(1)[0]
        file.seek(0)
        file.write(bytes([first ^ 1]))
    else:
        file.close()
    for pos in range(1, 11):
        rx.feed(_frame(enc, 0, pos))
    assert file.closed
    assert rx._cache.restored == 0
    assert not store.find(tid).done
    rx.feed(_frame(enc, 0, 0))
    assert store.find(tid).done == {0}
    rx.close()


@pytest.mark.parametrize("reason", ["reserved_space", "space_query_error", "cannot_create"])
def test_disk_failure_keeps_receiving_in_memory(tmp_path, monkeypatch, reason):
    enc, _ = _transfer(10)
    store = SegmentStore(tmp_path)
    rx = SegmentedReceive(store, progress_due=lambda _: False)

    def unavailable(*args, **kwargs):
        raise OSError("disk unavailable")

    if reason == "reserved_space":
        available = decoder_cache.HEADROOM + enc.header.total_size + PAYLOAD - 1
        monkeypatch.setattr(rx._cache, "_free_space", lambda _: available)
    elif reason == "space_query_error":
        monkeypatch.setattr(rx._cache, "_free_space", unavailable)
    else:
        monkeypatch.setattr(decoder_cache.tempfile, "TemporaryFile", unavailable)
    _spill(rx, enc)
    assert rx._cache.saved == 0
    assert len(rx.live_segments) == MAX_LIVE_DECODERS
    for pos in range(11):
        rx.feed(_frame(enc, 0, pos))
    assert store.find(enc.header.transfer_id).done == {0}


@pytest.mark.parametrize("limit", ["entries", "bytes"])
def test_limits_evict_oldest_and_stop_preserves_verified_data(tmp_path, monkeypatch, limit):
    if limit == "entries":
        monkeypatch.setattr(decoder_cache, "MAX_ENTRIES", 2)
    else:
        monkeypatch.setattr(decoder_cache, "MAX_BYTES", 2 * PAYLOAD)
    enc, _ = _transfer(12)
    store = SegmentStore(tmp_path)
    session = ReceiveSession(segment_store=store)
    rx = session._segmented
    _spill(rx, enc, count=2)
    cache = rx._cache
    tid = enc.header.transfer_id
    first = cache._entries[tid, 0].file
    rx.feed(_frame(enc, 10, 0))
    assert first.closed
    assert list(cache._entries) == [(tid, 1), (tid, 2)]
    # A hit at full capacity must restore the requested oldest entry first.
    for pos in range(1, 11):
        rx.feed(_frame(enc, 1, pos))
    assert store.find(tid).done == {1}
    remaining = list(cache._entries.values())
    assert len(remaining) == 2
    session.close()
    session.close()
    assert all(entry.file.closed for entry in remaining)
    assert not rx.live_segments
    assert store.find(tid).done == {1}
    assert not list((tmp_path / ".partial").glob("decoder-*"))


def test_rs_byte_budget_preserves_the_most_complete_zones(tmp_path, monkeypatch):
    from hdmi_transfer.application.segmented_receive import LiveDecoder
    from hdmi_transfer.core.protocols.reed_solomon import ReedSolomonDecoder

    enc, _ = _transfer(12)
    store = SegmentStore(tmp_path)
    partial = store.open(enc.header)
    cache = store.new_decoder_cache()
    monkeypatch.setattr(decoder_cache, "MAX_BYTES", 6 * PAYLOAD)

    def put(index, masks):
        decoder = ReedSolomonDecoder(11, PAYLOAD, True)
        for seed, mask in enumerate(masks, 1):
            decoder.add_droplet(seed, bytes(PAYLOAD), mask)
        cache.put(partial, index, LiveDecoder(decoder))

    try:
        # Same row count, but only one complete row in the second segment.
        put(0, [65535] * 3)
        put(1, [65535, 1, 1])
        put(2, [65535] * 2)
        assert cache.take(enc.header, 1, 11, PAYLOAD) is None
        # Fitting four new rows would also sacrifice a stronger segment.
        # Reject the entire insertion without losing either existing entry.
        put(3, [65535, 65535, 65535, 1])
        assert cache.take(enc.header, 3, 11, PAYLOAD) is None
        for index in (0, 2):
            assert cache.take(enc.header, index, 11, PAYLOAD) is not None
    finally:
        cache.close()


@pytest.mark.parametrize("count", [75, 140])
def test_rs_repair_keeps_useful_rows_past_the_old_cache_limit(tmp_path, count):
    enc, data = _transfer(count)
    rx = SegmentedReceive(SegmentStore(tmp_path), progress_due=lambda _: False)
    _start(rx, enc)

    def send(index, pos):
        frame = _frame(enc, index, pos)
        return rx.feed(replace(frame, data=replace(frame.data, seed=pos + 1, rs=True, zones=65535)))

    # A full pass leaves one missing row per segment. The old 8 + 64
    # FIFO evicted each next repair target on a sequential sweep.
    for index in range(count):
        for pos in range(1, 11):
            send(index, pos)
    assert len(rx._cache._entries) <= 128
    for index in range(count):
        events = send(index, 0)
    if count == 75:
        assert events and events[-1].kind == "complete"
        assert events[-1].data["sha256"] == hashlib.sha256(data).hexdigest()
    else:
        partial = rx._partials[enc.header.transfer_id]
        assert len(partial.done) == 128 + MAX_LIVE_DECODERS
        rx.close()


@pytest.mark.parametrize("zoned", [True, False])
def test_rs_repair_restores_distinct_rows_from_cache(tmp_path, zoned):
    enc, data = _transfer(24)
    store = SegmentStore(tmp_path)
    rx = SegmentedReceive(store, progress_due=lambda _: False)
    _start(rx, enc)

    def send(index, pos):
        frame = _frame(enc, index, pos)
        # The first eleven Fountain wire seeds are the systematic rows.
        d = replace(frame.data, seed=pos + 1, rs=True, zones=65535 if zoned else None)
        return rx.feed(replace(frame, data=d))

    for i in range(enc.segment_count):
        for pos in range(1, 11):
            send(i, pos)
    assert rx._cache.saved == 24 - MAX_LIVE_DECODERS
    for i in range(enc.segment_count):
        send(i, 1)
        events = send(i, 0)
    assert events[-1].kind == "complete"
    assert events[-1].data["sha256"] == hashlib.sha256(data).hexdigest()
    assert rx._cache.restored > 0
