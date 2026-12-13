"""Shared background capture receiver used by CLI and web interfaces.

Runs the capture-decode loop in a daemon thread, publishing structured
events to subscriber queues.  Reuses all existing core modules:
CaptureSource, sample_frame, FountainProtocol, FountainDecoder, etc.

Events published::

    status   - {state, message}
    progress - {chunks_decoded, total_chunks, percent, ...}
    complete - {filename, size, sha256_ok, download_url, ...}
    error    - {message}
    stopped  - {message, frames_captured}
"""

from __future__ import annotations

import contextlib
import hashlib
from dataclasses import replace
import logging
import queue
import threading
import time
from typing import Callable

import cv2

from hdmi_transfer.adapters.fountain_pipeline import FountainPipeline, segment_write_budget
from hdmi_transfer.application.preflight import (
    has_calibration_tag, is_calibration_frame_valid, is_preflight_start_result,
)
from hdmi_transfer.adapters.calibration_store import CalibrationStore, calibration_key
from hdmi_transfer.adapters.history_store import HistoryStore
from hdmi_transfer.adapters.notifier import TransferNotifier
from hdmi_transfer.adapters.segment_store import SegmentStore
from hdmi_transfer.adapters.trial_segments import TrialSegments
from hdmi_transfer.application.receive_geometry import (
    build_geometry_candidates,
    decode_with_sampling_fallbacks,
    ensure_frame_size,
    estimate_sampling_from_frame,
    sample_grid,
)
from hdmi_transfer.application.receive_session import ReceiveSession
from hdmi_transfer.core.capture.threaded import ThreadedCapture
from hdmi_transfer.core.config import (
    PROFILES,
    ResolutionProfile,
)
from hdmi_transfer.core.file_handling.writer import write_output
from hdmi_transfer.core.protocols import get_protocol
from hdmi_transfer.core.protocols.encoding import warmup_dense_rgb
from hdmi_transfer.core.protocols.reed_solomon import warmup_rs
from hdmi_transfer.domain.protocol_manifest import SEG_ZONE_COUNT
from hdmi_transfer.domain.transfer_defaults import SUPPORTED_BITS_PER_CHANNEL
from hdmi_transfer.core.protocols.xor_ops import warmup as warmup_xor
from hdmi_transfer.receiver.capture.source import CaptureSource

log = logging.getLogger(__name__)


_LOW_SIGNAL_DETECTED_AFTER_S = 1.0
_RUNTIME_FALLBACK_LOW_SIGNAL_AFTER_S = 2.5
_RUNTIME_FALLBACK_NO_PROGRESS_AFTER_S = 6.0
# Direct start on a saved calibration: if a picture keeps arriving but no
# frame decodes for this long, the saved geometry is stale. Go back to
# waiting for the calibration pattern.
_DIRECT_START_STALE_AFTER_S = 20.0


class _CaptureFallbackRequested(RuntimeError):
    """Internal control-flow exception used to retry another capture target."""


def _capture_reader(cap, *, prefetch: bool, buffer_size: int = 4):
    """Keep reading a direct camera during dense decoding and return it only when idle."""
    if prefetch and getattr(cap, "can_prefetch", False) is True:
        return ThreadedCapture(cap, buffer_size=buffer_size, join_timeout_s=None)
    return contextlib.nullcontext(cap)


class _FirstFrameCapture:
    """Replay the detection frame once before continuing the capture stream."""

    def __init__(self, frame, source):
        self._frame = frame
        self._source = source

    @property
    def dropped_frames(self) -> int:
        return getattr(self._source, "dropped_frames", 0)

    def read(self):
        if self._frame is not None:
            frame, self._frame = self._frame, None
            return True, frame
        return self._source.read()


class ReceiverWorker(threading.Thread):
    """Background thread: capture HDMI frames and decode file data.

    Parameters
    ----------
    device:
        Camera index for CaptureSource.
    profile:
        Resolution profile (speed / balanced / quality).
    mode:
        Protocol mode: ``'auto'``, ``'sequential'``, or ``'fountain'``.
    output_dir:
        Directory to save received files.
    """

    def __init__(
        self,
        device: int | str,
        profile: ResolutionProfile,
        mode: str = "auto",
        output_dir: str = "received_files",
        backend: int | None = None,
        precap: "cv2.VideoCapture | None" = None,
        on_cap_return: "callable | None" = None,
        fallback_targets: list[tuple[int | str, int | None]] | None = None,
        require_preflight: bool = False,
        force_recalibration: bool = False,
        device_identity: str | None = None,
        calibration_store: CalibrationStore | None = None,
        history_store: HistoryStore | None = None,
        notifier: TransferNotifier | None = None,
        sender_profile_id: int | None = None,
        fallback_profile_ids: list[int] | None = None,
        skip_identity: tuple[str, int, str] | None = None,
        calibrate_only: bool = False,
        on_calibrated: Callable[[int | None, int], None] | None = None,
        trial: bool = False,
        trial_transfer_id: str | None = None,
        offline_tune: bool = False,
        on_tuned: Callable[[dict], bool] | None = None,
        segment_store: SegmentStore | None = None,
        is_transfer_completed: Callable[[int], bool] | None = None,
        auto_display: bool = False,
    ) -> None:
        super().__init__(daemon=True)
        # Trial: a test payload sent by "Find best settings". It is decoded and
        # verified like a file, then dropped: no output file, no history entry.
        self._offline_tune = offline_tune
        self._auto_display = auto_display and not (trial or offline_tune) and sender_profile_id is None
        self._on_tuned = on_tuned
        self._trial = bool(trial or offline_tune)
        self.trial_transfer_id = trial_transfer_id if self._trial else None
        self._trial_segments = (
            TrialSegments(int(self.trial_transfer_id, 16)) if self.trial_transfer_id else None
        )
        self._segment_store = (
            self._trial_segments if self._trial else (segment_store or SegmentStore(output_dir))
        )
        self._is_transfer_completed = None if self._trial else is_transfer_completed
        # True while receiving on a saved geometry without a calibration pattern.
        self._direct_start = False
        # Calibrate only: validate and save the HDMI geometry, report the
        # encoding the sender really uses, then stop without receiving a file.
        self._calibrate_only = bool(calibrate_only)
        self._on_calibrated = on_calibrated
        # (filename, size, sha256) of the file auto receive got last: the same file
        # again (a sender still looping) is not rewritten nor added to the history.
        self._skip_identity = tuple(skip_identity) if skip_identity else None
        self.completed_identity: tuple[str, int, str] | None = None
        self._sender_profile_id = sender_profile_id
        self._fallback_profile_ids = [
            int(pid) for pid in (fallback_profile_ids or []) if pid != sender_profile_id
        ]
        self.stop_reason: str | None = None
        self._device = device
        self._profile = profile
        self._mode = mode
        self._output_dir = output_dir
        self._backend = backend
        self._precap = precap
        self._on_cap_return = on_cap_return
        self._restrict_runtime_fallback_to_dshow = (
            isinstance(device, str) and device.startswith("ffmpeg-dshow:")
        )
        self._capture_targets = [(device, backend)]
        ordered_fallbacks = list(fallback_targets or [])
        if self._restrict_runtime_fallback_to_dshow:
            ordered_fallbacks.sort(
                key=lambda candidate: 0 if candidate[1] == cv2.CAP_DSHOW else 1,
            )
        for source, alt_backend in ordered_fallbacks:
            candidate = (source, alt_backend)
            if candidate not in self._capture_targets:
                self._capture_targets.append(candidate)
        self._active_device = device
        self._active_backend = backend
        self._fallback_targets: list[tuple[int | str, int | None]] = []
        self._require_preflight = bool(require_preflight or offline_tune) or self._calibrate_only
        self._force_recalibration = bool(force_recalibration or offline_tune)
        self._awaiting_payload = False
        self._calibration_protocol = None
        self._calibration_capture_shape: tuple[int, int] | None = None
        self._device_identity = device_identity or str(device)
        self._calibration_store = calibration_store or CalibrationStore()
        self._history_store = history_store
        self._notifier = notifier
        self._stop_event = threading.Event()
        self._subscribers: list[queue.Queue] = []
        self._lock = threading.Lock()
        self._runtime_state: dict[str, object] = {
            "state": "idle",
            "message": "",
            "protocol": None,
            "preflight_required": self._require_preflight,
            "preflight_state": "waiting" if self._require_preflight else "disabled",
            "preflight_stage": "path" if self._require_preflight else "disabled",
            "requested_transfer_bpc": int(self._profile.bits_per_channel),
            "transfer_bpc": None,
            "calibration_state": "checking" if self._require_preflight else "disabled",
            "calibration_reused": False,
            "calibration_samples": 0,
            "active_device": self._active_device,
            "active_backend": self._active_backend,
            "sender_profile_id": self._sender_profile_id,
            "calibrate_only": self._calibrate_only,
            "trial": self._trial,
            "offline_tune": self._offline_tune,
            "matched_profile_id": None,
            "direct_ready": False,
            # Segmented (v3) progress, filled by segmented events.
            "transfer_id": None,
            "segment_count": None,
            "segments_done": None,
            "next_missing_segment": None,
            "current_segment": None,
            "current_segment_percent": None,
        }
        # Latest frame for MJPEG preview stream
        self._preview_frame: bytes | None = None
        self._preview_condition = threading.Condition()
        self._preview_seq = 0
        self._preview_quality = 45
        self._preview_scale = 0.5
        self._preview_target_fps = 10.0
        self._preview_consumers = 0
        self._preview_last_publish = 0.0
        self._preview_last_frame_monotonic = 0.0
        # Sampling geometry for letterboxed/scaled browser output.
        # (offset_x, offset_y, scale_x, scale_y)
        self._sampling: tuple[int, int, float, float] = (0, 0, 1.0, 1.0)

    # -- subscriber management -------------------------------------------

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=256)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            with contextlib.suppress(ValueError):
                self._subscribers.remove(q)

    def _publish(self, event_type: str, data: dict) -> None:
        self._mirror_runtime_state(event_type, data)
        if event_type == "complete":
            self._record_history(data)
            self._notify_complete(data)
        event = {"type": event_type, "data": data}
        with self._lock:
            for q in self._subscribers:
                try:
                    q.put_nowait(event)
                except queue.Full:
                    pass

    def _finish_file(self, data: dict, file_content: bytes | None) -> dict:
        """Save a completed file (unless it repeats the last one) and publish ``complete``.

        A segmented transfer is already saved by the segment store: it brings
        no ``file_content`` and is never a duplicate (the history check skips
        completed transfer ids before they are received again).
        """
        filename = str(data["filename"])
        if data.get("segmented") and self._trial_segments is not None:
            data.pop("save_path", None)
            data.update(trial=True, trial_segments=self._trial_segments.samples,
                        trial_projection=self._trial_segments.project_full_segment(),
                        speed_kbps=round(int(data["size"]) / max(0.01, float(data["duration_s"])) / 1024, 1))
            self._publish("complete", data)
            return data
        if data.get("segmented"):
            self.completed_identity = (filename, int(data["size"]), str(data["sha256"]))
            data["duplicate"] = False
            data["trial"] = False
            if not data.get("is_folder"):
                data["download_url"] = f"/api/receive/download/{filename}"
            self._publish("complete", data)
            return data
        assert file_content is not None
        identity = (filename, len(file_content), hashlib.sha256(file_content).hexdigest())
        self.completed_identity = identity
        data["duplicate"] = identity == self._skip_identity
        data["trial"] = self._trial
        if self._trial:
            self._publish("complete", data)
            return data
        if not data["duplicate"]:
            data["save_path"] = write_output(file_content, filename, self._output_dir)
        data["download_url"] = f"/api/receive/download/{filename}"
        self._publish("complete", data)
        return data

    def _record_history(self, data: dict) -> None:
        if self._history_store is None or data.get("duplicate") or data.get("trial"):
            return
        try:
            self._history_store.record_received(data)
        except Exception:  # History is best effort; never lose the complete event.
            log.exception("Unable to record transfer history")

    def _notify_complete(self, data: dict) -> None:
        if self._notifier is None or data.get("duplicate") or data.get("trial"):
            return
        try:
            self._notifier.notify_complete(data)
        except Exception:  # Notifications are best effort; never lose the complete event.
            log.exception("Unable to send the transfer notification")

    def stop(self, reason: str = "user") -> None:
        """Stop the worker. ``reason`` is "user", "supervisor" or "replaced"."""
        if self.stop_reason is None:
            self.stop_reason = reason
        self._stop_event.set()
        with self._preview_condition:
            self._preview_condition.notify_all()
        if self.ident is not None:
            self.join(timeout=5.0)

    # -- preview ---------------------------------------------------------

    def _publish_preview(self, frame) -> None:
        """Encode frame as JPEG and store the latest preview image."""
        try:
            scale = self._preview_scale
            if scale < 1.0:
                h, w = frame.shape[:2]
                new_w, new_h = int(w * scale), int(h * scale)
                frame = cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_NEAREST)
            ok, jpeg = cv2.imencode(
                ".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, self._preview_quality],
            )
            if not ok:
                return
            with self._preview_condition:
                self._preview_frame = jpeg.tobytes()
                self._preview_seq += 1
                self._preview_last_frame_monotonic = time.monotonic()
                self._preview_condition.notify_all()
        except Exception:
            pass

    def add_preview_consumer(self) -> None:
        with self._preview_condition:
            self._preview_consumers += 1

    def remove_preview_consumer(self) -> None:
        with self._preview_condition:
            self._preview_consumers = max(0, self._preview_consumers - 1)

    def _maybe_publish_preview(self, frame) -> None:
        """Only encode preview images when a client actually consumes them."""
        with self._preview_condition:
            if self._preview_consumers <= 0:
                return
        target_fps = self._preview_target_fps
        if target_fps <= 0:
            return
        if target_fps > 0:
            now = time.perf_counter()
            interval = 1.0 / target_fps
            if now - self._preview_last_publish < interval:
                return
            self._preview_last_publish = now
        self._publish_preview(frame)

    def wait_for_preview(
        self,
        last_seq: int,
        timeout_s: float = 1.0,
    ) -> tuple[bytes | None, int]:
        """Block until a new preview frame is ready or timeout expires."""
        with self._preview_condition:
            if self._preview_seq <= last_seq and not self._stop_event.is_set():
                self._preview_condition.wait(timeout=timeout_s)
            return self._preview_frame, self._preview_seq

    def get_preview_health(self) -> dict[str, float | int | None]:
        """Return lightweight preview heartbeat metrics for web status polling."""
        with self._preview_condition:
            seq = self._preview_seq
            last_frame = self._preview_last_frame_monotonic
        age_s: float | None = None
        if last_frame > 0.0:
            age_s = max(0.0, time.monotonic() - last_frame)
        return {
            "preview_seq": seq,
            "preview_age_s": age_s,
        }

    def get_runtime_state(self) -> dict[str, object]:
        """Return the latest lightweight runtime state for web polling."""
        with self._lock:
            return dict(self._runtime_state)

    # -- main entry ------------------------------------------------------

    def run(self) -> None:
        if self._finish_complete_partials():
            return
        pending_targets = list(self._capture_targets)
        rollback = None

        while pending_targets and not self._stop_event.is_set():
            device, backend = pending_targets[0]
            self._active_device = device
            self._active_backend = backend
            self._fallback_targets = list(pending_targets[1:])
            self._set_runtime_state(
                active_device=device,
                active_backend=backend,
            )

            try:
                self._publish("status", {
                    "state": "opening",
                    "message": "Opening capture device...",
                })
                if self._offline_tune or self._profile.bits_per_channel in (4, 5):
                    warmup_xor()
                    warmup_rs()
                    if self._offline_tune:
                        for bits in (4, 5):
                            warmup_dense_rgb(bits)
                    else:
                        warmup_dense_rgb(self._profile.bits_per_channel)
                keep_alive = self._on_cap_return is not None and len(pending_targets) == 1
                cap = CaptureSource(
                    device,
                    width=self._profile.width,
                    height=self._profile.height,
                    fps=self._profile.target_fps,
                    backend=backend,
                    _precap=self._precap,
                    _keep_alive=keep_alive,
                )
                self._precap = None
                rollback = None
                self._publish("status", {
                    "state": "ready",
                    "message": (
                        f"Device opened: {cap.actual_width}x{cap.actual_height}"
                        f" @ {cap.actual_fps:.0f} FPS"
                    ),
                })

                with cap:
                    if not self._receive_from(cap):
                        return

                # Keep auto-receive from rearming on the trial's redundant tail.
                # Sender releases this worker by transfer id, even on cancellation.
                if self._trial_segments and self.get_runtime_state()["state"] == "complete":
                    self._stop_event.wait(15)
                if keep_alive and self._on_cap_return is not None:
                    raw = cap.detach()
                    if raw is not None and raw.isOpened():
                        self._on_cap_return(raw)
                return
            except _CaptureFallbackRequested:
                pending_targets = pending_targets[1:]
                # The driver may still be releasing the card when FFmpeg
                # opens it. Keep one way back only until the new open succeeds.
                if (isinstance(device, int) and backend == cv2.CAP_DSHOW
                        and str(pending_targets[0][0]).startswith("ffmpeg-dshow:")):
                    rollback = (device, backend)
                self._precap = None
                continue
            except Exception as exc:
                pending_targets = pending_targets[1:]
                self._precap = None
                if rollback is not None:
                    pending_targets.insert(0, rollback)
                    rollback = None
                if pending_targets:
                    self._publish("status", {
                        "state": "fallback",
                        "message": (
                            f"{exc} Retrying alternate capture target "
                            f"({self._describe_capture_target(*pending_targets[0])})."
                        ),
                    })
                    continue
                self._publish("error", {"message": str(exc)})
                break
            finally:
                with self._preview_condition:
                    self._preview_condition.notify_all()

    def _finish_complete_partials(self) -> bool:
        """Finalize segmented transfers that got every segment before a stop.

        Without this, a receiver stopped between the last segment write and the
        end of finalize leaves the data in ``.partial`` (a linked sender finds
        nothing missing). Runs before the capture device opens; this worker then
        ends like after any received file. Returns True when one was finished.
        """
        if (self._segment_store is None or self._calibrate_only
                or self._mode == "sequential"):
            return False
        events = self._new_fountain_session().finalize_complete_partials()
        for event in events:
            if event.kind == "complete":
                self._finish_file(dict(event.data), None)
            else:
                self._publish(event.kind, dict(event.data))
        return any(event.kind == "complete" for event in events)

    def _receive_from(self, cap) -> bool:
        """Calibrate, then receive a file (or stop, in calibrate-only mode).

        Returns False when calibration was interrupted before it succeeded.
        """
        if self._require_preflight and not self._start_on_saved_calibration(cap) \
                and not self._wait_for_preflight(cap):
            return False
        if self._offline_tune:
            with _capture_reader(cap, prefetch=True) as source:
                self._run_offline_tune(source)
            return True
        if self._calibrate_only:
            self._finish_calibration()
            return True
        dispatch = {
            "fountain": self._run_fountain,
            "sequential": self._run_sequential,
        }
        dispatch.get(self._mode, self._run_auto)(cap)
        return True

    def _run_offline_tune(self, cap) -> None:
        from hdmi_transfer.adapters.offline_tuning import QUICK_LIMIT, OfflineTuning

        sweep = OfflineTuning(self._profile)
        started = time.monotonic()
        deadline = started + 70
        while not self._stop_event.is_set() and time.monotonic() < deadline:
            ret, frame = cap.read()
            if not ret:
                time.sleep(0.001)
                continue
            self._maybe_publish_preview(frame)
            sized = self._ensure_size(frame)
            event = sweep.feed(
                self._sample_grid(sized, self._profile),
                lambda profile: self._sample_grid(sized, profile),
            )
            if event:
                # The sender announces the sweep length over HDMI. Do not
                # renew the deadline on each marker or require a shared LAN.
                if sweep.count > QUICK_LIMIT:
                    deadline = started + 230
                if event["state"] == "tuned":
                    if event["best"] and self._on_tuned:
                        try:
                            event["profile_saved"] = self._on_tuned(event)
                        except Exception:
                            log.exception("Saving offline measurement failed")
                            event["profile_saved"] = False
                    self._publish("stopped", event)
                    return
                self._publish("status", event)
        self._publish("stopped", {"message": "Measurement cancelled" if self._stop_event.is_set()
                                  else "Measurement timed out. Start again on both PCs."})

    def _start_on_saved_calibration(self, cap) -> bool:
        """Skip the calibration pattern when this sender PC has a saved geometry.

        The sender can then send data frames at once. Every data frame still
        carries its own CRC and the file its SHA-256, so a stale geometry only
        costs time: the fountain loop searches other geometries, and after a
        long silence it goes back to the calibration pattern.
        """
        if (self._force_recalibration or self._calibrate_only or self._sender_profile_id is None
                or self._mode != "fountain"):
            return False
        raw_frame = None
        while raw_frame is None and not self._stop_event.is_set():
            ret, frame = cap.read()
            if ret and frame is not None:
                raw_frame = frame
            else:
                time.sleep(0.001)
        if raw_frame is None:
            return False
        self._maybe_publish_preview(raw_frame)
        key = self._profile_calibration_key(self._profile, raw_frame.shape, self._sender_profile_id)
        sampling = self._calibration_store.load(key)
        if sampling is None:
            return False
        bpc = int(self._profile.bits_per_channel)
        self._sampling = sampling
        self._calibration_capture_shape = raw_frame.shape[:2]
        # An offline sender may still show its pattern for a moment: skip it.
        self._awaiting_payload = True
        self._calibration_protocol = get_protocol("sequential", profile=self._profile)
        self._direct_start = True
        self._publish("status", {
            "state": "preflight_ok",
            "message": f"Saved calibration used ({bpc} bpc). Ready for the file.",
            "preflight_required": True, "preflight_state": "ok", "preflight_stage": "done",
            "requested_transfer_bpc": bpc, "transfer_bpc": bpc,
            "calibration_state": "reused", "calibration_reused": True,
            "calibration_samples": 0, "direct_ready": True,
        })
        return True

    def _finish_calibration(self) -> None:
        bpc = int(self._profile.bits_per_channel)
        state = self.get_runtime_state()
        profile_id = state.get("matched_profile_id") or self._sender_profile_id
        if self._on_calibrated is not None:
            try:
                self._on_calibrated(profile_id, bpc)
            except Exception:
                log.exception("Saving the calibrated encoding failed")
        self._publish("calibrated", {
            "transfer_bpc": bpc,
            "sender_profile_id": profile_id,
            "calibration_state": state.get("calibration_state"),
        })
        self._publish("stopped", {
            "state": "calibrated",
            "message": f"Calibration complete ({bpc} bpc). Ready to receive.",
        })

    # -- fountain mode ---------------------------------------------------

    def _wait_for_preflight(self, cap: CaptureSource) -> bool:
        """Validate three distinct live calibration frames before receiving data.

        The sender emits calibration directly at the requested encoding. There
        is no ambiguous 1-bpc path stage. A stored geometry is only a first
        candidate: CRC-valid fresh frames must confirm it every time.
        """
        selected_bpc = int(self._profile.bits_per_channel)
        probe_candidates = []
        for bpc in [selected_bpc] + [b for b in SUPPORTED_BITS_PER_CHANNEL if b != selected_bpc]:
            profile = replace(self._profile, bits_per_channel=bpc)
            probe_candidates.append((bpc, profile, get_protocol("sequential", profile=profile)))
        # A standalone sender cannot announce a display change over HTTP.
        # The two automatic grids share a raster and geometry search. Prefer
        # the configured grid, then check the other one before scanning depths.
        if self._auto_display and self._profile.name in ("hd1", "balanced"):
            alternate, bits = ("balanced", 2) if self._profile.name == "hd1" else ("hd1", 5)
            profile = replace(PROFILES[alternate], bits_per_channel=bits)
            probe_candidates.insert(1, (bits, profile, get_protocol("sequential", profile=profile)))
        geometry_candidates = self._build_geometry_candidates(self._profile)
        geometry_cursor = 0
        hints: dict[str, tuple[int, int, float, float] | None] = {}
        other_hints: dict[str, list[tuple[int, str, tuple[int, int, float, float]]]] = {}
        current: dict[str, tuple[int, int, float, float]] = {}
        stable_match = None
        unique_frames: set[int] = set()
        incomplete_frames = 0
        frames_captured = 0
        low_signal_streak = 0
        low_signal_since = None
        wait_started_at = time.time()
        last_waiting_emit = 0.0
        self._sampling = (0, 0, 1.0, 1.0)
        self._publish("status", {
            "state": "preflight_wait", "message": "Waiting for the sender...",
            "preflight_required": True, "preflight_state": "waiting",
            "preflight_stage": "transfer", "requested_transfer_bpc": selected_bpc,
            "transfer_bpc": None, "calibration_state": "checking",
            "calibration_reused": False, "calibration_samples": 0,
        })
        while not self._stop_event.is_set():
            ret, raw_frame = cap.read()
            if not ret:
                time.sleep(0.001)
                continue
            frames_captured += 1
            self._maybe_publish_preview(raw_frame)
            now = time.time()
            low_signal_streak, low_signal_since, low_signal_duration_s = self._update_low_signal_state(
                raw_frame, low_signal_streak, low_signal_since, now,
            )
            if now - last_waiting_emit >= 1.0:
                last_waiting_emit = now
                # A saved geometry is reused as is: fresh frames only confirm it,
                # nothing is recalibrated. Say so instead of "checking".
                calibration_saved = any(hint is not None for hint in hints.values())
                self._publish("status", {
                    "state": "preflight_wait",
                    "message": (
                        "Saved calibration ready. Waiting for the sender..."
                        if calibration_saved else "Waiting for the sender's calibration pattern..."
                    ),
                    "calibration_saved": calibration_saved,
                    "calibration_state": "incomplete" if incomplete_frames >= 3 else "checking",
                    "frames_captured": frames_captured,
                    "preflight_state": "waiting", "preflight_stage": "transfer",
                    "low_signal_streak": low_signal_streak,
                    "low_signal_duration_s": round(low_signal_duration_s, 2),
                    "low_signal_detected": self._is_low_signal_detected(low_signal_duration_s, low_signal_streak),
                })
            frame = self._ensure_size(raw_frame)
            matched = False
            incomplete = False
            for bpc, profile, protocol in probe_candidates:
                key = self._profile_calibration_key(profile, raw_frame.shape, self._sender_profile_id)
                if key not in hints:
                    hints[key] = None if self._force_recalibration else self._calibration_store.load(key)
                    current[key] = hints[key] or (0, 0, 1.0, 1.0)
                    other_hints[key] = [] if self._force_recalibration else [
                        (pid, other_key, hint)
                        for pid in self._fallback_profile_ids
                        for other_key in [self._profile_calibration_key(profile, raw_frame.shape, pid)]
                        for hint in [self._calibration_store.load(other_key)]
                        if hint is not None
                    ]
                self._sampling = current[key]

                def decode_calibration(sampled):
                    nonlocal incomplete
                    if not has_calibration_tag(sampled, profile):
                        return None
                    decoded = protocol.decode_frame(sampled)
                    if is_calibration_frame_valid(sampled, profile, decoded):
                        return decoded
                    # A taskbar can cover the bottom while the START header
                    # and its CRC are intact. Count captures, not sample tries.
                    if is_preflight_start_result(decoded):
                        incomplete = True
                    return None

                # Another sender PC's saved geometry is tried before any image search.
                result, sampling, match_pid, match_key = None, None, self._sender_profile_id, key
                if other_hints[key]:
                    for pid, other_key, hint in [(match_pid, key, current[key])] + other_hints[key]:
                        candidate = decode_calibration(self._sample_grid(frame, profile, hint))
                        if is_preflight_start_result(candidate) and candidate.frame_index is not None:
                            result, sampling, match_pid, match_key = candidate, hint, pid, other_key
                            break
                if result is None:
                    match_pid, match_key = self._sender_profile_id, key
                    result, geometry_cursor, sampling = self._decode_with_sampling_fallbacks(
                        frame, profile, decode_calibration, geometry_candidates, geometry_cursor,
                    )
                if not is_preflight_start_result(result) or result.frame_index is None:
                    continue
                sampling = sampling or self._sampling
                if match_key == key:
                    current[key] = sampling
                match = (match_key, sampling)
                if stable_match != match:
                    unique_frames.clear()
                    stable_match = match
                unique_frames.add(result.frame_index)
                matched = True
                matched_hint = hints[key] if match_key == key else next(
                    hint for pid, other_key, hint in other_hints[key] if other_key == match_key
                )
                reused = matched_hint is not None and sampling == matched_hint
                self._set_runtime_state(
                    calibration_state="checking" if reused else "calibrating",
                    calibration_reused=False, calibration_samples=len(unique_frames),
                )
                if len(unique_frames) < 3:
                    break
                self._sampling = sampling
                self._profile = profile
                self._awaiting_payload = True
                self._calibration_protocol = protocol
                self._calibration_capture_shape = raw_frame.shape[:2]
                saved = self._calibration_store.save(match_key, sampling, sender_profile=match_pid)
                calibration_state = "reused" if reused else ("saved" if saved else "validated")
                matched_profile_id = match_pid if match_pid != self._sender_profile_id else None
                if matched_profile_id is not None:
                    self._set_runtime_state(matched_profile_id=matched_profile_id)
                self._publish("status", {
                    "state": "preflight_ok",
                    "message": self._preflight_detected_message(
                        selected_bpc=selected_bpc, detected_bpc=bpc, sampling=sampling,
                    ),
                    "frames_captured": frames_captured,
                    "preflight_required": True, "preflight_state": "ok",
                    "preflight_stage": "done", "requested_transfer_bpc": selected_bpc,
                    "transfer_profile": profile.name, "transfer_bpc": bpc, "calibration_state": calibration_state,
                    "calibration_reused": reused, "calibration_samples": len(unique_frames),
                    "low_signal_streak": 0, "low_signal_duration_s": 0.0,
                    "low_signal_detected": False, "matched_profile_id": matched_profile_id,
                })
                return True
            incomplete_frames = incomplete_frames + 1 if incomplete and not matched else 0
            if not matched:
                stable_match = None
                unique_frames.clear()
                self._set_runtime_state(
                    calibration_state="incomplete" if incomplete_frames >= 3 else "calibrating",
                    calibration_samples=0,
                )
            self._maybe_request_runtime_fallback(
                protocol_name="preflight", frames_captured=frames_captured,
                has_progress=False, low_signal_streak=low_signal_streak,
                low_signal_duration_s=low_signal_duration_s,
                no_progress_duration_s=max(0.0, now - wait_started_at),
            )
        self._publish("stopped", {"message": "Stopped by user", "frames_captured": frames_captured})
        return False

    def _new_fountain_session(self) -> ReceiveSession:
        """A fresh session per receive run: ids it ignored after an error are retried."""
        return ReceiveSession(
            mode="fountain", profile=self._profile, progress_interval_s=0.2,
            segment_store=self._segment_store,
            write_budget=segment_write_budget() if (
                not self._trial and self._profile.block_size == 1 and self._profile.bits_per_channel >= 4
            ) else 0,
            is_transfer_completed=self._is_transfer_completed,
        )

    def _fountain_decoder(self, session: ReceiveSession):
        """Decode v3 (segmented) first, then v2, unless the session already chose one."""
        protocol = get_protocol("fountain", profile=self._profile)
        segmented = (
            get_protocol("segmented", profile=self._profile)
            if self._segment_store is not None else None
        )

        def decode(sampled):
            v2_running = session.detected_protocol == "fountain" and session.has_progress
            if segmented is not None and not v2_running:
                result = segmented.decode_frame(sampled)
                if result.is_valid or session.detected_protocol == "segmented":
                    return result
            return protocol.decode_frame(sampled)

        return decode

    def _run_fountain(self, cap: CaptureSource, *, first_frame=None) -> None:
        session = self._new_fountain_session()

        last_frame = 0

        def process(result, frames_captured):
            nonlocal last_frame
            last_frame = frames_captured
            if self.stop_reason is not None:
                return False
            if self._trial_segments and (
                result.segmented is None or not self._trial_segments.observe(result.segmented)
            ):
                return False
            protocol_name = "segmented" if result.segmented is not None else "fountain"
            return publish(session.feed_frame_result(protocol_name, result), frames_captured)

        def publish(events, frames_captured):
            for event in events:
                data = dict(event.data)
                data["frames_captured"] = frames_captured

                if event.kind != "complete":
                    self._publish(event.kind, data)
                    continue
                file_content = data.pop("file_content", None)
                self._finish_file(data, None if file_content is None else bytes(file_content))
                return True
            return False

        try:
            with FountainPipeline(
                process, self._profile.bits_per_frame // 8,
                idle=lambda: publish(session.poll_writes(), last_frame),
            ) as pipeline:
                # A 1 px decode can occupy most of the 16.7 ms frame interval.
                # Read ahead independently, and join before returning the card.
                dense = self._profile.block_size == 1 and self._profile.bits_per_channel >= 4
                # Up to 200 ms of raw frames on a roomy 1080p60 receiver.
                # Keep the small ring for low memory, larger frames and tuning.
                depth = 12 if pipeline.capacity >= 64 and self._profile.height <= 1080 else 4
                with _capture_reader(cap, prefetch=dense, buffer_size=depth) as source:
                    # Keep Auto's detection frame outside the dropping ring.
                    if first_frame is not None:
                        source = _FirstFrameCapture(first_frame, source)
                    frames_captured = self._capture_fountain(source, session, pipeline)
        finally:
            session.close()
        if not pipeline.completed and self._stop_event.is_set():
            self._publish("stopped", {
                "message": "Stopped by user",
                "frames_captured": frames_captured,
            })

    def _capture_fountain(self, cap, session: ReceiveSession, pipeline: FountainPipeline) -> int:
        decode_frame = self._fountain_decoder(session)
        frames_captured = 0
        invalid = calibration = decoded = partial_zones = 0
        max_decode_ns = total_decode_ns = 0
        stats_start = last_report = time.perf_counter()

        def report_capture() -> None:
            self._set_runtime_state(capture_stats={
                **pipeline.stats(),
                **session.write_stats(),
                "elapsed_s": round(time.perf_counter() - stats_start, 3),
                "read": frames_captured,
                "ring_dropped": getattr(cap, "dropped_frames", 0),
                "calibration": calibration,
                "invalid": invalid,
                "valid": decoded,
                "partial_zones": partial_zones,
                "mean_decode_ms": round(total_decode_ns / max(1, decoded + invalid) / 1e6, 3),
                "max_decode_ms": round(max_decode_ns / 1e6, 3),
            })

        low_signal_streak = 0
        low_signal_since: float | None = None
        last_waiting_emit = 0.0
        started_at = time.time()
        geometry_candidates = self._build_geometry_candidates(self._profile)
        geometry_cursor = 0
        picture_since: float | None = None  # first undecoded non-blank frame

        self._publish("status", {
            "state": "waiting",
            "message": "Waiting for fountain droplets...",
            "protocol": "fountain",
            "direct_ready": self._direct_start,
        })

        while not self._stop_event.is_set() and not pipeline.finished.is_set():
            tick = time.perf_counter()
            if tick - last_report >= 1:
                report_capture()
                last_report = tick
            ret, frame = cap.read()
            if not ret:
                time.sleep(0.001)
                continue

            frames_captured += 1

            self._maybe_publish_preview(frame)
            now = time.time()
            if session.detected_protocol is None and (now - last_waiting_emit) >= 1.0:
                last_waiting_emit = now
                self._publish("status", {
                    "state": "waiting",
                    "message": (
                        "Waiting for fountain droplets... "
                        f"({frames_captured:,} frames scanned)"
                    ),
                    "frames_captured": frames_captured,
                    "protocol": "fountain",
                })

            frame = self._ensure_size(frame)
            if self._is_calibration_tail(frame):
                calibration += 1
                continue
            decode_start = time.perf_counter_ns()
            result, geometry_cursor, _ = self._decode_with_sampling_fallbacks(
                frame,
                self._profile,
                decode_frame,
                geometry_candidates,
                geometry_cursor,
            )

            decode_ns = time.perf_counter_ns() - decode_start
            total_decode_ns += decode_ns
            max_decode_ns = max(max_decode_ns, decode_ns)
            if result is None or not result.is_valid or result.data is None:
                invalid += 1
                # Valid CRC-checked data already proves the signal is present.
                # Reserve the full-frame grayscale scan for failed decodes.
                low_signal_streak, low_signal_since, low_signal_duration_s = (
                    self._update_low_signal_state(frame, low_signal_streak, low_signal_since, now)
                )
                if self._direct_start and not session.has_progress:
                    if low_signal_streak:
                        picture_since = None
                    elif picture_since is None:
                        picture_since = now
                    elif now - picture_since >= _DIRECT_START_STALE_AFTER_S:
                        if not self._recalibrate_after_stale_start(cap):
                            report_capture()
                            return frames_captured
                        picture_since = None
                        started_at = time.time()
                        continue
                self._maybe_request_runtime_fallback(
                    protocol_name="fountain",
                    frames_captured=frames_captured,
                    has_progress=session.has_progress,
                    low_signal_streak=low_signal_streak,
                    low_signal_duration_s=low_signal_duration_s,
                    no_progress_duration_s=max(0.0, now - started_at),
                )
                continue

            low_signal_streak = 0
            low_signal_since = None
            self._awaiting_payload = False
            decoded += 1
            data = result.segmented.data if result.segmented else None
            if data and data.zones is not None and data.zones != (1 << SEG_ZONE_COUNT) - 1:
                partial_zones += 1
            pipeline.submit(result, frames_captured)
        report_capture()
        return frames_captured

    def _recalibrate_after_stale_start(self, cap) -> bool:
        """The saved geometry decoded nothing: wait for a calibration pattern."""
        log.info("Saved calibration decoded nothing for %.0f s; waiting for the pattern",
                 _DIRECT_START_STALE_AFTER_S)
        self._direct_start = False
        self._force_recalibration = True
        self._awaiting_payload = False
        self._publish("status", {
            "state": "preflight_wait",
            "message": "Nothing decoded with the saved calibration. Calibrating again...",
            "preflight_required": True, "preflight_state": "waiting",
            "calibration_state": "calibrating", "direct_ready": False,
        })
        return self._wait_for_preflight(cap)

    # -- sequential mode -------------------------------------------------

    def _run_sequential(self, cap: CaptureSource) -> None:
        protocol = get_protocol("sequential", profile=self._profile)
        session = ReceiveSession(mode="sequential", profile=self._profile)
        frames_captured = 0
        low_signal_streak = 0
        low_signal_since: float | None = None
        started_at = time.time()
        geometry_candidates = self._build_geometry_candidates(self._profile)
        geometry_cursor = 0

        self._publish("status", {
            "state": "waiting",
            "message": "Waiting for sequential frames...",
            "protocol": "sequential",
        })

        while not self._stop_event.is_set():
            ret, frame = cap.read()
            if not ret:
                time.sleep(0.001)
                continue

            frames_captured += 1

            self._maybe_publish_preview(frame)
            now = time.time()
            low_signal_streak, low_signal_since, low_signal_duration_s = (
                self._update_low_signal_state(
                    frame,
                    low_signal_streak,
                    low_signal_since,
                    now,
                )
            )
            frame = self._ensure_size(frame)
            result, geometry_cursor, _ = self._decode_with_sampling_fallbacks(
                frame,
                self._profile,
                protocol.decode_frame,
                geometry_candidates,
                geometry_cursor,
            )

            if result is None or not result.is_valid:
                self._maybe_request_runtime_fallback(
                    protocol_name="sequential",
                    frames_captured=frames_captured,
                    has_progress=session.has_progress,
                    low_signal_streak=low_signal_streak,
                    low_signal_duration_s=low_signal_duration_s,
                    no_progress_duration_s=max(0.0, now - started_at),
                )
                continue
            if is_preflight_start_result(result):
                continue

            low_signal_streak = 0
            low_signal_since = None
            events = session.feed_frame_result("sequential", result)
            for event in events:
                data = dict(event.data)
                data["frames_captured"] = frames_captured

                if event.kind in {"status", "progress"}:
                    self._publish(event.kind, data)
                    continue

                self._finish_file(data, bytes(data.pop("file_content")))
                return

        self._publish("stopped", {
            "message": "Stopped by user",
            "frames_captured": frames_captured,
        })

    # -- auto-detect mode ------------------------------------------------

    def _run_auto(self, cap: CaptureSource) -> None:
        selected_bpc = int(self._profile.bits_per_channel)
        candidate_bpcs = [selected_bpc] + [b for b in SUPPORTED_BITS_PER_CHANNEL if b != selected_bpc]
        probe_candidates: list[tuple[int, ResolutionProfile, object, object, object]] = []
        for bpc in candidate_bpcs:
            profile = (
                self._profile
                if bpc == selected_bpc
                else replace(self._profile, bits_per_channel=bpc)
            )
            probe_candidates.append((
                bpc,
                profile,
                get_protocol("sequential", profile=profile),
                get_protocol("fountain", profile=profile),
                get_protocol("segmented", profile=profile)
                if self._segment_store is not None else None,
            ))
        geometry_candidates = self._build_geometry_candidates(self._profile)
        geometry_cursor = 0

        self._publish("status", {
            "state": "probing",
            "message": "Auto-detecting protocol and bpc...",
        })

        frames_probed = 0
        black_streak = 0
        no_signal_reported = False
        while not self._stop_event.is_set():
            ret, frame = cap.read()
            if not ret:
                time.sleep(0.001)
                continue

            self._maybe_publish_preview(frame)

            raw_frame = frame
            frame = self._ensure_size(raw_frame)
            if self._is_calibration_tail(frame):
                continue
            frames_probed += 1
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            if float(gray.mean()) < 1.5 and float(gray.std()) < 1.0:
                black_streak += 1
                if black_streak >= 90 and not no_signal_reported:
                    no_signal_reported = True
                    self._publish("status", {
                        "state": "no_signal",
                        "message": (
                            "No video signal detected (black frames). "
                            "Check Elgato source/duplication."
                        ),
                    })
            else:
                black_streak = 0
                if no_signal_reported:
                    no_signal_reported = False
                    self._publish("status", {
                        "state": "probing",
                        "message": "Signal restored. Auto-detecting protocol and bpc...",
                    })

            for bpc, profile, seq, fount, segmented in probe_candidates:
                detected = [None]

                def decode_sample(sampled):
                    sequential = seq.decode_frame(sampled)
                    if sequential.is_valid and not is_preflight_start_result(sequential):
                        detected[0] = "sequential"
                        return sequential
                    if segmented is not None:
                        v3 = segmented.decode_frame(sampled)
                        if v3.is_valid:
                            detected[0] = "segmented"
                            return v3
                    fountain = fount.decode_frame(sampled)
                    if fountain.is_valid:
                        detected[0] = "fountain"
                    return fountain

                result, geometry_cursor, sampling = self._decode_with_sampling_fallbacks(
                    frame, profile, decode_sample, geometry_candidates, geometry_cursor,
                )
                if result is None or not result.is_valid:
                    continue
                self._profile = profile
                protocol_name = detected[0]
                self._publish("status", {
                    "state": "detected",
                    "message": self._detected_message(
                        protocol_name=protocol_name.title(), selected_bpc=selected_bpc,
                        detected_bpc=bpc, sampling=self._sampling,
                    ),
                    "protocol": protocol_name,
                })
                # Detection must not consume the first payload/START packet.
                if protocol_name == "sequential":
                    self._run_sequential(_FirstFrameCapture(raw_frame, cap))
                else:  # Fountain v2 and segmented v3 share the fountain loop.
                    self._run_fountain(cap, first_frame=raw_frame)
                return

            # Only failed payload probes count toward switching devices.
            # A long, valid calibration pattern is not a no-progress failure.
            self._maybe_request_runtime_fallback(
                protocol_name="auto",
                frames_captured=frames_probed,
                has_progress=False,
                low_signal_streak=black_streak,
            )

        self._publish("stopped", {
            "message": "Stopped by user",
            "frames_captured": frames_probed,
        })

    # -- helpers ---------------------------------------------------------

    def _is_calibration_tail(self, frame) -> bool:
        # Offline senders keep the pattern visible until the user confirms.
        # Do not search other geometries while this already-validated signal
        # is still on screen. Once payload starts this extra probe disappears.
        if not self._awaiting_payload or self._calibration_protocol is None:
            return False
        sampled = sample_grid(frame, self._profile, self._sampling)
        return is_preflight_start_result(self._calibration_protocol.decode_frame(sampled))

    def _profile_calibration_key(self, profile: ResolutionProfile, capture_shape, sender_profile) -> str:
        return calibration_key(
            device_identity=self._device_identity, open_device=self._active_device,
            backend=self._active_backend, profile=profile, capture_shape=capture_shape,
            sender_profile=sender_profile,
        )

    def _ensure_size(self, frame):
        if (self._calibration_capture_shape is not None
                and frame.shape[:2] != self._calibration_capture_shape):
            # A new capture size changes the cache identity. CRC-based fallback
            # may recover the ongoing transfer, but its old hint is no longer
            # described as calibrated and is never saved under the new size.
            self._calibration_capture_shape = None
            self._sampling = (0, 0, 1.0, 1.0)
            self._set_runtime_state(calibration_state="calibrating", calibration_reused=False)
        return ensure_frame_size(frame, self._profile)

    def _decode_with_sampling_fallbacks(
        self,
        frame,
        profile: ResolutionProfile,
        decode_frame,
        geometry_candidates: list[tuple[int, int, float, float]],
        geometry_cursor: int,
        *,
        extra_candidates: int = 5,
    ):
        result, geometry_cursor, matched_sampling = decode_with_sampling_fallbacks(
            frame,
            profile,
            decode_frame,
            self._sampling,
            geometry_candidates,
            geometry_cursor,
            extra_candidates=extra_candidates,
        )
        if matched_sampling is not None:
            self._sampling = matched_sampling
        return result, geometry_cursor, matched_sampling

    def _sample_grid(
        self,
        frame,
        profile: ResolutionProfile,
        sampling: tuple[int, int, float, float] | None = None,
    ):
        return sample_grid(frame, profile, sampling or self._sampling)

    def _build_geometry_candidates(
        self,
        profile: ResolutionProfile,
    ) -> list[tuple[int, int, float, float]]:
        return build_geometry_candidates(profile)

    def _estimate_sampling_from_frame(
        self,
        frame,
        profile: ResolutionProfile,
    ) -> tuple[int, int, float, float] | None:
        return estimate_sampling_from_frame(frame, profile)

    def _detected_message(
        self,
        protocol_name: str,
        selected_bpc: int,
        detected_bpc: int,
        sampling: tuple[int, int, float, float],
    ) -> str:
        ox, oy, sx, sy = sampling
        geom_suffix = ""
        if sampling != (0, 0, 1.0, 1.0):
            geom_suffix = (
                f" | geometry offset=({ox},{oy}) scale=({sx:.4f},{sy:.4f})"
            )
        if detected_bpc != selected_bpc:
            return (
                f"{protocol_name} protocol detected (bpc={detected_bpc}) "
                f"— switching from bpc={selected_bpc}{geom_suffix}"
            )
        return f"{protocol_name} protocol detected (bpc={detected_bpc}){geom_suffix}"

    def _preflight_detected_message(
        self,
        *,
        selected_bpc: int,
        detected_bpc: int,
        sampling: tuple[int, int, float, float],
        keep_transfer_profile: bool = False,
    ) -> str:
        ox, oy, sx, sy = sampling
        geom_suffix = ""
        if sampling != (0, 0, 1.0, 1.0):
            geom_suffix = (
                f" | geometry offset=({ox},{oy}) scale=({sx:.4f},{sy:.4f})"
            )
        if keep_transfer_profile:
            return (
                "HDMI preflight detected on capture path "
                f"(safe bpc={detected_bpc}) — keeping transfer bpc={selected_bpc}"
                f"{geom_suffix}"
            )
        if detected_bpc != selected_bpc:
            return (
                "HDMI preflight detected on capture path "
                f"(bpc={detected_bpc}) — switching from bpc={selected_bpc}"
                f"{geom_suffix}"
            )
        return f"HDMI preflight detected on capture path (bpc={detected_bpc}){geom_suffix}"

    def _update_low_signal_streak(self, frame, streak: int) -> int:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        if float(gray.mean()) < 3.0 and float(gray.std()) < 2.0:
            return streak + 1
        return 0

    def _update_low_signal_state(
        self,
        frame,
        streak: int,
        started_at: float | None,
        now: float,
    ) -> tuple[int, float | None, float]:
        streak = self._update_low_signal_streak(frame, streak)
        if streak <= 0:
            return 0, None, 0.0
        if started_at is None:
            started_at = now
        return streak, started_at, max(0.0, now - started_at)

    def _is_low_signal_detected(self, duration_s: float, streak: int) -> bool:
        return streak > 0 and duration_s >= _LOW_SIGNAL_DETECTED_AFTER_S

    def _maybe_request_runtime_fallback(
        self,
        *,
        protocol_name: str,
        frames_captured: int,
        has_progress: bool,
        low_signal_streak: int,
        low_signal_duration_s: float = 0.0,
        no_progress_duration_s: float = 0.0,
    ) -> None:
        if self._active_backend != cv2.CAP_DSHOW:
            return
        if not self._has_runtime_fallback_target():
            return
        if has_progress:
            return
        if low_signal_streak > 0 and low_signal_duration_s >= _RUNTIME_FALLBACK_LOW_SIGNAL_AFTER_S:
            self._request_capture_fallback(
                "Current DSHOW source is black or low-signal.",
            )
        # A visible desktop can precede the sender by minutes. Opening the
        # same card via FFmpeg on a timer can lose 1 px colour detail.
        next_source, _ = self._fallback_targets[0]
        if (
            (protocol_name == "preflight" or self._awaiting_payload)
            and isinstance(self._active_device, int)
            and isinstance(next_source, str)
            and next_source.startswith("ffmpeg-dshow:")
        ):
            return
        if no_progress_duration_s >= _RUNTIME_FALLBACK_NO_PROGRESS_AFTER_S or frames_captured >= 360:
            self._request_capture_fallback(
                f"No decodable {protocol_name} frames found on current DSHOW source.",
            )

    def _has_runtime_fallback_target(self) -> bool:
        if not self._fallback_targets:
            return False
        if not self._restrict_runtime_fallback_to_dshow:
            return True
        return any(backend == cv2.CAP_DSHOW for _, backend in self._fallback_targets)

    def _request_capture_fallback(self, reason: str) -> None:
        if not self._fallback_targets:
            return
        next_device, next_backend = self._fallback_targets[0]
        self._publish("status", {
            "state": "fallback",
            "message": (
                f"{reason} Retrying alternate capture target "
                f"({self._describe_capture_target(next_device, next_backend)})."
            ),
        })
        raise _CaptureFallbackRequested(reason)

    def _describe_capture_target(self, device: int | str, backend: int | None) -> str:
        if isinstance(device, str) and device.startswith("ffmpeg-dshow:"):
            return f"{device.split(':', 1)[1]} via ffmpeg+dshow"
        if backend == cv2.CAP_DSHOW:
            return f"source {device} via DSHOW"
        if backend == cv2.CAP_MSMF:
            return f"source {device} via MSMF"
        if backend is None:
            return f"source {device}"
        return f"source {device} via backend {backend}"

    def _set_runtime_state(self, **kwargs: object) -> None:
        with self._lock:
            self._runtime_state.update(kwargs)

    def _mirror_runtime_state(self, event_type: str, data: dict) -> None:
        updates: dict[str, object] = {
            "preflight_required": self._require_preflight,
            "active_device": self._active_device,
            "active_backend": self._active_backend,
            "last_event_type": event_type,
        }
        if event_type == "status":
            updates.update(data)
            updates.setdefault(
                "preflight_state",
                self._runtime_state.get("preflight_state", "disabled"),
            )
        elif event_type == "progress":
            updates.update(data)
            updates.setdefault(
                "state",
                self._runtime_state.get("state", "receiving"),
            )
            updates.setdefault(
                "message",
                self._runtime_state.get("message", ""),
            )
        elif event_type == "complete":
            updates.update(data)
            updates.update({
                "state": "complete",
                "message": f"Complete: {data.get('filename', 'output')}",
                "protocol": data.get("protocol"),
            })
        elif event_type == "error":
            updates.update(data)
            updates.update({
                "state": "error",
                "message": data.get("message", "Error"),
            })
        elif event_type == "calibrated":
            updates.update({"state": "calibrated", "transfer_bpc": data.get("transfer_bpc")})
        elif event_type == "stopped":
            updates.update(data)
            updates.update({
                "state": data.get("state", "stopped"),
                "message": data.get("message", "Stopped"),
            })
        self._set_runtime_state(**updates)
