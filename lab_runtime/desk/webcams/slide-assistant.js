"use strict";

const dropIntents = new Set(["select drop", "choose drop", "show raman coordinates", "preview approach"]);

function activeDropChoice(thread, meta) {
  const choice = thread.dropChoice;
  return meta && choice?.captureId === meta.id && choice.revision === meta.detectionRevision ? choice : null;
}

function slideAssistantContext(thread) {
  const meta = slideCapture(thread);
  return {has_capture: Boolean(meta), analyzed: Array.isArray(meta?.drops), has_glass: Boolean(meta?.glassOutlines), selected: meta?.selectedDropId || null,
    pending: activeDropChoice(thread, meta)?.action || null,
    drops: (meta?.drops || []).map(({id, color, status}) => ({id, color, status}))};
}

function resolveDropAction(thread, turn, action, selector) {
  const meta = slideCapture(thread);
  const reply = text => { turn.messages.push({role: "Lab assistant", text}); };
  const choice = activeDropChoice(thread, meta);
  if (!meta || !Array.isArray(meta.drops)) {
    turn.slideOffer = meta ? "detect drops" : "capture pair";
    reply(meta ? stereoText("Detect the drops in this pair first.", "Նախ գտեք այս զույգի կաթիլները։")
      : stereoText("Capture a pair to locate the slide and its drops.", "Նկարեք զույգ՝ ապակին և կաթիլները գտնելու համար։"));
    return;
  }
  if (action === "choose drop") action = choice?.action || "select drop";
  const restricted = choice && action === choice.action && selector;
  let matches = restricted ? meta.drops.filter(d => choice.ids.includes(d.id)) : meta.drops;
  if (selector) matches = matches.filter(d => String(d.id) === selector || d.color === selector);
  else if (meta.selectedDropId) matches = matches.filter(d => d.id === meta.selectedDropId);
  if (!matches.length) {
    reply(meta.drops.length ? stereoText("No drop matches that description in this capture. Select a numbered drop.", "Այս նկարում այդ նկարագրությամբ կաթիլ չկա։ Ընտրեք համարակալված կաթիլ։")
      : dropResultText(meta.drops));
    return;
  }
  if (matches.length > 1) {
    thread.dropChoice = {turnId: turn.id, captureId: meta.id, revision: meta.detectionRevision,
      ids: matches.map(d => d.id), action};
    reply(stereoText("Which drop?", "Ո՞ր կաթիլը։"));
    return;
  }
  const drop = matches[0];
  thread.dropChoice = null;
  meta.selectedDropId = drop.id;
  const name = "#" + drop.id + " · " + dropColorText(drop.color);
  if (action === "select drop") { reply(name); return; }
  if (drop.status !== "matched" || !drop.raman_xy_mm) {
    reply(name + ". " + (drop.status === "review" ? inspectionHint(meta, drop, false) :
      stereoText("Raman calibration is unavailable for this capture.", "Այս նկարի համար Ռամանի չափաբերումը հասանելի չէ։")));
    return;
  }
  if (action === "show raman coordinates") {
    const xy = arr => "X " + arr[0].toFixed(2) + ", Y " + arr[1].toFixed(2) + stereoText(" mm", " մմ");
    reply(name + "\n" + stereoText("Raman toolhead · ", "Ռամանի գլխիկ · ") + xy(drop.raman_xy_mm)
      + "\n" + stereoText("Bed · ", "Հարթակ · ") + xy(drop.bed_xy_mm)
      + "\n" + stereoText("Focus Z is unmeasured.", "Ֆոկուսի Z-ը չափված չէ։"));
    return;
  }
  if (thread.phase === "awaiting") throw new Error(stereoText("Review or cancel the pending action first.", "Նախ հաստատեք կամ չեղարկեք սպասող գործողությունը։"));
  if (currentStereo(thread.id)?.id !== meta.id || !meta.glassTargetAvailable)
    throw new Error(stereoText("Capture a fresh pair and detect drops to preview this approach.", "Ուղին դիտելու համար նկարեք նոր զույգ և գտեք կաթիլները։"));
  return {text: "preview raman head over glass", ...stereoKeys(meta), drop_id: drop.id, detection_revision: meta.detectionRevision};
}

function renderSlideReplyActions(response, thread, turn) {
  const meta = slideCapture(thread);
  const choice = activeDropChoice(thread, meta);
  if (turn.slideOffer && thread.turns.at(-1) === turn && !isSending(thread)) {
    const label = turn.slideOffer === "capture pair" ? "Capture pair" : "Detect drops";
    response.append(control(label, () => sendExperiment(turn.slideOffer, label)));
  }
  if (choice?.turnId !== turn.id) return;
  const buttons = node("div", "actions");
  for (const id of choice.ids) {
    const drop = meta.drops.find(d => d.id === id);
    if (!drop) continue;
    const label = "#" + id + " · " + dropColorText(drop.color);
    const button = control(label, () => sendExperiment("choose drop " + id, label));
    button.dataset.dropChoice = id;
    button.disabled = isSending(thread);
    buttons.append(button);
  }
  response.append(buttons);
}

function renderSlideTools(thread) {
  const meta = slideCapture(thread);
  const selected = meta?.drops?.find(d => d.id === meta.selectedDropId);
  const printer = thread.mode === "printer";
  el("composer-actions").hidden = false;
  el("travel-speed-setting").hidden = printer && !serviceConfig?.printer_available;
  travelSpeedField.disabled = Boolean(activeCapturePlan || thread.capturePairPreview);
  root.classList.toggle("inspecting-slide", printer);
  const suggested = !meta ? "capture pair" : !Array.isArray(meta.drops) ? "detect drops"
    : selected?.status === "matched" && meta.glassTargetAvailable ? "preview approach"
    : !meta.drops.length || !meta.glassTargetAvailable ? "capture pair" : null;
  for (const btn of el("composer-actions").querySelectorAll("[data-slide-command]")) {
    btn.classList.toggle("next-action", btn.dataset.slideCommand === suggested);
    const needsTarget = ["preview approach", "show raman coordinates"].includes(btn.dataset.slideCommand);
    btn.hidden = !printer || (needsTarget && !selected);
    btn.disabled = isSending(thread) || (isAwaiting() && btn.dataset.slideCommand !== "show raman coordinates")
      || (btn.dataset.slideCommand === "preview approach" && (selected?.status !== "matched" || !selected?.raman_xy_mm
        || !meta.glassTargetAvailable || meta.id !== currentStereo(thread.id)?.id));
  }
  el("slide-workspace").hidden = !printer;
  renderGlassPumpForm(thread, meta);
  const reach = renderPumpReachControls(thread, meta);
  renderSlideWorkspace(el("slide-inspection-results"), thread, {pending:isAwaiting(), reach, select:id => {
    if (isSending(thread) || isAwaiting() || !meta?.drops?.some(d => d.id === id)) return;
    if (activeDropChoice(thread,meta)) { sendExperiment("choose drop " + id, "#" + id); return; }
    meta.selectedDropId = id;
    saveThread(thread);
    renderWorkspace();
  }});
}
