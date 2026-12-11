"""Flask app factory for HDMI Transfer web interfaces."""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException, InternalServerError

log = logging.getLogger(__name__)

_SOURCE_ROOT = Path(__file__).resolve().parents[2]
_REPO_ROOT = Path(__file__).resolve().parents[3]
STATIC_DIR = _SOURCE_ROOT / "web" / "static"
CACHE_FILE = _SOURCE_ROOT / "web" / ".device_cache.json"


def _find_sender_html() -> Path:
    candidate = _REPO_ROOT / "sender.html"
    if candidate.is_file():
        return candidate
    env_root = os.environ.get("HDMI_EXFIL_ROOT")
    if env_root:
        candidate = Path(env_root) / "sender.html"
        if candidate.is_file():
            return candidate
    return candidate


def _should_prime_persistent_capture(open_device: int | str, backend: int | None) -> bool:
    return not isinstance(open_device, str)


def _register_api_error_handler(app: Flask) -> None:
    """API callers parse JSON: never answer them with an HTML error page."""

    @app.errorhandler(Exception)
    def _handle_error(exc: Exception):
        api = request.path.startswith("/api/")
        if isinstance(exc, HTTPException):
            if api:
                return jsonify({"error": exc.description or exc.name}), exc.code
            return exc
        log.exception("Unhandled error on %s", request.path)
        if api:
            return jsonify({"error": f"The receiver hit an internal error ({type(exc).__name__})."}), 500
        return InternalServerError()


def shutdown_runtime(app: Flask) -> None:
    """Stop background worker and release persistent capture resources."""
    supervisor = getattr(app, "_auto_receive", None)
    if supervisor is not None:
        supervisor.shutdown()
    lock = getattr(app, "_receiver_control_lock", None)
    worker = getattr(app, "_receiver_worker", None)
    capture_manager = getattr(app, "_capture_manager", None)

    if lock is not None:
        lock.acquire()
    try:
        if worker is not None:
            try:
                if worker.is_alive():
                    worker.stop(reason="supervisor")
            finally:
                app._receiver_worker = None
        if capture_manager is not None:
            capture_manager.release()
    finally:
        if lock is not None:
            lock.release()


def _register_page_routes(app: Flask, static_dir: Path) -> None:
    def _send_sender_html():
        path = app.config["SENDER_HTML"]
        if not os.path.isfile(path):
            # Wheels contain the source assets, but no repository-root HTML.
            from hdmi_transfer.interfaces.browser_sender import render_sender_html

            return Response(render_sender_html(), mimetype="text/html")
        return send_file(path)

    @app.route("/")
    def index():
        return send_from_directory(str(static_dir), "receiver.html")

    @app.route("/history")
    def history_page():
        return send_from_directory(str(static_dir), "history.html")

    @app.route("/settings")
    def settings_page():
        return send_from_directory(str(static_dir), "settings.html")

    @app.route("/settings/sender-pcs/<int:profile_id>")
    def sender_pc_page(profile_id: int):
        # The page reads its id from the path and handles an unknown one itself.
        return send_from_directory(str(static_dir), "sender-pc.html")

    @app.route("/sender")
    def sender_page():
        return send_from_directory(str(static_dir), "sender-page.html")

    @app.route("/sender/page")
    def sender_page_wrapper():
        return send_from_directory(str(static_dir), "sender-page.html")

    @app.route("/sender/test")
    def sender_test_page():
        return send_from_directory(str(static_dir), "sender-test-page.html")

    @app.route("/sender/app")
    def sender_app():
        return _send_sender_html()

    @app.route("/certificate")
    def certificate():
        # Public certificate of --https, for other PCs to trust it once. Never the key.
        path = app.config.get("TLS_CERT")
        if not path or not os.path.isfile(path):
            return Response("HTTPS is not enabled on this receiver.\n", status=404,
                            mimetype="text/plain")
        return send_file(path, mimetype="application/x-x509-ca-cert",
                         as_attachment=True, download_name="hdmi-transfer.crt")

    @app.route("/favicon.ico")
    def favicon():
        return send_from_directory(
            str(static_dir), "images/logo.svg", mimetype="image/svg+xml"
        )


def create_app(
    output_dir: str = "received_files",
    *,
    runtime: bool = True,
) -> Flask:
    from hdmi_transfer.adapters.history_store import HistoryStore
    from hdmi_transfer.adapters.notifier import NotificationStore, TransferNotifier
    from hdmi_transfer.adapters.profile_store import ProfileStore
    from hdmi_transfer.application.auto_receive import AutoReceiveSupervisor

    from .routes_devices import register_device_routes
    from .routes_files import register_file_routes
    from .routes_history import register_history_routes
    from .routes_notifications import register_notification_routes
    from .routes_profiles import register_profile_routes
    from .routes_receive import register_receive_routes, start_worker_for_profile
    from .routes_transfers import register_transfer_routes

    sender_html = _find_sender_html()

    app = Flask(__name__, static_folder=str(STATIC_DIR))
    _register_api_error_handler(app)
    app.config["OUTPUT_DIR"] = output_dir
    app.config["SENDER_HTML"] = str(sender_html)
    app._receiver_worker = None
    app._receiver_control_lock = threading.Lock()
    app._history_store = HistoryStore()
    app._profile_store = ProfileStore()
    app._notification_store = NotificationStore()
    app._notifier = TransferNotifier(app._notification_store)
    app._auto_receive = AutoReceiveSupervisor(
        app._profile_store,
        lambda profile: start_worker_for_profile(app, profile),
        lambda: app._receiver_worker,
    )
    app.shutdown_runtime = lambda: shutdown_runtime(app)

    if runtime:
        import cv2

        from hdmi_transfer.adapters.capture.capture_manager import CaptureManager
        from hdmi_transfer.adapters.capture.device_registry import (
            DeviceRegistry,
            resolve_device_open_target,
        )
        from hdmi_transfer.receiver.capture.source import open_capture

        app._device_registry = DeviceRegistry(CACHE_FILE)

        app._capture_manager = CaptureManager(
            opener=open_capture,
            width=1920,
            height=1080,
            fps=60,
            open_lock=app._device_registry.open_lock,
        )

        def detect_and_cache() -> list[dict]:
            from hdmi_transfer.adapters.capture.device_registry import detect_devices

            return app._device_registry.detect(detect_devices)

        app._detect_and_cache = detect_and_cache

        cached_devices = app._device_registry.list_devices()
        if cached_devices:
            device = cached_devices[0]
            open_device, backend = resolve_device_open_target(device)
            if _should_prime_persistent_capture(open_device, backend):
                app._capture_manager.prime_async(
                    device=device["index"],
                    open_device=open_device,
                    backend=int(backend or cv2.CAP_MSMF),
                )
    else:
        app._device_registry = None
        app._capture_manager = None
        app._detect_and_cache = lambda: []

    _register_page_routes(app, STATIC_DIR)
    register_device_routes(app)
    register_receive_routes(app)
    register_transfer_routes(app)
    register_file_routes(app)
    register_history_routes(app)
    register_profile_routes(app)
    register_notification_routes(app)
    if runtime:
        app._auto_receive.start()
    return app
