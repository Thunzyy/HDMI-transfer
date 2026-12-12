"""Folder selection in Sequential mode: folders are zipped before sending.

Fountain mode streams folders as segmented transfers instead (test_sender_segmented.py).
"""
from __future__ import annotations

import io
import zipfile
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
    browser.get((ROOT / "sender.html").as_uri() + "?debugTitle=1&protocol=sequential")
    browser.execute_script("localStorage.clear()")
    browser.refresh()


def _loaded_zip(browser) -> tuple[str, zipfile.ZipFile]:
    WebDriverWait(browser, 15).until(lambda d: d.find_element(By.ID, "startBtn").is_enabled())
    name = browser.find_element(By.ID, "fileName").text
    data = browser.execute_script("return Array.from(window.__senderPayload().bytes)")
    return name, zipfile.ZipFile(io.BytesIO(bytes(data)))


def test_folder_input_zips_whole_tree(browser, tmp_path):
    folder = tmp_path / "photos"
    (folder / "nested").mkdir(parents=True)
    (folder / "a.txt").write_bytes(b"alpha " * 500)
    (folder / "nested" / "b.bin").write_bytes(bytes(range(256)) * 8)

    _open_sender(browser)
    browser.find_element(By.ID, "folderInput").send_keys(str(folder))
    name, archive = _loaded_zip(browser)

    assert name == "photos.zip"
    assert archive.testzip() is None
    assert sorted(archive.namelist()) == ["photos/a.txt", "photos/nested/b.bin"]
    assert archive.read("photos/a.txt") == b"alpha " * 500
    assert archive.read("photos/nested/b.bin") == bytes(range(256)) * 8


def test_multiple_files_are_zipped(browser, tmp_path):
    first = tmp_path / "one.txt"
    second = tmp_path / "two.txt"
    first.write_bytes(b"1")
    second.write_bytes("é".encode())

    _open_sender(browser)
    browser.find_element(By.ID, "fileInput").send_keys(f"{first}\n{second}")
    name, archive = _loaded_zip(browser)

    assert name == "files.zip"
    assert sorted(archive.namelist()) == ["one.txt", "two.txt"]
    assert archive.read("two.txt") == "é".encode()


def test_single_file_is_sent_unchanged(browser, tmp_path):
    payload = tmp_path / "single.txt"
    payload.write_bytes(b"plain")

    _open_sender(browser)
    browser.find_element(By.ID, "fileInput").send_keys(str(payload))
    WebDriverWait(browser, 15).until(lambda d: d.find_element(By.ID, "startBtn").is_enabled())

    assert browser.find_element(By.ID, "fileName").text == "single.txt"
    data = browser.execute_script("return Array.from(window.__senderPayload().bytes)")
    assert bytes(data) == b"plain"

def test_slow_folder_drop_reports_scan_and_error(browser):
    _open_sender(browser)
    browser.execute_script("""
        const entry = {name: 'VRAC', isDirectory: true, createReader: () => ({
            readEntries(ok, fail) { window.failRead = fail; }
        })};
        const event = new Event('drop');
        event.dataTransfer = {items: [{webkitGetAsEntry: () => entry}]};
        document.getElementById('dropZone').dispatchEvent(event);
    """)
    status = browser.find_element(By.ID, "fileStatus")
    assert "VRAC" in status.text
    try:
        for preference, expected in [("reduce", "none"), ("no-preference", "scan-spin")]:
            browser.execute_cdp_cmd("Emulation.setEmulatedMedia", {
                "features": [{"name": "prefers-reduced-motion", "value": preference}],
            })
            assert browser.execute_script(
                "return getComputedStyle(arguments[0], '::before').animationName", status
            ) == expected
    finally:
        browser.execute_cdp_cmd("Emulation.setEmulatedMedia", {"features": []})
    browser.execute_script("window.failRead(new Error('Access denied'))")
    WebDriverWait(browser, 5).until(lambda _: "Access denied" in status.text)
    assert "VRAC" in status.text
    assert not browser.find_element(By.ID, "startBtn").is_enabled()


def test_folder_drop_counts_files_until_ready(browser):
    browser.get((ROOT / "sender.html").as_uri() + "?protocol=fountain")
    browser.execute_script("""
        const files = ['a', 'b'].map(name => ({
            name, isFile: true, file(ok) {
                const read = () => ok(new File(['data'], name));
                if (name === 'a') read();
                else window.finishRead = read;
            }
        }));
        const entry = {name: 'VRAC', isDirectory: true, createReader: () => ({
            readEntries(ok) { ok(files.splice(0)); }
        })};
        const event = new Event('drop');
        event.dataTransfer = {items: [{webkitGetAsEntry: () => entry}]};
        document.getElementById('dropZone').dispatchEvent(event);
    """)
    status = browser.find_element(By.ID, "fileStatus")
    assert "VRAC" in status.text and "1 file" in status.text
    browser.execute_script("window.finishRead()")
    WebDriverWait(browser, 10).until(lambda d: d.find_element(By.ID, "startBtn").is_enabled())
    assert not status.is_displayed()
    assert browser.find_element(By.ID, "fileName").text == "VRAC"
