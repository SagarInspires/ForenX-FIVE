"use strict";

const $ = id => document.getElementById(id);
const canvas = $("canvas");
const context = canvas.getContext("2d");
const fields = ["rx", "ry", "rw", "rh"].map($);
const labels = {
  source: "Source view", analysis: "Degradation analysis", ocr: "OCR candidates",
  comparison_export: "Comparison presentation", presentation_export: "Annotated presentation", stabilize: "Stabilized video", annotation: "Presentation annotation", measurement: "Measurement",
  plate_candidates: "Plate restoration candidates", review: "Examiner review", frames: "Extracted frame", fusion: "Aligned frame fusion"
};
const paramsLabels = {
  noise: "Wiener regularization", iterations: "Richardson–Lucy iterations",
  angle: "Angle clockwise (°)", length: "Length (px)", radius: "PSF radius (px)",
  scale: "Illumination scale (px)", clip: "CLAHE clip limit", threshold: "Threshold"
};
const tips = {
  motion: "Set blur length and direction. Degradation analysis can suggest a starting point.",
  spatial_motion: "Draw a rectangle and trace its blur. Capture each patch before applying the local kernels.",
  trajectory: "Click to add points along the blur path in exposure order. Drag a point to edit it. Select an ROI for a local kernel.",
  optical: "Estimate the blur radius and use regularization to limit ringing.",
  retinex: "Lift shadow regions using a local illumination estimate.",
  rain: "Set the direction of the streaks. Confidence weighting reduces changes near stable edges.",
  glare: "Compress highlights and their surroundings. Fully clipped detail is unavailable.",
  denoise: "Reduce sensor noise before stronger restoration.",
  contrast: "Enhance local luminance contrast.",
  levels: "Set input black and white points and change midtone gamma.",
  unsharp: "Increase edge contrast using a blurred reference.",
  crop: "Draw the crop on Before in comparison mode, then apply to view the result on After.",
  resize: "Scale the view with uniform pixel interpolation.",
  perspective: "Mark top-left, top-right, bottom-right and bottom-left corners in that order.",
  ai: "AI-assisted candidate. Generated detail requires comparison with the original."
};

let config = {tools: {}, models: [], ocr: false};
let current = null;
let active = null;
let selected = null;
let bitmap = null;
let roi = null;
let polygons = [];
let draft = [];
let wheelZoom = null;
let viewMode = "after";
let calibration = null;
let overlays = true;
let previewURL = null;
let blurPatches = [];
let points = [];
let mode = "roi";
let gesture = null;
let busy = false;
let studioIdle = Promise.resolve();
let operation = "motion";
const toolButtons = new Map();
const panelButtons = new Map();
let activePanel;
const toolGroups = [
  ["Spatial filters", ["gaussian", "median", "bilateral", "mean", "box", "denoise", "adaptive_median",
    "unsharp", "laplacian", "high_boost", "contrast", "equalize", "brightness", "gamma", "levels",
    "threshold", "adaptive_threshold", "edges", "erode", "dilate", "opening", "closing"]],
  ["Fourier (FFT)", ["fft", "phase", "inverse_fft", "low_pass", "high_pass", "band_pass", "band_stop", "notch", "fft_sharpen"]],
  ["Deblurring", ["motion", "trajectory", "spatial_motion", "optical"]],
  ["Lighting and contrast", ["retinex", "ssr", "msr", "msrcr", "glare", "glare_mask", "contrast", "levels", "adaptive_gamma", "white_balance", "color_balance", "shadows", "dehaze"]],
  ["Weather", ["rain", "rain_mask", "rain_inpaint"]],
  ["Geometry", ["perspective", "crop", "resize", "rotate", "flip_h", "flip_v", "translate", "scale_axes", "shear", "deskew", "affine"]],
  ["Authenticity", ["ela", "noise_map", "histogram", "jpeg_blocks", "copy_move"]],
  ["AI-assisted restoration", ["ai"]]
];
const toolEditor = elementEditor();

function elementEditor() {
  const editor = document.createElement("div");
  editor.className = "tool-editor";
  return editor;
}

const caseURL = () => "/api/cases/" + current.id;
const imageURL = id => caseURL() + "/image/" + id;
const title = kind => labels[kind] || config.tools[kind]?.[0] || kind;
const element = (tag, value) => {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  return node;
};

async function request(url, body, raw = false) {
  const options = body === undefined ? {} : {
    method: "POST", headers: {"X-Workbench": "1"}, body: raw ? body : JSON.stringify(body)
  };
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
}

function status(message, error = false) {
  $("status").textContent = message;
  $("status").dataset.error = String(error);
}

async function execute(message, action) {
  if (busy) return;
  busy = true;
  let finish;
  studioIdle = new Promise(resolve => { finish = resolve; });
  $("controls").disabled = true;
  $("upload").disabled = true;
  $("cases").disabled = true;
  $("history").inert = true;
  status(message);
  try {
    await action();
    status("Ready");
  } catch (error) {
    status(error.message, true);
  } finally {
    busy = false;
    $("controls").disabled = !active || !bitmap;
    drawBeforeCrop();
    $("upload").disabled = false;
    $("cases").disabled = false;
    $("history").inert = false;
    finish();
  }
}

async function refreshCases() {
  const all = await request("/api/cases");
  const rows = all.filter(row => (row.investigation_id || "") === $("investigation").value);
  $("cases").replaceChildren(new Option(rows.length ? "Select evidence…" : "No evidence imported", ""));
  for (const row of rows) {
    $("cases").append(new Option(row.name + " · " + row.sha256.slice(0, 8), row.id));
  }
  $("cases").value = current?.id || "";
  return rows;
}

function selectedHistory() {
  $("history").replaceChildren(...current.versions.slice().reverse().map((version) => {
    const button = element("button");
    button.setAttribute("aria-pressed", String(version.id === selected?.id));
    button.append(element("span", title(version.kind) + (version.meta.ai_assisted && version.kind !== "ai" ? " · AI lineage" : "")),
      element("small", new Date(version.created).toLocaleString() + " · " + version.id.slice(0, 8)));
    button.addEventListener("click", () => execute("Loading recorded result…", () => showVersion(version)));
    return button;
  }));
}

async function openCase(id, versionId) {
  const changed = id !== current?.id;
  current = await request("/api/cases/" + id);
  $("cases").value = current.id;
  const {width, height, frames, fps} = current.info;
  $("evidence").replaceChildren(element("p", current.media + " · " + width + " × " + height),
    element("h3", "Original SHA-256"), element("code", current.sha256));
  const metadata = element("details");
  metadata.append(element("summary", "File metadata"), element("pre", JSON.stringify(current.info, null, 2)));
  $("evidence").append(metadata);
  $("downloads").hidden = false;
  $("sourceDownload").href = caseURL() + "/source";
  $("auditDownload").href = caseURL() + "/audit";
  $("reportDownload").href = caseURL() + "/report";
  for (const panel of [$("videoTools"), $("stabilization")]) {
    panelButtons.get(panel).hidden = current.media !== "video";
    if (current.media !== "video" && activePanel === panel) showPanel(panelButtons.keys().next().value);
  }
  refreshToolPicker();
  $("videoMeta").textContent = (frames || "Unknown") + " frames · " + (fps ? fps.toFixed(2) + " fps" : "unknown rate");
  if (changed) {
    $("frameIndices").value = "0";
    $("frameMotion").value = "";
    $("trackingPoints").value = "";
  }
  const version = current.versions.find(row => row.id === versionId) || current.versions.at(-1);
  await showVersion(version, changed);
}

function lookup(id) {
  return current.versions.find(row => row.id === id);
}

function reference(version) {
  if (version.meta.comparison) return lookup(version.meta.comparison);
  while (version.parent && version.kind !== "frames" && version.kind !== "source") {
    version = lookup(version.parent);
    if (version.meta.comparison) return lookup(version.meta.comparison);
  }
  return version;
}

async function showVersion(version, force = false) {
  const imageVersion = version.has_image ? version : lookup(version.parent);
  if (force || imageVersion.id !== active?.id || !bitmap) {
    const image = new Image();
    image.src = imageURL(imageVersion.id);
    await image.decode();
    bitmap = image;
    active = imageVersion;
    calibration = null;
    blurPatches = [];
    roi = null;
    polygons = [];
    draft = [];
    points = [];
    $("invertROI").checked = false;
    canvas.width = bitmap.naturalWidth;
    canvas.height = bitmap.naturalHeight;
    syncBefore();
    $("afterName").textContent = title(active.kind) + (active.meta.ai_assisted ? " · AI-assisted candidate" : "");
    $("viewNote").textContent = current.name + " · " + canvas.width + " × " + canvas.height + " px";
    $("outputDownload").href = imageURL(active.id) + "?download";
    $("reviewText").value = "";
    $("reviewNote").value = "";
    $("decision").value = "inconclusive";
  }
  selected = version;
  if (!version.has_image) {
    const saved = version.meta.roi;
    polygons = saved?.polygons || [];
    roi = Array.isArray(saved) ? saved : null;
    $("invertROI").checked = Boolean(saved?.invert);
  }
  if (version.kind === "review") {
    $("reviewText").value = version.meta.text;
    $("reviewNote").value = version.meta.note;
    $("decision").value = version.meta.status;
  }
  $("videoViews").hidden = true;
  $("inputVideo").pause();
  $("outputVideo").pause();
  $("playbackToggle").hidden = current.media !== "video";
  $("videoDownload").hidden = !active.meta.video_sha256;
  if (active.meta.video_sha256) $("videoDownload").href = caseURL() + "/video/" + active.id + "?download";
  $("empty").hidden = true;
  $("views").hidden = false;
  $("selectionBar").hidden = false;
  selectedHistory();
  syncFields();
  draw();
  fit();
  showRecord(version);
}

function showRecord(version) {
  const record = $("record");
  const meta = version.meta;
  record.hidden = false;
  record.replaceChildren(element("h2", title(version.kind)));
  if (config.tools[version.kind] && meta.params && version.parent && version.kind !== "ai") {
    const retry = element("button", "Reuse settings on input");
    retry.addEventListener("click", () => execute("Loading recorded settings?", async () => {
      await showVersion(lookup(version.parent));
      selectTool(version.kind);
      if (version.kind === "spatial_motion") { blurPatches = meta.params.patches || []; renderParams(); }
      for (const field of toolEditor.querySelectorAll("[data-parameter]")) {
        const value = meta.params[field.dataset.parameter];
        if (value !== undefined) field.value = value;
      }
      roi = Array.isArray(meta.roi) ? meta.roi : null;
      polygons = meta.roi?.polygons || [];
      $("invertROI").checked = Boolean(meta.roi?.invert);
      points = meta.params.points || [];
      syncFields();
      draw();
    }));
    record.append(retry);
  }
  if (meta.ai_assisted) record.append(element("p", "AI-assisted candidate · compare any generated detail with the original evidence."));
  if (meta.note) record.append(element("p", meta.note));
  if (meta.measurement) record.append(element("p", meta.measurement.value.toFixed(3) + " " + meta.measurement.unit));
  if (version.kind === "histogram" && meta.diagnostics?.red) {
    const chart = element("canvas");
    chart.width = 512;
    chart.height = 140;
    const plot = chart.getContext("2d");
    const maximum = Math.max(1, ...["red", "green", "blue"].flatMap(channel => meta.diagnostics[channel]));
    for (const [channel, color] of [["red", "#ff7676"], ["green", "#67f0a2"], ["blue", "#82a8fc"]]) {
      plot.strokeStyle = color;
      plot.beginPath();
      meta.diagnostics[channel].forEach((value, index) => {
        const y = 139 - Math.sqrt(value / maximum) * 138;
        if (index) plot.lineTo(index * 2, y);
        else plot.moveTo(0, y);
      });
      plot.stroke();
    }
    chart.setAttribute("aria-label", "Channel histogram with square-root count scaling");
    record.append(chart);
  }
  if (meta.diagnostics?.note) record.append(element("p", meta.diagnostics.note));
  if (meta.diagnostics?.hints?.length) {
    const list = element("ul");
    list.append(...meta.diagnostics.hints.map(hint => element("li", hint)));
    record.append(list);
  }
  if (meta.diagnostics?.motion_candidate) {
    const candidate = meta.diagnostics.motion_candidate;
    const use = element("button", "Try " + candidate.length + " px at " + candidate.angle + "°");
    use.addEventListener("click", () => {
      selectTool("motion");
      $("param-length").value = candidate.length;
      $("param-angle").value = candidate.angle;
    });
    record.append(use);
  }
  if (meta.diagnostics?.defocus_candidate) {
    const radius = meta.diagnostics.defocus_candidate.radius;
    const use = element("button", "Try defocus radius " + radius.toFixed(2) + " px");
    use.addEventListener("click", () => {
      selectTool("optical");
      $("param-radius").value = radius.toFixed(2);
    });
    record.append(use);
  }
  if (meta.candidate_ids?.length) {
    const gallery = element("div");
    gallery.className = "candidate-gallery";
    for (const id of [version.parent, ...meta.candidate_ids]) {
      const candidate = lookup(id);
      const button = element("button");
      const preview = element("img");
      preview.loading = "lazy";
      preview.src = imageURL(id);
      preview.alt = candidate.id === version.parent ? "Input evidence" : title(candidate.kind);
      if (Array.isArray(meta.roi)) {
        const [x, y, w, h] = meta.roi;
        const tile = element("canvas");
        const scale = Math.min(1, 160 / w, 95 / h);
        tile.width = Math.max(1, Math.round(w * scale));
        tile.height = Math.max(1, Math.round(h * scale));
        tile.setAttribute("aria-label", preview.alt);
        preview.addEventListener("load", () => tile.getContext("2d").drawImage(preview, x, y, w, h, 0, 0, tile.width, tile.height));
        preview.loading = "eager";
        button.append(tile);
      } else button.append(preview);
      button.append(element("span", preview.alt));
      button.addEventListener("click", () => execute("Opening candidate?", () => showVersion(candidate)));
      gallery.append(button);
    }
    record.append(gallery);
  }
  const kernels = meta.psf ? [meta.psf] : (meta.params?.patches || []).map(patch => patch.psf);
  for (const [index, matrix] of kernels.entries()) {
    const kernel = element("canvas");
    const size = matrix.length;
    kernel.setAttribute("aria-label", "Point spread function " + (index + 1));
    kernel.width = kernel.height = size;
    kernel.className = "psf-preview";
    const ctx = kernel.getContext("2d");
    const pixels = ctx.createImageData(size, size);
    const maximum = Math.max(...matrix.map(row => Math.max(...row)));
    matrix.forEach((row, y) => row.forEach((value, x) => {
      const i = 4 * (y * size + x);
      pixels.data.set([255 * value / maximum, 255 * value / maximum, 255 * value / maximum, 255], i);
    }));
    ctx.putImageData(pixels, 0, 0);
    record.append(kernel);
  }
  if (version.kind === "ocr") {
    if (!meta.candidates.length) record.append(element("p", "No plate candidates returned."));
    for (const candidate of meta.candidates) {
      const item = element("p");
      const pick = element("button", candidate.text);
      pick.addEventListener("click", () => {
        showPanel($("review"));
        $("reviewText").value = candidate.text;
        $("reviewText").focus();
      });
      item.append(pick, document.createTextNode(" · OCR score " + candidate.confidence + "/100 · " +
        candidate.variants.map(variant => variant.preprocessing).join(", ")));
      record.append(item);
    }
  }
  if (version.kind === "review") {
    record.append(element("p", meta.status + (meta.text ? " · " + meta.text : "")));
  }
  const details = element("details");
  details.append(element("summary", "Parameters and provenance"),
    element("pre", JSON.stringify({id: version.id, parent: version.parent, utc: version.created, ...meta}, null, 2)));
  record.append(details);
}

function filterInput(tool = operation) {
  if (!active || $("cascade").checked || !config.tools[tool] || tool === "inverse_fft") return active;
  if (["source", "frames", "fusion", "stabilize"].includes(active.kind)) return active;
  return lookup(active.parent) || active;
}

function differentCoordinates(input) {
  if (input.id === active.id) return false;
  const outputMap = active.meta.source_to_view;
  const inputMap = input.meta.source_to_view;
  if (outputMap !== undefined && inputMap !== undefined) {
    return outputMap === null || JSON.stringify(outputMap) !== JSON.stringify(inputMap);
  }
  return Boolean(active.meta.input_to_output || ["fft", "phase", "comparison_export"].includes(active.kind));
}

function syncBefore() {
  if (!active) return;
  const input = filterInput();
  const before = active.kind === "crop" ? lookup(active.parent)
    : input.id !== active.id || operation === "crop" ? input : reference(active);
  const openInput = $("useFilterInput");
  openInput.hidden = !differentCoordinates(input) || operation === "crop";
  $("cascade").title = $("cascade").checked ? "Next filter uses current output."
    : "Next filter uses " + title(input.kind).toLowerCase() + " as input.";
  const target = $("before");
  const source = imageURL(before.id);
  if (target.getAttribute("src") !== source) target.src = source;
  $("beforeName").textContent = before.meta.frame === undefined ? title(before.kind) : "Frame " + before.meta.frame;
  fit();
}

function drawBeforeCrop() {
  const overlay = $("beforeCrop");
  const before = $("before");
  const saved = active?.kind === "crop" ? active.meta.roi : null;
  const drawingCrop = operation === "crop" && mode === "roi";
  overlay.hidden = !active || !(drawingCrop || saved) || !before.naturalWidth;
  overlay.style.pointerEvents = drawingCrop && !busy ? "auto" : "none";
  if (overlay.hidden) return;
  overlay.style.width = before.style.width;
  overlay.style.height = before.style.height;
  if (overlay.width !== before.naturalWidth) overlay.width = before.naturalWidth;
  if (overlay.height !== before.naturalHeight) overlay.height = before.naturalHeight;
  const ctx = overlay.getContext("2d");
  ctx.clearRect(0, 0, overlay.width, overlay.height);
  const origin = $("cascade").checked && saved ? saved : [0, 0];
  const box = drawingCrop && roi
    ? [roi[0] + origin[0], roi[1] + origin[1], roi[2], roi[3]]
    : saved;
  if (!box) return;
  ctx.lineWidth = 2 * overlay.width / Math.max(1, overlay.getBoundingClientRect().width);
  ctx.fillStyle = "#54ffcc27";
  ctx.strokeStyle = "#75e7cb";
  ctx.fillRect(...box);
  ctx.strokeRect(...box);
}

function setView(next) {
  viewMode = next;
  $("beforePane").hidden = next === "after";
  $("afterPane").hidden = next === "before";
  $("views").classList.toggle("single", next !== "compare");
  $("original").setAttribute("aria-pressed", String(next === "before"));
  $("single").setAttribute("aria-pressed", String(next === "after"));
  $("compare").setAttribute("aria-pressed", String(next === "compare"));
  fit();
  draw();
}

function fit() {
  if (!bitmap) return;
  for (const target of [$("before"), canvas]) {
    if (target === $("before") && $("beforePane").hidden || target === canvas && $("afterPane").hidden) continue;
    const width = target === canvas ? canvas.width : target.naturalWidth;
    const height = target === canvas ? canvas.height : target.naturalHeight;
    if (!width) continue;
    const parent = target.parentElement;
    const setting = $("zoom").value;
    const ratio = wheelZoom ?? (setting === "fit" ? Math.min(1, parent.clientWidth / width, parent.clientHeight / height) : Number(setting));
    target.style.width = Math.max(1, width * ratio) + "px";
    target.style.height = Math.max(1, height * ratio) + "px";
  }
  drawBeforeCrop();
}

function draw() {
  if (!bitmap) return;
  context.drawImage(bitmap, 0, 0);
  const scale = canvas.width / Math.max(1, canvas.getBoundingClientRect().width);
  context.lineWidth = 1.5 * scale;
  drawBeforeCrop();
  if (roi && (operation !== "crop" || $("beforePane").hidden)) {
    context.fillStyle = "#54ffcc27";
    context.strokeStyle = "#75e7cb";
    context.fillRect(...roi);
    context.strokeRect(...roi);
  }
  for (const [polygon, closed] of [...polygons.map(path => [path, true]), [draft, false]]) {
    if (!polygon.length) continue;
    context.fillStyle = "#54ffcc27";
    context.strokeStyle = "#75e7cb";
    context.beginPath();
    polygon.forEach(([x, y], index) => index ? context.lineTo(x, y) : context.moveTo(x, y));
    if (closed) { context.closePath(); context.fill(); }
    context.stroke();
  }
  $("invertControl").hidden = !polygons.length;
  $("finishPolygon").hidden = mode !== "polygon" || draft.length < 3;
  if (overlays && current && active) {
    const related = current.versions.filter(record => record.parent === active.id);
    for (const record of related) {
      const a = record.meta.annotation;
      if (a) paintAnnotation(context, a, scale);
    }
    const matches = selected?.meta.diagnostics?.matches || [];
    context.strokeStyle = "#ed9afc88";
    for (const [a, b] of matches) {
      context.beginPath(); context.moveTo(...a); context.lineTo(...b); context.stroke();
    }
  }
  if (points.length) {
    context.strokeStyle = "#ffd074";
    context.fillStyle = "#ffd074";
    context.beginPath();
    points.forEach(([x, y], index) => index ? context.lineTo(x, y) : context.moveTo(x, y));
    if (operation === "perspective" && points.length === 4) context.closePath();
    context.stroke();
    for (const [index, [x, y]] of points.entries()) {
      context.beginPath();
      context.arc(x, y, 3 * scale, 0, Math.PI * 2);
      context.fill();
      context.font = 11 * scale + "px sans-serif";
      context.fillText(index + 1, x + 5 * scale, y - 5 * scale);
    }
  }
}

function paintAnnotation(ctx, item, scale) {
  const [a, b] = item.points;
  const [x, y] = a;
  ctx.lineWidth = 2 * scale;
  ctx.strokeStyle = ctx.fillStyle = "#ffce6e";
  ctx.beginPath();
  if (item.type === "rectangle") ctx.rect(x, y, b[0] - x, b[1] - y);
  else if (item.type === "circle") ctx.arc(x, y, Math.hypot(b[0] - x, b[1] - y), 0, Math.PI * 2);
  else if (b) {
    ctx.moveTo(x, y); ctx.lineTo(...b);
    if (item.type === "arrow") {
      const angle = Math.atan2(b[1] - y, b[0] - x);
      for (const turn of [-0.45, 0.45]) {
        ctx.moveTo(...b); ctx.lineTo(b[0] - 10 * scale * Math.cos(angle + turn), b[1] - 10 * scale * Math.sin(angle + turn));
      }
    }
    if (item.type === "scale") for (const [px, py] of [a, b]) {
      const length = Math.hypot(b[0] - x, b[1] - y) || 1;
      const dx = 5 * scale * (b[1] - y) / length;
      const dy = -5 * scale * (b[0] - x) / length;
      ctx.moveTo(px - dx, py - dy); ctx.lineTo(px + dx, py + dy);
    }
  }
  ctx.stroke();
  if (item.text) {
    ctx.font = 15 * scale + "px sans-serif";
    ctx.fillText(item.text, x + 4 * scale, Math.max(15 * scale, y - 5 * scale));
  }
}

function trackingPoints() {
  return $("trackingPoints").value.trim().split(/\r?\n/).filter(line => line.trim()).map(line => {
    const parts = line.split(",").map(value => value.trim());
    if (parts.length !== 2 || parts.some(value => value === "" || !Number.isFinite(Number(value)))) {
      throw new Error("Enter static tracking coordinates as x,y.");
    }
    return parts.map(Number);
  });
}

function syncFields() {
  fields.forEach((input, index) => input.value = roi?.[index] ?? "");
  $("pointText").value = points.map(point => point.join(", ")).join("\n");
}

function readROI() {
  if (draft.length) throw new Error("Close the active polygon before applying a tool.");
  if (polygons.length) return {polygons, invert: $("invertROI").checked};
  if (fields.every(input => input.value === "" && !input.validity.badInput)) return null;
  if (fields.some(input => input.value === "" || !input.checkValidity())) {
    throw new Error("Enter all four ROI coordinates or clear the selection.");
  }
  return fields.map(input => input.valueAsNumber);
}

function readPoints() {
  return $("pointText").value.trim().split(/\r?\n/).filter(line => line.trim()).map(line => {
    const pair = line.split(",").map(value => value.trim());
    if (pair.length !== 2 || pair.some(value => value === "" || !Number.isFinite(Number(value)))) {
      throw new Error("Enter points as x,y, one per line.");
    }
    return pair.map(Number);
  });
}

function setMode(value) {
  mode = value;
  if (viewMode === "before" && !(operation === "crop" && mode === "roi")) setView("after");
  $("roiMode").setAttribute("aria-pressed", String(mode === "roi"));
  $("pointMode").setAttribute("aria-pressed", String(mode === "points"));
  $("pointFields").hidden = mode !== "points";
  for (const key of ["polygon", "freehand", "pan"]) $(key + "Mode").setAttribute("aria-pressed", String(mode === key));
  canvas.style.cursor = mode === "pan" ? "grab" : "crosshair";
  draw();

}

function coordinate(event, surface = canvas) {
  const rect = surface.getBoundingClientRect();
  return [Math.min(surface.width - 1, Math.max(0, Math.floor((event.clientX - rect.left) * surface.width / rect.width))),
    Math.min(surface.height - 1, Math.max(0, Math.floor((event.clientY - rect.top) * surface.height / rect.height)))];
}

canvas.addEventListener("pointerdown", event => {
  if (busy || !bitmap || event.button !== 0) return;
  if (operation === "crop" && mode === "roi" && !$("beforePane").hidden) {
    status("Draw the crop rectangle on Before.");
    return;
  }
  const xy = coordinate(event);
  if (mode === "pan") {
    const scroll = canvas.parentElement;
    gesture = {pan: [event.clientX, event.clientY, scroll.scrollLeft, scroll.scrollTop]};
  } else if (mode === "polygon" || mode === "freehand") {
    if (polygons.length >= 8 || draft.length >= 256) return;
    roi = null;
    draft.push(xy);
    if (mode === "freehand") gesture = {freehand: true};
    else { syncFields(); draw(); return; }
  } else if (mode === "points") {
    const scale = canvas.width / canvas.getBoundingClientRect().width;
    let index = points.findIndex(([x, y]) => Math.hypot(x - xy[0], y - xy[1]) <= 8 * scale);
    if (index < 0) {
      if (points.length >= (operation === "perspective" ? 4 : 64)) return;
      index = points.push(xy) - 1;
    }
    gesture = {index};
  } else {
    polygons = [];
    draft = [];
    $("invertROI").checked = false;
    const inside = roi && xy[0] >= roi[0] && xy[1] >= roi[1] && xy[0] < roi[0] + roi[2] && xy[1] < roi[1] + roi[3];
    gesture = event.shiftKey && inside ? {move: xy, original: roi.slice()} : {start: xy};
  }
  canvas.setPointerCapture(event.pointerId);
  syncFields();
  draw();
});

canvas.addEventListener("pointermove", event => {
  const [x, y] = coordinate(event);
  $("pointerCoordinate").textContent = x + ", " + y + " px";
  if (!gesture) return;
  if (gesture.pan) {
    const [sx, sy, left, top] = gesture.pan;
    canvas.parentElement.scrollTo(left + sx - event.clientX, top + sy - event.clientY);
    return;
  }
  if (gesture.freehand) {
    const previous = draft.at(-1);
    if (draft.length < 256 && Math.hypot(x - previous[0], y - previous[1]) >= 3) draft.push([x, y]);
  } else if (gesture.move) {
    const [a, b, w, h] = gesture.original;
    roi = [Math.max(0, Math.min(canvas.width - w, a + x - gesture.move[0])),
      Math.max(0, Math.min(canvas.height - h, b + y - gesture.move[1])), w, h];
  } else if (gesture.start) {
    const [sx, sy] = gesture.start;
    roi = [Math.min(x, sx), Math.min(y, sy), Math.abs(x - sx) + 1, Math.abs(y - sy) + 1];
  } else {
    points[gesture.index] = [x, y];
  }
  syncFields();
  draw();
});

function closePolygon() {
  if (draft.length >= 3) polygons.push(draft);
  draft = [];
  draw();
}

function endGesture() {
  if (gesture?.freehand) closePolygon();
  if ((gesture?.start || gesture?.beforeCrop) && roi && (roi[2] < 8 || roi[3] < 8)) roi = null;
  gesture = null;
  syncFields();
  draw();
}

const beforeCrop = $("beforeCrop");
function cropCoordinate(event) {
  const [x, y] = coordinate(event, beforeCrop);
  const previous = active.kind === "crop" && $("cascade").checked ? active.meta.roi : null;
  const input = filterInput("crop");
  const width = input.id === active.id ? canvas.width : beforeCrop.width;
  const height = input.id === active.id ? canvas.height : beforeCrop.height;
  return [Math.min(width - 1, Math.max(0, x - (previous?.[0] ?? 0))),
    Math.min(height - 1, Math.max(0, y - (previous?.[1] ?? 0)))];
}

beforeCrop.addEventListener("pointerdown", event => {
  if (busy || !active || operation !== "crop" || mode !== "roi" || event.button !== 0) return;
  const xy = cropCoordinate(event);
  polygons = [];
  draft = [];
  $("invertROI").checked = false;
  gesture = {beforeCrop: xy};
  roi = [xy[0], xy[1], 1, 1];
  beforeCrop.setPointerCapture(event.pointerId);
  syncFields();
  draw();
});
beforeCrop.addEventListener("pointermove", event => {
  if (!gesture?.beforeCrop) return;
  const [x, y] = cropCoordinate(event);
  const [sx, sy] = gesture.beforeCrop;
  roi = [Math.min(x, sx), Math.min(y, sy), Math.abs(x - sx) + 1, Math.abs(y - sy) + 1];
  $("pointerCoordinate").textContent = x + ", " + y + " px";
  syncFields();
  draw();
});
beforeCrop.addEventListener("pointerup", endGesture);
beforeCrop.addEventListener("pointercancel", endGesture);

canvas.addEventListener("pointerup", endGesture);
canvas.addEventListener("pointercancel", endGesture);
fields.forEach(input => input.addEventListener("input", () => {
  try { polygons = []; draft = []; roi = readROI(); draw(); } catch { /* Allow incomplete coordinate edits. */ }
}));
$("pointText").addEventListener("input", () => {
  try { points = readPoints(); draw(); } catch { /* Allow incomplete point edits. */ }
});

function buildToolPanels() {
  const host = $("enhancementPanels");
  for (const [label, kinds] of toolGroups) {
    const panel = element("details");
    panel.className = "tool-panel";
    panel.append(element("summary", label));
    const buttons = element("div");
    buttons.className = "tool-buttons";
    for (const kind of kinds) {
      const button = element("button", config.tools[kind][0]);
      button.setAttribute("aria-pressed", "false");
      button.addEventListener("click", () => selectTool(kind));
      toolButtons.set(kind, button);
      buttons.append(button);
    }
    panel.append(buttons);
    host.append(panel);
  }
  for (const [index, panel] of [...$("controls").querySelectorAll(".tool-panel")].entries()) {
    const summary = panel.querySelector("summary");
    const button = element("button", summary.textContent);
    button.type = "button";
    panel.id ||= "toolPanel" + index;
    button.setAttribute("aria-controls", panel.id);
    summary.hidden = true;
    panel.open = true;
    button.hidden = [$("videoTools"), $("stabilization")].includes(panel);
    button.addEventListener("click", () => {
      const first = panel.querySelector(".tool-buttons button");
      if (first && !panel.contains(toolEditor)) first.click();
      else showPanel(panel);
    });
    panelButtons.set(panel, button);
    $("toolTabs").append(button);
  }
  refreshToolPicker();
}

function refreshToolPicker() {
  const picker = $("toolPicker");
  picker.replaceChildren(...[...panelButtons].filter(([, button]) => !button.hidden)
    .map(([panel, button]) => new Option(button.textContent, panel.id)));
  if (activePanel) picker.value = activePanel.id;
}

function setWorkspacePane(name) {
  $("workspace").dataset.pane = name;
  for (const button of $("paneTabs").querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(button.dataset.pane === name));
  }
  if (name === "viewer") requestAnimationFrame(() => { fit(); draw(); });
}

function showPanel(panel) {
  activePanel = panel;
  $("toolPicker").value = panel.id;
  $("settingsBody").scrollTop = 0;
  $("settingsActions").hidden = !panel.querySelector(".tool-buttons");
  $("inspectorCategory").textContent = panelButtons.get(panel)?.textContent || "";
  for (const [item, button] of panelButtons) {
    item.hidden = item !== panel;
    button.setAttribute("aria-pressed", String(item === panel));
  }
}

function selectTool(kind) {
  operation = kind;
  syncBefore();
  if (viewMode !== "compare") setView(kind === "crop" ? "before" : "after");
  for (const [key, button] of toolButtons) {
    button.setAttribute("aria-pressed", String(key === kind));
  }
  const panel = toolButtons.get(kind).closest("details");
  showPanel(panel);
  panel.append(toolEditor);
  renderParams();
}

function renderParams() {
  const name = operation;
  const container = element("div");
  container.className = "tool-parameters";
  if (!config.tools[name]) return;
  const note = element("p", tips[name] || config.tools[name][0]);
  note.className = "muted";
  const apply = element("button", "Apply " + config.tools[name][0].toLowerCase());
  apply.className = "primary full";
  apply.addEventListener("click", () => enhance());
  const actions = element("div");
  actions.className = "editor-actions";
  actions.append(apply);
  if (!["histogram", "jpeg_blocks", "copy_move", "ai"].includes(name)) {
    const preview = element("button", "Preview");
    preview.addEventListener("click", () => enhance(true));
    actions.append(preview);
  }
  const reset = element("button", "Reset");
  reset.addEventListener("click", renderParams);
  const presetName = element("input");
  presetName.placeholder = "Preset name";
  presetName.setAttribute("aria-label", "Preset name");
  presetName.maxLength = 60;
  const presetSelect = element("select");
  presetSelect.setAttribute("aria-label", "Saved presets");
  const presets = JSON.parse(localStorage.getItem("forenx-presets-" + name) || "{}");
  function listPresets() {
    presetSelect.replaceChildren(new Option("Load preset", ""),
      ...Object.keys(presets).map(key => new Option(key, key)));
  }
  listPresets();
  presetSelect.addEventListener("change", () => {
    for (const field of container.querySelectorAll("[data-parameter]")) {
      const value = presets[presetSelect.value]?.[field.dataset.parameter];
      if (value !== undefined) field.value = value;
    }
  });
  const save = element("button", "Save preset");
  save.addEventListener("click", () => {
    const key = presetName.value.trim();
    if (!key) { status("Enter a preset name.", true); return; }
    const fields = [...container.querySelectorAll("[data-parameter]")];
    if (fields.some(field => !field.reportValidity())) return;
    Object.defineProperty(presets, key, {value: Object.fromEntries(fields.map(field => [field.dataset.parameter, field.value])),
                                       enumerable: true, configurable: true});
    localStorage.setItem("forenx-presets-" + name, JSON.stringify(presets));
    listPresets();
    presetSelect.value = key;
    status("Preset saved.");
  });
  actions.append(reset);
  const presetPanel = element("details");
  presetPanel.className = "preset-panel";
  const presetFields = element("div");
  presetFields.append(presetName, save, presetSelect);
  presetPanel.append(element("summary", "Presets"), presetFields);
  toolEditor.replaceChildren(note, container, presetPanel);
  $("settingsActions").replaceChildren(actions);
  for (const [key, [value, min, max, step]] of Object.entries(config.tools[name][1])) {
    const label = element("label", paramsLabels[key] || key[0].toUpperCase() + key.slice(1));
    const input = Object.assign(element("input"), {type: "number", id: "param-" + key, value, min, max, step: "any", required: true});
    input.title = "Range " + min + "–" + max + " · Suggested increment " + step;
    input.dataset.parameter = key;
    label.append(input);
    container.append(label);
  }
  const extras = {
    motion: ["boundary", "Boundary handling", ["taper", "reflect"]],
    spatial_motion: ["boundary", "Boundary handling", ["taper", "reflect"]],
    trajectory: ["boundary", "Boundary handling", ["taper", "reflect"]],
    optical: ["boundary", "Boundary handling", ["taper", "reflect"]],
    ai: ["model", "ONNX model", config.models]
  };
  if (extras[name]) {
    const [key, text, values] = extras[name];
    const label = element("label", text);
    const input = element("select");
    input.dataset.parameter = key;
    input.append(...(values.length ? values : [""]).map(value => new Option(value || "No compatible model installed", value)));
    label.append(input);
    container.append(label);
  }
  if (["motion", "trajectory", "optical", "spatial_motion"].includes(name)) {
    for (const [key, titleText, options] of [
      ["method", "Restoration", [["wiener", "Wiener with optional refinement"], ["rl", "Richardson?Lucy"]]],
      ...(name === "optical" ? [["model", "PSF model", [["disk", "Disk"], ["gaussian", "Gaussian"]]]] : [])
    ]) {
      const label = element("label", titleText);
      const field = element("select");
      field.dataset.parameter = key;
      field.append(...options.map(([value, text]) => new Option(text, value)));
      label.append(field);
      container.append(label);
    }
  }
  if (name === "spatial_motion") {
    const add = element("button", "Capture blur patch");
    const clear = element("button", "Clear patches");
    const count = element("p", blurPatches.length + " patches");
    add.addEventListener("click", () => {
      try {
        const bounds = readROI();
        const path = readPoints();
        if (!Array.isArray(bounds) || path.length < 2 || blurPatches.length >= 8) {
          throw new Error("Draw a rectangle and trace at least two points. Up to eight patches are supported.");
        }
        blurPatches.push({roi: bounds, points: path});
        count.textContent = blurPatches.length + " patches";
        points = [];
        syncFields();
        draw();
      } catch (error) { status(error.message, true); }
    });
    clear.addEventListener("click", () => { blurPatches = []; count.textContent = "0 patches"; draw(); });
    container.append(add, clear, count);
  }
  setMode(["trajectory", "perspective"].includes(name) ? "points" : "roi");
  draw();
}

function enhance(preview = false) {
  const tool = operation;
  const params = {};
  for (const field of toolEditor.querySelectorAll("[data-parameter]")) {
    if (!field.reportValidity()) return;
    params[field.dataset.parameter] = field.type === "number" ? field.valueAsNumber : field.value;
  }
  return operate(tool, params, preview);
}

function operate(tool, params = {}, preview = false) {
  if (!active) return;
  return execute("Running " + title(tool).toLowerCase() + "…", async () => {
    if (["trajectory", "perspective"].includes(tool)) params.points = readPoints();
    if (tool === "spatial_motion") params.patches = blurPatches;
    if (tool === "frames" || tool === "fusion") {
      params.indices = $("frameIndices").value.split(",").map(value => {
        if (!/^\d+$/.test(value.trim())) throw new Error("Enter comma-separated frame indices.");
        return Number(value);
      });
    }
    if (tool === "fusion") {
      params.method = $("integration").value;
      params.frame_motion = $("frameMotion").value.trim().split(/\r?\n/).filter(line => line.trim()).map(line => {
        const fields = line.split(",").map(value => value.trim());
        if (fields.length !== 3 || fields.some(value => value === "" || !Number.isFinite(Number(value)))) {
          throw new Error("Enter frame, length and angle on each motion settings line.");
        }
        return fields.map(Number);
      });
    }
    const region = ["frames", "perspective", "resize", "inverse_fft", "spatial_motion", "measurement", "annotation", "presentation_export", "comparison_export"].includes(tool) ? null : readROI();
    const input = filterInput(tool);
    const coordinateParams = params.points?.length || params.patches?.length;
    if (differentCoordinates(input) && (region || coordinateParams) &&
        !(tool === "crop" && !$("beforePane").hidden)) {
      throw new Error("The input and output use different coordinates. Open the filter input before selecting a region or points.");
    }
    const payload = {tool, parent: input.id, roi: region, params};
    if (preview) {
      const response = await fetch(caseURL() + "/preview", {
        method: "POST", headers: {"X-Workbench": "1"}, body: JSON.stringify(payload)
      });
      if (!response.ok) throw new Error((await response.json()).error);
      if (previewURL) URL.revokeObjectURL(previewURL);
      previewURL = URL.createObjectURL(await response.blob());
      const image = element("img");
      image.src = previewURL;
      image.alt = "Uncommitted " + title(tool) + " preview";
      image.className = "operation-preview";
      $("record").hidden = false;
      $("record").replaceChildren(element("h2", "Preview"), image);
      setWorkspacePane("viewer");
    } else {
      const version = await request(caseURL() + "/operations", payload);
      await openCase(current.id, version.id);
      if (version.has_image && config.tools[tool] && !$("cascade").checked && region && !version.meta.input_to_output
          && !["fft", "phase"].includes(tool)) {
        roi = Array.isArray(region) ? region : null;
        polygons = region.polygons || [];
        $("invertROI").checked = Boolean(region.invert);
        syncFields();
        draw();
      }
      if (version.has_image && viewMode === "before") setView("after");
      setWorkspacePane("viewer");
    }
  });
}

$("upload").addEventListener("change", () => {
  const file = $("upload").files[0];
  if (!file) return;
  if ($("workspace").hidden) {
    $("upload").value = "";
    return;
  }
  execute("Importing and hashing evidence…", async () => {
    try {
      const query = new URLSearchParams({name: file.name, modified: file.lastModified,
        investigation: $("investigation").value});
      const result = await request("/api/evidence/upload?" + query, file, true);
      document.dispatchEvent(new Event("case-data-changed"));
      await refreshCases();
      await openCase(result.id, result.version.id);
    } finally {
      $("upload").value = "";
    }
  });
});
$("cases").addEventListener("change", () => {
  const id = $("cases").value;
  if (id) execute("Loading evidence…", () => openCase(id));
  else $("cases").value = current?.id || "";
});
$("toolPicker").addEventListener("change", event => panelButtons.get($(event.target.value))?.click());
for (const tab of $("paneTabs").querySelectorAll("button")) {
  tab.addEventListener("click", () => setWorkspacePane(tab.dataset.pane));
}
$("analyze").addEventListener("click", () => operate("analysis"));
$("playbackToggle").addEventListener("click", () => {
  const show = $("videoViews").hidden;
  $("videoViews").hidden = !show;
  $("views").hidden = show;
  if (show) {
    const input = $("inputVideo");
    const output = $("outputVideo");
    input.src = caseURL() + "/play";
    output.parentElement.hidden = !active.meta.video_sha256;
    if (active.meta.video_sha256) {
      output.src = caseURL() + "/video/" + active.id;
      input.onloadedmetadata = () => {
        input.currentTime = (active.meta.params?.start || 0) / (current.info.fps || 1);
      };
      output.onseeking = () => {
        if (input.readyState) input.currentTime = output.currentTime + (active.meta.params?.start || 0) / (current.info.fps || 1);
      };
    } else {
      input.onloadedmetadata = null;
      output.onseeking = null;
    }
    $("videoViews").classList.toggle("single", !active.meta.video_sha256);
  } else {
    $("inputVideo").pause();
    $("outputVideo").pause();
    fit();
  }
});
for (const id of ["setTracking", "addTracking", "removeTracking"]) {
  $(id).addEventListener("click", () => {
    try {
      const existing = id === "setTracking" ? [] : trackingPoints();
      if (id === "removeTracking") existing.pop();
      else existing.push(...readPoints());
      $("trackingPoints").value = existing.map(point => point.join(", ")).join("\n");
    } catch (error) { status(error.message, true); }
  });
}
$("stabilize").addEventListener("click", () => {
  try {
    operate("stabilize", {start: $("stabilizeStart").valueAsNumber, end: $("stabilizeEnd").valueAsNumber,
      smooth: $("stabilizeSmooth").valueAsNumber, crop: $("stabilizeCrop").valueAsNumber / 100,
      mode: $("stabilizeMode").value, model: $("stabilizeModel").value, anchors: trackingPoints()});
  } catch (error) { status(error.message, true); }
});
$("calibrate").addEventListener("click", () => {
  try {
    const reference = readPoints();
    if (reference.length !== 2) throw new Error("Place two points on the reference length.");
    calibration = reference;
    status("Reference set for this view.");
  } catch (error) { status(error.message, true); }
});
$("clearCalibration").addEventListener("click", () => { calibration = null; status("Reference cleared."); });
$("measure").addEventListener("click", () => {
  try {
    operate("measurement", {kind: $("measurementKind").value, points: readPoints(), reference: calibration,
      distance: $("referenceLength").valueAsNumber, unit: $("measurementUnit").value || "px"});
  } catch (error) { status(error.message, true); }
});
$("annotate").addEventListener("click", () => {
  try { operate("annotation", {kind: $("annotationKind").value, points: readPoints(), text: $("annotationLabel").value}); }
  catch (error) { status(error.message, true); }
});
$("overlayToggle").addEventListener("click", () => {
  overlays = !overlays;
  $("overlayToggle").setAttribute("aria-pressed", String(overlays));
  draw();
});
$("presentationExport").addEventListener("click", () => operate("presentation_export"));
$("comparisonExport").addEventListener("click", () => {
  if (active) operate("comparison_export", {before: reference(active).id});
});
$("plateCandidates").addEventListener("click", () => operate("plate_candidates"));
$("ocr").addEventListener("click", () => operate("ocr"));
$("extract").addEventListener("click", () => operate("frames"));
$("fusion").addEventListener("click", () => operate("fusion"));
$("saveReview").addEventListener("click", () => operate("review", {
  text: $("reviewText").value, status: $("decision").value, note: $("reviewNote").value,
  ocr_id: selected?.kind === "ocr" ? selected.id : selected?.meta.ocr_id || null
}));
$("cascade").checked = localStorage.getItem("forenx-cascade") === "on";
$("cascade").addEventListener("change", () => {
  localStorage.setItem("forenx-cascade", $("cascade").checked ? "on" : "off");
  if (active?.kind === "crop" && operation === "crop") {
    roi = null;
    syncFields();
  }
  syncBefore();
  if (active && operation === "crop" && viewMode !== "compare") setView("before");
});
$("useFilterInput").addEventListener("click", () => {
  const input = filterInput();
  if (input) execute("Loading filter input?", async () => {
    await showVersion(input);
    setView("after");
  });
});
$("original").addEventListener("click", () => setView("before"));
$("single").addEventListener("click", () => setView("after"));
$("compare").addEventListener("click", () => setView("compare"));
$("roiMode").addEventListener("click", () => setMode("roi"));
$("pointMode").addEventListener("click", () => { setMode("points"); showPanel($("pointFields").closest("details")); setWorkspacePane("tools"); });
$("undoPoint").addEventListener("click", () => { points.pop(); syncFields(); draw(); });
$("clearSelection").addEventListener("click", () => {
  roi = null; points = []; polygons = []; draft = []; $("invertROI").checked = false; syncFields(); draw();
});
for (const mode of ["polygon", "freehand", "pan"]) $(mode + "Mode").addEventListener("click", () => setMode(mode));
$("finishPolygon").addEventListener("click", closePolygon);
canvas.addEventListener("wheel", event => {
  if (!bitmap) return;
  event.preventDefault();
  const scroll = canvas.parentElement;
  const rect = canvas.getBoundingClientRect();
  const sx = event.clientX - rect.left;
  const sy = event.clientY - rect.top;
  const previous = rect.width / canvas.width;
  wheelZoom = Math.min(8, Math.max(0.05, previous * (event.deltaY < 0 ? 1.2 : 1 / 1.2)));
  fit();
  scroll.scrollLeft += sx * (wheelZoom / previous - 1);
  scroll.scrollTop += sy * (wheelZoom / previous - 1);
  draw();
}, {passive: false});
$("zoom").addEventListener("change", () => { wheelZoom = null; fit(); draw(); });
$("before").addEventListener("load", fit);
new ResizeObserver(() => { fit(); draw(); }).observe($("views"));

execute("Loading workbench…", async () => {
  config = await request("/api/config");
  buildToolPanels();
  $("ocr").title = config.ocr ? "Generate candidates from the active selection" : "Tesseract installation required";
  selectTool("motion");
});
