"""Receiver and history pages: segmented transfer progress, resume hint, partial list."""
from __future__ import annotations

import json
import threading

import pytest
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from werkzeug.serving import make_server

from hdmi_transfer.interfaces.web.app_factory import create_app

pytestmark = pytest.mark.browser

TID = "0123456789abcdef"

# Installed before the page scripts run. The pages are served by the real Flask app;
# only the SSE stream and the few endpoints under test are replaced.
STUB = """
(() => {
  window.__streams = [];
  window.__fetchLog = [];
  window.__confirms = [];
  window.__routes = {};
  window.confirm = (message) => { window.__confirms.push(message); return true; };
  class FakeEventSource {
    constructor(url) { this.url = url; this.readyState = 1; this.l = {}; window.__streams.push(this); }
    addEventListener(type, fn) { (this.l[type] = this.l[type] || []).push(fn); }
    close() { this.readyState = 2; }
  }
  window.EventSource = FakeEventSource;
  window.__emit = (type, data) => {
    for (const s of window.__streams) for (const fn of (s.l[type] || [])) fn({ data: JSON.stringify(data) });
  };
  const realFetch = window.fetch.bind(window);
  window.fetch = (input, init) => {
    const url = typeof input === "string" ? input : input.url;
    const method = ((init && init.method) || "GET").toUpperCase();
    window.__fetchLog.push([method, url]);
    if (url === "/api/receive/start") window.__startBody = JSON.parse(init.body);
    const route = window.__routes[method + " " + url];
    if (route) {
      return Promise.resolve(new Response(JSON.stringify(route.body), {
        status: route.status || 200, headers: { "Content-Type": "application/json" },
      }));
    }
    if (url === "/api/receive/status") {
      return Promise.resolve(new Response(JSON.stringify({ active: true }), {
        status: 200, headers: { "Content-Type": "application/json" },
      }));
    }
    return realFetch(input, init);
  };
})();
"""


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    app = create_app(str(tmp_path_factory.mktemp("out")), runtime=False)
    # No capture manager in this fixture. Serve a decodable image so a
    # broken preview only occurs when a test explicitly interrupts it.
    app.view_functions["api_receive_preview"] = app.view_functions["favicon"]
    srv = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture(scope="module")
def browser():
    options = webdriver.ChromeOptions()
    options.add_argument("--headless=new")
    options.add_argument("--window-size=1600,1000")
    with webdriver.Chrome(options=options) as driver:
        driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": STUB})
        yield driver


def _routes(browser, routes: dict) -> None:
    """Register stub responses; applied on the next page load via sessionStorage-free script."""
    browser.execute_script("Object.assign(window.__routes, arguments[0])", routes)


def _open(browser, url: str, routes: dict) -> None:
    # Routes must exist before the page's first fetch, so inject them with the stub.
    result = browser.execute_cdp_cmd(
        "Page.addScriptToEvaluateOnNewDocument",
        {"source": f"window.__pendingRoutes = {json.dumps(routes)};"
                   "Object.assign(window.__routes, window.__pendingRoutes);"},
    )
    try:
        browser.get(url)
    finally:
        browser.execute_cdp_cmd(
            "Page.removeScriptToEvaluateOnNewDocument", {"identifier": result["identifier"]},
        )


def _text(browser, element_id: str) -> str:
    return browser.find_element(By.ID, element_id).text


def _wait_stream(browser) -> None:
    WebDriverWait(browser, 10).until(lambda d: d.execute_script("return window.__streams.length > 0"))


def _emit(browser, kind: str, data: dict) -> None:
    browser.execute_script("window.__emit(arguments[0], arguments[1])", kind, data)


SUMMARY = {
    "protocol": "segmented", "transfer_id": TID, "name": "movie.mkv",
    "total_size": 200 * 1024 * 1024, "segment_count": 6,
    "segments_done": 2, "next_missing_segment": 2,
}


def test_receiving_status_shows_resume_hint(browser, server):
    _open(browser, server + "/", {"GET /api/receive/transfers": {"body": []}})
    _wait_stream(browser)
    _emit(browser, "status", {"state": "receiving", "message": "Receiving movie.mkv", **SUMMARY})
    assert _text(browser, "resumeHint") == "If the transfer stops: resume at segment 3"
    _emit(browser, "status", {"state": "receiving", "repair_code": "Rabc123:3,5-6", **SUMMARY})
    assert _text(browser, "repairHint") == "Repair code Rabc123:3,5-6"


def test_progress_updates_line_hint_and_grid(browser, server):
    _open(browser, server + "/", {"GET /api/receive/transfers": {"body": []}})
    _wait_stream(browser)
    _emit(browser, "status", {"state": "receiving", "message": "Receiving", **SUMMARY})
    assert _text(browser, "metricSha") == "2 / 6 verified"
    _emit(browser, "progress", {
        **SUMMARY, "segments_done": 3, "next_missing_segment": 3,
        "duration_s": 12, "speed_kbps": 65536,
        "decoded_indices": [0, 1, 2], "total_chunks": 6, "current_segment": 3,
        "current_segment_percent": 41.5, "percent": 50.0, "skipped_frames": 0,
    })
    assert _text(browser, "segmentProgress") == "Segment 4 / 6 · 3 done"
    assert _text(browser, "resumeHint") == "If the transfer stops: resume at segment 4"
    decoded = browser.execute_script("return document.querySelectorAll('#fountainGrid .fblock.decoded').length")
    assert decoded == 3
    assert _text(browser, "metricSha") == "3 / 6 verified"
    assert _text(browser, "metricSpeed") == _text(browser, "speedBadge") == "64.00 MB/s"
    WebDriverWait(browser, 3).until(lambda b: _text(b, "metricDuration") == "13 s")
    _emit(browser, "stopped", {})
    assert _text(browser, "metricSha") == "Incomplete"


def test_all_segments_done_hides_resume_hint(browser, server):
    _open(browser, server + "/", {"GET /api/receive/transfers": {"body": []}})
    _wait_stream(browser)
    _emit(browser, "progress", {
        **SUMMARY, "segments_done": 6, "next_missing_segment": None,
        "decoded_indices": list(range(6)), "total_chunks": 6, "current_segment": 5,
        "current_segment_percent": 100.0, "percent": 100.0, "skipped_frames": 0,
    })
    assert _text(browser, "resumeHint") == ""
    assert _text(browser, "segmentProgress") == "Segment 6 / 6 · 6 done"
    assert _text(browser, "metricSha") == "Verifying…"


def test_already_received_message(browser, server):
    _open(browser, server + "/", {"GET /api/receive/transfers": {"body": []}})
    _wait_stream(browser)
    _emit(browser, "status", {
        "state": "already_received", "transfer_id": TID, "name": "movie.mkv",
        "message": "Already received: movie.mkv",
    })
    assert _text(browser, "statusMsg") == "Already received: movie.mkv"


def test_complete_folder_has_no_download_link(browser, server):
    _open(browser, server + "/", {"GET /api/receive/transfers": {"body": []}})
    _wait_stream(browser)
    _emit(browser, "status", {"state": "receiving", "message": "Receiving", **SUMMARY})
    _emit(browser, "complete", {
        "segmented": True, "protocol": "segmented", "filename": "photos", "size": 1234,
        "sha256": "ab" * 32, "sha256_ok": True, "save_path": "C:/out/photos",
        "is_folder": True, "file_count": 3, "transfer_id": TID,
        "duration_s": 1.5, "speed_mbps": 2.0,
    })
    assert _text(browser, "tbLabel").startswith("Complete")
    assert _text(browser, "resumeHint") == ""
    assert _text(browser, "metricSha") == "OK"
    assert not browser.find_element(By.ID, "downloadBtn").is_displayed()
    assert browser.find_element(By.ID, "revealBtn").is_displayed()


@pytest.mark.parametrize("protocol", ["fountain", "sequential"])
def test_live_metrics_and_final_checksum(browser, server, protocol):
    _open(browser, server + "/", {"GET /api/receive/transfers": {"body": []}})
    _wait_stream(browser)
    _emit(browser, "progress", {
        "protocol": protocol, "chunks_decoded": 3, "total_chunks": 4,
        "duration_s": 65, "speed_kbps": 768, "frames_captured": 15,
    })
    assert _text(browser, "metricDuration") == "1 min 05 s"
    assert _text(browser, "metricSpeed") == "768.0 KB/s"
    assert _text(browser, "metricSha") == "Pending"
    _emit(browser, "complete", {
        "protocol": protocol, "filename": "file.bin", "size": 1234, "trial": True,
        "sha256_available": True, "sha256_ok": False, "duration_s": 70, "speed_mbps": 1,
    })
    assert _text(browser, "metricSha") == "MISMATCH"
    assert _text(browser, "metricDuration") == "1 min 10 s"
    assert not browser.find_element(By.ID, "downloadArea").is_displayed()


def test_reveal_saved_file_beside_download(browser, server):
    url = "/api/receive/file/report%20%231.pdf/reveal"
    _open(browser, server + "/", {
        "GET /api/receive/transfers": {"body": []},
        "POST " + url: {"status": 409, "body": {"error": "Folder unavailable"}},
    })
    _wait_stream(browser)
    _emit(browser, "complete", {
        "segmented": True, "filename": "report #1.pdf", "size": 1234,
        "download_url": "/api/receive/download/report%20%231.pdf",
        "sha256_ok": True, "duration_s": 2, "speed_mbps": 1,
    })
    button = browser.find_element(By.ID, "revealBtn")
    assert button.is_displayed() and button.find_elements(By.TAG_NAME, "svg")
    assert browser.find_element(By.ID, "downloadBtn").is_displayed()
    button.click()
    WebDriverWait(browser, 3).until(lambda b: _text(b, "revealError") == "Folder unavailable")
    assert button.is_enabled()
    _routes(browser, {"POST " + url: {"body": {"status": "revealed"}}})
    button.click()
    assert browser.execute_script("return window.__fetchLog").count(["POST", url]) == 2
    assert not browser.find_element(By.ID, "revealError").is_displayed()


def test_partial_list_row_and_delete(browser, server):
    row = {
        "transfer_id": TID, "name": "movie.mkv", "total_size": 200 * 1024 * 1024,
        "segment_count": 6, "segments_done": 2, "next_missing_segment": 2,
        "updated_at": 1_700_000_000.0,
    }
    _open(browser, server + "/", {
        "GET /api/receive/transfers": {"body": [row]},
        f"DELETE /api/receive/transfers/{TID}": {"body": {"ok": True}},
    })
    WebDriverWait(browser, 10).until(
        lambda d: d.find_elements(By.CSS_SELECTOR, "#partialList .partial-row"))
    assert _text(browser, "partialTransfers").startswith("Partial transfers")
    row_text = browser.find_element(By.CSS_SELECTOR, "#partialList .partial-row").text
    for expected in ("movie.mkv", "200.00 MB", "2/6 segments", "Resume at segment 3", "Delete"):
        assert expected in row_text
    # After the delete the next list call returns nothing.
    _routes(browser, {"GET /api/receive/transfers": {"body": []}})
    browser.find_element(By.CSS_SELECTOR, "#partialList .partial-row button").click()
    WebDriverWait(browser, 10).until(
        lambda d: d.execute_script(
            "return window.__fetchLog.some(e => e[0] === 'DELETE' && e[1].endsWith(arguments[0]))", TID))
    assert browser.execute_script("return window.__confirms")[0].count("movie.mkv") == 1
    WebDriverWait(browser, 10).until(
        lambda d: not d.find_element(By.ID, "partialTransfers").is_displayed())


def test_partial_delete_conflict_shows_error(browser, server):
    row = {
        "transfer_id": TID, "name": "movie.mkv", "total_size": 10, "segment_count": 2,
        "segments_done": 1, "next_missing_segment": 1, "updated_at": 1_700_000_000.0,
    }
    _open(browser, server + "/", {
        "GET /api/receive/transfers": {"body": [row]},
        f"DELETE /api/receive/transfers/{TID}": {"status": 409, "body": {"error": "transfer is active"}},
    })
    WebDriverWait(browser, 10).until(
        lambda d: d.find_elements(By.CSS_SELECTOR, "#partialList .partial-row"))
    browser.find_element(By.CSS_SELECTOR, "#partialList .partial-row button").click()
    WebDriverWait(browser, 10).until(lambda d: _text(d, "partialError") == "transfer is active")
    assert browser.find_elements(By.CSS_SELECTOR, "#partialList .partial-row")


def test_history_receive_again_only_for_segmented_entries(browser, server):
    base = {"type": "received", "size": 10, "duration": 1, "speed": 1, "success": True,
            "protocol": "segmented", "timestamp": 1_700_000_000_000, "systemPath": ""}
    entries = [
        {**base, "id": 7, "filename": "movie.mkv", "transfer_id": TID},
        {**base, "id": 8, "filename": "plain.bin", "transfer_id": None, "protocol": "fountain"},
    ]
    _open(browser, server + "/history", {
        "GET /api/history": {"body": entries},
        "GET /api/receive/files": {"body": []},
        "POST /api/history/7/receive-again": {"body": {"ok": True}},
    })
    WebDriverWait(browser, 10).until(
        lambda d: len(d.find_elements(By.CSS_SELECTOR, "#historyBody tr")) == 2)
    buttons = browser.find_elements(By.CSS_SELECTOR, "#historyBody button[data-action=receive-again]")
    assert len(buttons) == 1
    assert buttons[0].text == "Receive again"
    assert "movie.mkv" in buttons[0].find_element(By.XPATH, "ancestor::tr").text
    buttons[0].click()
    WebDriverWait(browser, 10).until(
        lambda d: d.execute_script(
            "return window.__fetchLog.some(e => e[0] === 'POST' && e[1] === '/api/history/7/receive-again')"))


def test_history_received_folder_is_on_disk_and_deletes_as_a_folder(browser, server):
    entry = {"type": "received", "id": 9, "filename": "photos", "size": 15, "duration": 1,
             "speed": 1, "success": True, "protocol": "segmented", "transfer_id": TID,
             "timestamp": 1_700_000_000_000, "systemPath": "C:/out/photos"}
    folder = {"filename": "photos", "system_path": "C:/out/photos", "is_dir": True,
              "size": 15, "modified_ms": 1_700_000_000_000}
    _open(browser, server + "/history", {
        "GET /api/history": {"body": [entry]},
        "GET /api/receive/files": {"body": [folder]},
        "DELETE /api/receive/file/photos": {"body": {"status": "deleted", "exists": False}},
        "DELETE /api/history/9": {"body": {"ok": True}},
    })
    WebDriverWait(browser, 10).until(
        lambda d: len(d.find_elements(By.CSS_SELECTOR, "#historyBody tr")) == 1)
    row = browser.find_element(By.CSS_SELECTOR, "#historyBody tr")
    assert "Missing" not in row.text
    assert not row.find_elements(By.CSS_SELECTOR, ".ui-badge")  # a normal row carries no status badge
    assert "Segmented" in row.text
    assert not row.find_elements(By.CSS_SELECTOR, "a[download]")  # a folder is not one download
    assert row.find_elements(By.CSS_SELECTOR, "button[data-action=open]")
    delete = row.find_element(By.CSS_SELECTOR, "button[data-action=delete]")
    assert delete.get_attribute("data-tooltip") == "Delete folder"

    delete.click()
    WebDriverWait(browser, 10).until(lambda d: d.find_element(By.ID, "confirmModalMessage").text)
    assert 'the folder "photos" and everything in it' in _text(browser, "confirmModalMessage")
    assert _text(browser, "confirmModalConfirm") == "Delete folder"
    browser.find_element(By.ID, "confirmModalConfirm").click()
    WebDriverWait(browser, 10).until(
        lambda d: d.execute_script(
            "return window.__fetchLog.some(e => e[0] === 'DELETE' && e[1] === '/api/receive/file/photos')"))


def test_auto_display_follows_the_calibrated_grid_without_a_sweep(browser, server):
    _open(browser, server + "/", {
        "GET /api/receive/status": {"body": {"active": False}},
        "GET /api/receive/transfers": {"body": []},
        "POST /api/receive/start": {"body": {"status": "started"}},
    })
    browser.execute_script("""
        document.getElementById('deviceSelect').add(new Option('HDMI', '0', true, true));
        document.getElementById('startBtn').disabled = false;
    """)
    browser.find_element(By.ID, "startBtn").click()
    _wait_stream(browser)
    assert browser.execute_script("return window.__startBody.auto_display") is True
    assert browser.execute_script("return window.__startBody.offline_tune") is False
    _emit(browser, "status", {"state": "preflight_ok", "transfer_profile": "balanced", "transfer_bpc": 2})
    assert browser.find_element(By.ID, "bpcSelect").get_property("value") == "2"
    assert browser.find_element(By.ID, "profileSelect").get_property("value") == "balanced"


def test_receiver_measures_and_shows_offline_sender_code(browser, server):
    _open(browser, server + "/", {
        "GET /api/receive/status": {"body": {"active": False}},
        "GET /api/receive/transfers": {"body": []},
        "POST /api/receive/start": {"body": {"status": "started", "offline_tune": True}},
    })
    browser.execute_script("document.getElementById('deviceSelect').add(new Option('HDMI', '0', true, true))")
    browser.find_element(By.ID, "offlineTuneBtn").click()
    _wait_stream(browser)
    assert browser.execute_script("return window.__startBody.offline_tune") is True
    assert "on the sender" in _text(browser, "offlineTuneResult")
    _emit(browser, "status", {"state": "tuning", "message": "Measuring 2/2"})
    assert _text(browser, "offlineTuneResult") == "Measuring 2/2"
    best = dict(bpc=2, fps=30, redundancy_pct=20, kbps=400)
    _emit(browser, "stopped", {"state": "tuned", "best": best, "tuning_json": [best]})
    assert "2-30-20" in _text(browser, "offlineTuneResult")
    assert browser.find_element(By.ID, "bpcSelect").get_attribute("value") == "2"
    assert browser.find_element(By.ID, "offlineTuneBtn").is_enabled()


def test_transport_loss_keeps_session_and_retries_preview(browser, server):
    _open(browser, server + "/", {})
    _wait_stream(browser)
    old = browser.execute_script("""
        const s = window.__streams.at(-1);
        s.readyState = 0;
        for (const fn of s.l.error) fn(new Event('error'));
        const img = document.getElementById('previewStream');
        img.dispatchEvent(new Event('error'));
        return img.src;
    """)
    assert browser.execute_script("return window.__streams.at(-1).readyState") == 0
    WebDriverWait(browser, 6).until(lambda d: d.execute_script(
        "return document.getElementById('previewStream').src !== arguments[0]", old))
    assert browser.execute_script("return window.__streams.length") == 1
    _emit(browser, "error", {"message": "Device unavailable"})
    assert browser.execute_script("return window.__streams.at(-1).readyState") == 2
    assert "Device unavailable" in browser.find_element(By.ID, "statusMsg").text


def test_restarted_server_recovers_idle_preview_without_replaying_start(browser, server):
    _open(browser, server + "/", {})
    _wait_stream(browser)
    browser.execute_script("""
        window.__routes["GET /api/receive/status"] = {body:{active:false}};
        const s = window.__streams.at(-1);
        s.readyState = 2;
        for (const fn of s.l.error) fn(new Event('error'));
    """)
    WebDriverWait(browser, 7).until(lambda d: "interrupted" in _text(d, "statusMsg"))
    assert not browser.execute_script("return window.__fetchLog.some(x => x[1] === '/api/receive/start')")


def test_idle_preview_reconnects_without_starting_a_worker(browser, server):
    _open(browser, server + "/", {"GET /api/receive/status": {"body": {"active": False}}})
    old = browser.execute_script("""
        const img = document.getElementById('previewStream');
        img.dispatchEvent(new Event('error'));
        return img.src;
    """)
    WebDriverWait(browser, 6).until(lambda d: d.execute_script("""
        const img = document.getElementById('previewStream');
        return img.src !== arguments[0] && img.naturalWidth > 0;
    """, old))
    assert browser.execute_script("return window.__streams.length") == 0
