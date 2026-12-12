from __future__ import annotations

import cv2
import numpy as np


class _FakeVideoCapture:
    def __init__(self, frames: list[np.ndarray | None], *, opened: bool = True) -> None:
        self._frames = list(frames)
        self._opened = opened
        self._width = 640
        self._height = 480
        self._fps = 30.0

    def isOpened(self) -> bool:
        return self._opened

    def set(self, prop: int, value: float) -> None:
        if prop == cv2.CAP_PROP_FRAME_WIDTH:
            self._width = int(value)
        elif prop == cv2.CAP_PROP_FRAME_HEIGHT:
            self._height = int(value)
        elif prop == cv2.CAP_PROP_FPS:
            self._fps = float(value)

    def get(self, prop: int) -> float:
        if prop == cv2.CAP_PROP_FRAME_WIDTH:
            return float(self._width)
        if prop == cv2.CAP_PROP_FRAME_HEIGHT:
            return float(self._height)
        if prop == cv2.CAP_PROP_FPS:
            return float(self._fps)
        return 0.0

    def read(self) -> tuple[bool, np.ndarray | None]:
        if not self._frames:
            return False, None
        frame = self._frames.pop(0)
        if frame is None:
            return False, None
        return True, frame

    def release(self) -> None:
        self._opened = False


def test_capture_source_accepts_black_dshow_frames_when_reads_succeed(monkeypatch):
    from hdmi_transfer.receiver.capture.source import CaptureSource

    black = np.zeros((1080, 1920, 3), dtype=np.uint8)

    monkeypatch.setattr(
        cv2,
        "VideoCapture",
        lambda source, backend: _FakeVideoCapture([black.copy() for _ in range(8)]),
    )

    cap = CaptureSource(3, width=1920, height=1080, fps=60, backend=cv2.CAP_DSHOW)

    assert cap.actual_width == 1920
    assert cap.actual_height == 1080
    cap.release()


def test_capture_source_rejects_dshow_when_no_frames_are_read(monkeypatch):
    from hdmi_transfer.receiver.capture.source import CaptureSource

    monkeypatch.setattr(
        cv2,
        "VideoCapture",
        lambda source, backend: _FakeVideoCapture([None for _ in range(8)]),
    )

    try:
        CaptureSource(3, width=1920, height=1080, fps=60, backend=cv2.CAP_DSHOW)
    except RuntimeError as exc:
        assert "Could not open video source 3" in str(exc)
    else:
        raise AssertionError("CaptureSource should reject DSHOW sources with no readable frames")


def test_capture_source_opens_named_ffmpeg_dshow_source(monkeypatch):
    from hdmi_transfer.receiver.capture.source import CaptureSource

    frame = np.arange(4 * 2 * 3, dtype=np.uint8).reshape((2, 4, 3))
    frame_bytes = frame.tobytes()

    class _FakePipe:
        def __init__(self, payload: bytes) -> None:
            self._payload = bytearray(payload)
            self.closed = False

        def readinto(self, dest) -> int:
            count = min(len(dest), len(self._payload), 5)
            dest[:count] = self._payload[:count]
            del self._payload[:count]
            return count

        def close(self) -> None:
            self.closed = True

    class _FakeProcess:
        def __init__(self, cmd, **kwargs) -> None:
            self.cmd = cmd
            self.stdout = _FakePipe(frame_bytes * 3)
            self.stderr = _FakePipe(b"")
            self._returncode = None

        def poll(self):
            return self._returncode

        def wait(self, timeout=None):
            self._returncode = 0
            return 0

        def terminate(self):
            self._returncode = 0

        def kill(self):
            self._returncode = -9

    created = {}

    def fake_popen(cmd, **kwargs):
        created["cmd"] = cmd
        return _FakeProcess(cmd, **kwargs)

    monkeypatch.setattr(cv2, "VideoCapture", lambda *args, **kwargs: (_ for _ in ()).throw(
        AssertionError("cv2.VideoCapture should not be used for ffmpeg-dshow named sources"),
    ))
    import subprocess

    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    cap = CaptureSource(
        "ffmpeg-dshow:Elgato 4K X",
        width=4,
        height=2,
        fps=60,
        backend=cv2.CAP_DSHOW,
    )

    ret, decoded = cap.read()

    assert created["cmd"][:6] == [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-fflags",
        "nobuffer",
    ]
    assert "video=Elgato 4K X" in created["cmd"]
    assert not cap.can_prefetch
    assert cap.actual_width == 4
    assert cap.actual_height == 2
    assert ret is True
    assert np.array_equal(decoded, frame)
    cap.release()


def test_ffmpeg_fragmented_reads_do_not_expose_partial_or_reused_frames():
    import io

    from hdmi_transfer.receiver.capture.source import _FFmpegDshowCapture

    capture = object.__new__(_FFmpegDshowCapture)
    capture._closed = False
    stream = io.BytesIO(bytes(range(53)))
    first, second = [np.empty((2, 4, 3), dtype=np.uint8) for _ in range(2)]
    assert capture._read_frame(stream, first)
    assert capture._read_frame(stream, second)
    assert first.tobytes() == bytes(range(24))
    assert second.tobytes() == bytes(range(24, 48))
    assert not capture._read_frame(stream, second)
    capture._closed = True
    assert not capture._read_frame(io.BytesIO(bytes(24)), first)


def test_ffmpeg_disconnect_reaches_worker_after_last_complete_frame(monkeypatch):
    import io
    import subprocess
    from types import SimpleNamespace

    import pytest
    from hdmi_transfer.receiver.capture.source import _FFmpegDshowCapture

    class InterruptedPipe(io.BytesIO):
        def readinto(self, dest):
            if self.tell() == 24:
                raise BrokenPipeError("signal lost")
            return super().readinto(dest)

    process = SimpleNamespace(stdout=InterruptedPipe(bytes(range(24))), poll=lambda: 1)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: process)
    camera = _FFmpegDshowCapture("capture", 4, 2, 60)
    try:
        camera._reader.join(2)
        ok, image = camera.read(timeout_s=0)
        assert ok and image.tobytes() == bytes(range(24))
        with pytest.raises(OSError, match="signal lost"):
            camera.read(timeout_s=0)
    finally:
        camera.release()
