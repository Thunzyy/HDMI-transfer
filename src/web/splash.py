"""Animated startup logo for the terminal.

Renders the animated ``docs/images/logo.svg`` (rotating dashed rings, data
streams rising through a glowing HDMI plug) with Unicode half blocks and
24-bit colour. Each character cell holds two vertical pixels, so a square
logo of ``size`` pixels takes ``size`` columns and ``size // 2`` rows.

The animation only plays on an interactive terminal. Set ``HDMI_NO_SPLASH=1``
(or ``NO_COLOR``) to turn it off.
"""

from __future__ import annotations

import math
import os
import shutil
import sys
import time
from typing import TextIO

import numpy as np

VIEW = 500.0
CENTER = 250.0

# Colours from the SVG gradients.
_LIGHT = np.array([0x9D, 0xEE, 0xFF], dtype=np.float32)
_MID = np.array([0x48, 0xC2, 0xE1], dtype=np.float32)
_DEEP = np.array([0x21, 0x61, 0x89], dtype=np.float32)
_WHITE = np.array([255, 255, 255], dtype=np.float32)
_BACKGROUND = np.array([3, 9, 16], dtype=np.float32)

# Rings: radius, stroke width, dash, gap, opacity, degrees per second.
# Rotation runs three times faster than the SVG so a short splash shows it.
_RINGS = (
    (180.0, 2.0, 8.0, 24.0, 0.30, 3 * 360 / 15),
    (160.0, 1.5, 0.0, 0.0, 0.40, 0.0),
    (150.0, 3.0, 60.0, 30.0, 0.60, -3 * 360 / 20),
    (110.0, 1.0, 2.0, 12.0, 0.50, 3 * 360 / 10),
)
_RING_START_DEG = (25.0, 0.0, 75.0, -15.0)

# Streams: x, width, height, end offset, duration, begin, peak opacity, peak key.
_STREAMS = (
    (238.0, 24.0, 200.0, -200.0, 1.5, 0.0, 0.9, 0.3),
    (238.0, 24.0, 150.0, -200.0, 1.5, 0.75, 0.9, 0.3),
    (195.0, 6.0, 100.0, -100.0, 0.9, 0.2, 0.7, 0.5),
    (215.0, 10.0, 140.0, -150.0, 2.0, 0.8, 0.5, 0.4),
    (275.0, 10.0, 110.0, -130.0, 1.2, 0.1, 0.8, 0.4),
    (299.0, 6.0, 80.0, -90.0, 1.1, 0.6, 0.6, 0.5),
)

_PLUG = ((130, 180), (370, 180), (370, 260), (310, 330), (190, 330), (130, 260))
_PINS = (
    (180, 8, 20), (200, 8, 20), (220, 8, 20), (240, 10, 22),
    (262, 8, 20), (282, 8, 20), (302, 8, 20),
)

_HALF_BLOCK = "▀"


def _grid(size: int) -> tuple[np.ndarray, np.ndarray, float]:
    px = VIEW / size
    coords = (np.arange(size, dtype=np.float32) + 0.5) * px
    xs, ys = np.meshgrid(coords, coords)
    return xs, ys, px


def _stroke(dist: np.ndarray, width: float, px: float) -> np.ndarray:
    """Anti-aliased coverage of a stroke given the distance to its centre line."""
    half = max(width, px * 0.9) / 2
    return np.clip(half + px / 2 - dist, 0.0, px) / px


def _glow(dist: np.ndarray, radius: float = 18.0) -> np.ndarray:
    return np.exp(-((dist / radius) ** 2))


def _segment_distance(xs, ys, a, b) -> np.ndarray:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    t = np.clip(((xs - ax) * dx + (ys - ay) * dy) / (dx * dx + dy * dy), 0.0, 1.0)
    return np.hypot(xs - (ax + t * dx), ys - (ay + t * dy))


def _plug_distance(xs, ys, shift: float = 0.0) -> np.ndarray:
    points = [(x + shift, y + shift) for x, y in _PLUG]
    dist = None
    for a, b in zip(points, points[1:] + points[:1]):
        d = _segment_distance(xs, ys, a, b)
        dist = d if dist is None else np.minimum(dist, d)
    return dist


def _box_distance(xs, ys, x, y, w, h, radius) -> np.ndarray:
    """Signed distance to a rounded rectangle (negative inside)."""
    cx, cy = x + w / 2, y + h / 2
    qx = np.abs(xs - cx) - (w / 2 - radius)
    qy = np.abs(ys - cy) - (h / 2 - radius)
    outside = np.hypot(np.maximum(qx, 0), np.maximum(qy, 0))
    return outside + np.minimum(np.maximum(qx, qy), 0) - radius


def _gradient_colour(xs, ys) -> np.ndarray:
    """Approximate the radial ``hdmiGrad`` fill used by every glowing shape."""
    r = np.clip(np.hypot(xs - CENTER, ys - CENTER) / 275.0, 0.0, 1.0)[..., None]
    inner = np.clip(r / 0.6, 0.0, 1.0)
    outer = np.clip((r - 0.6) / 0.4, 0.0, 1.0)
    colour = _LIGHT + (_MID - _LIGHT) * inner
    return np.where(r < 0.6, colour, _MID + (_DEEP - _MID) * outer)


def _pulse(phase: float, peak: float, key: float) -> float:
    if phase < key:
        return peak * phase / key
    return peak * (1.0 - (phase - key) / (1.0 - key))


def render_pixels(t: float, size: int = 48) -> np.ndarray:
    """Return the logo at time ``t`` (seconds) as a ``size`` x ``size`` RGB image."""
    xs, ys, px = _grid(size)
    colour = _gradient_colour(xs, ys)
    light = np.zeros((size, size, 3), dtype=np.float32)

    radius = np.hypot(xs - CENTER, ys - CENTER)
    angle = np.arctan2(ys - CENTER, xs - CENTER)

    # Ambient flare behind everything.
    flare = np.clip(1.0 - radius / 250.0, 0.0, 1.0) ** 2 * 0.30
    light += _MID * flare[..., None]

    # Rotating dashed rings.
    for (r, width, dash, gap, opacity, speed), start in zip(_RINGS, _RING_START_DEG):
        dist = np.abs(radius - r)
        cover = _stroke(dist, width, px)
        if dash:
            rotation = math.radians(start + speed * t)
            arc = r * np.mod(angle - rotation, 2 * math.pi)
            on = np.mod(arc, dash + gap) < max(dash, px * 0.6)
            cover = cover * on
        ring_colour = _WHITE if r == 110.0 else colour
        light += ring_colour * (cover * opacity)[..., None]
        light += _MID * (_glow(dist, 8.0) * opacity * 0.15)[..., None]

    # Data streams rising through the plug.
    for x, width, height, end, dur, begin, peak, key in _STREAMS:
        phase = ((t - begin) / dur) % 1.0
        top = 180.0 + (end - 180.0) * phase
        alpha = _pulse(phase, peak, key)
        v = (ys - top) / height
        along = np.where(v < 0.4, v / 0.4, (1.0 - v) / 0.6)
        along = np.clip(along, 0.0, 1.0) * ((v >= 0) & (v <= 1))
        left = np.maximum(xs - px / 2, x)
        right = np.minimum(xs + px / 2, x + width)
        across = np.clip(right - left, 0.0, None) / px
        halo = _glow(np.abs(xs - (x + width / 2)), width / 2 + 12.0) * 0.35
        strength = along * np.maximum(across, halo) * alpha
        stream_colour = _LIGHT + (_MID - _LIGHT) * np.clip(v, 0, 1)[..., None]
        light += stream_colour * strength[..., None]

    # Dark shadow under the plug, so it reads as a solid object.
    shadow = _stroke(_plug_distance(xs, ys - 8.0), 16.0, px) * 0.8
    light *= (1.0 - shadow * 0.7)[..., None]

    # The glowing plug, its centre edge and pins.
    plug = _plug_distance(xs, ys)
    edge = _segment_distance(xs, ys, (160, 230), (340, 230))
    pins = None
    for x, w, h in _PINS:
        d = np.maximum(_box_distance(xs, ys, x, 275, w, h, 3.0), 0.0)
        pins = d if pins is None else np.minimum(pins, d)
    solid = np.maximum.reduce([
        _stroke(plug, 14.0, px),
        _stroke(edge, 8.0, px),
        _stroke(pins, 0.0, px) * np.clip(1.2 - pins / px, 0, 1),
    ])
    halo = _glow(np.minimum.reduce([plug, edge, pins]), 9.0) * 0.35
    light += colour * solid[..., None]
    light += _MID * (halo * (1.0 - solid))[..., None]

    # Thin white reflection on the top-left edges.
    light += _WHITE * (_stroke(_plug_distance(xs, ys, -1.5), 2.0, px) * 0.35)[..., None]

    image = _BACKGROUND + light
    return np.clip(image, 0, 255).astype(np.uint8)


def render_frame(t: float, size: int = 48, indent: int = 0) -> str:
    """Return the logo at time ``t`` as ANSI text, ``size // 2`` lines tall."""
    pixels = render_pixels(t, size)
    pad = " " * indent
    lines = []
    for row in range(0, size - 1, 2):
        parts = [pad]
        last = None
        for col in range(size):
            top = tuple(int(v) for v in pixels[row, col])
            bottom = tuple(int(v) for v in pixels[row + 1, col])
            if (top, bottom) != last:
                parts.append(
                    "\x1b[38;2;{};{};{}m\x1b[48;2;{};{};{}m".format(*top, *bottom)
                )
                last = (top, bottom)
            parts.append(_HALF_BLOCK)
        parts.append("\x1b[0m")
        lines.append("".join(parts))
    return "\n".join(lines)


def _title(columns: int) -> list[str]:
    title = "HDMI Transfer"
    tagline = "file transfer over a video signal"
    return [
        "\x1b[1;38;2;157;238;255m" + title.center(columns).rstrip() + "\x1b[0m",
        "\x1b[38;2;72;194;225m" + tagline.center(columns).rstrip() + "\x1b[0m",
    ]


def _enable_windows_ansi(stream: TextIO) -> None:
    if os.name != "nt":
        return
    try:
        import ctypes
        import msvcrt

        kernel32 = ctypes.windll.kernel32
        handle = msvcrt.get_osfhandle(stream.fileno())
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:  # noqa: BLE001, S110 - best effort, the splash is cosmetic
        pass


def should_play(stream: TextIO) -> bool:
    if os.environ.get("HDMI_NO_SPLASH") or os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("WERKZEUG_RUN_MAIN"):  # Flask reloader child process
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    isatty = getattr(stream, "isatty", None)
    return bool(isatty and isatty())


def play(
    stream: TextIO | None = None,
    duration: float = 3.0,
    size: int | None = None,
    fps: float = 30.0,
) -> bool:
    """Play the startup animation; return False when it was skipped."""
    stream = stream if stream is not None else sys.stdout
    if not should_play(stream):
        return False

    columns, rows = shutil.get_terminal_size((80, 24))
    if size is None:
        size = min(48, columns - 2, 2 * (rows - 6))
    size -= size % 2
    if size < 16:
        return False

    _enable_windows_ansi(stream)
    indent = max((columns - size) // 2, 0)
    height = size // 2
    title = _title(columns)
    stream.write("\x1b[?25l")
    start = time.monotonic()
    first = True
    try:
        while True:
            t = time.monotonic() - start
            frame = render_frame(t, size, indent)
            if not first:
                stream.write(f"\x1b[{height + len(title)}A\r")
            stream.write(frame + "\n" + "\n".join(title) + "\n")
            stream.flush()
            first = False
            if t >= duration:
                break
            time.sleep(max(0.0, 1.0 / fps - (time.monotonic() - start - t)))
    except KeyboardInterrupt:
        stream.write("\x1b[0m\x1b[?25h\n")
        stream.flush()
        raise SystemExit(130) from None
    stream.write("\x1b[?25h\n")
    stream.flush()
    return True
