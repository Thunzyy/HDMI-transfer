import datetime as dt
import ipaddress
import ssl

from cryptography import x509
from cryptography.x509.oid import ExtendedKeyUsageOID
from hdmi_transfer.web import network
from hdmi_transfer.web.tls import ensure_certificate


def _load(path):
    return x509.load_pem_x509_certificate(path.read_bytes())


def _names(cert):
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    return set(san.get_values_for_type(x509.DNSName)), {
        str(ip) for ip in san.get_values_for_type(x509.IPAddress)
    }


def test_creates_a_usable_certificate_for_local_and_lan_names(tmp_path):
    cert_path, key_path = ensure_certificate(tmp_path, ["192.168.1.42", "receiver-pc"])
    cert = _load(cert_path)
    dns, ips = _names(cert)
    assert {"localhost", "receiver-pc"} <= dns
    assert {"127.0.0.1", "::1", "192.168.1.42"} <= ips
    eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert ExtendedKeyUsageOID.SERVER_AUTH in eku
    assert cert.not_valid_after_utc > dt.datetime.now(dt.UTC) + dt.timedelta(days=300)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(cert_path, key_path)  # the pair matches


def test_reuses_the_certificate_when_names_are_covered(tmp_path):
    first, _ = ensure_certificate(tmp_path, ["192.168.1.42"])
    serial = _load(first).serial_number
    again, _ = ensure_certificate(tmp_path, ["192.168.1.42"])
    assert _load(again).serial_number == serial


def test_regenerates_when_the_lan_address_changes(tmp_path):
    first, _ = ensure_certificate(tmp_path, ["192.168.1.42"])
    serial = _load(first).serial_number
    again, _ = ensure_certificate(tmp_path, ["10.0.0.7"])
    assert _load(again).serial_number != serial
    assert "10.0.0.7" in _names(_load(again))[1]


def test_regenerates_a_broken_certificate(tmp_path):
    cert_path, _ = ensure_certificate(tmp_path, [])
    cert_path.write_text("garbage", encoding="utf-8")
    cert_path, _ = ensure_certificate(tmp_path, [])
    assert _load(cert_path).subject


def test_invalid_names_are_ignored(tmp_path):
    cert_path, _ = ensure_certificate(tmp_path, ["", "0.0.0.0", "bad name!"])
    dns, ips = _names(_load(cert_path))
    assert "0.0.0.0" not in ips
    assert "bad name!" not in dns
    assert ipaddress.ip_address("127.0.0.1")


def test_links_use_https_when_asked():
    links = network.server_links("0.0.0.0", 5443, lan=lambda: "192.168.1.42", scheme="https")
    assert links[0] == ("Local", "https://localhost:5443")
    assert ("Network", "https://192.168.1.42:5443") in links


def test_certificate_route_serves_the_public_certificate_only(tmp_path, monkeypatch):
    monkeypatch.setenv("HDMI_TRANSFER_STATE_DIR", str(tmp_path))
    from hdmi_transfer.interfaces.web.app_factory import create_app

    app = create_app(runtime=False)
    client = app.test_client()
    assert client.get("/certificate").status_code == 404

    cert_path, _ = ensure_certificate(tmp_path / "tls", [])
    app.config["TLS_CERT"] = str(cert_path)
    response = client.get("/certificate")
    assert response.status_code == 200
    assert response.data.startswith(b"-----BEGIN CERTIFICATE-----")
    assert b"PRIVATE KEY" not in response.data
    assert "hdmi-transfer.crt" in response.headers["Content-Disposition"]


def test_https_option_defaults_to_port_5443():
    from hdmi_transfer.web.__main__ import parse_args

    args = parse_args(["--https"])
    assert args.https is True and args.port == 5443
    assert parse_args([]).port == 5000
    assert parse_args(["--https", "--port", "8443"]).port == 8443


def test_tls_mode_option():
    from hdmi_transfer.web.__main__ import parse_args

    assert parse_args([]).tls == "http"
    assert parse_args(["--https"]).tls == "https"
    assert parse_args(["--tls", "auto"]).tls == "auto"
    assert parse_args(["--tls", "auto"]).port is None
    assert parse_args(["--tls", "http"]).port == 5000


def test_auto_mode_uses_https_when_the_certificate_works(tmp_path):
    from hdmi_transfer.web.__main__ import parse_args, resolve_tls

    plan = resolve_tls(parse_args(["--tls", "auto"]), ensure=lambda: ensure_certificate(tmp_path),
                       port_free=lambda host, port: True)
    assert plan.scheme == "https" and plan.port == 5443
    assert plan.cert and plan.key and plan.fallback_reason is None


def test_auto_mode_falls_back_to_http_when_the_certificate_fails():
    from hdmi_transfer.web.__main__ import parse_args, resolve_tls

    def broken():
        raise RuntimeError("no cryptography backend")

    plan = resolve_tls(parse_args(["--tls", "auto"]), ensure=broken, port_free=lambda host, port: True)
    assert plan.scheme == "http" and plan.port == 5000 and plan.cert is None
    assert "no cryptography backend" in plan.fallback_reason


def test_auto_mode_falls_back_to_http_when_the_https_port_is_taken(tmp_path):
    from hdmi_transfer.web.__main__ import parse_args, resolve_tls

    plan = resolve_tls(parse_args(["--tls", "auto"]), ensure=lambda: ensure_certificate(tmp_path),
                       port_free=lambda host, port: port != 5443)
    assert plan.scheme == "http" and plan.port == 5000
    assert "5443" in plan.fallback_reason


def test_auto_mode_keeps_an_explicit_port_on_fallback():
    from hdmi_transfer.web.__main__ import parse_args, resolve_tls

    def broken():
        raise OSError("read-only state folder")

    plan = resolve_tls(parse_args(["--tls", "auto", "--port", "8080"]), ensure=broken,
                       port_free=lambda host, port: True)
    assert plan.scheme == "http" and plan.port == 8080


def test_https_mode_does_not_fall_back():
    import pytest
    from hdmi_transfer.web.__main__ import parse_args, resolve_tls

    def broken():
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        resolve_tls(parse_args(["--https"]), ensure=broken, port_free=lambda host, port: True)


def test_later_mode_options_win_so_start_scripts_can_default_to_auto():
    from hdmi_transfer.web.__main__ import parse_args

    assert parse_args(["--tls", "auto", "--http"]).tls == "http"
    assert parse_args(["--tls", "auto", "--https"]).tls == "https"
    assert parse_args(["--tls", "auto"]).tls == "auto"


def test_windows_launcher_retries_native_faults_only(monkeypatch):
    from hdmi_transfer.web import __main__ as launcher

    waits = []
    monkeypatch.setattr(launcher.time, "sleep", waits.append)
    for codes in ([0], [1], [2], [0xC000013A], [0xC0000005, 0], [3, 3, 3]):
        exits = iter(codes)

        def run(command, *, env, exits=exits):
            assert env["HDMI_WEB_CHILD"] == "1"
            assert "hdmi_transfer.web" in command
            return next(exits)

        monkeypatch.setattr(launcher.subprocess, "call", run)
        waits.clear()
        assert launcher._supervise_windows() == codes[-1]
        assert waits == [1, 2][:len(codes) - 1]


def test_windows_receiver_rejects_duplicate_launch_and_releases_lock(monkeypatch, tmp_path):
    import pytest

    pytest.importorskip("msvcrt")
    from hdmi_transfer.web.__main__ import _receiver_lock

    monkeypatch.setenv("HDMI_TRANSFER_STATE_DIR", str(tmp_path))
    with _receiver_lock(5443), pytest.raises(SystemExit, match="already running"), _receiver_lock(5443):
        pytest.fail("second receiver acquired the same port")
    with _receiver_lock(5443):
        pass
