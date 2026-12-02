"""Exercise the shipped static site using generated inputs in Chromium."""

import argparse
import csv
import json
from pathlib import Path
import struct
import tempfile
from time import perf_counter
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

import numpy as np
from playwright.sync_api import sync_playwright, expect

from test_analysis import fifo_ulog, packet
from imu_io import read_file
from scipy import signal


def check_request(request, root, errors):
    parts = urlsplit(request.url)
    if parts.scheme not in ("http", "https"):
        return
    if (
        request.method != "GET"
        or request.post_data_buffer
        or parts.query
        or not request.url.startswith(root)
    ):
        errors.append((request.method, request.url))


def high_rate_log():
    header = b"ULog\x01\x12\x35\x01" + struct.pack("<Q", 1_000_000)
    fields = "uint64_t timestamp;uint64_t timestamp_sample;uint32_t device_id;float dt;float scale;uint8_t samples;int16_t[8] x;int16_t[8] y;int16_t[8] z;"
    formats, rows = [], []
    for idx, (name, fs) in enumerate(
        [("sensor_gyro_fifo", 2000), ("sensor_accel_fifo", 1600)]
    ):
        formats.append(packet(b"F", (name + ":" + fields).encode()))
        rows.append(packet(b"A", struct.pack("<BH", idx + 1, idx) + name.encode()))
        t = np.arange(fs * 60) / fs
        xyz = np.array(
            [np.round(1000 * np.sin(2 * np.pi * 509 * t + i * 0.1)) for i in range(3)],
            dtype="<i2",
        )
        dt = 1_000_000 // fs
        for i in range(0, len(t), 8):
            stamp = 1_000_000 + (i + 7) * dt
            payload = struct.pack(
                "<HQQIffB", idx, stamp + 1000, stamp, idx + 22, dt, 0.001, 8
            )
            rows.append(packet(b"D", payload + xyz[:, i : i + 8].tobytes()))
    return header + b"".join(formats + rows)


def drop(page, paths):
    # A real FileList and DataTransfer deliver the bytes to the normal drop listener.
    inp = page.evaluate_handle(
        """() => {let i=document.createElement('input');i.type='file';i.multiple=true;return i}"""
    )
    inp.as_element().set_input_files([str(p) for p in paths])
    inp.evaluate(
        """i=>{const dt=new DataTransfer();for(const f of i.files)dt.items.add(f);
        document.querySelector('#drop').dispatchEvent(new DragEvent('drop',{dataTransfer:dt,bubbles:true,cancelable:true}));}"""
    )
    inp.dispose()


def wait_ready(page):
    page.wait_for_function(
        "state.params && !busy && state.rows.length>0", timeout=90000
    )


def point(page, selector, ratio):
    el = page.locator(selector)
    el.scroll_into_view_if_needed()
    return el.evaluate(
        """(el,ratio)=>{let c=echarts.getInstanceByDom(el), g=c.getModel().getComponent('grid').coordinateSystem.getRect(),
        r=el.getBoundingClientRect();return [r.x+g.x+g.width*ratio,r.y+g.y+g.height*.5]}""",
        ratio,
    )


def drag(page, sel, a, b):
    x, y = point(page, sel, a)
    xx, yy = point(page, sel, b)
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(xx, yy, steps=5)
    page.mouse.up()


def check_brush_bounds(page, root):
    page.goto(root)
    page.click("#demo")
    wait_ready(page)
    page.uncheck("#locked")
    for width in (1280, 390):
        page.set_viewport_size({"width": width, "height": 800})
        for selector, side in [
            ("#waccel", "left"),
            ("#wgyro", "right"),
            ("#s0", "left"),
        ]:
            el = page.locator(selector)
            el.scroll_into_view_if_needed()
            left, top, w, h = el.evaluate("""el => {
                const r = el.getBoundingClientRect();
                const g = echarts.getInstanceByDom(el).getModel().getComponent('grid').coordinateSystem.getRect();
                return [r.left + el.clientLeft + g.x, r.top + el.clientTop + g.y, g.width, g.height];
            }""")
            anchor = left + w * 0.6
            if selector == "#s0":
                page.keyboard.down("Shift")
            page.mouse.move(anchor, top + h / 2)
            page.mouse.down()
            outside = left - 20 if side == "left" else left + w + 20
            page.mouse.move(outside, top + h + 8, steps=3)
            box = el.locator(".rubber").bounding_box()
            assert box is not None
            x1, x2 = (left, anchor) if side == "left" else (anchor, left + w)
            np.testing.assert_allclose(
                [box["x"], box["x"] + box["width"], box["y"], box["height"]],
                [x1, x2, top, h],
                atol=1,
            )
            page.mouse.up()
            assert el.locator(".rubber").count() == 0
            if selector == "#s0":
                page.keyboard.up("Shift")
            else:
                wait_ready(page)

    page.click("#timeReset")
    page.locator("#start").fill("0")
    page.locator("#end").fill("8")
    page.click("#applyTime")
    wait_ready(page)
    page.mouse.move(*point(page, "#wgyro", 0.5))
    page.mouse.wheel(0, -120)
    page.wait_for_function("state.timeView[0] > 0")
    assert page.evaluate("""Object.values(waveCharts).every(c => {
        const area = c.getOption().series[3].markArea.data[0];
        return area[0].xAxis === state.timeView[0] && area[1].xAxis === state.timeView[1];
    }) && state.time[0] === 0 && state.time[1] === 8""")


def check_browser(root, output):
    metrics = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(
            viewport={"width": 1440, "height": 1000}, device_scale_factor=1
        )
        errors = []
        network_errors = []
        calls = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda r: calls.append(r.url) if "/api/" in r.url else None)
        page.context.on(
            "request", lambda request: check_request(request, root, network_errors)
        )
        page.add_init_script("""window.spectrumRequests = 0;
            const post = Worker.prototype.postMessage;
            Worker.prototype.postMessage = function(message, ...args) {
                if (message.action === 'spectrum') window.spectrumRequests++;
                return post.call(this, message, ...args);
            };""")
        page.goto(root)
        page.get_by_text("文本导入设置", exact=True).click()
        page.select_option("#gu", "rad/s")
        page.select_option("#au", "m/s²")
        drop(
            page,
            sorted((Path(__file__).resolve().parents[1] / "examples").glob("*.csv")),
        )
        wait_ready(page)
        expect(page.locator("#legend button")).to_have_count(3)
        assert page.evaluate("specCharts.every(c=>c.getOption().series.length===3)")
        # Brush ~2 s of 400 Hz data and use the result without pressing Apply.
        drag(page, "#wgyro", 0.125, 0.375)
        wait_ready(page)
        assert page.evaluate("Math.abs(state.time[1]-state.time[0]-2)<0.03")
        expect(page.locator("#specmeta")).to_contain_text("自动 N=512")
        expect(page.locator("#support")).to_contain_text("2 窗")
        assert page.evaluate(
            "state.rows.every(r=>r.result.nperseg===512 && Math.abs(r.result.df-400/512)<1e-6)"
        )
        expect(page.locator("#support")).to_contain_text("90%")
        assert page.evaluate(
            "state.rows.every(r=>r.result.freq instanceof Float64Array)"
        )
        page.select_option("#lengthMode", "stable")
        wait_ready(page)
        assert page.evaluate(
            "state.rows.every(r=>r.result.windows>=8 && r.result.nperseg===128)"
        )
        before = page.evaluate("window.spectrumRequests")
        page.evaluate("Promise.all(Array.from({length:12},()=>calculate()))")
        assert page.evaluate("window.spectrumRequests") - before == 2
        page.select_option("#lengthMode", "1024")
        wait_ready(page)
        expect(page.locator("#warnings")).to_contain_text("当前 N=1024")
        page.select_option("#method", "fft")
        wait_ready(page)
        assert page.evaluate(
            "state.rows.every(r=>r.result.used===r.result.selected && r.result.freq.length===Math.floor(r.result.used/2)+1)"
        )
        page.select_option("#method", "welch")
        page.select_option("#lengthMode", "custom")
        page.fill("#nperseg", "255")
        page.locator("#nperseg").press("Tab")
        wait_ready(page)
        assert page.evaluate("state.rows.every(r=>r.result.nperseg===255)")
        page.select_option("#strategy", "strict")
        wait_ready(page)
        expect(page.locator("#specmeta")).to_contain_text("严格分析")
        page.select_option("#strategy", "standard")
        page.select_option("#lengthMode", "auto")
        wait_ready(page)
        page.locator("#rename").fill("Baseline")
        page.locator("#rename").press("Tab")
        expect(page.locator("#legend button").first).to_have_text("Baseline")
        page.locator("#legend button").nth(1).click()
        assert page.evaluate("specCharts.every(c=>c.getOption().series.length===2)")
        page.locator("#legend button").nth(1).click()
        page.click('[data-band="80,130"]')
        pos = point(page, "#s0", 0.5)
        page.mouse.move(*pos)
        before = (len(calls), page.evaluate("requestNumber"))
        page.mouse.wheel(0, -120)
        expect(page.locator("#band5")).to_have_text("85–135 Hz")
        assert page.locator(".range").all_text_contents() == ["85–135 Hz"] * 6
        page.mouse.wheel(0, 120)
        expect(page.locator("#band3")).to_have_text("80–130 Hz")
        assert (len(calls), page.evaluate("requestNumber")) == before
        metrics["viewport_api_requests"] = 0
        metrics["viewport_dsp_calls"] = 0
        page.uncheck("#sync")
        page.uncheck("#locked")
        pos = point(page, "#s2", 0.5)
        page.mouse.move(*pos)
        page.mouse.wheel(0, -120)
        expect(page.locator("#band2")).not_to_have_text("80–130 Hz")
        expect(page.locator("#band0")).to_have_text("80–130 Hz")
        page.keyboard.down("Shift")
        drag(page, "#s2", 0.3, 0.6)
        page.keyboard.up("Shift")
        assert page.evaluate("state.ranges[2][1]-state.ranges[2][0]<20")
        page.mouse.dblclick(*point(page, "#s2", 0.5))
        expect(page.locator("#band2")).to_have_text("0–200 Hz")
        page.check("#sync")
        page.check("#locked")
        page.click('[data-band="80,130"]')
        drag(page, "#waccel", 0.12, 0.37)
        wait_ready(page)
        assert page.evaluate(
            "state.time[0]>.8 && state.time[1]<7 && Object.values(waveCharts).every(c=>c.getOption().series[3].markArea.data[0][0].xAxis===state.time[0])"
        )
        expect(page.locator("#specmeta")).to_contain_text("自动 N=512")
        page.locator("#spectra").screenshot(path=str(output / "short-event.png"))
        before_zoom = page.evaluate("window.spectrumRequests")
        selected_time = page.evaluate("state.time")
        page.mouse.move(*point(page, "#wgyro", 0.5))
        page.mouse.wheel(0, -120)
        page.wait_for_function("state.waves.gyro[0][0]>.5 && state.timeView[0]>.5")
        assert page.evaluate(
            "waveCharts.accel.getOption().xAxis[0].min===waveCharts.gyro.getOption().xAxis[0].min"
        )
        old_left = page.evaluate("state.timeView[0]")
        page.click("#timePan")
        drag(page, "#waccel", 0.45, 0.5)
        assert page.evaluate("state.timeView[0]") < old_left
        assert page.evaluate("state.time") == selected_time
        assert page.evaluate("window.spectrumRequests") == before_zoom
        page.locator("#legend button").last.click()
        for button, filename in [
            ("csv", "spectrum.csv"),
            ("peaksCsv", "peaks.csv"),
            ("png", "spectrum.png"),
            ("svg", "spectrum.svg"),
            ("integrity", "integrity.json"),
        ]:
            with page.expect_download() as d:
                page.click("#" + button)
            d.value.save_as(output / filename)
        with (output / "spectrum.csv").open(encoding="utf-8-sig") as f:
            bins = list(csv.DictReader(f))
        assert (
            len({r["axis"] for r in bins}) == 6
            and len({r["dataset"] for r in bins}) == 2
        )
        assert all(
            80 <= float(r["frequency_hz"]) <= 130
            and r["window"] == "Hann"
            and abs(float(r["asd"]) ** 2 - float(r["value_linear"])) < 1e-12
            and r["asd_unit"].endswith("/√Hz")
            and 3.8 < float(r["effective_dof"]) < 4
            and r["length_mode"] == "auto"
            and int(r["nperseg"]) == 512
            and int(r["windows"]) == 2
            and abs(float(r["df_hz"]) - 400 / 512) < 1e-6
            for r in bins
        )
        with (output / "peaks.csv").open(encoding="utf-8-sig") as f:
            peaks = list(csv.DictReader(f))
        assert len(peaks) == 12 and all(
            abs(float(r["peak_hz"]) - 108.5) < 0.4
            and float(r["band_rms"]) > 0
            and r["band_complete"] == "true"
            for r in peaks
        )
        assert len(json.loads((output / "integrity.json").read_text())["files"]) == 3
        assert (output / "spectrum.png").read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        assert "Accel Z" in "".join(
            ET.parse(output / "spectrum.svg").getroot().itertext()
        )
        page.goto(root)
        page.click("#demo")
        wait_ready(page)
        page.click('[data-band="80,130"]')
        page.evaluate("window.scrollTo(0,0)")
        page.screenshot(path=str(output / "interface.png"))
        page.locator("#spectra").evaluate("e=>e.scrollIntoView()")
        page.locator("#spectra").screenshot(path=str(output / "spectra.png"))
        page.locator("#waveform").screenshot(path=str(output / "waveform.png"))

        # The same bytes + units share a Python recording. Removing one copy
        # keeps the other usable; releasing the final copy clears its waves.
        duplicate_file = (
            Path(__file__).resolve().parents[1] / "examples/01_Baseline.csv"
        )
        page.get_by_text("文本导入设置", exact=True).click()
        page.select_option("#gu", "rad/s")
        page.select_option("#au", "m/s²")
        page.select_option("#tu", "s")
        drop(page, [duplicate_file])
        page.wait_for_function(
            "state.sets.length===4 && !busy && state.sets[0].id===state.sets[3].id"
        )
        for count in (3, 2, 1, 0):
            page.click("#removeSet")
            page.wait_for_function("n=>state.sets.length===n && !busy", arg=count)
        expect(page.locator("#csv")).to_be_disabled()
        expect(page.locator("#removeSet")).to_be_disabled()
        assert page.evaluate("!waveCache.size && !state.rows.length")
        drop(page, [Path(__file__).resolve().parents[1] / "examples/01_Baseline.csv"])
        wait_ready(page)
        assert page.evaluate("state.rows.length===2")

        page.goto(root)
        fixture = output / "multi-instance.ulg"
        fixture.write_bytes(fifo_ulog())
        drop(page, [fixture])
        wait_ready(page)
        page.select_option("#lengthMode", "1024")
        wait_ready(page)
        expect(page.locator("#warnings")).to_contain_text("需要至少")
        options = page.locator("#gyro option").all_text_contents()
        assert any("[1] · ID 201" in v for v in options)
        page.locator("#gyro").select_option(label="sensor_gyro_fifo [1] · ID 201")
        wait_ready(page)
        assert page.evaluate(
            "trackFor(active(),'gyro').instance===1 && trackFor(active(),'gyro').quality.samples===16"
        )

        page.goto(root)
        perf = output / "60s-2000-1600hz.ulg"
        perf.write_bytes(high_rate_log())
        start = perf_counter()
        drop(page, [perf])
        wait_ready(page)
        metrics["60s_import_and_initial_spectra_s"] = round(perf_counter() - start, 3)
        assert page.evaluate(
            "trackFor(active(),'gyro').quality.samples===120000 && trackFor(active(),'accel').quality.samples===96000"
        )
        # Compare all bins to one unbatched native Welch call. At 120,000
        # samples the equivalent single wasm32 strided view exceeds 2 GiB.
        reference = read_file(perf.read_bytes(), perf.name)
        rows = page.evaluate("state.rows.map(r => [r.track.key, r.result])")
        for key, result in rows:
            track = next(t for t in reference.tracks if t.key == key)
            fs = (len(track.t) - 1) / (track.t[-1] - track.t[0])
            freq, values = signal.welch(
                track.xyz, fs, window="hann", nperseg=1024, noverlap=512, axis=0
            )
            np.testing.assert_allclose(result["freq"], freq, atol=1e-12)
            np.testing.assert_allclose(
                result["values"], values.T, rtol=1e-8, atol=1e-12
            )
        page.wait_for_function("state.waves.gyro?.length && state.waves.accel?.length")
        start = perf_counter()
        drag(page, "#wgyro", 0.5, 0.99)
        wait_ready(page)
        metrics["dual_rate_time_drag_to_spectra_s"] = round(perf_counter() - start, 3)
        assert page.evaluate("state.rows.every(r=>r.result.used>45000)")
        page.locator("#target").fill("509")
        page.locator("#target").press("Tab")
        wait_ready(page)
        assert page.evaluate(
            "state.rows.every(r=>Math.abs(r.peaks[0].frequency-509)<1)"
        )
        page.click('[data-band="450,550"]')
        pos = point(page, "#s3", 0.5)
        page.mouse.move(*pos)
        before = (len(calls), page.evaluate("requestNumber"))
        start = perf_counter()
        page.mouse.wheel(0, -120)
        expect(page.locator("#band4")).to_have_text("455–555 Hz")
        metrics["locked_wheel_until_visible_ms"] = round(
            (perf_counter() - start) * 1000, 1
        )
        assert (len(calls), page.evaluate("requestNumber")) == before
        page.locator("#lo").fill("900")
        page.locator("#hi").fill("1000")
        page.click("#applyFreq")
        expect(page.locator("#band0")).to_have_text("900–1000 Hz")
        expect(page.locator("#band3")).to_have_text("700–800 Hz")
        expect(page.locator("#warnings")).to_contain_text("Nyquist")
        # A corrupt file must leave the current selection usable.
        bad = output / "invalid.ulg"
        bad.write_bytes(b"invalid")
        drop(page, [bad])
        expect(page.locator("#status")).to_contain_text("invalid.ulg")
        expect(page.locator("#csv")).to_be_enabled()
        check_brush_bounds(page, root)
        assert not errors, errors
        assert not network_errors, network_errors
        metrics["browser"] = browser.version
        return metrics


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("url", help="Static site URL including its subpath")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        output = args.output or Path(tmp)
        output.mkdir(exist_ok=True, parents=True)
        if any(output.iterdir()):
            parser.error("Output directory must be empty")
        print(json.dumps(check_browser(args.url.rstrip("/") + "/", output), indent=2))
