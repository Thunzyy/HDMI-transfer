"""Receiver layout: centered brand, collapse buttons in the side panels, help bubbles
that are never clipped, no visible side scrollbars, and the completed-transfer line."""
from __future__ import annotations

from pathlib import Path

import pytest
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

from tests.browser import test_receiver_segments as segments
from tests.browser.test_receiver_segments import _emit, _open, _wait_stream

browser = segments.browser
server = segments.server

pytestmark = pytest.mark.browser

NO_PARTIALS = {"GET /api/receive/transfers": {"body": []}}


def _open_receiver(browser, server):
    _open(browser, server + "/", NO_PARTIALS)
    browser.execute_script("localStorage.removeItem('hdmi_transfer_receive_layout')")
    _open(browser, server + "/", NO_PARTIALS)
    _wait_stream(browser)


@pytest.mark.parametrize("page", ["/", "/history", "/settings", "/sender", "/sender/test", "/settings/sender-pcs/1"])
def test_brand_is_centered_in_the_header(browser, server, page):
    _open(browser, server + page, NO_PARTIALS)
    brand, header = browser.execute_script("""
        const b = document.querySelector('#header .h-brand').getBoundingClientRect();
        const h = document.getElementById('header').getBoundingClientRect();
        return [b.left + b.width / 2, h.left + h.width / 2];
    """)
    assert abs(brand - header) <= 2
    assert browser.execute_script("""
        return getComputedStyle(document.querySelector('#header')).backgroundColor
            === getComputedStyle(document.body).backgroundColor;
    """)
    assert browser.execute_script("return getComputedStyle(document.querySelector('#header')).borderBottomWidth") == "0px"
    if page.startswith("/settings"):
        assert browser.execute_script(
            "return getComputedStyle(document.querySelector('.center-top')).borderBottomWidth"
        ) == "0px"
    assert browser.find_element(By.CSS_SELECTOR, "#header .h-brand").text == "HDMI Transfer"


def test_collapse_buttons_live_in_the_side_panels(browser, server):
    _open_receiver(browser, server)
    assert browser.find_elements(By.CSS_SELECTOR, "#header .icon-btn") == []
    left = browser.find_element(By.ID, "toggleLeftPanel")
    right = browser.find_element(By.ID, "toggleRightPanel")
    assert browser.execute_script("return arguments[0].closest('#sidebar') !== null", left)
    assert browser.execute_script("return arguments[0].closest('#panel') !== null", right)

    browser.execute_script("""
        window.__toggleClicks = [];
        for (const id of ['toggleLeftPanel', 'toggleRightPanel'])
          document.getElementById(id).addEventListener('click', () => window.__toggleClicks.push(id), true);
    """)

    def state(panel_id):
        return browser.execute_script("""
            const el = document.getElementById(arguments[0]);
            return {width: el.offsetWidth, css: getComputedStyle(el).width, body: document.body.className,
                    clicks: window.__toggleClicks, viewport: [innerWidth, innerHeight],
                    stored: localStorage.getItem('hdmi_transfer_receive_layout')};
        """, panel_id)

    def toggle(button, panel_id, collapsed):
        button.click()
        WebDriverWait(browser, 5).until(
            lambda d: button.get_attribute("aria-expanded") == str(not collapsed).lower(),
            message=f"{button.get_attribute('id')} did not toggle: {state(panel_id)}",
        )
        WebDriverWait(browser, 5).until(
            lambda d: (state(panel_id)["width"] <= 64) == collapsed,
            message=f"{panel_id} width wrong: {state(panel_id)}",
        )

    def assert_panel_headers():
        assert browser.execute_script("""
            const rect = sel => document.querySelector(sel).getBoundingClientRect();
            const left = rect('#toggleLeftPanel'), right = rect('#toggleRightPanel');
            const pill = rect('.h-pill');
            return left.top === right.top && rect('#panel').top === 0 && rect('#sidebar').top === 0
                && (pill.right <= right.left || right.right <= pill.left)
                && document.elementFromPoint(pill.left + 5, pill.top + 10).closest('.h-pill') !== null
                && [...document.querySelectorAll('.sidebar-head')].every(head =>
                    getComputedStyle(head).borderBottomWidth === '1px');
        """)

    assert_panel_headers()
    # Collapsed panels stay as rails that keep their button, so they can be reopened.
    toggle(left, "sidebar", True)
    toggle(right, "panel", True)
    assert_panel_headers()
    assert left.is_displayed() and right.is_displayed()
    assert not browser.find_element(By.ID, "senderProfileSelect").is_displayed()
    toggle(left, "sidebar", False)
    toggle(right, "panel", False)
    assert browser.find_element(By.ID, "senderProfileSelect").is_displayed()


def test_help_bubble_is_fully_visible_over_the_page(browser, server):
    _open_receiver(browser, server)
    tip = browser.find_element(By.CSS_SELECTOR, "#sidebar .help-tip")
    ActionChains(browser).move_to_element(tip).perform()
    bubble = tip.find_element(By.CSS_SELECTOR, ".help-bubble")
    WebDriverWait(browser, 3).until(lambda d: float(bubble.value_of_css_property("opacity")) > 0.9)
    inside, on_top = browser.execute_script("""
        const r = arguments[0].getBoundingClientRect();
        const inside = r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight;
        // Not clipped by the sidebar: the far right edge of the bubble is still the bubble.
        arguments[0].style.pointerEvents = "auto";  // hit testing skips pointer-events:none
        const hit = document.elementFromPoint(r.right - 4, r.top + r.height / 2);
        arguments[0].style.pointerEvents = "";
        return [inside, arguments[0].contains(hit)];
    """, bubble)
    assert inside and on_top


def test_side_panels_have_no_visible_scrollbars(browser, server):
    _open_receiver(browser, server)
    for panel in ("sidebar", "panel"):
        width, overflow_x = browser.execute_script("""
            const el = document.getElementById(arguments[0]);
            return [getComputedStyle(el).scrollbarWidth, el.scrollWidth - el.clientWidth];
        """, panel)
        assert width == "none"
        assert overflow_x <= 0


def test_complete_line_shows_status_file_link_size_and_duration(browser, server):
    _open_receiver(browser, server)
    _emit(browser, "complete", {
        "protocol": "fountain", "filename": "report.pdf", "size": 3 * 1024 * 1024,
        "sha256_available": True, "sha256_ok": True, "duration_s": 44.43, "speed_mbps": 7.0,
        "download_url": "/api/receive/download/report.pdf",
    })
    status = browser.find_element(By.CSS_SELECTOR, "#transferBar .tb-status")
    assert status.text == "Complete"
    assert "ok" in status.get_attribute("class").split()
    link = browser.find_element(By.CSS_SELECTOR, "#transferBar a.tb-file")
    assert link.text == "report.pdf"
    assert link.get_attribute("href").endswith("/api/receive/download/report.pdf")
    assert link.find_elements(By.TAG_NAME, "svg")
    meta = browser.find_element(By.CSS_SELECTOR, "#transferBar .tb-meta").text
    assert meta == "3.00 MB · 44 s"
    assert not browser.find_element(By.CSS_SELECTOR, "#transferBar .tb-eta").is_displayed()
    assert "ETA" not in browser.find_element(By.ID, "transferBar").text


def test_complete_folder_line_has_no_download_link(browser, server):
    _open_receiver(browser, server)
    _emit(browser, "complete", {
        "segmented": True, "protocol": "segmented", "filename": "photos", "size": 101 * 1024 * 1024,
        "sha256_ok": True, "is_folder": True, "file_count": 3, "duration_s": 125, "speed_mbps": 7.0,
    })
    assert browser.find_element(By.CSS_SELECTOR, "#transferBar .tb-status").text == "Complete"
    assert browser.find_elements(By.CSS_SELECTOR, "#transferBar a.tb-file") == []
    assert browser.find_element(By.CSS_SELECTOR, "#transferBar .tb-file").text == "photos"
    assert browser.find_element(By.CSS_SELECTOR, "#transferBar .tb-meta").text == "101.00 MB · 2 min 05 s"


def test_info_panel_uses_plain_labels(browser, server):
    _open_receiver(browser, server)
    _emit(browser, "complete", {
        "protocol": "fountain", "filename": "report.pdf", "size": 3 * 1024 * 1024,
        "sha256_available": True, "sha256_ok": True, "duration_s": 44.43, "speed_mbps": 7.0,
        "total_chunks": 4, "chunks_decoded": 4, "droplets_received": 5, "unique_droplets_received": 5,
        "download_url": "/api/receive/download/report.pdf",
    })
    panel = browser.find_element(By.ID, "panel").text
    for jargon in ("Solved:", "Needed(min)", "Rx(valid)", "Rx(unique)", "Target(sender)", "0j "):
        assert jargon not in panel
    assert browser.find_element(By.ID, "metricDuration").text == "44 s"
    assert browser.find_element(By.ID, "metricSpeed").text == "854.5 KB/s"
    assert not browser.find_element(By.ID, "metricEtaRow").is_displayed()


def test_block_grid_has_one_cell_per_block_when_few(browser, server):
    _open_receiver(browser, server)
    _emit(browser, "complete", {
        "protocol": "fountain", "filename": "a.bin", "size": 10, "sha256_available": True,
        "sha256_ok": True, "duration_s": 1, "speed_mbps": 1, "total_chunks": 4, "chunks_decoded": 4,
    })
    assert len(browser.find_elements(By.CSS_SELECTOR, "#fountainGrid .fblock")) == 4
    assert len(browser.find_elements(By.CSS_SELECTOR, "#fountainGrid .fblock.decoded")) == 4


def test_device_detection_failure_reads_clearly(browser, server):
    # The test server runs without a capture runtime, so /api/devices fails.
    _open_receiver(browser, server)
    WebDriverWait(browser, 5).until(
        lambda d: d.find_element(By.ID, "statusMsg").text.startswith("Device detection failed"))
    text = browser.find_element(By.ID, "statusMsg").text
    assert "Unexpected token" not in text and "doctype" not in text.lower()


def test_info_panel_file_card_and_icons(browser, server):
    _open_receiver(browser, server)
    for section in browser.find_elements(By.CSS_SELECTOR, "#panel .panel-title .p-title"):
        assert section.find_elements(By.CSS_SELECTOR, "svg.p-ico")
    _emit(browser, "complete", {
        "segmented": True, "protocol": "segmented", "filename": "photos", "size": 2048,
        "sha256_ok": True, "is_folder": True, "file_count": 3, "duration_s": 5, "speed_mbps": 1,
    })
    assert browser.find_element(By.ID, "metricName").text == "photos"
    assert browser.find_element(By.ID, "metricSize").text == "2.0 KB · 3 files"
    assert "M3 7a2" in browser.find_element(By.ID, "fileIcon").get_attribute("innerHTML")  # folder glyph
    for row in browser.find_elements(By.CSS_SELECTOR, "#panel .metric-row .m-label"):
        if row.is_displayed():
            assert row.find_elements(By.TAG_NAME, "svg")


def test_segmented_panel_names_the_file_while_receiving_and_keeps_segment_counts(browser, server):
    _open_receiver(browser, server)
    summary = {"protocol": "segmented", "transfer_id": "a5e56f6d8a6c2b97", "name": "movie.mkv",
               "total_size": 2 * 1024 * 1024, "segment_count": 4, "segments_done": 1, "next_missing_segment": 1}
    _emit(browser, "progress", {**summary, "decoded_indices": [0], "total_chunks": 4,
                                "current_segment": 1, "current_segment_percent": 10, "percent": 30})
    assert browser.find_element(By.ID, "metricName").text == "movie.mkv"
    assert browser.find_element(By.ID, "metricSize").text == "2.00 MB"
    _emit(browser, "complete", {"segmented": True, "protocol": "segmented", "filename": "movie.mkv",
                                "size": 2 * 1024 * 1024, "sha256_ok": True, "segment_count": 4,
                                "duration_s": 3, "speed_mbps": 1})
    assert browser.find_element(By.ID, "fountainRcvd").text == "Done 4 / 4"
    assert "Decoded" not in browser.find_element(By.ID, "panel").text


def test_sidebar_follows_header_across_tabs(browser, server):
    _open_receiver(browser, server)
    browser.execute_script("localStorage.removeItem('hdmi_transfer_sidebar_collapsed')")
    for page in ["/", "/sender", "/history", "/settings", "/settings/sender-pcs/1", "/sender/test"]:
        _open(browser, server + page, NO_PARTIALS)
        button = browser.find_element(By.CSS_SELECTOR, "#sidebar #toggleLeftPanel")
        assert button.get_attribute("aria-expanded") == ("true" if page == "/" else "false")
        if page != "/":
            button.click()
        for width in (232, 52):
            WebDriverWait(browser, 5).until(lambda d, expected=width: d.execute_script("""
                const rect = selector => document.querySelector(selector).getBoundingClientRect();
                const b = rect('#toggleLeftPanel'), h = rect('#header'), s = rect('#sidebar');
                return s.width === arguments[0] && b.left >= s.left && b.right <= s.right
                    && b.top >= s.top && Math.abs(b.top + b.height/2 - h.top - h.height/2) < 1;
            """, expected), message=f"{page} sidebar width {width}")
            if width == 232:
                button.click()
    original = browser.get_window_size()
    try:
        browser.set_window_size(600, 800)
        WebDriverWait(browser, 5).until(lambda _: not button.is_displayed())
        assert browser.find_element(By.CSS_SELECTOR, "#sidebar .nav a").text == "Receive"
    finally:
        browser.set_window_size(original["width"], original["height"])
        browser.execute_script("localStorage.removeItem('hdmi_transfer_sidebar_collapsed')")


@pytest.mark.parametrize("embedded", [True, False])
def test_sender_settings_collapse_and_reopen(browser, server, embedded):
    url = server + "/sender" if embedded else (Path(__file__).resolve().parents[2] / "sender.html").as_uri()
    browser.get(url)
    original = browser.get_window_size()

    def toggle():
        return browser.find_element(By.ID, "toggleSenderPanel")

    def width():
        return browser.execute_script("""
            const doc = document.querySelector('#sender-frame')?.contentDocument || document;
            return doc.querySelector('#side').offsetWidth;
        """)

    try:
        assert width() == 296
        assert browser.execute_script("""
            const head = document.querySelector('#senderPanelSlot, #senderPanelHead');
            return getComputedStyle(head).borderBottomWidth;
        """) == "1px"
        if embedded:
            assert toggle().rect["y"] == browser.find_element(By.ID, "toggleLeftPanel").rect["y"]
        toggle().click()
        WebDriverWait(browser, 5).until(lambda _: width() == 52)
        browser.refresh()
        assert toggle().get_attribute("aria-expanded") == "false"
        assert width() == 52
        browser.set_window_size(600, 800)
        WebDriverWait(browser, 5).until(lambda _: not toggle().is_displayed() and width() > 296)
        browser.set_window_size(original["width"], original["height"])
        WebDriverWait(browser, 5).until(lambda _: toggle().is_displayed() and width() == 52)
        toggle().click()
        WebDriverWait(browser, 5).until(lambda _: width() == 296)
        assert toggle().get_attribute("aria-expanded") == "true"
    finally:
        browser.set_window_size(original["width"], original["height"])
        browser.execute_script("localStorage.removeItem('hdmi_transfer_sender_panel_collapsed')")
