from __future__ import annotations

from hdmi_transfer.interfaces.web.app_factory import create_app


def test_api_errors_are_json_not_html():
    client = create_app(runtime=False).test_client()
    response = client.get("/api/devices")  # no capture runtime: the route fails
    assert response.status_code == 500
    assert response.is_json
    assert response.get_json()["error"]


def test_unknown_api_route_is_json_404():
    client = create_app(runtime=False).test_client()
    response = client.get("/api/does-not-exist")
    assert response.status_code == 404
    assert response.is_json and response.get_json()["error"]


def test_pages_keep_html_errors():
    client = create_app(runtime=False).test_client()
    response = client.get("/no-such-page")
    assert response.status_code == 404
    assert not response.is_json
