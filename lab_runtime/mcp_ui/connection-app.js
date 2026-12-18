// Inlined after connections.js in the MCP App resource. The iframe uses the
// host bridge for tool calls and never makes a network request to the bench.
const root = document.getElementById("connections");
const pending = new Map();
let sequence = 0;
let hostOrigin, initialized = false, received = false;

function send(message) {
  window.parent.postMessage({jsonrpc: "2.0", ...message}, hostOrigin || "*");
}

function rpc(method, params) {
  return new Promise((resolve, reject) => {
    const id = ++sequence;
    const timer = setTimeout(() => {
      pending.delete(id);
      reject(new Error("Lab host timed out"));
    }, method === "tools/call" ? 120000 : 30000);
    pending.set(id, {resolve, reject, timer});
    send({id, method, params});
  });
}

async function tool(name, args) {
  const result = await rpc("tools/call", {name, arguments: args});
  if (result?.isError || !result?.structuredContent) throw new Error("Lab check failed");
  return result.structuredContent;
}

const view = createConnectionView(root, {
  async refresh(language) {
    const status = await tool("lab_status", {language, refresh: true});
    return status.connections;
  },
  discover: language => tool("discover_lab_devices", {language}),
  signIn: () => tool("start_printer_sign_in", {}),
  async capture() {
    const result = await rpc("tools/call", {name: "capture_camera_pair", arguments: {}});
    const run = result?.structuredContent?.run;
    const photos = (result?.content || []).filter(part => part.type === "image"
      && ["image/jpeg", "image/png"].includes(part.mimeType)).map(part => "data:" + part.mimeType + ";base64," + part.data);
    const times = run?.observations?.[0]?.frame_times;
    if (result?.isError || run?.status !== "completed" || photos.length !== 2 || times?.length !== 2) {
      throw new Error("Camera pair unavailable");
    }
    return {photos, times, mode: run.mode};
  },
});

function display(result) {
  const report = result?.structuredContent;
  if (!Array.isArray(report?.devices) || result.isError) {
    view.update(null, document.documentElement.lang, true);
    return;
  }
  received = true;
  document.documentElement.lang = report.language;
  view.update(report, report.language);
}

function setTheme(context) {
  if (["dark", "light"].includes(context?.theme)) document.body.dataset.theme = context.theme;
}

window.addEventListener("message", event => {
  if (event.source !== window.parent || (hostOrigin && event.origin !== hostOrigin)) return;
  const message = event.data;
  if (message?.jsonrpc !== "2.0") return;
  const request = pending.get(message.id);
  if (request && !message.method) {
    if (!hostOrigin && event.origin !== "null") hostOrigin = event.origin;
    clearTimeout(request.timer);
    pending.delete(message.id);
    if (message.error) request.reject(new Error("Host request failed"));
    else request.resolve(message.result);
    return;
  }
  if (!initialized) return;
  if (message.method === "ui/notifications/tool-result") display(message.params);
  if (message.method === "ui/notifications/host-context-changed") setTheme(message.params);
  if (message.method === "ui/resource-teardown") send({id: message.id, result: {}});
});

view.update(null);
try {
  const host = await rpc("ui/initialize", {
    appInfo: {name: "Photonics Lab connections", version: "1.0.0"},
    appCapabilities: {},
    protocolVersion: "2026-01-26",
  });
  setTheme(host?.hostContext);
  initialized = true;
  send({method: "ui/notifications/initialized", params: {}});
  new ResizeObserver(() => {
    send({method: "ui/notifications/size-changed", params: {height: Math.ceil(root.getBoundingClientRect().height)}});
  }).observe(root);
  setTimeout(() => { if (!received) view.update(null, document.documentElement.lang, true); }, 30000);
} catch {
  view.update(null, document.documentElement.lang, true);
}
