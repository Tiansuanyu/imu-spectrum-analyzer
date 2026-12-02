// Optional measurements share the source selection and the worker recording store.
let diagVersion = 0,
  suggestedOffset = null;
const diagnosticCharts = [];
function clearDiagnostic() {
  diagVersion++;
  suggestedOffset = null;
  $("useOffset").hidden = true;
  for (const chart of diagnosticCharts.splice(0)) chart.dispose();
  $("diagPlots").replaceChildren();
  $("diagNotes").textContent = "";
}
function replaceOptions(id, options) {
  const select = $(id),
    previous = select.value;
  select.replaceChildren(
    ...options.map(([value, label]) => new Option(label, value)),
  );
  if (options.some(([value]) => value === previous)) select.value = previous;
}
function updateDiagnosticControls() {
  const ds = active(),
    mode = $("diagMode").value,
    axis = Number($("diagAxis").value);
  const track = trackFor(ds, axis < 3 ? "gyro" : "accel");
  const paired = ["align", "transfer"].includes(mode);
  $("refLabel").hidden = $("pairedLabel").hidden = !paired;
  $("telemetryLabel").hidden = mode !== "stft";
  $("unitLabel").hidden = mode !== "levels";
  const refs = [];
  state.sets.forEach((set, i) =>
    set.tracks.forEach((t) => {
      if (t.kind === track?.kind && (set !== ds || t.key !== track.key))
        refs.push([
          i + "/" + t.key,
          set.label + " · " + t.topic + " [" + t.instance + "]",
        ]);
    }),
  );
  replaceOptions("diagRef", refs);
  replaceOptions("telemetry", [
    ["", "仅时间轴"],
    ...(ds?.telemetry || []).map((x) => [x, x]),
  ]);
  const units = [track?.unit || "UNKNOWN"];
  if (track?.unit === "m/s²") units.push("g", "µg");
  if (track?.unit === "rad/s") units.push("°/s");
  replaceOptions(
    "diagUnit",
    units.map((x) => [x, x]),
  );
  $("diagRun").disabled = !track || !state.params;
}
function diagnosticChart() {
  const el = document.createElement("div");
  el.className = "diagnostic-plot";
  $("diagPlots").append(el);
  const ch = echarts.init(el);
  diagnosticCharts.push(ch);
  return ch;
}
function plotMeasurement(c, xLabel) {
  const chart = diagnosticChart();
  chart.setOption({
    animation: false,
    title: titleOption(c.name + (c.unit ? " · " + c.unit : "")),
    grid: { left: 76, right: 35, top: 48, bottom: 48 },
    tooltip: { trigger: "axis", confine: true },
    xAxis: {
      type: "value",
      scale: true,
      name: xLabel,
      nameLocation: "middle",
      nameGap: 26,
    },
    yAxis: {
      type: "value",
      scale: true,
      axisLabel: { formatter: (v) => Number(v.toPrecision(3)) },
    },
    series: [
      {
        type: "line",
        showSymbol: c.xy.length < 50,
        connectNulls: false,
        data: c.xy,
        sampling: "minmax",
      },
    ],
  });
}
function drawSpectrogram(h, telemetry) {
  const chart = diagnosticChart();
  const te = h.time_edges,
    fe = h.freq_edges;
  const bounds = [te[0], te.at(-1)],
    fmin = fe[0],
    fmax = fe.at(-1);
  const canvas = document.createElement("canvas");
  canvas.width = Math.min(1400, Math.max(500, chart.getWidth()));
  canvas.height = 320;
  const ctx = canvas.getContext("2d");
  let top = -Infinity;
  for (const column of h.db)
    for (const value of column) top = Math.max(top, value);
  const xp = te.map((v) =>
    Math.round(((v - bounds[0]) / (bounds[1] - bounds[0])) * canvas.width),
  );
  const yp = fe.map((v) =>
    Math.round(((fmax - v) / (fmax - fmin)) * canvas.height),
  );
  h.db.forEach((column, i) =>
    column.forEach((v, j) => {
      const t = Math.max(0, 1 + (v - top) / 70);
      ctx.fillStyle =
        "rgb(" +
        [255 * t * t, 205 * t + 20, 90 + 65 * Math.sin(Math.PI * t)]
          .map(Math.round)
          .join(",") +
        ")";
      ctx.fillRect(xp[i], yp[j + 1], xp[i + 1] - xp[i], yp[j] - yp[j + 1]);
    }),
  );
  const series = [
    {
      type: "custom",
      silent: true,
      data: [0],
      renderItem: (_, api) => {
        const p = api.coord([bounds[0], fmax]),
          q = api.coord([bounds[1], fmin]);
        return {
          type: "image",
          style: {
            image: canvas,
            x: p[0],
            y: p[1],
            width: q[0] - p[0],
            height: q[1] - p[1],
          },
        };
      },
    },
  ];
  if (telemetry)
    series.push({
      type: "scatter",
      name: telemetry.name,
      yAxisIndex: 1,
      data: telemetry.xy,
      symbolSize: 3,
      itemStyle: { color: "#ef437d" },
    });
  chart.setOption({
    animation: false,
    title: titleOption(
      "STFT · " + fmt(top - 70) + " 至 " + fmt(top) + " dB（暗 → 亮）",
    ),
    grid: { left: 62, right: 75, top: 56, bottom: 46 },
    xAxis: {
      type: "value",
      min: bounds[0],
      max: bounds[1],
      axisLabel: { formatter: (t) => fmt(t, 4), hideOverlap: true },
      name: "时间 / s",
      nameLocation: "middle",
      nameGap: 26,
    },
    yAxis: [
      { type: "value", min: fmin, max: fmax, name: "Hz" },
      {
        type: "value",
        scale: true,
        show: !!telemetry,
        name: telemetry?.name.split(" · ").at(-1) || "",
        axisLabel: { color: "#ad245c" },
      },
    ],
    series,
  });
}
function levels(row, axis, unit, band) {
  const r = row?.result;
  if (!r?.freq || state.params.method !== "welch")
    throw Error("请先选择 Welch PSD 并计算有效选区。");
  const factor =
    { g: 1 / 9.80665, µg: 1e6 / 9.80665, "°/s": 180 / Math.PI }[unit] || 1;
  const curves = [
    "PSD",
    "ASD",
    "累计 RMS（从直流起）",
    "三轴总 PSD",
    "功率谱（spectrum）",
  ].map((name, i) => ({
    name,
    unit: [
      "(" + unit + ")²/Hz",
      unit + "/√Hz",
      unit,
      "(" + unit + ")²/Hz",
      "(" + unit + ")²",
    ][i],
    xy: [],
  }));
  let sum = 0,
    power = 0,
    total = 0;
  const df = r.df;
  r.freq.forEach((f, i) => {
    const density = r.values[axis][i] * factor ** 2,
      all = r.values.reduce((a, v) => a + v[i], 0) * factor ** 2;
    const lo = i === 0 ? 0 : f - df / 2,
      hi = i === r.freq.length - 1 ? r.upper_hz : f + df / 2;
    const fraction =
      Math.max(0, Math.min(hi, band[1]) - Math.max(lo, band[0])) / (hi - lo);
    power += density * df * fraction;
    total += all * df * fraction;
    sum += density * df;
    if (hi >= band[0] && lo <= band[1])
      [
        density,
        Math.sqrt(density),
        Math.sqrt(sum),
        all,
        density * r.enbw_hz,
      ].forEach((y, j) => curves[j].xy.push([f, y]));
  });
  if (!curves[0].xy.length) throw Error("当前频段没有可用数据");
  if (r.enbw_hz == null) curves.pop();
  return {
    curves,
    notes: [
      fmt(Math.max(0, band[0])) +
        "–" +
        fmt(Math.min(band[1], r.upper_hz)) +
        " Hz · 轴 RMS " +
        Math.sqrt(power).toPrecision(5) +
        " " +
        unit +
        " · 三轴合成 RMS " +
        Math.sqrt(total).toPrecision(5) +
        " " +
        unit +
        " · ENBW " +
        fmt(r.enbw_hz, 4) +
        " Hz",
    ],
  };
}
async function runDiagnostic() {
  clearDiagnostic();
  const version = diagVersion,
    ds = active(),
    axis = Number($("diagAxis").value),
    mode = $("diagMode").value;
  const track = trackFor(ds, axis < 3 ? "gyro" : "accel"),
    row = state.rows.find((r) => r.ds === ds && r.key === track?.key);
  const band = state.ranges[axis],
    p = {
      ...state.params,
      id: ds.id,
      key: track.key,
      offset: ds.offset,
      axis: axis % 3,
      mode,
      band,
      actual_n: row?.result.nperseg,
      telemetry: $("telemetry").value,
    };
  try {
    if (["align", "transfer"].includes(mode)) {
      if (!$("paired").checked || !$("diagRef").value)
        throw Error("请选择参考输入并确认时间与轴方向对应。");
      const [i, key] = $("diagRef").value.split("/");
      Object.assign(p, {
        ref_id: state.sets[i].id,
        ref_key: key,
        ref_offset: state.sets[i].offset,
      });
      if (mode === "align" && state.sets[i] === ds)
        throw Error("同一数据集共用偏移；请将第二个输入作为独立数据集导入。");
    }
    $("diagNotes").textContent = "计算中…";
    const result =
      mode === "levels"
        ? levels(row, axis % 3, $("diagUnit").value, band)
        : await runTask("diagnose", p);
    if (version !== diagVersion) return;
    $("diagNotes").textContent = [
      ds.label + " · " + track.topic + " · " + AXES[axis],
      ...result.notes,
    ].join("\n");
    if (result.heat) drawSpectrogram(result.heat, result.curves[0]);
    else
      for (const c of result.curves)
        plotMeasurement(
          c,
          mode === "allan"
            ? "聚合时长 / s"
            : mode === "align"
              ? "滞后 / s"
              : "Hz",
        );
    if (result.offset_delta != null) {
      suggestedOffset = ds.offset + result.offset_delta;
      $("useOffset").hidden = false;
    }
  } catch (error) {
    if (version === diagVersion) $("diagNotes").textContent = error.message;
  }
}
function initDiagnostics() {
  replaceOptions(
    "diagAxis",
    AXES.map((v, i) => [String(i), v]),
  );
  for (const id of [
    "diagMode",
    "diagAxis",
    "diagRef",
    "telemetry",
    "diagUnit",
    "paired",
  ])
    $(id).onchange = () => {
      clearDiagnostic();
      updateDiagnosticControls();
    };
  $("diagRun").onclick = runDiagnostic;
  $("useOffset").onclick = () => {
    if (suggestedOffset != null) {
      $("offset").value = suggestedOffset;
      $("offset").onchange();
    }
  };
  window.addEventListener("resize", () =>
    diagnosticCharts.forEach((ch) => ch.resize()),
  );
}
