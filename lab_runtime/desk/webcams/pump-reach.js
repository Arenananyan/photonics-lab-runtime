"use strict";

const reachToggle = el("pump-reach-toggle"), reachChannel = el("pump-reach-channel");
const reachLoading = new WeakSet();
let reachCapture = null;

// Map printer XY on the bed plane into this particular camera's original frame.
function projectReachPoints(matrix, points) {
  if (!Array.isArray(matrix) || matrix.length !== 3 ||
      !matrix.every(row => Array.isArray(row) && row.length === 3 && row.every(Number.isFinite))) return null;
  const result = [];
  let sign = 0;
  for (const [x,y] of points) {
    const [u,v,w] = matrix.map(row => row[0] * x + row[1] * y + row[2]);
    if (!Number.isFinite(w) || Math.abs(w) < 1e-10 || (sign && Math.sign(w) !== sign)) return null;
    const point = [u / w, v / w];
    if (!finiteXY(point)) return null;
    result.push(point);
    sign = Math.sign(w);
  }
  return result;
}

function pumpReachGeometry(map, shift, center) {
  const bed = map.bed_bounds_mm, travel = map.toolhead_bounds_mm, cameras = map.bed_to_image;
  if (![bed?.x, bed?.y, travel?.x, travel?.y].every(range => finiteXY(range) && range[0] < range[1])
      || !Array.isArray(cameras) || cameras.length !== 2) return null;
  const bounds = ["x","y"].map((axis, i) => [
    Math.max(bed[axis][0], travel[axis][0] + shift[i]),
    Math.min(bed[axis][1], travel[axis][1] + shift[i])
  ]);
  const [[left,right],[bottom,top]] = bounds;
  const empty = left >= right || bottom >= top;
  const centerInside = finiteXY(center) ? center[0] >= left && center[0] <= right
    && center[1] >= bottom && center[1] <= top : null;
  const corners = ([x0,x1], [y0,y1]) => [[x0,y0], [x1,y0], [x1,y1], [x0,y1]];
  const bedPolygons = cameras.map(matrix => projectReachPoints(matrix, corners(bed.x, bed.y)));
  const polygons = empty ? null : cameras.map(matrix => projectReachPoints(matrix, corners(...bounds)));
  if (polygons?.some(polygon => !polygon) || bedPolygons.some(polygon => !polygon)) return null;
  const centers = finiteXY(center) ? cameras.map(matrix => projectReachPoints(matrix, [center])?.[0]) : [];
  return {bounds, polygons, bedPolygons, centers, centerInside, empty};
}

function pumpReachOverlay(size, reach, index) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.classList.add("pump-reach-overlay");
  svg.setAttribute("viewBox", "0 0 " + size.join(" "));
  svg.setAttribute("aria-hidden", "true");
  const outlines = [["pump-reach-bed", reach.bedPolygons[index]], ["pump-reach-polygon", reach.polygons?.[index]]];
  for (const [style, points] of outlines) {
    if (!points) continue;
    const polygon = document.createElementNS(ns, "polygon");
    polygon.classList.add(style);
    polygon.setAttribute("points", points.map(point => point.join(",")).join(" "));
    polygon.setAttribute("vector-effect", "non-scaling-stroke");
    svg.append(polygon);
  }
  const center = reach.centers[index];
  if (center) {
    const dot = document.createElementNS(ns, "circle");
    dot.classList.add("pump-reach-center");
    dot.setAttribute("cx", center[0]); dot.setAttribute("cy", center[1]); dot.setAttribute("r", 14);
    dot.setAttribute("vector-effect", "non-scaling-stroke");
    svg.append(dot);
  }
  return svg;
}

function renderPumpReachControls(thread, meta) {
  const controls = el("pump-reach-controls"), status = el("pump-reach-status");
  controls.hidden = thread.mode !== "printer" || !meta;
  if (reachCapture !== meta) {
    reachCapture = meta;
    reachToggle.checked = false;
  }
  const channel = outletSelect.value;
  reachChannel.value = channel;
  reachChannel.disabled = isSending(thread) || thread.phase === "awaiting";
  status.hidden = controls.hidden || !reachToggle.checked;
  if (status.hidden) return null;
  el("slide-inspection-results").dataset.reachPump = channel;
  const map = meta.pumpReachMap;
  const shift = glassPumpContext?.meta === meta ? outletShift() : map?.pump_head_offsets_xy_mm?.[channel];
  const geometry = map && finiteXY(shift) ? pumpReachGeometry(map, shift, meta.glassBedXY) : null;
  const label = stereoText("Pump ", "Պոմպ ") + channel + " · ";
  let message;
  if (reachLoading.has(meta)) {
    message = stereoText("Mapping the saved frames…", "Հաշվարկվում է պահված պատկերների քարտեզը…");
  } else if (!map) {
    message = stereoText("Reach map unavailable.", "Հասանելի տիրույթի քարտեզը բացակայում է։") + (meta.pumpReachError ? " " + meta.pumpReachError : "");
  } else if (!finiteXY(shift)) {
    message = stereoText("Both measured outlet shifts are required.", "Անհրաժեշտ են ելքի երկու չափված շեղումները։");
  } else if (!geometry) {
    message = stereoText("The camera projection or travel limits are unavailable.", "Տեսախցիկի պրոյեկցիան կամ շարժման սահմանները հասանելի չեն։");
  } else if (geometry.empty) {
    message = stereoText("No reachable bed area for this outlet shift.", "Այս շեղումով ելքին հասանելի տիրույթ չկա հարթակի վրա։");
  } else {
    const [x,y] = geometry.bounds;
    const range = values => values.map(value => Number(value.toFixed(2))).join(" … ");
    message = stereoText("Shading shows reachable bed XY", "Գույնով նշված են հարթակի հասանելի X և Y դիրքերը")
      + " · X " + range(x) + " · Y " + range(y) + stereoText(" mm", " մմ");
  }
  if (geometry?.centerInside === true) message += stereoText(" · Glass center inside reach.", " · Ապակու կենտրոնը հասանելի է։");
  if (geometry?.centerInside === false) message += stereoText(" · Glass center outside reach.", " · Ապակու կենտրոնը տիրույթից դուրս է։");
  if (geometry?.bedPolygons) message += stereoText(" · Dashed line marks the bed edge.", " · Ընդհատվող գիծը նշում է հարթակի եզրը։");
  status.dataset.shaded = String(Boolean(geometry?.polygons));
  if (status.textContent !== label + message) status.textContent = label + message;
  return geometry || {};
}

reachChannel.addEventListener("change", () => {
  outletSelect.value = reachChannel.value;
  renderSlideTools(conversation);
});
reachToggle.addEventListener("change", async () => {
  const thread = conversation, meta = slideCapture(thread);
  if (reachToggle.checked && meta && !meta.pumpReachMap && !reachLoading.has(meta)) {
    reachLoading.add(meta);
    renderSlideTools(thread);
    try { await loadPumpReachMap(meta); }
    finally { reachLoading.delete(meta); }
    if (slideCapture(thread) === meta) saveThread(thread);
  }
  if (thread === conversation && slideCapture(thread) === meta) renderSlideTools(thread);
});
