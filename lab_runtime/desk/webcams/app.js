"use strict";

const sides = ["left", "right"];
const el = id => document.getElementById(id);
const selects = Object.fromEntries(sides.map(side => [side, el(side + "-device")]));
const videos = Object.fromEntries(sides.map(side => [side, el(side + "-video")]));
const displays = Object.fromEntries(sides.map(side => [side, el(side + "-display")]));
const streams = {left: null, right: null};
const exposure = el("exposure");
const resolution = el("camera-resolution");
let generation = 0;
let busy = false;
let cameraSetupId = crypto.randomUUID();

function changeCameraSetup() {
  const previous = cameraSetupId;
  cameraSetupId = crypto.randomUUID();
  const order = el("stereo-order");
  if (order) order.checked = false;
  window.dispatchEvent(new CustomEvent("camera-setup-changed", {detail: previous}));
}
let previewRequest = null;
let lastPreview = -Infinity;

function message(text, error = false, detail = "") {
  const status = el("status");
  status.dataset.label = text;
  status.dataset.detail = detail;
  status.textContent = [text, detail].filter(Boolean).map(translate).join(" ");
  el("status").classList.toggle("error", error);
}
function live(side) {
  return streams[side]?.getVideoTracks().some(track => track.readyState === "live");
}
function buttons() {
  el("connect").disabled = busy;
  el("refresh").disabled = busy;
  resolution.disabled = busy;
  el("stop").disabled = !busy && !sides.some(live);
  el("capture").disabled = busy || !sides.every(side => live(side) && videos[side].readyState >= 2);
  sides.forEach(side => {selects[side].disabled = busy || !selects[side].options.length;});
}
function stopSide(side) {
  streams[side]?.getTracks().forEach(track => track.stop());
  streams[side] = null;
  videos[side].srcObject = null;
  displays[side].hidden = true;
  el(side + "-empty").hidden = false;
  el(side + "-info").dataset.label = "Offline";
  el(side + "-info").textContent = translate("Offline");
}
function stop() {
  changeCameraSetup();
  generation++;
  busy = false;
  sides.forEach(stopSide);
  buttons();
  message("Cameras stopped.");
}
function explain(error) {
  const reasons = {
    NotAllowedError: "Camera access was denied. Allow cameras in the browser's site settings, then connect again.",
    NotReadableError: "Could not open a camera. Close other camera apps and check USB connections or bandwidth.",
    NotFoundError: "No camera was found. Check the USB connections and refresh devices.",
    OverconstrainedError: resolution.value === "calibrated"
      ? "The selected camera could not open at 1024 × 576. Check the devices and try again."
      : "The selected camera could not open at native 1920 × 1080. Check its resolution support and USB connection."
  };
  return reasons[error.name] || error.message || "Camera connection failed.";
}
async function listDevices() {
  if (!navigator.mediaDevices?.enumerateDevices) throw new Error("Open the Lab Agents localhost address in Safari or Chrome.");
  const cameras = (await navigator.mediaDevices.enumerateDevices()).filter(item => item.kind === "videoinput");
  let saved = [];
  try { saved = JSON.parse(localStorage.getItem("labCameraOrder") || "[]"); } catch {}
  const old = sides.map((side, index) => {
    const select = selects[side];
    if (select.value) return {id: select.value, slot: select.selectedOptions[0]?.text};
    const entry = saved?.[index];
    return typeof entry === "string" ? {id: entry} : (entry || {});
  });
  sides.forEach(side => selects[side].replaceChildren());
  cameras.forEach((camera, index) => sides.forEach(side =>
    selects[side].add(new Option((camera.label || "Camera") + " · " + (index + 1), camera.deviceId))));
  const preferred = [...cameras].sort((a, b) => Number(/a4tech/i.test(b.label)) - Number(/a4tech/i.test(a.label)));
  const used = new Set();
  sides.forEach((side, index) => {
    // Browsers may rotate privacy-scoped IDs on reload. Restore the previous
    // labelled slot as a suggestion; operator order and reference checks reset.
    const next = cameras.find(camera => camera.deviceId === old[index].id && !used.has(camera.deviceId)) ||
      cameras.find((camera, i) => selects[side].options[i].text === old[index].slot && !used.has(camera.deviceId)) ||
      preferred.find(camera => !used.has(camera.deviceId));
    selects[side].value = next?.deviceId || "";
    if (next) used.add(next.deviceId);
  });
  return cameras;
}
async function open(side, id, run) {
  if (!id) return;
  const calibrated = resolution.value === "calibrated";
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: false,
    video: {
      deviceId: {exact: id},
      width: {exact: calibrated ? 1024 : 1920},
      height: {exact: calibrated ? 576 : 1080},
      frameRate: {ideal: 30},
      ...(calibrated ? {} : {resizeMode: {exact: "none"}})
    }
  });
  if (run !== generation) {
    stream.getTracks().forEach(track => track.stop());
    return;
  }
  streams[side] = stream;
  const track = stream.getVideoTracks()[0];
  track.addEventListener("ended", () => {
    if (streams[side] !== stream) return;
    changeCameraSetup();
    stopSide(side);
    buttons();
    message("The " + side + " camera disconnected. Reconnect it and connect cameras again.", true);
  });
  videos[side].srcObject = stream;
  await videos[side].play();
  if (run !== generation) return;
  const settings = track.getSettings();
  delete el(side + "-info").dataset.label;
  el(side + "-info").textContent = settings.width + " × " + settings.height;
  el(side + "-empty").hidden = true;
  updateExposure();
}
async function connect() {
  if (busy) return;
  if (!navigator.mediaDevices?.getUserMedia) {
    message("Open the Lab Agents localhost address in Safari or Chrome to access cameras.", true);
    return;
  }
  changeCameraSetup();
  const run = ++generation;
  busy = true;
  sides.forEach(stopSide);
  buttons();
  message("Allow camera access when your browser asks.");
  try {
    const permission = await navigator.mediaDevices.getUserMedia({video: true, audio: false});
    permission.getTracks().forEach(track => track.stop());
    if (run !== generation) return;
    const cameras = await listDevices();
    if (run !== generation) return;
    if (!cameras.length) throw new Error("No cameras detected.");
    await open("left", selects.left.value, run);
    if (run !== generation) return;
    await open("right", selects.right.value, run);
    if (run !== generation) return;
    if (sides.every(live)) {
      const ordered = sides.map(side => ({id: selects[side].value, slot: selects[side].selectedOptions[0]?.text}));
      try { localStorage.setItem("labCameraOrder", JSON.stringify(ordered)); } catch {}
    }
    const status = cameras.length < 2
      ? "Only one camera is available. Connect a second webcam for paired capture."
      : "Both cameras are live.";
    message(status, false, "Applying the lab exposure preset…");
    let applied = false;
    try {
      applied = (await fetch("camera-exposure", {method: "POST"})).ok;
    } catch {
      // Camera streaming can continue even if the local preset is unavailable.
    }
    if (run !== generation) return;
    message(status, !applied, applied ? "Lab exposure preset applied." :
      "Lab exposure preset unavailable. See the server terminal for details.");
  } catch (error) {
    if (run === generation) message(explain(error), true);
  } finally {
    if (run === generation) {busy = false; buttons();}
  }
}
for (const side of sides) {
  videos[side].addEventListener("loadeddata", buttons);
  selects[side].addEventListener("change", () => {
    if (selects.left.value && selects.left.value === selects.right.value) {
      const other = side === "left" ? "right" : "left";
      selects[other].value = [...selects[other].options].find(option => option.value !== selects[side].value)?.value || "";
    }
    connect();
  });
}
function png(canvas) {
  return new Promise((resolve, reject) => canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error("Image encoding failed.")), "image/png"));
}
function jpeg(canvas) {
  return new Promise((resolve, reject) => canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error("Image encoding failed.")), "image/jpeg", 0.98));
}
function drawExposure(canvas, video, brightness) {
  const {width, height} = canvas;
  const context = canvas.getContext("2d");
  context.save();
  if (brightness < 1) {
    context.fillStyle = "#000";
    context.fillRect(0, 0, width, height);
    context.globalAlpha = brightness;
  }
  context.drawImage(video, 0, 0, width, height);
  if (brightness > 1) {
    context.globalCompositeOperation = "lighter";
    context.globalAlpha = brightness - 1;
    context.drawImage(video, 0, 0, width, height);
  }
  context.restore();
}
function nextCameraFrame(video) {
  return new Promise((resolve, reject) => {
    let frame;
    let poll;
    const clear = () => {
      clearTimeout(timeout);
      clearInterval(poll);
      if (frame !== undefined) video.cancelVideoFrameCallback?.(frame);
    };
    const timeout = setTimeout(() => { clear(); reject(new Error("A camera stopped delivering fresh frames.")); }, 3000);
    const done = () => { clear(); resolve(); };
    if (video.requestVideoFrameCallback) frame = video.requestVideoFrameCallback(done);
    else {
      const start = video.currentTime;
      poll = setInterval(() => { if (video.currentTime > start) done(); }, 20);
    }
  });
}

async function captureOriginals(afterDraw, checkCapture = () => {}) {
  if (el("capture").disabled) throw new Error("Connect both cameras and wait for live frames before capturing.");
  const setup = cameraSetupId;
  const run = generation;
  const size = resolution.value === "calibrated" ? [1024, 576] : [1920, 1080];
  busy = true;
  buttons();
  try {
    await Promise.all(sides.map(side => nextCameraFrame(videos[side])));
    checkCapture();
    if (setup !== cameraSetupId) throw new Error("Camera setup changed during capture.");
    // Draw the two unadjusted views in one event-loop turn.
    const frames = sides.map(side => {
      const video = videos[side];
      if (!live(side) || video.videoWidth !== size[0] || video.videoHeight !== size[1])
        throw new Error("The delivered frames do not match the selected resolution. Reconnect both cameras.");
      const canvas = document.createElement("canvas");
      [canvas.width, canvas.height] = size;
      canvas.getContext("2d").drawImage(video, 0, 0);
      return canvas;
    });
    const pair = document.createElement("canvas");
    pair.width = size[0] * 2;
    pair.height = size[1];
    frames.forEach((canvas, i) => pair.getContext("2d").drawImage(canvas, i * size[0], 0));
    const [pose, originals] = await Promise.all([afterDraw(), Promise.all([...frames, pair].map(png))]);
    if (setup !== cameraSetupId) throw new Error("Camera setup changed during capture.");
    message("Pair captured.");
    return {pose, originals};
  } finally {
    if (run === generation) { busy = false; buttons(); }
  }
}
el("connect").addEventListener("click", connect);
resolution.addEventListener("change", () => {
  if (sides.some(live)) connect();
  else changeCameraSetup();
});
el("stop").addEventListener("click", stop);
function renderPreviews(now) {
  previewRequest = null;
  const brightness = exposure.valueAsNumber / 100;
  if (brightness === 1 || !sides.some(live)) {
    for (const display of Object.values(displays)) display.hidden = true;
    return;
  }
  if (now - lastPreview >= 33) {
    lastPreview = now;
    for (const side of sides) {
      const video = videos[side];
      if (!live(side) || video.readyState < 2 || !video.videoWidth) continue;
      const display = displays[side];
      const width = video.videoWidth;
      const height = video.videoHeight;
      if (display.width !== width) display.width = width;
      if (display.height !== height) display.height = height;
      drawExposure(display, video, brightness);
      display.hidden = false;
    }
  }
  previewRequest = requestAnimationFrame(renderPreviews);
}
function updateExposure() {
  el("exposure-info").value = exposure.value + "%";
  if (previewRequest !== null) cancelAnimationFrame(previewRequest);
  lastPreview = -Infinity;
  renderPreviews(performance.now());
}
exposure.addEventListener("input", updateExposure);
exposure.addEventListener("change", updateExposure);
updateExposure();
el("refresh").addEventListener("click", async () => {
  try {
    const before = sides.map(side => selects[side].value);
    await listDevices();
    if (sides.some((side, index) => live(side) && selects[side].value !== before[index])) stop();
    buttons();
    message("Device list refreshed. Connect cameras to apply the selections.");
  } catch (error) {message(explain(error), true);}
});
navigator.mediaDevices?.addEventListener("devicechange", () => message("Devices changed. Refresh devices and connect cameras again."));
window.addEventListener("pagehide", () => {
  generation++;
  sides.forEach(stopSide);

});
buttons();
