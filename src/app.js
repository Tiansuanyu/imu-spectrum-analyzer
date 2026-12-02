const message = (text) => {
  $("status").textContent = text;
};
const active = () => state.sets[state.active];
let analysisVersion = 0,
  waveVersion = 0,
  busy = false;
const waveCache = new Map();
function table(head, rows) {
  if (!rows.length) return '<p class="offmsg">暂无结果</p>';
  return (
    "<table><thead><tr>" +
    head.map((v) => "<th>" + esc(v) + "</th>").join("") +
    "</tr></thead><tbody>" +
    rows
      .map(
        (row) =>
          "<tr>" + row.map((v) => "<td>" + esc(v) + "</td>").join("") + "</tr>",
      )
      .join("") +
    "</tbody></table>"
  );
}
function addRecording(data, label) {
  const selected = {};
  for (const kind of ["gyro", "accel"]) {
    const options = data.tracks.filter((t) => t.kind === kind);
    selected[kind] =
      (options.find((t) => t.topic === "sensor_combined") || options[0])?.key ??
      "";
  }
  state.sets.push({
    ...data,
    selected,
    label: label || data.file,
    color: COLORS[state.sets.length % COLORS.length],
    offset: 0,
    hidden: false,
  });
}
function renderSources() {
  $("count").textContent = state.sets.length + " 个文件";
  const ds = active();
  $("removeSet").disabled = !ds || importsInProgress > 0;
  if (!ds) {
    for (const id of ["active", "gyro", "accel", "rename", "offset"]) {
      $(id).value = "";
      $(id).disabled = true;
      if ($(id).tagName === "SELECT") $(id).replaceChildren();
    }
    for (const id of ["rates", "summary", "timemeta", "quality"]) $(id).textContent = "";
    return;
  }
  for (const id of ["active", "rename", "offset", "gyro", "accel"])
    $(id).disabled = false;
  $("active").replaceChildren(
    ...state.sets.map((s, i) => new Option(s.label, i)),
  );
  $("active").value = state.active;
  $("rename").value = ds.label;
  $("offset").value = ds.offset;
  for (const kind of ["gyro", "accel"]) {
    $(kind).replaceChildren(
      new Option("不使用", ""),
      ...ds.tracks
        .filter((t) => t.kind === kind)
        .map(
          (t) =>
            new Option(
              t.topic + " [" + t.instance + "] · ID " + t.device,
              t.key,
            ),
        ),
    );
    $(kind).value = ds.selected[kind];
  }
  const max = Math.max(...ds.tracks.map((t) => t.quality.end)),
    min = Math.min(...ds.tracks.map((t) => t.quality.start));
  $("rates").textContent = ["gyro", "accel"]
    .map((kind) => {
      const track = trackFor(ds, kind);
      if (!track) return "";
      const q = track.quality;
      return (
        kind +
        " " +
        fmt(q.fs) +
        " Hz · " +
        q.samples +
        " 点 · " +
        q.gaps +
        " 个源时钟长间隔"
      );
    })
    .filter(Boolean)
    .join("　|　");
  $("summary").textContent =
    ds.file +
    " · " +
    ds.format +
    " · " +
    fmt(max - min) +
    " s · " +
    ds.tracks.length +
    " 组三轴通道" +
    (ds.format === "ULG" ? "" : " · " + ds.notes[0]) +
    (["gyro", "accel"].some(k => trackFor(ds, k)?.topic === "sensor_combined")
      ? " · sensor_combined 为积分周期平均输出，高频振动可能混叠。" : "");
  $("timemeta").textContent = ds.label + " · " + ds.origin;
  $("quality").innerHTML = state.sets
    .map(
      (s) =>
        "<p><strong>" +
        esc(s.label) +
        "</strong> · " +
        esc(s.file) +
        " · " +
        esc(s.origin) +
        "</p>" +
        table(
          [
            "通道 / 实例 / ID",
            "单位",
            "有效点 / 无效行",
            "间隔中位数折算 / FIFO 标称 Hz",
            "中位 / 最小 / 最大 Δt (ms)",
            "源时钟长间隔 / 不规则",
            "重复 / 倒退",
            "最长连续区间 (s) / 点数",
            "削波记录 X/Y/Z（全文件）",
            "源时间",
          ],
          s.tracks.map((t) => {
            const q = t.quality;
            return [
              t.kind + " · " + t.topic + " [" + t.instance + "] / " + t.device,
              t.unit,
              q.samples + " / " + q.invalid,
              fmt(q.fs) + " / " + (q.nominal_dt ? fmt(1 / q.nominal_dt) : "—"),
              [q.median_dt, q.min_dt, q.max_dt]
                .map((v) => (v === null ? "—" : fmt(v * 1000, 4)))
                .join(" / "),
              q.gaps + " / " + q.irregular,
              q.duplicates + " / " + q.backwards,
              q.longest.map((v) => fmt(v, 4)).join("–") + " / " + q.longest_n,
              q.clipping_xyz ? q.clipping_xyz.join("/") + " · " + q.clipping_source : "无相关字段",
              t.clock + " · " + t.frame,
            ];
          }),
        ) +
        "<p>" +
        esc(s.notes.join(" · ")) +
        "</p>",
    )
    .join("");
}
let waveTimer;
function scheduleWaveRefinement() {
  clearTimeout(waveTimer);
  waveTimer = setTimeout(() => loadWaves(true), 120);
}
async function loadWaves(refine = false) {
  const v = ++waveVersion,
    ds = active();
  if (!refine) {
    clearTimeout(waveTimer);
    state.waves = {};
    waveUpdate();
  }
  if (!ds) return;
  try {
    const pairs = await Promise.all(
      ["gyro", "accel"].map(async (kind) => {
        const t = trackFor(ds, kind);
        if (!t) return [kind, []];
        const path = ds.id + "/" + t.key;
        const wave = (bounds = {}) => runTask("wave", {id: ds.id, key: t.key, bounds});
        if (
          refine &&
          state.timeView[1] - state.timeView[0] <
            (t.quality.end - t.quality.start) * 0.95
        ) {
          const [start, end] = state.timeView.map((v) => v - ds.offset);
          return [kind, await wave({start, end})];
        }
        if (!waveCache.has(path))
          waveCache.set(
            path,
            wave().catch((e) => {
              waveCache.delete(path);
              throw e;
            }),
          );
        return [kind, await waveCache.get(path)];
      }),
    );
    if (v === waveVersion) {
      state.waves = Object.fromEntries(pairs);
      waveUpdate();
    }
  } catch (e) {
    if (v === waveVersion) message(e.message);
  }
}
function readParams() {
  const length = $("lengthMode").value;
  return {
    taper: $("taper").value, detrend: $("detrend").value,
    start: state.time[0],
    end: state.time[1],
    method: $("method").value,
    min_windows: length === "stable" ? 8 : 2,
    nperseg:
      length === "auto" || length === "stable"
        ? "auto"
        : length === "custom"
          ? $("nperseg").valueAsNumber
          : Number(length),
    strategy: $("strategy").value,
    overlap: Number($("overlap").value),
    target: $("target").valueAsNumber,
    radius: $("radius").valueAsNumber,
  };
}
function updateOutputs() {
  const disabled =
    busy || !state.rows.some((r) => r.result.freq && !r.ds.hidden);
  for (const id of ["png", "svg", "csv", "peaksCsv"]) $(id).disabled = disabled;
  $("integrity").disabled = !state.sets.length || busy;
}
async function calculate() {
  clearDiagnostic();
  const v = ++analysisVersion,
    p = readParams(),
    channels = [];
  for (const ds of state.sets) {
    for (const kind of ["gyro", "accel"]) {
      const track = trackFor(ds, kind);
      if (track) channels.push({ ds, track });
    }
  }
  busy = true;
  updateOutputs();
  $("specmeta").textContent = "计算中…";
  try {
    if (
      (p.method === "welch" &&
        p.nperseg !== "auto" &&
        (!Number.isInteger(p.nperseg) ||
          p.nperseg < 8 ||
          p.nperseg > 1048576)) ||
      !Number.isFinite(p.target) ||
      p.target < 0 ||
      !(p.radius > 0)
    )
      throw Error("请检查分段长度、目标频率与搜索半宽");
    const rows = await runTask("spectrum", {
      ...p,
      channels: channels.map(({ ds, track }) => ({
        id: ds.id,
        key: track.key,
        offset: ds.offset,
      })),
    });
    if (v !== analysisVersion) return;
    state.rows = rows.map((r, i) => ({ ...r, ...channels[i] }));
    state.params = p;
    refreshResults();
  } catch (e) {
    if (v === analysisVersion) {
      state.rows = [];
      state.params = null;
      refreshResults();
      message(e.message);
    }
  } finally {
    if (v === analysisVersion) {
      busy = false;
      updateOutputs();
    }
  }
}
function legend() {
  $("legend").replaceChildren(
    ...state.sets.map((ds) => {
      const b = document.createElement("button");
      b.className = ds.hidden ? "off" : "";
      b.setAttribute("aria-pressed", String(!ds.hidden));
      b.innerHTML =
        '<i class="swatch" style="background:' +
        ds.color +
        '"></i>' +
        esc(ds.label);
      b.onclick = () => {
        ds.hidden = !ds.hidden;
        refreshResults();
        updateOutputs();
      };
      return b;
    }),
  );
}
function sameSupport(row, reference) {
  const a = row.result,
    b = reference.result;
  if (
    a.nperseg !== b.nperseg ||
    a.freq.length !== b.freq.length ||
    Math.abs(a.df - b.df) > b.df * 1e-3 ||
    a.segments.length !== b.segments.length
  )
    return false;
  const offset = row.ds.offset - reference.ds.offset;
  return a.segments.every((part, i) => {
    const other = b.segments[i];
    return (
      part.clock_model === other.clock_model && part.resampled === other.resampled &&
      part.windows === other.windows &&
      part.used === other.used &&
      Math.abs(part.fs - other.fs) <= other.fs * 1e-3 &&
      Math.abs(part.start + offset - other.start) <= 1 / other.fs &&
      Math.abs(part.end + offset - other.end) <= 1 / other.fs
    );
  });
}
function warnings() {
  const visible = state.sets.filter((s) => !s.hidden);
  const msgs = visible.flatMap((s) =>
    s.notes
      .filter((n) => n.includes("无法解析"))
      .map((n) => s.file + " · " + n),
  );
  if (visible.length > 1)
    msgs.push(
      "多文件使用各自时钟原点和对齐偏移。请核实同一采集事件与工况，再做严格 A/B 比较。",
    );
  for (const kind of ["gyro", "accel"]) {
    const rows = state.rows.filter(
      (r) => !r.ds.hidden && r.track.kind === kind,
    );
    if (
      new Set(rows.map((r) => r.track.unit)).size > 1 ||
      (rows.length > 1 && rows.some((r) => r.track.unit === "UNKNOWN"))
    )
      msgs.push(kind + " 单位不一致或未声明，幅值与 PSD 不宜直接比较。");
    if (new Set(rows.map(r=>r.track.frame)).size > 1) msgs.push(kind + " 的来源坐标系不同，逐轴比较需核实轴对应关系。");
    const good = rows.filter((r) => r.result.freq);
    if (good.length && visible.length > good.length)
      msgs.push(kind + " 仅部分方案有频谱，比较不完整。");
    if (good.length > 1 && good.some((r) => !sameSupport(r, good[0])))
      msgs.push(
        kind +
          (state.params.method === "fft" ? " 的 FFT 宽带幅值底随样本长度变化；" : "") +
          " 的分段长度、频率网格、时钟处理或有效采样时段不同，不能作严格同条件消融。",
      );
    for (const r of rows) {
      if (r.result.error)
        msgs.push(r.ds.label + " · " + kind + "：" + r.result.error);
      else if (state.params.method === "welch" && r.result.windows === 1)
        msgs.push(
          r.ds.label + " · " + kind + "：仅 1 个 Welch 窗，谱估计稳定性有限。",
        );
      if (r.result.clipping_xyz?.some(count => count > 0))
        msgs.push(r.ds.label + " · " + kind + "：采用的样本含" + r.track.quality.clipping_source + "，谐波可能受影响。");
      if (r.result.windows > 1 && r.result.windows < 8 && state.params.method === "welch")
        msgs.push(kind + " 平均窗较少，峰与背景的差值易受随机波动影响。");
      if (
        r.result.freq &&
        state.ranges
          .slice(kind === "gyro" ? 0 : 3, kind === "gyro" ? 3 : 6)
          .some((v) => v[1] > frequencyLimit(r.result) + 0.0001)
      )
        msgs.push(
          r.ds.label +
            " · " +
            kind +
            " 仅覆盖到 " +
            fmt(frequencyLimit(r.result)) +
            " Hz。",
        );
    }
  }
  return [...new Set([...msgs, ...state.viewNotes])];
}
function renderWarnings() {
  $("warnings").textContent = warnings().join("\n");
}
function refreshResults() {
  const p = state.params;
  const visible = state.rows.filter((r) => !r.ds.hidden && r.result.freq);
  const ns = [...new Set(visible.map((r) => r.result.nperseg))];
  const lengthText =
    p?.nperseg === "auto"
      ? (p.min_windows === 8 ? "自动（优先平均）" : "自动") + (ns.length ? " N=" + ns.join("/") : "")
      : "N=" + p?.nperseg;
  $("specmeta").textContent = p
    ? (p.method === "fft"
        ? "FFT 幅值谱 · " + p.taper + " · 最长连续段"
        : "Welch PSD · " +
          lengthText +
          " · 重叠 " +
          fmt(p.overlap * 100) +
          "% · " +
          (p.strategy === "strict" ? "严格分析" : "标准分析")) +
      "  |  选区 " +
      (p.end - p.start).toFixed(2) +
      " s"
    : "暂无计算结果";
  const summaries = new Map();
  for (const r of visible) {
    const v = r.result;
    const stats =
      (p.method === "welch" ? "N=" + v.nperseg + " · " : "") +
      "选中 " +
      v.selected +
      " 点 · 实用 " +
      v.used +
      " 点 / " +
      fmt(v.used_duration, 3) +
      " s · 采用 " +
      v.used_segments +
      "/" +
      v.intervals +
      " 段" +
      (p.method === "welch" ? " · " + v.windows + " 窗" : "") +
      " · Δf " +
      fmt(v.df, 3) +
      " Hz · " +
      (v.resampled ? "已重采样" : "原采样") +
      (v.segments.some(part => part.clock_model === "fifo_anchor_fit") ? " · FIFO 包锚点拟合" : "") +
      (v.edof ? " · 有效自由度 " + fmt(v.edof, 1) : "") +
      (v.psd_ci90_factors ? " · 白噪声内部固定频点 90% 区间 ×" +
        v.psd_ci90_factors.map(x => fmt(x, 2)).join("–") : "");
    if (!summaries.has(stats)) summaries.set(stats, []);
    summaries.get(stats).push(r.ds.label + " " + r.track.kind);
  }
  $("support").textContent = [...summaries]
    .map(([stats, labels]) =>
      summaries.size === 1 ? stats : labels.join(" / ") + "：" + stats,
    )
    .join("\n");
  $("peakmeta").textContent = p
    ? "目标 " +
      fmt(p.target) +
      " ± " +
      fmt(p.radius) +
      " Hz · " + (p.method === "welch"
        ? "比较同一频带的振动量请看频带 RMS。主瓣 RMS 含当前窗型主瓣频点的信号与噪声。"
        : "FFT 显示频点的峰值幅度；偏离频点的正弦幅值可能偏低。") +
      " 突出度是峰与局部背景均值的比值，随机噪声也可产生局部峰。"
    : "峰值与相邻频带的平均背景比较";
  state.viewNotes = [];
  for (let i = 0; i < 6; i++) {
    const cap = finiteRange(i),
      old = state.caps[i],
      [lo, hi] = state.ranges[i];
    state.caps[i] = cap;
    state.ranges[i] =
      (lo === 0 && Math.abs(hi - old) < 0.00001) || hi <= lo
        ? [0, cap]
        : clampView(lo, hi, 0, cap);
    specUpdate(i);
  }
  focusPanel(state.focus);
  legend();
  renderWarnings();
  renderTables();
}
function peakRows() {
  const rows = [];
  for (let i = 0; i < 6; i++)
    for (const r of axisRows(i)) {
      const peak = r.peaks[i % 3];
      rows.push([
        r,
        i,
        peak || { reason: r.result.error, background_bands: [] },
      ]);
    }
  return rows;
}
function renderTables() {
  updateDiagnosticControls();
  $("usage").innerHTML = table(
    [
      "数据集 / 通道",
      "选区样本",
      "采用段 / 总段",
      "实际 N",
      "实际使用点",
      "使用时段外界 / s",
      "实际 Hz",
      "Δf / Hz",
      "FFT / Welch 窗数",
      "处理说明",
    ],
    state.rows.map((r) => [
      r.ds.label + " / " + r.track.kind,
      r.result.selected,
      r.result.used_segments + " / " + r.result.intervals,
      r.result.nperseg ?? "—",
      r.result.used,
      r.result.used_range?.map((v) => fmt(v + r.ds.offset, 5)).join("–"),
      r.result.fs_min < r.result.fs ? fmt(r.result.fs_min, 4) + "–" + fmt(r.result.fs, 4) : fmt(r.result.fs, 4),
      fmt(r.result.df, 5),
      r.result.windows,
      [...r.result.notes, r.result.error].filter(Boolean).join(" · ") ||
        "原始等间隔样本",
    ]),
  );
  $("peakTable").innerHTML = table(
    [
      "方案",
      "轴",
      "峰所在频点 / Hz",
      state.params?.method === "fft" ? "频点幅值（峰值）" : "峰处 PSD",
      "背景均值",
      "线性单位",
      "突出度 / dB",
      ...(state.params?.method === "welch" ? ["目标频带 RMS", "峰主瓣 RMS", "RMS 单位"] : []),
      state.params?.method === "fft" ? "Hann 插值 Hz / 峰幅" : "主瓣 / 噪声带宽 (dB)",
      "背景频带 / Hz",
      "说明",
    ],
    peakRows().map(([r, i, p]) => [
      r.ds.label,
      AXES[i],
      fmt(p.frequency, binDigits(r.result.df)),
      p.value?.toPrecision(5),
      p.background?.toPrecision(5),
      measure(r.track.unit, state.params.method),
      fmt(p.prominence_db, 1),
      ...(state.params?.method === "welch" ? [p.band_rms?.toPrecision(4), p.lobe_rms?.toPrecision(4), r.track.unit] : []),
      state.params?.method === "fft" ? (p.interpolated_hz == null ? "—" : fmt(p.interpolated_hz, 3) + " / " + p.interpolated_amplitude.toPrecision(4)) : fmt(p.lobe_to_noise_db, 1),
      bandsText(p),
      [p.reason, p.band_rms != null && !p.band_complete ? "目标频带仅部分覆盖" : ""].filter(Boolean).join(" · "),
    ]),
  );
}
function bandsText(p) {
  return p.background_bands
    .map((pair) => pair.map((v) => fmt(v, 5)).join("–"))
    .join(" / ");
}
function chooseTime(a, b) {
  if (!Number.isFinite(a + b) || a >= b) {
    message("时间起点必须小于终点");
    return;
  }
  message("");
  state.time = [a, b];
  $("start").value = a;
  $("end").value = b;
  waveUpdate();
  return calculate();
}
async function activate(index, first = false) {
  state.active = index;
  state.timeView = extent();
  renderSources();
  if (
    first ||
    state.time[0] >= state.timeView[1] ||
    state.time[1] <= state.timeView[0]
  ) {
    state.time = [...state.timeView];
    [$("start").value, $("end").value] = state.time;
  }
  await Promise.all([loadWaves(), calculate()]);
}
let importsInProgress = 0;
async function importing(fn) {
  importsInProgress++;
  $("removeSet").disabled = true;
  try { await fn(); }
  finally { importsInProgress--; $("removeSet").disabled = importsInProgress > 0 || !active(); }
}
async function upload(files) {
  if (!files.length) return;
  const first = !state.sets.length,
    initial = state.sets.length,
    errors = [];
  for (const file of files) {
    message("正在读取 " + file.name + " …");
    const options = {time_unit: $("tu").value, gyro_unit: $("gu").value, accel_unit: $("au").value};
    if ($("clockMode").value !== "source") Object.assign(options, {clock_mode: $("clockMode").value, nominal_hz: $("nominalHz").valueAsNumber});
    try {
      addRecording(await runTask("import", {file, options}));
    } catch (e) {
      errors.push(file.name + " · " + e.message);
    }
  }
  message(errors.join("\n"));
  if (state.sets.length > initial) await activate(initial, first);
  $("files").value = "";
}
function download(blob, name) {
  const url = URL.createObjectURL(blob),
    a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}
function csvCell(v) {
  return '"' + String(v ?? "").replaceAll('"', '""') + '"';
}
function exportCsv(peak) {
  const p = state.params;
  const header = [
    "dataset",
    "filename",
    "topic",
    "instance",
    "device_id",
    "axis",
    "source_clock",
    "origin",
    "offset_s",
    "selection_start_s",
    "selection_end_s",
    "used_start_file_s",
    "used_end_file_s",
    "selected_samples",
    "used_samples",
    "windows",
    "resampled",
    "fs_hz",
    "method",
    "window",
    "nperseg",
    "overlap",
    "view_lo_hz",
    "view_hi_hz",
    "linear_unit",
    "display_scale", "detrend",
    "auto_target_windows", "effective_dof", "psd_ci90_factor_low", "psd_ci90_factor_high",
    "strategy", "length_mode", "used_segments", "used_duration_s", "df_hz", "min_segment_fs_hz",
  ];
  const extra = peak
    ? [
        "target_hz",
        "search_halfwidth_hz",
        "peak_hz",
        "peak_linear",
        "background_linear",
        "prominence_db",
        "background_bands_hz",
        "background_bins",
        "enbw_hz", "lobe_to_noise_db", "hann_interpolated_hz", "hann_interpolated_amplitude",
        "band_power", "band_rms", "band_complete", "peak_lobe_rms", "rms_unit",
        "status",
      ]
    : ["frequency_hz", "value_linear", "value_display", "asd", "asd_unit"];
  const lines = [[...header, ...extra].join(",") + "\r\n"];
  for (const [r, i, k] of peakRows()) {
    const v = r.result,
      prefix =
        [
          r.ds.label,
          r.ds.file,
          r.track.topic,
          r.track.instance,
          r.track.device,
          AXES[i],
          r.track.clock,
          r.ds.origin,
          r.ds.offset,
          p.start,
          p.end,
          ...(v.used_range || [null, null]),
          v.selected,
          v.used,
          v.windows,
          v.resampled,
          v.fs,
          p.method,
          p.taper === "hann" ? "Hann" : p.taper,
          p.method === "welch" ? v.nperseg : "",
          p.method === "welch" ? p.overlap : "",
          ...state.ranges[i],
          measure(r.track.unit, p.method),
          $("scale").value, p.detrend,
          p.method === "welch" && p.nperseg === "auto" ? p.min_windows : "", v.edof, ...(v.psd_ci90_factors || [null, null]),
          p.strategy, p.method === "fft" ? "" : p.nperseg === "auto" ? "auto" : "manual",
          v.used_segments, v.used_duration, v.df, v.fs_min,
        ]
          .map(csvCell)
          .join(",") + ",";
    if (peak)
      lines.push(
        prefix +
          [
            p.target,
            p.radius,
            k.frequency,
            k.value,
            k.background,
            k.prominence_db,
            bandsText(k),
            k.background_bins,
            v.enbw_hz, k.lobe_to_noise_db, k.interpolated_hz, k.interpolated_amplitude,
            k.band_power, k.band_rms, k.band_rms == null ? null : k.band_complete, k.lobe_rms, p.method === "welch" ? r.track.unit : "",
            k.reason,
          ]
            .map(csvCell)
            .join(",") +
          "\r\n",
      );
    else if (v.freq) {
      const [lo, hi] = state.ranges[i];
      // A computed FFT bin and the same viewport edge can differ by one ULP.
      const edgeTolerance = 2 * Number.EPSILON * Math.max(1, Math.abs(lo), Math.abs(hi));
      for (
        let j = lowerBound(v.freq, lo - edgeTolerance);
        j < v.freq.length && v.freq[j] <= hi + edgeTolerance;
        j++
      ) {
        const y = v.values[i % 3][j];
        lines.push(prefix + [v.freq[j], y, scaled(y) ?? "", p.method === "welch" ? Math.sqrt(y) : "", p.method === "welch" ? csvCell(r.track.unit + "/√Hz") : ""].join(",") + "\r\n");
      }
    }
  }
  download(
    new Blob(["\uFEFF", ...lines], { type: "text/csv;charset=utf-8" }),
    peak ? "imu-peaks.csv" : "imu-spectrum.csv",
  );
}
function exportSummary() {
  const payload = {
    selection: state.params,
    frequency_ranges: state.ranges,
    files: state.sets.map(
      ({
        id,
        file,
        format,
        label,
        origin,
        notes,
        tracks,
        selected,
        offset,
      }) => ({
        id,
        file,
        format,
        label,
        origin,
        notes,
        tracks,
        selected,
        offset,
      }),
    ),
    usage: state.rows.map((r) => {
      const { values, freq, blocks, ...usage } = r.result;
      return { dataset: r.ds.label, track: r.key, ...usage };
    }),
    warnings: warnings(),
  };
  download(
    new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" }),
    "imu-integrity.json",
  );
}
async function exportFigure(type) {
  const p = state.params,
    width = 1500,
    cell = 500,
    cellH = 258;
  const rows = state.rows.filter((r) => !r.ds.hidden);
  // Give long filenames, source metadata, and comparison warnings their own lines.
  const notes = rows.map(
    (r) =>
      r.ds.label +
      " · " +
      r.ds.file +
      " · " +
      r.track.topic +
      " [" +
      r.track.instance +
      "] " +
      r.track.kind +
      " · ID " +
      r.track.device +
      " · " +
      fmt(r.result.fs, 4) +
      " Hz · 时段外界 " +
      (r.result.used_range?.map((v) => fmt(v, 4)).join("–") || "—") +
      " s · 使用 " +
      r.result.used +
      " 点 · " + r.result.used_segments + " 段 · " +
      (p.method === "welch" ? "N=" + r.result.nperseg + " · " + r.result.windows + " 窗 · " : "") + "Δf " +
      fmt(r.result.df, 4) +
      " Hz · 偏移 " +
      r.ds.offset +
      " s",
  );
  const foot = warnings();
  const text = (x, y, line, size = 16, color = "#28474b") =>
    '<text x="' +
    x +
    '" y="' +
    y +
    '" font-family="sans-serif" font-size="' +
    size +
    '" fill="' +
    color +
    '">' +
    esc(line) +
    "</text>";
  const top = 85 + 24 * notes.length,
    h = top + 2 * cellH + 25 * (foot.length + 1);
  let svg =
    '<svg xmlns="http://www.w3.org/2000/svg" width="' +
    width +
    '" height="' +
    h +
    '"><rect width="100%" height="100%" fill="white"/>' +
    text(20, 32, "IMU Spectrum Analyzer", 25) +
    text(
      20,
      60,
      $("specmeta").textContent +
        " · 纵轴 " +
        $("scale").value +
        " · 目标 " +
        p.target +
        " ± " +
        p.radius +
        " Hz",
    );
  notes.forEach((n, i) => {
    svg += text(20, 85 + 24 * i, n, 15, rows[i].ds.color);
  });
  specCharts.forEach((ch, i) => {
    const x = (i % 3) * cell,
      y = top + Math.floor(i / 3) * cellH;
    svg +=
      text(x + 15, y + 23, AXES[i] + " · " + $("band" + i).textContent, 18) +
      '<svg x="' +
      x +
      '" y="' +
      (y + 32) +
      '" width="490" height="187" viewBox="0 0 ' +
      ch.getWidth() +
      " " +
      ch.getHeight() +
      '">' +
      ch
        .renderToSVGString()
        .replace(/^<svg[^>]*>/, "")
        .replace(/<\/svg>$/, "") +
      "</svg>" +
      text(x + 15, y + 245, $("note" + i).textContent, 14);
  });
  foot.forEach((s, i) => {
    svg += text(20, top + 2 * cellH + 20 + i * 25, s, 14);
  });
  const blob = new Blob([svg + "</svg>"], {
    type: "image/svg+xml;charset=utf-8",
  });
  if (type === "svg") {
    download(blob, "imu-spectrum.svg");
    return;
  }
  const url = URL.createObjectURL(blob);
  try {
    const img = new Image();
    img.src = url;
    await img.decode();
    const c = document.createElement("canvas");
    c.width = width;
    c.height = h;
    c.getContext("2d").drawImage(img, 0, 0);
    const png = await new Promise((resolve) => c.toBlob(resolve));
    if (!png) throw Error("PNG 编码失败");
    download(png, "imu-spectrum.png");
  } catch (e) {
    message("导出失败：" + e.message);
  } finally {
    URL.revokeObjectURL(url);
  }
}
function init() {
  initDiagnostics();
  initCharts();
  updateOutputs();
  renderTables();
  $("demo").onclick = () => importing(async () => {
    try {
      const first = !state.sets.length,
        index = state.sets.length;
      message("正在加载本地计算引擎与模拟示例…");
      const options = {time_unit: "s", gyro_unit: "rad/s", accel_unit: "m/s²"};
      const samples = [];
      for (const name of ["01_Baseline.csv", "02_3rd.csv", "03_4th.csv"]) {
        const r = await fetch("./examples/" + name);
        if (!r.ok) throw Error("示例加载失败 " + name);
        const file = new File([await r.blob()], name);
        samples.push(await runTask("import", {file, options}));
      }
      samples.forEach((s, i) => addRecording(s, ["Baseline · 模拟", "3rd · 模拟", "4th · 模拟"][i]));
      message("");
      await activate(index, first);
    } catch (e) {
      message(e.message);
    }
  });
  $("files").onchange = (e) => importing(() => upload([...e.target.files]));
  const drop = $("drop");
  drop.onkeydown = (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      $("files").click();
    }
  };
  drop.ondragover = (e) => {
    e.preventDefault();
    drop.classList.add("over");
  };
  drop.ondragleave = () => drop.classList.remove("over");
  drop.ondrop = (e) => {
    e.preventDefault();
    drop.classList.remove("over");
    const files = [...e.dataTransfer.files];
    importing(() => upload(files));
  };
  $("removeSet").onclick = async () => {
    const [removed] = state.sets.splice(state.active, 1);
    if (!state.sets.some(ds => ds.id === removed.id)) {
      for (const key of waveCache.keys()) if (key.startsWith(removed.id + "/")) waveCache.delete(key);
      runTask("forget", {id: removed.id}).catch(e => message(e.message));
    }
    await activate(Math.max(0, Math.min(state.active, state.sets.length - 1)), !state.sets.length);
  };
  $("active").onchange = () => activate(Number($("active").value));
  $("rename").onchange = () => {
    active().label = $("rename").value.trim() || active().file;
    renderSources();
    refreshResults();
  };
  $("offset").onchange = () => {
    const delta = $("offset").valueAsNumber;
    if (!Number.isFinite(delta)) {
      message("请输入有限时间偏移");
      return;
    }
    active().offset = delta;
    activate(state.active);
  };
  for (const k of ["gyro", "accel"])
    $(k).onchange = () => {
      active().selected[k] = $(k).value;
      activate(state.active);
    };
  for (const [id, mode] of [
    ["timeBrush", "brush"],
    ["timePan", "pan"],
  ])
    $(id).onclick = () => {
      state.timeMode = mode;
      $("timeBrush").setAttribute("aria-pressed", mode === "brush");
      $("timePan").setAttribute("aria-pressed", mode === "pan");
    };
  $("timeReset").onclick = () => {
    state.timeView = extent();
    waveUpdate();
    scheduleWaveRefinement();
  };
  $("applyTime").onclick = () =>
    chooseTime($("start").valueAsNumber, $("end").valueAsNumber);
  for (const id of ["start", "end"])
    $(id).onkeydown = (e) => {
      if (e.key === "Enter") $("applyTime").click();
    };
  for (const id of ["taper", "detrend", "method", "lengthMode", "nperseg", "strategy", "overlap", "target", "radius"])
    $(id).onchange = () => {
      const fft = $("method").value === "fft";
      $("lengthMode").disabled = $("overlap").disabled = fft;
      $("customLength").hidden = fft || $("lengthMode").value !== "custom";
      calculate();
    };
  $("confidence").onchange = $("logFreq").onchange = $("scale").onchange = () => specCharts.forEach((_, i) => specUpdate(i));
  $("presets").onclick = (e) => {
    const b = e.target.dataset.band;
    if (!b) return;
    if (b === "full") setBand(state.focus, 0, 0, { full: true });
    else setBand(state.focus, ...b.split(",").map(Number));
  };
  $("applyFreq").onclick = () =>
    setBand(state.focus, $("lo").valueAsNumber, $("hi").valueAsNumber);
  $("sync").onchange = () => {
    if ($("sync").checked && state.caps[state.focus])
      setBand(state.focus, ...state.ranges[state.focus]);
  };
  $("csv").onclick = () => exportCsv(false);
  $("peaksCsv").onclick = () => exportCsv(true);
  $("integrity").onclick = exportSummary;
  $("svg").onclick = () => exportFigure("svg");
  $("png").onclick = () => exportFigure("png");
}
init();
