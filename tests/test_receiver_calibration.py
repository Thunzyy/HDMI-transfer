from dataclasses import replace

import numpy as np
import pytest
import cv2

from hdmi_transfer.adapters.calibration_store import CalibrationStore, calibration_key
from hdmi_transfer.application.preflight import build_calibration_frame
from hdmi_transfer.domain.models import ResolutionProfile
from hdmi_transfer.adapters.receive_worker import ReceiverWorker


PROFILE = ResolutionProfile("small", 160, 160, 8, 60, bits_per_channel=2)


def calibration_frames(profile=PROFILE, indices=range(3)):
    return [build_calibration_frame(profile, i) for i in indices]


@pytest.mark.parametrize("initial,bpc,incoming,bits", [
    ("hd1", 5, "balanced", 2),
    ("balanced", 2, "hd1", 5),
])
def test_auto_display_recognizes_the_other_grid_after_three_frames(tmp_path, initial, bpc, incoming, bits):
    from hdmi_transfer.core.config import PROFILES

    start = replace(PROFILES[initial], bits_per_channel=bpc)
    target = replace(PROFILES[incoming], bits_per_channel=bits)
    frames = calibration_frames(target)
    for automatic in (False, True):
        rx = ReceiverWorker(device=0, profile=start, require_preflight=True, auto_display=automatic,
                            calibration_store=CalibrationStore(tmp_path / "geometry.json"))
        assert rx._wait_for_preflight(FiniteCapture(rx, frames)) is automatic
        if automatic:
            status = rx.get_runtime_state()
            assert status["transfer_profile"] == incoming
            assert status["transfer_bpc"] == bits
            assert status["calibration_samples"] == 3
            assert rx._profile == target


class FiniteCapture:
    def __init__(self, worker, frames):
        self.worker, self.frames = worker, iter(frames)

    def read(self):
        try:
            return True, next(self.frames)
        except StopIteration:
            self.worker._stop_event.set()
            return False, None


def worker(tmp_path, **kwargs):
    return ReceiverWorker(device=0, profile=PROFILE, require_preflight=True,
                          device_identity="Test card",
                          calibration_store=CalibrationStore(tmp_path / "calibration.json"),
                          **kwargs)


def key(profile=PROFILE, capture_shape=(160, 160, 3)):
    return calibration_key(device_identity="Test card", open_device=0, backend=None,
                           profile=profile, capture_shape=capture_shape)


def test_first_calibration_saves_and_next_worker_validates_cached_geometry(tmp_path, monkeypatch):
    first = worker(tmp_path)
    frames = calibration_frames()
    assert first._wait_for_preflight(FiniteCapture(first, frames))
    assert first.get_runtime_state()["calibration_state"] == "saved"
    assert first._calibration_store.load(key()) == (0, 0, 1.0, 1.0)
    second = worker(tmp_path)
    assert second.get_runtime_state()["preflight_state"] != "ok"

    def unexpected_estimate(*args):
        raise AssertionError("Valid saved geometry must avoid dynamic image scanning")

    monkeypatch.setattr("hdmi_transfer.application.receive_geometry.estimate_sampling_from_frame", unexpected_estimate)
    assert second._wait_for_preflight(FiniteCapture(second, frames))
    assert second.get_runtime_state()["calibration_state"] == "reused"
    assert second.get_runtime_state()["calibration_samples"] == 3


def test_repeated_capture_of_single_sender_frame_cannot_validate_calibration(tmp_path):
    receiver = worker(tmp_path)
    same_frame = calibration_frames(indices=[7])[0]
    assert not receiver._wait_for_preflight(FiniteCapture(receiver, [same_frame] * 8))
    assert receiver.get_runtime_state()["preflight_state"] != "ok"
    assert not receiver._calibration_store.path.exists()


def test_stale_geometry_recovers_and_replaces_the_cached_hint(tmp_path):
    receiver = worker(tmp_path)
    assert receiver._calibration_store.save(key(), (16, 16, 0.6, 0.6))
    assert receiver._wait_for_preflight(FiniteCapture(receiver, calibration_frames()))
    assert receiver.get_runtime_state()["calibration_state"] == "saved"
    assert receiver._calibration_store.load(key()) == (0, 0, 1.0, 1.0)


def test_letterboxed_geometry_is_learned_then_reused_without_search(tmp_path, monkeypatch):
    frames = []
    for source in calibration_frames():
        frame = np.zeros_like(source)
        frame[8:152, 8:152] = cv2.resize(source, (144, 144), interpolation=cv2.INTER_NEAREST)
        frames.append(frame)
    first = worker(tmp_path)
    assert first._wait_for_preflight(FiniteCapture(first, frames * 20))
    saved = first._calibration_store.load(key())
    assert saved != (0, 0, 1.0, 1.0)
    second = worker(tmp_path)
    monkeypatch.setattr("hdmi_transfer.application.receive_geometry.estimate_sampling_from_frame",
                        lambda *args: pytest.fail("Cached letterbox must not trigger a search"))
    assert second._wait_for_preflight(FiniteCapture(second, frames))
    assert second.get_runtime_state()["calibration_reused"] is True


def test_recalibrate_ignores_saved_hint(tmp_path, monkeypatch):
    receiver = worker(tmp_path, force_recalibration=True)
    receiver._calibration_store.save(key(), (0, 0, 1.0, 1.0))
    monkeypatch.setattr(receiver._calibration_store, "load", lambda _: pytest.fail("Forced calibration read cache"))
    assert receiver._wait_for_preflight(FiniteCapture(receiver, calibration_frames()))
    assert receiver.get_runtime_state()["calibration_reused"] is False


def test_encoding_change_is_detected_and_requires_three_matching_frames(tmp_path):
    receiver = worker(tmp_path)
    frames = calibration_frames(indices=[0, 1]) + calibration_frames(
        replace(PROFILE, bits_per_channel=1), indices=[10, 11, 12],
    )
    assert receiver._wait_for_preflight(FiniteCapture(receiver, frames))
    assert receiver.get_runtime_state()["frames_captured"] == 5
    assert receiver.get_runtime_state()["transfer_bpc"] == 1
    assert receiver._calibration_store.load(key()) is None
    assert receiver._calibration_store.load(key(replace(PROFILE, bits_per_channel=1))) is not None


def test_failed_live_signal_never_trusts_a_saved_entry(tmp_path):
    receiver = worker(tmp_path)
    receiver._calibration_store.save(key(), (0, 0, 1.0, 1.0))
    blank = np.zeros((160, 160, 3), dtype=np.uint8)
    assert not receiver._wait_for_preflight(FiniteCapture(receiver, [blank] * 3))
    assert receiver.get_runtime_state()["preflight_state"] != "ok"


def test_preview_encoding_requires_a_consumer_and_can_be_disabled(tmp_path, monkeypatch):
    receiver = worker(tmp_path)
    encoded = []
    monkeypatch.setattr(receiver, "_publish_preview", lambda frame: encoded.append(frame))
    frame = calibration_frames()[0]
    receiver._maybe_publish_preview(frame)
    assert not encoded
    receiver.add_preview_consumer()
    receiver._maybe_publish_preview(frame)
    assert len(encoded) == 1
    receiver._preview_last_publish = 0
    receiver._preview_target_fps = 0
    receiver._maybe_publish_preview(frame)
    assert len(encoded) == 1
    receiver.remove_preview_consumer()
    assert receiver._preview_consumers == 0


def test_preview_disconnect_unregisters_its_consumer(tmp_path, monkeypatch):
    from hdmi_transfer.interfaces.web.app_factory import create_app

    app = create_app(output_dir=str(tmp_path), runtime=False)
    receiver = worker(tmp_path)
    app._receiver_worker = receiver
    monkeypatch.setattr(receiver, "is_alive", lambda: True)
    monkeypatch.setattr(receiver, "wait_for_preview", lambda *args, **kwargs: (b"jpeg", 1))
    response = app.test_client().get("/api/receive/preview", buffered=False)
    assert receiver._preview_consumers == 1
    response.close()
    assert receiver._preview_consumers == 0


def test_auto_detection_does_not_discard_the_first_payload_frame(tmp_path, monkeypatch):
    from hdmi_transfer.application.send_session import SendSession

    # A one-packet file must complete even when auto-detection consumes it first.
    source = tmp_path / "small.bin"
    source.write_bytes(b"hello")
    sender = SendSession.from_input(input_path=str(source), mode="fountain", profile=PROFILE)
    frame = next(sender.iter_frame_packets()).frame
    receiver = worker(tmp_path, mode="auto", output_dir=str(tmp_path))
    events = []
    original = receiver._publish
    monkeypatch.setattr(receiver, "_publish", lambda kind, data: (events.append((kind, data)), original(kind, data)))
    receiver._run_auto(FiniteCapture(receiver, [frame]))
    complete = next(data for kind, data in events if kind == "complete")
    assert complete["sha256_ok"] is True


def test_calibration_pattern_can_remain_visible_without_restarting_geometry_search(tmp_path, monkeypatch):
    receiver = worker(tmp_path, mode="fountain")
    frames = calibration_frames()
    assert receiver._wait_for_preflight(FiniteCapture(receiver, frames))
    monkeypatch.setattr("hdmi_transfer.application.receive_geometry.estimate_sampling_from_frame",
                        lambda *args: pytest.fail("A validated calibration tail must not trigger a search"))
    receiver._run_fountain(FiniteCapture(receiver, frames * 5))
    assert receiver.get_runtime_state()["state"] == "stopped"


def test_capture_size_change_clears_the_validated_geometry_hint(tmp_path):
    receiver = worker(tmp_path)
    assert receiver._wait_for_preflight(FiniteCapture(receiver, calibration_frames()))
    receiver._sampling = (8, 8, 0.9, 0.9)
    receiver._set_runtime_state(calibration_reused=True)
    receiver._ensure_size(np.zeros((320, 320, 3), dtype=np.uint8))
    assert receiver._sampling == (0, 0, 1.0, 1.0)
    assert receiver.get_runtime_state()["calibration_reused"] is False
    assert receiver.get_runtime_state()["calibration_state"] == "calibrating"


def test_auto_waiting_for_offline_confirmation_does_not_switch_capture_device(tmp_path, monkeypatch):
    from hdmi_transfer.application.send_session import SendSession

    receiver = worker(tmp_path, mode="auto", backend=int(cv2.CAP_DSHOW),
                      fallback_targets=[(1, int(cv2.CAP_MSMF))], output_dir=str(tmp_path))
    receiver._fallback_targets = [(1, int(cv2.CAP_MSMF))]
    frames = calibration_frames()
    assert receiver._wait_for_preflight(FiniteCapture(receiver, frames))
    source = tmp_path / "short.bin"
    source.write_bytes(b"confirmed after six seconds")
    sender = SendSession.from_input(input_path=str(source), mode="fountain", profile=PROFILE)
    payload = next(sender.iter_frame_packets()).frame
    events = []
    original = receiver._publish
    monkeypatch.setattr(receiver, "_publish", lambda kind, data: (events.append((kind, data)), original(kind, data)))
    receiver._run_auto(FiniteCapture(receiver, frames * 120 + [payload]))
    complete = next(data for kind, data in events if kind == "complete")
    assert complete["sha256_ok"] is True
    assert not any(data.get("state") == "fallback" for _, data in events)


def test_auto_replays_original_capture_size_without_invalidating_calibration(tmp_path):
    from hdmi_transfer.application.send_session import SendSession

    receiver = worker(tmp_path, mode="auto", output_dir=str(tmp_path))
    raw_frames = [cv2.resize(frame, (320, 320), interpolation=cv2.INTER_NEAREST)
                  for frame in calibration_frames()]
    assert receiver._wait_for_preflight(FiniteCapture(receiver, raw_frames))
    source = tmp_path / "source.bin"
    source.write_bytes(b"raw capture dimensions survive auto-detection")
    sender = SendSession.from_input(input_path=str(source), mode="fountain", profile=PROFILE)
    raw_payload = cv2.resize(next(sender.iter_frame_packets()).frame, (320, 320),
                            interpolation=cv2.INTER_NEAREST)
    receiver._run_auto(FiniteCapture(receiver, [raw_payload]))
    state = receiver.get_runtime_state()
    assert state["state"] == "complete"
    assert state["sha256_ok"] is True
    assert state["calibration_state"] == "saved"
    assert receiver._calibration_capture_shape == (320, 320)


def test_worker_never_saves_calibration_with_a_corrupt_4k_tail(tmp_path):
    from hdmi_transfer.core.config import PROFILES

    profile = replace(PROFILES["quality"], bits_per_channel=2)
    receiver = ReceiverWorker(device=0, profile=profile, require_preflight=True,
                              calibration_store=CalibrationStore(tmp_path / "calibration.json"))
    frames = []
    for index in range(3):
        frame = build_calibration_frame(profile, index)
        frame[-8:, -8:] = 255 - frame[-8:, -8:]
        frames.append(frame)
    assert not receiver._wait_for_preflight(FiniteCapture(receiver, frames))
    assert receiver.get_runtime_state()["preflight_state"] != "ok"
    assert not receiver._calibration_store.path.exists()


def letterboxed_frames():
    frames = []
    for source in calibration_frames():
        frame = np.zeros_like(source)
        frame[8:152, 8:152] = cv2.resize(source, (144, 144), interpolation=cv2.INTER_NEAREST)
        frames.append(frame)
    return frames


def profile_key(sender_profile, profile=PROFILE):
    return calibration_key(device_identity="Test card", open_device=0, backend=None,
                           profile=profile, capture_shape=(160, 160, 3),
                           sender_profile=sender_profile)


def learned_letterbox_sampling(tmp_path):
    learner = worker(tmp_path / "learn")
    assert learner._wait_for_preflight(FiniteCapture(learner, letterboxed_frames() * 20))
    return learner._calibration_store.load(key())


def test_profile_hint_is_used_and_saved_under_profile(tmp_path):
    receiver = worker(tmp_path, sender_profile_id=1)
    assert receiver._wait_for_preflight(FiniteCapture(receiver, letterboxed_frames() * 20))
    assert receiver._calibration_store.load(profile_key(1)) is not None
    assert receiver._calibration_store.load(key()) is None
    assert receiver.get_runtime_state()["sender_profile_id"] == 1
    assert receiver.get_runtime_state()["matched_profile_id"] is None


def test_fallback_profile_hint_matches_and_is_reported(tmp_path, monkeypatch):
    sampling = learned_letterbox_sampling(tmp_path)
    assert sampling != (0, 0, 1.0, 1.0)
    receiver = worker(tmp_path, sender_profile_id=1, fallback_profile_ids=[3, 2])
    receiver._calibration_store.save(profile_key(2), sampling, sender_profile=2)
    monkeypatch.setattr("hdmi_transfer.application.receive_geometry.estimate_sampling_from_frame",
                        lambda *args: pytest.fail("A matching profile must avoid a full search"))
    assert receiver._wait_for_preflight(FiniteCapture(receiver, letterboxed_frames()))
    state = receiver.get_runtime_state()
    assert state["matched_profile_id"] == 2
    assert state["calibration_reused"] is True
    assert receiver._calibration_store.load(profile_key(1)) is None


def test_no_profile_hint_falls_back_to_full_calibration(tmp_path):
    receiver = worker(tmp_path, sender_profile_id=1, fallback_profile_ids=[2])
    assert receiver._wait_for_preflight(FiniteCapture(receiver, letterboxed_frames() * 20))
    assert receiver._calibration_store.load(profile_key(1)) is not None
    assert receiver.get_runtime_state()["matched_profile_id"] is None


def test_recalibrate_ignores_other_profiles_hints(tmp_path):
    receiver = worker(tmp_path, sender_profile_id=1, fallback_profile_ids=[2], force_recalibration=True)
    receiver._calibration_store.save(profile_key(2), (0, 0, 1.0, 1.0), sender_profile=2)
    assert receiver._wait_for_preflight(FiniteCapture(receiver, calibration_frames()))
    assert receiver.get_runtime_state()["matched_profile_id"] is None
    assert receiver._calibration_store.load(profile_key(1)) == (0, 0, 1.0, 1.0)


def test_stop_reason_defaults_to_user(tmp_path):
    receiver = worker(tmp_path)
    assert receiver.stop_reason is None
    receiver.stop()
    assert receiver.stop_reason == "user"
    other = worker(tmp_path)
    other.stop(reason="replaced")
    assert other.stop_reason == "replaced"


class RecordingHistory:
    def __init__(self):
        self.recorded = []

    def record_received(self, data):
        self.recorded.append(data["filename"])


def test_finished_file_is_written_recorded_and_identified(tmp_path):
    history = RecordingHistory()
    receiver = worker(tmp_path, history_store=history)
    receiver._output_dir = str(tmp_path / "out")
    data = receiver._finish_file({"filename": "a.bin", "size": 3}, b"abc")
    assert data["duplicate"] is False
    assert (tmp_path / "out" / "a.bin").read_bytes() == b"abc"
    assert history.recorded == ["a.bin"]
    assert receiver.completed_identity == ("a.bin", 3, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")


def test_same_file_again_is_not_rewritten_nor_recorded(tmp_path):
    history = RecordingHistory()
    identity = ("a.bin", 3, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
    receiver = worker(tmp_path, history_store=history, skip_identity=identity)
    receiver._output_dir = str(tmp_path / "out")
    data = receiver._finish_file({"filename": "a.bin", "size": 3}, b"abc")
    assert data["duplicate"] is True
    assert not (tmp_path / "out" / "a.bin").exists()
    assert history.recorded == []
    assert receiver.get_runtime_state()["state"] == "complete"


def test_changed_content_with_same_name_is_a_new_file(tmp_path):
    history = RecordingHistory()
    identity = ("a.bin", 3, "0" * 64)
    receiver = worker(tmp_path, history_store=history, skip_identity=identity)
    receiver._output_dir = str(tmp_path / "out")
    assert receiver._finish_file({"filename": "a.bin", "size": 3}, b"abc")["duplicate"] is False
    assert history.recorded == ["a.bin"]


def _collect(receiver):
    events = receiver.subscribe()
    def drain():
        out = []
        while not events.empty():
            out.append(events.get_nowait())
        return out
    return drain


def test_calibrate_only_stops_after_validation_and_reports_bpc(tmp_path, monkeypatch):
    reported = []
    receiver = worker(tmp_path, calibrate_only=True, sender_profile_id=7,
                      on_calibrated=lambda pid, bpc: reported.append((pid, bpc)))
    drain = _collect(receiver)
    monkeypatch.setattr(receiver, "_run_auto",
                        lambda cap: pytest.fail("calibration must not start a receive"))

    receiver._receive_from(FiniteCapture(receiver, calibration_frames() * 3))

    assert reported == [(7, 2)]
    types = [event["type"] for event in drain()]
    assert "calibrated" in types and types[-1] == "stopped"
    assert receiver.get_runtime_state()["state"] == "calibrated"
    assert receiver._calibration_store.load(profile_key(7)) == (0, 0, 1.0, 1.0)
    assert receiver.get_runtime_state()["calibrate_only"] is True
    # A subsequent Fountain session can go straight to data without a pattern.
    following = worker(tmp_path, sender_profile_id=7, mode="fountain")
    blank = np.zeros_like(calibration_frames()[0])
    assert following._start_on_saved_calibration(FiniteCapture(following, [blank]))
    assert following.get_runtime_state()["direct_ready"] is True


def test_calibrate_only_reports_the_encoding_the_sender_really_uses(tmp_path):
    reported = []
    receiver = worker(tmp_path, calibrate_only=True,
                      on_calibrated=lambda pid, bpc: reported.append((pid, bpc)))
    frames = calibration_frames(profile=replace(PROFILE, bits_per_channel=3))

    receiver._receive_from(FiniteCapture(receiver, frames))

    assert reported == [(None, 3)]


def test_calibrate_only_without_signal_reports_nothing(tmp_path):
    reported = []
    receiver = worker(tmp_path, calibrate_only=True,
                      on_calibrated=lambda pid, bpc: reported.append((pid, bpc)))
    blank = np.zeros((160, 160, 3), dtype=np.uint8)

    receiver._receive_from(FiniteCapture(receiver, [blank] * 5))

    assert reported == []


def test_trial_file_is_verified_but_neither_written_nor_recorded(tmp_path):
    history = RecordingHistory()
    receiver = worker(tmp_path, history_store=history, trial=True)
    receiver._output_dir = str(tmp_path / "out")
    events = receiver.subscribe()
    data = receiver._finish_file({"filename": "tuning.bin", "size": 3, "sha256_ok": True}, b"abc")
    assert data["trial"] is True
    assert "download_url" not in data
    assert not (tmp_path / "out").exists()
    assert history.recorded == []
    assert events.get_nowait()["type"] == "complete"


def test_waiting_with_a_saved_calibration_says_no_recalibration_is_needed(tmp_path, monkeypatch):
    first = worker(tmp_path)
    assert first._wait_for_preflight(FiniteCapture(first, calibration_frames()))

    clock = iter(1000.0 + 0.6 * i for i in range(1000))
    monkeypatch.setattr("hdmi_transfer.adapters.receive_worker.time.time", lambda: next(clock))
    second = worker(tmp_path)
    events = second.subscribe()
    blank = np.zeros((160, 160, 3), dtype=np.uint8)
    second._wait_for_preflight(FiniteCapture(second, [blank] * 6))
    waiting = []
    while not events.empty():
        event = events.get_nowait()
        if event["data"].get("state") == "preflight_wait" and "calibration_saved" in event["data"]:
            waiting.append(event["data"])
    assert waiting[-1]["calibration_saved"] is True
    assert waiting[-1]["message"] == "Saved calibration ready. Waiting for the sender..."
    assert "Checking" not in waiting[-1]["message"]


def test_partial_calibration_warns_then_requires_three_intact_frames(tmp_path, monkeypatch):
    # The START header is valid. An overlay covers the tail beyond its CRC.
    profile = ResolutionProfile("dense", 512, 288, 1, 60, bits_per_channel=4)
    receiver = ReceiverWorker(device=0, profile=profile, require_preflight=True,
                              calibration_store=CalibrationStore(tmp_path / "calibration.json"))
    frames = calibration_frames(profile)
    damaged = frames[0].copy()
    damaged[-16:] = 0
    events = receiver.subscribe()
    clock = iter(1000.0 + 1.1 * i for i in range(1000))
    monkeypatch.setattr("hdmi_transfer.adapters.receive_worker.time.time", lambda: next(clock))
    assert receiver._wait_for_preflight(FiniteCapture(receiver, [damaged] * 4 + frames))
    waiting = []
    while not events.empty():
        data = events.get_nowait()["data"]
        if data.get("state") == "preflight_wait" and "frames_captured" in data:
            waiting.append(data)
    assert waiting[0]["calibration_state"] != "incomplete"
    assert any(d["calibration_state"] == "incomplete" for d in waiting)
    assert waiting[-1]["calibration_state"] != "incomplete"
    final = receiver.get_runtime_state()
    assert final["calibration_samples"] == 3 and final["frames_captured"] == 7


def test_waiting_without_a_saved_calibration_asks_for_the_pattern(tmp_path):
    receiver = worker(tmp_path)
    events = receiver.subscribe()
    blank = np.zeros((160, 160, 3), dtype=np.uint8)
    receiver._wait_for_preflight(FiniteCapture(receiver, [blank] * 3))
    heartbeat = []
    while not events.empty():
        data = events.get_nowait()["data"]
        if "calibration_saved" in data:
            heartbeat.append(data)
    assert heartbeat and heartbeat[0]["calibration_saved"] is False
    assert heartbeat[0]["message"] == "Waiting for the sender's calibration pattern..."


def _saved_for_sender(tmp_path, sender_profile_id=5, sampling=(2, 3, 1.0, 1.0)):
    seed = worker(tmp_path, sender_profile_id=sender_profile_id, mode="fountain")
    store_key = seed._profile_calibration_key(PROFILE, (160, 160, 3), sender_profile_id)
    seed._calibration_store.save(store_key, sampling, sender_profile=sender_profile_id)
    return sampling


def test_saved_calibration_starts_directly_without_the_pattern(tmp_path):
    sampling = _saved_for_sender(tmp_path)
    receiver = worker(tmp_path, sender_profile_id=5, mode="fountain")
    blank = np.zeros((160, 160, 3), dtype=np.uint8)
    assert receiver._start_on_saved_calibration(FiniteCapture(receiver, [blank]))
    state = receiver.get_runtime_state()
    assert (state["preflight_state"], state["calibration_state"], state["direct_ready"]) == ("ok", "reused", True)
    assert state["transfer_bpc"] == PROFILE.bits_per_channel
    assert receiver._sampling == sampling


@pytest.mark.parametrize("kwargs", [
    {"force_recalibration": True},   # Calibrate clicked
    {"calibrate_only": True},
    {"sender_profile_id": None},     # no sender PC: nothing to be sure of
    {"mode": "sequential"},
])
def test_direct_start_is_refused_when_it_must_calibrate(tmp_path, kwargs):
    _saved_for_sender(tmp_path)
    options = {"sender_profile_id": 5, "mode": "fountain", **kwargs}
    receiver = worker(tmp_path, **options)
    blank = np.zeros((160, 160, 3), dtype=np.uint8)
    assert not receiver._start_on_saved_calibration(FiniteCapture(receiver, [blank]))


def test_direct_start_needs_a_saved_geometry_for_this_sender_pc(tmp_path):
    _saved_for_sender(tmp_path, sender_profile_id=5)
    receiver = worker(tmp_path, sender_profile_id=6, mode="fountain")
    blank = np.zeros((160, 160, 3), dtype=np.uint8)
    assert not receiver._start_on_saved_calibration(FiniteCapture(receiver, [blank]))


def test_stale_saved_calibration_goes_back_to_the_pattern(tmp_path, monkeypatch):
    _saved_for_sender(tmp_path)
    receiver = worker(tmp_path, sender_profile_id=5, mode="fountain")
    receiver._direct_start = True
    called = []
    monkeypatch.setattr(receiver, "_wait_for_preflight", lambda cap: called.append(cap) or False)
    clock = iter(2000.0 + 0.5 * i for i in range(10000))
    monkeypatch.setattr("hdmi_transfer.adapters.receive_worker.time.time", lambda: next(clock))
    noise = np.random.default_rng(1).integers(0, 255, (160, 160, 3), dtype=np.uint8)
    receiver._run_fountain(FiniteCapture(receiver, [noise] * 200))
    assert called, "a picture that never decodes must lead back to calibration"
    assert receiver._force_recalibration is True
    assert receiver.get_runtime_state()["direct_ready"] is False
