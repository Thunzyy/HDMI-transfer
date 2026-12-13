from __future__ import annotations

from pathlib import Path
from html.parser import HTMLParser

from hdmi_transfer.domain.transfer_defaults import SUPPORTED_BITS_PER_CHANNEL


class SelectedOptions(HTMLParser):
    """Read actual form defaults independently of presentation wording."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.current_select = None
        self.selected = {}
        self.options = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "select":
            self.current_select = attrs.get("id")
        elif tag == "option":
            self.options.setdefault(self.current_select, []).append(attrs.get("value"))
            if "selected" in attrs:
                self.selected[self.current_select] = attrs.get("value")

    def handle_endtag(self, tag):
        if tag == "select":
            self.current_select = None


def test_encoding_menus_offer_all_supported_values() -> None:
    src = Path(__file__).resolve().parents[1] / "src"
    expected = [str(value) for value in SUPPORTED_BITS_PER_CHANNEL]
    menus = {
        "interfaces/browser_sender/template.html": ["bpcSelect"],
        "web/static/receiver.html": ["bpcSelect"],
        "web/static/settings.html": ["defaultBpc", "pfBpc"],
        "web/static/sender-pc.html": ["pcBpc"],
    }
    for path, names in menus.items():
        form = SelectedOptions((src / path).read_text(encoding="utf-8"))
        for name in names:
            assert form.options[name] == expected, (path, name)
            assert form.selected[name] == "5", (path, name)
        for name in ("defaultProfile", "pfProfile", "pcProfile", "profileSelect"):
            if name in form.options:
                assert form.selected[name] == "hd1", (path, name)
        text = (src / path).read_text(encoding="utf-8")
        assert "very clean HDMI only" not in text
        assert "2 bpc is the best default" not in text
        assert text.count("(recommended)") >= 2 * len(names)


def test_receiver_html_defaults_to_fountain_bpc5_hd1() -> None:
    receiver_html = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "web"
        / "static"
        / "receiver.html"
    )
    text = receiver_html.read_text(encoding="utf-8")

    defaults = SelectedOptions(text).selected
    assert defaults["profileSelect"] == "hd1"
    assert defaults["modeSelect"] == "fountain"
    assert defaults["bpcSelect"] == "5"
    assert defaults["previewQualitySelect"] == "45"
    assert '<span class="help-tip" tabindex="0">?' in text


def test_settings_html_exposes_default_bpc_and_fountain_defaults() -> None:
    settings_html = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "web"
        / "static"
        / "settings.html"
    )
    text = settings_html.read_text(encoding="utf-8")

    defaults = SelectedOptions(text).selected
    assert defaults["defaultProfile"] == "hd1"
    assert defaults["defaultMode"] == "fountain"
    assert defaults["defaultBpc"] == "5"
    assert "const defaultBpc = document.getElementById(\"defaultBpc\");" in text
    assert "defaultBpc: Number(defaultBpc.value)," in text
    assert '<span class="help-tip" tabindex="0">?' in text


def test_receiver_exposes_profile_and_auto_controls() -> None:
    from hdmi_transfer.interfaces.web.app_factory import create_app

    client = create_app(runtime=False).test_client()
    receiver = client.get("/").get_data(as_text=True)
    assert 'id="senderProfileSelect"' in receiver
    assert 'id="autoReceiveSwitch"' in receiver
    assert 'role="switch"' in receiver
    assert "/api/sender-profiles" in receiver
    settings = client.get("/settings").get_data(as_text=True)
    assert 'id="senderProfiles"' in settings
    assert "/api/sender-profiles" in settings


def test_receiver_and_history_pages_carry_segmented_copy() -> None:
    static = Path(__file__).resolve().parents[1] / "src" / "web" / "static"
    receiver = (static / "receiver.html").read_text(encoding="utf-8")
    for copy in (
        "If the transfer stops: resume at segment ",
        "Already received: ",
        "Partial transfers",
        "Resume at segment ",
        " segments",
        "Delete",
        "/api/receive/transfers",
    ):
        assert copy in receiver
    history = (static / "history.js").read_text(encoding="utf-8")
    assert "Receive again" in history
    assert "/receive-again" in history


REMOVED_STRINGS = [
    "device(s) found",
    "With a saved calibration, files are received at once.",
    "Forget saved password",
    "smtpForgetPassword",
    "Through your SMTP server. Saved on the receiver.",
    "On. Keep the Receive page open, a background tab is fine.",
    "Low - recommended",
    "Receiver only",
    "One entry per sending machine",
    "Add each PC that sends to this receiver.",
    "Sender PCs and receiver defaults, shared by Send and Receive",
    "Defaults apply after saving",
]


def test_receiver_and_settings_carry_no_filler_text() -> None:
    static = Path(__file__).resolve().parents[1] / "src" / "web" / "static"
    text = (static / "receiver.html").read_text(encoding="utf-8") + (static / "settings.html").read_text(encoding="utf-8")
    assert [s for s in REMOVED_STRINGS if s in text] == []
    assert '<option value="45" selected>Low</option>' in text
