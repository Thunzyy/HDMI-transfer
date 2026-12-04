"""Email notification when a reception completes.

SMTP settings live in ``notifications.json`` in the state directory. The
password is stored there in clear text (like any local mail client config) and
is never returned by the web API. Sending is best effort: it runs on a
background thread and a failure is only logged, never raised into a transfer.
"""

from __future__ import annotations

import json
import logging
import os
import re
import smtplib
import ssl
import tempfile
import threading
from collections.abc import Callable
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

log = logging.getLogger(__name__)

SECURITY_MODES = ("starttls", "ssl", "none")
_TIMEOUT_S = 20
_ADDRESS = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+$")
_DEFAULTS: dict = {
    "enabled": False,
    "host": "",
    "port": 587,
    "security": "starttls",
    "username": "",
    "password": "",
    "sender": "",
    "recipients": "",
}
_ACCOUNT_KEYS = ("host", "port", "security", "username")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]+")
_LOCK = threading.Lock()


class NotificationError(Exception):
    """Invalid notification settings or a failed send."""


def default_notifications_path() -> Path:
    state_dir = Path(os.environ.get("HDMI_TRANSFER_STATE_DIR", Path.home() / ".hdmi-transfer"))
    return state_dir / "notifications.json"


def _recipients(value: str) -> list[str]:
    return [part.strip() for part in re.split(r"[,;]", value or "") if part.strip()]


def _no_newlines(value: str, field: str) -> str:
    if "\r" in value or "\n" in value:
        raise NotificationError(f"Invalid {field}")
    return value


def _merged(current: dict, data: dict) -> dict:
    """Return ``current`` updated with ``data`` after validation."""
    settings = dict(current)
    for key in ("host", "username", "sender", "recipients"):
        if key in data:
            settings[key] = str(data[key] or "").strip()
    if "enabled" in data:
        settings["enabled"] = bool(data["enabled"])
    if "security" in data:
        settings["security"] = str(data["security"] or "").strip().lower()
    if "port" in data:
        port = data["port"]
        try:
            settings["port"] = 0 if isinstance(port, bool) else int(port)
        except (TypeError, ValueError):
            settings["port"] = 0
    new_password = data.get("password")
    if "password" in data and new_password is None:
        settings["password"] = ""  # null clears the saved password
    elif new_password:
        settings["password"] = str(new_password)
    elif any(settings[key] != current[key] for key in _ACCOUNT_KEYS):
        # An empty field keeps the saved password only for the same account:
        # never hand it to another server (a LAN caller could pick one).
        settings["password"] = ""

    if settings["security"] not in SECURITY_MODES:
        raise NotificationError("SMTP security must be starttls, ssl or none")
    if not 1 <= settings["port"] <= 65535:
        raise NotificationError("SMTP port must be a number between 1 and 65535")
    _no_newlines(settings["host"], "SMTP server")
    _no_newlines(settings["username"], "username")
    _no_newlines(settings["sender"], "sender address")
    _no_newlines(settings["recipients"], "recipient")
    if settings["enabled"]:
        if not settings["host"]:
            raise NotificationError("Enter the SMTP server")
        recipients = _recipients(settings["recipients"])
        if not recipients or not all(_ADDRESS.match(r) for r in recipients):
            raise NotificationError("Enter at least one valid recipient address")
        if settings["sender"] and not _ADDRESS.match(settings["sender"]):
            raise NotificationError("Invalid sender address")
    return settings


class NotificationStore:
    """SMTP settings in one JSON file, replaced atomically."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else default_notifications_path()

    def load(self) -> dict:
        settings = dict(_DEFAULTS)
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return settings
        if isinstance(saved, dict):
            settings.update({k: saved[k] for k in _DEFAULTS if k in saved})
        return settings

    @staticmethod
    def _public(settings: dict) -> dict:
        public = {k: v for k, v in settings.items() if k != "password"}
        public["password_set"] = bool(settings.get("password"))
        return public

    def public(self) -> dict:
        return self._public(self.load())

    def preview(self, data: dict) -> dict:
        """Saved settings with ``data`` applied, validated, not saved (for a test email)."""
        return _merged(self.load(), {**data, "enabled": True})

    def update(self, data: dict) -> dict:
        with _LOCK:
            settings = _merged(self.load(), data)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=self.path.parent, delete=False,
                ) as stream:
                    temporary = Path(stream.name)
                    stream.write(json.dumps(settings, indent=2, ensure_ascii=False) + "\n")
                os.replace(temporary, self.path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        return self._public(settings)


def _size(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "unknown"
    size = float(value)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def build_transfer_email(data: dict) -> tuple[str, str]:
    """Subject and plain-text body for a ``complete`` receive event."""
    # The name comes from the sender PC: a line break would make the header invalid.
    filename = _CONTROL_CHARS.sub(" ", str(data.get("filename") or "file")).strip() or "file"
    sha_ok = data.get("sha256_ok")
    if data.get("sha256_available") is False:
        subject = f"HDMI Transfer: {filename} received"
        sha_line = "SHA-256: not available (the sender sent no checksum)"
    elif sha_ok is False:
        subject = f"HDMI Transfer: {filename} received, verification failed"
        sha_line = "SHA-256: MISMATCH, the file may be corrupted"
    else:
        subject = f"HDMI Transfer: {filename} received"
        sha_line = "SHA-256: verified" if sha_ok else "SHA-256: not checked"
    lines = [f"The transfer of {filename} is complete.", "", f"Size: {_size(data.get('size'))}"]
    if isinstance(data.get("duration_s"), (int, float)):
        lines.append(f"Duration: {data['duration_s']} s")
    if isinstance(data.get("speed_mbps"), (int, float)):
        lines.append(f"Speed: {data['speed_mbps']} Mbps")
    if data.get("protocol"):
        lines.append(f"Protocol: {data['protocol']}")
    lines.append(sha_line)
    if data.get("save_path"):
        lines.append(f"Saved to: {data['save_path']}")
    return subject, "\n".join(lines) + "\n"


def send_email(
    settings: dict,
    subject: str,
    body: str,
    *,
    smtp_factory: Callable | None = smtplib.SMTP,
    smtp_ssl_factory: Callable | None = smtplib.SMTP_SSL,
) -> None:
    """Send one plain-text message. Raises ``NotificationError`` on any failure."""
    recipients = _recipients(settings.get("recipients", ""))
    sender = settings.get("sender") or settings.get("username") or recipients[0]
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = ", ".join(recipients)
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain="hdmi-transfer.local")
    message.set_content(body)

    host, port = settings["host"], int(settings["port"])
    security = settings.get("security", "starttls")
    try:
        if security == "ssl":
            smtp = smtp_ssl_factory(host, port, timeout=_TIMEOUT_S,
                                    context=ssl.create_default_context())
        else:
            smtp = smtp_factory(host, port, timeout=_TIMEOUT_S)
        with smtp:
            if security == "starttls":
                smtp.starttls(context=ssl.create_default_context())
            if settings.get("username"):
                smtp.login(settings["username"], settings.get("password", ""))
            smtp.send_message(message)
    except (OSError, smtplib.SMTPException, ssl.SSLError) as exc:
        raise NotificationError(str(exc) or exc.__class__.__name__) from exc


def _daemon_thread(target: Callable[[], None]) -> None:
    threading.Thread(target=target, name="transfer-email", daemon=True).start()


class TransferNotifier:
    """Send the completion email for a received file, off the receive thread."""

    def __init__(
        self,
        store: NotificationStore,
        *,
        send: Callable[[dict, str, str], None] = send_email,
        spawn: Callable[[Callable[[], None]], None] = _daemon_thread,
    ) -> None:
        self._store = store
        self._send = send
        self._spawn = spawn

    def notify_complete(self, data: dict) -> None:
        settings = self._store.load()
        if not settings.get("enabled"):
            return
        subject, body = build_transfer_email(data)

        def run() -> None:
            try:
                self._send(settings, subject, body)
                log.info("Transfer email sent for %s", data.get("filename"))
            except Exception as exc:  # noqa: BLE001 - best effort, never break a transfer
                log.warning("Transfer email not sent: %s", exc)

        self._spawn(run)
