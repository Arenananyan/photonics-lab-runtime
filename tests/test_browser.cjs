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
      ["-u", "-m", "lab_runtime", "--mode", "simulation", "--scientist", "replay", "--port", "0", "--data", data],
      { cwd: root, stdio: ["ignore", "pipe", "pipe"] },
    );
    const exited = new Promise((resolve) => child.on("exit", resolve));
    t.after(async () => {
      child.kill("SIGTERM");
      await exited;
      fs.rmSync(data, { recursive: true, force: true });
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
