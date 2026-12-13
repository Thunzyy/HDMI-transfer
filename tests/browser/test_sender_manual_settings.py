"""Manual overrides on the standalone sender and the receiver's Send page."""
from pathlib import Path

import pytest
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import Select, WebDriverWait

from tests.browser import test_sender_pc_page as pc_page

pytestmark = pytest.mark.browser
STANDALONE = (Path(__file__).resolve().parents[2] / "sender.html").as_uri()
browser = pc_page.browser
server = pc_page.server


def control(driver, name):
    return driver.find_element(By.ID, name)


def test_display_setup_on_startup_switch_reload_and_manual_override(browser):
    browser.get(STANDALONE)
    browser.execute_script("localStorage.clear()")
    # 1536 CSS pixels at 125% map to a native 1920 px raster.
    injected = browser.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": """
        window.displayMetrics = [1536, 864, 1.25, 60];
        Object.defineProperty(screen, 'width', {get: () => displayMetrics[0]});
        Object.defineProperty(screen, 'height', {get: () => displayMetrics[1]});
        Object.defineProperty(window, 'devicePixelRatio', {get: () => displayMetrics[2]});
        const raf = window.requestAnimationFrame.bind(window);
        let t = 0;
        window.requestAnimationFrame = f => raf(() => f(t += 1000 / displayMetrics[3]));
        window.requests = [];
        window.fetch = url => { window.requests.push(String(url)); throw Error("offline"); };
    """})
    try:
        browser.refresh()
        wait = WebDriverWait(browser, 8)

        def values():
            return browser.execute_script("""
                return ['displaySetup','profileSelect','blockSizeSelect','bpcSelect','manualFpsInput',
                        'fountainRedundancyInput','codecSelect','interleave'].map(id=>document.getElementById(id).value);
            """)

        wait.until(lambda d: "60 Hz" in control(d, "displaySummary").text)
        assert values() == ["auto", "hd1", "1", "5", "60", "40", "zones", "2"]
        assert control(browser, "alignSegments").is_selected()
        browser.execute_script("displayMetrics=[3840,2160,1,30]; dispatchEvent(new Event('resize'))")
        wait.until(lambda d: "30 Hz" in control(d, "displaySummary").text)
        assert values() == ["auto", "balanced", "8", "2", "30", "50", "fountain", "1"]
        cache = browser.execute_script("return JSON.parse(localStorage.getItem('hdmi_transfer_display_v1'))")
        assert [row["settings"]["profile"] for row in cache] == ["balanced", "hd1"]
        browser.refresh()
        assert values() == ["auto", "hd1", "1", "5", "60", "40", "zones", "2"]
        Select(control(browser, "bpcSelect")).select_by_value("4")
        browser.refresh()
        wait.until(lambda d: "60 Hz" in control(d, "statMonitor").get_attribute("textContent"))
        assert values()[0:4] == ["manual", "hd1", "1", "4"]
        Select(control(browser, "displaySetup")).select_by_value("auto")
        assert values()[3] == "5"
        assert browser.execute_script("return window.requests") == []
        assert control(browser, "tuneBtn").text == "Find best settings"
    finally:
        browser.execute_cdp_cmd("Page.removeScriptToEvaluateOnNewDocument", injected)
        browser.execute_script("localStorage.clear()")


def test_existing_pc_opts_into_auto_without_recording_a_benchmark(browser, server):
    pc = pc_page.new_pc(server, profile="hd4", bpc=3, fps=30)
    url = f"{server}/sender?pc={pc['id']}"
    wait = open_sender(browser, url, pc["id"])
    assert control(browser, "displaySetup").get_property("value") == "manual"
    assert control(browser, "profileSelect").get_property("value") == "hd4"
    Select(control(browser, "displaySetup")).select_by_value("auto")
    wait.until(lambda d: "Hz" in control(d, "displaySummary").text)
    profile = control(browser, "profileSelect").get_property("value")
    path = f"/api/sender-profiles/{pc['id']}"
    wait.until(lambda _: pc_page.api(server, "GET", path)[1]["profile"] == profile)
    saved = pc_page.api(server, "GET", path)[1]
    assert saved["presets"] == [] and saved["tuned_at"] is None
    open_sender(browser, url, pc["id"])
    assert control(browser, "displaySetup").get_property("value") == "auto"
    pc_page.api(server, "PUT", path, {"profile": "hd6", "bpc": 3})
    open_sender(browser, url, pc["id"])
    assert control(browser, "displaySetup").get_property("value") == "manual"
    assert control(browser, "profileSelect").get_property("value") == "hd6"


def open_sender(driver, url, pc_id=None):
    driver.get(url)
    wait = WebDriverWait(driver, 10)
    if url.startswith("http"):
        driver.switch_to.frame("sender-frame")
        wait.until(lambda d: control(d, "senderPcSelect").is_displayed())
        if pc_id is not None:
            wait.until(lambda d: control(d, "senderPcSelect").get_property("value") == str(pc_id))
    return wait


def apply_code(driver):
    driver.find_element(By.CSS_SELECTOR, "#tuningCodeDetails summary").click()
    control(driver, "tuningCode").send_keys("3-30-20-4", Keys.ENTER)
    assert control(driver, "profileSelect").get_property("value") == "hd4"


def set_number(driver, name, value):
    field = control(driver, name)
    assert field.is_displayed() and field.is_enabled()
    field.send_keys(Keys.CONTROL, "a", Keys.NULL, str(value), Keys.TAB)


@pytest.mark.parametrize("hosted", [False, True], ids=["standalone", "sender-pc"])
def test_manual_overrides_survive_reload_and_drive_transmission(browser, server, tmp_path, hosted):
    pc_id = None
    url = STANDALONE + "?debugTitle=1"
    if hosted:
        pc = pc_page.new_pc(server, profile="hd4", bpc=3, fps=30, redundancy_pct=20)
        pc_id = pc["id"]
        url = f"{server}/sender?pc={pc_id}&debugTitle=1"
    wait = open_sender(browser, url, pc_id)
    if not hosted:
        apply_code(browser)
    Select(control(browser, "bpcSelect")).select_by_value("5")
    set_number(browser, "fountainRedundancyInput", 85)
    control(browser, "advToggle").click()
    set_number(browser, "manualFpsInput", 24)
    if hosted:
        # A later grid-only change must be saved independently of this edit.
        wait.until(lambda _: pc_page.api(server, "GET", f"/api/sender-profiles/{pc_id}")[1]["fps"] == 24)
    Select(control(browser, "blockSizeSelect")).select_by_value("2")
    assert control(browser, "profileSelect").get_property("value") == "hd2"
    if hosted:
        wait.until(lambda _: pc_page.api(server, "GET", f"/api/sender-profiles/{pc_id}")[1]["profile"] == "hd2")
        browser.execute_script("localStorage.clear()")
    wait = open_sender(browser, url, pc_id)
    expected = {"profileSelect": "hd2", "blockSizeSelect": "2", "bpcSelect": "5",
                "fpsModeSelect": "manual", "manualFpsInput": "24", "fountainRedundancyInput": "85"}
    for name, value in expected.items():
        assert control(browser, name).get_property("value") == value
    assert control(browser, "statGrid").text == "960 × 540"

    # At 2 px, 1.8 MB needs two source frames at 5 bpc and three at 4 bpc.
    payload = tmp_path / "clip.bin"
    payload.write_bytes(bytes(1_800_000))
    browser.execute_script("document.documentElement.requestFullscreen = () => Promise.resolve()")
    control(browser, "fileInput").send_keys(str(payload))
    wait.until(lambda d: control(d, "startBtn").is_enabled())
    control(browser, "startBtn").click()
    try:
        wait.until(lambda d: control(d, "statusLabel").get_property("textContent").endswith("Press Enter"))
        browser.find_element(By.TAG_NAME, "body").send_keys(Keys.ENTER)
        segment = wait.until(lambda d: d.execute_script("return window.__senderDebug().seg"))
        assert segment["target"] == 4
        assert control(browser, "headerK").get_property("textContent") == "2"
        assert control(browser, "headerFps").get_property("textContent") == "24"
    finally:
        browser.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)


def test_new_sender_pc_keeps_manual_fps(browser, server):
    wait = open_sender(browser, server + "/sender")
    # The fixture has a fake capture card. Route absolute device URLs to it too.
    browser.execute_script("""
        const request = window.fetch;
        window.fetch = (url, init) => request(String(url).replace(location.origin, ""), init);
    """)
    select = Select(control(browser, "senderPcSelect"))
    select.select_by_value("")
    apply_code(browser)
    Select(control(browser, "bpcSelect")).select_by_value("4")
    control(browser, "advToggle").click()
    set_number(browser, "manualFpsInput", 24)
    select.select_by_value("__new")
    control(browser, "newPcName").send_keys("HDMI laptop", Keys.ENTER)
    wait.until(lambda d: control(d, "newPcForm").get_property("hidden"))
    pc_id = control(browser, "senderPcSelect").get_property("value")
    status, saved = pc_page.api(server, "GET", f"/api/sender-profiles/{pc_id}")
    assert status == 200 and saved["fps"] == 24 and saved["bpc"] == 4
    assert control(browser, "fpsModeSelect").get_property("value") == "manual"


def test_resolution_only_edit_persists_matching_receiver_profile(browser, server):
    pc = pc_page.new_pc(server, profile="balanced", fps=30)
    wait = open_sender(browser, f"{server}/sender?pc={pc['id']}", pc["id"])
    control(browser, "advToggle").click()
    Select(control(browser, "resolutionSelect")).select_by_value("3840x2160")
    assert control(browser, "profileSelect").get_property("value") == "quality"
    wait.until(lambda _: pc_page.api(server, "GET", f"/api/sender-profiles/{pc['id']}")[1]["profile"] == "quality")


@pytest.mark.parametrize("hosted", [False, True], ids=["standalone", "sender-pc"])
def test_dense_error_correction_persists_per_sender(browser, server, hosted):
    pc_id = None
    url = STANDALONE
    if hosted:
        pc_id = pc_page.new_pc(server, profile="hd1", bpc=5, fps=30, redundancy_pct=35)["id"]
        url = f"{server}/sender?pc={pc_id}"
    wait = open_sender(browser, url, pc_id)
    if not hosted:
        browser.find_element(By.CSS_SELECTOR, "#tuningCodeDetails summary").click()
        control(browser, "tuningCode").send_keys("5-30-25-1-zmi2", Keys.ENTER)
        assert control(browser, "interleave").get_property("value") == "2"
        assert control(browser, "rgb545").is_selected()
        assert control(browser, "codecSelect").get_property("value") == "zones"
    control(browser, "advToggle").click()
    Select(control(browser, "codecSelect")).select_by_value("rs")
    Select(control(browser, "interleave")).select_by_value("4")
    control(browser, "alignSegments").click()
    if not hosted:
        assert not control(browser, "gpuRender").is_displayed()
        control(browser, "rgb545").click()
    control(browser, "gpuRender").click()
    control(browser, "rgb545").click()
    assert not control(browser, "gpuRender").is_displayed()
    Select(control(browser, "rsRows")).select_by_value("16")
    assert not control(browser, "alignSegments").is_displayed()
    if hosted:
        def saved(_):
            pc = pc_page.api(server, "GET", f"/api/sender-profiles/{pc_id}")[1]
            return pc["codec"] == "rs" and pc["align_segments"] and pc["gpu"] and pc["rgb545"] and pc["interleave"] == 4 and pc["rs_rows"] == 16
        wait.until(saved)
        browser.execute_script("localStorage.clear()")
    open_sender(browser, url, pc_id)
    assert control(browser, "rsRows").get_property("value") == "16"
    assert control(browser, "interleave").get_property("value") == "4"
    assert control(browser, "codecSelect").get_property("value") == "rs"
    assert control(browser, "alignSegments").is_selected()
    assert control(browser, "gpuRender").is_selected()
    assert control(browser, "rgb545").is_selected()
    control(browser, "advToggle").click()
    Select(control(browser, "blockSizeSelect")).select_by_value("4")
    for field in ("codecSelect", "alignSegments", "gpuRender", "rgb545", "rsRows", "interleave"):
        assert not control(browser, field).is_displayed()
