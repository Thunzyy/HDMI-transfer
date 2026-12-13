"""Segmented (v3) sending in the generated sender: large files, folders, resume start point."""
from __future__ import annotations

import base64
import os
from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np
import pytest
from hdmi_transfer.core.capture.sampler import sample_frame
from hdmi_transfer.core.config import PROFILES
from hdmi_transfer.core.file_handling.stream_manifest import (
    ManifestEntry,
    encode_manifest,
)
from hdmi_transfer.core.protocols import get_protocol
from hdmi_transfer.core.protocols.segmented import compute_transfer_id
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait

pytestmark = pytest.mark.browser
ROOT = Path(__file__).resolve().parents[2]
SEGMENT_SIZE = 32 * 1024 * 1024
GIB = 1024 ** 3
LINKED = "&receiverApi=1&apiBaseUrl=http://127.0.0.1:59999"

# A real File whose size and slice() are overridden: nothing of the fake size is
# ever allocated, and every read is logged so a test can check which ranges were read.
FAKE_DROP = """
const [size, name] = arguments;
window.__reads = [];
const file = new File([new Uint8Array(16)], name, {lastModified: 1700000000000});
Object.defineProperty(file, 'size', {value: size});
file.slice = (start = 0, end = size) => {
  window.__reads.push([start, end]);
  return new Blob([new Uint8Array(Math.max(0, end - start))]);
};
const event = new Event('drop', {bubbles: true, cancelable: true});
Object.defineProperty(event, 'dataTransfer', {value: {items: [], files: [file]}});
document.getElementById('dropZone').dispatchEvent(event);
"""

# Receiver API stub: /api/receive/status returns window.receiverState, the transfer
# lookup returns window.transferReply. requestFullscreen resolves without a transition.
LINKED_STUB = """
document.documentElement.requestFullscreen = () => Promise.resolve();
window.transferQueries = [];
window.receiverState = {active: true, preflight_required: true, preflight_state: 'waiting'};
window.transferReply = {status: 404, body: {error: 'unknown transfer'}};
window.fetch = async (url) => {
  const path = new URL(url).pathname;
  if (path.startsWith('/api/receive/transfers/')) {
    window.transferQueries.push(path);
    const reply = window.transferReply;
    return {ok: reply.status === 200, status: reply.status, json: async () => reply.body};
  }
  return {ok: true, status: 200, json: async () => window.receiverState};
};
"""


@pytest.fixture(scope="module")
def browser():
    options = webdriver.ChromeOptions()
    options.add_argument("--headless=new")
    options.add_argument("--window-size=1920,1080")
    options.set_capability("goog:loggingPrefs", {"browser": "ALL"})
    with webdriver.Chrome(options=options) as driver:
        yield driver


def open_sender(browser, query: str = "") -> WebDriverWait:
    browser.get((ROOT / "sender.html").as_uri() + "?debugTitle=1" + query)
    browser.execute_script("localStorage.clear()")
    browser.refresh()
    browser.execute_script("document.documentElement.requestFullscreen = () => Promise.resolve();")
    browser.get_log("browser")  # drop entries from earlier tests in this module
    return WebDriverWait(browser, 20)


def text(browser, element_id: str) -> str:
    return browser.execute_script(f"return document.getElementById('{element_id}').textContent")


def label(browser) -> str:
    return text(browser, "statusLabel")


def debug(browser) -> dict:
    return browser.execute_script("return window.__senderDebug()")


def drop_fake_file(browser, wait: WebDriverWait, size: int, name: str = "big.bin") -> dict:
    browser.execute_script(FAKE_DROP, size, name)
    wait.until(lambda d: d.find_element(By.ID, "startBtn").is_enabled())
    return debug(browser)


def stop(browser) -> None:
    browser.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)


def test_large_fake_file_loads_without_reading_everything(browser):
    wait = open_sender(browser)
    info = drop_fake_file(browser, wait, 9 * GIB)

    assert text(browser, "fileName") == "big.bin"
    assert text(browser, "fileSize") == "9.00 GB"
    assert text(browser, "fileChunks") == "289 segments"
    assert browser.find_element(By.ID, "startBtn").is_enabled()
    assert info["transfer"]["segmentCount"] == 289
    assert info["transfer"]["segmentSize"] == SEGMENT_SIZE
    assert len(info["transfer"]["hex"]) == 16
    assert info["stream"]["totalSize"] > 9 * GIB
    # Only segment 0 (the manifest plus the start of the file) was read.
    reads = browser.execute_script("return window.__reads")
    assert reads and max(end for _, end in reads) <= SEGMENT_SIZE


def test_segment_size_param_caps_segments_for_slow_links(browser):
    wait = open_sender(browser, "&segmentSize=1048576")
    info = drop_fake_file(browser, wait, 9 * GIB)

    assert info["transfer"]["segmentSize"] == 1048576
    assert info["transfer"]["segmentCount"] == -(-info["stream"]["totalSize"] // 1048576)
    reads = browser.execute_script("return window.__reads")
    assert reads and max(end for _, end in reads) <= 1048576


@pytest.mark.parametrize("value", ["1000", "abc", str(64 * 1024 * 1024)])
def test_segment_size_param_ignores_out_of_range_values(browser, value):
    wait = open_sender(browser, f"&segmentSize={value}")
    info = drop_fake_file(browser, wait, 9 * GIB)
    assert info["transfer"]["segmentSize"] == SEGMENT_SIZE


def test_folder_in_fountain_mode_is_not_zipped(browser, tmp_path):
    folder = tmp_path / "photos"
    (folder / "nested").mkdir(parents=True)
    (folder / "a.txt").write_bytes(b"alpha " * 500)
    (folder / "nested" / "b.bin").write_bytes(bytes(range(256)) * 8)

    wait = open_sender(browser)
    browser.find_element(By.ID, "folderInput").send_keys(str(folder))
    wait.until(lambda d: d.find_element(By.ID, "startBtn").is_enabled())

    assert text(browser, "fileName") == "photos"
    assert text(browser, "fileCount") == "2 files"
    assert text(browser, "fileChunks") == "1 segment"
    assert ".zip" not in text(browser, "fileName")
    assert debug(browser)["stream"] == {
        "totalSize": debug(browser)["stream"]["totalSize"], "rootName": "photos", "fileCount": 2,
    }


@pytest.mark.parametrize("depth", [1, 2, 4, 8])
def test_offline_targeted_interleaved_repair(browser, depth):
    wait = open_sender(browser, "&profile=hd2&bpc=4&segmentSize=2097152")
    browser.execute_script("""
        for (const [id, value] of [["codecSelect", "zones"], ["interleave", arguments[0]]]) {
          const el = document.getElementById(id);
          el.value = value;
          el.dispatchEvent(new Event("change"));
        }
    """, depth)
    info = drop_fake_file(browser, wait, 24 << 20)
    prefix = info["transfer"]["hex"][:6]
    field = browser.find_element(By.ID, "startSegment")
    field.clear()
    field.send_keys(f"R{prefix}:2,5-12")
    assert text(browser, "startBtn") == "Repair transfer"
    browser.execute_script("""
        window.rows = [];
        window.jobs = [];
        const send = Worker.prototype.postMessage;
        Worker.prototype.postMessage = function(job, ...args) {
          window.jobs.push([job.index,job.seed,job.target,job.digest?.byteLength || 0]);
          return send.call(this, job, ...args);
        };
        const proto = CanvasRenderingContext2D.prototype, put = proto.putImageData;
        proto.putImageData = function(...args) {
          const {seg} = window.__senderDebug();
          if (seg?.sent && this.canvas.id === "canvas") window.rows.push([seg.index, seg.pass, seg.sent]);
          return put.apply(this, args);
        };
        window.fetch = () => { throw Error("offline"); };
    """)
    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: label(d) == "Receiver ready? Press Enter")
    browser.find_element(By.TAG_NAME, "body").send_keys(Keys.ENTER)
    try:
        wait.until(lambda d: d.execute_script("return window.rows.some(row => row[1] === 2)"))
        actual = debug(browser)
        rows = browser.execute_script("return window.rows")
        wanted = [1, *range(4, 12)]
        assert actual["segQueue"] == wanted and actual["interleave"] == depth
        assert [i for i, _, _ in rows[:depth]] == wanted[:depth]
        assert {i for i, _, _ in rows} == set(wanted)
        jobs = browser.execute_script("return window.jobs")
        for i in wanted:
            assert [n for j, p, n in rows if i == j and p == 1] == [1, 2, 3]
            first, repair, *later = [job for job in jobs if job[0] == i]
            assert first[1] == 1 and first[3] == 0
            assert repair == [i, first[2] + 1, 3, 32]
            if later:
                assert later[0][1:] == [first[2] + 4, first[2], 0]
    finally:
        stop(browser)


def test_offline_group_code_replans_and_resumes_with_worker(browser):
    wait = open_sender(browser)
    browser.execute_script("""
        document.getElementById("tuningCode").value = "5-30-35-1-zai2g16";
        document.getElementById("tuningCodeForm").requestSubmit();
    """)
    assert browser.find_element(By.ID, "rsRows").get_property("value") == "16"
    info = drop_fake_file(browser, wait, 180 << 20)
    segment = info["transfer"]["segmentSize"]
    assert 59 << 20 < segment < 60 << 20
    assert info["transfer"]["segmentCount"] == 4
    prefix = info["transfer"]["hex"][:6]
    field = browser.find_element(By.ID, "startSegment")
    field.clear()
    field.send_keys(f"R{prefix}:2,4")
    assert text(browser, "startBtn") == "Repair transfer"
    # The entire short sweep can finish between two WebDriver polls.
    browser.execute_script("""
        window.batches = [];
        const send = Worker.prototype.postMessage;
        Worker.prototype.postMessage = function(job, ...args) {
          window.batches.push([job.index, job.seed, job.target]);
          return send.call(this, job, ...args);
        };
    """)
    _start_offline(browser, wait)
    try:
        _wait_for_pass(browser, wait, 1)
        actual = debug(browser)
        assert actual["segQueue"] == [1, 3] and actual["interleave"] == 2
        jobs = browser.execute_script("return window.batches")
        assert [j for j in jobs if j[0] == 1][:2] == [[1, 1, 22], [1, 23, 3]]
    finally:
        stop(browser)
    browser.execute_script("""
        const el = document.getElementById("rsRows");
        el.value = "32";
        el.dispatchEvent(new Event("change"));
    """)
    wait.until(lambda d: d.find_element(By.ID, "startBtn").is_enabled())
    changed = debug(browser)["transfer"]
    assert changed["hex"] != info["transfer"]["hex"] and changed["segmentCount"] == 2
    assert field.get_property("value") == "1"
    browser.refresh()
    assert browser.find_element(By.ID, "rsRows").get_property("value") == "32"
    assert drop_fake_file(browser, wait, 180 << 20)["transfer"] == changed


@pytest.mark.parametrize("query", [LINKED, "&segmentSize=1048576"])
def test_group_size_respects_linked_and_limited_transfers(browser, query):
    wait = open_sender(browser, "&profile=hd1&bpc=5" + query)
    browser.execute_script("""
        for (const [id, value] of [["codecSelect", "zones"], ["rsRows", "64"]]) {
          const el = document.getElementById(id);
          el.value = value;
          el.dispatchEvent(new Event("change"));
        }
    """)
    assert browser.execute_script("return document.getElementById('rsRows').parentElement.hidden")
    info = drop_fake_file(browser, wait, 9 * GIB)
    assert info["transfer"]["segmentSize"] == (SEGMENT_SIZE if query == LINKED else 1048576)


def test_rs_manifest_rows_are_staggered_and_recycled_on_odd_queue(browser):
    wait = open_sender(browser, "&profile=hd1&bpc=5&segmentSize=2097152")
    browser.execute_script("""
        for (const [id, value] of [["codecSelect", "zones"], ["interleave", "2"]]) {
          const el = document.getElementById(id);
          el.value = value;
          el.dispatchEvent(new Event("change"));
        }
        window.batches = [];
        const send = Worker.prototype.postMessage;
        Worker.prototype.postMessage = function(job, ...args) {
          window.batches.push([job.index, job.seed, job.target]);
          return send.call(this, job, ...args);
        };
    """)
    info = drop_fake_file(browser, wait, 24 << 20)
    n = info["transfer"]["segmentCount"]
    assert n == 13
    _start_offline(browser, wait)
    try:
        _wait_for_pass(browser, wait, 2)
        jobs = browser.execute_script("return window.batches")
        assert [job[0] for job in jobs[:2*n]] == list(range(n)) * 2
        budget = jobs[1][2]
        assert jobs[0] == [0, 1, budget + 3]
        assert jobs[n] == [0, budget + 4, 3]
        assert jobs[n + 1] == [1, budget + 1, 3]
        pacing = debug(browser)["pacing"]
        assert pacing["delayedManifest"] == 2 and pacing["reused"] > 0
        assert pacing["wasm555"] > 0
    finally:
        stop(browser)


def test_start_segment_field_offline(browser):
    wait = open_sender(browser)
    drop_fake_file(browser, wait, 9 * GIB)
    assert browser.find_element(By.ID, "startAtRow").is_displayed()
    assert text(browser, "segmentTotal") == "of 289"
    browser.execute_script("""
      const input = document.getElementById('startSegment');
      input.value = '37'; input.dispatchEvent(new Event('change'));
    """)
    assert text(browser, "startBtn") == "Resume transmission"
    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: label(d) == "Receiver ready? Press Enter")
    browser.find_element(By.TAG_NAME, "body").send_keys(Keys.ENTER)
    wait.until(lambda d: label(d) == "Transmitting")

    queue = debug(browser)["segQueue"]
    # The receiver already has the prefix, including the manifest.
    assert queue == list(range(36, 289))
    stop(browser)


@pytest.mark.parametrize("query,first_payload", [("", 14), ("&profile=hd2&bpc=4", 13)])
def test_manual_resume_without_receiver_feedback(browser, query, first_payload):
    from tests.browser.test_sender_calibration import simulate_native_fullscreen

    wait = open_sender(browser, "&segmentSize=65536" + query)
    simulate_native_fullscreen(browser)
    browser.execute_script("""
        window.requests = [];
        window.fetch = async url => { window.requests.push(url); throw Error("offline"); };
    """)
    info = drop_fake_file(browser, wait, 2 * 65536)
    assert info["transfer"]["segmentCount"] == 3
    assert not browser.find_elements(By.ID, "linkReceiver")
    field = browser.find_element(By.ID, "startSegment")
    field.clear()
    field.send_keys("4")
    browser.find_element(By.ID, "startBtn").click()
    assert not browser.execute_script("return arguments[0].validity.valid", field)
    field.clear()
    field.send_keys("3")
    browser.execute_script("""
        function observe() {
            const {frame, seg} = window.__senderDebug();
            if (seg && seg.sent > 0) {
                window.firstData = [frame, seg.index, performance.now() - window.fullscreenStartedAt];
                return;
            }
            requestAnimationFrame(observe);
        }
        requestAnimationFrame(observe);
    """)
    _start_offline(browser, wait)
    frame, index, elapsed = wait.until(lambda d: d.execute_script("return window.firstData"))
    assert frame == first_payload  # 12 lead frames, then inline data or a standalone header
    assert index == 2 and elapsed >= 8000
    assert _wait_for_pass(browser, wait, 1)["index"] == 2
    assert debug(browser)["segQueue"] == [2]
    assert browser.execute_script("return window.requests") == []
    stop(browser)


@pytest.mark.parametrize("reply, expected", [
    ({"status": 200, "body": {"missing_segments": [[2, 3]]}}, [2, 3]),
    ({"status": 200, "body": {"missing_segments": [[0, 0], [4, 5]]}}, [0, 4, 5]),
    ({"status": 404, "body": {"error": "unknown transfer"}}, [0, 1, 2, 3, 4, 5]),
])
def test_linked_mode_skips_done_segments(browser, reply, expected):
    wait = open_sender(browser, LINKED)
    browser.execute_script(LINKED_STUB)
    browser.execute_script("window.transferReply = arguments[0]", reply)
    info = drop_fake_file(browser, wait, 5 * SEGMENT_SIZE)
    assert info["transfer"]["segmentCount"] == 6
    assert not browser.find_element(By.ID, "startAtRow").is_displayed()

    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: "[PREFLIGHT]" in d.title)
    browser.execute_script(
        "window.receiverState = {active:true, preflight_required:true, preflight_state:'ok', transfer_bpc:2}")
    wait.until(lambda d: label(d) == "Transmitting")

    assert debug(browser)["segQueue"] == expected
    assert browser.execute_script("return window.transferQueries") == [
        f"/api/receive/transfers/{info['transfer']['hex']}"]
    stop(browser)


def test_linked_mode_advances_on_receiver_confirmation_and_completes(browser):
    wait = open_sender(browser, LINKED + "&fountainRedundancy=0.01")
    browser.execute_script(LINKED_STUB)
    browser.execute_script(
        "window.transferReply = {status: 200, body: {missing_segments: [[2, 3]]}}")
    info = drop_fake_file(browser, wait, 5 * SEGMENT_SIZE)
    hex_id = info["transfer"]["hex"]

    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: "[PREFLIGHT]" in d.title)
    browser.execute_script(
        "window.receiverState = {active:true, preflight_required:true, preflight_state:'ok', transfer_bpc:2}")
    wait.until(lambda d: label(d) == "Transmitting")
    wait.until(lambda d: text(d, "headerSegment") == "Segment 3 / 6")

    # Not confirmed yet: the sender keeps sending segment 3 past its target.
    frames = browser.execute_script("return window.__senderDebug().frame")
    wait.until(lambda d: d.execute_script("return window.__senderDebug().frame") > frames + 30)
    assert text(browser, "headerSegment") == "Segment 3 / 6"

    browser.execute_script(
        "Object.assign(window.receiverState, {transfer_id: arguments[0], decoded_indices: [0, 1, 2]})",
        hex_id)
    wait.until(lambda d: text(d, "headerSegment") == "Segment 4 / 6")
    # The HUD updates as soon as the read completes. Only acknowledge
    # after the last droplet, or the independent status poll can stop
    # transmission before the sender has a reason to remember segment 4.
    wait.until(lambda d: d.execute_script("""
        const seg = window.__senderDebug().seg;
        return seg?.index === 3 && seg.sent >= seg.target;
    """))
    browser.execute_script(
        "window.receiverState = {active: false, state: 'complete', transfer_id: arguments[0],"
        " preflight_required: true, preflight_state: 'ok'}", hex_id)
    wait.until(lambda d: label(d) == "Completed")
    # Each segment whose target was reached is remembered for the offline hint.
    assert browser.execute_script(
        f"return localStorage.getItem('hdmi_transfer_last_segment_{hex_id}')") == "4"


def test_last_sent_hint_is_shown(browser, tmp_path):
    payload = tmp_path / "report.pdf"
    payload.write_bytes(b"%PDF segmented " * 2000)

    wait = open_sender(browser)
    browser.find_element(By.ID, "fileInput").send_keys(str(payload))
    wait.until(lambda d: d.find_element(By.ID, "startBtn").is_enabled())
    assert not browser.find_element(By.ID, "lastSentHint").is_displayed()
    hex_id = debug(browser)["transfer"]["hex"]

    browser.execute_script(f"localStorage.setItem('hdmi_transfer_last_segment_{hex_id}', '41')")
    browser.find_element(By.ID, "fileInputAlt").send_keys(str(payload))
    wait.until(lambda d: d.find_element(By.ID, "lastSentHint").is_displayed())
    assert text(browser, "lastSentHint") == "Last sent: segment 41"
    assert debug(browser)["transfer"]["hex"] == hex_id
    assert not [e for e in browser.get_log("browser") if e["level"] == "SEVERE"]


def test_protocol_switch_reloads_the_selection(browser, tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "a.txt").write_bytes(b"a" * 100)
    (folder / "b.txt").write_bytes(b"b" * 100)

    wait = open_sender(browser)
    browser.find_element(By.ID, "folderInput").send_keys(str(folder))
    wait.until(lambda d: text(d, "fileName") == "docs")

    browser.execute_script("""
      const select = document.getElementById('protocolSelect');
      select.value = 'sequential'; select.dispatchEvent(new Event('change'));
    """)
    wait.until(lambda d: text(d, "fileName") == "docs.zip")
    assert debug(browser)["stream"] is None
    assert not browser.find_element(By.ID, "startAtRow").is_displayed()
    assert browser.find_element(By.ID, "startBtn").is_enabled()

    browser.execute_script("""
      const select = document.getElementById('protocolSelect');
      select.value = 'fountain'; select.dispatchEvent(new Event('change'));
    """)
    wait.until(lambda d: text(d, "fileName") == "docs")
    assert debug(browser)["stream"]["fileCount"] == 2


@pytest.mark.parametrize("grid,bpc", [("balanced", 2), ("hd2", 4)])
def test_canvas_carries_v3_frames_with_the_python_transfer_id(browser, tmp_path, grid, bpc):
    """Decode real canvas pixels: header and data frames, and the same id as Python."""
    payload = tmp_path / "clip.bin"
    content = bytes((i * 31 + 7) & 0xFF for i in range(5000))
    payload.write_bytes(content)
    mtime_ms = 1_700_000_123_000
    os.utime(payload, ns=(mtime_ms * 1_000_000, mtime_ms * 1_000_000))
    manifest = encode_manifest([ManifestEntry("clip.bin", "file", len(content), mtime_ms)])
    expected_id = compute_transfer_id(manifest, manifest + content)

    # A tiny target: the single segment restarts (header first) every couple of frames.
    wait = open_sender(browser, f"&fountainRedundancy=0.01&profile={grid}&bpc={bpc}")
    browser.find_element(By.ID, "fileInput").send_keys(str(payload))
    wait.until(lambda d: d.find_element(By.ID, "startBtn").is_enabled())
    assert debug(browser)["transfer"]["hex"] == f"{expected_id:016x}"
    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: label(d) == "Receiver ready? Press Enter")
    browser.find_element(By.TAG_NAME, "body").send_keys(Keys.ENTER)
    wait.until(lambda d: label(d) == "Transmitting")

    profile = replace(PROFILES[grid], bits_per_channel=bpc)
    protocol = get_protocol("segmented", profile=profile)
    kinds = {}
    for _ in range(60):
        png = browser.execute_script("return document.getElementById('canvas').toDataURL().split(',')[1]")
        frame = cv2.imdecode(np.frombuffer(base64.b64decode(png), dtype=np.uint8), cv2.IMREAD_COLOR)
        result = protocol.decode_frame(sample_frame(frame, profile.rows, profile.cols, profile.block_size))
        assert result.is_valid
        if bpc == 4:
            assert result.segmented.header and result.segmented.data
            kinds["header"] = result.segmented
        kinds[result.segmented.kind] = result.segmented
        if len(kinds) == 2:
            break
    stop(browser)

    header = kinds["header"].header
    assert (header.transfer_id, header.name, header.segment_count) == (expected_id, "clip.bin", 1)
    assert header.total_size == len(manifest) + len(content)
    data = kinds["data"].data
    assert (data.transfer_id, data.segment_index, data.segment_count) == (expected_id, 0, 1)


def _start_offline(browser, wait):
    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: label(d) == "Receiver ready? Press Enter")
    browser.find_element(By.TAG_NAME, "body").send_keys(Keys.ENTER)
    wait.until(lambda d: label(d) == "Transmitting")


@pytest.mark.parametrize("failure", ["none", "blocked", "startup"])
def test_dense_offline_worker_and_fallback(browser, failure):
    wait = open_sender(browser, "&profile=hd1&bpc=4&segmentSize=1048576")
    if failure == "blocked":
        browser.execute_script("window.Worker = class { constructor() { throw Error('blocked'); } }")
    elif failure == "startup":
        browser.execute_script("""
          window.Worker = class {
            postMessage() { setTimeout(() => this.onerror(), 0); }
            terminate() {}
          };
        """)
    drop_fake_file(browser, wait, 4 * 1048576)
    _start_offline(browser, wait)
    wait.until(lambda d: debug(d)["frame"] >= 3)
    _wait_for_pass(browser, wait, 1)

    def active_pipeline(driver):
        info = debug(driver)
        return info["pipeline"] if info["seg"] else False

    pipeline = wait.until(active_pipeline)
    assert (pipeline["workers"] > 0) == (failure == "none")
    assert pipeline["prepared"] == (failure == "none")
    stop(browser)
    wait.until(lambda d: debug(d)["pipeline"] == {"workers": 0, "prepared": False})


def _wait_for_pass(browser, wait, wanted_pass):
    def reached(d):
        seg = d.execute_script("return window.__senderDebug().seg")
        return seg if seg and seg["pass"] >= wanted_pass and seg["sent"] > 0 else False
    return wait.until(reached)


@pytest.mark.parametrize("size, segments, redundancy", [
    (2 * SEGMENT_SIZE + 10, 3, 0.002),
    (4000, 1, 4),  # the single-segment loop; K is 1, so a target of 4 droplets
])
def test_offline_later_passes_send_fresh_seeds(browser, size, segments, redundancy):
    # Keep several droplets per full segment so the pass is observable between polls.
    wait = open_sender(browser, f"&profile=balanced&bpc=2&fountainRedundancy={redundancy}")
    info = drop_fake_file(browser, wait, size)
    assert info["transfer"]["segmentCount"] == segments
    _start_offline(browser, wait)

    # A three-frame pass can finish long before Selenium's default 500 ms poll.
    wait = WebDriverWait(browser, 20, poll_frequency=0.02)
    first = _wait_for_pass(browser, wait, 0)
    # Pass 0 is unchanged (seeds 1, 2, ...); pass p starts at seed p * target + 1.
    assert first["seed"] - first["sent"] == first["pass"] * first["target"] + 1
    later = _wait_for_pass(browser, wait, max(2, first["pass"] + 1))
    # Pass p of a segment starts at seed p * target + 1: no droplet repeats a pass.
    assert later["seed"] - later["sent"] == later["pass"] * later["target"] + 1
    stop(browser)


def _start_linked(browser, wait, reply, size=5 * SEGMENT_SIZE, query=""):
    wait_ = open_sender(browser, LINKED + query)
    browser.execute_script(LINKED_STUB)
    browser.execute_script("window.transferReply = arguments[0]", reply)
    info = drop_fake_file(browser, wait_, size)
    browser.find_element(By.ID, "startBtn").click()
    wait_.until(lambda d: "[PREFLIGHT]" in d.title)
    browser.execute_script(
        "window.receiverState = {active:true, preflight_required:true, preflight_state:'ok', transfer_bpc:2}")
    return wait_, info["transfer"]["hex"]


def _warning(browser) -> str:
    return text(browser, "configWarning")


def test_linked_all_segments_received_sends_headers_until_receiver_finishes(browser):
    wait, hex_id = _start_linked(browser, None, {"status": 200, "body": {"missing_segments": []}})
    wait.until(lambda d: label(d) == "Transmitting")
    info = debug(browser)
    assert info["segQueue"] == [] and info["segHeaderOnly"] is True
    frames = info["frame"]
    wait.until(lambda d: d.execute_script("return window.__senderDebug().frame") > frames + 30)
    assert label(browser) == "Transmitting"
    assert text(browser, "headerSegment") == "Finishing on the receiver"

    browser.execute_script(
        "window.receiverState = {active: true, state: 'receiving', transfer_id: arguments[0],"
        " preflight_required: true, preflight_state: 'ok'}", hex_id)
    browser.execute_script(
        "window.receiverState = {active: false, state: 'complete', transfer_id: arguments[0],"
        " preflight_required: true, preflight_state: 'ok'}", hex_id)
    wait.until(lambda d: label(d) == "Completed")


def test_linked_all_segments_received_times_out_with_a_message(browser):
    wait, _ = _start_linked(browser, None, {"status": 200, "body": {"missing_segments": []}})
    wait.until(lambda d: label(d) == "Transmitting")
    browser.execute_script("""
      const real = performance.now.bind(performance);
      performance.now = () => real() + 60 * 60 * 1000;
    """)
    wait.until(lambda d: label(d) == "Receiver did not finish")
    assert "has every segment" in _warning(browser)


def test_linked_stops_on_receiver_error_for_its_transfer(browser):
    wait, hex_id = _start_linked(browser, None, {"status": 404, "body": {}})
    wait.until(lambda d: label(d) == "Transmitting")
    # A transient error (the receiver retries by itself) does not stop the sender.
    browser.execute_script(
        "window.receiverState = {active: true, state: 'error', transfer_id: arguments[0], retrying: true,"
        " message: 'Cannot receive big.bin: locked. Retrying', preflight_required: true, preflight_state: 'ok'}",
        hex_id)
    frames = debug(browser)["frame"]
    wait.until(lambda d: d.execute_script("return window.__senderDebug().frame") > frames + 90)
    assert label(browser) == "Transmitting"
    # Another transfer's error is not ours either.
    browser.execute_script(
        "window.receiverState = {active: true, state: 'error', transfer_id: '0123456789abcdef',"
        " retrying: false, message: 'other', preflight_required: true, preflight_state: 'ok'}")
    frames = debug(browser)["frame"]
    wait.until(lambda d: d.execute_script("return window.__senderDebug().frame") > frames + 90)
    assert label(browser) == "Transmitting"

    browser.execute_script(
        "window.receiverState = {active: true, state: 'error', transfer_id: arguments[0], retrying: false,"
        " message: 'Cannot receive big.bin: need 900 bytes, only 10 available',"
        " preflight_required: true, preflight_state: 'ok'}", hex_id)
    wait.until(lambda d: label(d) == "Receiver error")
    assert "need 900 bytes, only 10 available" in _warning(browser)


def test_linked_stops_when_receiver_already_has_the_transfer(browser):
    wait, hex_id = _start_linked(browser, None, {"status": 404, "body": {}})
    wait.until(lambda d: label(d) == "Transmitting")
    browser.execute_script(
        "window.receiverState = {active: true, state: 'already_received', transfer_id: arguments[0],"
        " message: 'Already received: big.bin', preflight_required: true, preflight_state: 'ok'}", hex_id)
    wait.until(lambda d: label(d) == "Already received")
    warning = _warning(browser)
    assert "Already received: big.bin" in warning and "Receive again" in warning


def test_linked_receiver_that_finished_the_transfer_at_start_is_a_success(browser):
    wait = open_sender(browser, LINKED)
    browser.execute_script(LINKED_STUB)
    info = drop_fake_file(browser, wait, 5 * SEGMENT_SIZE)
    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: "[PREFLIGHT]" in d.title)
    browser.execute_script(
        "window.receiverState = {active: false, state: 'complete', transfer_id: arguments[0],"
        " preflight_required: true, preflight_state: 'waiting'}", info["transfer"]["hex"])
    wait.until(lambda d: label(d) == "Completed")


def test_redundancy_percent_offline_at_30_fps(browser):
    # The rates and 1,383 chunks below are specific to the 8 px grid.
    wait = open_sender(browser, "&profile=balanced&fpsMode=manual&manualFps=30&fountainAutoStop=0&bpc=2")
    field = browser.find_element(By.ID, "fountainRedundancyInput")
    assert field.is_displayed() and field.is_enabled()
    assert field.get_attribute("value") == "50"
    assert text(browser, "statRate") == "466 KB/s"
    browser.execute_script("""
        arguments[0].value = '35';
        arguments[0].dispatchEvent(new Event('change'));
    """, field)
    assert text(browser, "statRate") == "518 KB/s"
    browser.refresh()
    assert browser.find_element(By.ID, "fountainRedundancyInput").get_attribute("value") == "35"
    browser.execute_script("document.documentElement.requestFullscreen = () => Promise.resolve();")
    drop_fake_file(browser, wait, SEGMENT_SIZE + 100)
    _start_offline(browser, wait)
    assert _wait_for_pass(browser, wait, 0)["target"] == 1868  # ceil(1383 * 1.35)
    stop(browser)
