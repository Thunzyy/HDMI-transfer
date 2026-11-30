"""Launch the HDMI Transfer web application.

Usage::

    python -m hdmi_transfer.web
    python -m hdmi_transfer.web --port 8080
    python -m hdmi_transfer.web --host 127.0.0.1
    python -m hdmi_transfer.web --no-banner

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


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="hdmi-web",
        description="HDMI Transfer web application",
    )
    parser.add_argument(
        "--host",
        default="0.0.0.0",  # reachable from the LAN on purpose
        help="address to listen on (default: every interface; 127.0.0.1 for this PC only)",
    )
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--debug", action="store_true")
    parser.add_argument(
        "--no-banner",
        action="store_true",
        help="do not print the logo banner at startup",
    )
    args = parser.parse_args()

    _quiet_server(args.debug)
    from hdmi_transfer.interfaces.web import create_app

    app = create_app()
    links = network.server_links(args.host, args.port)
    received = _display_path(app.config["OUTPUT_DIR"])
    if args.no_banner or not banner.show(links, received):
        for label, url in links:
            print(f"HDMI Transfer {label}: {url}")
    try:
        app.run(host=args.host, port=args.port, debug=args.debug, threaded=True)
    except KeyboardInterrupt:
        print("\nStopping HDMI Transfer web server...")
    finally:
        with contextlib.suppress(Exception):
            app.shutdown_runtime()


if __name__ == "__main__":
    main()
