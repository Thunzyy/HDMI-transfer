import io
import re

import pytest
from hdmi_transfer.web import banner

URL = "http://127.0.0.1:5000"
LINKS = [("Local", URL)]
RECEIVED = "received_files/"
ANSI = re.compile(r"\x1b\[[0-9;]*m|\x1b\]8;;[^\x1b]*\x1b\\")


class Tty(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("HDMI_NO_BANNER", "WERKZEUG_RUN_MAIN", "NO_COLOR", "TERM"):
        monkeypatch.delenv(name, raising=False)


def test_logo_draws_rings_plug_and_streams():
    text = "\n".join(banner.logo_lines(colour=False))
    assert any(0x2801 <= ord(ch) <= 0x28FF for ch in text)  # Braille rings
    assert "╭───" in text and "━━━" in text and "▮ ▮ ▮ █ ▮ ▮ ▮" in text
    assert "┃" in text
    lines = text.split("\n")
    assert lines[0].strip() and lines[-1].strip()  # empty rows trimmed
    assert all(len(line) == banner.LOGO_WIDTH for line in lines)


def test_wide_terminal_puts_logo_and_details_side_by_side_in_a_box():
    text = banner.render(LINKS, RECEIVED, columns=120, colour=False)
    lines = text.split("\n")
    assert lines[0].startswith("╭─ HDMI Transfer v")
    assert lines[-1].startswith("╰")
    assert len({len(line) for line in lines}) == 1
    assert any(
        "██╗" in line and any(0x2801 <= ord(ch) <= 0x28FF for ch in line)
        for line in lines
    )
    assert URL in text and RECEIVED in text


def test_narrow_terminal_stacks_then_falls_back_to_text():
    stacked = banner.render(LINKS, RECEIVED, columns=70, colour=False)
    assert "╭─ HDMI" not in stacked and "██╗" in stacked and URL in stacked
    assert all(len(line) <= 70 for line in stacked.split("\n"))

    plain = banner.render(LINKS, RECEIVED, columns=40, colour=False)
    assert "██" not in plain and URL in plain


def test_colour_sequences_do_not_change_the_layout():
    coloured = banner.render(LINKS, RECEIVED, columns=120, colour=True)
    plain = banner.render(LINKS, RECEIVED, columns=120, colour=False)
    assert "\x1b[" in coloured
    assert ANSI.sub("", coloured) == plain


def test_long_paths_are_shortened_from_the_left():
    path = "C:\\" + "very-long-folder\\" * 6 + "received_files"
    text = banner.render(LINKS, path, columns=120, colour=False)
    assert "…" in text and "received_files" in text


def test_show_prints_on_a_terminal():
    stream = Tty()
    assert banner.show(LINKS, RECEIVED, stream=stream) is True
    assert URL in stream.getvalue()


def test_show_without_colour(monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    stream = Tty()
    assert banner.show(LINKS, RECEIVED, stream=stream) is True
    assert "\x1b[" not in stream.getvalue()


@pytest.mark.parametrize("env", ["HDMI_NO_BANNER", "WERKZEUG_RUN_MAIN"])
def test_show_can_be_turned_off(monkeypatch, env):
    monkeypatch.setenv(env, "1")
    stream = Tty()
    assert banner.show(LINKS, RECEIVED, stream=stream) is False
    assert stream.getvalue() == ""


def test_show_is_skipped_off_a_terminal():
    stream = io.StringIO()
    assert banner.show(LINKS, RECEIVED, stream=stream) is False
    assert stream.getvalue() == ""


def test_network_addresses_widen_the_details_column():
    links = [
        ("Local", "http://localhost:5000"),
        ("Network", "http://192.168.100.200:5000"),
        ("Sender", "http://192.168.100.200:5000/sender"),
    ]
    text = banner.render(links, RECEIVED, columns=120, colour=False)
    for _label, url in links:
        assert url in text
    assert len({len(line) for line in text.splitlines()}) == 1


def test_addresses_are_clickable_hyperlinks():
    links = [("Local", URL), ("Sender", "http://192.168.1.20:5000/sender")]
    coloured = banner.render(links, RECEIVED, columns=120, colour=True)
    for _label, url in links:
        assert f"\x1b]8;;{url}\x1b\\" in coloured
    assert coloured.count("\x1b]8;;\x1b\\") == len(links)
    plain = banner.render(links, RECEIVED, columns=120, colour=False)
    assert "\x1b]8" not in plain
