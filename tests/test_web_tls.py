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
