"use strict";

function slideCapture(thread) {
  for (const turn of [...thread.turns].reverse()) {
    const capture = turn.capture;
    if (capture?.imageSize?.[0] === 1920 && capture.registration !== "replacement-bed") return capture;
  }
  return null;
}

function dropResultText(drops) {
  const matched = drops.filter(drop => drop.status === "matched").length;
  const review = drops.length - matched;
  if (!drops.length) return stereoText("Slide detected. No drops found.", "Ապակին հայտնաբերվել է։ Կաթիլներ չեն գտնվել։");
  const summary = stereoText(matched === 1 ? "1 matched drop" : matched + " matched drops", matched + " համընկնող կաթիլ");
  return summary + (review ? stereoText(" · " + review + " to review", " · " + review + " ստուգման ենթակա") : "");
}

function dropColorText(color) {
  const labels = {blue: ["Blue", "Կապույտ"], yellow: ["Yellow", "Դեղին"], clear: ["Clear", "Անգույն"]};
  return stereoText(...(labels[color] || ["Uncertain", "Անորոշ"]));
}

function dropMatchLabel(drop) {
  if (drop.status === "matched") return stereoText("Both views", "Երկու տեսք");
  if (drop.review_reason === "one_view") {
    return drop.pixels[0] ? stereoText("Camera 1 only", "Միայն տեսախցիկ 1") : stereoText("Camera 2 only", "Միայն տեսախցիկ 2");
  }
  const reasons = {
    reflection: ["Unclear edge", "Անհստակ եզր"],
    ambiguous: ["Multiple possible matches", "Մի քանի հնարավոր համընկնում"],
    appearance: ["Color differs", "Գույնը տարբերվում է"]
  };
  return stereoText(...(reasons[drop.review_reason] || ["Review", "Ստուգել"]));
}

function dropElement(tag, className, label) {
  const element = stereoElement(tag, label);
  element.className = className;
  return element;
}

function inspectionHint(meta, selected, fresh) {
  if (!meta) return stereoText("Capture a pair to inspect a slide.", "Նկարեք զույգ՝ ապակին ուսումնասիրելու համար։");
  if (analysisInFlight.has(meta.id)) return stereoText("Comparing the two camera views…", "Համեմատվում են տեսախցիկների պատկերները…");
  if (meta.analysisError) return slideErrorText(meta.analysisError);
  if (!meta.glassOutlines) return stereoText("Detect the glass or find all drops in this capture.", "Այս պատկերներում գտեք ապակին կամ բոլոր կաթիլները։");
  if (!Array.isArray(meta.drops)) return stereoText("Glass located. Detect drops to inspect individual targets.", "Ապակին հայտնաբերվել է։ Գտեք կաթիլները՝ առանձին թիրախները տեսնելու համար։");
  if (!meta.drops.length) return stereoText("No drops found. Capture again after the sample changes.", "Կաթիլներ չեն գտնվել։ Նմուշը փոխելուց հետո կրկին նկարեք։");
  if (selected?.status === "review" || meta.drops.every(drop => drop.status === "review")) {
    const review = selected || meta.drops[0];
    const reasons = {
      reflection: ["A highlight obscures the edge. Adjust the light and capture both views again.",
        "Փայլը ծածկում է կաթիլի եզրը։ Փոխեք լուսավորությունը և կրկին նկարեք։"],
      ambiguous: ["Several nearby marks could match. Separate the drops or improve focus and recapture.",
        "Մոտակա մի քանի բծեր կարող են համընկնել։ Առանձնացրեք կաթիլները կամ հստակեցրեք ֆոկուսը և կրկին նկարեք։"],
      appearance: ["The two views disagree on color. Check the lighting and capture a new pair.",
        "Երկու տեսքերում գույները տարբերվում են։ Ստուգեք լույսը և նկարեք նոր զույգ։"],
      one_view: ["Visible in only one camera. Check for glare or obstruction in the other view and recapture.",
        "Կաթիլը երևում է միայն մեկ պատկերում։ Մյուս տեսախցիկի մոտ ստուգեք փայլը կամ փակող առարկան և կրկին նկարեք։"]
    };
    return stereoText(...(reasons[review.review_reason] || reasons.one_view));
  }
  if (!selected) return stereoText("Select a drop in either view or in the table.", "Ընտրեք կաթիլը պատկերում կամ աղյուսակում։");
  if (!fresh) return stereoText("Capture again and detect drops for a current movement preview.", "Շարժման ուղին դիտելու համար նկարեք նոր զույգ և կրկին գտեք կաթիլները։");
  return stereoText("Review the selected drop’s Raman coordinates or preview its approach.", "Դիտեք ընտրված կաթիլի Ռամանի կոորդինատները կամ մոտեցման ուղին։");
}

// Crop both views around their own slide quadrilateral. The backing pixels and
// projected drop centers stay in the original capture's coordinate system.
function inspectionCrop(size, corners) {
  if (!corners?.length) return [0, 0, size[0], size[1]];
  const xs = corners.map(p => p[0]), ys = corners.map(p => p[1]);
  const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  const aspect = 16 / 9;
  const width = Math.min(size[0], size[1] * aspect, Math.max(x1 - x0, (y1 - y0) * aspect) * 1.24);
  const height = width / aspect;
  return [Math.max(0, Math.min((x0+x1-width)/2, size[0]-width)),
          Math.max(0, Math.min((y0+y1-height)/2, size[1]-height)), width, height];
}

const inspectionPhotos = {id: null, generation: 0, urls: [], pending: null};
function clearInspectionPhotos() {
  if (!inspectionPhotos.id) return;
  ++inspectionPhotos.generation;
  inspectionPhotos.id = inspectionPhotos.pending = null;
  inspectionPhotos.urls.forEach(url => URL.revokeObjectURL(url));
  inspectionPhotos.urls = [];
}
function loadInspectionPhotos(meta) {
  if (inspectionPhotos.id === meta.id) return inspectionPhotos.pending;
  clearInspectionPhotos();
  inspectionPhotos.id = meta.id;
  const generation = ++inspectionPhotos.generation;
  inspectionPhotos.pending = stereoRecord(meta.id).then(record => {
    if (generation !== inspectionPhotos.generation) return [];
    if (!record || record.threadId !== meta.threadId) throw new Error("Missing capture");
    inspectionPhotos.urls = record.originals.slice(0, 2).map(blob => URL.createObjectURL(blob));
    return inspectionPhotos.urls;
  });
  return inspectionPhotos.pending;
}

function inspectionView(meta, index, selected, select, pulseAt, reach) {
  const figure = dropElement("figure", "slide-figure");
  const stage = dropElement("div", "slide-view");
  const side = sides[index];
  const caption = dropElement("figcaption", "slide-camera-name", stereoText("Camera ", "Տեսախցիկ ")+(index+1));
  figure.append(stage, caption);
  if (!meta) {
    if (live(side)) {
      const video = document.createElement("video");
      video.muted = video.autoplay = video.playsInline = true;
      video.srcObject = streams[side];
      stage.append(video);
    } else {
      stage.classList.add("is-empty");
      stage.append(dropElement("span", "slide-crosshair"));
    }
    return figure;
  }
  const [x, y, w, h] = inspectionCrop(meta.imageSize, reach ? null : meta.glassOutlines?.[index]);
  const img = dropElement("img", "slide-image");
  img.alt = stereoText("Captured slide, camera ", "Ապակու նկար, տեսախցիկ ") + (index+1);
  Object.assign(img.style, {width: (100*meta.imageSize[0]/w)+"%", height: (100*meta.imageSize[1]/h)+"%",
    left: (-100*x/w)+"%", top: (-100*y/h)+"%"});
  stage.append(img);
  loadInspectionPhotos(meta).then(urls => {
    if (stage.isConnected && urls[index]) img.src = urls[index];
  }).catch(() => {
    if (stage.isConnected) stage.replaceChildren(dropElement("span", "slide-load-error",
      stereoText("Original frame unavailable. Capture again.", "Բնօրինակը հասանելի չէ։ Կրկին նկարեք։")));
  });
  if (analysisInFlight.has(meta.id)) stage.classList.add("is-analyzing");
  if (reach?.bedPolygons) stage.append(pumpReachOverlay(meta.imageSize, reach, index));
  if (meta.glassOutlines?.[index]) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.classList.add("slide-contour"); svg.setAttribute("viewBox", [x,y,w,h].join(" "));
    svg.setAttribute("aria-hidden", "true");
    const coords = meta.glassOutlines[index].map(p => p.join(",")).join(" ");
    for (const style of ["halo", "line"]) {
      const poly = document.createElementNS(ns, "polygon");
      poly.classList.add(style);
      poly.setAttribute("points",coords);
      poly.setAttribute("vector-effect","non-scaling-stroke");
      svg.append(poly);
    }
    const elapsed = Date.now() - (meta.analysisFinishedAt || 0);
    if (elapsed < 600) {
      svg.classList.add("just-detected");
      svg.style.animationDelay = -elapsed + "ms";
    }
    stage.append(svg);
  }
  for (const drop of meta.drops || []) {
    const point = drop.pixels[index];
    if (!point) continue;
    const marker = dropElement("button", "slide-marker", String(drop.id));
    marker.type = "button";
    marker.dataset.dropId = drop.id;
    marker.dataset.status = drop.status;
    marker.setAttribute("aria-pressed", String(selected?.id === drop.id));
    marker.setAttribute("aria-label", stereoText("Select drop ", "Ընտրել կաթիլ ") + drop.id +
      stereoText(" in camera ", ", տեսախցիկ ") + (index+1));
    marker.style.left = (100*(point[0]-x)/w)+"%";
    marker.style.top = (100*(point[1]-y)/h)+"%";
    marker.onclick = () => select(drop.id);
    if (drop.id === selected?.id && Date.now()-pulseAt < 650) {
      marker.classList.add("just-selected");
      marker.style.setProperty("--pulse-delay", (pulseAt-Date.now())+"ms");
    }
    stage.append(marker);
  }
  return figure;
}

function dropResults(meta, selected, select) {
  const box = dropElement("div", "slide-results");
  const title = dropElement("div", "slide-result-title");
  title.append(dropElement("h3", "", dropResultText(meta.drops)),
    dropElement("span", "", stereoText("Focus Z unmeasured", "Ֆոկուսի Z-ը չափված չէ")));
  box.append(title);
  if (!meta.drops.length) return box;
  const table = dropElement("table", "slide-droplets");
  table.setAttribute("aria-label", stereoText("Drop measurements in millimeters", "Կաթիլների չափումները միլիմետրերով"));
  const head = table.createTHead().insertRow();
  for (const label of [stereoText("Drop", "Կաթիլ"), stereoText("Match", "Համընկնում"),
                        stereoText("Bed X / Y (mm)", "Հարթակի X / Y (մմ)"), stereoText("Raman X / Y (mm)", "Ռամանի X / Y (մմ)")]) {
    const th = stereoElement("th", label); th.scope = "col"; head.append(th);
  }
  const body = table.createTBody();
  for (const drop of meta.drops) {
    const row = body.insertRow();
    row.dataset.dropId = drop.id;
    row.classList.toggle("is-selected", drop.id === selected?.id);
    row.onclick = () => select(drop.id);
    const button = dropElement("button", "slide-drop-select");
    button.type = "button";
    button.setAttribute("aria-pressed", String(drop.id === selected?.id));
    button.setAttribute("aria-label", stereoText("Select drop ", "Ընտրել կաթիլ ") + drop.id);
    const swatch = dropElement("i", "slide-swatch");
    swatch.dataset.color = drop.color;
    button.append(swatch, "#"+drop.id+" · "+dropColorText(drop.color));
    row.insertCell().append(button);
    const status = dropElement("span", "slide-match", dropMatchLabel(drop));
    status.dataset.status = drop.status;
    row.insertCell().append(status);
    for (const pos of [drop.bed_xy_mm, drop.raman_xy_mm]) {
      const cell = row.insertCell();
      if (!pos) { cell.textContent = "—"; continue; }
      pos.forEach((value, axis) => {
        const coord = dropElement("span", "slide-axis", value.toFixed(1));
        coord.dataset.axis = axis === 0 ? "X" : "Y";
        if (axis) cell.append(dropElement("span", "slide-divider", " / "));
        cell.append(coord);
      });
    }
  }
  box.append(table);
  return box;
}

let highlightedDrop = null, highlightTime = 0;
function renderSlideWorkspace(root, thread, {select, pending = false, reach = null}) {
  const focused = root.contains(document.activeElement) ? document.activeElement.getAttribute("aria-label") : null;
  const headingSlot = root.querySelector(".slide-inspection-heading") || root;
  const bodySlot = root.querySelector(".slide-inspection-body") || root;
  root.hidden = thread.mode !== "printer";
  if (root.hidden) { clearInspectionPhotos(); headingSlot.replaceChildren(); bodySlot.replaceChildren(); return; }
  const meta = slideCapture(thread);
  if (!meta) clearInspectionPhotos();
  const selected = meta?.drops?.find(d => d.id === meta.selectedDropId);
  const token = selected ? meta.id + "/" + selected.id : null;
  if (token !== highlightedDrop) { highlightedDrop = token; highlightTime = Date.now(); }
  const isActive = meta && currentStereo(thread.id)?.id === meta.id;
  const fresh = isActive && meta.glassTargetAvailable;
  const header = dropElement("div", "slide-header");
  header.append(dropElement("h2", "", stereoText("Slide inspection", "Ապակու դիտարկում")));
  const count = sides.filter(live).length;
  const cameraStatus = dropElement("span", "slide-camera-status", count + stereoText("/2 cameras connected", "/2 տեսախցիկ միացված"));
  cameraStatus.dataset.live = String(count === 2);
  header.append(cameraStatus);
  const steps = dropElement("ol", "slide-steps");
  steps.setAttribute("aria-label", stereoText("Slide workflow", "Ապակու ուսումնասիրության քայլեր"));
  const step = !meta ? 0 : !Array.isArray(meta.drops) || !meta.drops.length ? 1 : !selected || selected.status === "review" ? 2 : 3;
  [stereoText("Capture", "Նկարել"), stereoText("Detect", "Հայտնաբերել"), stereoText("Select a drop", "Ընտրել կաթիլ"),
   stereoText("Preview movement", "Դիտել ուղին")].forEach((label, i) => {
    const li = dropElement("li", i < step ? "is-done" : "", label);
    if (i === step) li.setAttribute("aria-current", "step");
    steps.append(li);
  });
  const info = dropElement("div", "slide-subhead");
  const heading = dropElement("strong", "", stereoText("Camera views", "Տեսախցիկների պատկերներ"));
  if (meta) {
    const taken = new Date(meta.when);
    const locale = document.documentElement.lang === "hy" ? "hy-AM" : "en-GB";
    const options = {timeStyle: "medium"};
    if (taken.toDateString() !== new Date().toDateString()) options.dateStyle = "medium";
    const stamp = dropElement("time", "", taken.toLocaleString(locale, options));
    stamp.dateTime = taken.toISOString();
    stamp.title = taken.toLocaleString(locale) + " · " + meta.id;
    heading.replaceChildren(stereoText("Capture · ", "Նկար · "), stamp);
  }
  info.append(heading);
  if (meta) info.append(dropElement("small", "", isActive ? stereoText("Current pair", "Ընթացիկ զույգ") : stereoText("Saved pair", "Պահված զույգ")));
  const views = dropElement("div", "slide-view-pair");
  for (let i=0; i<2; i++) views.append(inspectionView(meta, i, selected, select, highlightTime, reach));
  const note = dropElement("p", "slide-next", pending ? stereoText("Review the pending action in the assistant.", "Դիտեք հաստատման սպասող գործողությունը օգնականում։")
                                                     : inspectionHint(meta, selected, fresh));
  note.setAttribute("role", "status");
  root.setAttribute("aria-label", stereoText("Slide inspection", "Ապակու դիտարկում"));
  bodySlot.replaceChildren();
  headingSlot.replaceChildren(header, steps, info);
  bodySlot.append(views);
  if (Array.isArray(meta?.drops)) bodySlot.append(dropResults(meta, selected, select));
  bodySlot.append(note);
  if (meta?.calibrationError) bodySlot.append(dropElement("p", "slide-next", slideErrorText(meta.calibrationError)));
  if (focused) Array.from(root.querySelectorAll("button")).find(btn => btn.getAttribute("aria-label") === focused)?.focus({preventScroll: true});
}

// Camera setup can be used while an existing chat is idle.
if (el("status")) {
  let connections = sides.map(side => Boolean(live(side))).join();
  new MutationObserver(() => {
    const latest = sides.map(side => Boolean(live(side))).join();
    if (connections !== latest) {
      connections = latest;
      window.dispatchEvent(new Event("stereo-state-change"));
    }
  }).observe(el("status"), {childList: true});
}
