"use strict";

const glassPumpCommand = "preview pump head over glass";
const glassPumpForm = el("glass-pump-form");
const outletSelect = el("glass-pump-channel");
const outletX = el("glass-pump-shift-x"), outletY = el("glass-pump-shift-y");
const outletZ = el("glass-pump-z"), outletClearance = el("glass-pump-clearance");
const outletDrafts = new Map();
let glassPumpContext = null;

function finiteXY(value) {
  return Array.isArray(value) && value.length === 2 && value.every(Number.isFinite);
}
function sameShift(a, b) {
  return finiteXY(a) && finiteXY(b) && a.every((value, i) => value === b[i]);
}
function freshPumpGlass(thread, meta) {
  return Boolean(meta && meta === currentStereo(thread.id) && meta.pumpGlassTargetAvailable
    && Number.isInteger(meta.detectionRevision) && meta.previewExpiresAt > Date.now());
}
function staleGlassCaptureMessage(text) {
  return /^(?:This pair is no longer current\.|The printer moved since the glass capture\.|The printer is away from the registered capture position\.|Capture a fresh pair and detect the slide or drops again before previewing\.)/.test(text);
}
function invalidatePumpTarget(thread, captureId, revision, reason) {
  const meta = currentStereo(thread.id);
  if (!meta || meta.id !== captureId || meta.detectionRevision !== revision) return;
  meta.pumpGlassTargetAvailable = meta.glassTargetAvailable = false;
  meta.previewExpiresAt = null;
  meta.pumpCapturePoseError = reason;
  if (glassPumpContext?.meta === meta) outletClearance.checked = false;
}
function outletShift() {
  return [outletX.valueAsNumber, outletY.valueAsNumber];
}
function rememberOutletShift() {
  if (!glassPumpContext) return;
  const {key, measured} = glassPumpContext;
  const shift = outletShift();
  outletDrafts.set(key, [outletX.value, outletY.value]);
  if (finiteXY(shift) && !sameShift(shift, measured)) {
    glassPumpContext.saved = shift;
    try { localStorage.setItem(key, JSON.stringify(shift)); } catch {}
  }
}
function updateGlassPumpTarget() {
  if (!glassPumpContext) return;
  const {meta, thread, measured, channel} = glassPumpContext;
  const shift = outletShift();
  const z = outletZ.value === "" ? meta.pose?.[2] : outletZ.valueAsNumber;
  const xy = meta.glassBedXY;
  const valid = finiteXY(shift) && Number.isFinite(z) && !outletZ.validity.badInput;
  const fresh = freshPumpGlass(thread, meta);
  const pos = values => values.map((v,i) => ["X", "Y", "Z"][i] + " " + v.toFixed(2)).join(" · ") + stereoText(" mm", " մմ");
  const lines = [stereoText("Glass center", "Ապակու կենտրոն") + " · " + pos(xy)];
  if (valid) lines.push(stereoText("Toolhead target", "Տպիչի գլխիկի թիրախ") + " · " + pos([xy[0] - shift[0], xy[1] - shift[1], z]));
  const current = currentStereo(thread.id) === meta;
  const profileError = current && Number.isInteger(meta.detectionRevision)
    ? meta.pumpCalibrationError || meta.pumpChannelCalibrationErrors?.[channel]
    : serviceConfig?.pump_calibration_error || serviceConfig?.pump_channel_calibration_errors?.[channel];
  glassPumpContext.profileError = profileError;
  if (profileError) lines.push(profileError);
  else if (!fresh) {
    if (!current) lines.push(stereoText("This is a saved pair. A new pair is required to preview movement.",
      "Սա պահված զույգ է։ Շարժման ուղին նախադիտելու համար անհրաժեշտ է նոր զույգ։"));
    else if (meta.pumpCapturePoseError) lines.push(meta.pumpCapturePoseError);
    else if ((meta.previewExpiresAt && meta.previewExpiresAt <= Date.now()) || Date.now() - meta.when >= 120000)
      lines.push(stereoText("The two-minute movement window expired. Capture a new pair to use this target.",
        "Շարժման երկուրոպեանոց ժամկետն անցել է։ Այս թիրախն օգտագործելու համար նկարեք նոր զույգ։"));
    else lines.push(stereoText("This pair has no current pump target. Capture a new pair to verify its position.",
      "Այս զույգի համար պոմպի թիրախը հաստատված չէ։ Դիրքը ստուգելու համար նկարեք նոր զույգ։"));
  }
  el("glass-pump-target").textContent = lines.join("\n");
  el("glass-pump-reset").disabled = !measured || sameShift(shift, measured);
  const saved = glassPumpContext.saved;
  el("glass-pump-use-saved").hidden = !finiteXY(saved) || sameShift(saved, measured) || sameShift(shift, saved);
  el("glass-pump-refresh").hidden = fresh || Boolean(profileError);
  el("glass-pump-preview").disabled = !fresh || Boolean(profileError) || !valid || !outletClearance.checked;
}
function renderGlassPumpForm(thread, meta) {
  glassPumpForm.hidden = thread.mode !== "printer" || !serviceConfig?.printer_available || !finiteXY(meta?.glassBedXY);
  const launcher = el("slide-move-pump");
  launcher.hidden = glassPumpForm.hidden;
  if (glassPumpForm.hidden) { glassPumpContext = null; outletDrafts.clear(); return; }
  const channel = Number(outletSelect.value);
  const currentDetection = meta === currentStereo(thread.id) && Number.isInteger(meta.detectionRevision)
    && meta.previewExpiresAt > Date.now();
  const offsets = currentDetection ? meta.pumpHeadOffsetsXY : serviceConfig.pump_head_offsets_xy_mm;
  const offset = offsets?.[channel];
  const measured = finiteXY(offset) ? offset : null;
  const key = "ramman.glassPumpShift.v1." + channel + "." + JSON.stringify(measured);
  const newDetection = glassPumpContext?.meta !== meta || glassPumpContext.revision !== meta.detectionRevision;
  if (newDetection) outletDrafts.clear();
  if (newDetection || glassPumpContext.key !== key) {
    let saved = null;
    try { saved = JSON.parse(localStorage.getItem(key)); } catch {}
    glassPumpContext = {thread, meta, revision: meta.detectionRevision, key, measured, channel, saved};
    const initial = outletDrafts.get(key) || measured;
    outletX.value = initial?.[0] ?? "";
    outletY.value = initial?.[1] ?? "";
    outletClearance.checked = false;
    outletZ.value = "";
  }
  glassPumpForm.querySelector("fieldset").disabled = isSending(thread) || thread.phase === "awaiting";
  launcher.disabled = glassPumpForm.querySelector("fieldset").disabled;
  updateGlassPumpTarget();
}
outletSelect.addEventListener("change", () => renderSlideTools(conversation));
function refreshOutletShift() {
  updateGlassPumpTarget();
  if (el("pump-reach-toggle").checked) renderSlideTools(conversation);
}
for (const field of [outletX, outletY, outletZ]) {
  field.addEventListener("input", () => {
    outletClearance.checked = false;
    if (field !== outletZ) rememberOutletShift();
    refreshOutletShift();
  });
}
outletClearance.addEventListener("change", updateGlassPumpTarget);
el("glass-pump-reset").addEventListener("click", () => {
  if (!glassPumpContext?.measured) return;
  [outletX.value, outletY.value] = glassPumpContext.measured;
  rememberOutletShift();
  outletClearance.checked = false;
  refreshOutletShift();
});
el("glass-pump-use-saved").addEventListener("click", () => {
  if (!finiteXY(glassPumpContext?.saved)) return;
  [outletX.value, outletY.value] = glassPumpContext.saved;
  rememberOutletShift();
  outletClearance.checked = false;
  refreshOutletShift();
});
el("glass-pump-refresh").addEventListener("click", () => {
  if (!glassPumpContext || glassPumpForm.querySelector("fieldset").disabled) return;
  const {thread, meta, channel, measured} = glassPumpContext;
  if (thread !== conversation || meta !== slideCapture(thread) || freshPumpGlass(thread, meta) || el("glass-pump-refresh").hidden) return;
  const draft = {sourceId: meta.id, channel, measured, shift: outletShift(), z: outletZ.value};
  outletClearance.checked = false;
  sendExperiment("prepare capture pair", "Refresh capture and detect glass", null, {pumpRefreshDraft: draft});
});
el("slide-move-pump").addEventListener("click", () => {
  if (!glassPumpContext || glassPumpForm.hidden || glassPumpForm.querySelector("fieldset").disabled) return;
  updateGlassPumpTarget();
  const refresh = el("glass-pump-refresh"), preview = el("glass-pump-preview");
  if (!refresh.hidden) { refresh.click(); return; }
  if (!preview.disabled) { glassPumpForm.requestSubmit(preview); return; }
  const field = !glassPumpContext.profileError && [outletX, outletY, outletZ, outletClearance].find(input => !input.validity.valid);
  const target = field || el("glass-pump-target");
  target.scrollIntoView({block:"center"});
  target.focus({preventScroll:true});
});
function restoreRefreshedPumpDraft(thread, meta, draft) {
  outletSelect.value = String(draft.channel);
  renderGlassPumpForm(thread, meta);
  if (glassPumpContext?.meta !== meta) return;
  const measured = glassPumpContext.measured;
  const sameBaseline = sameShift(draft.measured, measured) || (!draft.measured && !measured);
  if (finiteXY(draft.shift) && sameBaseline) {
    [outletX.value, outletY.value] = draft.shift;
    rememberOutletShift();
  }
  outletZ.value = draft.z;
  outletClearance.checked = false;
  refreshOutletShift();
  return !sameBaseline && finiteXY(draft.shift) && !sameShift(draft.shift, draft.measured);
}
glassPumpForm.addEventListener("submit", event => {
  event.preventDefault();
  updateGlassPumpTarget();
  if (!glassPumpContext || el("glass-pump-preview").disabled || glassPumpForm.querySelector("fieldset").disabled) return;
  const {meta, measured, channel, thread} = glassPumpContext;
  if (thread !== conversation || meta !== slideCapture(thread) || !freshPumpGlass(thread, meta)) return;
  const evidence = {...stereoKeys(meta), pump_channel: channel, detection_revision: meta.detectionRevision,
    clearance_confirmed: outletClearance.checked, working_z_mm: outletZ.value === "" ? null : outletZ.valueAsNumber};
  const shift = outletShift();
  if (!sameShift(shift, measured)) evidence.pump_tip_offset_xy_mm = shift;
  outletClearance.checked = false;
  sendExperiment(glassPumpCommand, stereoText("Preview pump " + channel + " over glass", "Նախադիտել պոմպ " + channel + "-ի ուղին դեպի ապակին"), null, evidence);
});
