const endDesk = document.getElementById("return-runtime");
const deskRunId = location.pathname.split("/")[2];
const endedDeskKey = "photonics.endedInstrumentSession";

// Leaving the desk page also releases its two browser camera streams.
window.addEventListener("storage", event => {
  if (event.key === endedDeskKey && event.newValue === deskRunId) location.replace("/");
});
window.addEventListener("pageshow", () => {
  try {
    if (localStorage.getItem(endedDeskKey) === deskRunId) location.replace("/");
  } catch {}
});
endDesk.onclick = async () => {
  endDesk.disabled = true;
  try {
    const response = await fetch("end", {method:"POST"});
    if (!response.ok) throw new Error((await response.json()).detail);
    try { localStorage.setItem(endedDeskKey, deskRunId); } catch {}
    location.replace("/");
  } catch (error) { alert(error.message); endDesk.disabled = false; }
};
