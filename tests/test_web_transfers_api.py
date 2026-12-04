from __future__ import annotations

import os

import pytest

from hdmi_transfer.adapters.segment_store import SegmentStore
from hdmi_transfer.core.file_handling.stream_manifest import ManifestEntry, encode_manifest
from hdmi_transfer.core.protocols.segmented import (
    TransferHeader,
    compute_transfer_id,
    segment_count,
)


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("HDMI_TRANSFER_STATE_DIR", str(tmp_path / "state"))
    from hdmi_transfer.interfaces.web.app_factory import create_app

    return create_app(output_dir=str(tmp_path / "out"), runtime=False)


def make_partial(app, name: str, payload: bytes, done: tuple[int, ...], seg: int = 16):
    manifest = encode_manifest([ManifestEntry(f"{name}/f.bin", "file", len(payload), 0)])
    stream = manifest + payload
    segs = [stream[i:i + seg] for i in range(0, len(stream), seg)]
    tid = compute_transfer_id(manifest, segs[0])
    header = TransferHeader(tid, len(stream), len(manifest), seg,
                            segment_count(len(stream), seg), name)
    partial = SegmentStore(app.config["OUTPUT_DIR"]).open(header)
    for index in done:
        partial.write_segment(index, segs[index])
    return f"{tid:016x}", len(segs)


class FakeWorker:
    def __init__(self, transfer_id: str | None, alive: bool = True) -> None:
        self._id, self._alive = transfer_id, alive

    def is_alive(self) -> bool:
        return self._alive

    def get_runtime_state(self) -> dict:
        return {"transfer_id": self._id}


def test_list_two_partials_newest_first(app) -> None:
    older, _ = make_partial(app, "old", b"a" * 100, (0,))
    newer, _ = make_partial(app, "new", b"b" * 100, (0, 1))
    root = os.path.join(app.config["OUTPUT_DIR"], ".partial")
    os.utime(os.path.join(root, older, "state.json"), (1_000_000, 1_000_000))
    os.utime(os.path.join(root, newer, "state.json"), (2_000_000, 2_000_000))
    response = app.test_client().get("/api/receive/transfers")
    assert response.status_code == 200
    assert response.headers["Access-Control-Allow-Origin"] == "*"
    items = response.get_json()
    updated = [item["updated_at"] for item in items]
    assert updated == sorted(updated, reverse=True)
    assert [item["transfer_id"] for item in items] == [newer, older]
    by_id = {item["transfer_id"]: item for item in items}
    assert by_id[newer]["name"] == "new"
    assert by_id[newer]["segments_done"] == 2


def test_list_empty(app) -> None:
    assert app.test_client().get("/api/receive/transfers").get_json() == []


def test_detail_has_missing_ranges(app) -> None:
    tid, count = make_partial(app, "p", b"c" * 200, (0, 1, 4))
    response = app.test_client().get(f"/api/receive/transfers/{tid}")
    assert response.status_code == 200
    assert response.headers["Access-Control-Allow-Origin"] == "*"
    body = response.get_json()
    assert body["transfer_id"] == tid
    assert body["segment_count"] == count
    assert body["segments_done"] == 3
    assert body["next_missing_segment"] == 2
    assert body["missing_segments"] == [[2, 3], [5, count - 1]]


def test_detail_unknown_is_404(app) -> None:
    response = app.test_client().get("/api/receive/transfers/" + "0" * 16)
    assert response.status_code == 404
    assert response.get_json() == {"error": "unknown transfer"}


@pytest.mark.parametrize("bad", ["xyz", "0" * 15, "0" * 17, "g" * 16, "A" * 16])
def test_bad_id_is_400(app, bad) -> None:
    client = app.test_client()
    assert client.get(f"/api/receive/transfers/{bad}").status_code == 400
    assert client.delete(f"/api/receive/transfers/{bad}").status_code == 400


def test_delete_then_404(app) -> None:
    tid, _ = make_partial(app, "p", b"d" * 100, (0,))
    client = app.test_client()
    response = client.delete(f"/api/receive/transfers/{tid}")
    assert response.status_code == 200
    assert response.get_json() == {"ok": True}
    assert response.headers["Access-Control-Allow-Origin"] == "*"
    assert client.get(f"/api/receive/transfers/{tid}").status_code == 404
    assert client.delete(f"/api/receive/transfers/{tid}").status_code == 404


def test_delete_active_transfer_is_409(app) -> None:
    tid, _ = make_partial(app, "p", b"e" * 100, (0,))
    app._receiver_worker = FakeWorker(tid)
    client = app.test_client()
    assert client.delete(f"/api/receive/transfers/{tid}").status_code == 409
    assert client.get(f"/api/receive/transfers/{tid}").status_code == 200


def test_delete_other_transfer_while_worker_active_is_allowed(app) -> None:
    tid, _ = make_partial(app, "p", b"f" * 100, (0,))
    app._receiver_worker = FakeWorker("1" * 16)
    assert app.test_client().delete(f"/api/receive/transfers/{tid}").status_code == 200


def test_delete_allowed_when_worker_not_alive(app) -> None:
    tid, _ = make_partial(app, "p", b"g" * 100, (0,))
    app._receiver_worker = FakeWorker(tid, alive=False)
    assert app.test_client().delete(f"/api/receive/transfers/{tid}").status_code == 200


def test_delete_fails_closed_when_worker_state_raises(app) -> None:
    tid, _ = make_partial(app, "p", b"h" * 100, (0,))

    class Broken(FakeWorker):
        def get_runtime_state(self) -> dict:
            raise RuntimeError("boom")

    app._receiver_worker = Broken(tid)
    client = app.test_client()
    assert client.delete(f"/api/receive/transfers/{tid}").status_code == 409
    assert client.get(f"/api/receive/transfers/{tid}").status_code == 200


def test_detail_unreadable_state_is_503_and_kept(app, monkeypatch) -> None:
    from pathlib import Path

    import hdmi_transfer.adapters.segment_store as store_mod

    tid, _ = make_partial(app, "busy", b"c" * 100, (0,))
    monkeypatch.setattr(store_mod, "_RETRY_DELAYS_S", ())
    real = Path.read_text

    def locked(self, *args, **kwargs):
        if self.name == "state.json":
            raise PermissionError(32, "sharing violation")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", locked)
    response = app.test_client().get(f"/api/receive/transfers/{tid}")
    assert response.status_code == 503
    assert response.headers["Access-Control-Allow-Origin"] == "*"
    monkeypatch.undo()
    assert app.test_client().get(f"/api/receive/transfers/{tid}").status_code == 200
