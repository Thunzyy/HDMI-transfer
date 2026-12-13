"""Sender PC detail page and the Settings list that links to it, on the real Flask app."""
from __future__ import annotations

import json
import os
import threading
import urllib.request

import pytest
from hdmi_transfer.interfaces.web.app_factory import create_app
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from werkzeug.serving import make_server

pytestmark = pytest.mark.browser

# Before the page scripts run: fixed capture devices, a controllable receiver
# status and confirm() always accepted. Everything else reaches Flask.
STUB = """
(() => {
  window.__status = {active: false, preflight_required: false, preflight_state: 'inactive'};
  window.__confirms = [];
  window.confirm = (message) => { window.__confirms.push(message); return true; };
  const json = (body) => Promise.resolve(new Response(JSON.stringify(body), {
    status: 200, headers: {'Content-Type': 'application/json'}}));
  const realFetch = window.fetch.bind(window);
  window.fetch = (input, init) => {
    const url = typeof input === 'string' ? input : input.url;
    if (url.startsWith('/api/devices')) {
      return json([{index: 0, name: 'Elgato 4K X', width: 1920, height: 1080, fps: 60},
                   {index: 1, name: 'USB Capture', width: 1280, height: 720, fps: 30}]);
    }
    if (url.startsWith('/api/receive/status')) return json(window.__status);
    return realFetch(input, init);
  };
})();
"""

TUNING = [
    {"bpc": 3, "fps": 60, "ok": False, "reason": "not decoded"},
    {"bpc": 2, "fps": 60, "ok": True, "kbps": 1234.5},
    {"bpc": 1, "fps": 60, "ok": False, "skipped": True},
]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    previous = os.environ.get("HDMI_TRANSFER_STATE_DIR")
    os.environ["HDMI_TRANSFER_STATE_DIR"] = str(tmp_path_factory.mktemp("state"))
    app = create_app(str(tmp_path_factory.mktemp("out")), runtime=False)
    srv = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()
    if previous is None:
        os.environ.pop("HDMI_TRANSFER_STATE_DIR", None)
    else:
        os.environ["HDMI_TRANSFER_STATE_DIR"] = previous


@pytest.fixture(scope="module")
def browser():
    options = webdriver.ChromeOptions()
    options.add_argument("--headless=new")
    options.add_argument("--window-size=1600,1000")
    with webdriver.Chrome(options=options) as driver:
        driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": STUB})
        yield driver


def api(server, method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(server + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


_names = iter(range(1000))


def new_pc(server, **overrides):
    body = {"name": f"PC {next(_names)}", "device_name": "Elgato 4K X", "device_index": 0,
            "profile": "balanced", "mode": "fountain", "bpc": 2, "fps": 60}
    body.update(overrides)
    status, created = api(server, "POST", "/api/sender-profiles", body)
    assert status == 201, created
    return created


def open_page(browser, server, pc_id):
    browser.set_window_size(1600, 1000)
    browser.get(f"{server}/settings/sender-pcs/{pc_id}")
    return WebDriverWait(browser, 10)


def js(browser, script):
    return browser.execute_script("return " + script)


def loaded(driver):
    return driver.execute_script("return document.body.dataset.state") in ("ready", "missing")


def test_shows_settings_and_best_settings(browser, server):
    pc = new_pc(server, tuned_at=1765000000, tuned_kbps=1234.5, tuning_json=TUNING)
    wait = open_page(browser, server, pc["id"])
    wait.until(loaded)
    assert js(browser, "document.getElementById('pcTitle').textContent") == pc["name"]
    assert js(browser, "document.getElementById('pcBpc').value") == "2"
    assert js(browser, "document.getElementById('pcFps').value") == "60"
    assert js(browser, "document.getElementById('pcRedundancy').value") == "50"
    assert js(browser, "document.getElementById('pcDevice').selectedOptions[0].textContent").startswith("Elgato 4K X")
    assert js(browser, "document.getElementById('bestRate').textContent") == "1.21 MB/s"
    assert js(browser, "document.querySelectorAll('#tuneTable tbody tr').length") == 3
    assert js(browser, "document.getElementById('tuneLink').getAttribute('href')") == f"/sender?pc={pc['id']}&tune=1"
    assert js(browser, "document.getElementById('trialLink').getAttribute('href')") == f"/sender?pc={pc['id']}&trial=1"
    assert js(browser, "document.querySelector('#sidebar a.active').getAttribute('href')") == "/settings"


def test_sender_codes_cover_every_verified_trial_in_measurement_order(browser, server):
    base = dict(ok=True, profile="hd1", bpc=5, fps=60, redundancy_pct=40, codec="zones", kbps=1024)
    rows = [
        dict(base, selected=True, aligned=True, interleave=2),
        dict(base, mixed=True),
        dict(base, codec="rs", interleave=4, rs_rows=16),
        dict(base, profile="hd2", bpc=4),
        dict(base, profile="hd4", bpc=4, codec="fountain"),
        dict(base, profile="balanced", bpc=2, codec="fountain", fps=30, redundancy_pct=15),
        dict(base, ok=False), dict(base, skipped=True), dict(base, probe=True),
        dict(base, redundancy_pct=None),
    ]
    pc = new_pc(server, tuned_at=1765000000, tuned_kbps=1024, tuning_json=rows)
    open_page(browser, server, pc["id"]).until(loaded)
    codes = js(browser, "Array.from(document.querySelectorAll('#tuneTable tbody tr'), r => r.cells[3].textContent)")
    assert codes[:5] == [preset["code"] for preset in pc["presets"]]
    assert codes == ["5-60-40-1-zai2", "5-60-40-1-zm", "5-60-40-1-ri4g16",
                     "4-60-40-2-z", "4-60-40-4", "2-30-15", "—", "—", "—", "—"]
    assert js(browser, "document.querySelector('#tuneTable .best .trial-code').textContent") == codes[0]
    assert len(browser.find_elements(By.CSS_SELECTOR, "#tuneTable button")) == 6
    path = f"/api/sender-profiles/{pc['id']}"
    browser.find_element(By.CSS_SELECTOR, "button[aria-label='Apply 2-30-15']").click()
    wait = WebDriverWait(browser, 8)
    wait.until(lambda d: "Applied 2-30-15" in d.find_element(By.ID, "calibrationStatus").text)
    saved = api(server, "GET", path)[1]
    assert (saved["profile"], saved["bpc"], saved["fps"], saved["redundancy_pct"]) == ("balanced", 2, 30, 15)
    assert saved["presets"] == pc["presets"] and saved["tuning_json"] == rows
    assert saved["device_name"] == pc["device_name"]
    browser.refresh()
    wait.until(loaded)
    assert js(browser, "document.querySelector('#tuneTable .current').parentNode.cells[3].textContent") == "2-30-15"
    from selenium.webdriver.support.ui import Select
    Select(browser.find_element(By.ID, "pcPreset")).select_by_value("0")
    browser.find_element(By.ID, "applyPreset").click()
    wait.until(lambda d: "Applied 5-60-40-1-zai2" in d.find_element(By.ID, "calibrationStatus").text)
    saved = api(server, "GET", path)[1]
    assert all(saved[k] == v for k, v in pc["presets"][0]["settings"].items())


def test_settings_calibrates_this_profile_and_handles_stop_and_completion(browser, server):
    pc = new_pc(server)
    wait = open_page(browser, server, pc["id"])
    wait.until(loaded)
    browser.execute_script("""
        const real = window.fetch;
        window.calls = [];
        window.fetch = (url, opts) => {
          if (!['/api/receive/start', '/api/receive/stop'].includes(url)) return real(url, opts);
          const body = JSON.parse(opts.body);
          window.calls.push(body);
          window.__status = {active:url.endsWith('start'), sender_profile_id:arguments[0],
                             calibrate_only:true, state:'waiting'};
          return Promise.resolve(new Response('{}'));
        };
    """, pc["id"])
    button = browser.find_element(By.ID, "pcCalibrate")
    wait.until(lambda d: button.is_enabled())
    button.click()
    wait.until(lambda d: button.text == "Stop calibration")
    assert js(browser, "calls[0]") == {
        "profile_id": pc["id"], "only_if_idle": True, "calibrate_only": True,
        "force_recalibration": True, "preflight": True,
    }
    assert not browser.find_element(By.ID, "pcSave").is_enabled()
    button.click()
    wait.until(lambda d: button.text == "Calibrate" and button.is_enabled())
    assert js(browser, "calls[1]") == {"calibration_profile_id": pc["id"]}
    button.click()
    wait.until(lambda d: button.text == "Stop calibration")
    browser.execute_script("""
        Object.assign(window.__status, {active:false, state:'calibrated', transfer_bpc:2, calibration_state:'saved'});
    """)
    wait.until(lambda d: "Calibrated at 2 bpc" in d.find_element(By.ID, "calibrationStatus").text)
    assert button.is_enabled() and button.text == "Calibrate"


def test_settings_distinguishes_offline_receiver_from_network_sender(browser, server):
    pc = new_pc(server)
    wait = open_page(browser, server, pc["id"])
    wait.until(loaded)
    start = browser.find_element(By.ID, "tuneReceiver")
    sender = browser.find_element(By.ID, "tuneLink")
    assert start.text == "Start on receiver" and sender.text == "Open on sender"
    assert sender.get_attribute("href") == f"{server}/sender?pc={pc['id']}&tune=1"
    browser.execute_script("""
        const real = window.fetch;
        window.calls = [];
        window.fetch = (url, opts) => {
          if (!['/api/receive/start', '/api/receive/stop'].includes(url)) return real(url, opts);
          const body = JSON.parse(opts.body);
          window.calls.push(body);
          const active = url.endsWith('start');
          window.__status = {active, sender_profile_id:arguments[0], offline_tune:true,
                             state:active ? 'waiting' : 'stopped'};
          return Promise.resolve(new Response(JSON.stringify({offline_tune:active})));
        };
    """, pc["id"])
    wait.until(lambda _: start.is_enabled())
    start.click()
    wait.until(lambda _: start.text == "Stop measurement")
    assert js(browser, "calls[0]") == {
        "profile_id": pc["id"], "only_if_idle": True, "offline_tune": True,
        "force_recalibration": True, "preflight": True,
    }
    assert browser.current_url == f"{server}/settings/sender-pcs/{pc['id']}"
    assert "sender.html" in browser.find_element(By.ID, "tuneHint").text
    assert sender.get_attribute("aria-disabled") == "true"
    assert not browser.find_element(By.ID, "pcCalibrate").is_enabled()
    start.click()
    wait.until(lambda _: start.text == "Start on receiver" and start.is_enabled())
    assert js(browser, "calls[1]") == {"tuning_profile_id": pc["id"]}
    start.click()
    wait.until(lambda _: start.text == "Stop measurement")
    browser.execute_script("Object.assign(__status,{state:'tuning',message:'Measuring 2/11'})")
    live = browser.find_element(By.ID, "liveStatus")
    wait.until(lambda _: "Measuring 2/11" in live.text)
    row = {"profile": "hd1", "codec": "zones", "bpc": 5, "fps": 60, "redundancy_pct": 40,
           "kbps": 2048, "aligned": True, "interleave": 2, "ok": True}
    api(server, "PUT", f"/api/sender-profiles/{pc['id']}",
        {"tuned_at": 1765000000, "tuned_kbps": 2048, "tuning_json": [row]})
    browser.execute_script("Object.assign(__status,{active:false,state:'tuned',best:arguments[0],profile_saved:true})", row)
    wait.until(lambda _: "Sender code 5-60-40-1-zai2" in live.text)
    wait.until(lambda d: d.find_element(By.CSS_SELECTOR, "#tuneTable .trial-code").text == "5-60-40-1-zai2")
    assert sender.get_attribute("aria-disabled") == "false"
    assert start.is_enabled()
    sender.click()
    wait.until(lambda d: d.current_url == f"{server}/sender?pc={pc['id']}&tune=1")
    frame = browser.find_element(By.ID, "sender-frame")
    assert frame.get_attribute("src") == f"{server}/sender/app?pc={pc['id']}&tune=1"


def test_full_mode_reports_estimates_and_opens_matching_sender(browser, server):
    from selenium.webdriver.support.ui import Select

    rows = [
        {"profile": "hd1", "codec": "zones", "bpc": 5, "fps": 60, "redundancy_pct": 35,
         "kbps": 77097.4, "estimated_kbps": 88958.5, "mixed": True, "aligned": True, "ok": True},
        {"profile": "hd1", "codec": "zones", "bpc": 5, "fps": 30, "redundancy_pct": 25,
         "kbps": 63810.9, "estimated_kbps": 89335.3, "aligned": True, "ok": True, "selected": True},
    ]
    pc = new_pc(server, tuned_at=1765000000, tuned_kbps=63810.9, tuning_json=rows)
    wait = open_page(browser, server, pc["id"])
    wait.until(loaded)
    first = browser.find_element(By.ID, "pcPreset").find_elements(By.TAG_NAME, "option")[1]
    assert "5-30-25-1-za" in first.text and "87.24 MiB/s" in first.text
    result = browser.find_element(By.CSS_SELECTOR, "#tuneTable .best td:nth-child(5)")
    assert "62.32 MiB/s" in result.text and "Est. 87.24 MiB/s" in result.text
    mode = Select(browser.find_element(By.ID, "tuneMode"))
    assert mode.first_selected_option.get_attribute("value") == "quick"
    mode.select_by_value("full")
    assert "Full in sender.html" in browser.find_element(By.ID, "tuneHint").text
    browser.find_element(By.ID, "tuneLink").click()
    try:
        browser.switch_to.frame("sender-frame")
        wait.until(lambda d: d.find_element(By.ID, "senderPcSelect").get_property("value") == str(pc["id"]))
        scope = browser.find_element(By.ID, "sweepRange")
        assert scope.is_displayed() and scope.get_property("value") == "full"
    finally:
        browser.switch_to.default_content()


def test_untuned_pc_has_no_table(browser, server):
    pc = new_pc(server)
    wait = open_page(browser, server, pc["id"])
    wait.until(loaded)
    assert js(browser, "document.getElementById('tuneTable').hidden") is True
    assert js(browser, "document.getElementById('bestMeta').textContent").strip()


def test_edit_saves_via_put(browser, server):
    pc = new_pc(server)
    wait = open_page(browser, server, pc["id"])
    wait.until(loaded)
    name = browser.find_element(By.ID, "pcName")
    name.clear()
    name.send_keys("Renamed PC")
    extra = browser.find_element(By.ID, "pcRedundancy")
    extra.clear()
    extra.send_keys("25")
    browser.execute_script("const s = document.getElementById('pcBpc'); s.value = '3';"
                           "s.dispatchEvent(new Event('change'));")
    browser.find_element(By.ID, "pcSave").click()
    wait.until(lambda d: api(server, "GET", f"/api/sender-profiles/{pc['id']}")[1]["bpc"] == 3)
    saved = api(server, "GET", f"/api/sender-profiles/{pc['id']}")[1]
    assert saved["name"] == "Renamed PC"
    assert saved["redundancy_pct"] == 25
    assert saved["device_name"] == "Elgato 4K X"
    wait.until(lambda d: js(d, "document.getElementById('pcTitle').textContent") == "Renamed PC")


def test_edit_error_is_shown(browser, server):
    taken = new_pc(server)
    pc = new_pc(server)
    wait = open_page(browser, server, pc["id"])
    wait.until(loaded)
    name = browser.find_element(By.ID, "pcName")
    name.clear()
    name.send_keys(taken["name"])
    browser.find_element(By.ID, "pcSave").click()
    wait.until(lambda d: "already exists" in js(d, "document.getElementById('pcFormStatus').textContent"))


def test_delete_confirms_and_returns_to_settings(browser, server):
    pc = new_pc(server)
    wait = open_page(browser, server, pc["id"])
    wait.until(loaded)
    browser.find_element(By.ID, "deleteBtn").click()
    wait.until(lambda d: d.current_url.endswith("/settings"))
    assert api(server, "GET", f"/api/sender-profiles/{pc['id']}")[0] == 404


def test_unknown_id_shows_not_found(browser, server):
    wait = open_page(browser, server, 99999)
    wait.until(loaded)
    assert js(browser, "document.getElementById('notFound').hidden") is False
    assert js(browser, "document.querySelector('#notFound a').getAttribute('href')") == "/settings"
    assert js(browser, "document.getElementById('pcForm').closest('[hidden]') !== null") is True


def test_name_is_text_not_html(browser, server):
    pc = new_pc(server, name="<b>x</b>")
    wait = open_page(browser, server, pc["id"])
    wait.until(loaded)
    assert js(browser, "document.getElementById('pcTitle').textContent") == "<b>x</b>"
    assert js(browser, "document.querySelectorAll('main b').length") == 0


def test_live_status_follows_this_pc_only(browser, server):
    pc = new_pc(server)
    other = new_pc(server)
    wait = open_page(browser, server, pc["id"])
    wait.until(loaded)
    live = "document.getElementById('liveStatus').textContent"
    browser.execute_script("window.__status = arguments[0]", {
        "active": True, "trial": True, "state": "receiving", "sender_profile_id": other["id"]})
    wait.until(lambda d: "another sender PC" in js(d, live))
    browser.execute_script("window.__status = arguments[0]", {
        "active": True, "trial": True, "state": "receiving", "transfer_bpc": 2,
        "sender_profile_id": pc["id"]})
    wait.until(lambda d: "Testing" in js(d, live))
    browser.execute_script("window.__status = arguments[0]", {
        "active": False, "trial": True, "state": "complete", "sha256_ok": True,
        "speed_kbps": 900, "sender_profile_id": pc["id"]})
    wait.until(lambda d: "900 KB/s" in js(d, live))


def test_new_measurement_reloads_best_settings(browser, server):
    pc = new_pc(server)
    wait = open_page(browser, server, pc["id"])
    wait.until(loaded)
    browser.execute_script("window.__status = arguments[0]", {
        "active": True, "trial": True, "state": "receiving", "sender_profile_id": pc["id"]})
    wait.until(lambda d: "Testing" in js(d, "document.getElementById('liveStatus').textContent"))
    # Real order: the receiver finishes first, the sender saves its result later.
    browser.execute_script("window.__status = arguments[0]", {
        "active": False, "trial": True, "state": "complete", "sha256_ok": True,
        "speed_kbps": 2048, "sender_profile_id": pc["id"]})
    wait.until(lambda d: "Last test" in js(d, "document.getElementById('liveStatus').textContent"))
    import time
    time.sleep(3.5)  # a couple of polls after the run ended
    api(server, "PUT", f"/api/sender-profiles/{pc['id']}",
        {"tuned_at": 1765000000, "tuned_kbps": 2048, "tuning_json": TUNING})
    wait.until(lambda d: js(d, "document.getElementById('bestRate').textContent") == "2.00 MB/s")


def test_pc_deleted_elsewhere_shows_not_found(browser, server):
    pc = new_pc(server)
    wait = open_page(browser, server, pc["id"])
    wait.until(loaded)
    api(server, "DELETE", f"/api/sender-profiles/{pc['id']}")
    wait.until(lambda d: js(d, "document.getElementById('notFound').hidden") is False)


def test_mobile_375_has_no_horizontal_scroll(browser, server):
    pc = new_pc(server, tuned_at=1765000000, tuned_kbps=1234.5, tuning_json=TUNING)
    browser.set_window_size(375, 812)
    browser.get(f"{server}/settings/sender-pcs/{pc['id']}")
    WebDriverWait(browser, 10).until(loaded)
    assert js(browser, "document.documentElement.scrollWidth <= window.innerWidth") is True
    assert js(browser, "[...document.querySelectorAll('main *')].every(e => e.getBoundingClientRect().right <= window.innerWidth + 0.5)") is True
    browser.set_window_size(1600, 1000)


def test_settings_rows_link_to_the_detail_page(browser, server):
    pc = new_pc(server)
    browser.set_window_size(1600, 1000)
    browser.get(f"{server}/settings")
    WebDriverWait(browser, 10).until(
        lambda d: js(d, "document.querySelectorAll('#senderProfileList .profile-item').length") > 0)
    href = js(browser, f"""[...document.querySelectorAll('#senderProfileList a.profile-item')]
      .map(a => a.getAttribute('href')).find(h => h === '/settings/sender-pcs/{pc['id']}') || null""")
    assert href == f"/settings/sender-pcs/{pc['id']}"
    assert js(browser, "document.querySelectorAll('#senderProfileList [data-edit], #senderProfileList [data-delete]').length") == 0
    browser.find_element(By.CSS_SELECTOR, f"a[href='/settings/sender-pcs/{pc['id']}']").click()
    WebDriverWait(browser, 10).until(lambda d: d.current_url.endswith(f"/settings/sender-pcs/{pc['id']}"))
    WebDriverWait(browser, 10).until(loaded)


def test_settings_add_form_still_creates(browser, server):
    browser.set_window_size(1600, 1000)
    browser.get(f"{server}/settings")
    WebDriverWait(browser, 10).until(lambda d: js(d, "!!document.querySelector('#senderProfileList ul, #senderProfileList .profile-empty')"))
    browser.find_element(By.ID, "addSenderProfileBtn").click()
    for field, expected in (("defaultProfile", "hd1"), ("defaultBpc", "5"), ("pfProfile", "hd1"), ("pfBpc", "5")):
        assert browser.find_element(By.ID, field).get_attribute("value") == expected
    browser.find_element(By.ID, "pfName").send_keys("Created from Settings")
    browser.find_element(By.ID, "pfSave").click()
    WebDriverWait(browser, 10).until(lambda d: "Created from Settings" in js(d, "document.getElementById('senderProfileList').textContent"))


@pytest.mark.parametrize("measured", [False, True])
def test_speed_only_in_settings_and_receiver(browser, server, measured):
    pc = new_pc(server, **({"tuned_at": 1765000000, "tuned_kbps": 1280} if measured else {}))
    pc_id = pc["id"]
    expected = "1.25 MB/s" if measured else ""
    wait = WebDriverWait(browser, 10)
    browser.get(f"{server}/settings")
    row = wait.until(lambda d: d.find_element(By.CSS_SELECTOR, f"a[href='/settings/sender-pcs/{pc_id}']"))
    assert [el.text for el in row.find_elements(By.CSS_SELECTOR, ".profile-tuned")] == (
        [expected] if measured else []
    )
    api(server, "POST", f"/api/sender-profiles/{pc_id}/activate", {"id": pc_id})
    browser.get(f"{server}/")
    browser.execute_script("window.__status.active_profile_id = arguments[0]", pc_id)
    wait.until(lambda d: d.find_element(By.ID, "senderProfileSelect").get_attribute("value") == str(pc_id))
    hint = browser.find_element(By.ID, "senderProfileTuned")
    assert hint.get_attribute("textContent") == expected
    assert hint.get_property("hidden") is not measured


def test_restore_recommended_settings_preserves_saved_pc(browser, server):
    from selenium.webdriver.support.ui import Select

    pc = new_pc(server)
    browser.get(f"{server}/settings")
    wait = WebDriverWait(browser, 10)
    browser.execute_script("""
        localStorage.setItem("hdmi_transfer_settings", JSON.stringify({
          defaultProfile: "balanced", defaultBpc: 2, defaultMode: "sequential",
          defaultPreviewQuality: 75, idlePreviewEnabled: false
        }));
    """)
    browser.refresh()
    browser.find_element(By.CSS_SELECTOR, ".defaults-group summary").click()
    wait.until(lambda d: d.find_element(By.ID, "defaultDevice").is_enabled())
    assert browser.find_element(By.ID, "defaultBpc").get_attribute("value") == "2"
    browser.find_element(By.ID, "useRecommended").click()
    browser.find_element(By.ID, "saveBtn").click()
    browser.refresh()
    for field, expected in (("defaultProfile", "hd1"), ("defaultBpc", "5"), ("defaultMode", "fountain"),
                            ("defaultPreviewQuality", "75")):
        assert browser.find_element(By.ID, field).get_attribute("value") == expected

    path = f"/api/sender-profiles/{pc['id']}"
    api(server, "POST", path + "/activate", {"id": pc["id"]})
    browser.get(server + "/")
    browser.execute_script("window.__status.active_profile_id = arguments[0]", pc["id"])
    wait.until(lambda d: d.find_element(By.ID, "senderProfileSelect").get_attribute("value") == str(pc["id"]))
    assert browser.find_element(By.ID, "bpcSelect").get_attribute("value") == "2"
    Select(browser.find_element(By.ID, "senderProfileSelect")).select_by_value("")
    wait.until(lambda d: d.find_element(By.ID, "bpcSelect").get_attribute("value") == "5")
    assert browser.find_element(By.ID, "profileSelect").get_attribute("value") == "hd1"
    assert api(server, "GET", path)[1]["bpc"] == 2
    browser.execute_script("localStorage.removeItem('hdmi_transfer_settings')")


def test_profile_keeps_manual_hdmi_resume_by_default(browser, server, tmp_path):
    pc = new_pc(server)
    browser.get(f"{server}/sender/app?pc={pc['id']}&segmentSize=65536")
    wait = WebDriverWait(browser, 10)
    wait.until(lambda d: d.find_element(By.ID, "senderPcSelect").get_attribute("value") == str(pc["id"]))
    payload = tmp_path / "resume.bin"
    payload.write_bytes(bytes(140000))
    browser.find_element(By.ID, "fileInput").send_keys(str(payload))
    field = wait.until(lambda d: d.find_element(By.ID, "startSegment"))
    wait.until(lambda _: field.is_displayed())
    assert field.get_attribute("max") == "3"
    assert not browser.find_elements(By.ID, "linkReceiver")
    field.clear()
    field.send_keys("2")
    assert browser.find_element(By.ID, "startBtn").text == "Resume transmission"


def test_ranked_configs_restore_every_transport_field(browser, server):
    from selenium.webdriver.support.ui import Select

    rows = [{"ok": True, "profile": "hd1", "bpc": 5, "fps": n, "redundancy_pct": 25,
                 "codec": "zones", "aligned": True, "mixed": n == 60, "interleave": 2,
                 "kbps": n * 1000} for n in (30, 60)]
    pc = new_pc(server, tuned_at=1765000000, tuned_kbps=60000, tuning_json=rows)
    wait = open_page(browser, server, pc["id"])
    wait.until(loaded)
    Select(browser.find_element(By.ID, "pcPreset")).select_by_value("0")
    assert js(browser, "document.getElementById('pcMixed').value") == "1"
    assert js(browser, "document.getElementById('pcGpu').disabled")
    browser.find_element(By.ID, "pcSave").click()
    path = f"/api/sender-profiles/{pc['id']}"
    wait.until(lambda _: api(server, "GET", path)[1]["rgb545"])
    browser.get(f"{server}/sender/app?pc={pc['id']}")
    wait.until(lambda d: d.find_element(By.ID, "transferPreset").is_displayed())
    Select(browser.find_element(By.ID, "transferPreset")).select_by_value("1")
    wait.until(lambda _: api(server, "GET", path)[1]["fps"] == 30)
    saved = api(server, "GET", path)[1]
    assert all(saved[k] == v for k, v in pc["presets"][1]["settings"].items())
    api(server, "POST", path + "/activate", {"id": pc["id"]})
    browser.get(server + "/")
    browser.execute_script("window.__status.active_profile_id = arguments[0]", pc["id"])
    wait.until(lambda d: d.find_element(By.ID, "presetSelect").is_displayed())
    Select(browser.find_element(By.ID, "presetSelect")).select_by_value("0")
    wait.until(lambda _: api(server, "GET", path)[1]["fps"] == 60)
    wait.until(lambda d: "5-60-25-1-zami2" in d.find_element(By.ID, "offlineTuneResult").text)
