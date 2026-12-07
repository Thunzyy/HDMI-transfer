"""Large files in the generated sender: refused with a visible reason, never silently."""
from __future__ import annotations

from pathlib import Path

import pytest
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

pytestmark = pytest.mark.browser
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def browser():
    options = webdriver.ChromeOptions()
    options.add_argument("--headless=new")
    options.add_argument("--window-size=1920,1080")
    with webdriver.Chrome(options=options) as driver:
        yield driver


def _open_sender(browser):
    browser.get((ROOT / "sender.html").as_uri() + "?debugTitle=1")
    browser.execute_script("localStorage.clear()")
    browser.refresh()


def _drop_fake_file(browser, size: int, name: str) -> None:
    # A real 9 GB file is impractical in CI, so drop a File whose size is overridden.
    browser.execute_script(
        """
        const [size, name] = arguments;
        const file = new File([new Uint8Array(16)], name);
        Object.defineProperty(file, "size", { value: size });
        const event = new Event("drop", { bubbles: true, cancelable: true });
        Object.defineProperty(event, "dataTransfer", { value: { items: [], files: [file] } });
        document.getElementById("dropZone").dispatchEvent(event);
        """,
        size,
        name,
    )


def _warning_text(browser) -> str:
    def visible_warning(d):
        el = d.find_element(By.ID, "fileStatus")
        is_error = "error" in el.get_attribute("class").split()
        return el.text if el.is_displayed() and is_error and el.text else False

    return WebDriverWait(browser, 5).until(visible_warning)


def test_file_over_protocol_limit_shows_reason(browser):
    _open_sender(browser)
    _drop_fake_file(browser, 9 * 1024**3, "big.iso")

    warning = _warning_text(browser)
    assert "big.iso" in warning
    assert "9.00 GB" in warning
    assert "4 GB" in warning
    assert not browser.find_element(By.ID, "startBtn").is_enabled()


def test_fountain_chunk_limit_shows_reason(browser):
    _open_sender(browser)
    browser.execute_script(
        """
        const select = document.getElementById("protocolSelect");
        if (select) { select.value = "fountain"; select.dispatchEvent(new Event("change")); }
        """
    )
    # Under the 4 GB protocol limit but far over 65535 fountain chunks.
    _drop_fake_file(browser, 3 * 1024**3, "medium.bin")

    warning = _warning_text(browser)
    assert "Sequential" in warning
    assert not browser.find_element(By.ID, "startBtn").is_enabled()


def test_valid_file_after_refusal_clears_error(browser, tmp_path):
    _open_sender(browser)
    _drop_fake_file(browser, 9 * 1024**3, "big.iso")
    _warning_text(browser)

    small = tmp_path / "small.txt"
    small.write_bytes(b"hello " * 100)
    browser.find_element(By.ID, "fileInput").send_keys(str(small))

    WebDriverWait(browser, 15).until(lambda d: d.find_element(By.ID, "startBtn").is_enabled())
    assert browser.find_element(By.ID, "fileName").text == "small.txt"
    assert not browser.find_element(By.ID, "fileStatus").is_displayed()
