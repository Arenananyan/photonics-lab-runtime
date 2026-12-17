"use strict";

// Only references and diagnostics enter the transcript. Image blobs live in
// this origin's IndexedDB, outside the text supplied to the lab assistant.
let stereoCurrent = null;
let stereoDB;
const volatilePairs = new Map();
const stereoText = (en, hy) => document.documentElement.lang === "hy" ? hy : en;
function stereoDatabase() {
  if (!stereoDB) stereoDB = new Promise((resolve, reject) => {
    const opening = indexedDB.open("labStereoCaptures", 1);
    opening.onupgradeneeded = () => {
      opening.result.createObjectStore("pairs", {keyPath: "id"}).createIndex("thread", "threadId");
    };
    opening.onsuccess = () => resolve(opening.result);
    opening.onerror = () => reject(opening.error);
  });
  return stereoDB;
}
async function stereoStore(record) {
  try {
    const db = await stereoDatabase();
    // Private WebKit stores accept bytes but may abort transactions containing a Blob.
    const originals = await Promise.all(record.originals.map(png => png.arrayBuffer()));
    await new Promise((resolve, reject) => {
      const tx = db.transaction("pairs", "readwrite");
      tx.objectStore("pairs").put({...record, originals});
      tx.oncomplete = resolve;
      tx.onabort = tx.onerror = () => reject(tx.error);
    });
    return true;
  } catch {
    volatilePairs.set(record.id, record);
    return false;
  }
}
async function stereoRecord(id) {
  if (volatilePairs.has(id)) return volatilePairs.get(id);
  const db = await stereoDatabase();
  const record = await new Promise((resolve, reject) => {
    const read = db.transaction("pairs").objectStore("pairs").get(id);
    read.onsuccess = () => resolve(read.result);
    read.onerror = () => reject(read.error);
  });
  if (record) {
    record.originals = record.originals.map(png => png instanceof Blob ? png : new Blob([png], {type: "image/png"}));
  }
  return record;
}
async function deleteStereoCaptures(threadId) {
  if (stereoCurrent?.threadId === threadId) stereoCurrent = null;
  for (const [id, record] of volatilePairs) if (record.threadId === threadId) volatilePairs.delete(id);
  let db;
  try { db = await stereoDatabase(); } catch { return; }
  await new Promise((resolve, reject) => {
    const tx = db.transaction("pairs", "readwrite");
    const cursor = tx.objectStore("pairs").index("thread").openCursor(IDBKeyRange.only(threadId));
    cursor.onsuccess = () => {
      const entry = cursor.result;
      if (entry) { entry.delete(); entry.continue(); }
    };
    tx.oncomplete = resolve;
    tx.onabort = tx.onerror = () => reject(tx.error);
  });
}
function stereoPost(text, data) {
  return postExperiment("experiment/chat", {text, mode: "printer", ...data});
}
function stereoKeys(meta) {
  return {thread_id: meta.threadId, capture_id: meta.id, setup_id: meta.setupId};
}
function currentStereo(threadId) {
  return stereoCurrent?.threadId === threadId && stereoCurrent.setupId === cameraSetupId ? stereoCurrent : null;
}
function hasStereoSelection(threadId) {
  return Boolean(currentStereo(threadId)?.picks.every(Boolean));
}
function stereoMoveContext(threadId) {
  const meta = currentStereo(threadId);
  return meta ? stereoKeys(meta) : {setup_id: cameraSetupId};
}
function discardCameraSetup(event) {
  const old = stereoCurrent;
  stereoCurrent = null;
  if (old) {
    stereoPost("invalidate camera setup", {...stereoKeys(old), setup_id: event.detail}).catch(() => {});
    window.dispatchEvent(new Event("stereo-state-change"));
  }
}
window.addEventListener("camera-setup-changed", discardCameraSetup);
el("stereo-order")?.addEventListener("change", () => {
  if (!el("stereo-order").checked) changeCameraSetup();
});

async function analysisFrame(blob) {
  const url = URL.createObjectURL(blob);
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    const canvas = document.createElement("canvas");
    canvas.width = image.naturalWidth;
    canvas.height = image.naturalHeight;
    canvas.getContext("2d").drawImage(image, 0, 0);
    return frameBase64(await jpeg(canvas));
  } finally { URL.revokeObjectURL(url); }
}
function stereoSummary(meta, result) {
  meta.marks = result.marks;
  meta.points.push({number: result.point_number, xyz: result.point, marks: result.marks});
  const xyz = ["x", "y", "z"].map(axis => axis.toUpperCase() + " " + result.point[axis].toFixed(2)).join(", ");
  return result.summary + " " + stereoText("Point ", "Կետ ") + result.point_number + " · " + xyz + " mm" + " (" +
    stereoText("capture ", "նկար՝ ") + new Date(meta.when).toLocaleTimeString() + "). " +
    stereoText("Preview travel above it with", "Վերևից մոտենալու ուղին դիտելու հրաման՝") +
    " move to point " + result.point_number + " Z [SPEED].";
}
// Find compact cap silhouettes against the light registration paper. Work in
// camera pixels only; these detections never enter the registered point list.
async function findImageCap(blob) {
  const url = URL.createObjectURL(blob);
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    const canvas = document.createElement("canvas");
    canvas.width = 480;
    canvas.height = Math.round(480 * image.naturalHeight / image.naturalWidth);
    const ctx = canvas.getContext("2d");
    ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
    const w = canvas.width, h = canvas.height;
    const pixels = ctx.getImageData(0, 0, w, h).data;
    const mask = new Uint8Array(w * h);
    for (let i = 0; i < mask.length; i++) {
      const [r,g,b] = pixels.subarray(4*i, 4*i+3);
      // Saturated red caps or dark neutral caps on a lighter work surface.
      if (r > 50 && r > 1.55*g && r > 1.5*b) mask[i] = 2;
      else if (Math.max(r,g,b) < 89) mask[i] = 1;
    }
    const queue = new Int32Array(mask.length);
    const candidates = [];
    for (let start = 0; start < mask.length; start++) {
      const color = mask[start];
      if (!color) continue;
      let n = 1, xmin = w, ymin = h, xmax = 0, ymax = 0;
      queue[0] = start;
      mask[start] = 0;
      for (let k = 0; k < n; k++) {
        const idx = queue[k], x = idx % w, y = Math.floor(idx/w);
        xmin = Math.min(xmin,x); xmax = Math.max(xmax,x);
        ymin = Math.min(ymin,y); ymax = Math.max(ymax,y);
        for (const j of [x > 0 ? idx-1 : -1, x+1 < w ? idx+1 : -1, idx-w, idx+w]) {
          if (mask[j] === color) { mask[j] = 0; queue[n++] = j; }
        }
      }
      const width = xmax-xmin+1, height = ymax-ymin+1;
      const fill = n/(width*height);
      if (width < 11 || height < 11 || width > w*.33 || height > h*.55 ||
          width/height < .5 || width/height > 1.85 || fill < .48 || fill > .91 ||
          xmin === 0 || ymin === 0 || xmax === w-1 || ymax === h-1) continue;
      const cx = (xmin+xmax)/2, cy = (ymin+ymax)/2;
      let outside = 0, bright = 0;
      for (let k = 0; k < n; k++) {
        const dx = (queue[k]%w-cx)/(width/2), dy = (Math.floor(queue[k]/w)-cy)/(height/2);
        if (dx*dx+dy*dy > 1.12) outside++;
      }
      for (let k = 0; k < 24; k++) {
        const angle = k*Math.PI/12;
        const x = Math.round(cx+.68*width*Math.cos(angle)), y = Math.round(cy+.68*height*Math.sin(angle));
        if (x>=0 && x<w && y>=0 && y<h && pixels[4*(y*w+x)+1] > 92) bright++;
      }
      if (outside/n < .065 && bright >= 10) candidates.push({color, cx: (cx+.5)/w, cy: (cy+.5)/h,
        width: width/w, height: height/h});
    }
    return candidates;
  } finally { URL.revokeObjectURL(url); }
}

async function locateCaps(originals) {
  const [first, second] = await Promise.all(originals.slice(0,2).map(findImageCap));
  for (const color of [2,1]) {
    const pairs = [];
    for (const a of first) for (const b of second) {
      const ratio = a.width*a.height/(b.width*b.height);
      if (a.color === color && b.color === color && ratio > .45 && ratio < 2.2) pairs.push([a,b]);
    }
    if (pairs.length === 1) return pairs[0];
    if (pairs.length > 1) throw new Error(stereoText("Several possible caps match. Isolate one cylinder and capture again.", "Գտնվել է մի քանի հնարավոր կափարիչ։ Առանձնացրեք մեկ գլան և նորից նկարեք։"));
  }
  throw new Error(stereoText("Could not identify a matching cylinder cap in both views.", "Երկու պատկերներում համապատասխան կափարիչ չհայտնաբերվեց։"));
}

const slideErrorMessages = {
  "Glass detection needs two Full HD camera frames.": "Ապակին հայտնաբերելու համար անհրաժեշտ է երկու Full HD պատկեր։",
  "Could not identify the four bed marks in both views. Keep A through D visible.": "Չորս հենակետերը չեն երևում երկու պատկերներում։ Նկարեք այնպես, որ A, B, C և D նշաններն էլ երևան։",
  "No matching microscope slide outline found in both views.": "Ապակու համապատասխան ուրվագիծը չի գտնվել երկու պատկերներում։",
  "Several slide outlines match. Place one slide on the bed.": "Մի քանի ուրվագիծ է համընկնում։ Հարթակի վրա դրեք մեկ առարկայական ապակի։",
  "Could not analyze the camera pair. Capture both Full HD frames again.": "Չհաջողվեց վերլուծել զույգը։ Նորից նկարեք երկու Full HD պատկերները։",
  "The saved Raman XY calibration is unavailable. Check the calibration file.": "Ռամանի XY չափաբերման տվյալները հասանելի չեն։ Ստուգեք չափաբերման ֆայլը։"
};

function slideErrorText(message) {
  return stereoText(message, slideErrorMessages[message] || message);
}

function glassResultText(meta) {
  const xy = meta.glassBedXY;
  if (!Array.isArray(xy) || xy.length !== 2) return meta.glassSummary;
  return stereoText(meta.glassSummary,
    "Ապակին հայտնաբերվել է։ Կենտրոնի մոտավոր դիրքը՝ X " + xy[0].toFixed(1) + ", Y " + xy[1].toFixed(1) + " մմ։ Մակերևույթի Z-ը չափված չէ։");
}

const analysisInFlight = new Map();
async function loadPumpReachMap(meta, originals = null) {
  try {
    if (!originals) {
      const record = await stereoRecord(meta.id);
      if (record?.threadId !== meta.threadId) throw new Error(stereoText("Original frames unavailable.", "Բնօրինակ պատկերները հասանելի չեն։"));
      originals = record.originals;
    }
    const frames = await Promise.all(originals.slice(0, 2).map(frameBase64));
    const result = await stereoPost("map pump reach", {...stereoKeys(meta), frames});
    if (result.capture_id !== meta.id) throw new Error(stereoText("The capture changed.", "Նկարը փոխվել է։"));
    meta.pumpReachMap = result.pump_reach_map || null;
    meta.pumpReachError = result.pump_reach_error || "";
  } catch (error) {
    meta.pumpReachMap = null;
    meta.pumpReachError = error.message;
  }
  return meta.pumpReachMap;
}

async function analyzeGlass(meta, {drops = false, onChange = () => {}, checkCurrent = () => {}} = {}) {
  checkCurrent();
  if (analysisInFlight.has(meta.id)) throw new Error(stereoText("This capture is already being analyzed.", "Այս նկարն արդեն վերլուծվում է։"));
  analysisInFlight.set(meta.id, drops ? "drops" : "glass");
  // A fresh analysis invalidates any selection and the old motion preview.
  meta.selectedDropId = null;
  meta.detectionRevision = null;
  meta.drops = null;
  meta.glassTargetAvailable = false;
  meta.pumpGlassTargetAvailable = false;
  meta.pumpCalibrationError = "";
  meta.pumpChannelCalibrationErrors = {};
  meta.pumpCapturePoseError = "";
  meta.previewExpiresAt = null;
  meta.glassOutlines = null;
  meta.glassBedXY = null;
  meta.calibrationError = "";
  meta.glassSummary = "";
  meta.analysisError = "";
  onChange();
  try {
    const record = await stereoRecord(meta.id);
    if (!record || record.threadId !== meta.threadId) {
      throw new Error(stereoText("The original frames are unavailable. Capture a fresh pair.", "Բնօրինակները հասանելի չեն։ Նկարեք նոր զույգ։"));
    }
    const frames = await Promise.all(record.originals.slice(0, 2).map(frameBase64));
    checkCurrent();
    const result = await stereoPost(drops ? "analyze drops frames" : "analyze glass frames", {...stereoKeys(meta), frames});
    checkCurrent(result);
    meta.pumpReachMap = result.pump_reach_map || null;
    meta.pumpReachError = result.pump_reach_error || "";
    meta.glassTargetAvailable = result.glass_target_available === true;
    meta.pumpGlassTargetAvailable = result.pump_glass_target_available === true;
    meta.pumpCalibrationError = result.pump_calibration_error || "";
    meta.pumpChannelCalibrationErrors = result.pump_channel_calibration_errors || {};
    meta.pumpCapturePoseError = result.pump_capture_pose_error || "";
    meta.pumpHeadOffsetsXY = result.pump_head_offsets_xy_mm || {};
    if ((meta.glassTargetAvailable || meta.pumpGlassTargetAvailable) && Number.isFinite(result.preview_remaining_seconds)) {
      const remaining = Math.max(0, result.preview_remaining_seconds * 1000);
      const expiry = Date.now() + remaining;
      meta.previewExpiresAt = expiry;
      setTimeout(() => {
        if (meta.previewExpiresAt !== expiry) return;
        meta.glassTargetAvailable = false;
        meta.pumpGlassTargetAvailable = false;
        onChange();
      }, remaining);
    }
    meta.ramanSpotOffset = result.raman_spot_offset_xy_mm;
    meta.glassOutlines = result.glass_outlines;
    meta.glassSummary = result.summary;
    meta.glassBedXY = result.bed_xy_mm;
    meta.drops = drops ? result.drops : null;
    meta.calibrationError = result.calibration_error || "";
    meta.detectionRevision = result.detection_revision ?? null;
    meta.analysisFinishedAt = Date.now();
    return drops ? dropResultText(meta.drops) : glassResultText(meta);
  } catch (error) {
    meta.analysisError = error.message;
    throw new Error(slideErrorText(error.message));
  } finally {
    analysisInFlight.delete(meta.id);
    onChange();
  }
}

async function runStereoAction(action, {threadId, attach, onChange, dryRunId, slideMode = false, capture = null, approvedPair = null}) {
  if (action === "camera") return stereoText("Camera setup opened.", "Տեսախցիկների կարգավորումները բաց են։");
  if (action === "connect cameras") { await connect(); return el("status").textContent; }
  let meta = currentStereo(threadId);
  if (action === "detect drops" || action === "detect glass") {
    meta = capture || meta;
    if (!meta || meta.threadId !== threadId || meta.imageSize?.[0] !== 1920) {
      return stereoText("Use Capture pair to take two Full HD frames, then detect the slide or drops.", "Սեղմեք «Նկարել զույգը»՝ երկու Full HD պատկեր ստանալու համար, ապա գտեք ապակին կամ կաթիլները։");
    }
    return analyzeGlass(meta, {drops: action === "detect drops", onChange});
  }
  if (action === "capture pair" || action === "detect object") {
    const slidePair = slideMode && action === "capture pair" && !dryRunId;
    if (approvedPair) {
      await connectApprovedPair(approvedPair);
    } else if ((dryRunId || slidePair) && resolution.value !== "preview") {
      resolution.value = "preview";
      if (sides.some(live)) await connect();
    }
    if (!approvedPair && !sides.every(live)) await connect();
    if (approvedPair) checkCapturePlan(approvedPair);
    if (el("capture").disabled) throw new Error(el("status").textContent);
    const streamIds = sides.map(side => streams[side].getVideoTracks()[0].getSettings().deviceId || selects[side].value);
    meta = {id: crypto.randomUUID(), threadId, setupId: cameraSetupId, when: Date.now(),
      imageSize: resolution.value === "calibrated" ? [1024, 576] : [1920, 1080],
      order: Boolean(el("stereo-order")?.checked), reference: {}, picks: [null, null], points: []};
    const dryContext = dryRunId ? {run_id: dryRunId, registration: "replacement-bed"} : {};
    if (slidePair) {
      dryContext.glass_capture = true;
      meta.glassCapture = true;
    }
    if (dryRunId) meta.registration = "replacement-bed";
    const context = {...stereoKeys(meta), ...dryContext};
    const settings = {image_size: meta.imageSize, camera_ids: streamIds, camera_order_verified: meta.order};
    let result;
    if (approvedPair) {
      Object.assign(context, {capture_pair_run: true, run_id: approvedPair.runId});
      const begin = await stereoPost("begin capture", {...context, ...settings});
      checkCapturePlan(approvedPair);
      if (begin.run_id !== context.run_id || begin.capture_id !== meta.id || begin.phase !== "capturing")
        throw new Error("The printer did not confirm this capture. Request a new pair.");
      result = await captureOriginals(async () => {
        checkCapturePlan(approvedPair);
        return stereoPost("finish capture", context);
      }, () => checkCapturePlan(approvedPair));
      checkCapturePlan(approvedPair);
      const finish = result.pose;
      if (finish.run_id !== context.run_id || finish.capture_id !== meta.id || finish.phase !== "completed" || finish.pose_error ||
          !Array.isArray(finish.capture_pose) || finish.capture_pose.length !== 3 || !finish.capture_pose.every(Number.isFinite))
        throw new Error(finish.pose_error || "The printer could not verify the pose for this pair.");
    } else {
      stereoCurrent = null;
      // Camera-only and diagnostic workflows can also keep photos without a verified pose.
      let beginError = "";
      try { await stereoPost("begin capture", {...context, ...settings}); }
      catch (error) { beginError = error.message; }
      result = await captureOriginals(async () => {
        if (beginError) return {pose_error: beginError};
        try { return await stereoPost("finish capture", context); }
        catch (error) { return {pose_error: error.message}; }
      });
    }
    const {pose, originals} = result;
    if (meta.setupId !== cameraSetupId) throw new Error("Camera setup changed. Capture a new pair.");
    meta.poseError = pose.pose_error;
    meta.pose = pose.capture_pose;
    meta.verified = Boolean(pose.framing_verified);
    meta.expectedReferences = pose.reference_projections;
    if (approvedPair && meta.imageSize[0] === 1920) {
      await loadPumpReachMap(meta, originals);
      checkCapturePlan(approvedPair);
    }
    const persisted = await stereoStore({id: meta.id, threadId, originals});
    if (approvedPair) {
      try { checkCapturePlan(approvedPair); }
      catch (error) {
        volatilePairs.delete(meta.id);
        if (persisted) (await stereoDatabase()).transaction("pairs", "readwrite").objectStore("pairs").delete(meta.id);
        throw error;
      }
    }
    if (!persisted) meta.storageWarning = stereoText("Browser storage is full or unavailable. Download the originals before reloading.",
      "Պահոցը հասանելի չէ։ Մինչ էջը թարմացնելը ներբեռնեք բնօրինակները։");
    stereoCurrent = meta;
    attach(meta);
    onChange();
    if (action === "capture pair") return stereoText("Saved both camera frames.", "Երկու պատկերներն էլ պահպանված են։") +
      (meta.poseError ? " " + meta.poseError : "");
  }
  if (!meta) throw new Error("Capture a fresh pair in this chat.");
  let response;
  if (action === "measure point") {
    if (meta.poseError) throw new Error(meta.poseError);
    if (!meta.order || !meta.verified) throw new Error("Verify the camera order and registration marks before measuring printer XYZ.");
    if (!meta.picks.every(Boolean)) throw new Error("Select the same physical mark in both saved frames.");
    response = await stereoPost(action, {...stereoKeys(meta), pixels: meta.picks});
  } else if (action === "detect object" || action === "analyze captured pair") {
    meta.cylinderPoint = null;
    const record = await stereoRecord(meta.id);
    if (!record) throw new Error("The original frames are unavailable. Capture a fresh pair.");
    let frames;
    if (!meta.poseError) {
      frames = await Promise.all(record.originals.slice(0, 2).map(analysisFrame));
      if (!meta.referenceChecked) {
        meta.verified = false;
        try {
          const check = await stereoPost("verify reference", {...stereoKeys(meta), frames});
          meta.reference = check.reference_pixels;
          meta.verified = meta.order = meta.referenceChecked = check.framing_verified;
          meta.pickMode = "point";
          meta.referenceNote = check.summary;
        } catch (error) { meta.referenceNote = error.message; }
        onChange();
      }
    }
    if (!meta.verified || meta.poseError) {
      meta.imageCaps = await locateCaps(record.originals);
      onChange();
      return stereoText("Cylinder cap located in both images. Printer XYZ unavailable.",
        "Գլանի կափարիչը հայտնաբերվել է երկու պատկերներում։ Տպիչի XYZ կոորդինատները չափելու համար ստուգեք հենակետերը։") + " " + (meta.poseError || meta.referenceNote);
    }
    response = await stereoPost("detect object", {...stereoKeys(meta), frames});
  } else throw new Error("Unknown camera action.");
  if (currentStereo(threadId) !== meta) throw new Error("The camera setup changed during analysis. Capture a fresh pair.");
  if (action !== "measure point") meta.cylinderPoint = response.point_number;
  const result = stereoSummary(meta, response);
  onChange();
  return result;
}

const stereoViews = new Map();
const cleanupStereoViews = new MutationObserver(() => {
  for (const [node, urls] of stereoViews) {
    if (!node.isConnected) {
      urls.forEach(url => URL.revokeObjectURL(url));
      stereoViews.delete(node);
    }
  }
});
cleanupStereoViews.observe(document.body, {childList: true, subtree: true});
function stereoElement(tag, text) {
  const element = document.createElement(tag);
  if (text) element.textContent = text;
  return element;
}
function precisionPicker(img, size, read, write) {
  const controls = stereoElement("div");
  controls.className = "stereo-precision";
  const coords = stereoElement("output");
  coords.className = "stereo-pixel";
  coords.setAttribute("aria-label", stereoText("Original pixel coordinates", "Բնօրինակի պիքսելային կոորդինատներ"));
  const lens = stereoElement("canvas");
  const extent = 45, half = (extent - 1) / 2, zoom = 4;
  lens.className = "stereo-loupe";
  lens.width = lens.height = extent * zoom;
  lens.setAttribute("aria-label", stereoText("Magnified selection. Tap to refine.", "Խոշորացված պատկեր։ Դիպչեք կետը ճշգրտելու համար։"));
  const arrows = stereoElement("div");
  arrows.className = "stereo-nudges";
  const keys = {ArrowLeft: [-1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1], ArrowRight: [1, 0]};
  function nudge(key) {
    const pick = read();
    if (pick) write(pick.map((v, axis) => v + keys[key][axis]));
  }
  const buttons = [
    ["ArrowLeft", "←", stereoText("One pixel left", "Մեկ պիքսել ձախ")],
    ["ArrowUp", "↑", stereoText("One pixel up", "Մեկ պիքսել վերև")],
    ["ArrowDown", "↓", stereoText("One pixel down", "Մեկ պիքսել ներքև")],
    ["ArrowRight", "→", stereoText("One pixel right", "Մեկ պիքսել աջ")]
  ];
  for (const [key, glyph, label] of buttons) {
    const button = stereoElement("button", glyph);
    button.type = "button";
    button.setAttribute("aria-label", label);
    button.title = label;
    button.onclick = () => nudge(key);
    arrows.append(button);
  }
  img.tabIndex = 0;
  img.setAttribute("aria-keyshortcuts", "Enter ArrowLeft ArrowRight ArrowUp ArrowDown");
  img.onkeydown = event => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      if (!read()) write(size.map(length => Math.floor(length / 2)));
    } else if (event.key in keys && read()) {
      event.preventDefault();
      nudge(event.key);
    }
  };
  lens.onclick = event => {
    const pick = read();
    if (!pick) return;
    const rect = lens.getBoundingClientRect();
    write([pick[0] - half + Math.floor((event.clientX - rect.left) * extent / rect.width),
      pick[1] - half + Math.floor((event.clientY - rect.top) * extent / rect.height)]);
  };
  const redraw = () => {
    const pick = read();
    controls.hidden = !pick;
    if (!pick) return;
    coords.value = pick.join(", ") + " px";
    if (!img.complete || !img.naturalWidth) return;
    const ctx = lens.getContext("2d");
    ctx.fillStyle = "#182020";
    ctx.fillRect(0, 0, lens.width, lens.height);
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(img, pick[0] - half, pick[1] - half, extent, extent, 0, 0, lens.width, lens.height);
    const center = (half + .5) * zoom;
    ctx.beginPath();
    for (const sign of [-1, 1]) {
      ctx.moveTo(center, center + sign * 5); ctx.lineTo(center, center + sign * 16);
      ctx.moveTo(center + sign * 5, center); ctx.lineTo(center + sign * 16, center);
    }
    ctx.strokeStyle = "#10231b"; ctx.lineWidth = 3; ctx.stroke();
    ctx.strokeStyle = "#7cffac"; ctx.lineWidth = 1; ctx.stroke();
  };
  img.addEventListener("load", redraw);
  controls.append(coords, lens, arrows);
  redraw();
  return {controls, redraw};
}

function renderStereoCapture(meta, {threadId, onChange, onPick, measure, analyze}) {
  const root = stereoElement("section");
  root.className = "stereo-attachment";
  root.setAttribute("aria-label", stereoText("Stereo capture", "Զույգ պատկերներ"));
  const active = currentStereo(threadId)?.id === meta.id;
  const dryCapture = meta.registration === "replacement-bed";
  const canPick = active && meta.order && !meta.poseError && !dryCapture && !meta.glassCapture;
  const size = meta.imageSize;
  root.append(stereoElement("strong", stereoText("Stereo capture", "Զույգ պատկերներ") + " · " + size.join(" × ") +
    stereoText(" per view", " յուրաքանչյուր պատկերում")));
  if (meta.pose) root.append(stereoElement("small", stereoText("Printer pose at capture", "Տպիչի դիրքը նկարելիս") +
    " · XYZ " + meta.pose.map(v => v.toFixed(2)).join(", ") + " mm"));
  if (meta.poseError) root.append(stereoElement("p", meta.poseError));
  if (meta.storageWarning) root.append(stereoElement("p", meta.storageWarning));
  if (meta.apexPixels) root.append(stereoElement("small", stereoText("The crosses show the matched black dot.",
    "Խաչերով նշված է երկու պատկերներում նույնականացված սև կետը։")));
  const selector = stereoElement("select");
  const labels = {point: stereoText("Measurement point", "Չափման կետ"), A: "A · X 0, Y −3 mm", B: "B · X 160, Y 40 mm", C: "C · X 2, Y 140 mm"};
  Object.entries(labels).forEach(([value, label]) => selector.add(new Option(label, value)));
  selector.value = meta.pickMode || (meta.verified ? "point" : "A");
  selector.setAttribute("aria-label", stereoText("Mark to select in both images", "Երկու պատկերներում նշվող կետը"));
  selector.onchange = () => { meta.pickMode = selector.value; onChange(); };
  if (canPick) {
    root.append(stereoElement("p", meta.verified
      ? stereoText("Select the same physical point in both views.", "Նույն ֆիզիկական կետը նշեք երկու պատկերներում։")
      : stereoText("Detect cylinder checks A, B and C automatically. You can also select the marks manually.",
          "Գլանի հայտնաբերումն ինքնաշխատ ստուգում է A, B և C հենակետերը։ Կարող եք նաև ձեռքով նշել դրանք։")));
    root.append(stereoElement("small", stereoText(
      "Click a mark, then tap the magnified detail or use the arrows to adjust one original pixel.",
      "Սեղմեք նշագծի վրա, ապա դիպչեք խոշորացված հատվածին կամ սլաքներով ճշգրտեք մեկ պիքսելով։")));
    if (!meta.verified) root.append(selector);
    else selector.value = "point";
  } else if (!dryCapture && !meta.glassCapture && !meta.order) {
    root.append(stereoElement("p", stereoText(
      "Detect cylinder checks camera order using the paper marks. For manual verification, the probe belongs on the right in the first view and on the left in the second.",
      "Գլանի հայտնաբերումը ստուգում է տեսախցիկների հերթականությունը թղթի հենակետերով։ Ձեռքով ստուգելիս զոնդն առաջին պատկերում պետք է լինի աջ կողմում, երկրորդում՝ ձախ։")));
    const setup = stereoElement("button", stereoText("Review camera order", "Ստուգել տեսախցիկների հերթականությունը"));
    setup.type = "button";
    setup.className = "button secondary";
    setup.onclick = () => {
      openCameras();
      el("stereo-order").focus();
    };
    root.append(setup);
  }
  const grid = stereoElement("div");
  grid.className = "stereo-frames";
  const showGuides = !meta.verified && meta.referenceNote && meta.expectedReferences;
  if (showGuides) {
    const label = stereoElement("label");
    const toggle = stereoElement("input");
    toggle.type = "checkbox";
    toggle.onchange = () => grid.classList.toggle("show-reference-guides", toggle.checked);
    label.append(toggle, " ", stereoText("Show where A, B and C were in the saved calibration",
      "Ցույց տալ A, B և C կետերի դիրքերը պահպանված տրամաչափման մեջ"));
    root.append(label);
  }
  const images = [];
  const downs = [];
  let selectionAction;
  const markType = dryCapture ? "point" : selector.value;
  const picks = markType === "point" ? meta.picks : (meta.reference[markType] ||= [null, null]);
  const validSelection = () => meta.verified ? meta.picks.every(Boolean) :
    ["A", "B", "C"].every(mark => meta.reference[mark]?.every(Boolean));
  ["left", "right"].forEach((side, i) => {
    const col = stereoElement("div");
    col.dataset.view = side;
    const photo = stereoElement("div");
    photo.className = "stereo-photo";
    const img = stereoElement("img");
    img.alt = i === 0 ? stereoText("First calibration view", "Առաջին տեսախցիկի պատկեր") : stereoText("Second calibration view", "Երկրորդ տեսախցիկի պատկեր");
    images.push(img);
    photo.append(img);
    if (meta.glassOutlines?.[i]) {
      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("viewBox", `0 0 ${size[0]} ${size[1]}`);
      svg.setAttribute("aria-hidden", "true");
      svg.style.cssText = "position:absolute;inset:0;width:100%;height:100%;pointer-events:none";
      const outline = document.createElementNS(svg.namespaceURI, "polygon");
      outline.setAttribute("points", meta.glassOutlines[i].map(point => point.join(",")).join(" "));
      outline.setAttribute("fill", "none");
      outline.setAttribute("stroke", "#00aa89");
      outline.setAttribute("stroke-width", "2");
      outline.setAttribute("vector-effect", "non-scaling-stroke");
      svg.append(outline);
      photo.append(svg);
    }
    if (showGuides) {
      for (const [name, views] of Object.entries(meta.expectedReferences)) {
        const guide = stereoElement("b", name);
        guide.className = "reference-guide";
        guide.style.left = 100 * (views[i][0] + .5) / size[0] + "%";
        guide.style.top = 100 * (views[i][1] + .5) / size[1] + "%";
        photo.append(guide);
      }
    }
    const cap = meta.imageCaps?.[i];
    if (cap) {
      const outline = stereoElement("div");
      outline.className = "cap-outline";
      Object.assign(outline.style, {left: (cap.cx-cap.width/2)*100+"%", top: (cap.cy-cap.height/2)*100+"%",
        width: cap.width*100+"%", height: cap.height*100+"%"});
      photo.append(outline);
    }
    const marker = stereoElement("span");
    marker.setAttribute("aria-hidden", "true");
    photo.append(marker);
    const mark = () => {
      const pixel = picks[i] || (markType === "point" ? meta.marks?.[i] : null);
      marker.hidden = !pixel;
      if (pixel) {
        marker.style.left = (100 * (pixel[0] + .5) / size[0]) + "%";
        marker.style.top = (100 * (pixel[1] + .5) / size[1]) + "%";
      }
    };
    mark();
    const apex = meta.apexPixels?.[i];
    if (apex) {
      const cross = stereoElement("i");
      cross.className = "apex-cross";
      cross.setAttribute("aria-hidden", "true");
      cross.style.left = (100 * (apex[0] + .5) / size[0]) + "%";
      cross.style.top = (100 * (apex[1] + .5) / size[1]) + "%";
      photo.append(cross);
    }
    let picker;
    if (canPick) {
      const write = point => {
        if (currentStereo(threadId)?.id !== meta.id || grid.classList.contains("show-reference-guides")) return;
        picks[i] = point.map((v, axis) => Math.max(0, Math.min(size[axis] - 1, Math.round(v))));
        mark();
        picker.redraw();
        if (selectionAction) selectionAction.disabled = !validSelection();
        (onPick || onChange)();
      };
      picker = precisionPicker(img, size, () => picks[i], write);
      img.addEventListener("click", event => {
        const rect = img.getBoundingClientRect();
        write([Math.floor((event.clientX - rect.left) * size[0] / rect.width),
          Math.floor((event.clientY - rect.top) * size[1] / rect.height)]);
        img.focus({preventScroll: true});
      });
    }
    const link = stereoElement("a", i === 0 ? stereoText("First PNG", "Առաջին PNG") : stereoText("Second PNG", "Երկրորդ PNG"));
    link.download = new Date(meta.when).toISOString().replaceAll(":", "-") + "-" + side + ".png";
    downs.push(link);
    col.append(photo);
    if (picker) col.append(picker.controls);
    col.append(link);
    grid.append(col);
  });
  root.append(grid);
  const pairLink = stereoElement("a", stereoText("Combined PNG", "Միավորված PNG") + " · " + (size[0]*2) + " × " + size[1]);
  pairLink.download = new Date(meta.when).toISOString().replaceAll(":", "-") + "-pair.png";
  downs.push(pairLink);
  root.append(pairLink);
  const addAction = (caption, callback, disabled) => {
    const button = stereoElement("button", caption);
    button.className = "button secondary";
    button.type = "button";
    button.disabled = disabled;
    button.onclick = callback;
    root.append(button);
    return button;
  };
  if (canPick && !meta.verified) selectionAction = addAction(stereoText("Verify A/B/C", "Ստուգել A/B/C հենակետերը"), async event => {
    event.currentTarget.disabled = true;
    try {
      const result = await stereoPost("verify reference", {...stereoKeys(meta), reference_pixels: meta.reference});
      meta.referenceChecked = meta.verified = result.framing_verified;
      meta.pickMode = "point";
      meta.referenceNote = result.summary;
    } catch (error) { meta.referenceNote = error.message; }
    onChange();
  }, !validSelection());
  if (meta.referenceNote) root.append(stereoElement("p", meta.referenceNote));
  if (canPick && meta.verified) {
    selectionAction = addAction(stereoText("Measure selected point", "Չափել նշված կետը"), measure, !meta.picks.every(Boolean));
  }
  if (active && analyze && !dryCapture && !meta.glassCapture) addAction(stereoText("Detect cylinder in this pair", "Գտնել գլանն այս զույգում"), analyze, false);
  if (!dryCapture && size[0] === 1920) {
    addAction(stereoText("Detect glass in this pair", "Գտնել ապակին այս զույգում"), async event => {
      event.currentTarget.disabled = true;
      try { await analyzeGlass(meta, {onChange}); }
      catch { /* The capture records the failed analysis for the operator. */ }
    }, false);
    if (meta.analysisError || meta.glassSummary) root.append(stereoElement("p", meta.analysisError ? slideErrorText(meta.analysisError) : Array.isArray(meta.drops) ? dropResultText(meta.drops) : glassResultText(meta)));
  }
  stereoRecord(meta.id).then(record => {
    if (!root.isConnected) return;
    if (!record) throw new Error("Original frames are unavailable in this browser.");
    const urls = record.originals.map(blob => URL.createObjectURL(blob));
    stereoViews.set(root, urls);
    images.forEach((img, i) => { img.src = urls[i]; });
    downs.forEach((link, i) => { link.href = urls[i]; });
  }).catch(error => { if (root.isConnected) root.append(stereoElement("p", error.message)); });
  return root;
}
