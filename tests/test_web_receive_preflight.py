from __future__ import annotations

from dataclasses import replace

import cv2
import pytest

import hdmi_transfer.interfaces.web.app_factory as server
from hdmi_transfer.core.config import PROFILES


class _FakeRegistry:
    def __init__(self, device: dict) -> None:
        self._device = device

    def get_backend(self, device_idx: int) -> int | None:
        if device_idx != self._device["index"]:
            return None
        return self._device["backend"]

    def get_device(self, device_idx: int) -> dict | None:
        if device_idx != self._device["index"]:
            return None
        return dict(self._device)

    def list_devices(self) -> list[dict]:
        return [dict(self._device)]


class _FakeCaptureManager:
    def release(self) -> None:
        return None

    def wait_until_ready(self, timeout: float = 0.0) -> bool:
        return False

    def take(self, device: int):
        return None, None

    def return_capture(self, **kwargs) -> None:
        return None


@pytest.mark.parametrize("bpc", [None, True, 5.5, "invalid"])
def test_invalid_encoding_is_rejected_before_stopping_the_receiver(tmp_path, bpc):
    app = server.create_app(output_dir=str(tmp_path), runtime=False)
    active = app._receiver_worker = object()
    response = app.test_client().post("/api/receive/start", json={"bpc": bpc})
    assert response.status_code == 400
    assert app._receiver_worker is active


@pytest.mark.parametrize("bpc,expected", [(1, 1), (5, 5), ("5", 5), (6, 2)])
def test_api_receive_start_passes_explicit_preflight_flag(monkeypatch, tmp_path, bpc, expected) -> None:
    app = server.create_app(output_dir=str(tmp_path), runtime=False)
    app._device_registry = _FakeRegistry({
        "index": 4,
        "name": "Elgato 4K X",
        "backend": int(cv2.CAP_MSMF),
        "msmf_index": 4,
    })
    app._capture_manager = _FakeCaptureManager()
    captured: dict[str, object] = {}

    class FakeWorker:
        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)

        def start(self) -> None:
            return None

    monkeypatch.setattr("hdmi_transfer.adapters.receive_worker.ReceiverWorker", FakeWorker)
    client = app.test_client()

    response = client.post("/api/receive/start", json={
        "device": 4,
        "profile": "balanced",
        "mode": "sequential",
        "bpc": bpc,
        "preflight": True,
    })

    assert response.status_code == 200
    assert response.json == {"status": "started"}
    assert captured["device"] == 4
    assert captured["mode"] == "sequential"
    assert captured["profile"] == replace(PROFILES["balanced"], bits_per_channel=expected)
    assert captured["require_preflight"] is True


def test_api_receive_defaults_and_explicit_recalibration(monkeypatch, tmp_path):
    app = server.create_app(output_dir=str(tmp_path), runtime=False)
    app._device_registry = _FakeRegistry({
        "index": 4, "name": "Test capture card", "backend": int(cv2.CAP_DSHOW),
        "dshow_index": 4,
    })
    app._capture_manager = _FakeCaptureManager()
    captured = {}

    class FakeWorker:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def start(self):
            pass

    monkeypatch.setattr("hdmi_transfer.adapters.receive_worker.ReceiverWorker", FakeWorker)
    response = app.test_client().post("/api/receive/start", json={
        "device": 4, "force_recalibration": True,
    })
    assert response.status_code == 200
    assert captured["profile"] == replace(PROFILES["balanced"], bits_per_channel=2)
    assert captured["mode"] == "fountain"
    assert captured["require_preflight"] is True
    assert captured["force_recalibration"] is True
    assert captured["device_identity"] == "Test capture card"


def test_api_receive_status_exposes_runtime_preflight_state(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("HDMI_TRANSFER_STATE_DIR", str(tmp_path))
    app = server.create_app(output_dir=str(tmp_path), runtime=False)

    class FakeWorker:
        def is_alive(self) -> bool:
            return True

        def get_preview_health(self) -> dict[str, object]:
            return {"preview_seq": 12, "preview_age_s": 0.4}

        def get_runtime_state(self) -> dict[str, object]:
            return {
                "state": "preflight_wait",
                "protocol": "sequential",
                "preflight_required": True,
                "preflight_state": "waiting",
                "preflight_stage": "transfer",
                "requested_transfer_bpc": 3,
                "transfer_bpc": None,
            }

    app._receiver_worker = FakeWorker()
    client = app.test_client()

    response = client.get("/api/receive/status")

    assert response.status_code == 200
    assert response.headers["Access-Control-Allow-Origin"] == "*"
    assert response.json == {
        "active": True,
        "preview_seq": 12,
        "preview_age_s": 0.4,
        "state": "preflight_wait",
        "protocol": "sequential",
        "preflight_required": True,
        "preflight_state": "waiting",
        "preflight_stage": "transfer",
        "requested_transfer_bpc": 3,
        "transfer_bpc": None,
        "active_profile_id": None,
        "auto_receive": {
            "enabled": False, "paused": False, "reason": "",
            "consecutive_failures": 0, "armed": False,
        },
    }


def test_api_receive_status_preserves_terminal_state_after_worker_exit(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("HDMI_TRANSFER_STATE_DIR", str(tmp_path))
    app = server.create_app(output_dir=str(tmp_path), runtime=False)

    class FakeWorker:
        def is_alive(self) -> bool:
            return False

        def get_preview_health(self) -> dict[str, object]:
            return {"preview_seq": 88, "preview_age_s": 1.2}

        def get_runtime_state(self) -> dict[str, object]:
            return {
                "state": "complete",
                "protocol": "fountain",
                "filename": "payload.bin",
                "download_url": "/api/receive/download/payload.bin",
                "speed_mbps": 4.2,
                "preflight_required": True,
                "preflight_state": "ok",
                "preflight_stage": "done",
                "requested_transfer_bpc": 2,
                "transfer_bpc": 1,
            }

    app._receiver_worker = FakeWorker()
    client = app.test_client()

    response = client.get("/api/receive/status")

    assert response.status_code == 200
    assert response.headers["Access-Control-Allow-Origin"] == "*"
    assert response.json == {
        "active": False,
        "preview_seq": 88,
        "preview_age_s": 1.2,
        "state": "complete",
        "protocol": "fountain",
        "filename": "payload.bin",
        "download_url": "/api/receive/download/payload.bin",
        "speed_mbps": 4.2,
        "preflight_required": True,
        "preflight_state": "ok",
        "preflight_stage": "done",
        "requested_transfer_bpc": 2,
        "transfer_bpc": 1,
        "active_profile_id": None,
        "auto_receive": {
            "enabled": False, "paused": False, "reason": "",
            "consecutive_failures": 0, "armed": False,
        },
    }


def test_api_calibrate_only_forces_fresh_calibration_and_saves_bpc(monkeypatch, tmp_path):
    monkeypatch.setenv("HDMI_TRANSFER_STATE_DIR", str(tmp_path))
    app = server.create_app(output_dir=str(tmp_path), runtime=False)
    app._device_registry = _FakeRegistry({
        "index": 0, "name": "Elgato 4K X", "backend": int(cv2.CAP_DSHOW), "dshow_index": 0,
    })
    app._capture_manager = _FakeCaptureManager()
    profile = app._profile_store.create({"name": "PC BNP", "bpc": 2})
    captured = {}

    class FakeWorker:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def start(self):
            pass

    monkeypatch.setattr("hdmi_transfer.adapters.receive_worker.ReceiverWorker", FakeWorker)
    response = app.test_client().post("/api/receive/start", json={
        "device": 0, "bpc": 2, "calibrate_only": True, "profile_id": profile["id"],
    })

    assert response.status_code == 200
    assert captured["calibrate_only"] is True
    assert captured["force_recalibration"] is True
    captured["on_calibrated"](profile["id"], 3)
    assert app._profile_store.get(profile["id"])["bpc"] == 3
    captured["on_calibrated"](None, 1)
    assert app._profile_store.get(profile["id"])["bpc"] == 3


def test_api_start_with_only_a_sender_pc_resolves_its_device_and_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("HDMI_TRANSFER_STATE_DIR", str(tmp_path))
    app = server.create_app(output_dir=str(tmp_path), runtime=False)
    app._device_registry = _FakeRegistry({
        "index": 0, "name": "Elgato 4K X", "backend": int(cv2.CAP_DSHOW), "dshow_index": 0,
    })
    app._capture_manager = _FakeCaptureManager()
    profile = app._profile_store.create({
        "name": "Sentito", "device_name": "Elgato 4K X", "device_index": 0, "bpc": 3,
    })
    captured = {}

    class FakeWorker:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def start(self):
            pass

    monkeypatch.setattr("hdmi_transfer.adapters.receive_worker.ReceiverWorker", FakeWorker)
    response = app.test_client().post("/api/receive/start", json={
        "profile_id": profile["id"], "bpc": 2, "trial": True,
    })

    assert response.status_code == 200
    assert captured["device"] == 0
    assert captured["profile"].bits_per_channel == 2  # explicit value wins over the saved one
    assert captured["mode"] == "fountain"
    assert captured["trial"] is True
    assert captured["require_preflight"] is True


def test_api_start_for_a_sender_pc_without_a_device_is_refused(monkeypatch, tmp_path):
    monkeypatch.setenv("HDMI_TRANSFER_STATE_DIR", str(tmp_path))
    app = server.create_app(output_dir=str(tmp_path), runtime=False)
    app._device_registry = _FakeRegistry({"index": 0, "name": "Elgato 4K X", "backend": 700})
    app._detect_and_cache = lambda: []
    profile = app._profile_store.create({"name": "No card"})
    response = app.test_client().post("/api/receive/start", json={"profile_id": profile["id"]})
    assert response.status_code == 409


def test_receiver_instance_header_changes_only_on_restart(monkeypatch, tmp_path):
    monkeypatch.setenv("HDMI_TRANSFER_STATE_DIR", str(tmp_path))

    def instance_pair():
        client = server.create_app(output_dir=str(tmp_path), runtime=False).test_client()
        return [client.get("/api/receive/status").headers["X-Receiver-Instance"] for _ in range(2)]

    first, same = instance_pair()
    assert first and first == same
    assert first != instance_pair()[0]
