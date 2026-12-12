"""Capture the real UI with an isolated receiver (no hardware access).

Requires the dev extra and Chrome. Run: uv run python tools/capture_docs.py
"""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from hdmi_transfer.adapters.capture.capture_manager import CaptureManager
from hdmi_transfer.adapters.capture.device_registry import DeviceRegistry
from hdmi_transfer.adapters.segment_store import SegmentStore
from hdmi_transfer.core.file_handling.stream_manifest import (
    ManifestEntry,
    encode_manifest,
)
from hdmi_transfer.core.protocols.segmented import (
    DEFAULT_SEGMENT_SIZE,
    TransferHeader,
    compute_transfer_id,
    segment_count,
)
from hdmi_transfer.interfaces.web import create_app
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[1]


def no_capture(*args, **kwargs):
    raise RuntimeError("Documentation capture must never open hardware")


def prepare_sample(root: Path) -> Path:
    sample = root / "Studio footage.bin"
    size = 95 * 1024 * 1024
    with sample.open("wb") as stream:
        stream.truncate(size)
    os.utime(sample, (1700000000, 1700000000))
    manifest = encode_manifest([ManifestEntry(sample.name, "file", size, 1700000000000)])
    segment = DEFAULT_SEGMENT_SIZE
    first = manifest + bytes(segment - len(manifest))
    total = size + len(manifest)
    header = TransferHeader(compute_transfer_id(manifest, first), total, len(manifest),
                            segment, segment_count(total, segment), sample.name)
    SegmentStore(root / "out").open(header).write_segment(0, first)
    return sample


def main():
    destination = ROOT / "docs" / "images"
    destination.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="hdmi-docs-") as temporary, patch.dict(os.environ):
        root = Path(temporary)
        sample = prepare_sample(root)
        os.environ["HDMI_TRANSFER_STATE_DIR"] = str(root / "state")
        app = create_app(output_dir=str(root / "out"), runtime=False)
        app._device_registry = DeviceRegistry(Path(temporary) / "devices.json")
        app._capture_manager = CaptureManager(opener=no_capture)
        server = make_server("127.0.0.1", 0, app, threaded=True)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        options = webdriver.ChromeOptions()
        options.page_load_strategy = "eager"
        options.add_argument("--headless=new")
        options.add_argument("--window-size=1600,1100")
        options.add_argument("--force-device-scale-factor=1")
        options.set_capability("goog:loggingPrefs", {"browser": "ALL"})
        try:
            with webdriver.Chrome(options=options) as browser:
                base = f"http://127.0.0.1:{server.server_port}"
                wait = WebDriverWait(browser, 20)
                browser.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": """
                    if (location.protocol === 'http:') {
                        localStorage.setItem('hdmi_transfer_settings',
                            JSON.stringify({idlePreviewEnabled: false, autoDeviceScan: false}));
                    }
                """})
                for route, name in [("/", "receiver"), ("/sender", "sender"), ("/settings", "settings")]:
                    browser.get(base + route)
                    wait.until(lambda driver: driver.execute_script("return document.readyState") != "loading")
                    if name == "receiver":
                        wait.until(lambda driver: "Detecting" not in driver.find_element(By.ID, "deviceSelect").text)
                        wait.until(lambda driver: "Resume at segment 2" in driver.find_element(By.ID, "partialList").text)
                    if name == "sender":
                        browser.switch_to.frame("sender-frame")
                        wait.until(lambda driver: driver.find_element(By.ID, "senderPcSelect").is_displayed())
                        browser.find_element(By.ID, "fileInput").send_keys(str(sample))
                        wait.until(lambda driver: driver.find_element(By.ID, "startBtn").is_enabled())
                        wait.until(lambda driver: driver.find_element(By.ID, "statMonitor").text.endswith("Hz"))
                        field = browser.find_element(By.ID, "startSegment")
                        field.clear()
                        field.send_keys("2")
                        browser.execute_script("document.activeElement.blur()")
                        assert browser.find_element(By.ID, "startBtn").text == "Resume transmission"
                        browser.switch_to.default_content()
                    assert browser.save_screenshot(str(destination / f"{name}.png"))
                    errors = [entry for entry in browser.get_log("browser") if entry["level"] == "SEVERE"]
                    if errors:
                        raise RuntimeError(f"Browser errors on {route}: {errors}")
                    print(f"Captured {name}.png")
                browser.get((ROOT / "sender.html").as_uri())
                browser.find_element(By.ID, "fileInput").send_keys(str(sample))
                wait.until(lambda driver: driver.find_element(By.ID, "startBtn").is_enabled())
                assert browser.find_element(By.ID, "startSegment").is_displayed()
                assert not browser.find_element(By.ID, "senderPcOptions").is_displayed()
                wait.until(lambda driver: driver.find_element(By.ID, "statMonitor").text.endswith("Hz"))
                assert browser.save_screenshot(str(destination / "offline.png"))
                errors = [entry for entry in browser.get_log("browser") if entry["level"] == "SEVERE"]
                if errors:
                    raise RuntimeError(f"Standalone sender errors: {errors}")
                print("Local file:// sender: sample loaded, offline mode verified")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            app.shutdown_runtime()


if __name__ == "__main__":
    main()
