// OnSite: the Camera page (Live, Listen) and the Intercom page (Talk) mounted together, plus the site monitor.
// Run: node --test apps/jbweb/tests/test_onsite_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { boot, settle, text, byText } from "./dom.mjs";

const MODS = [{ id: "camera", title: "Camera", enabled: true, status: { state: "idle" } },
  { id: "intercom", title: "Intercom", enabled: true, status: { state: "idle" } }];
const ROUTES = (o = {}) => Object.assign({
  "/api/status": { service: "up", version: "0.5.0", host: "cp0" },
  "/api/session": { csrf: "tok" },
  "/api/modules": MODS,
  "/api/m/camera/status": { state: "idle", motion: "watching", next_timelapse: "06:45" },
  "/api/m/camera/settings": { defs: {}, values: { live_timeout_min: 5, live_codec: "auto" } },
  "POST /api/m/camera/days": { days: [] },
  "/api/m/intercom/status": { state: "idle", rate: 16000 },
  "/api/m/health/status": { battery_pct: 84, tte_min: 250, temp_c: 48, mem_pct: 42 },
  "/api/m/location/status": { gpsd: "connected", fix: "3D", lat: -23.7741, lon: 132.5223 },
}, o);
const SCRIPTS = ["mod/onsite.js", "mod/camera.js", "mod/intercom.js"];

test("OnSite mounts the real Camera and Intercom pages: nothing streams and no audio until asked", async () => {
  const p = boot({ routes: ROUTES(), scripts: SCRIPTS });
  await settle();
  await p.go("#m/onsite");
  const page = p.doc.getElementById("page");
  const h1s = page.all((e) => e.tagName === "H1").map(text);
  assert.deepEqual(h1s, ["OnSite", "Camera", "Intercom"]);
  assert.match(text(page), /audio off until you turn it on/);
  assert.ok(byText(page, "button", "Live"), "the Camera page's Live");
  assert.ok(byText(page, "button", "Listen"), "the Camera page's Listen (site to phone), off");
  assert.ok(byText(page, "button", "Call site"), "the Intercom page's call (Talk), off");
  assert.ok(byText(page, "button", "Link test (60 s)"), "the link test comes with the Intercom page");
  assert.ok(!p.calls.some((c) => /^\/api\/m\/(camera\/live|intercom\/ws)/.test(c.path)), "nothing streams on open");
  const panes = page.all((e) => e.className === "pane");
  assert.equal(panes.length, 2);
  const mon = text(page.find((e) => e.tagName === "SECTION" && /Site monitor/.test(text(e))));
  assert.match(mon, /watching/);
  assert.match(mon, /next 06:45/);
  assert.match(mon, /84%/);
  assert.match(mon, /3D/);
  assert.equal(p.doc.getElementById("nav").find((e) => e.getAttribute("aria-current")).textContent, "OnSite");
});

test("deep links #m/camera and #m/intercom still open each page alone, under the OnSite tab", async () => {
  const p = boot({ routes: ROUTES(), scripts: SCRIPTS });
  await settle();
  for (const [hash, title] of [["#m/camera", "Camera"], ["#m/intercom", "Intercom"]]) {
    await p.go(hash);
    const page = p.doc.getElementById("page");
    assert.equal(text(page.find((e) => e.tagName === "H1")), title);
    assert.equal(p.doc.getElementById("nav").find((e) => e.getAttribute("aria-current")).textContent, "OnSite");
  }
});

test("a module the battery saver paused shows why and Resume anyway inside OnSite", async () => {
  const mods = [{ id: "camera", title: "Camera", enabled: false, status: { state: "paused" } }, MODS[1]];
  const p = boot({ routes: ROUTES({ "/api/modules": mods }), scripts: SCRIPTS });
  await settle();
  await p.go("#m/onsite");
  const page = p.doc.getElementById("page");
  assert.match(text(page), /Camera: Paused by the battery saver/);
  assert.ok(byText(page, "button", "Resume anyway"));
  assert.ok(byText(page, "button", "Call site"), "Talk still works");
  assert.ok(!p.calls.some((c) => c.path === "/api/m/camera/settings"), "the paused camera is not asked anything");
});

test("Audio output lists cp0's outputs and sets the default; the soundboard plays a clip and shows Line busy", async () => {
  const set = [], played = [];
  const p = boot({ routes: ROUTES({
    "POST /api/m/intercom/sinks": { default: "alsa_output.platform-sound.analog-stereo", sinks: ["alsa_output.platform-sound.analog-stereo", "bluez_output.AA_BB_CC_DD_EE_01.1"] },
    "POST /api/m/intercom/sink": (b) => { set.push(b.name); return { default: b.name }; },
    "POST /api/m/intercom/clips": { clips: [{ name: "horn.wav", size: 1000 }, { name: "ping.ogg", size: 900 }] },
    "POST /api/m/intercom/play": (b) => { played.push(b.name); return played.length > 1 ? { status: 409, body: { err: "Line busy: a call, a listen or a link test is on" } } : { played: b.name }; },
  }), scripts: SCRIPTS });
  await settle();
  await p.go("#m/onsite");
  const page = p.doc.getElementById("page");
  const out = page.find((e) => e.tagName === "SECTION" && /Audio output/.test(text(e)));
  const sel = out.find((e) => e.tagName === "SELECT");
  assert.deepEqual(sel.children.map(text), ["Speaker · alsa_output.platform-sound.analog-stereo", "Bluetooth · bluez_output.AA_BB_CC_DD_EE_01.1"]);
  assert.equal(sel.value, "alsa_output.platform-sound.analog-stereo");
  sel.value = "bluez_output.AA_BB_CC_DD_EE_01.1";
  await sel.dispatch("change");
  await settle();
  assert.deepEqual(set, ["bluez_output.AA_BB_CC_DD_EE_01.1"]);
  const board = page.find((e) => e.tagName === "DETAILS" && /Soundboard/.test(text(e)));
  assert.ok(!p.calls.some((c) => c.path === "/api/m/intercom/clips"), "clips are read only when the soundboard is opened");
  board.open = true;
  await board.dispatch("toggle");
  await settle();
  await byText(board, "button", "horn").click();
  await settle();
  assert.deepEqual(played, ["horn.wav"]);
  await byText(board, "button", "ping").click();
  await settle();
  assert.match(text(board), /Line busy/);
});
