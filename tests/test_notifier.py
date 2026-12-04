import json
from typing import ClassVar

import pytest
from hdmi_transfer.adapters.notifier import (
    NotificationError,
    NotificationStore,
    TransferNotifier,
    build_transfer_email,
    send_email,
)

COMPLETE = {
    "filename": "report.pdf",
    "size": 2_500_000,
    "duration_s": 42.5,
    "speed_mbps": 0.47,
    "sha256_ok": True,
    "protocol": "fountain",
    "save_path": "C:/received_files/report.pdf",
}

SMTP = {
    "enabled": True, "host": "smtp.example.test", "port": 587, "security": "starttls",
    "username": "me@example.test", "password": "secret",
    "sender": "", "recipients": "me@example.test, other@example.test",
}


class FakeSMTP:
    instances: ClassVar[list] = []

    def __init__(self, host, port, timeout=None, **kwargs):
        self.host, self.port, self.timeout = host, port, timeout
        self.calls: list = []
        self.messages: list = []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, **kwargs):
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(("login", user, password))

    def send_message(self, message):
        self.messages.append(message)


@pytest.fixture(autouse=True)
def reset_fake():
    FakeSMTP.instances = []


def test_store_defaults_to_disabled(tmp_path):
    store = NotificationStore(tmp_path / "notifications.json")
    public = store.public()
    assert public["enabled"] is False
    assert public["port"] == 587
    assert public["security"] == "starttls"
    assert public["password_set"] is False
    assert "password" not in public


def test_store_saves_and_never_exposes_password(tmp_path):
    path = tmp_path / "notifications.json"
    store = NotificationStore(path)
    public = store.update(SMTP)
    assert "password" not in public
    assert public["password_set"] is True
    assert public["recipients"] == "me@example.test, other@example.test"
    assert json.loads(path.read_text(encoding="utf-8"))["password"] == "secret"
    assert NotificationStore(path).load()["password"] == "secret"


def test_empty_password_keeps_saved_one_and_null_clears_it(tmp_path):
    store = NotificationStore(tmp_path / "n.json")
    store.update(SMTP)
    store.update({**SMTP, "password": ""})
    assert store.load()["password"] == "secret"
    store.update({"password": None})
    assert store.load()["password"] == ""


@pytest.mark.parametrize("patch, message", [
    ({"host": ""}, "SMTP server"),
    ({"recipients": " , "}, "recipient"),
    ({"recipients": "not-an-address"}, "recipient"),
    ({"port": 0}, "port"),
    ({"port": "abc"}, "port"),
    ({"security": "tls13"}, "security"),
    ({"host": "smtp.example.test\r\nX: y"}, "SMTP server"),
])
def test_invalid_settings_are_rejected(tmp_path, patch, message):
    store = NotificationStore(tmp_path / "n.json")
    with pytest.raises(NotificationError, match=message):
        store.update({**SMTP, **patch})


def test_disabled_settings_may_be_incomplete(tmp_path):
    store = NotificationStore(tmp_path / "n.json")
    assert store.update({"enabled": False, "host": ""})["enabled"] is False


def test_corrupt_file_falls_back_to_defaults(tmp_path):
    path = tmp_path / "n.json"
    path.write_text("{not json", encoding="utf-8")
    assert NotificationStore(path).public()["enabled"] is False


def test_email_contents_for_a_verified_transfer():
    subject, body = build_transfer_email(COMPLETE)
    assert subject == "HDMI Transfer: report.pdf received"
    assert "report.pdf" in body
    assert "2.4 MB" in body
    assert "42.5 s" in body
    assert "0.47 Mbps" in body
    assert "SHA-256: verified" in body
    assert "C:/received_files/report.pdf" in body


def test_email_flags_a_failed_checksum():
    subject, body = build_transfer_email({**COMPLETE, "sha256_ok": False})
    assert "verification failed" in subject
    assert "SHA-256: MISMATCH" in body


def test_send_email_starttls_login_and_recipients():
    send_email(SMTP, "Subject", "Body", smtp_factory=FakeSMTP)
    smtp = FakeSMTP.instances[0]
    assert (smtp.host, smtp.port) == ("smtp.example.test", 587)
    assert smtp.calls == ["starttls", ("login", "me@example.test", "secret")]
    message = smtp.messages[0]
    assert message["Subject"] == "Subject"
    assert message["From"] == "me@example.test"
    assert message["To"] == "me@example.test, other@example.test"
    assert message.get_content().strip() == "Body"


def test_send_email_ssl_without_login_uses_ssl_factory():
    settings = {**SMTP, "security": "ssl", "port": 465, "username": "", "password": "",
                "sender": "hdmi@example.test"}
    send_email(settings, "S", "B", smtp_factory=None, smtp_ssl_factory=FakeSMTP)
    smtp = FakeSMTP.instances[0]
    assert smtp.port == 465
    assert smtp.calls == []
    assert smtp.messages[0]["From"] == "hdmi@example.test"


def test_send_email_wraps_errors():
    class Broken(FakeSMTP):
        def send_message(self, message):
            raise OSError("connection refused")

    with pytest.raises(NotificationError, match="connection refused"):
        send_email(SMTP, "S", "B", smtp_factory=Broken)


def test_notifier_sends_in_background_when_enabled(tmp_path):
    store = NotificationStore(tmp_path / "n.json")
    store.update(SMTP)
    sent = []
    notifier = TransferNotifier(store, send=lambda s, subj, body: sent.append((s["host"], subj)),
                                spawn=lambda target: target())
    notifier.notify_complete(COMPLETE)
    assert sent == [("smtp.example.test", "HDMI Transfer: report.pdf received")]


def test_notifier_does_nothing_when_disabled(tmp_path):
    store = NotificationStore(tmp_path / "n.json")
    sent = []
    notifier = TransferNotifier(store, send=lambda *a: sent.append(a), spawn=lambda t: t())
    notifier.notify_complete(COMPLETE)
    assert sent == []


def test_notifier_swallows_send_errors(tmp_path, caplog):
    store = NotificationStore(tmp_path / "n.json")
    store.update(SMTP)

    def failing(*args):
        raise NotificationError("auth failed")

    TransferNotifier(store, send=failing, spawn=lambda t: t()).notify_complete(COMPLETE)
    assert "auth failed" in caplog.text


def test_email_without_checksum_is_not_a_failure():
    subject, body = build_transfer_email({**COMPLETE, "sha256_ok": False, "sha256_available": False})
    assert subject == "HDMI Transfer: report.pdf received"
    assert "SHA-256: not available" in body


@pytest.mark.parametrize("patch", [
    {"host": "attacker.example.test"},
    {"port": 25},
    {"security": "none"},
    {"username": "other@example.test"},
])
def test_saved_password_is_not_reused_for_another_server(tmp_path, patch):
    store = NotificationStore(tmp_path / "n.json")
    store.update(SMTP)
    assert store.preview({**SMTP, "password": "", **patch})["password"] == ""
    store.update({**SMTP, "password": "", **patch})
    assert store.load()["password"] == ""


def test_saved_password_is_kept_for_the_same_server(tmp_path):
    store = NotificationStore(tmp_path / "n.json")
    store.update(SMTP)
    assert store.preview({**SMTP, "password": "", "recipients": "x@example.test"})["password"] == "secret"


def test_filename_control_characters_do_not_break_the_subject():
    subject, _ = build_transfer_email({**COMPLETE, "filename": "evil\r\nBcc: x@example.test.pdf"})
    assert "\r" not in subject and "\n" not in subject
    send_email(SMTP, subject, "B", smtp_factory=FakeSMTP)
    assert FakeSMTP.instances[0].messages[0]["Bcc"] is None
