"""Segmented (v3) receive state machine and its ReceiveSession wiring."""

from __future__ import annotations

import hashlib
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from hdmi_transfer.application import segmented_receive
from hdmi_transfer.application.receive_session import ReceiveSession
from hdmi_transfer.application.segmented_receive import SegmentedReceive
from hdmi_transfer.core.config import PROFILES
from hdmi_transfer.core.file_handling.stream_manifest import (
    ManifestEntry,
    encode_manifest,
)
from hdmi_transfer.core.protocols.segmented import (
    DATA_HEADER_SIZE,
    SegmentedProtocol,
    SegmentedStreamEncoder,
    parse_frame_bytes,
)

PAYLOAD = 64
FRAME_SIZE = DATA_HEADER_SIZE + PAYLOAD
SEG = 256


class FakePartial:
    def __init__(self, header, done=()):
        self.header = header
        self._done = set(done)
        self.written: dict[int, bytes] = {}
        self.finalized = False

    @property
    def done(self):
        return frozenset(self._done)

    def write_segment(self, index, content):
        self.written[index] = content
        self._done.add(index)

    def is_complete(self):
        return len(self._done) == self.header.segment_count

    def next_missing(self):
        return next(
            (i for i in range(self.header.segment_count) if i not in self._done),
            None,
        )

    def finalize(self):
        self.finalized = True
        return SimpleNamespace(
            save_path=f"/out/{self.header.name}", name=self.header.name,
            size=self.header.total_size, sha256="ab" * 32, is_folder=False,
            file_count=1,
        )


class FakeStore:
    def __init__(self, preset_done=None, open_error=None):
        self.partials: dict[int, FakePartial] = {}
        self.opened = []
        self._preset_done = preset_done
        self._open_error = open_error

    def preset(self, header, done):
        self.partials[header.transfer_id] = FakePartial(header, done)

    def open(self, header):
        self.opened.append(header)
        if self._open_error is not None:
            raise self._open_error
        partial = self.partials.get(header.transfer_id)
        if partial is None:
            partial = self.partials[header.transfer_id] = FakePartial(header)
        return partial

    def find(self, transfer_id):
        return self.partials.get(transfer_id)

    def list_complete(self):
        return [p for p in self.partials.values() if p.is_complete() and not p.finalized]


def make_encoder(size=SEG * 3 + 100, seed=1):
    stream = np.random.default_rng(seed).integers(0, 256, size, dtype=np.uint8).tobytes()
    return stream, SegmentedStreamEncoder(stream, "data.bin", PAYLOAD, SEG)


def frames_for(enc, index, count=120, first_seed=1):
    return [
        parse_frame_bytes(raw, PAYLOAD)
        for raw in enc.iter_segment_frames(index, count, FRAME_SIZE, first_seed)
    ]


def always_due(_force):
    return True


def feed_all(rx, frames):
    events = []
    for frame in frames:
        assert frame is not None
        events.extend(rx.feed(frame))
    return events


def kinds(events, kind, state=None):
    return [
        e for e in events
        if e.kind == kind and (state is None or e.data.get("state") == state)
    ]


def test_pending_writes_do_not_advance_resume_and_drain_on_stop():
    from threading import Event

    stream, enc = make_encoder()
    store = FakeStore()
    part = store.open(enc.header)
    started, release = Event(), Event()
    write = part.write_segment

    def slow_write(index, content):
        started.set()
        if not release.wait(3):
            raise TimeoutError("writer stalled")
        write(index, content)

    part.write_segment = slow_write
    rx = SegmentedReceive(store, progress_due=always_due, write_budget=SEG * 4)
    try:
        feed_all(rx, frames_for(enc, 0))
        assert started.wait(1)
        events = feed_all(rx, frames_for(enc, 1))
        events += feed_all(rx, frames_for(enc, 1))
        assert not part.done
        assert rx.write_stats()["pending_segments"] == 2
        progress = kinds(events, "progress")
        assert progress and all(p.data["next_missing_segment"] == 0 for p in progress)
        assert not kinds(events, "complete")
    finally:
        release.set()
        rx.close()
    assert list(part.written) == [0, 1]
    assert b"".join(part.written.values()) == stream[:2 * SEG]
    assert rx.write_stats()["pending_segments"] == 0
    assert not part.finalized


def test_pending_writes_handle_last_frame_and_out_of_order_resume():
    stream, enc = make_encoder()
    store = FakeStore()
    store.preset(enc.header, [1])
    rx = SegmentedReceive(store, progress_due=always_due, write_budget=SEG * 2)
    try:
        events = []
        for i in [3, 0, 2]:
            events.extend(feed_all(rx, frames_for(enc, i)))
        assert len(kinds(events, "complete")) == 1
        part = store.partials[enc.header.transfer_id]
        assert list(part.written) == [3, 0, 2]
        assert part.written[3] == stream[3 * SEG:]
        assert part.finalized
        assert rx.write_stats()["peak_write_bytes"] <= 2 * SEG
    finally:
        rx.close()


def test_pending_write_error_publishes_no_false_completion_and_retries():
    stream, enc = make_encoder()
    store = FakeStore()
    part = store.open(enc.header)
    write = part.write_segment

    def fail_once(index, content):
        part.write_segment = write
        raise OSError("flush failed")

    part.write_segment = fail_once
    rx = SegmentedReceive(store, progress_due=always_due, write_budget=4 * SEG)
    try:
        # No header after the first failed flush until we explicitly retry.
        events = feed_all(rx, frames_for(enc, 0, count=30))
        events += rx.poll_writes(drain=True)
        errors = kinds(events, "status", "error")
        assert len(errors) == 1 and errors[0].data["retrying"]
        assert not kinds(events, "complete")
        assert not part.done
        # Late rows without a new header must not stage a duplicate write.
        skipped = rx.skipped_frames
        feed_all(rx, frames_for(enc, 0, count=30)[1:])
        assert rx.skipped_frames - skipped == 29
        assert not rx.live_segments
        assert rx.write_stats()["pending_segments"] == 1
        for index in range(1, enc.segment_count):
            events += feed_all(rx, frames_for(enc, index, first_seed=121))
        assert len(kinds(events, "complete")) == 1
        assert b"".join(part.written[i] for i in range(enc.segment_count)) == stream
    finally:
        rx.close()


def test_pending_permanent_error_never_publishes_or_restarts():
    _, enc = make_encoder()
    store = FakeStore()
    part = store.open(enc.header)

    def fail(_index, _content):
        raise segmented_receive.PermanentTransferError("full")

    part.write_segment = fail
    rx = SegmentedReceive(store, progress_due=always_due, write_budget=4 * SEG)
    try:
        events = feed_all(rx, frames_for(enc, 0))
        events += rx.poll_writes(drain=True)
        for index in range(enc.segment_count):
            events += feed_all(rx, frames_for(enc, index))
        errors = kinds(events, "status", "error")
        assert len(errors) == 1 and not errors[0].data["retrying"]
        assert not kinds(events, "complete")
        assert not part.done and not part.finalized
        assert rx.write_stats()["pending_segments"] == 0
    finally:
        rx.close()


def test_full_transfer_emits_complete_with_store_result():
    stream, enc = make_encoder()
    store = FakeStore()
    rx = SegmentedReceive(store, progress_due=always_due)
    events = []
    for i in range(enc.segment_count):
        events += feed_all(rx, frames_for(enc, i))

    partial = store.partials[enc.header.transfer_id]
    assert b"".join(partial.written[i] for i in range(enc.segment_count)) == stream
    assert partial.finalized

    receiving = kinds(events, "status", "receiving")
    assert len(receiving) == 1
    r = receiving[0].data
    assert r["protocol"] == "segmented"
    assert r["transfer_id"] == f"{enc.header.transfer_id:016x}"
    assert r["name"] == "data.bin" and r["total_size"] == len(stream)
    assert r["segment_count"] == 4 and r["segments_done"] == 0
    assert r["next_missing_segment"] == 0

    progress = kinds(events, "progress")
    assert progress
    p = progress[-1].data
    for key in ("transfer_id", "name", "total_size", "segment_count",
                "segments_done", "next_missing_segment", "decoded_indices",
                "total_chunks", "current_segment", "current_segment_percent",
                "percent"):
        assert key in p
    assert p["total_chunks"] == 4
    assert p["decoded_indices"] == sorted(p["decoded_indices"])
    assert 0 <= p["current_segment_percent"] <= 100
    assert p["percent"] == round(p["segments_done"] / 4 * 100, 1)

    complete = kinds(events, "complete")
    assert len(complete) == 1
    c = complete[0].data
    assert c["segmented"] is True and c["protocol"] == "segmented"
    assert c["filename"] == "data.bin" and c["size"] == len(stream)
    assert c["sha256"] == "ab" * 32 and c["sha256_ok"] is True
    assert c["save_path"] == "/out/data.bin"
    assert c["is_folder"] is False and c["file_count"] == 1
    assert c["transfer_id"] == f"{enc.header.transfer_id:016x}"
    assert c["percent"] == 100 and c["segments_done"] == c["segment_count"] == 4
    assert c["decoded_indices"] == [0, 1, 2, 3] and c["next_missing_segment"] is None
    assert "duration_s" in c and "speed_mbps" in c
    assert "file_content" not in c


def test_live_speed_counts_only_new_data_on_resume():
    stream, enc = make_encoder(size=SEG * 4)
    store = FakeStore()
    store.preset(enc.header, {0, 1})
    now = 100.0
    rx = SegmentedReceive(store, progress_due=always_due, clock=lambda: now)
    feed_all(rx, frames_for(enc, 0))
    now += 0.5
    progress = kinds(feed_all(rx, frames_for(enc, 2)), "progress")
    assert any(p.data["speed_kbps"] > 0 and p.data["segments_done"] == 2 for p in progress)
    last = progress[-1].data
    assert last["duration_s"] == 0.5
    assert last["segments_done"] == 3
    assert last["speed_kbps"] == SEG / 0.5 / 1024
    now += 3.5
    final = kinds(feed_all(rx, frames_for(enc, 3)), "complete")[0].data
    assert final["duration_s"] == 4
    assert final["speed_kbps"] == round((len(stream) - 2 * SEG) / 4 / 1024, 1)


def test_done_segments_are_skipped_on_resume(monkeypatch):
    _, enc = make_encoder()
    store = FakeStore()
    store.preset(enc.header, {0, 1})
    created = []

    class SpyDecoder(segmented_receive.FountainDecoder):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            created.append(self)

    monkeypatch.setattr(segmented_receive, "FountainDecoder", SpyDecoder)
    rx = SegmentedReceive(store, progress_due=always_due)
    done_frames = frames_for(enc, 0) + frames_for(enc, 1)
    events = feed_all(rx, done_frames)
    assert created == []
    assert rx.skipped_frames == sum(1 for f in done_frames if f.kind == "data")

    events += feed_all(rx, frames_for(enc, 2) + frames_for(enc, 3))
    partial = store.partials[enc.header.transfer_id]
    assert set(partial.written) == {2, 3}
    assert len(created) == 2
    assert kinds(events, "complete")


def test_data_before_header_is_held_then_written():
    stream, enc = make_encoder(size=SEG + 50)  # two segments
    store = FakeStore()
    rx = SegmentedReceive(store, progress_due=always_due)
    data_only = [
        f for i in range(2) for f in frames_for(enc, i) if f.kind == "data"
    ]
    assert feed_all(rx, data_only) == []
    assert store.opened == []

    header = next(f for f in frames_for(enc, 0, count=1) if f.kind == "header")
    events = rx.feed(header)
    partial = store.partials[enc.header.transfer_id]
    assert set(partial.written) == {0, 1}
    assert partial.written[0] + partial.written[1] == stream
    assert kinds(events, "complete")


def test_completed_id_is_ignored():
    _, enc = make_encoder()
    store = FakeStore()
    asked = []

    def is_completed(tid):
        asked.append(tid)
        return True

    rx = SegmentedReceive(store, is_completed=is_completed, progress_due=always_due)
    events = []
    for i in range(enc.segment_count):
        events += feed_all(rx, frames_for(enc, i))
    assert store.opened == []
    assert [e.data["state"] for e in events] == ["already_received"]
    assert events[0].data["transfer_id"] == f"{enc.header.transfer_id:016x}"
    assert events[0].data["name"] == "data.bin"
    assert events[0].data["message"] == "Already received: data.bin"
    assert asked == [enc.header.transfer_id]


def test_receive_again_is_picked_up_without_restarting():
    stream, enc = make_encoder()
    store = FakeStore()
    completed = {enc.header.transfer_id}
    asked = []
    now = [100.0]

    def is_completed(tid):
        asked.append(now[0])
        return tid in completed

    rx = SegmentedReceive(store, is_completed=is_completed, progress_due=always_due,
                          clock=lambda: now[0])
    events = feed_all(rx, frames_for(enc, 0))  # two header frames
    assert [e.data["state"] for e in events] == ["already_received"]
    assert asked == [100.0] and store.opened == []

    completed.clear()  # "Receive again" in the history
    now[0] += 2.0
    events = feed_all(rx, frames_for(enc, 0))
    assert events == [] and store.opened == [] and asked == [100.0]  # re-checked at most every 5 s

    now[0] += 4.0
    for i in range(enc.segment_count):
        events += feed_all(rx, frames_for(enc, i))
    assert len(store.opened) == 1
    partial = store.partials[enc.header.transfer_id]
    assert b"".join(partial.written[i] for i in range(enc.segment_count)) == stream
    assert kinds(events, "complete")


def test_already_received_is_not_announced_twice():
    _, enc = make_encoder()
    now = [0.0]
    rx = SegmentedReceive(FakeStore(), is_completed=lambda _tid: True,
                          progress_due=always_due, clock=lambda: now[0])
    events = feed_all(rx, frames_for(enc, 0))
    now[0] += 10.0
    events += feed_all(rx, frames_for(enc, 1))
    assert [e.data["state"] for e in events] == ["already_received"]


def test_complete_partial_on_disk_is_finalized_on_a_data_frame():
    _, enc = make_encoder()
    store = FakeStore()
    store.preset(enc.header, set(range(enc.segment_count)))
    rx = SegmentedReceive(store, progress_due=always_due)
    data = next(f for f in frames_for(enc, 2) if f.kind == "data")
    events = rx.feed(data)
    assert store.partials[enc.header.transfer_id].finalized
    complete = kinds(events, "complete")
    assert len(complete) == 1 and complete[0].data["transfer_id"] == f"{enc.header.transfer_id:016x}"
    assert store.opened == []
    assert rx.feed(data) == []  # finished: later frames of the id are ignored


def test_complete_partial_on_disk_is_finalized_on_a_header_frame():
    _, enc = make_encoder()
    store = FakeStore()
    store.preset(enc.header, set(range(enc.segment_count)))
    rx = SegmentedReceive(store, progress_due=always_due)
    events = rx.feed(frames_for(enc, 0, count=1)[0])
    assert store.partials[enc.header.transfer_id].finalized
    assert len(kinds(events, "complete")) == 1


def test_finalize_complete_partials_at_start():
    _, done_enc = make_encoder(seed=1)
    _, open_enc = make_encoder(seed=2)
    store = FakeStore()
    store.preset(done_enc.header, set(range(done_enc.segment_count)))
    store.preset(open_enc.header, {0})
    rx = SegmentedReceive(store, progress_due=always_due)
    events = rx.finalize_complete_partials()
    assert [e.kind for e in events] == ["complete"]
    assert events[0].data["transfer_id"] == f"{done_enc.header.transfer_id:016x}"
    assert store.partials[done_enc.header.transfer_id].finalized
    assert not store.partials[open_enc.header.transfer_id].finalized


def test_finalize_complete_partials_reports_a_store_failure():
    class BrokenStore(FakeStore):
        def list_complete(self):
            raise PermissionError(32, "sharing violation")

    rx = SegmentedReceive(BrokenStore(), progress_due=always_due)
    assert rx.finalize_complete_partials() == []


def test_session_finalize_complete_partials_ends_the_session():
    _, enc = make_encoder()
    store = FakeStore()
    store.preset(enc.header, set(range(enc.segment_count)))
    session = ReceiveSession(mode="auto", profile=PROFILES["balanced"], segment_store=store)
    events = session.finalize_complete_partials()
    assert [e.kind for e in events] == ["complete"]
    assert session.finalize_complete_partials() == []
    assert ReceiveSession(mode="auto", profile=PROFILES["balanced"]).finalize_complete_partials() == []


def test_corrupt_segment_resets_decoder(monkeypatch):
    _, enc = make_encoder()
    store = FakeStore()
    created = []

    class SpyDecoder(segmented_receive.FountainDecoder):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            created.append(self)

    monkeypatch.setattr(segmented_receive, "FountainDecoder", SpyDecoder)
    rx = SegmentedReceive(store, progress_due=always_due)

    def corrupt(frame):
        if frame.kind != "data":
            return frame
        payload = bytearray(frame.payload)
        # Byte 0 of every chunk is real data (never padding), so any wrong
        # solution of the droplet system breaks the segment SHA-256.
        payload[0] ^= 0xFF
        return replace(frame, payload=bytes(payload))

    events = feed_all(rx, frames_for(enc, 0))
    before = len(created)
    events += feed_all(rx, [corrupt(f) for f in frames_for(enc, 1, count=300)])
    events += feed_all(rx, frames_for(enc, 2))
    partial = store.partials[enc.header.transfer_id]
    assert set(partial.written) == {0, 2}
    assert len(created) - before > 2  # seg 1 decoded, failed, restarted; seg 2
    assert not kinds(events, "complete")


def _first_data(enc, index, seed=1):
    return next(f for f in frames_for(enc, index, count=2, first_seed=seed) if f.kind == "data")


def test_live_decoders_are_kept_in_a_bounded_lru():
    _, enc = make_encoder(size=SEG * 10)
    tid = enc.header.transfer_id
    rx = SegmentedReceive(FakeStore(), progress_due=always_due)
    rx.feed(frames_for(enc, 0, count=1)[0])  # header
    limit = segmented_receive.MAX_LIVE_DECODERS
    assert limit == 8
    for i in range(limit):
        rx.feed(_first_data(enc, i))
    rx.feed(_first_data(enc, 0, seed=2))  # segment 0 used again: most recent
    rx.feed(_first_data(enc, limit))  # evicts the least recently used: segment 1
    assert rx.live_segments == [(tid, i) for i in [*range(2, limit), 0, limit]]


def _data_frames(enc, index, count, first_seed):
    frames = frames_for(enc, index, count=count + count // 59 + 2, first_seed=first_seed)
    return [f for f in frames if f.kind == "data"][:count]


def test_offline_passes_accumulate_droplets_across_interleaved_segments():
    seg_size = PAYLOAD * 40
    stream = np.random.default_rng(7).integers(0, 256, seg_size * 4 - 100, dtype=np.uint8).tobytes()
    enc = SegmentedStreamEncoder(stream, "data.bin", PAYLOAD, seg_size)
    header = frames_for(enc, 0, count=1)[0]

    def needed(index):
        store = FakeStore()
        rx = SegmentedReceive(store, progress_due=always_due)
        rx.feed(header)
        for n, frame in enumerate(_data_frames(enc, index, 400, 1), start=1):
            rx.feed(frame)
            if index in store.partials[enc.header.transfer_id].written:
                return n
        raise AssertionError("segment never decoded")

    store = FakeStore()
    rx = SegmentedReceive(store, progress_due=always_due)
    events = rx.feed(header)
    per_pass = {i: -(-needed(i) * 6 // 10) for i in range(enc.segment_count)}
    # Pass 1: about 60 % of what each segment needs, segments one after another.
    for i in range(enc.segment_count):
        events += feed_all(rx, _data_frames(enc, i, per_pass[i], 1))
    partial = store.partials[enc.header.transfer_id]
    assert partial.written == {}
    # Pass 2: fresh seeds (pass * target + 1 on the sender), again about 60 %.
    for i in range(enc.segment_count):
        events += feed_all(rx, _data_frames(enc, i, per_pass[i], 10_000 + 1))
    assert b"".join(partial.written[i] for i in range(enc.segment_count)) == stream
    assert kinds(events, "complete")


class NoSpace(segmented_receive.PermanentTransferError):
    pass


def test_permanent_store_error_emits_error_and_ignores_id():
    _, enc = make_encoder()
    store = FakeStore(open_error=NoSpace("need 900 bytes, only 10 available"))
    rx = SegmentedReceive(store, progress_due=always_due)
    events = feed_all(rx, frames_for(enc, 0) + frames_for(enc, 1))
    errors = kinds(events, "status", "error")
    assert len(errors) == 1 and len(events) == 1
    assert "need 900 bytes" in errors[0].data["message"]
    assert errors[0].data["transfer_id"] == f"{enc.header.transfer_id:016x}"
    assert errors[0].data["retrying"] is False
    assert len(store.opened) == 1


def test_manifest_error_is_permanent():
    from hdmi_transfer.core.file_handling.stream_manifest import UnsafePathError

    _, enc = make_encoder()
    store = FakeStore(open_error=UnsafePathError("../evil"))
    rx = SegmentedReceive(store, progress_due=always_due)
    events = feed_all(rx, frames_for(enc, 0) + frames_for(enc, 1))
    assert len(kinds(events, "status", "error")) == 1 and len(store.opened) == 1


def test_real_store_permanent_errors_subclass_the_port_contract():
    from hdmi_transfer.adapters import segment_store

    for exc in (segment_store.TransferMismatchError, segment_store.InsufficientSpaceError,
                segment_store.InvalidTransferHeaderError):
        assert issubclass(exc, segmented_receive.PermanentTransferError)


def test_transient_open_error_retries_on_the_next_header():
    stream, enc = make_encoder()
    store = FakeStore(open_error=PermissionError(32, "sharing violation"))
    rx = SegmentedReceive(store, progress_due=always_due)
    events = feed_all(rx, frames_for(enc, 0, count=60))  # one header frame
    errors = kinds(events, "status", "error")
    assert len(errors) == 1 and errors[0].data["retrying"] is True
    assert "sharing violation" in errors[0].data["message"]

    store._open_error = None  # the lock is gone
    for i in range(enc.segment_count):
        events += feed_all(rx, frames_for(enc, i))
    assert len(store.opened) == 2
    partial = store.partials[enc.header.transfer_id]
    assert b"".join(partial.written[i] for i in range(enc.segment_count)) == stream
    assert kinds(events, "complete")


def test_transient_write_error_drops_the_partial_and_reopens():
    stream, enc = make_encoder()
    store = FakeStore()
    rx = SegmentedReceive(store, progress_due=always_due)
    events = feed_all(rx, frames_for(enc, 0))
    partial = store.partials[enc.header.transfer_id]
    real_write = partial.write_segment
    failures = [1]

    def flaky(index, content):
        if failures[0]:
            failures[0] -= 1
            raise PermissionError(5, "Access is denied")
        real_write(index, content)

    partial.write_segment = flaky
    events += feed_all(rx, frames_for(enc, 1))
    errors = kinds(events, "status", "error")
    assert len(errors) == 1 and errors[0].data["retrying"] is True
    for i in range(1, enc.segment_count):
        events += feed_all(rx, frames_for(enc, i, first_seed=500))
    assert len(store.opened) == 2
    assert b"".join(partial.written[i] for i in range(enc.segment_count)) == stream
    assert kinds(events, "complete")


def test_real_store_end_to_end(tmp_path):
    from hdmi_transfer.adapters.segment_store import SegmentStore

    content = os.urandom(900)
    manifest = encode_manifest([ManifestEntry("hello.bin", "file", len(content), 1_700_000_000_000)])
    stream = manifest + content
    enc = SegmentedStreamEncoder(stream, "hello.bin", PAYLOAD, SEG, manifest_size=len(manifest))
    rx = SegmentedReceive(SegmentStore(tmp_path), progress_due=always_due)
    events = []
    for i in range(enc.segment_count):
        events += feed_all(rx, frames_for(enc, i))
    complete = kinds(events, "complete")
    assert len(complete) == 1
    out = Path(complete[0].data["save_path"])
    assert out == tmp_path / "hello.bin"
    assert out.read_bytes() == content
    assert complete[0].data["sha256"] == hashlib.sha256(content).hexdigest()
    assert not any((tmp_path / ".partial").iterdir())


# -- ReceiveSession wiring ---------------------------------------------------

def _session_grids(profile):
    proto = SegmentedProtocol(profile)
    total = profile.bits_per_frame // 8
    stream = os.urandom(3000)
    enc = SegmentedStreamEncoder(stream, "s.bin", proto.payload_size, 1024)
    bs = profile.block_size
    grids = []
    for i in range(enc.segment_count):
        for raw in enc.iter_segment_frames(i, 40, total):
            img = proto.encode_frame(b"", 0, 0, frame=raw)
            grids.append(np.ascontiguousarray(
                img[bs // 2::bs, bs // 2::bs, :][: profile.rows, : profile.cols],
            ))
    return stream, enc, grids


@pytest.mark.parametrize("mode", ["fountain", "auto"])
def test_session_detects_segmented_in_fountain_and_auto_modes(mode):
    profile = PROFILES["balanced"]
    stream, enc, grids = _session_grids(profile)
    store = FakeStore()
    session = ReceiveSession(mode=mode, profile=profile, segment_store=store)
    events = []
    for grid in grids:
        events += session.feed_sampled_grid(grid)
    assert session.detected_protocol == "segmented"
    complete = kinds(events, "complete")
    assert len(complete) == 1 and complete[0].data["protocol"] == "segmented"
    partial = store.partials[enc.header.transfer_id]
    assert b"".join(partial.written[i] for i in range(enc.segment_count)) == stream
    assert session.feed_sampled_grid(grids[0]) == []  # session completed


def test_session_passes_is_transfer_completed():
    profile = PROFILES["balanced"]
    _, _, grids = _session_grids(profile)
    store = FakeStore()
    session = ReceiveSession(mode="auto", profile=profile, segment_store=store,
                             is_transfer_completed=lambda _id: True)
    events = []
    for grid in grids:
        events += session.feed_sampled_grid(grid)
    assert kinds(events, "status", "already_received")
    assert store.opened == []


def test_session_without_store_ignores_segmented():
    profile = PROFILES["balanced"]
    _, _, grids = _session_grids(profile)
    for mode in ("auto", "fountain"):
        session = ReceiveSession(mode=mode, profile=profile)
        assert all(session.feed_sampled_grid(g) == [] for g in grids)
        assert session.detected_protocol == ("fountain" if mode == "fountain" else None)
        result = SegmentedProtocol(profile).decode_frame(grids[0])
        assert session.feed_frame_result("segmented", result) == []


def test_session_rejects_segmented_in_sequential_mode():
    profile = PROFILES["balanced"]
    _, _, grids = _session_grids(profile)
    session = ReceiveSession(mode="sequential", profile=profile, segment_store=FakeStore())
    result = SegmentedProtocol(profile).decode_frame(grids[0])
    assert result.is_valid
    assert session.feed_frame_result("segmented", result) == []
