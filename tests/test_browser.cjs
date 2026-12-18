// Run with Playwright Chromium installed: node --test tests/test_browser.cjs
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawn, execFile } = require("node:child_process");
const runProcess = require("node:util").promisify(execFile);
const { createInterface } = require("node:readline");
let chromium;
try {
  ({ chromium } = require("playwright"));
} catch {}
const root = path.resolve(__dirname, "..");

async function fillDropSettings(page, channel, recipe) {
  const form = page.locator('#droplet-channels fieldset[data-channel="' + channel + '"]');
  for (const [field, value] of Object.entries(recipe)) {
    await form.locator('[name="' + field + '"]').fill(String(value));
  }
}

test("Custom cycle review groups travel and doses by step and approves one refreshed revision", {skip: !chromium}, async t => {
  const browser = await chromium.launch(process.env.LAB_CHROMIUM ? {executablePath: process.env.LAB_CHROMIUM} : {});
  t.after(() => browser.close());
  const page = await browser.newPage();
  const origin = "http://127.0.0.1:8481";
  const run = {id: "a".repeat(32), mode: "hardware", revision: 1, goal: "Two pumps and a photograph",
    status: "awaiting_approval", protocol: "custom_cycle"};
  const first = {channel: 1, power_pct: 50, seconds: 5};
  const recipes = {"1": {material: "Water", power_pct: 15, seconds: 0.4},
    "4": {material: "Glycerin", power_pct: 100, seconds: 10}};
  const last = {channel: 4, ...recipes["4"], requested_droplets: 1};
  run.plan = {
    purpose: "custom_cycle", blockers: ["cycleWorkingZ"], speeds: {xy_mm_s: 18, z_mm_s: 3}, droplet_settings: recipes,
    steps: [{action: "pump", target_xy: [100, 100], ...first}, {action: "capture"},
      {action: "droplet", channel: 4, target_xy: [100, 100]}, {action: "home"}],
    routes: [
      {step_index: 0, action: "pump", tool_target: [100,100,null], printer_xy: [102,96], end: null, dose_after_arrival: first},
      {step_index: 1, action: "capture", end: [100,222.94,200], capture_after_arrival: true},
      {step_index: 2, action: "lift", start: [100,222.94,200], end: [100,222.94,200], waypoints: []},
      {step_index: 2, action: "droplet", tool_target: [100,100,2], end: [57,123,2], dose_after_arrival: last},
      {step_index: 3, action: "home", start: [57,123,2], end: [100,222,200],
        waypoints: [[57,123,200],[100,222,200]], speeds_mm_s: [3,18]},
    ],
  };
  const commands = [];
  await page.route(origin + "/**", async route => {
    const pathname = new URL(route.request().url()).pathname;
    if (pathname === "/api/status") return route.fulfill({json: {mode: "hardware", printer: {connected: true}}});
    if (pathname === "/api/runs") return route.fulfill({json: {runs: [run], chat_deletion: true}});
    if (pathname === "/api/runs/" + run.id) return route.fulfill({json: run});
    if (pathname === "/api/action") {
      const cmd = route.request().postDataJSON();
      commands.push(cmd);
      if (cmd.action === "create" || cmd.action === "four_pump_cycle") {
        if (!cmd.droplet_settings) return route.fulfill({json: {
          speeds_required: !cmd.speeds, droplet_settings_required: true, channels: [1, 2, 3, 4],
        }});
        run.status = "awaiting_approval";
        run.plan = {purpose: "four_pump_cycle", speeds: cmd.speeds, droplet_settings: cmd.droplet_settings, blockers: [], routes: []};
      } else if (cmd.action === "refresh_motion") {
        run.revision++;
        run.plan.blockers = [];
        Object.assign(run.plan.routes[0], {tool_target: [100,100,2], end: [102,96,2]});
      } else if (cmd.action === "approve") {
        run.approved_revision = cmd.revision;
        run.status = "running";
      }
      return route.fulfill({json: {run}});
    }
    const file = pathname === "/" ? "index.html" : path.basename(pathname);
    const asset = path.join(root, "lab_runtime", "static", file);
    return fs.existsSync(asset) ? route.fulfill({path: asset}) : route.fulfill({status: 404});
  });
  await page.goto(origin + "/?run=" + run.id);
  const approve = page.getByRole("button", {name: "Approve the full cycle", exact: true});
  await approve.waitFor();
  assert.ok(await approve.isDisabled());
  const sections = page.locator("#plan section");
  assert.deepEqual(await sections.locator("h3").allTextContents(), ["1. Pump 1 · Timed pulse", "2. Capture registered pair", "3. Pump 4 · One drop", "4. Return home"]);
  assert.match(await page.locator("#plan").innerText(), /Water · 15% · 0.4 s/);
  assert.match(await page.locator("#plan").innerText(), /XY travel speed \(mm\/s\)\s+18/);
  assert.match(await page.locator("#plan").innerText(), /Z lift\/lower speed \(mm\/s\)\s+3/);
  assert.match(await sections.last().innerText(), /Z 200 mm · 3 mm\/s[\s\S]*X 100\s+Y 222\s+Z 200 mm · 18 mm\/s/);
  assert.match(await sections.nth(0).innerText(), /X 100\s+Y 100\s+Z Unknown/);
  assert.match(await sections.nth(0).innerText(), /X 102\s+Y 96/);
  assert.match(await sections.nth(0).innerText(), /Pump 1 · 50% · 5 s/);
  assert.match(await sections.nth(1).innerText(), /Capture a stereo pair after arrival/);
  assert.match(await sections.nth(2).innerText(), /Pump 4 · 100% · 10 s · Glycerin · One drop/);
  await page.locator("#language").click();
  assert.match(await page.locator("#plan").innerText(), /XY շարժման արագություն \(մմ\/վ\)\s+18/);
  assert.match(await sections.last().innerText(), /4\. Վերադառնալ տուն/);
  await page.locator("#language").click();
  await page.getByRole("button", {name: "Refresh motion preview"}).click();
  await page.getByText("Revision 2", {exact: true}).waitFor();
  await approve.click();
  await page.getByText("Running", {exact: true}).waitFor();
  assert.deepEqual(commands.map(c => [c.action, c.revision]), [["refresh_motion", undefined], ["approve", 2]]);
  await page.locator("#new").click();
  await page.getByRole("button", {name: "Preview four-pump cycle"}).click();
  const xySpeed = page.getByLabel("XY travel speed (mm/s)");
  const zSpeed = page.getByLabel("Z lift/lower speed (mm/s)");
  await xySpeed.fill("12");
  await page.locator("#cycle-speed-preview").click();
  assert.equal(commands.length, 2);
  assert.equal(await zSpeed.evaluate(el => el.validity.valueMissing), true);
  await page.getByRole("button", {name: "Cancel", exact: true}).click();
  await page.locator("#goal").fill("four-pump cycle");
  await page.locator("#make-plan").click();
  await xySpeed.waitFor();
  assert.equal(await xySpeed.inputValue(), "");
  await xySpeed.fill("24");
  await zSpeed.fill("4");
  await page.locator("#cycle-speed-preview").click();
  const four = {...recipes, "2": {material: "Water", power_pct: 25, seconds: 1},
    "3": {material: "Saline", power_pct: 35, seconds: 2}};
  for (const [channel, recipe] of Object.entries(four)) await fillDropSettings(page, channel, recipe);
  await page.locator("#language").click();
  await page.getByRole("group", {name: "Պոմպ 1", exact: true}).waitFor();
  await page.locator("#language").click();
  await page.locator("#droplet-preview").click();
  await approve.waitFor();
  assert.deepEqual(commands.at(-1), {action: "create", goal: "four-pump cycle", language: "en", speeds: {xy_mm_s: 24, z_mm_s: 4}, droplet_settings: four});
  assert.equal(await page.locator("#cycle-speed-prompt").isVisible(), false);
  assert.match(await page.locator("#plan").innerText(), /Z lift\/lower speed \(mm\/s\)\s+4/);
  await page.locator("#new").click();
  await page.locator("#four-pump-cycle").click();
  await xySpeed.fill("20");
  await zSpeed.fill("2");
  await page.locator("#cycle-speed-preview").click();
  await page.locator("#droplet-prompt").waitFor();
  for (const input of await page.locator("#droplet-channels input").all()) assert.equal(await input.inputValue(), "");
});

test("Windows printer sign-in uses a separate operator action", {skip: !chromium}, async (t) => {
  const browser = await chromium.launch(process.env.LAB_CHROMIUM ? {executablePath: process.env.LAB_CHROMIUM} : {});
  t.after(() => browser.close());
  const page = await browser.newPage();
  const origin = "http://127.0.0.1:8481";
  const status = {mode: "hardware", printer: {connected: false, windows_login: true,
    telemetry: {available: true, url: "http://printer.local/", pose: [12, 34, 56]}}};
  const actions = [];
  await page.route(origin + "/**", route => {
    const pathname = new URL(route.request().url()).pathname;
    if (pathname === "/api/status") return route.fulfill({json: status});
    if (pathname === "/api/runs") return route.fulfill({json: {runs: [], chat_deletion: true}});
    if (pathname.startsWith("/api/")) {
      actions.push([pathname, route.request().method(), route.request().postData()]);
      if (actions.length === 2) {
        status.printer.connected = true;
        status.printer.windows_login = false;
        return route.fulfill({json: {status: "pending"}});
      }
      return route.fulfill({json: {status: "opened"}});
    }
    const file = pathname === "/" ? "index.html" : path.basename(pathname);
    const asset = path.join(root, "lab_runtime", "static", file);
    return fs.existsSync(asset) ? route.fulfill({path: asset}) : route.fulfill({status: 404});
  });
  await page.goto(origin);
  const button = page.getByRole("button", {name: "Sign in for motion", exact: true});
  await button.waitFor();
  const printer = page.locator("#devices .device").filter({hasText: "Position connected"});
  assert.equal(await printer.getAttribute("data-ok"), "true");
  await button.click();
  await page.getByText(/If it says “Access granted\. Press Return”, press Enter/).waitFor();
  assert.deepEqual(actions, [["/api/printer/login", "POST", null]]);
  await page.locator("#language").click();
  await page.getByText(/Եթե տեսնում ես «Access granted\. Press Return», սեղմիր Enter/).waitFor();
  await page.getByRole("button", {name: "Մուտք գործել՝ տպիչը շարժելու համար"}).click();
  await page.getByText("Տպիչի մուտքն ակտիվ է։").waitFor();
  assert.equal(await page.locator("#printer-login").isVisible(), false);
  status.mode = "simulation";
  status.printer.windows_login = true;
  await page.reload();
  await page.getByText("Դիրքի տվյալները հասանելի են").waitFor();
  assert.equal(await page.locator("#printer-login").isVisible(), false);
});

test(
  "Web operator can approve a bounded simulation, inspect stereo images, reconnect and open a synthetic artifact",
  {
    skip: !chromium && "Install Playwright Chromium to run the browser test.",
    timeout: 95000,
  },
  async (t) => {
    const data = fs.mkdtempSync(path.join(os.tmpdir(), "photonics-web-"));
    const python = process.env.LAB_TEST_PYTHON || path.join(root, ".venv", "bin", "python");
    const child = spawn(
      python,
      ["-u", "-m", "lab_runtime", "--with-dashboard", "--mode", "simulation", "--scientist", "replay", "--port", "0", "--data", data],
      { cwd: root, stdio: ["ignore", "pipe", "pipe"] },
    );
    const exited = new Promise((resolve) => child.on("exit", resolve));
    t.after(async () => {
      // A Windows venv starts the interpreter as a child of its launcher.
      // Both must release SQLite before the temporary directory is removed.
      if (process.platform === "win32" && child.exitCode == null && child.pid) {
        await runProcess("taskkill.exe", ["/PID", String(child.pid), "/T", "/F"], {windowsHide:true})
          .catch(() => child.kill("SIGTERM"));
      } else {
        child.kill("SIGTERM");
      }
      await exited;
      fs.rmSync(data, { recursive: true, force: true, maxRetries: 8, retryDelay: 75 });
    });
    const url = await new Promise((resolve, reject) => {
      let logs = "";
      const watched = createInterface({ input: child.stderr });
      watched.on("line", (s) => {
        logs += s + "\n";
        const match = s.match(/http:\/\/127\.0\.0\.1:\d+/);
        if (match) resolve(match[0]);
      });
      child.on("error", reject);
      child.on("exit", (code) => reject(new Error("Process exited " + code + " " + logs)));
    });
    const browser = await chromium.launch(
      process.env.LAB_CHROMIUM ? { executablePath: process.env.LAB_CHROMIUM } : {},
    );
    t.after(() => browser.close());
    const context = await browser.newContext({ viewport: { width: 1280, height: 880 }, reducedMotion: "reduce" });
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (err) => errors.push(err.message));
    page.setDefaultTimeout(20000);
    await page.goto(url);
    await page.getByText("Simulation", { exact: true }).first().waitFor();
    await page.locator("#open-instruments").click();
    await page.waitForURL(/\/instruments\/[a-f0-9]+\//);
    const dashboard = await context.newPage();
    await dashboard.goto(url);
    const pumpRow = dashboard.locator("#devices .device").filter({hasText:"Pumps"});
    await pumpRow.getByText("Reserved by instrument controls").waitFor();
    const endSession = dashboard.getByRole("button", {name:"End instrument session", exact:true});
    await endSession.waitFor();
    await dashboard.locator("#desk-reservation").waitFor();
    const activeDeskDelete = dashboard.locator("#history").getByRole("button", {name:"Delete chat · Instrument controls", exact:true});
    await activeDeskDelete.waitFor();
    assert.equal(await activeDeskDelete.isDisabled(), true);
    assert.equal(await dashboard.locator("#pump-preview").isDisabled(), true);
    assert.equal(await dashboard.locator("#off").isEnabled(), true);
    await dashboard.locator("#language").click();
    await dashboard.getByText("Կառավարվում է սարքերի բաժնից").waitFor();
    await dashboard.locator("#language").click();
    await page.waitForFunction(() => document.getElementById("experiment-mode")?.value === "printer");
    const commandReply = text => page.waitForResponse(response =>
      response.url().endsWith("/experiment/chat") && response.request().postDataJSON().text === text);
    await page.locator('[data-slide-command="capture pair"]').click();
    const [capture] = await Promise.all([commandReply("finish capture"),
      page.locator("#position-check").getByRole("button", {name:"Approve and capture", exact:true}).click()]);
    const captured = await capture.json();
    assert.ok(!captured.pose_error, captured.pose_error);
    const [analysis] = await Promise.all([commandReply("analyze drops frames"),
      page.locator('[data-slide-command="detect drops"]').click()]);
    const drops = (await analysis.json()).drops;
    assert.deepEqual(drops.map(d => d.status), ["matched", "matched", "matched"]);
    await page.locator('#slide-workspace tr[data-drop-id="2"] button').click();
    assert.equal(await page.locator('.slide-marker[data-drop-id="2"][aria-pressed="true"]').count(), 2);

    const deskUrl = page.url();
    async function deskCommand(text, fields = {}) {
      const reply = await context.request.post(deskUrl + "experiment/chat", {
        data:{text, mode:"printer", thread_id:"session-release-test", ...fields},
      });
      assert.ok(reply.ok(), await reply.text());
      return reply.json();
    }
    const pulse = await deskCommand("pump 2 run 20 30");
    assert.equal(pulse.phase, "awaiting");
    assert.equal((await deskCommand("approve pump 2 run", {run_id:pulse.run_id})).phase, "pulsing");
    const [refusal] = await Promise.all([
      dashboard.waitForResponse(response => response.url() === deskUrl + "end"),
      endSession.click(),
    ]);
    assert.equal(refusal.status(), 409);
    await dashboard.locator("#alerts").waitFor();
    assert.ok(await dashboard.locator("#open-instruments").isEnabled());
    assert.ok(await dashboard.locator("#off").isEnabled());
    assert.equal((await (await context.request.get(url + "/api/runs")).json()).runs[0].status, "desk_open");
    await deskCommand("pump off");

    await page.locator("#chat-input").fill("գնա տուն");
    await page.locator("#chat-form").evaluate(form => form.requestSubmit());
    await page.waitForFunction(() => document.body.innerText.includes("222.000"));
    const [released] = await Promise.all([
      dashboard.waitForResponse(response => response.url() === deskUrl + "end"),
      endSession.click(),
    ]);
    assert.equal(released.status(), 200);
    await pumpRow.getByText("Simulated").waitFor();
    await endSession.waitFor({state:"hidden"});
    assert.ok(await dashboard.locator("#alerts").isHidden());
    assert.equal(await dashboard.locator("#pump-preview").isEnabled(), true);
    await dashboard.locator("#new").click();
    await dashboard.locator("#goal").waitFor();
    assert.ok(await dashboard.locator("#goal").isEnabled());
    await page.waitForURL(url + "/");
    await dashboard.close();
    await page.locator("#new").click();
    await page.locator("#goal").fill("ռամանը տար X100 Y100 Z20");
    await page.locator("#create-form button[type=submit]").click();
    await page.getByRole("button", {name:"Approve move", exact:true}).waitFor();
    await page.locator("#chat").fill("ռամանը տար X100 Y100 Z20 5 մմ/վ արագությամբ");
    await page.locator("#chat-form button").click();
    await page.getByText("Revision 2", {exact:true}).waitFor();
    assert.match(await page.locator("#plan").innerText(), /X 100\s+Y 100\s+Z 20/);
    assert.match(await page.locator("#plan .path-list li").last().innerText(), /X 51\.5\s+Y 98\s+Z 20/);
    const legs = await page.locator("#plan .path-list li").allTextContents();
    assert.ok(legs.length > 1 && legs.slice(1).every(leg => leg.endsWith(" · 5 mm/s")), legs);
    assert.ok(await page.getByRole("button", {name:"Approve move", exact:true}).isEnabled());
    await page.locator("#chat").fill("պոմպ 3-ը տար X100 Y100 Z20 5 մմ/վ արագությամբ");
    await page.locator("#chat-form button").click();
    await page.getByText("Revision 3", {exact:true}).waitFor();
    await page.locator("#plan").getByText("Pump 3 outlet target (Z is printer height)").waitFor();
    assert.match(await page.locator("#plan .path-list li").last().innerText(), /X 143\s+Y 123\s+Z 20.*5 mm\/s$/);
    assert.ok(await page.getByRole("button", {name:"Approve move", exact:true}).isEnabled());
    await page.getByRole("button", {name:"Stop run", exact:true}).click();
    await page.locator("#state-line").getByText("Stopped", {exact:true}).waitFor();
    await page.locator("#pump-channel").selectOption("3");
    await page.locator("#pump-direction").selectOption("-1");
    await page.locator("#pump-preview").click();
    await fillDropSettings(page, 3, {material: "Water", power_pct: 25, seconds: 0.5});
    await page.locator("#droplet-preview").click();
    await page.locator("#approve").waitFor();
    assert.match(await page.locator("#plan").innerText(), /Channel 3.*-50%/);
    await page.locator("#approve").click();
    await page.locator("#report-block").getByText("Timed pump run completed.").waitFor();
    await page.locator("#detect-glass").click();
    await page.locator("#report-block").getByText("Slide found in both views.").waitFor();
    const originalImage = await page.locator("#evidence img").first().getAttribute("src");
    await page.locator("#detect-drops").click();
    await page.locator("#evidence table tbody tr").first().waitFor();
    assert.equal(await page.locator("#evidence img").first().getAttribute("src"), originalImage);
    await page.locator("#evidence table button").first().click();
    assert.equal(await page.locator("#evidence circle.selected-spot").count(), 2);
    await page.locator("#new").click();
    await page.locator("#example").click();
    await page.locator("#create-form button[type=submit]").click();
    await fillDropSettings(page, 1, {material: "Water", power_pct: 25, seconds: 0.5});
    await page.locator("#droplet-preview").click();
    await page.locator("#approve").waitFor();
    assert.match(await page.locator("#plan").innerText(), /Channel 1/);
    assert.match(await page.locator("#plan").innerText(), /Approach/);
    const rid = await page.evaluate(() => localStorage.getItem("photonics.run"));
    const snapshot = async () => (await fetch(url + "/api/runs/" + rid)).json();
    assert.equal((await snapshot()).approved_revision, null);
    await page.locator("#approve").click();
    await page.close();
    const wait = (ms) => new Promise((done) => setTimeout(done, ms));
    let snap;
    for (let i = 0; i < 100; i++) {
      snap = await snapshot();
      if (snap.observations.some((o) => o.kind === "observation") || snap.status === "blocked") break;
      await wait(250);
    }
    assert.ok(
      snap.observations.some((o) => o.kind === "observation"),
      JSON.stringify([snap.status, snap.question]),
    );
    assert.equal(snap.approved_revision, snap.revision);
    const probe = [
      "import asyncio,json,sys",
      "from fastmcp import Client",
      "async def inspect():",
      "    async with Client(sys.argv[1]) as client:",
      "        reply=await client.call_tool('inspect_experiment',{'run_id':sys.argv[2]})",
      "        print(json.dumps(reply.data))",
      "asyncio.run(inspect())",
    ].join("\n");
    const { stdout } = await runProcess(python, ["-c", probe, url + "/mcp/", rid], {
      cwd: root,
      maxBuffer: 4 * 1024 * 1024,
    });
    const result = JSON.parse(stdout),
      fromMcp = result.run ?? result;
    assert.equal(fromMcp.id, rid);
    assert.ok(fromMcp.events.length >= snap.events.length);
    const images = fromMcp.observations;
    assert.ok(images.at(-1).captured_at > images[0].captured_at);
    const reopened = await context.newPage();
    reopened.on("pageerror", (err) => errors.push(err.message));
    await reopened.goto(url);
    await reopened.locator("#evidence .frame img").last().waitFor();
    assert.equal(await reopened.locator("#evidence .frame img").count(), 2);
    await reopened.waitForFunction(() =>
      [...document.querySelectorAll("#evidence img")].every((img) => img.naturalWidth > 0),
    );
    if (process.env.LAB_BROWSER_SHOTS)
      await reopened.screenshot({ path: path.join(process.env.LAB_BROWSER_SHOTS, "desktop.png") });
    await reopened.locator("#chat").fill("status");
    await reopened.locator("#chat-form button").click();
    await reopened.locator(".chat-msg").first().waitFor();
    await reopened.reload();
    await reopened.locator(".chat-msg").first().waitFor();
    assert.match(await reopened.locator("#conversation").innerText(), /status/);
    await reopened.locator("#language").click();
    assert.equal(await reopened.locator("html").getAttribute("lang"), "hy");
    await reopened.setViewportSize({ width: 390, height: 844 });
    const overflowing = await reopened.evaluate(() =>
      [...document.body.querySelectorAll("*")]
        .filter((el) => el.getBoundingClientRect().right > innerWidth + 1)
        .slice(0, 20)
        .map((el) => [el.tagName, el.id, el.className, el.getBoundingClientRect().right]),
    );
    assert.ok(
      await reopened.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      JSON.stringify(overflowing),
    );
    if (process.env.LAB_BROWSER_SHOTS)
      await reopened.screenshot({ path: path.join(process.env.LAB_BROWSER_SHOTS, "mobile.png") });
    await reopened.locator("#off").click();
    await reopened.waitForFunction(() => document.querySelector("#notice").textContent.includes("ընդունված"));
    await reopened.locator("#language").click();
    await reopened.getByRole("button", { name: "Stop run", exact: true }).click();
    const footprintLink = reopened.getByRole("link", { name: "Download footprint measurements (CSV)" });
    assert.equal(await footprintLink.getAttribute("download"), "footprint.csv");
    const footprintResponse = await fetch(url + (await footprintLink.getAttribute("href")));
    assert.equal(footprintResponse.status, 200);
    assert.match(await footprintResponse.text(), /area_mm2/);
    await reopened.locator("#new").click();
    await reopened.locator("#offline-tools summary").click();
    await reopened.locator("#fixture").click();
    await reopened.locator(".artifact-link").waitFor();
    assert.match(await reopened.locator(".artifact-link").getAttribute("href"), /synthetic-spectrum\.csv$/);

    await reopened.locator("#new").click();
    await reopened.locator("#commissioning-tools summary").click();
    await reopened.locator("#capture-pair").click();
    await reopened.locator("#report-block").waitFor();
    assert.equal(await reopened.locator("#evidence .frame img").count(), 2);
    assert.equal(await reopened.locator("#approve").isVisible(), false);

    await reopened.locator("#new").click();
    await reopened.locator("#rehearsal").click();
    await reopened.locator("#approve").waitFor();
    assert.match(await reopened.locator("#plan").innerText(), /Pumps off throughout this route/);
    const rehearsalId = await reopened.evaluate(() => localStorage.getItem("photonics.run"));
    const inspectRehearsal = async () => (await fetch(url + "/api/runs/" + rehearsalId)).json();
    const preview = await inspectRehearsal();
    assert.equal(preview.status, "awaiting_approval");
    assert.equal(preview.plan.dose, null);
    await reopened.locator("#approve").click();
    await reopened.locator("#report-block").waitFor();
    const rehearsed = await inspectRehearsal();
    assert.equal(rehearsed.status, "completed");
    assert.ok(!rehearsed.events.some((e) => e.kind === "step_requested" && e.detail.stage === "dispense"));

    await reopened.locator("#new").click();
    await reopened.locator("#language").click();
    await reopened.locator("#move-example").click();
    assert.match(await reopened.locator("#goal").inputValue(), /Գլխիկը 5 մմ բարձրացրու/);
    await reopened.locator("#create-form button[type=submit]").click();
    await reopened.locator("#approve").waitFor();
    assert.equal(await reopened.locator("#plan-heading").innerText(), "Շարժման նախադիտում");
    const moveId = await reopened.evaluate(() => localStorage.getItem("photonics.run"));
    const readMove = async () => (await fetch(url + "/api/runs/" + moveId)).json();
    const movePreview = await readMove();
    const lifted = movePreview.plan.routes[0];
    assert.equal(movePreview.approved_revision, null);
    assert.equal(movePreview.plan.purpose, "manual_move");
    assert.equal(movePreview.plan.dose, null);
    assert.deepEqual(lifted.end, [lifted.start[0], lifted.start[1], lifted.start[2] + 5]);
    assert.match(await reopened.locator("#plan .path-list").innerText(), /Սկիզբ/);
    assert.match(await reopened.locator("#plan .path-list").innerText(), /Վերջ/);
    await reopened.locator("#approve").click();
    await reopened.locator("#report-block").waitFor();
    assert.equal((await readMove()).status, "completed");
    await reopened.locator("#language").click();

    await reopened.locator("#chat").fill("Lower the head by 5 mm. Preview the path.");
    await reopened.locator("#chat-form button").click();
    await reopened.locator("#approve").waitFor();
    const chatId = await reopened.evaluate(() => localStorage.getItem("photonics.run"));
    const chatMove = await (await fetch(url + "/api/runs/" + chatId)).json();
    assert.equal(chatMove.approved_revision, null);
    assert.deepEqual(chatMove.plan.routes[0].end, lifted.start);
    assert.equal(await reopened.locator("#plan-heading").innerText(), "Movement preview");
    await reopened.locator("#refresh-motion").click();
    await reopened.getByText("Revision " + (chatMove.revision + 1), { exact: true }).waitFor();
    const refreshed = await (await fetch(url + "/api/runs/" + chatId)).json();
    assert.equal(refreshed.approved_revision, null);
    assert.deepEqual(refreshed.plan.routes[0].start, chatMove.plan.routes[0].start);

    // Hardware reports the camera inventory and the configured pair's connection separately.
    const inventory = [{ id: "left" }, { id: "right" }, { id: "builtin" }];
    let cameras;
    await reopened.route("**/api/status", (route) =>
      route.fulfill({ json: { mode: "hardware", printer: { connected: true, motion_enabled: false }, cameras } }),
    );
    await reopened.route("**/api/runs/" + chatId, (route) =>
      route.fulfill({ json: {
        ...refreshed, mode: "hardware",
        plan: { ...refreshed.plan, mode: "hardware", motion_enabled: false, preview_blocker: "bed_mesh_active" },
      } }),
    );
    const cameraRow = reopened.locator("#devices .device").filter({ hasText: "Stereo cameras" });
    for (const [payload, label] of [
      [{ connected: true, available: inventory }, "Available"],
      [{ connected: false, available: [inventory[0], inventory[2]] }, "Unavailable"],
      [{ available: inventory }, "Unknown"],
    ]) {
      cameras = payload;
      await reopened.reload();
      await reopened.locator('#mode[data-kind="hardware"]').waitFor();
      await cameraRow.getByText(label, { exact: true }).waitFor();
      assert.equal(await cameraRow.getAttribute("data-ok"), String(label === "Available"));
    }
    assert.equal(await reopened.locator("#approve").isDisabled(), true);
    assert.equal(await reopened.locator("#refresh-motion").isEnabled(), true);
    const lockMessage = await reopened.locator("#motion-state").innerText();
    assert.match(lockMessage, /Physical movement is disabled/);
    assert.match(lockMessage, /Bed compensation was active/);
    assert.equal(await reopened.locator("#plan .path-list").isVisible(), true);
    assert.equal(errors.length, 0, errors.join("\n"));

    await t.test("Delete finished chats from the sidebar across selections, reloads and clients", async () => {
      const operator = await browser.newPage();
      const history = operator.locator("#history");
      const remove = title => history.getByRole("button", {name:"Delete chat · " + title, exact:true});
      const list = async () => (await (await fetch(url + "/api/runs")).json()).runs;
      const rows = await list();
      const selectedTitle = rows.find(r => r.id === moveId).goal;
      const desk = rows.find(r => r.goal === "Instrument controls");
      await operator.goto(url + "/?run=" + moveId);
      await remove(selectedTitle).waitFor();
      async function confirmRemoval(title, accept) {
        const [message] = await Promise.all([
          operator.waitForEvent("dialog").then(async dialog => {
            const message = dialog.message();
            if (accept) await dialog.accept(); else await dialog.dismiss();
            return message;
          }),
          remove(title).click(),
        ]);
        assert.ok(message.includes(title), message);
      }
      await confirmRemoval(desk.goal, false);
      assert.ok(await remove(desk.goal).isVisible());
      assert.ok((await list()).some(r => r.id === desk.id));
      await confirmRemoval(desk.goal, true);
      await remove(desk.goal).waitFor({state:"detached"});
      assert.equal(new URL(operator.url()).searchParams.get("run"), moveId);
      assert.equal((await list()).some(r => r.id === desk.id), false);
      await confirmRemoval(selectedTitle, true);
      await operator.locator("#composer").waitFor();
      assert.equal(new URL(operator.url()).searchParams.has("run"), false);
      await operator.reload();
      const kept = rows.find(r => r.id === rehearsalId);
      await remove(kept.goal).waitFor();
      assert.equal(await remove(selectedTitle).count(), 0);
      assert.equal(await remove(desk.goal).count(), 0);
      const other = await browser.newPage();
      await other.goto(url);
      await other.locator("#history").getByRole("button", {name:kept.goal, exact:true}).waitFor();
      assert.equal(await other.locator("#history").getByRole("button", {name:selectedTitle, exact:true}).count(), 0);
      assert.equal(await other.locator("#history").getByRole("button", {name:desk.goal, exact:true}).count(), 0);
      await other.close();

      // An older service may still be running an instrument session during a UI update.
      const listUrl = url + "/api/runs";
      const deleteUrl = url + "/api/runs/" + rehearsalId + "/chat";
      await operator.route(listUrl, async route => {
        const olderRows = (await list()).map(({can_delete_chat, ...row}) => row);
        await route.fulfill({json:{runs:olderRows}});
      });
      await operator.route(deleteUrl, route => route.fulfill({status:404, json:{detail:"Not Found"}}));
      await operator.reload();
      await confirmRemoval(kept.goal, true);
      await remove(kept.goal).waitFor({state:"detached"});
      assert.ok((await list()).some(r => r.id === rehearsalId));
      await operator.reload();
      await operator.locator("#history button").first().waitFor();
      assert.equal(await remove(kept.goal).count(), 0);
      await operator.unroute(listUrl);
      await operator.unroute(deleteUrl);
      const [sync] = await Promise.all([
        operator.waitForResponse(r => r.url() === deleteUrl && r.request().method() === "DELETE"),
        operator.reload(),
      ]);
      assert.equal(sync.status(), 200);
      assert.equal((await list()).some(r => r.id === rehearsalId), false);
      await operator.close();
    });
  },
);
