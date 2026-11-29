"""Startup banner: the HDMI Transfer logo drawn with terminal characters.

The rings of ``docs/images/logo.svg`` are drawn with Braille dots (2 x 4 dots
per cell, so circles stay smooth), the plug with box-drawing characters and
the data streams with vertical bars. Next to the logo sit the name in block
letters and the server details.

The banner is printed only on an interactive terminal, in 24-bit colour unless
``NO_COLOR`` is set. ``HDMI_NO_BANNER=1`` hides it.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import sys
from collections.abc import Sequence
from typing import TextIO

from hdmi_transfer import __version__

Colour = tuple[int, int, int]

LIGHT: Colour = (0x9D, 0xEE, 0xFF)
MID: Colour = (0x48, 0xC2, 0xE1)
DEEP: Colour = (0x21, 0x61, 0x89)
WHITE: Colour = (0xE8, 0xFB, 0xFF)
MUTED: Colour = (0x6F, 0x8F, 0xA3)

# Rings of the logo: radius, half thickness, dash, gap, start angle, opacity.
_RINGS = (
    (182.0, 3.0, 8.0, 22.0, 25.0, 0.30),
    (163.0, 2.5, 0.0, 0.0, 0.0, 0.40),
    (150.0, 4.5, 60.0, 30.0, 75.0, 0.60),
    (112.0, 2.5, 3.0, 12.0, -15.0, 0.50),
)
_BRAILLE_BITS = ((0x01, 0x08), (0x02, 0x10), (0x04, 0x20), (0x40, 0x80))

_PLUG = (
    "╭───────────────────────╮",
    "│                       │",
    "│  ━━━━━━━━━━━━━━━━━━━  │",
    "│                       │",
    "╰╮                     ╭╯",
    " ╰╮   ▮ ▮ ▮ █ ▮ ▮ ▮   ╭╯ ",
    "  ╰───────────────────╯  ",
)
_PLUG_BAR_ROW = 2
_PLUG_PIN_ROW = 5

# Data streams above the plug: offset from its centre, glyph, length.
_STREAMS = ((0, "┃", 6), (-4, "│", 4), (-7, "╎", 3), (4, "│", 5), (7, "╎", 2))

_LETTERS = {
    "H": ("██╗  ██╗", "██║  ██║", "███████║", "██╔══██║", "██║  ██║", "╚═╝  ╚═╝"),
    "D": ("██████╗ ", "██╔══██╗", "██║  ██║", "██║  ██║", "██████╔╝", "╚═════╝ "),
    "M": (
        "███╗   ███╗",
        "████╗ ████║",
        "██╔████╔██║",
        "██║╚██╔╝██║",
        "██║ ╚═╝ ██║",
        "╚═╝     ╚═╝",
    ),
    "I": ("██╗", "██║", "██║", "██║", "██║", "╚═╝"),
}

# Colour codes and OSC 8 hyperlink markers: both take no room on screen.
_ANSI = re.compile(r"\x1b\[[0-9;]*m|\x1b\]8;;[^\x1b]*\x1b\\")

LOGO_WIDTH = 50
LOGO_HEIGHT = 23


class Cell:
    __slots__ = ("bold", "char", "colour")

    def __init__(self, char: str = " ", colour: Colour | None = None, bold: bool = False):
        self.char = char
        self.colour = colour
        self.bold = bold


def _mix(a: Colour, b: Colour, t: float) -> Colour:
    t = min(max(t, 0.0), 1.0)
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))  # type: ignore[return-value]


def _paint(text: str, colour: Colour | None, bold: bool = False, *, enabled: bool) -> str:
    if not enabled or colour is None or not text.strip():
        return text
    weight = "1;" if bold else ""
    return f"\x1b[{weight}38;2;{colour[0]};{colour[1]};{colour[2]}m{text}\x1b[0m"


def _hyperlink(text: str, url: str, *, enabled: bool) -> str:
    """Make ``text`` open ``url`` on click (OSC 8); other terminals show plain text."""
    if not enabled:
        return text
    return f"\x1b]8;;{url}\x1b\\{text}\x1b]8;;\x1b\\"


def visible_len(text: str) -> int:
    return len(_ANSI.sub("", text))


def logo_cells(width: int = LOGO_WIDTH, height: int = LOGO_HEIGHT) -> list[list[Cell]]:
    """Draw the logo on a ``width`` x ``height`` grid of coloured characters."""
    dots_w, dots_h = width * 2, height * 4
    unit_x, unit_y = 500.0 / dots_w, 500.0 / dots_h
    bits = [[0] * width for _ in range(height)]
    shade = [[0.0] * width for _ in range(height)]
    for dy in range(dots_h):
        y = (dy + 0.5) * unit_y - 250.0
        for dx in range(dots_w):
            x = (dx + 0.5) * unit_x - 250.0
            dist = math.hypot(x, y)
            angle = math.atan2(y, x)
            for radius, half, dash, gap, start, opacity in _RINGS:
                if abs(dist - radius) > half:
                    continue
                if dash:
                    arc = radius * ((angle - math.radians(start)) % (2 * math.pi))
                    if arc % (dash + gap) >= dash:
                        continue
                row, col = dy // 4, dx // 2
                bits[row][col] |= _BRAILLE_BITS[dy % 4][dx % 2]
                shade[row][col] = max(shade[row][col], opacity)

    grid = [
        [
            Cell(chr(0x2800 + b), _mix(DEEP, MID, (shade[r][c] - 0.3) / 0.3))
            if b
            else Cell()
            for c, b in enumerate(row)
        ]
        for r, row in enumerate(bits)
    ]

    plug_w = len(_PLUG[0])
    top = round(height * 180 / 500)
    left = (width - plug_w) // 2
    for i, line in enumerate(_PLUG):
        for j, char in enumerate(line):
            inside = line[: j + 1].strip() and line[j:].strip()
            if char == " " and not inside:
                continue
            if i == _PLUG_BAR_ROW and char == "━" or i == _PLUG_PIN_ROW and char in "▮█":
                colour, bold = LIGHT, True
            else:
                edge = abs(j - plug_w / 2) / (plug_w / 2)
                colour, bold = _mix(LIGHT, MID, edge), True
            grid[top + i][left + j] = Cell(char, colour, bold)

    centre = left + plug_w // 2
    for offset, glyph, length in _STREAMS:
        for k in range(length):
            row = top - 1 - k
            if row >= 0:
                grid[row][centre + offset] = Cell(glyph, _mix(LIGHT, DEEP, k / 6))

    # Trim empty rows at the top and bottom.
    while grid and all(cell.char == " " for cell in grid[0]):
        grid.pop(0)
    while grid and all(cell.char == " " for cell in grid[-1]):
        grid.pop()
    return grid


def logo_lines(colour: bool = True) -> list[str]:
    lines = []
    for row in logo_cells():
        parts = []
        for cell in row:
            parts.append(_paint(cell.char, cell.colour, cell.bold, enabled=colour))
        lines.append("".join(parts))
    return lines


def title_lines(colour: bool = True) -> list[str]:
    rows = ["".join(_LETTERS[ch][r] for ch in "HDMI") for r in range(6)]
    gradient = (LIGHT, LIGHT, MID, MID, DEEP, DEEP)
    return [_paint(row, gradient[i], True, enabled=colour) for i, row in enumerate(rows)]


def _shorten(text: str, width: int) -> str:
    return text if len(text) <= width else "…" + text[-(width - 1):]


Link = tuple[str, str]

_LABEL = 10


def info_width(links: Sequence[Link]) -> int:
    """Width of the details column: wide enough for every address, within limits."""
    longest = max((len(url) for _label, url in links), default=0)
    return max(36, min(48, _LABEL + longest))


def info_lines(
    links: Sequence[Link], received: str, colour: bool = True, width: int = 36
) -> list[str]:
    def row(label: str, value: str, url: str | None = None) -> str:
        shown = _paint(_shorten(value, width - _LABEL), WHITE, enabled=colour)
        if url:
            shown = _hyperlink(shown, url, enabled=colour)
        return _paint(f"{label:<{_LABEL}}", MUTED, enabled=colour) + shown

    return [
        _paint("T R A N S F E R", LIGHT, True, enabled=colour),
        _paint("files over an HDMI video signal", MUTED, enabled=colour),
        "",
        *(row(label, url, url) for label, url in links),
        row("Received", received),
        row("Version", __version__),
        "",
        _paint("Press Ctrl+C to stop the server.", MUTED, enabled=colour),
    ]


def _boxed(rows: Sequence[str], width: int, title: str, colour: bool) -> list[str]:
    inner = width - 4
    label = f" {title} "
    top = "╭─" + label + "─" * (width - 3 - len(label)) + "╮"
    out = [_paint(top, DEEP, enabled=colour)]
    side = _paint("│", DEEP, enabled=colour)
    for line in rows:
        pad = inner - visible_len(line)
        out.append(f"{side} {line}{' ' * max(pad, 0)} {side}")
    out.append(_paint("╰" + "─" * (width - 2) + "╯", DEEP, enabled=colour))
    return out


def render(
    links: Sequence[Link], received: str, columns: int = 100, colour: bool = True
) -> str:
    """Return the banner laid out for a terminal ``columns`` wide.

    ``links`` are ``(label, url)`` pairs, such as the local and network addresses.
    """
    logo = logo_lines(colour)
    title = title_lines(colour)
    width = info_width(links)
    info = info_lines(links, received, colour, width)
    right = [*title, "", *info]
    title_text = f"HDMI Transfer v{__version__}"

    side_width = LOGO_WIDTH + 3 + width + 4
    if columns >= side_width:
        pad_top = max((len(logo) - len(right)) // 2, 0)
        right = [""] * pad_top + right
        height = max(len(logo), len(right))
        rows = []
        for i in range(height):
            left = logo[i] if i < len(logo) else ""
            left += " " * (LOGO_WIDTH - visible_len(left))
            rows.append(left + "   " + (right[i] if i < len(right) else ""))
        return "\n".join(_boxed(rows, side_width, title_text, colour))

    if columns >= LOGO_WIDTH + 4:
        indent = " " * ((columns - LOGO_WIDTH) // 2)
        text_indent = " " * max((columns - width) // 2, 0)
        lines = [indent + line for line in logo]
        lines += [""] + [text_indent + line if line else "" for line in [*title, "", *info]]
        return "\n".join(lines)

    return "\n".join([_paint(title_text, LIGHT, True, enabled=colour), *info[1:]])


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
    except Exception:  # noqa: BLE001, S110 - best effort, the banner is cosmetic
        pass


def show(links: Sequence[Link], received: str, stream: TextIO | None = None) -> bool:
    """Print the banner; return False when it was turned off."""
    stream = stream if stream is not None else sys.stdout
    if os.environ.get("HDMI_NO_BANNER") or os.environ.get("WERKZEUG_RUN_MAIN"):
        return False
    isatty = getattr(stream, "isatty", None)
    if not (isatty and isatty()):
        return False
    colour = not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"
    columns = shutil.get_terminal_size((100, 24)).columns
    if colour:
        _enable_windows_ansi(stream)
    try:
        stream.write("\n" + render(links, received, columns, colour) + "\n\n")
        stream.flush()
    except UnicodeEncodeError:
        return False
    return True
