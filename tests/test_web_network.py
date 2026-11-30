import logging

from hdmi_transfer.web import network


def test_all_interfaces_lists_local_network_and_sender():
    links = network.server_links("0.0.0.0", 5000, lan=lambda: "192.168.1.20")
    assert links == [
        ("Local", "http://localhost:5000"),
        ("Network", "http://192.168.1.20:5000"),
        ("Sender", "http://192.168.1.20:5000/sender"),
    ]


def test_all_interfaces_without_a_network_shows_local_only():
    assert network.server_links("0.0.0.0", 5000, lan=lambda: None) == [
        ("Local", "http://localhost:5000"),
    ]


def test_loopback_is_local_only():
    assert network.server_links("127.0.0.1", 5001) == [("Local", "http://127.0.0.1:5001")]


def test_specific_address_and_ipv6():
    assert network.server_links("10.0.0.5", 80)[0] == ("Web UI", "http://10.0.0.5:80")
    assert network.server_links("fe80::1", 80)[0] == ("Web UI", "http://[fe80::1]:80")


def test_lan_address_is_never_loopback():
    ip = network.lan_address()
    assert ip is None or not ip.startswith("127.")


def test_quiet_server_hides_flask_banner_and_request_logs(monkeypatch, capsys):
    import flask.cli
    from hdmi_transfer.web import __main__ as web_main

    logger = logging.getLogger("werkzeug")
    monkeypatch.setattr(flask.cli, "show_server_banner", flask.cli.show_server_banner)
    monkeypatch.setattr(logger, "level", logger.level)
    monkeypatch.delenv("OPENCV_LOG_LEVEL", raising=False)

    web_main._quiet_server(debug=False)

    assert logger.level == logging.ERROR
    flask.cli.show_server_banner(False, "app")
    assert capsys.readouterr().out == ""
    assert web_main.os.environ["OPENCV_LOG_LEVEL"] == "ERROR"
