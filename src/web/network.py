"""Addresses to show for the web server."""

from __future__ import annotations

import socket
from collections.abc import Callable
from functools import partial

Link = tuple[str, str]

ALL_INTERFACES = ("0.0.0.0", "::", "")
LOOPBACK = ("127.0.0.1", "localhost", "::1")


def _usable(ip: str | None) -> bool:
    return bool(ip) and not ip.startswith("127.") and ip != "0.0.0.0"


def lan_address() -> str | None:
    """Return this computer's IPv4 address on the local network, if any.

    Connecting a UDP socket sends nothing; it only asks the OS which interface
    would carry traffic off this machine.
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.254.254.254", 1))
            ip = probe.getsockname()[0]
        if _usable(ip):
            return ip
    except OSError:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
    except OSError:
        return None
    return ip if _usable(ip) else None


def _url(host: str, port: int, path: str = "", scheme: str = "http") -> str:
    shown = f"[{host}]" if ":" in host else host
    return f"{scheme}://{shown}:{port}{path}"


def server_links(
    host: str,
    port: int,
    lan: Callable[[], str | None] = lan_address,
    scheme: str = "http",
) -> list[Link]:
    """Return ``(label, url)`` pairs for where the server can be opened."""
    url = partial(_url, scheme=scheme)
    if host in ALL_INTERFACES:
        links = [("Local", url("localhost", port))]
        ip = lan()
        if ip:
            links += [("Network", url(ip, port)), ("Sender", url(ip, port, "/sender"))]
        return links
    if host in LOOPBACK:
        return [("Local", url(host, port))]
    return [("Web UI", url(host, port)), ("Sender", url(host, port, "/sender"))]
