from __future__ import annotations

from pathlib import Path

from hdmi_transfer.domain.protocol_manifest import get_protocol_manifest

from tools.build_sender_html import (
    build_sender_assets,
    build_sender_html,
    check_sender_assets,
)


def test_build_sender_html_uses_protocol_manifest(tmp_path):
    output = build_sender_html(tmp_path / "sender.html")
    text = output.read_text(encoding="utf-8")
    manifest = get_protocol_manifest()

    assert "const SEQ_MAGIC = 0xDA7A;" in text
    assert f"const FOUNTAIN_MAGIC = 0x{manifest.fountain.current_magic:04X};" in text
    assert f"const FOUNTAIN_HEADER_PRE_CRC = {manifest.fountain.header_pre_crc};" in text


def test_build_sender_html_is_reproducible(tmp_path):
    first = build_sender_html(tmp_path / "sender-a.html").read_bytes()
    second = build_sender_html(tmp_path / "sender-b.html").read_bytes()

    assert first == second


def test_check_sender_assets_accepts_fresh_outputs(tmp_path):
    protocol_output = tmp_path / "protocol.generated.js"
    sender_output = tmp_path / "sender.html"
    build_sender_assets(
        protocol_output=protocol_output,
        sender_output=sender_output,
    )

    assert check_sender_assets(
        protocol_output=protocol_output,
        sender_output=sender_output,
    ) == []


def test_check_sender_assets_detects_drift(tmp_path):
    protocol_output = tmp_path / "protocol.generated.js"
    sender_output = tmp_path / "sender.html"
    build_sender_assets(
        protocol_output=protocol_output,
        sender_output=sender_output,
    )
    sender_output.write_text("drift", encoding="utf-8")

    assert check_sender_assets(
        protocol_output=protocol_output,
        sender_output=sender_output,
    ) == [sender_output]


def test_standalone_matches_served_and_packaged_sender(tmp_path, monkeypatch):
    from hdmi_transfer.interfaces.browser_sender import render_sender_html
    from hdmi_transfer.interfaces.web import create_app

    monkeypatch.setenv("HDMI_TRANSFER_STATE_DIR", str(tmp_path / "state"))
    standalone = Path(__file__).resolve().parents[1] / "sender.html"
    expected = standalone.read_bytes()
    assert expected == render_sender_html().encode("utf-8")
    app = create_app(output_dir=str(tmp_path / "out"), runtime=False)
    try:
        for path in (standalone, tmp_path / "absent.html"):
            app.config["SENDER_HTML"] = str(path)
            with app.test_client().get("/sender/app") as response:
                assert response.status_code == 200
                assert response.data == expected
    finally:
        app.shutdown_runtime()
