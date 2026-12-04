"""Self-signed HTTPS certificate for ``hdmi-web --https``.

Browsers only allow some features, such as notifications, on ``https`` or
``localhost``. The receiver keeps one certificate in its state folder that
names ``localhost``, the loopback addresses, this computer's name and its LAN
address. It is reused while it still covers those names and is valid, and
replaced otherwise. Other PCs trust it once by installing ``/certificate``.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import os
import re
import socket
from collections.abc import Iterable
from pathlib import Path

_VALID_DAYS = 825  # longest validity browsers accept for a server certificate
_RENEW_BEFORE = dt.timedelta(days=30)
_HOSTNAME = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")


def default_tls_dir() -> Path:
    state_dir = Path(os.environ.get("HDMI_TRANSFER_STATE_DIR", Path.home() / ".hdmi-transfer"))
    return state_dir / "tls"


def local_names() -> list[str]:
    """This computer's name and LAN address, when known."""
    from hdmi_transfer.web.network import lan_address

    names = []
    try:
        names.append(socket.gethostname())
    except OSError:
        pass
    ip = lan_address()
    if ip:
        names.append(ip)
    return names


def _split(names: Iterable[str]) -> tuple[set[str], set[str]]:
    dns, ips = {"localhost"}, {"127.0.0.1", "::1"}
    for name in names:
        name = (name or "").strip()
        if not name:
            continue
        try:
            ip = ipaddress.ip_address(name)
        except ValueError:
            if _HOSTNAME.match(name):
                dns.add(name.lower())
            continue
        if not ip.is_unspecified:
            ips.add(str(ip))
    return dns, ips


def _covers(cert_path: Path, key_path: Path, dns: set[str], ips: set[str]) -> bool:
    from cryptography import x509

    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        key_path.read_bytes()
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except (OSError, ValueError, x509.ExtensionNotFound):
        return False
    have_dns = {name.lower() for name in san.get_values_for_type(x509.DNSName)}
    have_ips = {str(ip) for ip in san.get_values_for_type(x509.IPAddress)}
    fresh = cert.not_valid_after_utc - _RENEW_BEFORE > dt.datetime.now(dt.UTC)
    return fresh and dns <= have_dns and ips <= have_ips


def _write_private(path: Path, data: bytes) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
    os.replace(temporary, path)


def _generate(cert_path: Path, key_path: Path, dns: set[str], ips: set[str]) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "HDMI Transfer receiver"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "HDMI Transfer (self-signed)"),
    ])
    now = dt.datetime.now(dt.UTC)
    alt_names = [x509.DNSName(n) for n in sorted(dns)] + [
        x509.IPAddress(ipaddress.ip_address(ip)) for ip in sorted(ips)
    ]
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=_VALID_DAYS))
        .add_extension(x509.SubjectAlternativeName(alt_names), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=False,
                crl_sign=False, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path.parent.mkdir(parents=True, exist_ok=True)
    _write_private(key_path, key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    _write_private(cert_path, cert.public_bytes(serialization.Encoding.PEM))


def ensure_certificate(directory: str | Path | None = None,
                       names: Iterable[str] | None = None) -> tuple[Path, Path]:
    """Return ``(cert, key)`` paths, creating or renewing the certificate when needed."""
    directory = Path(directory) if directory is not None else default_tls_dir()
    cert_path, key_path = directory / "cert.pem", directory / "key.pem"
    dns, ips = _split(local_names() if names is None else names)
    if not _covers(cert_path, key_path, dns, ips):
        _generate(cert_path, key_path, dns, ips)
    return cert_path, key_path
