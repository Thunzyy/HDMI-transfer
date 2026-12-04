"""Launch the HDMI Transfer web application.

Usage::

    python -m hdmi_transfer.web
    python -m hdmi_transfer.web --port 8080
    python -m hdmi_transfer.web --host 127.0.0.1
    python -m hdmi_transfer.web --no-banner
    python -m hdmi_transfer.web --https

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
import logging
import os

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
        "--https",
        action="store_true",
        help="serve over HTTPS with a self-signed certificate (needed for browser "
             "notifications from other PCs)",
    )
    parser.add_argument("--cert", help="certificate PEM file to use with --https instead of the generated one")
    parser.add_argument("--key", help="private key PEM file for --cert")
    args = parser.parse_args(argv)
    if (args.cert or args.key) and not (args.cert and args.key):
        parser.error("--cert and --key go together")
    if args.cert:
        args.https = True
    if args.port is None:
        args.port = 5443 if args.https else 5000
    return args


def main() -> None:
    args = parse_args()

    _quiet_server(args.debug)
    from hdmi_transfer.interfaces.web import create_app

    app = create_app()
    ssl_context = None
    if args.https:
        if args.cert:
            cert_path, key_path = args.cert, args.key
        else:
            from hdmi_transfer.web.tls import ensure_certificate

            cert_path, key_path = ensure_certificate()
        app.config["TLS_CERT"] = str(cert_path)
        ssl_context = (str(cert_path), str(key_path))
    links = network.server_links(args.host, args.port, scheme="https" if args.https else "http")
    received = _display_path(app.config["OUTPUT_DIR"])
    if args.no_banner or not banner.show(links, received):
        for label, url in links:
            print(f"HDMI Transfer {label}: {url}")
    try:
        app.run(host=args.host, port=args.port, debug=args.debug, threaded=True,
                ssl_context=ssl_context)
    except KeyboardInterrupt:
        print("\nStopping HDMI Transfer web server...")
    finally:
        with contextlib.suppress(Exception):
            app.shutdown_runtime()


if __name__ == "__main__":
    main()
