"""ReceiverWorker / web / CLI wiring of segmented (v3) receive."""

from __future__ import annotations

import hashlib
import os
import queue
from pathlib import Path

import cv2
import numpy as np
import pytest

import hdmi_transfer.interfaces.web.app_factory as server
from hdmi_transfer.adapters.history_store import HistoryStore
from hdmi_transfer.adapters.receive_worker import ReceiverWorker
from hdmi_transfer.adapters.segment_store import InsufficientSpaceError, SegmentStore
from hdmi_transfer.application.receive_session import ReceiveSession
from hdmi_transfer.application.send_session import SendSession
from hdmi_transfer.core.capture.sampler import sample_frame
from hdmi_transfer.core.config import PROFILES
from hdmi_transfer.core.file_handling.stream_manifest import ManifestEntry, encode_manifest
from hdmi_transfer.core.protocols.segmented import SegmentedProtocol, SegmentedStreamEncoder

PROFILE = PROFILES["balanced"]
SEGMENT_SIZE = 4096
MTIME_MS = 1_700_000_000_000


@pytest.fixture(autouse=True)
def isolate_state(monkeypatch, tmp_path):
    monkeypatch.setenv("HDMI_TRANSFER_STATE_DIR", str(tmp_path / "state"))


def _file_stream(name: str = "hello.bin", size: int = 10_000):
    content = os.urandom(size)
    manifest = encode_manifest([ManifestEntry(name, "file", size, MTIME_MS)])
    return content, manifest + content, len(manifest)


def _segmented_images(stream: bytes, name: str, manifest_size: int, *, frames_per_segment=3,
                      segments=None):
    proto = SegmentedProtocol(PROFILE)
    enc = SegmentedStreamEncoder(stream, name, proto.payload_size, SEGMENT_SIZE,
                                 manifest_size=manifest_size)
    total = PROFILE.bits_per_frame // 8
    images = []
    for index in (range(enc.segment_count) if segments is None else segments):
        for raw in enc.iter_segment_frames(index, frames_per_segment, total):
            images.append(proto.encode_frame(b"", 0, 0, frame=raw))
    return enc, images


class _ListCap:
    """Plays a list of images once, then stops the worker."""

    def __init__(self, images, worker: ReceiverWorker) -> None:
        self._images = list(images)
        self._worker = worker

    def read(self):
        if self._images:
            return True, self._images.pop(0).copy()
        self._worker._stop_event.set()
        return False, None


def _drain(q: queue.Queue) -> list[dict]:
    events = []
    while True:
        try:
            events.append(q.get_nowait())
        except queue.Empty:
            return events


def _worker(tmp_path, **kwargs) -> ReceiverWorker:
    kwargs.setdefault("mode", "fountain")
    return ReceiverWorker(device=0, profile=PROFILE, output_dir=str(tmp_path / "out"), **kwargs)


# -- construction ---------------------------------------------------------------

def test_worker_builds_segment_store_unless_trial(tmp_path):
    worker = _worker(tmp_path)
    assert isinstance(worker._segment_store, SegmentStore)
    assert _worker(tmp_path, trial=True)._segment_store is None
    store = SegmentStore(tmp_path / "elsewhere")
    assert _worker(tmp_path, segment_store=store)._segment_store is store


# -- _finish_file -----------------------------------------------------------------

class _RecordingHistory:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def record_received(self, data):
        self.rows.append(dict(data))


class _RecordingNotifier:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    def notify_complete(self, data):
        self.sent.append(dict(data))


def _segmented_complete(**overrides) -> dict:
    data = {
        "segmented": True, "protocol": "segmented", "filename": "hello.bin", "size": 10,
        "sha256": "ab" * 32, "sha256_ok": True, "save_path": "/out/hello.bin",
        "is_folder": False, "file_count": 1, "transfer_id": "00112233aabbccdd",
        "duration_s": 1.0, "speed_mbps": 0.1,
    }
    data.update(overrides)
    return data


@pytest.mark.parametrize("is_folder", [False, True])
def test_worker_finish_segmented_skips_write_output(tmp_path, monkeypatch, is_folder):
    def fail_write_output(*_args, **_kwargs):
        raise AssertionError("write_output must not run for a segmented transfer")

    monkeypatch.setattr("hdmi_transfer.adapters.receive_worker.write_output", fail_write_output)
    history, notifier = _RecordingHistory(), _RecordingNotifier()
    worker = _worker(tmp_path, history_store=history, notifier=notifier)
    q = worker.subscribe()

    data = worker._finish_file(_segmented_complete(is_folder=is_folder, filename="pack"
                                                   if is_folder else "hello.bin"), None)

    expected_name = "pack" if is_folder else "hello.bin"
    assert worker.completed_identity == (expected_name, 10, "ab" * 32)
    assert data["duplicate"] is False and data["trial"] is False
    assert data["save_path"] == "/out/hello.bin"
    if is_folder:
        assert "download_url" not in data
    else:
        assert data["download_url"] == "/api/receive/download/hello.bin"
    assert [e["type"] for e in _drain(q)] == ["complete"]
    assert history.rows[0]["transfer_id"] == "00112233aabbccdd"
    assert len(notifier.sent) == 1


# -- full receive loop -------------------------------------------------------------

@pytest.mark.parametrize("mode", ["fountain", "auto"])
def test_worker_receives_segmented_file_and_records_history(tmp_path, mode):
    content, stream, manifest_size = _file_stream()
    enc, images = _segmented_images(stream, "hello.bin", manifest_size)
    history = HistoryStore(tmp_path / "history.sqlite3")
    worker = _worker(tmp_path, mode=mode, history_store=history)
    q = worker.subscribe()

    (worker._run_fountain if mode == "fountain" else worker._run_auto)(_ListCap(images, worker))

    events = _drain(q)
    complete = [e["data"] for e in events if e["type"] == "complete"]
    assert len(complete) == 1
    done = complete[0]
    assert done["protocol"] == "segmented" and "file_content" not in done
    assert Path(done["save_path"]).read_bytes() == content
    assert done["download_url"] == f"/api/receive/download/{done['filename']}"
    assert done["sha256"] == hashlib.sha256(content).hexdigest()  # Get-FileHash of the file
    assert history.is_completed_transfer(enc.header.transfer_id)
    assert worker.completed_identity == (done["filename"], done["size"], done["sha256"])
    state = worker.get_runtime_state()
    assert state["state"] == "complete" and state["transfer_id"] == f"{enc.header.transfer_id:016x}"
    assert state["segments_done"] == enc.segment_count and state["percent"] == 100
    assert state["next_missing_segment"] is None
    stats = state["capture_stats"]
    assert stats["read"] == stats["calibration"] + stats["valid"] + stats["invalid"]
    assert stats["ring_dropped"] == 0 and stats["submitted"] > 0
    assert 0 < stats["peak_queue"] <= stats["queue_capacity"]
    assert 0 <= stats["mean_decode_ms"] <= stats["max_decode_ms"]


def test_final_status_replaces_progress_after_missing_first_segment(app_client, tmp_path):
    app, client = app_client
    content, stream, manifest_size = _file_stream(size=2 * SEGMENT_SIZE - 256)
    enc, images = _segmented_images(stream, "late.bin", manifest_size, segments=[1, 0])
    assert enc.segment_count == 2
    worker = _worker(tmp_path)
    app._receiver_worker = worker
    q = worker.subscribe()
    worker._run_fountain(_ListCap(images, worker))

    events = _drain(q)
    progress = [e["data"] for e in events if e["type"] == "progress"]
    assert any(p["segments_done"] == 1 and p["next_missing_segment"] == 0
               and "1 / 2 done" in p["message"] for p in progress)
    completed, = [e["data"] for e in events if e["type"] == "complete"]
    assert Path(completed["save_path"]).read_bytes() == content
    status = client.get("/api/receive/status").get_json()
    assert status["state"] == "complete"
    for snapshot in (status, completed):
        assert snapshot["segments_done"] == snapshot["segment_count"] == 2
        assert snapshot["next_missing_segment"] is None
        assert snapshot["percent"] == snapshot["current_segment_percent"] == 100
        assert snapshot["current_segment"] is None
        assert snapshot["decoded_indices"] == [0, 1]
        assert snapshot["total_chunks"] == 2


def test_worker_publishes_already_received(tmp_path):
    _, stream, manifest_size = _file_stream()
    _, images = _segmented_images(stream, "hello.bin", manifest_size)
    worker = _worker(tmp_path, is_transfer_completed=lambda _id: True)
    q = worker.subscribe()

    worker._run_fountain(_ListCap(images, worker))

    events = _drain(q)
    states = [e["data"].get("state") for e in events if e["type"] == "status"]
    assert states.count("already_received") == 1
    assert not any(e["type"] == "complete" for e in events)
    already = next(e["data"] for e in events if e["data"].get("state") == "already_received")
    assert already["message"] == "Already received: hello.bin"
    partial_root = tmp_path / "out" / ".partial"
    assert not partial_root.exists() or not any(partial_root.iterdir())


class _FlakyStore(SegmentStore):
    """Fails the first open (e.g. not enough space), works afterwards."""

    def __init__(self, path) -> None:
        super().__init__(path)
        self.failures = 1

    def open(self, header):
        if self.failures:
            self.failures -= 1
            raise InsufficientSpaceError(10**12, 10)  # permanent: ignored this session
        return super().open(header)


def test_receive_loop_retry_uses_fresh_session_after_segmented_error(tmp_path):
    content, stream, manifest_size = _file_stream()
    _, images = _segmented_images(stream, "hello.bin", manifest_size)
    store = _FlakyStore(tmp_path / "out")
    worker = _worker(tmp_path, segment_store=store)
    q = worker.subscribe()

    worker._run_fountain(_ListCap(images, worker))
    first = _drain(q)
    assert any(e["data"].get("state") == "error" for e in first if e["type"] == "status")
    assert not any(e["type"] == "complete" for e in first)

    # Re-armed receive (new worker run): a fresh ReceiveSession forgets the failed id.
    worker._stop_event.clear()
    worker._run_fountain(_ListCap(images, worker))
    complete = [e["data"] for e in _drain(q) if e["type"] == "complete"]
    assert len(complete) == 1
    assert Path(complete[0]["save_path"]).read_bytes() == content


def test_worker_still_receives_v2_fountain_with_segment_store(tmp_path):
    src = tmp_path / "v2.bin"
    src.write_bytes(os.urandom(30_000))
    send = SendSession.from_input(input_path=str(src), mode="fountain", profile=PROFILE,
                                  fountain_redundancy=3.0)
    images = [packet.frame for packet in send.iter_frame_packets()]
    worker = _worker(tmp_path)
    q = worker.subscribe()

    worker._run_fountain(_ListCap(images, worker))

    complete = [e["data"] for e in _drain(q) if e["type"] == "complete"]
    assert len(complete) == 1 and complete[0]["protocol"] == "fountain"
    assert Path(complete[0]["save_path"]).read_bytes() == src.read_bytes()


# -- ReceiveSession regression: old formats with a store present -----------------

def _grids(images):
    return [sample_frame(img, PROFILE.rows, PROFILE.cols, PROFILE.block_size) for img in images]


@pytest.mark.parametrize("mode", ["fountain", "auto"])
def test_session_decodes_v2_fountain_with_segment_store(tmp_path, mode):
    src = tmp_path / "v2.bin"
    src.write_bytes(os.urandom(30_000))
    send = SendSession.from_input(input_path=str(src), mode="fountain", profile=PROFILE,
                                  fountain_redundancy=3.0)
    session = ReceiveSession(mode=mode, profile=PROFILE, segment_store=SegmentStore(tmp_path / "o"))
    events = []
    for grid in _grids(packet.frame for packet in send.iter_frame_packets()):
        events += session.feed_sampled_grid(grid)
    complete = [e for e in events if e.kind == "complete"]
    assert session.detected_protocol == "fountain"
    assert len(complete) == 1 and complete[0].data["file_content"] == src.read_bytes()
    assert not (tmp_path / "o" / ".partial").exists()


@pytest.mark.parametrize("mode", ["sequential", "auto"])
def test_session_decodes_sequential_with_segment_store(tmp_path, mode):
    src = tmp_path / "seq.bin"
    src.write_bytes(os.urandom(30_000))
    send = SendSession.from_input(input_path=str(src), mode="sequential", profile=PROFILE)
    session = ReceiveSession(mode=mode, profile=PROFILE, segment_store=SegmentStore(tmp_path / "o"))
    events = []
    for grid in _grids(packet.frame for packet in send.iter_frame_packets()):
        events += session.feed_sampled_grid(grid)
    complete = [e for e in events if e.kind == "complete"]
    assert session.detected_protocol == "sequential"
    assert len(complete) == 1 and complete[0].data["file_content"] == src.read_bytes()


# -- web -------------------------------------------------------------------------------

@pytest.fixture
def app_client(tmp_path):
    app = server.create_app(output_dir=str(tmp_path / "out"), runtime=False)
    return app, app.test_client()


def test_status_exposes_segment_fields(app_client, tmp_path):
    app, client = app_client
    worker = _worker(tmp_path)
    app._receiver_worker = worker
    idle = client.get("/api/receive/status").json
    for key in ("transfer_id", "segment_count", "segments_done", "next_missing_segment",
                "current_segment", "current_segment_percent"):
        assert key in idle and idle[key] is None

    worker._publish("progress", {
        "protocol": "segmented", "transfer_id": "00112233aabbccdd", "name": "hello.bin",
        "total_size": 10, "segment_count": 5, "segments_done": 2, "next_missing_segment": 2,
        "decoded_indices": [0, 1], "total_chunks": 5, "current_segment": 3,
        "current_segment_percent": 40.0, "percent": 40.0, "skipped_frames": 0,
    })
    status = client.get("/api/receive/status").json
    assert status["transfer_id"] == "00112233aabbccdd"
    assert status["segment_count"] == 5
    assert status["segments_done"] == 2
    assert status["next_missing_segment"] == 2
    assert status["current_segment"] == 3
    assert status["current_segment_percent"] == 40.0


class _FakeRegistry:
    def get_backend(self, device_idx):
        return int(cv2.CAP_MSMF)

    def get_device(self, device_idx):
        return {"index": 4, "name": "Card", "backend": int(cv2.CAP_MSMF), "msmf_index": 4}

    def list_devices(self):
        return [self.get_device(4)]


class _FakeCaptureManager:
    def release(self):
        return None

    def wait_until_ready(self, timeout=0.0):
        return False

    def take(self, device):
        return None, None

    def return_capture(self, **kwargs):
        return None


@pytest.mark.parametrize("trial,offline", [(False, False), (True, False), (False, True)])
def test_start_passes_segment_store_and_history_predicate(app_client, monkeypatch, tmp_path,
                                                          trial, offline):
    app, client = app_client
    app._device_registry = _FakeRegistry()
    app._capture_manager = _FakeCaptureManager()
    captured: dict = {}

    class FakeWorker:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def start(self):
            return None

    monkeypatch.setattr("hdmi_transfer.adapters.receive_worker.ReceiverWorker", FakeWorker)
    response = client.post("/api/receive/start", json={
        "device": 4, "trial": trial, "offline_tune": offline, "bpc": 3, "preflight": False,
    })
    assert response.status_code == 200
    if offline:
        assert response.get_json()["offline_tune"] and captured["offline_tune"]
        assert captured["require_preflight"] and captured["profile"].bits_per_channel == 1
    if trial or offline:
        assert captured["segment_store"] is None
    else:
        assert isinstance(captured["segment_store"], SegmentStore)
        assert captured["segment_store"]._output_dir == Path(app.config["OUTPUT_DIR"])
    assert captured["is_transfer_completed"] == app._history_store.is_completed_transfer


# -- CLI ------------------------------------------------------------------------------

def test_cli_session_receives_segmented_file(tmp_path, monkeypatch, capsys):
    from hdmi_transfer.interfaces.cli import receive as cli

    monkeypatch.setenv("HDMI_EXFIL_RECEIVER_PREVIEW", "0")
    content, stream, manifest_size = _file_stream()
    _, images = _segmented_images(stream, "hello.bin", manifest_size)

    class Cap:
        def read(self):
            if not images:
                raise AssertionError("receive loop did not complete")
            return True, images.pop(0)

    cli._receive_with_session(Cap(), str(tmp_path / "out"), PROFILE, mode="fountain")

    assert (tmp_path / "out" / "hello.bin").read_bytes() == content
    out = capsys.readouterr().out
    assert "SHA-256 verified OK." in out and "Saved to" in out


def test_cli_worker_gets_store_and_history_predicate(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from hdmi_transfer.interfaces.cli import receive as cli

    captured: dict = {}

    class FakeWorker:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def subscribe(self):
            q = queue.Queue()
            q.put({"type": "stopped", "data": {"message": "done"}})
            return q

        def start(self):
            return None

        def stop(self):
            return None

        def is_alive(self):
            return False

    monkeypatch.setattr("hdmi_transfer.adapters.receive_worker.ReceiverWorker", FakeWorker)
    resolved = SimpleNamespace(open_source=0, backend=None, fallback_targets=(), device_name="x")
    cli._run_receiver_worker(resolved_source=resolved, mode="fountain",
                             output=str(tmp_path / "out"), profile=PROFILE)
    assert isinstance(captured["segment_store"], SegmentStore)
    assert captured["segment_store"]._output_dir == tmp_path / "out"
    assert captured["is_transfer_completed"].__self__.__class__ is HistoryStore


# -- a partial fully received before the receiver stopped ------------------------

def _fully_received_partial(tmp_path):
    """Every segment written and acknowledged, then the receiver stopped before finalize."""
    content, stream, manifest_size = _file_stream()
    proto = SegmentedProtocol(PROFILE)
    enc = SegmentedStreamEncoder(stream, "hello.bin", proto.payload_size, SEGMENT_SIZE,
                                 manifest_size=manifest_size)
    store = SegmentStore(tmp_path / "out")
    partial = store.open(enc.header)
    for i in range(enc.segment_count):
        partial.write_segment(i, stream[i * SEGMENT_SIZE:(i + 1) * SEGMENT_SIZE])
    assert partial.is_complete()
    return content, stream, enc


def test_worker_start_finalizes_a_complete_partial(tmp_path, monkeypatch):
    content, _, enc = _fully_received_partial(tmp_path)

    def no_device(*_args, **_kwargs):
        raise AssertionError("finishing a received partial needs no capture device")

    monkeypatch.setattr("hdmi_transfer.adapters.receive_worker.CaptureSource", no_device)
    history = HistoryStore()
    worker = _worker(tmp_path, mode="auto", history_store=history,
                     is_transfer_completed=history.is_completed_transfer)
    q = worker.subscribe()
    worker.run()

    complete = [e["data"] for e in _drain(q) if e["type"] == "complete"]
    assert len(complete) == 1
    assert Path(complete[0]["save_path"]).read_bytes() == content
    assert history.is_completed_transfer(enc.header.transfer_id)
    state = worker.get_runtime_state()
    assert state["state"] == "complete"
    assert state["transfer_id"] == f"{enc.header.transfer_id:016x}"
    assert state["percent"] == 100 and state["segments_done"] == enc.segment_count
    assert state["segment_count"] == enc.segment_count and state["next_missing_segment"] is None
    assert SegmentStore(tmp_path / "out").list() == []


@pytest.mark.parametrize("mode", ["sequential"])
def test_worker_start_leaves_partials_alone_in_sequential_mode(tmp_path, monkeypatch, mode):
    _fully_received_partial(tmp_path)

    class Opened(Exception):
        pass

    def device(*_args, **_kwargs):
        raise Opened()

    monkeypatch.setattr("hdmi_transfer.adapters.receive_worker.CaptureSource", device)
    worker = _worker(tmp_path, mode=mode)
    worker.run()
    assert len(SegmentStore(tmp_path / "out").list()) == 1


def test_restart_then_linked_header_frames_finalize(tmp_path):
    """Receiver stopped after the last segment write, restarted: the transfer
    lookup reports nothing missing, the linked sender sends header frames only,
    and the receiver finishes the transfer."""
    content, stream, enc = _fully_received_partial(tmp_path)
    hex_id = f"{enc.header.transfer_id:016x}"
    app = server.create_app(output_dir=str(tmp_path / "out"), runtime=False)
    detail = app.test_client().get(f"/api/receive/transfers/{hex_id}").get_json()
    assert detail["missing_segments"] == [] and detail["next_missing_segment"] is None

    history = HistoryStore()
    worker = _worker(tmp_path, history_store=history,
                     is_transfer_completed=history.is_completed_transfer)
    q = worker.subscribe()
    _, images = _segmented_images(stream, "hello.bin", enc.header.manifest_size,
                                  frames_per_segment=1, segments=[0, 0, 0])
    worker._run_fountain(_ListCap(images, worker))

    complete = [e["data"] for e in _drain(q) if e["type"] == "complete"]
    assert len(complete) == 1
    assert Path(complete[0]["save_path"]).read_bytes() == content
    assert history.is_completed_transfer(enc.header.transfer_id)
    assert app.test_client().get(f"/api/receive/transfers/{hex_id}").status_code == 404


def test_segment_trial_verifies_and_discards_without_history(tmp_path):
    content, stream, manifest_size = _file_stream()
    enc, images = _segmented_images(stream, "hello.bin", manifest_size)
    history = HistoryStore(tmp_path / "history.sqlite3")
    tid = f"{enc.header.transfer_id:016x}"
    worker = _worker(tmp_path, trial=True, trial_transfer_id=tid, history_store=history)
    # Frames from a previous run must never confirm the current trial.
    stale_enc, stale = _segmented_images(os.urandom(len(stream)), "other.bin", manifest_size)
    assert stale_enc.header.transfer_id != enc.header.transfer_id
    worker._run_fountain(_ListCap(stale + images, worker))
    result = worker.get_runtime_state()
    assert result["state"] == "complete"
    assert result["trial"] and result["sha256_ok"]
    assert result["sha256"] == hashlib.sha256(content).hexdigest()
    assert result["transfer_id"] == tid and result["size"] == len(content)
    projection = result["trial_projection"]
    assert projection["chunks"] == 2770  # balanced test fixture uses 1 bpc
    assert projection["chunks"] <= projection["last_seed"] <= 1.5 * projection["chunks"]
    assert len(result["trial_segments"]) == enc.segment_count
    assert all(r["last_seed"] >= r["unique"] >= r["chunks"] for r in result["trial_segments"])
    assert "download_url" not in result and "save_path" not in result
    assert not (tmp_path / "out").exists()
    assert not history.is_completed_transfer(enc.header.transfer_id)


def test_trial_end_does_not_stop_a_replacement_or_pause_auto_receive(app_client, monkeypatch):
    app, client = app_client
    app._device_registry = _FakeRegistry()
    app._capture_manager = _FakeCaptureManager()
    started = []
    stopped = []

    class FakeWorker:
        def __init__(self, **options):
            self.trial_transfer_id = options["trial_transfer_id"]

        def start(self):
            started.append(self.trial_transfer_id)

        def stop(self, reason):
            stopped.append(reason)

    monkeypatch.setattr("hdmi_transfer.adapters.receive_worker.ReceiverWorker", FakeWorker)
    tid = "aa1234567890cdef"
    body = {"device": 4, "trial": True, "trial_transfer_id": tid, "mode": "fountain"}
    assert client.post("/api/receive/start", json={**body, "trial": False}).status_code == 400
    assert client.post("/api/receive/start", json={**body, "trial_transfer_id": "bad"}).status_code == 400
    assert client.post("/api/receive/start", json=body).status_code == 200
    assert started == [tid]
    client.post("/api/receive/trial/end", json={"trial_transfer_id": "a" * 16})
    assert not stopped
    client.post("/api/receive/trial/end", json={"trial_transfer_id": tid})
    assert stopped == ["replaced"]
    assert not app._auto_receive.status()["paused"]


@pytest.mark.parametrize("corrupt_hash", [False, True])
@pytest.mark.parametrize("grid,bpc", [
    ("balanced", 2), ("hd6", 2), ("hd4", 2), ("hd2", 4), ("hd1", 4), ("hd1", 5),
])
def test_offline_tune_capture_falls_back_after_unreadable_pass(
    app_client, monkeypatch, tmp_path, corrupt_hash, grid, bpc,
):
    import json
    import zlib
    from dataclasses import replace
    from hdmi_transfer.adapters.offline_tuning import CONTROL_MAGIC, TRIAL_MAGIC
    from hdmi_transfer.application.preflight import build_calibration_frame
    from hdmi_transfer.core.protocols.segmented import (
        DATA_HEADER_PRE_CRC, HEADER_FRAME_PRE_CRC, encode_header_frame_bytes, parse_frame_bytes,
    )

    app, client = app_client
    app._device_registry = _FakeRegistry()
    app._capture_manager = _FakeCaptureManager()
    monkeypatch.setattr(ReceiverWorker, "start", lambda self: None)
    pc = app._profile_store.create({"name": "Office", "bpc": 3, "device_index": 4})
    history = _RecordingHistory()
    app._history_store = history
    history.is_completed_transfer = lambda _: False
    # Settings supplies the sender PC id alone, Receive also passes the selected device.
    settings = {"profile_id": pc["id"], "offline_tune": True}
    if grid == "hd1":
        settings.update(only_if_idle=True, force_recalibration=True, preflight=True)
    else:
        settings.update(device=4, profile="balanced")
    response = client.post("/api/receive/start", json=settings)
    assert response.status_code == 200
    assert response.get_json()["offline_tune"] is True
    worker = app._receiver_worker
    assert worker.get_runtime_state()["sender_profile_id"] == pc["id"]
    control = SegmentedProtocol(PROFILE)
    data_profile = replace(PROFILES[grid], bits_per_channel=bpc)
    proto = SegmentedProtocol(data_profile)
    _, _, prefix = _file_stream()
    content, stream, prefix = _file_stream(size=2 * SEGMENT_SIZE - prefix)
    enc = SegmentedStreamEncoder(stream, "hello.bin", proto.payload_size, SEGMENT_SIZE,
                                 manifest_size=prefix)
    digest = "0" * 64 if corrupt_hash else hashlib.sha256(content).hexdigest()

    def tagged(frame, tag, offset, protocol):
        buf = bytearray(frame)
        buf[:2] = tag.to_bytes(2, "big")
        covered = buf[:offset]
        if tag == TRIAL_MAGIC:
            covered += buf[offset + 4:]
        buf[offset:offset + 4] = zlib.crc32(covered).to_bytes(4, "big")
        assert parse_frame_bytes(buf, protocol.payload_size) is None
        return protocol.encode_frame(b"", 0, 0, frame=bytes(buf))

    def marker(index, **info):
        name = json.dumps(dict(run="abcdef0123456789", index=index, count=2, **info))
        raw = encode_header_frame_bytes(replace(enc.header, name=name), PROFILE.bits_per_frame // 8)
        return tagged(raw, CONTROL_MAGIC, HEADER_FRAME_PRE_CRC + len(name), control)

    images = [build_calibration_frame(PROFILE, i) for i in range(3)]
    first = marker(0, bpc=3, fps=30, hash=digest)
    # Older senders omit the grid and always use the control profile.
    opts = {} if grid == "balanced" else {"profile": grid}
    inline = grid == "hd1"
    if inline:
        opts["inline"] = True
    second = marker(1, bpc=bpc, fps=30, hash=digest, **opts)
    images.extend([first, second])
    for part in range(2):
        images.extend([second, first])  # Repeated or stale control frames must not reset the pass.
        if inline:
            import struct

            from hdmi_transfer.core.protocols.segmented import wrap_segment
            from hdmi_transfer.domain.protocol_manifest import (
                SEG_INLINE_FMT,
                SEG_KIND_INLINE,
            )

            # The control marker has a JSON name, but the actual inline
            # frame carries the filename used by the browser sender.
            h = enc.header
            name = b"tuning.bin"
            head = struct.pack(SEG_INLINE_FMT, TRIAL_MAGIC, SEG_KIND_INLINE, h.transfer_id,
                               h.total_size, h.manifest_size, h.segment_size, h.segment_count,
                               len(name), part, 1, 1) + name
            body = wrap_segment(stream[part * SEGMENT_SIZE:(part + 1) * SEGMENT_SIZE])
            raw = (head + bytes(4) + body).ljust(data_profile.bits_per_frame // 8, b"\0")
            images.append(tagged(raw, TRIAL_MAGIC, len(head), proto))
        else:
            for raw in list(enc.iter_segment_frames(part, 3, data_profile.bits_per_frame // 8))[1:]:
                images.append(tagged(raw, TRIAL_MAGIC, DATA_HEADER_PRE_CRC, proto))
    images.append(marker(2, elapsed=[1000, 1000]))
    assert worker._receive_from(_ListCap(images, worker))
    status = worker.get_runtime_state()
    assert status["state"] == "tuned"
    assert [row["ok"] for row in status["tuning_json"]] == [False, not corrupt_hash]
    saved = app._profile_store.get(pc["id"])
    if corrupt_hash:
        assert status["best"] is None
        assert saved == pc
    else:
        assert status["best"]["bpc"] == bpc and status["best"]["segments"] == 2
        assert status["profile_saved"] and saved["bpc"] == bpc and saved["fps"] == 30
        if grid == "hd1":
            assert saved["redundancy_pct"] >= (50 if bpc == 5 else 40)
        assert saved["profile"] == status["best"]["profile"] == grid
        assert status["best"]["block_size"] == data_profile.block_size
        assert saved["redundancy_pct"] == status["best"]["redundancy_pct"]
        assert saved["tuning_json"] == status["tuning_json"]
    assert worker._segment_store is None and not history.rows
    assert not list((tmp_path / "out").rglob("*"))


def test_offline_confirmation_requires_two_intact_passes_and_uses_worst_rate():
    import json
    from types import SimpleNamespace

    from hdmi_transfer.adapters.offline_tuning import OfflineTuning
    from hdmi_transfer.core.protocols.segmented import SegmentedFrame, TransferHeader

    def trial(last_seed):
        return SimpleNamespace(
            header=SimpleNamespace(total_size=(96 << 20) + 32, manifest_size=32),
            samples=[{"chunks": 9, "last_seed": last_seed}] * 3,
            project_full_segment=lambda: {"chunks": 9, "last_seed": 9},
        )

    def sweep(first, second, times, *, lost=()):
        tune = OfflineTuning()
        for index, bpc, fps, confirm, sample in (
            (0, 5, 60, True, first), (1, 5, 30, False, trial(9)), (10, 5, 60, True, second),
        ):
            if sample == "missing":
                continue
            name = json.dumps({
                "run": "0000000000000001", "count": 11, "index": index,
                "bpc": bpc, "fps": fps, "profile": "hd1", "inline": True,
                "hash": "a" * 64, "confirm": confirm,
            })
            header = TransferHeader(index + 1, 96 << 20, 32, 32 << 20, 3, name)
            marker = SegmentedFrame("header", None, header, b"")
            assert tune._control(marker, 0)["state"] == "tuning"
            if sample:
                tune._verified[index] = sample
                if confirm:
                    tune._confirm[index] = {(i, j) for i in range(2) for j in range(1, 16)}
                    if index == 10:
                        tune._confirm[index].difference_update((1, j) for j in lost)
        return tune._finish([times[0], 2000] + [0] * 8 + [times[1]])

    for a, b in [(None, trial(9)), (trial(9), None), ("missing", trial(9)), (trial(9), "missing")]:
        result = sweep(a, b, [800, 900])
        assert result["best"]["fps"] == 30
        assert not next(r for r in result["tuning_json"] if r["fps"] == 60)["ok"]
    result = sweep(trial(9), trial(13), [1200, 900])
    best = result["best"]
    assert len(result["tuning_json"]) == 2
    assert best["segments"] == 6 and best["fps"] == 60
    assert best["redundancy_pct"] == 55
    assert best["observed_frames"] == best["expected_frames"] == 60
    assert best["kbps"] == 81920
    assert best["estimated_kbps"] == round(81920 * 15 / 14, 1)
    assert sweep(trial(9), trial(9), [800, 3000])["best"]["fps"] == 30
    assert sweep(trial(9), trial(9), [800, 0])["best"]["fps"] == 30

    # Missing positions 1, 2 and 4 can decode at 14 frames, but losing one
    # more specific row would fail. At 60% the 15th frame adds enough rank.
    raised = sweep(trial(9), trial(13), [900, 900], lost=(1, 2, 4))
    assert raised["best"]["redundancy_pct"] == 60
    assert raised["best"]["estimated_kbps"] == raised["best"]["kbps"]
    rejected = sweep(trial(9), trial(13), [900, 900], lost=(1, 2, 4, 15))
    assert rejected["best"]["fps"] == 30
    assert rejected["tuning_json"][0]["reason"] == "low margin"


@pytest.mark.parametrize("budget,first_kept", [(32, 5), (384, 1)])
def test_dense_capture_keeps_detection_frame_outside_prefetch_ring(tmp_path, monkeypatch, budget, first_kept):
    monkeypatch.setenv("HDMI_TRANSFER_QUEUE_MIB", str(budget))
    import threading
    from dataclasses import replace

    worker = _worker(tmp_path)
    worker._profile = replace(PROFILES["hd1"], bits_per_channel=5)
    ready = threading.Event()
    reads = []

    class Camera:
        can_prefetch = True

        def read(self):
            if len(reads) == 8:
                ready.set()
                return False, None
            reads.append(threading.current_thread())
            return True, len(reads)

    def consume(source, session, pipeline):
        assert ready.wait(2)
        expected = [0, *range(first_kept, 9)]
        assert [source.read() for _ in expected] == [(True, i) for i in expected]
        assert source.dropped_frames == first_kept - 1
        return len(expected)

    monkeypatch.setattr(worker, "_capture_fountain", consume)
    worker._run_fountain(Camera(), first_frame=0)
    assert len(set(reads)) == 1
    assert reads[0] is not threading.current_thread()
    assert not reads[0].is_alive()


def test_offline_rank_accounts_for_lost_frames_without_changing_reported_rates():
    from hdmi_transfer.adapters.offline_tuning import OfflineTuning

    # Both profiles verified twice, but the faster pair needed much more of
    # its parity. A clean faster pair should still win on a different link.
    fast = {"estimated_kbps": 110986, "observed_frames": 53, "expected_frames": 60}
    slower = {"estimated_kbps": 105643.4, "observed_frames": 75, "expected_frames": 76}
    assert OfflineTuning._rank(slower) > OfflineTuning._rank(fast)
    assert fast["estimated_kbps"] == 110986
    fast["observed_frames"] = 60
    assert OfflineTuning._rank(fast) > OfflineTuning._rank(slower)
    assert OfflineTuning._rank({"estimated_kbps": 95000}) == 95000


def test_offline_confirmation_counts_distinct_tail_positions_but_excludes_final_segment(monkeypatch):
    from types import SimpleNamespace

    import hdmi_transfer.adapters.offline_tuning as tuning
    from hdmi_transfer.adapters.trial_segments import TrialSegments, trial_seed
    from hdmi_transfer.core.protocols.segmented import (
        DataFrameHeader,
        SegmentedFrame,
        TransferHeader,
    )

    sweep = tuning.OfflineTuning()
    sweep._store = TrialSegments(42).open(TransferHeader(42, 300, 10, 100, 3, "tuning.bin"))
    sweep._store.samples.append({"chunks": 9, "last_seed": 9, "unique": 9})
    sweep._session = SimpleNamespace(feed=lambda frame: [])
    sweep._k, sweep._target, sweep.bpc = 9, 15, 5
    sweep.index = 0
    sweep._confirm[0] = set()
    grid = np.zeros((2, 8, 3), dtype=np.uint8)
    frames = iter(
        SegmentedFrame("data", DataFrameHeader(42, idx, 3, 100, trial_seed(9, pos), 9), None, b"a")
        for idx, pos in [(0, 14), (0, 14), (0, 16), (1, 14), (2, 3)]
    )
    monkeypatch.setattr(tuning, "parse_frame_bytes", lambda *args, **kwargs: next(frames))
    for _ in range(5):
        sweep.feed(grid)
    assert sweep._confirm[0] == {(0, 14), (1, 14)}


def test_paired_trial_accepts_second_segment_first_and_checks_file_in_order():
    import hashlib

    from hdmi_transfer.adapters.trial_segments import TrialSegments
    from hdmi_transfer.core.protocols.segmented import TransferHeader

    store = TrialSegments(42).open(TransferHeader(42, 300, 10, 100, 3, "tuning.bin"))
    store.paired = True
    store._seeds = {i: {1} for i in range(3)}
    store._chunks = {i: 1 for i in range(3)}
    store.write_segment(1, b"b" * 100)
    assert store.done == {1} and store.next_missing() == 0
    store.write_segment(0, b"a" * 100)
    assert store.done == {0, 1}
    store.write_segment(2, b"c" * 100)
    assert store.finalize().sha256 == hashlib.sha256(b"a" * 90 + b"b" * 100 + b"c" * 100).hexdigest()


def test_offline_rs_confirmation_uses_distinct_rows_and_protects_one_more_loss():
    import json
    from types import SimpleNamespace

    from hdmi_transfer.adapters.offline_tuning import OfflineTuning
    from hdmi_transfer.core.protocols.segmented import SegmentedFrame, TransferHeader

    def result(available, *, fps=60, mixed=False, switch_layout=False, paired=False):
        tune = OfflineTuning()
        for index in (0, 1):
            if index == 1 and switch_layout:
                mixed = not mixed
            name = json.dumps({
                "run": "0000000000000001", "count": 2, "index": index,
                "bpc": 5, "fps": fps, "profile": "hd1", "inline": True,
                "hash": "a" * 64, "confirm": True, "codec": "zones", "mixed": mixed,
                "aligned": paired, "interleave": 2 if paired else 1,
            })
            size = 8 * (3888000 - 47 - len("tuning.bin") - 64) - 36 if paired else 32 << 20
            header = TransferHeader(index + 1, size * 3, 32, size, 3, name)
            assert tune._control(SegmentedFrame("header", None, header, b""), 0)
            k = 8 if paired else 10 if mixed else 9
            assert tune._k == k
            tune._verified[index] = SimpleNamespace(
                header=header, samples=[{"chunks": k, "last_seed": k}] * 3,
                project_full_segment=lambda chunks=k: {"chunks": chunks, "last_seed": chunks},
            )
            tune._confirm[index] = {(i, j) for i in range(2) for j in range(1, available + 1)}
        return tune._finish([1000, 1000])["best"]

    assert result(9) is None
    best = result(10)
    assert best["codec"] == "zones" and best["redundancy_pct"] == 35
    assert result(11, fps=30)["redundancy_pct"] == 20
    assert result(10, fps=30)["redundancy_pct"] > 25
    assert result(12, fps=30, mixed=True)["redundancy_pct"] == 20
    assert result(12, fps=60, mixed=True)["mixed"] is True
    assert result(12, fps=60, mixed=True)["redundancy_pct"] == 35
    # Neither layout can confirm the other, even with ample frames.
    assert result(14, fps=30, switch_layout=True) is None
    paired = result(12, paired=True)
    assert paired["interleave"] == 2 and paired["aligned"]
    assert paired["redundancy_pct"] == 40
