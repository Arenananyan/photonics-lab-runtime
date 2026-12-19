// Exercise only Chromium's fake camera inputs. No physical device access.
const {test} = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
let chromium;
try { ({chromium} = require("playwright")); } catch {}

test("Viewer script matches the local and standalone page policy",()=>{
  const html = require("node:fs").readFileSync(path.resolve(__dirname,"../lab_runtime/mcp_ui/Photonics Live.html"),"utf8");
  const script = html.replace(/\r\n/g,"\n").split("<script>")[1].split("</script>")[0];
  const hash = require("node:crypto").createHash("sha256").update(script).digest("base64");
  assert.ok(html.includes("script-src 'sha256-"+hash+"'"), "Update the viewer's script hash to "+hash);
});

async function viewer(t, fakeChooser) {
  const browser = await chromium.launch({executablePath: process.env.LAB_CHROMIUM || undefined,
    args:["--use-fake-ui-for-media-stream","--use-fake-device-for-media-stream=device-count=3"]});
  t.after(() => browser.close());
  const page = await browser.newPage();
  page.setDefaultTimeout(6000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  t.after(() => assert.deepEqual(errors, []));
  await page.addInitScript(async choice => {
    const m = navigator.mediaDevices;
    const gum = m.getUserMedia.bind(m);
    const available = m.enumerateDevices().then(list => list.filter(d=>d.kind==="videoinput").map((d,i) =>
      ({deviceId:d.deviceId, kind:d.kind, label:i ? "External USB camera" : "Integrated webcam"})));
    const tracks = window.testTracks = [];
    window.requested = [];
    let permits = 0;
    m.enumerateDevices = async () => {
      const devices = await available;
      return choice ? devices.slice(1,1+permits) : devices;
    };
    m.getUserMedia = async request => {
      if (request.audio !== false) throw new Error("Unexpected audio");
      const devices = await available;
      const id = request.video.deviceId?.exact || devices[1+permits]?.deviceId;
      const index = devices.findIndex(d=>d.deviceId===id);
      if (index < 1) throw new Error("Wrong input requested");
      window.requested.push(index);
      const stream = await gum({video:{...request.video,deviceId:{exact:id}},audio:false});
      tracks.push(...stream.getTracks());
      permits++;
      return stream;
    };
  },fakeChooser);
  await page.goto(pathToFileURL(path.resolve(__dirname,"../lab_runtime/mcp_ui/Photonics Live.html")).href);
  page.on("request", request => errors.push(request.url()));
  return page;
}
const options = {skip:!chromium && "Install Playwright to run live viewer tests", timeout:30000};

test("Matched external cameras win over laptop webcam. Both advance and stop",options,async t=>{
  const page = await viewer(t,false);
  await page.click("#startBtn");
  await page.waitForSelector("#picker");
  assert.match(await page.locator("#source1 option:checked").innerText(), /^1 .*External USB camera/);
  assert.match(await page.locator("#source2 option:checked").innerText(), /^2 .*External USB camera/);
  assert.deepEqual(await page.evaluate(()=>requested), []);
  await page.click("#connectBtn");
  await page.waitForFunction(()=>document.querySelectorAll('[data-state="live"]').length===2);
  await page.waitForFunction(()=>[...document.querySelectorAll("video")].every(v=>v.currentTime>0.25));
  assert.deepEqual(await page.evaluate(()=>requested.sort()),[1,2]);
  await page.setViewportSize({width:375,height:800});
  assert.ok(await page.evaluate(()=>document.body.scrollWidth<=innerWidth));
  await page.click("#startBtn");
  assert.ok(await page.evaluate(()=>testTracks.every(t=>t.readyState==="ended")));
});

test("One permission at a time can grant two distinct tracks and retain the first",options,async t=>{
  const page = await viewer(t,true);
  await page.click("#startBtn");
  await page.waitForSelector("#secondBtn");
  assert.equal(await page.inputValue("#source2"),"");
  await page.click("#secondBtn");
  await page.waitForFunction(()=>document.querySelector("#source2").value!=="");
  assert.notEqual(await page.inputValue("#source1"),await page.inputValue("#source2"));
  await page.click("#connectBtn");
  await page.waitForFunction(()=>document.querySelectorAll('[data-state="live"]').length===2);
  assert.deepEqual(await page.evaluate(()=>requested),[1,2]);
  await page.evaluate(()=>window.dispatchEvent(new Event("pagehide")));
  assert.ok(await page.evaluate(()=>testTracks.every(t=>t.readyState==="ended")));
});

test("Closing the setup dialog releases any temporary permission stream",options,async t=>{
  const page = await viewer(t,true);
  await page.click("#startBtn");
  await page.waitForSelector("#secondBtn");
  await page.click("#setup .close");
  assert.ok(await page.evaluate(()=>testTracks.length===1 && testTracks[0].readyState==="ended"));
});

test("View lab pair displays two distinct frames without browser camera permission",options,async t=>{
  const browser=await chromium.launch({executablePath:process.env.LAB_CHROMIUM || undefined,
    args:["--deny-permission-prompts","--use-fake-device-for-media-stream"]});
  t.after(()=>browser.close());
  const context=await browser.newContext({permissions:[]});
  const page=await context.newPage();
  page.setDefaultTimeout(6000);
  const html=require("node:fs").readFileSync(path.resolve(__dirname,"../lab_runtime/mcp_ui/Photonics Live.html"),"utf8")
    .replace("<body>",'<body data-pair="test-key">').replace("connect-src 'none'","connect-src 'self'");
  const local="http://127.0.0.1:8876/live";
  await page.route("**/*",route=>{
    if(route.request().url()===local) return route.fulfill({contentType:"text/html",body:html});
    return route.abort();
  });
  await page.addInitScript(()=>{
    window.attempts=0;
    window.stopped=false;
    navigator.mediaDevices.getUserMedia=async()=>{window.attempts++;throw new Error("No camera permission");};
    window.fetch=async(url,init)=>{
      if(url!=="/live/pair"||init.method!=="POST"||init.headers["X-Photonics-Pair"]!=="test-key")
        throw new Error("Unexpected camera request");
      const stream=new ReadableStream({
        start(controller) {
          window.emitPair = () => {
            const canvas=document.createElement("canvas");
            canvas.width=160;
            canvas.height=90;
            const c=canvas.getContext("2d");
            for(const col of ["red","blue"]){
              c.fillStyle=col;
              c.fillRect(0,0,160,90);
              const data=Uint8Array.from(atob(canvas.toDataURL("image/jpeg").split(",")[1]),s=>s.charCodeAt(0));
              const h=new Uint8Array(4);
              new DataView(h.buffer).setUint32(0,data.length,true);
              controller.enqueue(h.slice(0,1));
              controller.enqueue(h.slice(1));
              controller.enqueue(data.slice(0,80));
              controller.enqueue(data.slice(80));
            }
          };
          emitPair();
          init.signal.addEventListener("abort",()=>{window.stopped=true;controller.close();});
        }
      });
      return new Response(stream);
    };
  });
  await page.goto(local);
  await page.getByRole("button",{name:"View lab pair"}).click();
  await page.waitForFunction(()=>document.querySelectorAll('[data-state="live"]').length===2);
  const channels=await page.evaluate(()=>[...document.querySelectorAll("canvas")].map(canvas=>{
    const rgb=canvas.getContext("2d").getImageData(1,1,1,1).data;
    return rgb[0]>rgb[2]?"red":"blue";
  }));
  assert.deepEqual(channels,["red","blue"]);
  // A delayed first frame is not a rate sample. Stalled feeds must lose their Live badge.
  const stats = page.locator(".feed .readout");
  assert.ok((await stats.allTextContents()).every(s=>s.includes("160 × 90") && !s.includes("fps")));
  await page.waitForFunction(()=>document.querySelectorAll('[data-state="stalled"]').length===2);
  await page.evaluate(()=>emitPair());
  await page.waitForFunction(()=>document.querySelectorAll('[data-state="live"]').length===2);
  assert.ok((await stats.allTextContents()).every(s=>!s.includes("fps") && !s.includes("Waiting")));
  await page.getByRole("button",{name:"Stop cameras"}).click();
  assert.ok(await page.evaluate(()=>stopped && attempts===0 &&
    [...document.querySelectorAll("canvas")].every(c=>c.hidden&&c.width===0)));
});
