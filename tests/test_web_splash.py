import io

import numpy as np
from hdmi_transfer.web import splash


def test_render_pixels_is_square_rgb_and_lit():
    pixels = splash.render_pixels(0.0, 48)
    assert pixels.shape == (48, 48, 3)
    assert pixels.dtype == np.uint8
    # The plug outline is always lit; the corners stay dark.
    assert pixels.max() > 200
    assert pixels[0, 0].max() < 40


def test_rings_and_streams_move_over_time():
    first = splash.render_pixels(0.0, 48)
    later = splash.render_pixels(0.7, 48)
    assert not np.array_equal(first, later)


def test_frame_uses_half_blocks_with_truecolor():
    text = splash.render_frame(0.3, 32)
    lines = text.split("\n")
    assert len(lines) == 16
    assert "▀" in text
    assert "\x1b[38;2;" in text and "\x1b[48;2;" in text


def test_play_is_skipped_when_not_a_terminal():
    stream = io.StringIO()
    assert splash.play(stream=stream) is False
    assert stream.getvalue() == ""


def test_play_is_skipped_by_env(monkeypatch):
    class Tty(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setenv("HDMI_NO_SPLASH", "1")
    stream = Tty()
    assert splash.play(stream=stream) is False
    assert stream.getvalue() == ""


def test_play_draws_frames_and_restores_cursor(monkeypatch):
    class Tty(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.delenv("HDMI_NO_SPLASH", raising=False)
    monkeypatch.delenv("WERKZEUG_RUN_MAIN", raising=False)
    monkeypatch.setattr(splash.time, "sleep", lambda _s: None)
    stream = Tty()
    assert splash.play(stream=stream, duration=0.1, size=24) is True
    out = stream.getvalue()
    assert out.startswith("\x1b[?25l")
    assert "\x1b[?25h" in out
    assert "HDMI Transfer" in out
