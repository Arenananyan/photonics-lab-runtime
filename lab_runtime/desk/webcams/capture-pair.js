"use strict";

// A saved transcript can display a previous request; only its original tab and setup can approve it.
let activeCapturePlan = null;
function capturePlanIsCurrent(plan) {
  return Boolean(plan && plan === activeCapturePlan && plan.thread === conversation && !deleting.has(plan.thread.id)
    && !(plan.pumpRefreshDraft && document.hidden)
    && plan.setupId === cameraSetupId && plan.resolution === resolution.value
    && plan.order === el("stereo-order").checked
    && sides.every((side, index) => selects[side].value === plan.devices[index]
      || (plan.connecting && !plan.devices[index])));
}
function checkCapturePlan(plan) {
  if (!capturePlanIsCurrent(plan)) throw new Error(stereoText("The chat or camera setup changed. Request a new pair.",
    "Զրույցը կամ տեսախցիկների կարգավորումները փոխվել են։ Նորից նկարեք զույգը։"));
}

async function connectApprovedPair(plan) {
  checkCapturePlan(plan);
  const target = plan.useCameraSettings ? plan.resolution : "preview";
  if (target === resolution.value && sides.every(live)) return;
  if (busy) throw new Error("The cameras are busy. Request a new pair when they are ready.");
  resolution.value = target;
  // connect() replaces the setup ID synchronously, before requesting camera permission.
  const connection = connect();
  plan.setupId = cameraSetupId;
  plan.resolution = target;
  plan.order = el("stereo-order").checked;
  plan.connecting = true;
  await connection;
  checkCapturePlan(plan);
  if (!sides.every(live)) throw new Error(el("status").textContent);
  plan.devices = sides.map(side => selects[side].value);
  plan.connecting = false;
}

function finishCapturePlan(thread, runId, phase) {
  if (thread.runId !== runId) return;
  thread.phase = phase;
  thread.approvalTurnId = null;
  thread.capturePairPreview = false;
  thread.captureSpeedMmS = null;
  thread.meshClearRequired = false;
}
function cancelCaptureRequest(thread, runId) {
  return postExperiment("experiment/chat", {text:"cancel", mode:"printer", thread_id:thread.id, run_id:runId}, {keepalive:true});
}
function abandonCapturePlan(thread) {
  const plan = activeCapturePlan;
  if (!plan || plan.thread !== thread) return;
  activeCapturePlan = null;
  if (plan.runId && !plan.captureFinished) cancelCaptureRequest(thread, plan.runId).then(() => {
    finishCapturePlan(thread, plan.runId, "cancelled");
    saveThread(thread);
    if (conversation === thread) renderWorkspace();
  }).catch(() => {});
}
window.addEventListener("pagehide", () => {
  const plan = activeCapturePlan;
  if (!plan) return;
  activeCapturePlan = null;
  if (plan.runId && !plan.captureFinished) cancelCaptureRequest(plan.thread, plan.runId).catch(() => {});
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden && activeCapturePlan?.pumpRefreshDraft) abandonCapturePlan(activeCapturePlan.thread);
});

function captureApprovalCard(thread) {
  const card = node("section", "card");
  card.id = "position-check";
  const body = node("div", "card-body");
  const actions = node("div", "actions");
  const runId = thread.runId;
  const plan = activeCapturePlan;
  const current = plan?.runId === runId && capturePlanIsCurrent(plan);
  const mesh = thread.meshClearRequired;
  const command = mesh ? clearMeshCommand : "approve capture pair";
  const label = mesh ? "Clear mesh and retry preview" : "Approve and capture";
  if (validTravelSpeed(thread.captureSpeedMmS)) {
    body.append(node("p", "card-meta", stereoText("Requested travel speed", "Ընտրված արագություն")
      + " · " + thread.captureSpeedMmS + stereoText(" mm/s", " մմ/վ")));
  }
  const approve = control(label, () => {
    if (conversation === thread && thread.runId === runId && plan === activeCapturePlan && capturePlanIsCurrent(plan))
      sendExperiment(command, label);
  }, "button primary");
  approve.disabled = !current || isSending(thread);
  const cancel = control("Cancel", () => {
    if (conversation !== thread || thread.runId !== runId) return;
    if (isSending(thread)) abandonCapturePlan(thread);
    else sendExperiment("cancel", "Cancel");
  });
  body.append(node("p", "", current
    ? stereoText(mesh ? "Clear the active mesh to request a new capture preview." : "Check the path before approving the camera position and capture.",
      mesh ? "Անջատեք բարձրության շտկումը՝ նկարահանման ուղին նախադիտելու համար։" : "Հաստատելուց առաջ ստուգեք դեպի նկարահանման դիրքը տանող ուղին։")
    : stereoText("This capture preview is stale. Cancel it and request a new pair.", "Նախադիտումն այլևս արդիական չէ։ Չեղարկեք այն և նորից նկարեք զույգը։")));
  if (current && plan.pumpRefreshDraft && !mesh) body.append(node("p", "", stereoText(
    "The desk will detect the glass in the new Full HD pair. Review the pump approach separately.",
    "Նոր Full HD զույգում կգտնվի ապակին։ Պոմպի մոտեցման ուղին առանձին կհաստատեք։")));
  actions.append(approve, cancel);
  body.append(actions);
  card.append(body);
  return card;
}

async function capturePairTurn(command, thread, turn, useCameraSettings = false, pumpRefreshDraft = null) {
  if (command === "cancel") {
    const runId = thread.runId;
    if (activeCapturePlan?.thread === thread) activeCapturePlan = null;
    try {
      const result = await cancelCaptureRequest(thread, runId);
      turn.messages = result.messages || [];
    } catch (error) {
      // A pagehide cancellation may already have released the saved preview.
      if (!/^There is no matching (?:capture|move|bed mesh) (?:approval|preview)/i.test(error.message)) throw error;
      turn.messages = [{role: "Camera", text: stereoText("Capture request closed.", "Նկարահանման հայտը փակված է։")}];
    }
    finishCapturePlan(thread, runId, "cancelled");
    return;
  }
  const prepare = command === "prepare capture pair";
  if (prepare && !serviceConfig?.printer_available) throw new Error("Connect the printer before requesting a capture position.");
  if (prepare && (thread.phase === "awaiting" || activeCapturePlan))
    throw new Error("Finish or cancel the pending operation before requesting a camera pair.");
  const plan = prepare ? {thread, useCameraSettings: !pumpRefreshDraft && useCameraSettings, pumpRefreshDraft,
    speed: requestedTravelSpeed(), runId: null, setupId: cameraSetupId, resolution: resolution.value,
    order: el("stereo-order").checked, devices: sides.map(side => selects[side].value)} : activeCapturePlan;
  if (prepare) {
    activeCapturePlan = plan;
    travelSpeedField.disabled = true;
  }
  if (!plan || plan.thread !== thread || (!prepare && (plan.runId !== thread.runId || !thread.capturePairPreview)))
    throw new Error("Request a fresh capture preview in this chat.");
  try {
    checkCapturePlan(plan);
    if (plan.pumpRefreshDraft && slideCapture(thread)?.id !== plan.pumpRefreshDraft.sourceId)
      throw new Error(stereoText("The selected capture changed. Request a new refresh.", "Ընտրված նկարը փոխվել է։ Կրկին թարմացրեք զույգը։"));
    const approved = command === "approve capture pair";
    if ((!prepare && thread.meshClearRequired && approved) || (command === clearMeshCommand && !thread.meshClearRequired))
      throw new Error("Use the current capture preview to continue.");
    const request = {thread_id: thread.id, run_id: plan.runId};
    if (prepare) request.travel_speed_mm_s = plan.speed;
    const result = await stereoPost(command, request);
    turn.messages = result.messages || [];
    if (!approved) {
      if (!result.run_id || result.phase !== "awaiting" || !(result.capture_pair_pending || result.mesh_clear_required)
          || (!prepare && (result.run_id === plan.runId || !result.capture_pair_pending)))
        throw new Error(turn.messages.at(-1)?.text || "The printer did not return a capture preview.");
      plan.runId = result.run_id;
      if (result.capture_pair_pending && (result.travel_speed_mm_s ?? result.capture_speed_mm_s) !== plan.speed)
        throw new Error(stereoText("The printer did not confirm the selected travel speed. Request a new preview.",
          "Տպիչը չհաստատեց ընտրված արագությունը։ Նորից նախադիտեք ուղին։"));
      checkCapturePlan(plan);
      Object.assign(thread, {runId: result.run_id, phase: "awaiting", approvalTurnId: turn.id, capturePairPreview: true,
        captureSpeedMmS: plan.speed, meshClearRequired: result.mesh_clear_required === true, pulseChannel: null, dry: null, loopStage: null});
      turn.preview = true;
      return;
    }
    if (result.run_id !== plan.runId || result.phase !== "capture_ready" || result.capture_pair_ready !== true)
      throw new Error(turn.messages.at(-1)?.text || "The printer did not confirm the capture position.");
    checkCapturePlan(plan);
    await cameraReply("capture pair", thread, turn, plan.useCameraSettings, plan);
    plan.captureFinished = true;
    finishCapturePlan(thread, plan.runId, "completed");
    if (plan.pumpRefreshDraft) {
      const meta = turn.capture;
      const checkCurrent = result => {
        checkCapturePlan(plan);
        if (!meta?.glassCapture || meta.imageSize?.[0] !== 1920 || meta.imageSize[1] !== 1080
            || meta.id === plan.pumpRefreshDraft.sourceId || currentStereo(thread.id) !== meta
            || slideCapture(thread) !== meta || (result && result.capture_id !== meta.id))
          throw new Error(stereoText("The refreshed pair changed. Request a new refresh.", "Նոր զույգը փոխվել է։ Կրկին թարմացրեք այն։"));
      };
      const message = await analyzeGlass(meta, {checkCurrent, onChange: () => {
        saveThread(thread);
        if (conversation === thread) renderWorkspace();
      }});
      checkCurrent();
      turn.messages.push({role:"Camera", text:message});
      const shiftChanged = restoreRefreshedPumpDraft(thread, meta, plan.pumpRefreshDraft);
      if (shiftChanged) turn.messages.push({role:"Camera", text:stereoText(
        "The pump calibration changed. Check the new outlet shift before previewing the approach.",
        "Պոմպի չափաբերումը փոխվել է։ Նախքան մոտեցման ուղին դիտելը ստուգեք ելքի նոր շեղումը։")});
    }
    activeCapturePlan = null;
  } catch (error) {
    if (activeCapturePlan === plan) activeCapturePlan = null;
    if (plan.runId && !plan.captureFinished) {
      try { await cancelCaptureRequest(thread, plan.runId); } catch { /* The server may already have closed this run. */ }
      finishCapturePlan(thread, plan.runId, "failed");
    }
    throw error;
  }
}
