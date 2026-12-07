"""Receiver HTTP routes for partial (resumable) transfers."""

from __future__ import annotations

import logging
import re
from dataclasses import asdict

from flask import Flask, jsonify

log = logging.getLogger(__name__)

_ID_RE = re.compile(r"[0-9a-f]{16}")


def register_transfer_routes(app: Flask) -> None:
    from hdmi_transfer.adapters.segment_store import SegmentStore

    def _reply(payload, status_code: int = 200):
        response = jsonify(payload)
        response.status_code = status_code
        response.headers["Access-Control-Allow-Origin"] = "*"
        return response

    def _store() -> SegmentStore:
        return SegmentStore(app.config["OUTPUT_DIR"])

    def _is_active(transfer_id: str) -> bool:
        worker = app._receiver_worker
        if worker is None:
            return False
        try:
            if not worker.is_alive():
                return False
            return worker.get_runtime_state().get("transfer_id") == transfer_id
        except Exception:
            # Fail closed: when the worker's state is unreadable, assume the
            # partial is being received and refuse to delete it.
            log.exception("could not read receiver worker state; treating transfer as active")
            return True

    @app.route("/api/receive/transfers")
    def api_list_transfers():
        summaries = sorted(_store().list(), key=lambda s: s.updated_at, reverse=True)
        return _reply([asdict(s) for s in summaries])

    @app.route("/api/receive/transfers/<transfer_id>")
    def api_get_transfer(transfer_id: str):
        if not _ID_RE.fullmatch(transfer_id):
            return _reply({"error": "invalid transfer id"}, 400)
        try:
            partial = _store().find(int(transfer_id, 16))
        except OSError as exc:  # locked for a moment: the caller retries later
            log.warning("cannot read partial %s: %s", transfer_id, exc)
            return _reply({"error": "transfer state is busy, try again"}, 503)
        if partial is None:
            return _reply({"error": "unknown transfer"}, 404)
        header = partial.header
        next_missing = partial.next_missing()
        return _reply({
            "transfer_id": transfer_id,
            "name": header.name,
            "total_size": header.total_size,
            "segment_count": header.segment_count,
            "segments_done": len(partial.done),
            "next_missing_segment": next_missing,
            "updated_at": partial.updated_at(),
            "missing_segments": [list(r) for r in partial.missing_ranges()],
        })

    @app.route("/api/receive/transfers/<transfer_id>", methods=["DELETE"])
    def api_delete_transfer(transfer_id: str):
        if not _ID_RE.fullmatch(transfer_id):
            return _reply({"error": "invalid transfer id"}, 400)
        # The lock stops a new worker starting between check and delete. A worker
        # already running that begins writing this partial mid-request is accepted.
        with app._receiver_control_lock:
            if _is_active(transfer_id):
                return _reply({"error": "transfer is active"}, 409)
            deleted = _store().delete(int(transfer_id, 16))
        if not deleted:
            return _reply({"error": "unknown transfer"}, 404)
        return _reply({"ok": True})
