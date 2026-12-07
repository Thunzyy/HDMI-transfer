from __future__ import annotations

from pathlib import Path

from hdmi_transfer.core.config import SEQ_MAGIC
from hdmi_transfer.domain.protocol_manifest import get_protocol_manifest
from hdmi_transfer.domain.transfer_defaults import DEFAULT_BITS_PER_CHANNEL, DEFAULT_MODE
from tools.build_sender_html import render_sender_html


def test_sender_html_sequential_magic_matches_core_config() -> None:
    sender_html = Path(__file__).resolve().parents[1] / "sender.html"
    text = sender_html.read_text(encoding="utf-8")
    manifest = get_protocol_manifest()
    expected = f"const SEQ_MAGIC = 0x{SEQ_MAGIC:04X};"
    assert expected in text
    assert f"const FOUNTAIN_MAGIC = 0x{manifest.fountain.current_magic:04X};" in text


def test_sender_html_matches_generated_output() -> None:
    sender_html = Path(__file__).resolve().parents[1] / "sender.html"
    assert sender_html.read_text(encoding="utf-8") == render_sender_html()


def test_sender_html_defaults_match_python_sender_behavior() -> None:
    sender_html = Path(__file__).resolve().parents[1] / "sender.html"
    text = sender_html.read_text(encoding="utf-8")
    assert f'const DEFAULT_TRANSFER_MODE = "{DEFAULT_MODE}";' in text
    assert f'const DEFAULT_TRANSFER_BPC = {DEFAULT_BITS_PER_CHANNEL};' in text
    assert 'protocol: DEFAULT_TRANSFER_MODE, bpc: DEFAULT_TRANSFER_BPC,' in text
    assert "fountainAutoStop: true," in text
    assert 'sequentialRedundancy: 1,' in text
    assert 'fpsMode: "auto"' in text
    assert 'setControl(fpsModeSelect, "auto")' in text
    assert 'const APP_SETTINGS_KEY = "hdmi_transfer_settings";' in text
    assert "applySharedAppDefaults()" in text
    assert "Recommended for most 2-PC setups" not in text  # no standing advice callout
    assert "Speed needs a 120 Hz or faster output" in text


def test_sender_html_contains_preflight_handshake_logic() -> None:
    sender_html = Path(__file__).resolve().parents[1] / "sender.html"
    text = sender_html.read_text(encoding="utf-8")

    assert "PREFLIGHT_FILENAME" in text
    assert 'resolveReceiverApiUrl("/api/receive/status")' in text
    assert "preflight_state" in text
    assert "waitForOfflineCalibration" in text
    assert "transfer_bpc" in text
    assert "PREFLIGHT_TRANSFER_CANDIDATE_TIMEOUT_MS" in text


def test_sender_html_waits_for_receiver_before_fountain_autostop() -> None:
    sender_html = Path(__file__).resolve().parents[1] / "sender.html"
    text = sender_html.read_text(encoding="utf-8")

    assert "waitForReceiverCompletion" in text
    assert 'state.phase = "wait_complete"' in text
    assert "Receiver still active after local fountain target" in text


def test_sender_html_supports_explicit_receiver_api_base_url() -> None:
    sender_html = Path(__file__).resolve().parents[1] / "sender.html"
    text = sender_html.read_text(encoding="utf-8")

    assert "receiverApi: false," in text
    assert 'const receiverApi = parseBoolParam(params.get("receiverApi"))' in text
    assert "runtimeOptions.receiverApi = receiverApi === true || runtimeOptions.apiBaseUrl.length > 0;" in text
    assert 'apiBaseUrl: ""' in text
    assert 'const apiBaseUrl = params.get("apiBaseUrl")' in text
    assert "resolveReceiverApiUrl(" in text


def test_sender_html_defaults_to_offline_two_pc_mode() -> None:
    sender_html = Path(__file__).resolve().parents[1] / "sender.html"
    text = sender_html.read_text(encoding="utf-8")

    assert 'id="modeCallout"' in text
    assert "Offline: no link to the receiver." not in text
    assert '<option value="sequential">Sequential</option>' in text
    assert "(debug)" not in text
    assert "window.prompt" not in text  # no native browser dialogs
    assert "Mode: Local 1-PC test." in text
    assert "Receiver API is enabled for preflight and auto-stop coordination on this machine." in text
    assert "function isReceiverApiEnabled()" in text
    assert (
        "return runtimeOptions.receiverApi || runtimeOptions.apiBaseUrl.length > 0\n"
        "      || runtimeOptions.senderPc !== null;"
    ) in text
    # Without a chosen sender PC ("This PC"), nothing turns the receiver API on.
    assert "senderPc: null," in text
    assert "? await waitForReceiverPreflight(runId)" in text
    assert ": await waitForOfflineCalibration(runId)" in text
    assert 'throw new Error("Receiver API disabled for offline sender mode");' in text


def test_sender_html_contains_dense_preflight_filler() -> None:
    sender_html = Path(__file__).resolve().parents[1] / "sender.html"
    text = sender_html.read_text(encoding="utf-8")

    assert "PREFLIGHT_BITS_PER_CHANNEL = 1" in text
    assert "PREFLIGHT_FILLER_BYTES" in text
    assert "applyPreflightVisualFiller" in text
    assert "applyNegotiatedTransferBpc" in text


def test_sender_pages_opt_out_of_browser_translation() -> None:
    # Chrome's translate bubble on a non-English PC covers part of the pattern.
    root = Path(__file__).resolve().parents[1]
    for page in (root / "sender.html", root / "src" / "web" / "static" / "sender-page.html"):
        text = page.read_text(encoding="utf-8")
        assert '<html lang="en" translate="no">' in text, page
        assert '<meta name="google" content="notranslate"/>' in text, page


def test_sender_html_exposes_segmented_constants() -> None:
    sender_html = Path(__file__).resolve().parents[1] / "sender.html"
    text = sender_html.read_text(encoding="utf-8")
    assert "const SEGMENTED_MAGIC = 0x5E67;" in text
    assert "const SEG_DATA_HEADER_LEN = 33;" in text
    assert "const SEG_HEADER_FRAME_PRE_CRC = 33;" in text
    assert "const SEG_WRAP_PREFIX_LEN = 36;" in text
