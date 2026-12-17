"use strict";

const waterDropButton = el("dispense-water-drop");
const waterDropForm = el("water-drop-form");
const waterDropChannel = el("water-drop-channel");
const waterDropPower = el("water-drop-power");
const waterDropTime = el("water-drop-seconds");
const waterDropKey = "ramman.waterDrop.v1.";
let waterDropThread = null;

function showWaterDropForm(open) {
  waterDropForm.hidden = !open;
  waterDropButton.setAttribute("aria-expanded", String(open));
  waterDropThread = open ? conversation : null;
}

function renderWaterDropControls(available, busy) {
  waterDropButton.hidden = !available;
  waterDropButton.disabled = busy;
  if (!available || busy || waterDropThread !== conversation) showWaterDropForm(false);
}

function loadWaterDropSettings() {
  const channel = waterDropChannel.value;
  const fixed = channel === "3" || channel === "4";
  let settings;
  try { settings = JSON.parse(localStorage.getItem(waterDropKey + channel)); } catch {}
  waterDropPower.readOnly = fixed;
  waterDropPower.value = fixed ? "100" : settings?.power ?? "";
  waterDropTime.min = fixed ? "0.1" : "0.001";
  waterDropTime.max = fixed ? "2" : "4294967.295";
  waterDropTime.value = settings?.seconds ?? "";
  el("water-drop-fixed").hidden = !fixed;
}

waterDropChannel.addEventListener("change", loadWaterDropSettings);
waterDropButton.addEventListener("click", () => {
  if (!waterDropForm.hidden) { showWaterDropForm(false); return; }
  let channel = el("pump-channel").value;
  if (!el("glass-pump-form").hidden) channel = el("glass-pump-channel").value;
  else {
    try { channel = localStorage.getItem(waterDropKey + "lastChannel") || channel; } catch {}
  }
  waterDropChannel.value = ["1", "2", "3", "4"].includes(channel) ? channel : "1";
  loadWaterDropSettings();
  showWaterDropForm(true);
  (waterDropPower.readOnly ? waterDropTime : waterDropPower).focus();
});

waterDropForm.addEventListener("submit", async event => {
  event.preventDefault();
  if (waterDropThread !== conversation || waterDropForm.hidden || waterDropButton.disabled || !waterDropForm.reportValidity()) return;
  const thread = conversation;
  const channel = Number(waterDropChannel.value);
  const power = waterDropPower.valueAsNumber;
  const seconds = waterDropTime.valueAsNumber;
  if (!Number.isInteger(channel) || channel < 1 || channel > 4 ||
      !Number.isInteger(power) || power < 1 || power > 100 || !Number.isFinite(seconds) || seconds <= 0) return;
  // Both firmware families support short full-power pulses. Adjustable power uses the timed PWM sketch.
  const fixedPulse = power === 100 && seconds >= 0.1 && seconds <= 2;
  if (channel > 2 && !fixedPulse) return;
  const command = fixedPulse ? `pump ${channel} pulse ${seconds}` : `pump ${channel} run ${power} ${seconds}`;
  showWaterDropForm(false);
  await sendExperiment(command, translate("Dispense water drop") + " · " + pumpName(channel) + " · " + power + "% · " + seconds + " " + translate("s"));
  if (thread.phase === "awaiting" && thread.pulseChannel === channel && thread.manualPulseSeconds === seconds
      && (fixedPulse || thread.pumpPowerPercent === power)) {
    try {
      localStorage.setItem(waterDropKey + channel, JSON.stringify({power, seconds}));
      localStorage.setItem(waterDropKey + "lastChannel", String(channel));
    } catch {}
  }
});
