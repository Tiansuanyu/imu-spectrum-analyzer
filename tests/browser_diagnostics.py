"""Run the optional measurement views in the production Pyodide build."""

import argparse
from playwright.sync_api import expect, sync_playwright


def check(root):
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        page = b.new_page(viewport={"width": 1360, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(root)
        page.click("#demo")
        page.wait_for_function("state.rows.length===6 && !busy", timeout=120000)
        page.select_option("#active", "1")
        page.wait_for_function("!busy && state.active===1")
        page.click('[data-band="80,130"]')
        page.get_by_text("频谱显示与估计设置", exact=True).click()
        page.check("#logFreq")
        page.check("#confidence")
        assert page.evaluate(
            "specCharts.every(c=>c.getOption().xAxis[0].type==='log' && c.getOption().series.some(s=>s.type==='custom'))"
        )
        page.select_option("#taper", "flattop")
        page.select_option("#detrend", "linear")
        page.wait_for_function(
            "!busy && state.params.taper==='flattop' && state.params.detrend==='linear'"
        )
        page.select_option("#diagAxis", "3")
        page.select_option("#diagUnit", "g")

        def run(mode, count, text):
            page.select_option("#diagMode", mode)
            page.click("#diagRun")
            expect(page.locator("#diagNotes")).to_contain_text(text, timeout=60000)
            expect(page.locator(".diagnostic-plot")).to_have_count(count)

        run("levels", 5, "三轴合成 RMS")
        run("stft", 1, "完整窗")
        assert page.evaluate(
            "diagnosticCharts[0].getOption().series[0].type==='custom'"
        )
        run("allan", 2, "Allan")
        page.select_option("#diagMode", "transfer")
        page.click("#diagRun")
        expect(page.locator("#diagNotes")).to_contain_text("请选择参考输入")
        page.select_option(
            "#diagRef", label=page.locator("#diagRef option").first.inner_text()
        )
        page.check("#paired")
        run("transfer", 4, "H1=")
        run("align", 1, "连续支持")
        page.select_option("#taper", "hann")
        page.select_option("#detrend", "constant")
        page.wait_for_function(
            "!busy && state.params.taper==='hann' && state.params.detrend==='constant'"
        )
        run("noise", 0, "999 次")
        assert not errors, errors
        print(
            "Verified PSD units, CI overlay, log frequency, windows, STFT, H1, alignment, Allan and the noise test."
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    check(parser.parse_args().url)
