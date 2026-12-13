// The Set up page (the Connect wizard, module setup) in the fake DOM: every card, the iPhone path, resume from saved
// progress, the uplink order list, Bluetooth refusals in words, "uplink try" with its warning, and the summary that
// says "works" only for a test that passed in this session.
// Run: node --test apps/jbweb/tests/test_setup_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { boot, settle, byText } from "./dom.mjs";

const text = (e) => e.all((x) => x.tagName === "#TEXT").map((x) => x._text).join(" ").replace(/\s+/g, " ").trim();
const STEPS = ["link", "password", "bluetooth", "wifi", "tailscale", "order", "autofind"];
const PROG = (step, done = []) => ({ step, done: Object.fromEntries(STEPS.map((s) => [s, s === "link" || done.includes(s)])), skipped: [] });
const UPLINK = { current: "wifi", order: ["ethernet", "wifi", "phone-hotspot", "phone-bt"], in_range: ["wifi"], next: "stay", reason: "on the best in range",
  autofind: true, autofind_every: 60, autofind_preempt: false, phone_bt: null, phone_hotspot: null };
const IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)";
const ANDROID = "Mozilla/5.0 (Linux; Android 14; Pixel 8)";

async function open(prog, o = {}) {
  const posts = [], gets = [];
  const st = { uplink: Object.assign({}, UPLINK, o.uplink || {}), wifi: o.wifi || { state: "up", ssid: "Shop", nets: [{ ssid: "Shop" }], note: "-" },
    bt: o.bt || { discoverable: 0, pairing: null, pan: { on: true, clients: [] }, spp: { clients: [] } }, diag: o.diag || { last_refusals: [], paired: [] },
    ts: o.ts || { installed: true, state: "Running", login_url: null }, ping: o.ping || (() => ({ ok: true })) };
  const post = (name, f) => (b) => { posts.push([name, b]); return f ? f(b) : { ok: true }; };
  const get = (name, f) => () => { gets.push(name); return f(); };
  const routes = {
    "/api/status": { service: "up", host: "cp0" }, "/api/session": { csrf: "tok" },
    "/api/modules": [{ id: "setup", title: "Set up", enabled: true, status: {}, ui: { blurb: "x" } }],
    "/api/m/setup/progress": get("progress", () => prog),
    "POST /api/m/setup/progress": post("progress", (b) => Object.assign(prog, { step: b.step || prog.step, done: Object.assign(prog.done, b.done || {}), skipped: b.skipped || prog.skipped })),
    "POST /api/m/setup/uplink": post("uplink", () => st.uplink),
    "POST /api/m/setup/order": post("order", (b) => ({ order: [...b.order, ...UPLINK.order.filter((k) => !b.order.includes(k))] })),
    "/api/bluetooth/state": get("bt-state", () => st.bt),
    "/api/bluetooth/diag": get("bt-diag", () => st.diag),
    "POST /api/m/jumpbox/wifi-state": post("wifi-state", () => st.wifi),
    "/api/m/tailscale/state": get("ts", () => st.ts),
    "/api/ping": get("ping", () => st.ping()),
  };
  for (const n of ["password", "phone-bt", "phone-hotspot", "try", "autofind", "finish"]) routes["POST /api/m/setup/" + n] = post(n);
  for (const n of ["wifi-scan", "wifi-add"]) routes["POST /api/m/jumpbox/" + n] = post(n, () => (n === "wifi-scan" ? { nets: [{ ssid: "Shop", signal: 70, secure: true }] } : { ok: true }));
  for (const n of ["discoverable", "confirm"]) routes["POST /api/bluetooth/" + n] = post("bt-" + n);
  const p = boot({ scripts: ["mod/setup.js"], routes });
  p.sandbox.navigator.userAgent = o.ua || ANDROID;
  await settle();
  gets.length = 0;   // Home's own reads at boot
  await p.go("#m/setup");
  await settle();
  return { p, page: p.doc.getElementById("page"), posts, gets, st };
}
const card = (page) => page.find((e) => e.tagName === "SECTION" && /\bcard\b/.test(e.attributes.class || ""));
const title = (page) => text(card(page).find((e) => e.tagName === "H2"));
const fireTimers = async (p) => { for (let i = 0; i < 40; i++) { const t = p.timers.filter((x) => x.ms === 2000 && !x.done); if (!t.length) break; for (const x of t) { x.done = true; await x.f(); } await settle(); } };

test("every card renders, in order, from Next", async () => {
  const w = await open(PROG("password"));
  const seen = [title(w.page)];
  for (let i = 0; i < 6; i++) {
    await byText(w.page, "button", "Next").click();
    await settle();
    seen.push(title(w.page));
  }
  assert.deepEqual(seen, ["Set your password", "Bluetooth", "Wi-Fi", "Tailscale", "Uplink order", "Auto-find", "Summary"]);
  assert.deepEqual(w.posts.filter((x) => x[0] === "progress").map((x) => x[1].step), ["bluetooth", "wifi", "tailscale", "order", "autofind", "summary"]);
});

test("resume: the saved step opens, done steps are marked", async () => {
  const w = await open(PROG("wifi", ["password", "bluetooth"]));
  assert.equal(title(w.page), "Wi-Fi");
  assert.match(text(w.page), /Step 3 of 7/);
  assert.match(text(w.page), /Done: Signed in, Password, Bluetooth/);
});

test("password: saved through the setup action and marked done", async () => {
  const w = await open(PROG("password"));
  const [a, b] = w.page.all((e) => e.tagName === "INPUT" && e.type === "password");
  a.value = "new password 1"; b.value = "new password 2";
  await byText(w.page, "button", "Save password").click();
  await settle();
  assert.match(text(w.page), /don't match/);
  assert.equal(w.posts.filter((x) => x[0] === "password").length, 0);
  b.value = "new password 1";
  await byText(w.page, "button", "Save password").click();
  await settle();
  assert.deepEqual(w.posts.find((x) => x[0] === "password")[1], { new: "new password 1" });
  assert.equal(w.posts.find((x) => x[0] === "progress")[1].done.password, true);
});

test("iPhone: the Bluetooth card explains and skips the reach test; the summary never calls it failed", async () => {
  const w = await open(PROG("bluetooth"), { ua: IPHONE });
  assert.match(text(w.page), /An iPhone can't join the JumpBox's Bluetooth network/);
  assert.equal(byText(w.page, "button", "Make discoverable"), undefined);
  assert.equal(byText(w.page, "button", "Test"), undefined);
  assert.ok(!w.gets.includes("bt-state"), "no reach test");
  const s = await open(PROG("summary"), { ua: IPHONE });
  const t = text(s.page);
  assert.match(t, /Bluetooth: not available on iPhone/);
  assert.doesNotMatch(t, /Bluetooth: doesn't work/);
});

test("Android Bluetooth: discoverable, the code to compare, the reach test, the refusal in words", async () => {
  const now = Math.floor(Date.now() / 1000);
  const w = await open(PROG("bluetooth"), { bt: { discoverable: 120, pairing: { mac: "AA:BB:CC:DD:EE:01", name: "Pixel", code: "123456" }, pan: { on: true, clients: [] }, spp: { clients: [] } },
    diag: { last_refusals: [{ t: now, mac: "AA:BB:CC:DD:EE:01", why: "no code method" }], paired: [] } });
  await byText(w.page, "button", "Make discoverable").click();
  await settle();
  assert.ok(w.posts.some((x) => x[0] === "bt-discoverable"));
  assert.match(text(w.page), /123456/);
  await byText(w.page, "button", "Yes, they match").click();
  await settle();
  assert.deepEqual(w.posts.find((x) => x[0] === "bt-confirm")[1], { accept: true });
  assert.match(text(w.page), /your phone asked for a PIN; this JumpBox only pairs by comparing a 6-digit code/);
  await byText(w.page, "button", "Test").click();
  await settle();
  assert.match(text(w.page), /A device joined this JumpBox's Bluetooth network: doesn't work: no device is on this JumpBox's Bluetooth network yet/);
  w.st.bt = { discoverable: 0, pairing: null, pan: { on: true, clients: [{ mac: "AA:BB:CC:DD:EE:01", name: "Pixel" }] }, spp: { clients: [] } };
  await byText(w.page, "button", "Test").click();
  await settle();
  assert.match(text(w.page), /A device joined this JumpBox's Bluetooth network: works/);
  assert.doesNotMatch(text(w.page), /reached|Reach the JumpBox/);
});

test("Bluetooth tethering: offered for a phone that can share, then phone bt and uplink try with the warning", async () => {
  let pings = 0;
  const w = await open(PROG("bluetooth"), { diag: { last_refusals: [], paired: [{ mac: "AA:BB:CC:DD:EE:01", name: "Pixel", can_tether: true }] },
    ping: () => (++pings < 3 ? { status: 503, body: {} } : { ok: true }) });
  w.st.uplink = Object.assign({}, UPLINK, { current: "phone-bt", phone_bt: "aa:bb:cc:dd:ee:01" });
  const b = byText(w.page, "button", "Use my phone's Bluetooth internet");
  assert.ok(b);
  b.click();
  await settle();
  assert.match(text(w.page), /your phone will reconnect to the JumpBox hotspot in a few seconds/i);
  await fireTimers(w.p);
  assert.deepEqual(w.posts.find((x) => x[0] === "phone-bt")[1], { mac: "AA:BB:CC:DD:EE:01" });
  assert.deepEqual(w.posts.find((x) => x[0] === "try")[1], { kind: "phone-bt" });
  assert.ok(pings >= 3, "polled /api/ping until it answered");
  assert.match(text(w.page), /Phone's Bluetooth internet: works/);
});

test("Wi-Fi: scan, add, the phone's hotspot and the live test", async () => {
  const w = await open(PROG("wifi"), { uplink: { current: "phone-hotspot" } });
  await byText(w.page, "button", "Scan").click();
  await settle();
  await byText(w.page, "button", "Shop").click();
  await settle();
  const pw = w.page.all((e) => e.tagName === "INPUT" && e.type === "password");
  pw[0].value = "shoppass1";
  await byText(w.page, "button", "Add network").click();
  await settle();
  assert.deepEqual(w.posts.find((x) => x[0] === "wifi-add")[1], { ssid: "Shop", psk: "shoppass1" });
  await byText(w.page, "button", "Test Wi-Fi").click();
  await settle();
  assert.match(text(w.page), /Wi-Fi: works/);
  const name = w.page.all((e) => e.tagName === "INPUT" && e.attributes.name === "hs-ssid")[0];
  name.value = "My Phone"; pw[1].value = "phonepass";
  await byText(w.page, "button", "Save phone's hotspot").click();
  await settle();
  assert.deepEqual(w.posts.find((x) => x[0] === "phone-hotspot")[1], { ssid: "My Phone", psk: "phonepass" });
  byText(w.page, "button", "Try my phone's hotspot").click();
  await settle();
  await fireTimers(w.p);
  assert.deepEqual(w.posts.find((x) => x[0] === "try")[1], { kind: "phone-hotspot" });
  assert.match(text(w.page), /Phone's hotspot: works/);
});

test("Tailscale: the login QR on the card, and a link to the Tailscale page", async () => {
  const w = await open(PROG("tailscale"), { ts: { installed: true, state: "NeedsLogin", login_url: "https://login.tailscale.com/a/abc" } });
  await settle();
  assert.ok(w.page.find((e) => e.tagName === "A" && e.href === "#m/tailscale"));
  assert.ok(w.page.find((e) => e.tagName === "A" && e.href === "https://login.tailscale.com/a/abc"));
});

test("Tailscale: Test redraws the card, so a login link that appeared since shows", async () => {
  const w = await open(PROG("tailscale"), { ts: { installed: true, state: "NeedsLogin", login_url: null } });
  assert.equal(w.page.find((e) => e.tagName === "A" && /login\.tailscale/.test(e.href)), undefined);
  w.st.ts = { installed: true, state: "NeedsLogin", login_url: "https://login.tailscale.com/a/new" };
  await byText(w.page, "button", "Test Tailscale").click();
  await settle();
  assert.ok(w.page.find((e) => e.tagName === "A" && e.href === "https://login.tailscale.com/a/new"));
  assert.match(text(w.page), /Tailscale: doesn't work: not connected \(NeedsLogin\)/);
});

test("Power: the setup module's switch can't be turned off", async () => {
  const p = boot({ scripts: ["power.js"], routes: {
    "/api/status": { service: "up", host: "cp0" }, "/api/session": { csrf: "tok" }, "/api/modules": [],
    "/api/power": { battery: null, critical: { values: { crit_enabled: true, crit_pct: "3" }, defs: { crit_enabled: { type: "bool", label: "Shut down when the battery is critical" }, crit_pct: { type: "choice", choices: ["2", "3", "5"], label: "Shut down at, %" } } }, saver: { values: {}, active: false, defs: {} }, dials: null, dials_err: "x", dial_defs: {},
      modules: [{ id: "setup", title: "Set up", heavy: false, enabled: true, always: true }, { id: "shell", title: "Shell", heavy: false, enabled: true }] } } });
  await settle();
  await p.go("#power");
  const page = p.doc.getElementById("page");
  const box = (t) => { const l = page.find((e) => e.tagName === "LABEL" && text(e).startsWith(t)); return page.find((e) => e.tagName === "INPUT" && e.id === l.attributes.for); };
  assert.equal(box("Set up (always on)").disabled, true);
  assert.equal(box("Shell").disabled, false);
});

test("order: moves up and down, saves, shows the normalised order", async () => {
  const w = await open(PROG("order"));
  const names = () => w.page.all((e) => e.attributes.class === "t").map(text).filter((t) => /Ethernet|Wi-Fi|Phone/.test(t));
  assert.deepEqual(names(), ["Ethernet", "Wi-Fi", "Phone's hotspot", "Phone's Bluetooth internet"]);
  await w.page.find((e) => e.attributes["aria-label"] === "Move Phone's hotspot up").click();
  await w.page.find((e) => e.attributes["aria-label"] === "Move Phone's hotspot up").click();
  await w.page.find((e) => e.attributes["aria-label"] === "Move Ethernet down").click();
  assert.deepEqual(names(), ["Phone's hotspot", "Wi-Fi", "Ethernet", "Phone's Bluetooth internet"]);
  await byText(w.page, "button", "Save order").click();
  await settle();
  assert.deepEqual(w.posts.find((x) => x[0] === "order")[1], { order: ["phone-hotspot", "wifi", "ethernet", "phone-bt"] });
  assert.equal(w.posts.find((x) => x[0] === "progress").at(1).done.order, true);
});

test("auto-find: on, every, preempt saved", async () => {
  const w = await open(PROG("autofind"));
  const every = w.page.find((e) => e.tagName === "INPUT" && e.type === "number");
  assert.equal(String(every.value), "60");
  every.value = "120";
  await byText(w.page, "button", "Save auto-find").click();
  await settle();
  assert.deepEqual(w.posts.find((x) => x[0] === "autofind")[1], { on: true, every: 120, preempt: false });
});

test("summary: nothing untested says works; a failed test says why; Finish sets setup_done", async () => {
  const w = await open(PROG("summary", ["bluetooth", "wifi", "tailscale"]), { uplink: { phone_hotspot: "uuid-1", phone_bt: "aa:bb:cc:dd:ee:01" },
    wifi: { state: "failed", ssid: "-", nets: [{ ssid: "Shop" }], note: "wrong password" } });
  const t = text(w.page);
  assert.doesNotMatch(t, /works/);
  for (const l of ["Wi-Fi", "Phone's hotspot", "Phone's Bluetooth internet", "Tailscale"]) assert.match(t, new RegExp(l + ": not tested"));
  await byText(w.page.find((e) => /\bli\b/.test(e.attributes.class || "") && /^Wi-Fi/.test(text(e))), "button", "Test").click();
  await settle();
  assert.match(text(w.page), /Wi-Fi: doesn't work: wrong password/);
  await byText(w.page, "button", "Finish").click();
  await settle();
  assert.ok(w.posts.some((x) => x[0] === "finish"));
});

test("More has a Set up row", async () => {
  const w = await open(PROG("password"));
  await w.p.go("#more");
  const dev = w.page.find((e) => e.tagName === "SECTION" && e.find((x) => x.tagName === "H2" && text(x) === "Device (cp0)"));
  const a = dev.find((e) => e.tagName === "A" && e.href === "#m/setup" && /^Set up/.test(text(e)));
  assert.ok(a, "Set up row");
});
