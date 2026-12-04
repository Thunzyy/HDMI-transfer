"""Email notification settings HTTP routes."""

from __future__ import annotations

from flask import Flask, jsonify, request
from hdmi_transfer.adapters.notifier import NotificationError, send_email

_TEST_SUBJECT = "HDMI Transfer: test email"
_TEST_BODY = (
    "This is a test email from HDMI Transfer.\n\n"
    "You will get a message like this one each time a reception completes.\n"
)


def register_notification_routes(app: Flask) -> None:
    store = app._notification_store

    def _body() -> dict | None:
        data = request.get_json(silent=True)
        return data if isinstance(data, dict) else None

    @app.route("/api/notifications/email", methods=["GET", "PUT"])
    def api_notification_email():
        if request.method == "GET":
            return jsonify(store.public())
        data = _body()
        if data is None:
            return jsonify({"error": "Expected a JSON object"}), 400
        try:
            return jsonify(store.update(data))
        except NotificationError as exc:
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/notifications/email/test", methods=["POST"])
    def api_notification_email_test():
        data = _body() or {}
        try:
            settings = store.preview(data)
        except NotificationError as exc:
            return jsonify({"error": str(exc)}), 400
        try:
            send_email(settings, _TEST_SUBJECT, _TEST_BODY)
        except NotificationError as exc:
            return jsonify({"error": f"Could not send: {exc}"}), 502
        return jsonify({"status": "sent"})
