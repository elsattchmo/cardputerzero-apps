// Device controls in the fake DOM (Replug is on Home now: test_home_js.mjs): the Camera page's off state and Turn on,
// the System page's power line, low-power switch and schedule, and the screen PIN (web password first, the PIN checked here, Forgot PIN asks). Run: node --test apps/jbweb/tests/test_devctl_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { boot, settle, text, byText } from "./dom.mjs";

const card = (page, title) => page.find((e) => e.tagName === "SECTION" && e.find((x) => x.tagName === "H2" && text(x) === title));
const dialog = (p) => p.doc.body.find((e) => e.tagName === "DIALOG" && e.open);
const base = (extra = {}) => Object.assign({ "/api/status": { service: "up", host: "cp0", battery: 98,
  power: { state: "full", pct: 98, sure: false, text: "Plugged in · full · 98% (probably)" } }, "/api/session": { csrf: "tok" },
  "/api/modules": [{ id: "camera", title: "Camera", enabled: true, status: { state: "idle" } }] }, extra);

test("System: power line, camera off/on, low-power switch and schedule", async () => {
  let st = { power: { state: "full", pct: 98, sure: false, text: "Plugged in · full · 98% (probably)" }, camera_off: false, lowpower: false,
    sched: { enabled: false, start: "22:00", end: "06:00" }, pin: { set: false, idle_min: 5, wait_s: 0 }, pin_err: null };
  const posts = [];
  const p = boot({ routes: base({ "/api/system": { host: "cp0", mem: {}, cpu: {}, disk: {}, apps: [] }, "/api/scripts": [], "/api/services": [],
    "/api/devctl": () => st,
    "POST /api/devctl/camera": (b) => { posts.push(["camera", b]); st = Object.assign({}, st, { camera_off: !b.on }); return { ok: true }; },
    "POST /api/devctl/lowpower": (b) => { posts.push(["lowpower", b]); if ("on" in b) st = Object.assign({}, st, { lowpower: b.on });
      if (b.sched) st = Object.assign({}, st, { sched: b.sched }); return { ok: true }; } }), scripts: ["system.js", "devctl.js"] });
  await settle();
  await p.go("#system");
  await settle();
  const page = p.doc.getElementById("page");
  assert.match(text(card(page, "Power")), /Plugged in · full · 98% \(probably\).*fuel gauge/);
  byText(card(page, "Camera"), "button", "Turn camera off").click();
  await settle();
  assert.match(text(dialog(p)), /stays off after a reboot/);
  await byText(dialog(p), "button", "Turn off").click();
  await settle();
  assert.match(text(card(page, "Camera")), /Camera: Off/);
  await byText(card(page, "Camera"), "button", "Turn camera on").click();   // on: no question
  await settle();
  assert.deepEqual(posts.slice(0, 2), [["camera", { on: false }], ["camera", { on: true }]]);
  const lp = card(page, "Low-power mode");
  assert.match(text(lp), /True sleep, wake-on-LAN and timer wake aren't possible/);
  byText(lp, "button", "Start low-power mode").click();
  await settle();
  await byText(dialog(p), "button", "Start").click();
  await settle();
  assert.match(text(lp), /Low-power mode: On/);
  await byText(lp, "button", "End low-power mode").click();
  await settle();
  const [cb] = lp.all((e) => e.tagName === "INPUT" && e.attributes.type === "checkbox");
  const times = lp.all((e) => e.tagName === "INPUT" && e.attributes.type === "time");
  cb.checked = true;
  times[0].value = "23:30";
  times[1].value = "07:15";
  await byText(lp, "button", "Save schedule").click();
  await settle();
  assert.deepEqual(posts.slice(2), [["lowpower", { on: true }], ["lowpower", { on: false }],
    ["lowpower", { sched: { enabled: true, start: "23:30", end: "07:15" } }]]);
});

test("System: screen PIN needs the web password, checks 4-8 digits, Forgot PIN asks", async () => {
  let st = { power: { state: "battery", pct: 60, sure: false, text: "On battery · 60% (probably)" }, camera_off: false, lowpower: false,
    sched: { enabled: false, start: "22:00", end: "06:00" }, pin: { set: false, idle_min: 5, wait_s: 0 }, pin_err: null };
  const posts = [];
  const p = boot({ routes: base({ "/api/system": { host: "cp0", mem: {}, cpu: {}, disk: {}, apps: [] }, "/api/scripts": [], "/api/services": [],
    "/api/devctl": () => st,
    "POST /api/reauth": (b) => { posts.push(["reauth", b]); return b.password === "right" ? { ok: true } : { status: 403, body: { err: "wrong password" } }; },
    "POST /api/devctl/pin": (b) => { posts.push(["pin", b]);
      st = Object.assign({}, st, { pin: { set: b.action === "set" ? true : b.action === "clear" ? false : st.pin.set, idle_min: b.minutes || st.pin.idle_min, wait_s: 0 } });
      return { ok: true, pin: st.pin }; } }), scripts: ["system.js", "devctl.js"] });
  await settle();
  await p.go("#system");
  await settle();
  const c = card(p.doc.getElementById("page"), "Screen PIN");
  assert.match(text(c), /Screen PIN: Off/);
  const [pin, idle, pw] = c.all((e) => e.tagName === "INPUT");
  assert.equal(byText(c, "button", "Forgot PIN: remove it").hidden, true);
  pin.value = "12a4";
  await byText(c, "button", "Set PIN").click();
  await settle();
  assert.match(text(c), /4 to 8 digits/);
  pin.value = "2468";
  await byText(c, "button", "Set PIN").click();
  await settle();
  assert.match(text(c), /Enter your web password first/);
  assert.deepEqual(posts, []);
  pw.value = "right";
  await byText(c, "button", "Set PIN").click();
  await settle();
  assert.deepEqual(posts, [["reauth", { password: "right" }], ["pin", { action: "set", pin: "2468" }]]);
  assert.equal(pw.value, "");   // never kept
  assert.equal(pin.value, "");
  assert.match(text(c), /Screen PIN: On\. The Cardputer locks after 5 min idle and at start; H \(hotspot\) always works/);
  idle.value = "10";
  pw.value = "right";
  await byText(c, "button", "Save minutes").click();
  await settle();
  assert.deepEqual(posts.at(-1), ["pin", { action: "idle", minutes: 10 }]);
  pw.value = "right";
  byText(c, "button", "Forgot PIN: remove it").click();
  await settle();
  assert.match(text(dialog(p)), /Remove the screen PIN\?/);
  await byText(dialog(p), "button", "Remove").click();
  await settle();
  assert.deepEqual(posts.at(-1), ["pin", { action: "clear" }]);
  assert.match(text(c), /Screen PIN: Off/);
});

test("Header and Home show where the power comes from", async () => {
  const p = boot({ routes: base(), scripts: [] });
  await settle();
  assert.equal(p.doc.getElementById("battery").title, "Plugged in · full · 98% (probably)");
});

test("Camera page: off says so, Live is disabled, Turn on posts and the page follows", async () => {
  let state = "off";
  const posts = [];
  const p = boot({ routes: base({ "/api/m/camera/status": () => ({ state, viewers: 0, fps: 0, kbps: 0, stalled_s: 0, err: null, motion: null }),
    "/api/m/camera/settings": { defs: {}, values: { live_timeout_min: 5, live_codec: "auto" } }, "POST /api/m/camera/days": { days: [] },
    "POST /api/devctl/camera": (b) => { posts.push(b); state = b.on ? "idle" : "off"; return { ok: true }; } }), scripts: ["mod/camera.js"] });
  await settle();
  await p.go("#m/camera");
  const page = p.doc.getElementById("page");
  assert.match(text(page), /Camera is off/);
  assert.equal(byText(page, "button", "Live").disabled, true);
  await byText(page, "button", "Turn on").click();   // no question to turn it on
  await settle();
  assert.deepEqual(posts, [{ on: true }]);
  assert.match(text(page), /Idle/);
  assert.equal(byText(page, "button", "Live").disabled, false);
  byText(page, "button", "Turn camera off").click();
  await settle();
  assert.match(text(dialog(p)), /Turn the camera off\?/);
});
