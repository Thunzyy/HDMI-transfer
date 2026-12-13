from __future__ import annotations

from dataclasses import replace

import cv2
import numpy as np
import pytest

from hdmi_transfer.core.config import FRAME_TYPE_DATA, FRAME_TYPE_START, PROFILES
from hdmi_transfer.core.protocols.base import FrameResult
from hdmi_transfer.adapters.receive_worker import (
    ReceiverWorker,
    _CaptureFallbackRequested,
)


@pytest.fixture(autouse=True)
def isolate_calibration_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("HDMI_TRANSFER_STATE_DIR", str(tmp_path / "state"))
    # These tests inject decoded FrameResults over blank capture frames to
    # exercise orchestration. Real image/pattern checks live in
    # test_receiver_calibration.py and test_preflight.py.
    monkeypatch.setattr("hdmi_transfer.adapters.receive_worker.is_calibration_frame_valid",
                        lambda *args: True)


class _FakeCap:
    def __init__(self, frame: np.ndarray) -> None:
        self._frame = frame

    def read(self) -> tuple[bool, np.ndarray]:
        return True, self._frame.copy()


class _IdleCaptureSource:
    def __init__(self, source, width, height, fps, backend=None, **kwargs) -> None:
        self.actual_width = width
        self.actual_height = height
        self.actual_fps = float(fps)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def detach(self):
        return None


def test_reassemble_sequential_data_preserves_partial_last_chunk() -> None:
    from hdmi_transfer.application.receive_session import ReceiveSession

    profile = replace(PROFILES["balanced"], bits_per_channel=1)
    session = ReceiveSession(mode="sequential", profile=profile)
    bpf = profile.seq_bytes_per_frame
    session.feed_frame_result("sequential", FrameResult(
        data=b"A" * bpf, frame_type=FRAME_TYPE_DATA, frame_index=0,
        total_frames=2, is_valid=True,
    ))
    session.feed_frame_result("sequential", FrameResult(
        data=b"tail", frame_type=FRAME_TYPE_DATA, frame_index=1,
        total_frames=2, is_valid=True,
    ))
    complete = session.finalize_partial()
    assert complete.data["missing_frames"] == []
    assert complete.data["file_content"] == (b"A" * bpf) + b"tail"


def test_sequential_finalizes_after_wrap_without_end_frame(
    tmp_path,
    monkeypatch,
) -> None:
    profile = replace(PROFILES["balanced"], bits_per_channel=1)
    worker = ReceiverWorker(device=0, profile=profile, mode="sequential")
    worker._output_dir = str(tmp_path)
    frame = np.zeros((profile.height, profile.width, 3), dtype=np.uint8)
    cap = _FakeCap(frame)
    events: list[dict] = []

    results = iter([
        FrameResult(
            data=b"A" * 8,
            frame_type=FRAME_TYPE_DATA,
            frame_index=0,
            total_frames=2,
            is_valid=True,
        ),
        FrameResult(
            data=b"B" * 4,
            frame_type=FRAME_TYPE_DATA,
            frame_index=1,
            total_frames=2,
            is_valid=True,
        ),
        FrameResult(
            data=b"A" * 8,
            frame_type=FRAME_TYPE_DATA,
            frame_index=0,
            total_frames=2,
            is_valid=True,
        ),
    ])

    worker._publish = lambda event_type, data: events.append({"type": event_type, "data": data})
    saved: dict[str, object] = {}

    def fake_write_output(file_content: bytes, filename: str, output_dir: str) -> str:
        saved.update({
            "file_content": file_content,
            "filename": filename,
            "output_dir": output_dir,
        })
        return str(tmp_path / filename)

    monkeypatch.setattr("hdmi_transfer.adapters.receive_worker.write_output", fake_write_output)

    def fake_decode(frame, profile, decode_frame, geometry_candidates, geometry_cursor):
        try:
            return next(results), geometry_cursor, worker._sampling
        except StopIteration:
            worker._stop_event.set()
            return None, geometry_cursor, None

    worker._decode_with_sampling_fallbacks = fake_decode  # type: ignore[method-assign]

    worker._run_sequential(cap)

    complete = next(event for event in events if event["type"] == "complete")

    assert complete["data"]["total_chunks"] == 2
    assert complete["data"]["frames_captured"] == 3
    assert complete["data"]["bytes_received"] == 12
    assert complete["data"]["start_seen"] is False
    assert complete["data"]["end_seen"] is False
    assert complete["data"]["pass_count"] == 1
    assert complete["data"]["missing_frames"] == []
    assert complete["data"]["save_path"] == str(tmp_path / saved["filename"])
    assert saved["file_content"] == (b"A" * 8) + (b"B" * 4)
    assert saved["output_dir"] == str(tmp_path)


def test_worker_retries_alternate_capture_target_when_runtime_fallback_requested(
    monkeypatch,
) -> None:
    profile = replace(PROFILES["balanced"], bits_per_channel=1)
    worker = ReceiverWorker(
        device=1,
        profile=profile,
        mode="sequential",
        backend=int(cv2.CAP_DSHOW),
        fallback_targets=[(0, int(cv2.CAP_MSMF))],
    )

    open_attempts: list[tuple[int, int | None]] = []
    events: list[tuple[str, dict]] = []
    attempts = {"count": 0}

    class FakeCaptureSource(_IdleCaptureSource):
        def __init__(self, source, width, height, fps, backend=None, **kwargs) -> None:
            open_attempts.append((source, backend))
            super().__init__(source, width, height, fps, backend=backend, **kwargs)

    def fake_run_sequential(cap) -> None:
        attempts["count"] += 1
        if attempts["count"] == 1:
            worker._request_capture_fallback("retry")
        worker._publish("complete", {"filename": "ok.bin"})

    monkeypatch.setattr("hdmi_transfer.adapters.receive_worker.CaptureSource", FakeCaptureSource)
    monkeypatch.setattr(worker, "_run_sequential", fake_run_sequential)
    original_publish = worker._publish

    def capture_publish(event_type, data):
        events.append((event_type, data))
        original_publish(event_type, data)

    worker._publish = capture_publish  # type: ignore[method-assign]

    worker.run()

    assert open_attempts == [
        (1, int(cv2.CAP_DSHOW)),
        (0, int(cv2.CAP_MSMF)),
    ]
    assert any(
        event_type == "status" and data.get("state") == "fallback"
        for event_type, data in events
    )
    assert events[-1] == ("complete", {"filename": "ok.bin"})


def test_worker_waits_for_preflight_before_receive_loop(monkeypatch) -> None:
    from hdmi_transfer.application.preflight import build_preflight_start_payload

    profile = replace(PROFILES["balanced"], bits_per_channel=1)
    worker = ReceiverWorker(
        device=0,
        profile=profile,
        mode="sequential",
        require_preflight=True,
    )
    cap = _FakeCap(np.zeros((profile.height, profile.width, 3), dtype=np.uint8))
    events: list[tuple[str, dict]] = []

    results = iter([
        FrameResult(
            data=b"\x00",
            frame_type=FRAME_TYPE_DATA,
            frame_index=0,
            total_frames=1,
            is_valid=False,
        ),
        *[FrameResult(
            data=build_preflight_start_payload(), frame_type=FRAME_TYPE_START,
            frame_index=i, total_frames=1, is_valid=True,
        ) for i in range(3)],
    ])

    original_publish = worker._publish

    def capture_publish(event_type, data):
        events.append((event_type, data))
        original_publish(event_type, data)

    worker._publish = capture_publish  # type: ignore[method-assign]

    def fake_decode(frame, profile, decode_frame, geometry_candidates, geometry_cursor):
        if profile.bits_per_channel != 1:
            return None, geometry_cursor, None
        try:
            return next(results), geometry_cursor, worker._sampling
        except StopIteration:
            worker._stop_event.set()
            return None, geometry_cursor, None

    worker._decode_with_sampling_fallbacks = fake_decode  # type: ignore[method-assign]

    assert worker._wait_for_preflight(cap) is True
    assert worker.get_runtime_state()["preflight_state"] == "ok"
    assert worker.get_runtime_state()["transfer_bpc"] == 1
    assert any(
        event_type == "status" and data.get("state") == "preflight_ok"
        for event_type, data in events
    )


def test_worker_preflight_negotiates_lower_transfer_bpc(monkeypatch) -> None:
    from hdmi_transfer.application.preflight import build_preflight_start_payload

    profile = replace(PROFILES["balanced"], bits_per_channel=3)
    worker = ReceiverWorker(
        device=0,
        profile=profile,
        mode="sequential",
        require_preflight=True,
    )
    cap = _FakeCap(np.zeros((profile.height, profile.width, 3), dtype=np.uint8))
    events: list[tuple[str, dict]] = []
    detections = {1: 0, 2: 0}

    original_publish = worker._publish

    def capture_publish(event_type, data):
        events.append((event_type, dict(data)))
        original_publish(event_type, data)

    worker._publish = capture_publish  # type: ignore[method-assign]

    def fake_decode(frame, profile, decode_frame, geometry_candidates, geometry_cursor):
        bpc = int(profile.bits_per_channel)
        if bpc == 1 and detections[1] == 0:
            detections[1] += 1
            return FrameResult(
                data=build_preflight_start_payload(),
                frame_type=FRAME_TYPE_START,
                frame_index=0,
                total_frames=1,
                is_valid=True,
            ), geometry_cursor, worker._sampling
        if bpc == 2 and detections[2] < 3 and detections[1] == 1:
            detections[2] += 1
            return FrameResult(
                data=build_preflight_start_payload(),
                frame_type=FRAME_TYPE_START,
                frame_index=detections[2],
                total_frames=1,
                is_valid=True,
            ), geometry_cursor, worker._sampling
        return None, geometry_cursor, None

    worker._decode_with_sampling_fallbacks = fake_decode  # type: ignore[method-assign]

    assert worker._wait_for_preflight(cap) is True
    assert int(worker._profile.bits_per_channel) == 2
    assert worker.get_runtime_state()["transfer_bpc"] == 2
    assert any(
        event_type == "status" and data.get("preflight_stage") == "transfer"
        for event_type, data in events
    )
    assert any(
        event_type == "status"
        and data.get("state") == "preflight_ok"
        and data.get("transfer_bpc") == 2
        for event_type, data in events
    )


def test_worker_preflight_falls_back_to_safe_transfer_bpc_when_only_bpc1_is_visible(monkeypatch) -> None:
    from hdmi_transfer.application.preflight import build_preflight_start_payload

    profile = replace(PROFILES["balanced"], bits_per_channel=3)
    worker = ReceiverWorker(
        device=0,
        profile=profile,
        mode="sequential",
        require_preflight=True,
    )
    cap = _FakeCap(np.zeros((profile.height, profile.width, 3), dtype=np.uint8))
    events: list[tuple[str, dict]] = []

    original_publish = worker._publish

    def capture_publish(event_type, data):
        events.append((event_type, dict(data)))
        original_publish(event_type, data)

    worker._publish = capture_publish  # type: ignore[method-assign]

    indices = iter(range(10))

    def fake_decode(frame, profile, decode_frame, geometry_candidates, geometry_cursor):
        if int(profile.bits_per_channel) == 1:
            return FrameResult(
                data=build_preflight_start_payload(),
                frame_type=FRAME_TYPE_START,
                frame_index=next(indices),
                total_frames=1,
                is_valid=True,
            ), geometry_cursor, worker._sampling
        return None, geometry_cursor, None

    worker._decode_with_sampling_fallbacks = fake_decode  # type: ignore[method-assign]

    assert worker._wait_for_preflight(cap) is True
    assert int(worker._profile.bits_per_channel) == 1
    assert worker.get_runtime_state()["transfer_bpc"] == 1
    preflight_ok = next(
        data
        for event_type, data in events
        if event_type == "status" and data.get("state") == "preflight_ok"
    )
    assert "switching from bpc=3" in str(preflight_ok["message"])


def test_worker_marks_preflight_low_signal_from_elapsed_time(monkeypatch) -> None:
    profile = replace(PROFILES["balanced"], bits_per_channel=1)
    worker = ReceiverWorker(
        device=0,
        profile=profile,
        mode="sequential",
        require_preflight=True,
    )
    cap = _FakeCap(np.zeros((profile.height, profile.width, 3), dtype=np.uint8))
    events: list[tuple[str, dict]] = []

    original_publish = worker._publish

    def capture_publish(event_type, data):
        events.append((event_type, dict(data)))
        original_publish(event_type, data)

    worker._publish = capture_publish  # type: ignore[method-assign]

    decode_calls = {"count": 0}

    def fake_decode(frame, profile, decode_frame, geometry_candidates, geometry_cursor):
        decode_calls["count"] += 1
        if decode_calls["count"] >= 8:
            worker._stop_event.set()
        return None, geometry_cursor, None

    times = iter([0.0, 1.2, 2.4, 3.6, 4.8, 6.0, 7.2, 8.4, 9.6, 10.8])

    monkeypatch.setattr(
        "hdmi_transfer.adapters.receive_worker.time.time",
        lambda: next(times, 6.0),
    )
    worker._decode_with_sampling_fallbacks = fake_decode  # type: ignore[method-assign]

    assert worker._wait_for_preflight(cap) is False

    waiting_events = [
        data
        for event_type, data in events
        if event_type == "status" and data.get("state") == "preflight_wait"
    ]
    assert waiting_events
    assert any(float(event.get("low_signal_duration_s", 0.0)) >= 1.0 for event in waiting_events)
    assert any(
        event.get("low_signal_detected") is True
        or float(event.get("low_signal_duration_s", 0.0)) >= 1.0
        for event in waiting_events
    )


def test_worker_requests_runtime_fallback_after_low_signal_duration() -> None:
    profile = replace(PROFILES["balanced"], bits_per_channel=1)
    worker = ReceiverWorker(
        device=1,
        profile=profile,
        mode="sequential",
        backend=int(cv2.CAP_DSHOW),
        fallback_targets=[(0, int(cv2.CAP_MSMF))],
    )
    worker._fallback_targets = [(0, int(cv2.CAP_MSMF))]

    with pytest.raises(_CaptureFallbackRequested, match="low-signal"):
        worker._maybe_request_runtime_fallback(
            protocol_name="preflight",
            frames_captured=4,
            has_progress=False,
            low_signal_streak=4,
            low_signal_duration_s=3.0,
            no_progress_duration_s=3.0,
        )


def test_worker_requests_runtime_fallback_after_no_progress_duration() -> None:
    profile = replace(PROFILES["balanced"], bits_per_channel=1)
    worker = ReceiverWorker(
        device=1,
        profile=profile,
        mode="sequential",
        backend=int(cv2.CAP_DSHOW),
        fallback_targets=[(0, int(cv2.CAP_MSMF))],
    )
    worker._fallback_targets = [(0, int(cv2.CAP_MSMF))]

    with pytest.raises(_CaptureFallbackRequested, match="No decodable preflight frames"):
        worker._maybe_request_runtime_fallback(
            protocol_name="preflight",
            frames_captured=8,
            has_progress=False,
            low_signal_streak=0,
            low_signal_duration_s=0.0,
            no_progress_duration_s=7.0,
        )


def test_worker_named_dshow_source_prefers_raw_dshow_before_msmf(monkeypatch) -> None:
    profile = replace(PROFILES["balanced"], bits_per_channel=1)
    worker = ReceiverWorker(
        device="ffmpeg-dshow:Elgato 4K X",
        profile=profile,
        mode="sequential",
        backend=int(cv2.CAP_DSHOW),
        fallback_targets=[
            (0, int(cv2.CAP_MSMF)),
            (3, int(cv2.CAP_DSHOW)),
        ],
    )

    open_attempts: list[tuple[int | str, int | None]] = []
    attempts = {"count": 0}

    class FakeCaptureSource(_IdleCaptureSource):
        def __init__(self, source, width, height, fps, backend=None, **kwargs) -> None:
            open_attempts.append((source, backend))
            super().__init__(source, width, height, fps, backend=backend, **kwargs)

    def fake_run_sequential(cap) -> None:
        attempts["count"] += 1
        if attempts["count"] == 1:
            worker._request_capture_fallback("retry")
            return
        worker._publish("complete", {"filename": "ok.bin"})

    monkeypatch.setattr("hdmi_transfer.adapters.receive_worker.CaptureSource", FakeCaptureSource)
    monkeypatch.setattr(worker, "_run_sequential", fake_run_sequential)

    worker.run()

    assert open_attempts == [
        ("ffmpeg-dshow:Elgato 4K X", int(cv2.CAP_DSHOW)),
        (3, int(cv2.CAP_DSHOW)),
    ]


def test_worker_named_dshow_source_skips_runtime_fallback_to_msmf_after_dshow_exhausted() -> None:
    profile = replace(PROFILES["balanced"], bits_per_channel=1)
    worker = ReceiverWorker(
        device="ffmpeg-dshow:Elgato 4K X",
        profile=profile,
        mode="sequential",
        backend=int(cv2.CAP_DSHOW),
        fallback_targets=[(0, int(cv2.CAP_MSMF))],
    )
    worker._fallback_targets = [(0, int(cv2.CAP_MSMF))]
    worker._active_device = 3
    worker._active_backend = int(cv2.CAP_DSHOW)

    worker._maybe_request_runtime_fallback(
        protocol_name="preflight",
        frames_captured=8,
        has_progress=False,
        low_signal_streak=0,
        low_signal_duration_s=0.0,
        no_progress_duration_s=7.0,
    )


class _RecordingHistory:
    def __init__(self, fail: bool = False) -> None:
        self.records: list[dict] = []
        self.fail = fail

    def record_received(self, data: dict) -> int:
        if self.fail:
            raise RuntimeError("history down")
        self.records.append(dict(data))
        return len(self.records)


def test_complete_event_is_recorded_in_history() -> None:
    history = _RecordingHistory()
    worker = ReceiverWorker(device=0, profile=PROFILES["balanced"], history_store=history)
    queue_ = worker.subscribe()

    worker._publish("progress", {"filename": "a.bin"})
    worker._publish("complete", {"filename": "a.bin", "duration_s": 3.0, "speed_mbps": 1.0})

    assert history.records == [{"filename": "a.bin", "duration_s": 3.0, "speed_mbps": 1.0}]
    assert [queue_.get_nowait()["type"] for _ in range(2)] == ["progress", "complete"]


def test_history_failure_does_not_block_complete_event() -> None:
    worker = ReceiverWorker(device=0, profile=PROFILES["balanced"],
                            history_store=_RecordingHistory(fail=True))
    queue_ = worker.subscribe()
    worker._publish("complete", {"filename": "a.bin"})
    assert queue_.get_nowait()["type"] == "complete"


class _RecordingNotifier:
    def __init__(self, fail: bool = False) -> None:
        self.notified: list[str] = []
        self.fail = fail

    def notify_complete(self, data: dict) -> None:
        if self.fail:
            raise RuntimeError("notifier down")
        self.notified.append(data["filename"])


def test_complete_event_notifies_but_not_trials_or_duplicates() -> None:
    notifier = _RecordingNotifier()
    worker = ReceiverWorker(device=0, profile=PROFILES["balanced"], notifier=notifier)
    worker._publish("complete", {"filename": "a.bin"})
    worker._publish("complete", {"filename": "b.bin", "duplicate": True})
    worker._publish("complete", {"filename": "c.bin", "trial": True})
    assert notifier.notified == ["a.bin"]


def test_notifier_failure_does_not_block_complete_event() -> None:
    worker = ReceiverWorker(device=0, profile=PROFILES["balanced"],
                            notifier=_RecordingNotifier(fail=True))
    queue_ = worker.subscribe()
    worker._publish("complete", {"filename": "a.bin"})
    assert queue_.get_nowait()["type"] == "complete"


def test_runtime_state_says_whether_the_run_is_a_trial() -> None:
    # A sender PC's page follows a test run live and needs to know it is one
    # before it completes.
    profile = PROFILES["balanced"]
    assert ReceiverWorker(device=0, profile=profile, trial=True).get_runtime_state()["trial"] is True
    assert ReceiverWorker(device=0, profile=profile).get_runtime_state()["trial"] is False


@pytest.mark.parametrize(("stage", "waiting"), [("preflight", False), ("fountain", True)])
def test_idle_card_keeps_directshow_until_sender_starts(stage, waiting):
    worker = ReceiverWorker(device=0, profile=PROFILES["hd1"], mode="fountain", backend=cv2.CAP_DSHOW)
    worker._fallback_targets = [("ffmpeg-dshow:Elgato 4K X", cv2.CAP_DSHOW)]
    worker._awaiting_payload = waiting
    worker._maybe_request_runtime_fallback(
        protocol_name=stage, frames_captured=3600, has_progress=False,
        low_signal_streak=0, no_progress_duration_s=60,
    )
    with pytest.raises(_CaptureFallbackRequested, match="black or low-signal"):
        worker._maybe_request_runtime_fallback(
            protocol_name=stage, frames_captured=3600, has_progress=False,
            low_signal_streak=180, low_signal_duration_s=3,
        )
    worker._awaiting_payload = False
    with pytest.raises(_CaptureFallbackRequested, match="No decodable fountain"):
        worker._maybe_request_runtime_fallback(
            protocol_name="fountain", frames_captured=3600, has_progress=False,
            low_signal_streak=0, no_progress_duration_s=60,
        )


def test_failed_ffmpeg_open_retries_original_card_once(monkeypatch):
    worker = ReceiverWorker(
        device=0, profile=PROFILES["balanced"], mode="sequential",
        backend=cv2.CAP_DSHOW, fallback_targets=[("ffmpeg-dshow:Elgato", cv2.CAP_DSHOW)],
    )
    attempts = []

    class Capture(_IdleCaptureSource):
        def __init__(self, source, **kwargs):
            attempts.append(source)
            if source == "ffmpeg-dshow:Elgato":
                raise RuntimeError("Device busy")
            super().__init__(source, **kwargs)

    def receive(cap):
        if len(attempts) == 1:
            worker._request_capture_fallback("black frames")
        return True

    monkeypatch.setattr("hdmi_transfer.adapters.receive_worker.CaptureSource", Capture)
    monkeypatch.setattr(worker, "_receive_from", receive)
    worker.run()
    assert attempts == [0, "ffmpeg-dshow:Elgato", 0]
