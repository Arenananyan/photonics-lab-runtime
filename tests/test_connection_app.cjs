// In-memory MCP client and sandboxed chat host. All images and equipment are synthetic.
const {test} = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const execFile = require("node:util").promisify(require("node:child_process").execFile);
let chromium;
try { ({chromium} = require("playwright")); } catch {}

test("In-chat connections show setup and fetch the paired views only on request", {
  skip: !chromium && "Install Playwright Chromium to run the MCP App test", timeout: 45000,
}, async t => {
  const root = path.resolve(__dirname, "..");
  const python = process.env.LAB_TEST_PYTHON || path.join(root, ".venv",
    process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
  const {stdout} = await execFile(python, ["-X", "utf8", "-c", String.raw`
import asyncio,json,tempfile
from pathlib import Path
from fastmcp import Client
from lab_runtime.api import Service, experiment_server, CONNECTION_VIEW
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.runner import Runner
from lab_runtime.science import ReplayScientist

async def run():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        runner = Runner(root, "simulation", DeviceClient("simulation", root), ReplayScientist())
        try:
            async with Client(experiment_server(Service(runner, mcp_only=True))) as c:
                resource = (await c.read_resource(CONNECTION_VIEW))[0]
                status = await c.call_tool("show_lab_connections", {})
                result = await c.call_tool("capture_camera_pair", {})
                print(json.dumps(dict(html=resource.text, report=status.structured_content, capture=dict(
                    structuredContent=result.structured_content,
                    content=[block.model_dump(by_alias=True) for block in result.content]))))
        finally:
            runner.close()
asyncio.run(run())
` ], {
    cwd: root, maxBuffer: 5 * 1024 * 1024,
  });
  const {html, report, capture} = JSON.parse(stdout);
  const browser = await chromium.launch(process.env.LAB_CHROMIUM ? {executablePath: process.env.LAB_CHROMIUM} : {});
  t.after(() => browser.close());
  const page = await browser.newPage({viewport: {width: 700, height: 1000}});
  page.setDefaultTimeout(6500);
  const errors = [];
  page.on("pageerror", err => errors.push(err.message));
  await page.route("https://card.example/**", route => route.fulfill({contentType: "text/html", body: html}));
  await page.route("https://host.example/**", route => route.fulfill({contentType: "text/html",
    body: '<body style="margin:0"><iframe style="border:0;width:100%;height:100%" sandbox="allow-scripts allow-same-origin"></iframe>'}));
  await page.goto("https://host.example/");
  await page.evaluate(({report, capture}) => {
    const frame = document.querySelector("iframe");
    const reply = response => frame.contentWindow.postMessage({jsonrpc: "2.0", ...response}, "https://card.example");
    window.calls = [];
    window.addEventListener("message", ({data: m}) => {
      if (m.method === "ui/initialize") reply({id: m.id, result: {hostContext: {theme: "dark"}}});
      if (m.method === "ui/notifications/initialized") {
        reply({method: "ui/notifications/tool-result", params: {structuredContent: report}});
      }
      if (m.method === "tools/call") {
        window.calls.push(m.params.name);
        const result = m.params.name === "lab_status" ? {structuredContent: {connections: report}} : capture;
        reply({id: m.id, result});
      }
    });
    frame.src = "https://card.example/";
  }, {report, capture});
  const frame = page.frameLocator("iframe");
  const action = name => frame.locator('[data-action="' + name + '"]');
  await frame.getByText("Simulation", {exact: true}).waitFor();
  assert.equal(await frame.locator(".conn-device").count(), 4);
  await action("cameras").click();
  assert.deepEqual(await page.evaluate(() => window.calls), []);
  await action("capture").click();
  const images = frame.locator(".conn-photos img");
  await images.last().waitFor();
  assert.equal(await images.count(), 2);
  assert.ok(await images.evaluateAll(imgs => imgs.every(i => i.naturalWidth > 0)));
  await page.setViewportSize({width: 355, height: 1050});
  assert.ok(await frame.locator("body").evaluate(el => el.scrollWidth <= innerWidth));
  await action("refresh").click();
  await images.first().waitFor({state: "detached"});
  assert.deepEqual(await page.evaluate(() => window.calls), ["capture_camera_pair", "lab_status"]);
  assert.deepEqual(errors, []);
});
