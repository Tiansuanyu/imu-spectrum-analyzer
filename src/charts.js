const AXES = ["Gyro X", "Gyro Y", "Gyro Z", "Accel X", "Accel Y", "Accel Z"];
const COLORS = [
  "#007d76",
  "#cd6c28",
  "#6c5cb0",
  "#3187bf",
  "#a54b80",
  "#6f812a",
];
const $ = (id) => document.getElementById(id);
const fmt = (v, d = 2) =>
  Number.isFinite(v) ? Number(v.toFixed(d)).toString() : "—";
const binDigits = df => Number.isFinite(df) ? Math.min(8, Math.max(0, 1 - Math.floor(Math.log10(df)))) : 2;
const esc = (v) =>
  String(v ?? "—").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const state = {
  sets: [],
  active: 0,
  rows: [],
  waves: {},
  time: [0, 8],
  timeView: [0, 8],
  timeMode: "brush",
  ranges: AXES.map(() => [0, 200]),
  caps: AXES.map(() => 200),
  focus: 0,
  viewNotes: [],
  params: null,
};
const waveCharts = {},
  specCharts = [];
function clampView(lo, hi, min, max) {
  const w = Math.min(max - min, hi - lo);
  const a = Math.max(min, Math.min(lo, max - w));
  return [a, a + w];
}
function extent() {
  const ds = state.sets[state.active];
  if (!ds) return [0, 8];
  return [
    Math.min(0, ...ds.tracks.map((t) => t.quality.start)) + ds.offset,
    Math.max(...ds.tracks.map((t) => t.quality.end)) + ds.offset,
  ];
}
function titleOption(text) {
  return {
    text,
    left: 12,
    top: 3,
    textStyle: { fontSize: 14, fontWeight: 600, color: "#25454c" },
  };
}
function xyAxis(isX) {
  return {
    type: "value",
    scale: !isX,
    axisLabel: { fontSize: 11, color: "#526e73", hideOverlap: true },
    axisLine: { show: true, lineStyle: { color: "#bacaca" } },
    axisTick: { show: false },
    splitLine: { show: true, lineStyle: { color: "#e5eeed", type: "dashed" } },
    splitNumber: isX ? 5 : 3,
  };
}
function plotOption() {
  return {
    animation: false,
    backgroundColor: "#fff",
    textStyle: { fontFamily: "sans-serif" },
    grid: { left: 60, right: 18, top: 32, bottom: 26 },
    xAxis: xyAxis(true),
    yAxis: xyAxis(false),
    tooltip: {
      trigger: "axis",
      confine: true,
      renderMode: "richText",
      valueFormatter: (v) => (Number.isFinite(v) ? v.toPrecision(5) : "—"),
    },
  };
}
function trackFor(ds, kind) {
  return ds?.tracks.find((t) => t.key === ds.selected[kind]);
}
function waveUpdate() {
  const ds = state.sets[state.active];
  for (const kind of ["accel", "gyro"]) {
    const t = trackFor(ds, kind),
      wave = state.waves[kind] || [],
      ch = waveCharts[kind];
    const opt = plotOption();
    opt.color = ["#057e78", "#be692e", "#5866ab"];
    opt.title = titleOption(
      (kind === "accel" ? "Accelerometer" : "Gyroscope") +
        " XYZ · " +
        (t?.unit || "—"),
    );
    opt.legend = {
      data: ["X", "Y", "Z"],
      right: 14,
      top: 1,
      itemWidth: 16,
      itemHeight: 6,
    };
    Object.assign(opt.xAxis, {
      min: state.timeView[0],
      max: state.timeView[1],
      axisLabel: { formatter: "{value} s", hideOverlap: true },
    });
    opt.series = ["X", "Y", "Z"].map((name, i) => ({
      name,
      type: "line",
      showSymbol: false,
      lineStyle: { width: 1 },
      data: wave.map((row) => [row[0] + ds.offset, row[i + 1]]),
      connectNulls: false,
    }));
    for (let i=0; i<3; i++) {
      const hits=wave.filter(row=>row[4] & (1<<i));
      if(hits.length) opt.series[i].markPoint={symbol:"diamond",symbolSize:9,
        itemStyle:{color:"#c23947"},label:{show:false},
        data:hits.map(row=>({name:t.quality.clipping_source,coord:[row[0]+ds.offset,row[i+1]]}))};
    }
    const areas = [];
    function addVisibleArea(start, end, color) {
      const left = Math.max(start, state.timeView[0]);
      const right = Math.min(end, state.timeView[1]);
      if (right > left) {
        areas.push([{ xAxis: left, itemStyle: { color } }, { xAxis: right }]);
      }
    }
    addVisibleArea(...state.time, "#169e8518");
    for (const [a, b] of t?.quality.largest_gaps || []) {
      addVisibleArea(a + ds.offset, b + ds.offset, "#ca8b393d");
    }
    opt.series.push({
      type: "line",
      data: [],
      markArea: {
        silent: true,
        data: areas,
      },
    });
    if (!wave.length)
      opt.graphic = [
        {
          type: "text",
          left: "center",
          top: "middle",
          style: { text: "暂无可显示的通道", fill: "#657b80" },
        },
      ];
    else opt.graphic = [];
    ch.setOption(opt, { replaceMerge: ["series", "graphic"] });
  }
}
function frequencyLimit(result) {
  return result.used_segments > 1 ? result.freq.at(-1) : result.fs / 2;
}
function finiteRange(i) {
  const kind = i < 3 ? "gyro" : "accel";
  const candidates = state.rows.filter(
    (row) => row.track.kind === kind && !row.ds.hidden,
  );
  const limits = candidates.map(
    (row) =>
      frequencyLimit(row.result) ||
      (row.track.quality.reference_dt
        ? 0.5 / row.track.quality.reference_dt
        : 0),
  );
  return Math.max(0, ...limits) || 0;
}
function scaled(v) {
  if ($("scale").value === "linear") return v;
  return v > 0
    ? (state.params?.method === "fft" ? 20 : 10) * Math.log10(v)
    : null;
}
function measure(unit, method) {
  return method === "fft" ? unit : "(" + unit + ")²/Hz";
}
function axisRows(i) {
  return state.rows.filter(
    (r) => r.track.kind === (i < 3 ? "gyro" : "accel") && !r.ds.hidden,
  );
}
function lowerBound(a, x) {
  let lo = 0,
    hi = a.length;
  while (lo < hi) {
    const m = (lo + hi) >>> 1;
    if (a[m] < x) lo = m + 1;
    else hi = m;
  }
  return lo;
}
// Screen-only min/max envelope. CSV and peak calculations retain every bin.
function plottedBins(f, y, lo, hi, width, blocks) {
  let start = Math.max(0, lowerBound(f, lo) - 1),
    end = Math.min(f.length, lowerBound(f, hi) + 1);
  const step = Math.max(1, Math.ceil((end - start) / Math.max(200, width)));
  const points = [];
  for (let j = start; j < end; j += step) {
    let min = j,
      max = j;
    const stop=Math.min(j+step,end);
    for (let k = j + 1; k < stop; k++) {
      if(blocks && k%128===0 && k+128<=stop) {
        const low=blocks[k/64], high=blocks[k/64+1];
        if(y[low]<y[min]) min=low;
        if(y[high]>y[max]) max=high;
        k+=127;
        continue;
      }
      if (y[k] < y[min]) min = k;
      if (y[k] > y[max]) max = k;
    }
    for (const k of min === max
      ? [min]
      : [Math.min(min, max), Math.max(min, max)])
      points.push([f[k], scaled(y[k])]);
  }
  return points;
}
function specUpdate(i) {
  const cap = state.caps[i],
    [lo, hi] = state.ranges[i],
    rows = axisRows(i),
    opt = plotOption(),
    ch = specCharts[i];
  const series = [],
    peaks = [],
    units = new Set();
  const mode = state.params?.method || "welch",
    db = $("scale").value === "db";
  for (const row of rows) {
    if (!row.result.freq) continue;
    const { freq, values } = row.result,
      p = row.peaks[i % 3],
      unit = measure(row.track.unit, mode);
    units.add(unit);
    const data = plottedBins(freq, values[i % 3], lo, hi, ch.getWidth(), row.result.blocks?.[i%3]);
    const s = {
      name: row.ds.label,
      type: "line",
      showSymbol: false,
      lineStyle: { width: 1.45 },
      itemStyle: { color: row.ds.color },
      data,
    };
    if (p.frequency !== null) {
      peaks.push(fmt(p.frequency, binDigits(row.result.df)) + " Hz");
      if (p.frequency >= lo && p.frequency <= hi && scaled(p.value) !== null)
        s.markPoint = {
          silent: true,
          symbol: "circle",
          symbolSize: 6,
          label: { show: false },
          data: [{ coord: [p.frequency, scaled(p.value)] }],
        };
    }
    if (
      !series.length &&
      state.params.target >= lo &&
      state.params.target <= hi
    )
      s.markLine = {
        silent: true,
        symbol: "none",
        lineStyle: { width: 1, type: "dashed", color: "#949177" },
        label: { show: false },
        data: [{ xAxis: state.params.target }],
      };
    series.push(s);
    const ci=row.result.psd_ci90_factors;
    if ($("confidence").checked && mode==="welch" && ci) {
      const interior=data.filter(([hz,v])=>hz>=2*row.result.df && hz<=freq.at(-1)-2*row.result.df && Number.isFinite(v));
      if (interior.length>1) series.push({type:"custom",name:"90% "+row.ds.label,silent:true,z:0,data:[0],
        renderItem:(_,api)=>{
          const edge=(factor,points)=>points.map(([hz,v])=>api.coord([hz,db?v+10*Math.log10(factor):v*factor]));
          const pts=[...edge(ci[0],interior),...edge(ci[1],interior).reverse()];
          return {type:"polygon",shape:{points:pts},style:{fill:row.ds.color,opacity:0.15}};
        },clip:true});
    }
  }
  opt.grid = { left: 52, right: 12, top: 22, bottom: 25 };
  const positive=rows.filter(r=>r.result.freq).map(r=>r.result.df);
  const log=$("logFreq").checked && positive.length && hi>Math.max(lo,Math.min(...positive));
  opt.xAxis.type=log?"log":"value";
  opt.xAxis.min=log?Math.max(lo,Math.min(...positive)):lo;
  opt.xAxis.max = hi > lo ? hi : lo + 1;
  const quantity = Array.from(units).join(" / ") || "—";
  opt.title = {
    text:
      (mode === "fft" ? "FFT 幅值 · " : "PSD · ") +
      (db ? "dB re 1 " : "") +
      quantity,
    left: 4,
    top: 0,
    textStyle: { fontWeight: "normal", fontSize: 11, color: "#547278" },
  };
  opt.yAxis.axisLabel.formatter = (v) =>
    Math.abs(v) > 0 && Math.abs(v) < 0.01 ? v.toExponential(0) : fmt(v, 2);
  opt.series = series;
  opt.graphic = series.length
    ? []
    : [
        {
          type: "text",
          left: "center",
          top: "middle",
          style: {
            text: rows.some((r) => r.result.error)
              ? "当前选区无可用频谱（见上方说明）"
              : "暂无频谱",
            fill: "#607a7d",
          },
        },
      ];
  ch.setOption(opt, { replaceMerge: ["series", "graphic"] });
  $("band" + i).textContent = fmt(lo) + "–" + fmt(hi) + " Hz";
  const context = $("context" + i);
  context.textContent = state.params
    ? fmt(state.params.start, 3) +
      "–" +
      fmt(state.params.end, 3) +
      " s · " +
      rows.map((r) => r.ds.label).join(" / ")
    : "";
  context.title = context.textContent;
  $("note" + i).textContent = "目标邻域峰值  " + (peaks.join(" / ") || "—");
  $("thumb" + i).style.left = (cap ? (100 * lo) / cap : 0) + "%";
  $("thumb" + i).style.width = (cap ? (100 * (hi - lo)) / cap : 0) + "%";
  $("cap" + i).textContent = fmt(cap) + " Hz";
}
function focusPanel(i) {
  state.focus = i;
  specCharts.forEach((_, j) =>
    $("card" + j).classList.toggle("focus", i === j),
  );
  [$("lo").value, $("hi").value] = state.ranges[i].map((v) => fmt(v, 6));
}
function setBand(i, lo, hi, { full = false, all = $("sync").checked } = {}) {
  if (!full && (!Number.isFinite(lo + hi) || hi <= lo)) {
    message("频率终点必须大于起点");
    return;
  }
  clearDiagnostic();
  state.viewNotes = [];
  for (let j = 0; j < 6; j++) {
    if (!all && i !== j) continue;
    const max = state.caps[j];
    let range = full ? [0, max] : clampView(lo, hi, 0, max);
    if (!full && max && (lo < -0.00001 || hi > max + 0.00001))
      state.viewNotes.push(AXES[j] + " 已限于 Nyquist " + fmt(max) + " Hz");
    state.ranges[j] = range;
    specUpdate(j);
  }
  focusPanel(i);
  renderWarnings();
  for (const b of $("presets").children)
    b.classList.toggle(
      "active",
      full ? b.dataset.band === "full" : b.dataset.band === [lo, hi].join(","),
    );
}
function attachPlot(
  el,
  ch,
  readRange,
  onWheel,
  onDrag,
  onReset,
  isBrush,
  onFocus = () => {},
) {
  const location = (e) => {
    const rect = el.getBoundingClientRect(),
      x = e.clientX - rect.left - el.clientLeft,
      y = e.clientY - rect.top - el.clientTop;
    const grid = ch.getModel().getComponent("grid").coordinateSystem.getRect();
    const screenRatio=Math.max(0,Math.min(1,(x-grid.x)/grid.width));
    const [lo,hi]=readRange();
    const coord=ch.convertFromPixel({xAxisIndex:0},grid.x+screenRatio*grid.width);
    return {
      x,
      grid, screenRatio,
      inside:
        x >= grid.x &&
        x <= grid.x + grid.width &&
        y >= grid.y &&
        y <= grid.y + grid.height,
      ratio: hi>lo ? (coord-lo)/(hi-lo) : screenRatio,
    };
  };
  let drag = null,
    box = null;
  el.addEventListener(
    "wheel",
    (e) => {
      const p = location(e);
      if (!p.inside || !e.deltaY) return;
      e.preventDefault();
      onFocus();
      onWheel(Math.sign(e.deltaY), p.ratio);
    },
    { passive: false },
  );
  el.addEventListener("pointerdown", (e) => {
    const p = location(e);
    if (!p.inside || e.button !== 0) return;
    onFocus();
    drag = { ...p, range: [...readRange()], brush: isBrush(e) };
    el.setPointerCapture(e.pointerId);
    if (drag.brush) {
      box = document.createElement("div");
      box.className = "rubber";
      box.hidden = true;
      el.append(box);
    }
  });
  el.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const p = location(e);
    if (box) {
      const { grid, screenRatio } = p;
      box.style.left = grid.x + Math.min(drag.screenRatio, screenRatio) * grid.width + "px";
      box.style.width = Math.abs(drag.screenRatio - screenRatio) * grid.width + "px";
      box.style.top = grid.y + "px";
      box.style.height = grid.height + "px";
      box.hidden = false;
    } else if (Math.abs(p.x - drag.x) > 2) {
      const [lo, hi] = readRange();
      onDrag(lo + drag.ratio * (hi - lo), lo + p.ratio * (hi - lo), false);
      drag.x = p.x;
      drag.ratio = p.ratio;
      drag.range = [...readRange()];
    }
  });
  function finish(e, cancel = false) {
    if (!drag) return;
    const a = drag;
    drag = null;
    box?.remove();
    box = null;
    const b = location(e);
    if (!cancel && Math.abs(a.x - b.x) > 3) {
      const [lo, hi] = a.range;
      onDrag(lo + a.ratio * (hi - lo), lo + b.ratio * (hi - lo), a.brush);
    }
  }
  el.addEventListener("pointerup", (e) => finish(e));
  el.addEventListener("pointercancel", (e) => finish(e, true));
  el.addEventListener("dblclick", (e) => {
    if (location(e).inside) onReset();
  });
}
function zoomed([lo, hi], direction, ratio, minimum) {
  const center = lo + (hi - lo) * ratio,
    width = Math.max(minimum, (hi - lo) * (direction < 0 ? 0.8 : 1.25));
  return [center - width * ratio, center + width * (1 - ratio)];
}
function initCharts() {
  for (const kind of ["accel", "gyro"]) {
    const el = $("w" + kind),
      ch = echarts.init(el);
    waveCharts[kind] = ch;
    const view = (lo, hi) => {
      state.timeView = clampView(lo, hi, ...extent());
      waveUpdate();
      scheduleWaveRefinement();
    };
    attachPlot(
      el,
      ch,
      () => state.timeView,
      (d, r) => view(...zoomed(state.timeView, d, r, 0.001)),
      (a, b, brush) =>
        brush
          ? chooseTime(Math.min(a, b), Math.max(a, b))
          : view(state.timeView[0] + a - b, state.timeView[1] + a - b),
      () => view(...extent()),
      (e) => state.timeMode === "brush" && !e.shiftKey,
    );
  }
  AXES.forEach((name, i) => {
    const el = document.createElement("article");
    el.className = "card";
    el.id = "card" + i;
    el.innerHTML =
      '<div class="cardhead"><h3>' +
      name +
      '</h3><span class="range" id="band' +
      i +
      '"></span></div><div class="cardcontext" id="context' +
      i +
      '"></div><div class="specplot" id="s' +
      i +
      '"></div><div class="cardinfo" id="note' +
      i +
      '"></div><div class="rail" id="rail' +
      i +
      '"><div class="thumb" id="thumb' +
      i +
      '"></div></div><div class="railscale"><span>0</span><span id="cap' +
      i +
      '"></span></div>';
    $("grid").append(el);
    const ch = echarts.init($("s" + i), null, { renderer: "svg" });
    specCharts.push(ch);
    el.addEventListener("pointerdown", () => focusPanel(i));
    attachPlot(
      $("s" + i),
      ch,
      () => state.ranges[i],
      (d, r) => {
        const [lo, hi] = state.ranges[i],
          shift = -d * Number($("step").value);
        const range = $("locked").checked
          ? clampView(lo + shift, hi + shift, 0, state.caps[i])
          : zoomed([lo, hi], d, r, 0.001);
        if (state.caps[i]) setBand(i, ...range);
      },
      (a, b, brush) => {
        const [lo, hi] = state.ranges[i];
        if (brush) setBand(i, Math.min(a, b), Math.max(a, b));
        else setBand(i, ...clampView(lo + a - b, hi + a - b, 0, state.caps[i]));
      },
      () => setBand(i, 0, 0, { full: true }),
      (e) => !$("locked").checked && e.shiftKey,
      () => focusPanel(i),
    );
    const rail = $("rail" + i);
    function moveRail(e) {
      const rect = rail.getBoundingClientRect(),
        center = ((e.clientX - rect.left) / rect.width) * state.caps[i];
      const width = state.ranges[i][1] - state.ranges[i][0];
      if (width)
        setBand(
          i,
          ...clampView(
            center - width / 2,
            center + width / 2,
            0,
            state.caps[i],
          ),
        );
    }
    rail.onpointerdown = (e) => {
      rail.setPointerCapture(e.pointerId);
      moveRail(e);
    };
    rail.onpointermove = (e) => {
      if (rail.hasPointerCapture(e.pointerId)) moveRail(e);
    };
    specUpdate(i);
  });
  waveUpdate();
  focusPanel(0);
  const observer = new ResizeObserver((entries) =>
    entries.forEach(({ target }) => echarts.getInstanceByDom(target)?.resize()),
  );
  [...Object.values(waveCharts), ...specCharts].forEach((ch) =>
    observer.observe(ch.getDom()),
  );
}
