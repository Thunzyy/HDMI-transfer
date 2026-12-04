import pytest

SMTP = {
    "enabled": True, "host": "smtp.example.test", "port": 587, "security": "starttls",
    "username": "me@example.test", "password": "secret", "sender": "",
    "recipients": "me@example.test",
}


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("HDMI_TRANSFER_STATE_DIR", str(tmp_path))
    from hdmi_transfer.interfaces.web.app_factory import create_app

    return create_app(runtime=False)


@pytest.fixture
def client(app):
    return app.test_client()


def test_get_returns_defaults_without_password(client):
    data = client.get("/api/notifications/email").get_json()
    assert data["enabled"] is False
    assert data["password_set"] is False
    assert "password" not in data


def test_put_saves_settings_and_hides_password(client, tmp_path):
    response = client.put("/api/notifications/email", json=SMTP)
    assert response.status_code == 200
    body = response.get_json()
    assert body["host"] == "smtp.example.test"
    assert body["password_set"] is True
    assert "password" not in body
    assert "secret" not in client.get("/api/notifications/email").get_data(as_text=True)
    assert (tmp_path / "notifications.json").is_file()


def test_put_rejects_invalid_settings(client):
    response = client.put("/api/notifications/email", json={**SMTP, "host": ""})
    assert response.status_code == 400
    assert "SMTP server" in response.get_json()["error"]
    assert client.put("/api/notifications/email", json=["x"]).status_code == 400


def test_test_email_uses_unsaved_form_values(app, client, monkeypatch):
    sent = []
    monkeypatch.setattr("hdmi_transfer.interfaces.web.routes_notifications.send_email",
                        lambda settings, subject, body: sent.append((settings["host"], subject)))
    response = client.post("/api/notifications/email/test", json=SMTP)
    assert response.status_code == 200
    assert sent == [("smtp.example.test", "HDMI Transfer: test email")]
    assert client.get("/api/notifications/email").get_json()["enabled"] is False


def test_test_email_reports_smtp_errors(client, monkeypatch):
    from hdmi_transfer.adapters.notifier import NotificationError

    def fail(*args):
        raise NotificationError("authentication failed")

    monkeypatch.setattr("hdmi_transfer.interfaces.web.routes_notifications.send_email", fail)
    response = client.post("/api/notifications/email/test", json=SMTP)
    assert response.status_code == 502
    assert "authentication failed" in response.get_json()["error"]


def test_app_wires_a_notifier(app):
    assert hasattr(app._notifier, "notify_complete")
