"""Smoke-test an already deployed Pages site with its own synthetic example."""

import sys
from playwright.sync_api import sync_playwright

with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page()
    page.goto(sys.argv[1], wait_until="domcontentloaded")
    page.click("#demo")
    page.wait_for_function(
        "state.rows.length === 6 && state.rows.every(r => r.result.windows > 0)",
        timeout=120000,
    )
    page.fill("#start", "1")
    page.fill("#end", "3")
    page.click("#applyTime")
    page.wait_for_function(
        "!busy && state.params?.start === 1 && state.params?.end === 3 && "
        "state.rows.every(r => r.result.nperseg === 512 && r.result.windows === 2)"
    )
    page.click('[data-band="80,130"]')
    assert page.locator(".range").all_text_contents() == ["80–130 Hz"] * 6
    print(
        "Three synthetic files, six-axis Welch PSD and synchronized frequency controls passed."
    )
