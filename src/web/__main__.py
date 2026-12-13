"""Launch the HDMI Transfer web application.

Usage::

    python -m hdmi_transfer.web
    python -m hdmi_transfer.web --port 8080
    python -m hdmi_transfer.web --host 127.0.0.1
    python -m hdmi_transfer.web --no-banner
    python -m hdmi_transfer.web --https
    python -m hdmi_transfer.web --tls auto

``--tls auto`` (used by start.bat / start.sh) starts over HTTPS when it can and
falls back to HTTP otherwise: certificate creation failing, or port 5443 taken.
``--http`` and ``--https`` force a mode; the last mode option wins.

``--https`` serves the same application over HTTPS (port 5443 by default) with
a self-signed certificate kept in the state folder, or with ``--cert`` and
``--key``. Browser notifications need it when the page is opened from another
PC; that PC trusts the certificate once by installing ``/certificate``.

The server listens on every network interface by default, so other computers
on the LAN can open it; ``--host 127.0.0.1`` keeps it on this computer.

On an interactive terminal the server prints the logo and its address first;
``HDMI_NO_BANNER=1`` also turns that off.
"""

from __future__ import annotations

import argparse
import contextlib
import socket
import ssl
from dataclasses import dataclass
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

from hdmi_transfer.web import banner, network


def _display_path(path: str) -> str:
    """Show the output folder relative to the launch directory when inside it."""
    full = os.path.abspath(path)
    try:
        relative = os.path.relpath(full)
    except ValueError:  # another drive on Windows
        return full
    return full if relative.startswith("..") else relative + os.sep


def _quiet_server(debug: bool) -> None:
    """Keep the terminal to the banner: no Flask banner, request log or OpenCV warnings.

    Must run before OpenCV is imported for its log level to apply.
    """
    os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")
    if debug:
        return
    import flask.cli

    flask.cli.show_server_banner = lambda *_args, **_kwargs: None
    logging.getLogger("werkzeug").setLevel(logging.ERROR)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="hdmi-web",
        description="HDMI Transfer web application",
    )
    parser.add_argument(
        "--host",
        default="0.0.0.0",  # reachable from the LAN on purpose
        help="address to listen on (default: every interface; 127.0.0.1 for this PC only)",
    )
    parser.add_argument("--port", type=int, default=None,
                        help="port to listen on (default: 5000, or 5443 with --https)")
    parser.add_argument("--debug", action="store_true")
    parser.add_argument(
        "--no-banner",
        action="store_true",
        help="do not print the logo banner at startup",
    )
    parser.add_argument(
        "--tls",
        choices=("http", "https", "auto"),
        default="http",
        help="http (default), https with a self-signed certificate (needed for browser "
             "notifications from other PCs), or auto: https when possible, else http",
    )
    parser.add_argument(
        "--https",
        action="store_const",
        const="https",
        dest="tls",
        help="same as --tls https",
    )
    parser.add_argument(
        "--http",
        action="store_const",
        const="http",
        dest="tls",
        help="same as --tls http",
    )
    parser.add_argument("--cert", help="certificate PEM file to use with --https instead of the generated one")
    parser.add_argument("--key", help="private key PEM file for --cert")
    args = parser.parse_args(argv)
    if (args.cert or args.key) and not (args.cert and args.key):
        parser.error("--cert and --key go together")
    if args.cert and args.tls == "http":
        args.tls = "https"
    args.https = args.tls == "https"
    if args.port is None and args.tls != "auto":
        args.port = HTTPS_PORT if args.https else HTTP_PORT
    return args


HTTP_PORT = 5000
HTTPS_PORT = 5443


@dataclass(frozen=True)
class TlsPlan:
    scheme: str
    port: int
    cert: str | None = None
    key: str | None = None
    fallback_reason: str | None = None


def _port_free(host: str, port: int) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


def _certificate_files(args: argparse.Namespace, ensure) -> tuple[str, str]:
    if args.cert:
        cert_path, key_path = args.cert, args.key
    else:
        cert_path, key_path = ensure()
    # Fails here, not in app.run, when the files cannot serve TLS.
    ssl.create_default_context(ssl.Purpose.CLIENT_AUTH).load_cert_chain(str(cert_path), str(key_path))
    return str(cert_path), str(key_path)


def resolve_tls(args: argparse.Namespace, *, ensure=None, port_free=_port_free) -> TlsPlan:
    """Decide http or https. In auto mode any https failure falls back to http."""
    if ensure is None:
        from hdmi_transfer.web.tls import ensure_certificate as ensure
    if args.tls == "http":
        return TlsPlan("http", args.port)
    if args.tls == "https":
        cert, key = _certificate_files(args, ensure)
        return TlsPlan("https", args.port, cert, key)
    https_port = args.port or HTTPS_PORT
    try:
        if not port_free(args.host, https_port):
            raise OSError(f"port {https_port} is already in use")
        cert, key = _certificate_files(args, ensure)
    except Exception as exc:  # auto mode: any https problem means http
        return TlsPlan("http", args.port or HTTP_PORT, fallback_reason=str(exc) or type(exc).__name__)
    return TlsPlan("https", https_port, cert, key)


@contextlib.contextmanager
def _receiver_lock(port: int):
    """Windows can bind both 0.0.0.0 and 127.0.0.1 on the same port."""
    import msvcrt

    state = Path(os.environ.get("HDMI_TRANSFER_STATE_DIR", Path.home() / ".hdmi-transfer"))
    state.mkdir(parents=True, exist_ok=True)
    with (state / f"receiver-{port}.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise SystemExit(f"HDMI Transfer is already running on port {port}.") from exc
        yield  # Closing the file releases the lock, including on process exit.


def _supervise_windows() -> int:
    """Keep the launcher outside native camera drivers' crash boundary."""
    command = [sys.executable, "-X", "faulthandler", "-m", "hdmi_transfer.web", *sys.argv[1:]]
    env = dict(os.environ, HDMI_WEB_CHILD="1")
    for attempt in range(3):
        code = subprocess.call(command, env=env)
        # Windows reports native faults as NTSTATUS, and CRT abort as 3.
        # Leave Ctrl+C, normal exits and configuration errors alone.
        status = code & 0xFFFFFFFF
        if status == 0xC000013A or (status < 0xC0000000 and status != 3):
            return code
        if attempt == 2:
            break
        print(f"Receiver exited (0x{status:08X}). Restarting ({attempt + 1}/2)...",
              file=sys.stderr, flush=True)
        time.sleep(2 ** attempt)
    return code


def main() -> None:
    args = parse_args()
    if sys.platform == "win32" and not args.debug and not os.environ.get("HDMI_WEB_CHILD"):
        try:
            with _receiver_lock(args.port or HTTPS_PORT):
                raise SystemExit(_supervise_windows())
        except KeyboardInterrupt:
            return

    _quiet_server(args.debug)
    from hdmi_transfer.interfaces.web import create_app

    plan = resolve_tls(args)
    if plan.fallback_reason:
        print(f"HTTPS unavailable ({plan.fallback_reason}); starting over HTTP.", flush=True)
    app = create_app()
    ssl_context = None
    if plan.scheme == "https":
        app.config["TLS_CERT"] = plan.cert
        ssl_context = (plan.cert, plan.key)
    links = network.server_links(args.host, plan.port, scheme=plan.scheme)
    received = _display_path(app.config["OUTPUT_DIR"])
    if args.no_banner or not banner.show(links, received):
        for label, url in links:
            print(f"HDMI Transfer {label}: {url}")
    try:
        app.run(host=args.host, port=plan.port, debug=args.debug, threaded=True,
                ssl_context=ssl_context)
    except KeyboardInterrupt:
        print("\nStopping HDMI Transfer web server...")
    finally:
        with contextlib.suppress(Exception):
            app.shutdown_runtime()


if __name__ == "__main__":
    main()
