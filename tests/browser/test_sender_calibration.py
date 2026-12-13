"""Real generated sender in Chrome; no capture device or receiver API needed."""
from __future__ import annotations

import base64
import time
from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np
import pytest
from hdmi_transfer.application.preflight import (
    build_calibration_payload,
    is_calibration_frame_valid,
    is_preflight_start_result,
)
from hdmi_transfer.core.capture.sampler import sample_frame
from hdmi_transfer.core.config import PROFILES
from hdmi_transfer.core.protocols import get_protocol
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

pytestmark = pytest.mark.browser
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def browser():
    options = webdriver.ChromeOptions()
    options.add_argument("--headless=new")
    options.add_argument("--window-size=1920,1080")
    options.set_capability("goog:loggingPrefs", {"browser": "ALL"})
    with webdriver.Chrome(options=options) as driver:
        yield driver


def prepare(browser, tmp_path, *, connected=False, with_file=True):
    browser.set_window_size(1920, 1080)
    query = "?debugTitle=1&fountainAutoStop=0"
    if connected:
        query += "&receiverApi=1&apiBaseUrl=http://127.0.0.1:59999"
    browser.get((ROOT / "sender.html").as_uri() + query)
    browser.execute_script("localStorage.clear()")
    browser.refresh()
    browser.execute_script("""
      document.documentElement.requestFullscreen = () => Promise.resolve();
      window.fetchCalls = 0;
      window.receiverState = {active:true, preflight_required:true, preflight_state:'waiting'};
      window.fetch = async () => {
        window.fetchCalls++;
        return {ok:true, json:async () => window.receiverState};
      };
    """)
    if not with_file:
        return WebDriverWait(browser, 12)
    payload = tmp_path / "test.txt"
    payload.write_bytes(b"Calibration before data. " * 1000)
    browser.find_element(By.ID, "fileInput").send_keys(str(payload))
    WebDriverWait(browser, 10).until(lambda d: d.find_element(By.ID, "startBtn").is_enabled())
    return WebDriverWait(browser, 12)


def label(browser):
    return browser.execute_script("return document.getElementById('statusLabel').textContent")


def resize(browser, width, height):
    """Resize and wait until the page has laid out at the new size.

    Headless Chrome applies a window resize asynchronously; clicking before the
    relayout lands can hit a control that is momentarily not interactable.
    """
    before = browser.execute_script("return [window.innerWidth, window.innerHeight]")
    browser.set_window_size(width, height)
    wait = WebDriverWait(browser, 10)
    wait.until(lambda d: d.execute_script("return [window.innerWidth, window.innerHeight]") != before
               or d.get_window_size() == {"width": width, "height": height})
    wait.until(lambda d: d.execute_script(
        "return new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))"))


def click_ready(browser, element_id):
    WebDriverWait(browser, 10).until(EC.element_to_be_clickable((By.ID, element_id))).click()


def stop(browser):
    browser.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)


def assert_signal_cursor_hidden(browser):
    assert browser.execute_script("""
      const wrapper = document.getElementById('canvas-wrap');
      return getComputedStyle(wrapper).display === 'block'
        && getComputedStyle(wrapper).cursor === 'none'
        && getComputedStyle(document.getElementById('canvas')).cursor === 'none';
    """) is True


def test_offline_first_confirmation_saved_recheck_and_forced_calibration(browser, tmp_path):
    # Chrome's headless desktop can be 800x600 even with a 1920x1080 window.
    injected = browser.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": """
      Object.defineProperty(screen, 'width', {value:1920});
      Object.defineProperty(screen, 'height', {value:1080});
    """})
    try:
        wait = prepare(browser, tmp_path)
    finally:
        browser.execute_cdp_cmd("Page.removeScriptToEvaluateOnNewDocument", injected)
    assert browser.find_element(By.ID, "profileSelect").get_property("value") == "hd1"
    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: label(d) == "Receiver ready? Press Enter")
    assert "[PREFLIGHT]" in browser.title
    assert " f=0 " in browser.title
    assert browser.execute_script("return window.fetchCalls") == 0
    assert_signal_cursor_hidden(browser)

    # Decode actual canvas pixels, proving the generated JS agrees with Python.
    png = browser.execute_script("return document.getElementById('canvas').toDataURL().split(',')[1]")
    frame = cv2.imdecode(np.frombuffer(base64.b64decode(png), dtype=np.uint8), cv2.IMREAD_COLOR)
    profile = replace(PROFILES["hd1"], bits_per_channel=5)
    decoded = get_protocol("sequential", profile=profile).decode_frame(
        sample_frame(frame, profile.rows, profile.cols, profile.block_size))
    assert is_preflight_start_result(decoded)
    assert decoded.frame_index > 1
    assert decoded.data == build_calibration_payload(profile.seq_bytes_per_frame)

    browser.find_element(By.TAG_NAME, "body").send_keys(Keys.ENTER)
    wait.until(lambda d: label(d) == "Transmitting")
    assert_signal_cursor_hidden(browser)
    stop(browser)
    assert label(browser) == "Stopped"
    assert browser.execute_script("return localStorage.getItem('hdmi_transfer_calibration_v1')")
    browser.find_element(By.ID, "startBtn").click()
    # A confirmed setup proceeds without a second Enter press.
    wait.until(lambda d: label(d) == "Transmitting")
    assert not browser.find_elements(By.ID, "stopBtn")
    browser.find_element(By.TAG_NAME, "body").send_keys(Keys.SPACE)
    wait.until(lambda d: label(d) == "Stopped")
    resize(browser, 1600, 900)
    click_ready(browser, "startBtn")
    wait.until(lambda d: label(d) == "Receiver ready? Press Enter")
    assert " f=0 " in browser.title
    stop(browser)
    resize(browser, 1920, 1080)
    # Calibrate shows the pattern right away, without sending the file.
    assert not browser.find_elements(By.CSS_SELECTOR, ".calibration-controls, #calibrationHint")
    assert browser.find_element(By.CSS_SELECTOR, "#side #senderPcBlock #recalibrateBtn").text == "Calibrate"
    assert not browser.find_element(By.ID, "senderPcOptions").is_displayed()
    click_ready(browser, "recalibrateBtn")
    assert browser.execute_script("return localStorage.getItem('hdmi_transfer_calibration_v1')") is None
    wait.until(lambda d: label(d) == "Receiver ready? Press Enter")
    assert " f=0 " in browser.title
    browser.find_element(By.TAG_NAME, "body").send_keys(Keys.ENTER)
    wait.until(lambda d: label(d) == "Calibrated (5 bpc)")
    assert browser.execute_script("return localStorage.getItem('hdmi_transfer_calibration_v1')")
    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: label(d) == "Transmitting")
    stop(browser)
    assert not [e for e in browser.get_log("browser") if e["level"] == "SEVERE"]


def test_connected_waits_for_fresh_receiver_confirmation(browser, tmp_path):
    wait = prepare(browser, tmp_path, connected=True)
    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: "[PREFLIGHT]" in d.title)
    assert " f=0 " in browser.title
    browser.execute_script("window.receiverState = {active:true, preflight_required:true, preflight_state:'ok', transfer_bpc:2}")
    wait.until(lambda d: label(d) == "Transmitting")
    stop(browser)


def test_connected_rejects_stale_calibration(browser, tmp_path):
    wait = prepare(browser, tmp_path, connected=True)
    browser.execute_script("window.receiverState.preflight_state = 'ok'; window.receiverState.transfer_bpc = 2")
    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: label(d) == "Start reception first")
    assert " f=0 " in browser.title


def test_silent_receiver_has_bounded_wait_and_sends_no_file(browser, tmp_path):
    wait = prepare(browser, tmp_path, connected=True)
    browser.execute_script("""
      window.fetch = (url, options) => new Promise((resolve, reject) => {
        options.signal.addEventListener('abort', () => reject(new DOMException('Aborted','AbortError')));
      });
    """)
    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: label(d) == "Receiver unavailable")
    assert " f=0 " in browser.title


def test_cancelled_response_cannot_confirm_restarted_sender(browser, tmp_path):
    wait = prepare(browser, tmp_path, connected=True)
    browser.execute_script("""
      window.fetch = async () => {
        window.fetchCalls++;
        if (window.fetchCalls === 2) return new Promise(resolve => { window.oldResolve = resolve; });
        return {ok:true, json:async () => window.receiverState};
      };
    """)
    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: d.execute_script("return !!window.oldResolve"))
    stop(browser)
    browser.execute_script("""
      const bpc = document.getElementById('bpcSelect');
      bpc.value='3'; bpc.dispatchEvent(new Event('change'));
    """)
    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: "[PREFLIGHT]" in d.title)
    browser.execute_script("window.oldResolve({ok:true, json:async () => ({active:true, preflight_required:true, preflight_state:'ok', transfer_bpc:1})})")
    # Wait for another fresh poll; the old response must not send or downgrade.
    calls = browser.execute_script("return window.fetchCalls")
    wait.until(lambda d: d.execute_script("return window.fetchCalls") > calls)
    assert "[PREFLIGHT]" in browser.title
    assert " f=0 " in browser.title
    assert browser.find_element(By.ID, "bpcSelect").get_attribute("value") == "3"
    stop(browser)


def simulate_native_fullscreen(browser):
    """Model a successful DOM transition; headless Chrome has no native toast."""
    browser.execute_script("""
      window.nativeFullscreen = false;
      window.fullscreenRequests = 0;
      Object.defineProperty(screen, 'width', {configurable:true, value:innerWidth + 100});
      Object.defineProperty(screen, 'height', {configurable:true, value:innerHeight + 100});
      Object.defineProperty(document, 'fullscreenElement', {
        configurable:true, get:() => window.nativeFullscreen ? document.documentElement : null,
      });
      document.documentElement.requestFullscreen = () => {
        window.fullscreenRequests++;
        window.nativeFullscreen = true;
        window.fullscreenStartedAt = performance.now();
        return Promise.resolve();
      };
      document.exitFullscreen = () => {
        window.nativeFullscreen = false;
        return Promise.resolve();
      };
    """)


def wait_until_elapsed(browser, seconds):
    WebDriverWait(browser, seconds + 3).until(
        lambda d: d.execute_script("return performance.now() - window.fullscreenStartedAt")
        >= seconds * 1000
    )


@pytest.mark.parametrize("button", ["startBtn", "tuneBtn", "recalibrateBtn"])
def test_kiosk_with_reserved_taskbar_requests_native_fullscreen(browser, tmp_path, button):
    prepare(browser, tmp_path, with_file=button == "startBtn")
    simulate_native_fullscreen(browser)
    browser.execute_script("""
      // Chrome kiosk fills the monitor at 125% scaling, even when the
      // Windows taskbar still covers the last 60 physical pixels.
      Object.defineProperty(screen, 'width', {configurable:true, value:innerWidth});
      Object.defineProperty(screen, 'height', {configurable:true, value:innerHeight});
      Object.defineProperty(screen, 'availWidth', {configurable:true, value:innerWidth});
      Object.defineProperty(screen, 'availHeight', {configurable:true, value:innerHeight-48});
      Object.defineProperty(window, 'devicePixelRatio', {configurable:true, value:1.25});
    """)
    click_ready(browser, button)
    assert browser.execute_script("return window.fullscreenRequests") == 1
    assert browser.execute_script("return !!document.fullscreenElement")
    stop(browser)


@pytest.mark.parametrize("button", ["startBtn", "tuneBtn", "recalibrateBtn"])
def test_f11_does_not_request_a_second_fullscreen(browser, tmp_path, button):
    prepare(browser, tmp_path, with_file=button == "startBtn")
    simulate_native_fullscreen(browser)
    browser.execute_script("""
      Object.defineProperty(screen, 'width', {configurable:true, value:innerWidth});
      Object.defineProperty(screen, 'height', {configurable:true, value:innerHeight});
      Object.defineProperty(screen, 'availHeight', {configurable:true, value:innerHeight-48});
      const media = window.matchMedia.bind(window);
      window.matchMedia = q => q === "(display-mode: fullscreen)" ? {matches:true} : media(q);
    """)
    click_ready(browser, button)
    assert browser.execute_script("return window.fullscreenRequests") == 0
    assert not browser.execute_script("return !!document.fullscreenElement")
    stop(browser)


def test_already_fullscreen_skips_native_request_and_keeps_short_saved_check(browser, tmp_path):
    wait = prepare(browser, tmp_path)
    browser.execute_script("""
      Object.defineProperty(screen, 'width', {configurable:true, value:innerWidth});
      Object.defineProperty(screen, 'height', {configurable:true, value:innerHeight});
      Object.defineProperty(screen, 'availWidth', {configurable:true, value:innerWidth});
      Object.defineProperty(screen, 'availHeight', {configurable:true, value:innerHeight});
      window.fullscreenRequests = 0;
      document.documentElement.requestFullscreen = () => {
        window.fullscreenRequests++;
        return Promise.reject(new Error('Unexpected fullscreen request'));
      };
    """)
    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: label(d) == "Receiver ready? Press Enter")
    browser.find_element(By.TAG_NAME, "body").send_keys(Keys.ENTER)
    wait.until(lambda d: label(d) == "Transmitting")
    stop(browser)
    browser.execute_script("window.savedCheckStartedAt = performance.now()")
    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: label(d) == "Transmitting")
    elapsed = browser.execute_script("return performance.now() - window.savedCheckStartedAt")
    assert 900 <= elapsed < 4000
    assert browser.execute_script("return window.fullscreenRequests") == 0
    stop(browser)


def test_native_transition_settles_before_first_confirmation_and_saved_check(browser, tmp_path):
    wait = prepare(browser, tmp_path)
    simulate_native_fullscreen(browser)
    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: "[PREFLIGHT]" in d.title)
    wait_until_elapsed(browser, 4)
    browser.find_element(By.TAG_NAME, "body").send_keys(Keys.ENTER)
    assert "[PREFLIGHT]" in browser.title
    assert " f=0 " in browser.title
    assert label(browser) != "Receiver ready? Press Enter"
    wait.until(lambda d: label(d) == "Receiver ready? Press Enter")
    assert browser.execute_script("return performance.now() - window.fullscreenStartedAt") >= 8000
    pressed = time.monotonic()
    browser.find_element(By.TAG_NAME, "body").send_keys(Keys.ENTER)
    wait.until(lambda d: label(d) == "Starting transmission")
    assert " f=0 " in browser.title
    wait.until(lambda d: label(d) == "Transmitting")
    assert time.monotonic() - pressed >= 5
    stop(browser)
    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: "[PREFLIGHT]" in d.title)
    wait_until_elapsed(browser, 5.3)
    assert "[PREFLIGHT]" in browser.title
    assert " f=0 " in browser.title
    wait.until(lambda d: label(d) == "Transmitting")
    assert browser.execute_script("return performance.now() - window.fullscreenStartedAt") >= 6000
    assert browser.execute_script("return window.fullscreenRequests") == 2
    stop(browser)


def test_connected_encoding_fallback_starts_after_fullscreen_settles(browser, tmp_path):
    wait = prepare(browser, tmp_path, connected=True)
    simulate_native_fullscreen(browser)
    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: "[PREFLIGHT]" in d.title)
    wait_until_elapsed(browser, 5.5)
    assert "more robust encoding" not in browser.execute_script(
        "return document.getElementById('configWarning').textContent"
    )
    assert " f=0 " in browser.title
    browser.execute_script("window.receiverState = {active:true, preflight_required:true, preflight_state:'ok', transfer_bpc:2}")
    wait.until(lambda d: label(d) == "Transmitting")
    assert browser.find_element(By.ID, "bpcSelect").get_attribute("value") == "2"
    stop(browser)


def test_cancel_during_fullscreen_settle_does_not_confirm_new_run(browser, tmp_path):
    wait = prepare(browser, tmp_path, connected=True)
    simulate_native_fullscreen(browser)
    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: "[PREFLIGHT]" in d.title)
    stop(browser)
    browser.execute_script("""
      document.documentElement.requestFullscreen = () => Promise.reject(new Error('Denied'));
      window.fullscreenStartedAt = performance.now();
    """)
    browser.find_element(By.ID, "startBtn").click()
    wait.until(lambda d: "[PREFLIGHT]" in d.title)
    wait_until_elapsed(browser, 5.5)
    assert "[PREFLIGHT]" in browser.title
    assert " f=0 " in browser.title
    # A rejected request did not enter fullscreen, so the new connected run's
    # ordinary four-second fallback must not inherit the cancelled guard.
    assert "more robust encoding" in browser.execute_script(
        "return document.getElementById('configWarning').textContent"
    )
    browser.execute_script("window.receiverState = {active:true, preflight_required:true, preflight_state:'ok', transfer_bpc:2}")
    wait.until(lambda d: label(d) == "Transmitting")
    stop(browser)


def test_calibrate_without_file_adopts_the_receiver_encoding(browser, tmp_path):
    wait = prepare(browser, tmp_path, connected=True, with_file=False)
    assert not browser.find_element(By.ID, "startBtn").is_enabled()
    click_ready(browser, "recalibrateBtn")
    wait.until(lambda d: "[PREFLIGHT]" in d.title)
    # A calibrate-only receiver stops as soon as it has validated the pattern.
    browser.execute_script(
        "window.receiverState = {active:false, preflight_required:true, preflight_state:'ok', transfer_bpc:3}")
    wait.until(lambda d: label(d) == "Calibrated (3 bpc)")
    assert browser.find_element(By.ID, "bpcSelect").get_attribute("value") == "3"
    assert " f=0 " in browser.title
    # The page probes the (fake, closed) receiver address for sender PCs before
    # the test replaces fetch: that refused connection is expected, nothing else.
    assert not [e for e in browser.get_log("browser") if e["level"] == "SEVERE"
                and not (e.get("source") == "network" and "127.0.0.1:59999" in e["message"])]


def test_find_best_settings_measures_candidates_and_saves_the_fastest(browser):
    """3 bpc loses too many frames. Only save the verified 2 bpc pass."""
    injected = open_sender_with(browser, "pc=7")
    try:
        wait = WebDriverWait(browser, 12)
        wait.until(lambda d: d.execute_script("return document.getElementById('senderPcSelect').value") == "7")
        click_ready(browser, "tuneBtn")
        put = decode_tuning_frames(browser, fail_three=True)
        starts = browser.execute_script("return window.tuning.starts")
        assert all(s["trial"] is True and s["profile_id"] == 7 for s in starts)
        assert starts[0]["bpc"] == 3
        assert put["bpc"] == 2 and put["mode"] == "fountain"
        assert put["fps"] <= 30
        assert put["profile"] == "hd4"
        assert 0 < put["tuned_kbps"] < 2880
        measured = [r for r in put["tuning_json"] if r["ok"]]
        skipped = [r for r in put["tuning_json"] if r.get("skipped")]
        assert {r["bpc"] for r in measured} <= {2, 3}
        assert not any(s["bpc"] == 1 for s in starts)
        assert skipped or {s["bpc"] for s in starts} == {2, 3}
        assert any(not r["ok"] and r["bpc"] == 3 for r in put["tuning_json"])
        winner, = [r for r in measured if r.get("selected")]
        assert not winner["probe"] and winner["segments"] >= 2
        assert winner["recommended"] <= put["redundancy_pct"] == winner["redundancy_pct"]
        assert winner["kbps"] == put["tuned_kbps"]
        wait.until(lambda d: d.execute_script("return document.getElementById('tuneBtn').textContent")
                   == "Find best settings")
        assert browser.execute_script("return document.getElementById('bpcSelect').value") == "2"
        assert int(browser.find_element(By.ID, "fountainRedundancyInput").get_attribute("value")) == put["redundancy_pct"]
        summary = browser.execute_script("return document.getElementById('senderPcInfo').textContent")
        assert summary.startswith("2 bpc") and summary.endswith(f"{put['tuned_kbps'] / 1024:.2f} MB/s")
    finally:
        browser.execute_cdp_cmd("Page.removeScriptToEvaluateOnNewDocument", injected)


@pytest.mark.parametrize("native_transition", [False, True])
def test_saved_calibration_sends_data_without_the_pattern(browser, tmp_path, native_transition):
    """A saved direct path waits for the fullscreen notice only after a transition."""
    browser.set_window_size(1920, 1080)
    browser.get((ROOT / "sender.html").as_uri()
                + "?debugTitle=1&fountainAutoStop=0&receiverApi=1&apiBaseUrl=http://127.0.0.1:59999")
    browser.execute_script("localStorage.clear(); localStorage.setItem('hdmi_transfer_sender_pc_id', '7')")
    injected = browser.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": """
      window.starts = 0; window.titles = [];
      const pc = {id: 7, name: 'Lab PC', profile: 'balanced', mode: 'fountain', bpc: 2, fps: 60,
                  tuned_at: 1, tuned_kbps: 1000, tuning_json: []};
      let rx = {active: false, preflight_required: false, preflight_state: 'inactive'};
      const reply = (body) => ({ok: true, status: 200, json: async () => body});
      window.fetch = async (url, options = {}) => {
        const path = new URL(url).pathname;
        if (path === '/api/sender-profiles') return reply({profiles: [pc], active_profile_id: 7});
        if (path === '/api/receive/start') {
          window.starts += 1;
          rx = {active: true, preflight_required: true, preflight_state: 'ok', state: 'waiting',
                direct_ready: true, transfer_bpc: 2, sender_profile_id: 7, calibration_state: 'reused'};
          return reply({status: 'started'});
        }
        if (path === '/api/receive/status') return reply(rx);
        return reply({});
      };
      document.addEventListener('DOMContentLoaded', () => {
        document.documentElement.requestFullscreen = () => Promise.resolve();
        new MutationObserver(() => window.titles.push(document.title))
          .observe(document.querySelector('title'), {childList: true});
      });
    """})
    browser.refresh()
    wait = WebDriverWait(browser, 30)
    wait.until(lambda d: d.execute_script("return document.getElementById('senderPcSelect').value") == "7")
    payload = tmp_path / "direct.bin"
    payload.write_bytes(bytes(range(256)) * 400)
    browser.find_element(By.ID, "fileInput").send_keys(str(payload))
    wait.until(lambda d: d.find_element(By.ID, "startBtn").is_enabled())
    if native_transition:
        simulate_native_fullscreen(browser)
    click_ready(browser, "startBtn")
    wait.until(lambda d: label(d) == "Transmitting")
    if native_transition:
        assert browser.execute_script("return performance.now() - window.fullscreenStartedAt") >= 5000
    assert browser.execute_script("return window.starts") == 1
    titles = browser.execute_script("return window.titles")
    # pf counts calibration frames drawn: none may go out before the data.
    assert titles and all(t.endswith(" pf=0") for t in titles), titles
    stop(browser)
    browser.execute_cdp_cmd("Page.removeScriptToEvaluateOnNewDocument", injected)


# A fake receiver with two sender PCs (7 and 9), installed before the page loads.
URL_RECEIVER = """
  window.tuning = {starts: [], puts: []};
  const pcs = {
    7: {id: 7, name: 'Lab PC', profile: 'balanced', mode: 'fountain', bpc: 1, fps: 30, redundancy_pct: 50,
        tuned_at: null, tuned_kbps: null, tuning_json: null},
    9: {id: 9, name: 'Desk PC', profile: 'balanced', mode: 'fountain', bpc: 2, fps: null, redundancy_pct: 50,
        tuned_at: null, tuned_kbps: null, tuning_json: null},
  };
  const rate = {3: 900, 2: 1000, 1: 500};
  let rx = {active: false, preflight_required: false, preflight_state: 'inactive'};
  const reply = (body, ok = true) => ({ok, status: ok ? 200 : 400, json: async () => body});
  window.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/sender-profiles') return reply({profiles: [pcs[7], pcs[9]], active_profile_id: 7});
    const match = path.match(/^\\/api\\/sender-profiles\\/(\\d+)$/);
    if (match) {
      const body = JSON.parse(options.body);
      window.tuning.puts.push(body);
      Object.assign(pcs[match[1]], body);
      return reply(pcs[match[1]]);
    }
    if (path === '/api/receive/start') {
      const body = JSON.parse(options.body);
      window.tuning.starts.push(body);
      window.completedTrial = null;
      window.grids = [];
      rx = {active: true, preflight_required: true, preflight_state: 'waiting',
            state: 'preflight_wait', sender_profile_id: body.profile_id};
      setTimeout(() => Object.assign(rx, {preflight_state: 'ok', transfer_bpc: body.bpc}), 400);
      if (!body.trial_transfer_id) setTimeout(() => { rx = {active: false, state: 'complete', sha256_ok: true, trial: true,
        preflight_required: true, preflight_state: 'ok', transfer_bpc: body.bpc,
        speed_kbps: rate[body.bpc]}; }, 1500);
      return reply({status: 'started'});
    }
    if (path === '/api/receive/status') return reply(window.completedTrial || rx);
    if (path === '/api/receive/trial/end') return reply({status: 'released'});
    return reply({}, false);
  };
  document.addEventListener('DOMContentLoaded', () => {
    document.documentElement.requestFullscreen = () => Promise.resolve();
  });
"""


# Sample the centres of the actual rendered cells. A virtual 30 Hz display
# keeps the test independent of the desktop refresh rate.
TUNING_GRID = """
  Object.defineProperty(window.screen, 'width', {value:1920});
  Object.defineProperty(window.screen, 'height', {value:1080});
  // Skipping every other native frame only gives 30 Hz on a 60 Hz host.
  // Schedule each callback at the next virtual refresh, in real time.
  const frameMs = 1000 / (window.testRefreshHz || 30);
  window.requestAnimationFrame = cb => {
    const now = performance.now();
    const next = (Math.floor(now / frameMs) + 1) * frameMs;
    return setTimeout(() => cb(next), Math.ceil(next - now));
  };
  window.cancelAnimationFrame = id => clearTimeout(id);
  const draw = CanvasRenderingContext2D.prototype.putImageData;
  CanvasRenderingContext2D.prototype.putImageData = function(image, ...args) {
    draw.call(this, image, ...args);
    if (!window.grids || window.completedTrial || image.width !== 1920) return;
    const pixels = image.data;
    if (window.markersOnly) {
      // Control markers stay on the 8 px grid for at least 850 ms.
      const now = performance.now();
      if (now - window.lastMarker < 300) return;
      for (let x = 1; x < 128; x++) {
        if (x % 8 && pixels[4*x] !== pixels[4*x-4]) return;
      }
      window.lastMarker = now;
    }
    // Derive cell width from the canvas itself. Binary control markers
    // always use 8 px, while trial data can use the denser grids.
    const colors = new Uint32Array(pixels.buffer);
    let block = 8;
    for (let x = 1; x < 640; x++) {
      if (colors[x] !== colors[x-1] && x % 8) {
        block = x % 4 ? 6 : 4;
        if (block === 6) break;
      }
    }
    // A connected trial announces the grid explicitly. Use it even for
    // blank or repeated rows without a detectable transition.
    if (window.tuning) block = Number(document.getElementById("blockSizeSelect").value);
    const rows = [];
    for (let y = block / 2; y < 1080; y += block) {
      const row = [];
      for (let x = block / 2; x < 1920; x += block) {
        const pos = (y * 1920 + x) * 4;
        row.push(pixels[pos+2], pixels[pos+1], pixels[pos]);
      }
      rows.push(String.fromCharCode(...row));
    }
    window.grids.push([block, btoa(rows.join(''))]);
  };
"""


def decode_tuning_frames(browser, *, fail_three=False):
    """Synthetic video link. Only transport and preflight are stubbed."""
    from hdmi_transfer.adapters.receive_worker import ReceiverWorker
    from hdmi_transfer.core.protocols.xor_ops import warmup

    started = time.monotonic()
    warmup()
    current_id = None
    while time.monotonic() - started < 65:
        trial, grids, put, tuning = browser.execute_script("""
          return [window.tuning.starts.at(-1), window.grids?.splice(0, 10) || [],
            window.tuning.puts[0], document.getElementById('tuneBtn').textContent];
        """)
        if put:
            assert 29 <= time.monotonic() - started < 63
            return put
        if tuning == "Find best settings":
            break
        if not trial or not grids:
            time.sleep(0.06)
            continue
        tid = trial["trial_transfer_id"]
        if tid != current_id:
            current_id = tid
            profile = replace(PROFILES[trial["profile"]], bits_per_channel=trial["bpc"])
            worker = ReceiverWorker(device=0, profile=profile, trial=True, trial_transfer_id=tid)
            session = worker._new_fountain_session()
            proto = get_protocol("segmented", profile=profile)
        for block, encoded in grids:
            assert block == profile.block_size
            grid = np.frombuffer(base64.b64decode(encoded), np.uint8).reshape(profile.rows, profile.cols, 3)
            result = proto.decode_frame(grid)
            if not result.is_valid:
                continue
            frame = result.segmented
            if fail_three and trial["bpc"] == 3 and frame.data and frame.data.seed % 2:
                continue
            if not worker._trial_segments.observe(frame):
                continue
            for event in session.feed_frame_result("segmented", result):
                if event.kind == "complete":
                    data = worker._finish_file(dict(event.data), None)
                    data.update(transfer_bpc=trial["bpc"], state="complete", active=True)
                    browser.execute_script("window.completedTrial = arguments[0]", data)
    pytest.fail(str(browser.execute_script("""
      return [window.tuning.starts, document.getElementById('senderPcInfo').textContent,
        document.getElementById('tuneResults').textContent];
    """)))


def open_sender_with(browser, query):
    browser.set_window_size(1920, 1080)
    browser.get((ROOT / "sender.html").as_uri() + "?debugTitle=1")
    browser.execute_script("localStorage.clear()")
    injected = browser.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": URL_RECEIVER + (TUNING_GRID if "trial=1" not in query else "")})
    browser.get((ROOT / "sender.html").as_uri()
                + "?debugTitle=1&receiverApi=1&apiBaseUrl=http://127.0.0.1:59999&" + query)
    return injected


def test_url_pc_and_tune_prepare_tuning_that_starts_on_click(browser):

    # Fullscreen needs a user gesture, and a reload must not take the receiver
    # again: the URL selects the PC and readies the button, the click starts it.
    injected = open_sender_with(browser, "pc=9&tune=1")
    try:
        wait = WebDriverWait(browser, 90)
        wait.until(lambda d: d.execute_script("return document.getElementById('senderPcSelect').value") == "9")
        time.sleep(1.5)
        assert browser.execute_script("return window.tuning.starts") == []
        assert browser.execute_script("""const b = document.getElementById('tuneBtn');
          return b.classList.contains('primary') && document.activeElement === b""") is True
        click_ready(browser, "tuneBtn")
        put = decode_tuning_frames(browser)
        assert put["bpc"] == 3 and put["fps"] <= 30
        starts = browser.execute_script("return window.tuning.starts")
        assert starts and all(s["profile_id"] == 9 and s["trial"] is True for s in starts)
        assert "primary" not in browser.find_element(By.ID, "tuneBtn").get_attribute("class")
    finally:
        browser.execute_cdp_cmd("Page.removeScriptToEvaluateOnNewDocument", injected)


def test_url_trial_prepares_one_test_file_that_saves_nothing(browser):

    injected = open_sender_with(browser, "pc=7&trial=1")
    try:
        wait = WebDriverWait(browser, 30)
        wait.until(lambda d: d.execute_script("return document.getElementById('senderPcSelect').value") == "7")
        time.sleep(1.5)
        assert browser.execute_script("return window.tuning.starts") == []
        assert browser.execute_script("""const b = document.getElementById('testFileBtn');
          return !b.hidden && b.classList.contains('primary') && document.activeElement === b""") is True
        click_ready(browser, "testFileBtn")
        wait.until(lambda d: d.execute_script(
            "return document.getElementById('senderPcInfo').textContent").startswith("Test file"))
        starts = browser.execute_script("return window.tuning.starts")
        assert len(starts) == 1
        assert (starts[0]["profile_id"], starts[0]["trial"], starts[0]["bpc"]) == (7, True, 1)
        assert browser.execute_script("return window.tuning.puts") == []
        info = browser.execute_script("return document.getElementById('senderPcInfo').textContent")
        assert info == "Test file: 500 KB/s at 1 bpc · 30 fps"
    finally:
        browser.execute_cdp_cmd("Page.removeScriptToEvaluateOnNewDocument", injected)


def test_url_unknown_pc_starts_nothing(browser):

    injected = open_sender_with(browser, "pc=99&tune=1")
    try:
        WebDriverWait(browser, 10).until(lambda d: d.execute_script(
            "return document.getElementById('senderPcSelect').value") == "7")
        time.sleep(2)
        assert browser.execute_script("return window.tuning.starts") == []
    finally:
        browser.execute_cdp_cmd("Page.removeScriptToEvaluateOnNewDocument", injected)


def test_cancel_segment_tuning_restores_profile_and_selection(browser, tmp_path):
    injected = open_sender_with(browser, "pc=7")
    try:
        wait = WebDriverWait(browser, 12)
        wait.until(lambda d: d.execute_script("return document.getElementById('senderPcSelect').value") == "7")
        payload = tmp_path / "restore.bin"
        payload.write_bytes(b"restore me")
        browser.find_element(By.ID, "fileInput").send_keys(str(payload))
        wait.until(lambda d: d.execute_script("return window.__senderDebug().transfer"))
        transfer = browser.execute_script("return window.__senderDebug().transfer.hex")
        click_ready(browser, "tuneBtn")
        wait.until(lambda d: d.execute_script("return window.tuning.starts.length") > 0)
        stop(browser)
        wait.until(lambda d: d.execute_script("return window.__senderDebug().transfer?.hex") == transfer)
        assert not browser.execute_script("return window.tuning.puts")
        assert browser.find_element(By.ID, "bpcSelect").get_attribute("value") == "1"
        assert browser.find_element(By.ID, "fountainRedundancyInput").get_attribute("value") == "50"
    finally:
        browser.execute_cdp_cmd("Page.removeScriptToEvaluateOnNewDocument", injected)


def open_offline_sweep(browser, *, markers_only=False):
    browser.set_window_size(1920, 1080)
    browser.get((ROOT / "sender.html").as_uri())
    browser.execute_script("localStorage.clear()")
    options = "window.testRefreshHz = 60; window.markersOnly = true;" if markers_only else ""
    return browser.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": options + TUNING_GRID + """
      window.grids = [];
      window.calls = [];
      window.fetch = url => { window.calls.push(String(url)); throw Error("offline"); };
      document.addEventListener("DOMContentLoaded", () => {
        document.documentElement.requestFullscreen = () => Promise.resolve();
      });
    """})


def test_offline_tune_1080p30_canvas_to_receiver_without_network(browser):
    from hdmi_transfer.adapters.offline_tuning import OfflineTuning
    from hdmi_transfer.core.protocols.xor_ops import warmup

    injected = open_offline_sweep(browser)
    try:
        browser.refresh()
        # Exercise the compatibility sweep explicitly, independent of the startup grid.
        browser.execute_script("""
          for (const [id, value] of [["profileSelect", "balanced"], ["bpcSelect", "2"]]) {
            const field = document.getElementById(id);
            field.value = value;
            field.dispatchEvent(new Event("change"));
          }
        """)
        warmup()
        sweep = OfflineTuning()
        profile = PROFILES["balanced"]
        sync = get_protocol("sequential", profile=profile)
        locks = set()
        captured = 0
        started = time.monotonic()
        click_ready(browser, "tuneBtn")
        result = None
        seen = []
        while time.monotonic() - started < 65 and not result:
            grids, running = browser.execute_script("""
              return [window.grids.splice(0, 10), document.getElementById("tuneBtn").textContent];
            """)
            for block, encoded in grids:
                dense = np.frombuffer(base64.b64decode(encoded), np.uint8).reshape(1080 // block, 1920 // block, 3)
                grid = dense[(np.arange(4, 1080, 8) // block)[:, None], np.arange(4, 1920, 8) // block]
                if len(locks) < 3:
                    frame = sync.decode_frame(grid)
                    if is_preflight_start_result(frame) and is_calibration_frame_valid(grid, profile, frame):
                        locks.add(frame.frame_index)
                captured += 1
                if captured % 20 == 0:
                    continue
                def sample_data(candidate):
                    assert candidate.block_size == block
                    return dense

                update = sweep.feed(grid, sample_data)
                if update and update["state"] == "tuning":
                    seen.append((sweep.data_profile.block_size, sweep.bpc))
                if update and update["state"] == "tuned":
                    result = update
                    break
            if not grids:
                if running == "Find best settings":
                    break
                time.sleep(0.06)
        assert result, (seen, browser.find_element(By.ID, "offlineTuneStatus").text, browser.get_log("browser"))
        assert len(locks) == 3
        assert seen == [(4, 3), (4, 2), (6, 3), (6, 2), (8, 3), (8, 2)]
        assert all(r["ok"] and r["segments"] >= 2 for r in result["tuning_json"]), result
        winner = result["best"]
        assert winner["bpc"] == 3 and winner["fps"] == 30
        assert 20 <= winner["redundancy_pct"] <= 65
        assert winner["estimated_kbps"] >= winner["kbps"]
        WebDriverWait(browser, 8).until(lambda d: d.find_element(By.ID, "tuningCode").is_displayed())
        assert 30 <= time.monotonic() - started <= 65
        assert winner["profile"] == "hd4" and winner["block_size"] == 4
        code = f"3-30-{winner['redundancy_pct']}-4"
        browser.find_element(By.ID, "tuningCode").send_keys(code, Keys.ENTER)
        assert browser.find_element(By.ID, "bpcSelect").get_attribute("value") == "3"
        assert browser.find_element(By.ID, "manualFpsInput").get_attribute("value") == "30"
        assert browser.execute_script("return window.calls") == []
        browser.refresh()
        assert browser.find_element(By.ID, "profileSelect").get_attribute("value") == "hd4"
        assert browser.find_element(By.ID, "transferPreset").get_attribute("value") == "0"
        assert browser.find_element(By.ID, "blockSizeSelect").get_attribute("value") == "4"
        assert browser.find_element(By.ID, "fountainRedundancyInput").get_attribute("value") == str(winner["redundancy_pct"])
        browser.find_element(By.CSS_SELECTOR, "#tuningCodeDetails summary").click()
        entry = browser.find_element(By.ID, "tuningCode")
        entry.send_keys("2-30-99", Keys.ENTER)
        assert browser.find_element(By.ID, "bpcSelect").get_attribute("value") == "3"
        entry.clear()
        entry.send_keys("2-30-20", Keys.ENTER)
        assert browser.find_element(By.ID, "profileSelect").get_attribute("value") == "balanced"
        assert browser.find_element(By.ID, "bpcSelect").get_attribute("value") == "2"
        browser.execute_script("""
          const blocks = document.getElementById('blockSizeSelect');
          blocks.value = '6';
          blocks.dispatchEvent(new Event('change'));
        """)
        assert browser.find_element(By.ID, "profileSelect").get_attribute("value") == "hd6"
        browser.find_element(By.CSS_SELECTOR, "#tuningCodeDetails summary").click()
        entry.clear()
        entry.send_keys("4-30-45-1", Keys.ENTER)
        assert browser.find_element(By.ID, "profileSelect").get_attribute("value") == "hd1"
        assert browser.find_element(By.ID, "bpcSelect").get_attribute("value") == "4"
        assert browser.find_element(By.ID, "blockSizeSelect").get_attribute("value") == "1"
        assert browser.find_element(By.ID, "fountainRedundancyInput").get_attribute("value") == "45"
        assert browser.execute_script("return window.calls") == []
    finally:
        browser.execute_cdp_cmd("Page.removeScriptToEvaluateOnNewDocument", injected)


@pytest.mark.parametrize("range_selector", [False, True, "full"])
def test_offline_dense_sweep_repeats_full_rate_grids_with_new_files(browser, range_selector):
    """Read only control markers from a real sweep without stalling the dense sender."""
    import json

    from hdmi_transfer.adapters.offline_tuning import CONTROL_MAGIC, OfflineTuning
    from hdmi_transfer.core.protocols.encoding import pixels_to_bytes
    from hdmi_transfer.core.protocols.segmented import parse_frame_bytes

    injected = open_offline_sweep(browser, markers_only=True)
    try:
        browser.refresh()
        browser.execute_script("""
          const bpc = document.getElementById("bpcSelect");
          bpc.value = arguments[0] ? "2" : "5";
          bpc.dispatchEvent(new Event("change"));
          const codec = document.getElementById("codecSelect");
          document.getElementById("alignSegments").checked = false;
          codec.value = arguments[0] ? "fountain" : "zones";
          codec.dispatchEvent(new Event("change"));
          if (arguments[0]) document.getElementById("sweepRange").value = arguments[0] === "full" ? "full" : "dense";
        """, range_selector)
        click_ready(browser, "tuneBtn")
        full = range_selector == "full"
        WebDriverWait(browser, 225 if full else 65).until(lambda d: d.find_element(By.ID, "tuningCode").is_displayed())
        assert browser.execute_script("return window.calls") == []
        sweep = OfflineTuning()
        markers = {}
        for block, encoded in browser.execute_script("return window.grids"):
            if block != 8:
                continue
            bgr = np.frombuffer(base64.b64decode(encoded), np.uint8).reshape(135, 240, 3)
            raw = pixels_to_bytes(bgr[..., ::-1], 1)
            frame = parse_frame_bytes(raw, 0, magic=CONTROL_MAGIC)
            if frame and frame.header and sweep.feed(bgr):
                marker = json.loads(frame.header.name)
                markers[marker["index"]] = marker
        count = 52 if full else 15
        assert list(markers) == list(range(count + 1))
        assert len(markers[count]["elapsed"]) == count
        confirmed = [m for m in markers.values() if m.get("confirm")]
        if full:
            assert len(confirmed) == 26 and len({m["hash"] for m in confirmed}) == 26
            assert {m["fps"] for m in confirmed} == {30, 60}
            assert len(sweep._confirmed_results()) == 39
            assert browser.find_element(By.ID, "bpcSelect").get_attribute("value") == "2"
            return
        assert [(m["bpc"], m["fps"], m["profile"]) for m in confirmed] == [
            (5, 60, "hd1"), (5, 60, "hd1"), (5, 60, "hd1"), (4, 60, "hd1"),
            (4, 60, "hd1"), (5, 60, "hd1"), (5, 60, "hd1"), (5, 60, "hd1"),
        ]
        assert [m["mixed"] for m in confirmed] == [False, True, False, False, False, False, True, False]
        assert [m["interleave"] for m in confirmed] == [1, 1, 2, 1, 1, 2, 1, 1]
        assert all(m["aligned"] == (m["interleave"] == 2) for m in confirmed)
        assert len({m["hash"] for m in confirmed}) == 8
        assert all(m["codec"] == "zones" for m in confirmed)
        if range_selector:
            assert browser.find_element(By.ID, "bpcSelect").get_attribute("value") == "2"
            assert browser.find_element(By.ID, "codecSelect").get_attribute("value") == "fountain"
    finally:
        browser.execute_cdp_cmd("Page.removeScriptToEvaluateOnNewDocument", injected)
