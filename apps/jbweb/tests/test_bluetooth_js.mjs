// System -> Bluetooth on the kit. Run: node --test apps/jbweb/tests/test_bluetooth_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { boot, settle, text, byText } from "./dom.mjs";

const DEVS = [{ mac: "AA:BB:CC:DD:EE:01", paired: true, trusted: false, connected: true, rssi: -60, kind: "audio-card", name: "JBL Flip 5" },
  { mac: "AA:BB:CC:DD:EE:02", paired: false, trusted: false, connected: false, rssi: -71, kind: "", name: "" }];
const routes = (o) => Object.assign({ "/api/status": { service: "up", version: "0.5.0", host: "cp0" }, "/api/session": { csrf: "tok" },
  "/api/modules": [], "/api/system": {}, "/api/scripts": [], "/api/services": [] }, o);

async function openBt(o) {
  const p = boot({ routes: routes(o), scripts: ["system.js", "bluetooth.js", "power.js"] });
  await settle();
  p.jbw.want = "system:bt";
  await p.go("#system");
  return { p, page: p.doc.getElementById("page") };
}

test("Bluetooth pane lists devices with the right action each, and pair posts only the MAC", async () => {
  const posted = [];
  const { p, page } = await openBt({ "/api/bluetooth": { devices: DEVS },
    "POST /api/bluetooth/pair": (b) => { posted.push(b); return { ok: true, out: "Pairing successful" }; } });
  const t = text(page);
  assert.match(t, /JBL Flip 5.*AA:BB:CC:DD:EE:01 · speaker · -60 dBm · connected.*Disconnect.*Trust.*Remove/);
  assert.match(t, /AA:BB:CC:DD:EE:02.*not paired.*Pair/);
  const pair = page.find((e) => e.tagName === "BUTTON" && text(e) === "Pair");
  await pair.click();
  await settle();
  assert.deepEqual(posted, [{ mac: "AA:BB:CC:DD:EE:02" }]);
  assert.match(text(p.doc.getElementById("toasts")), /pair done/);
});

test("Remove asks first", async () => {
  let removed = 0;
  const { p, page } = await openBt({ "/api/bluetooth": { devices: DEVS }, "POST /api/bluetooth/remove": () => { removed++; return { ok: true }; } });
  const run = byText(page, "button", "Remove").click();
  await settle();
  const dlg = p.doc.body.find((e) => e.tagName === "DIALOG" && e.getAttribute("role") === "alertdialog");
  assert.match(text(dlg), /Remove JBL Flip 5\? cp0 forgets the pairing/);
  await byText(dlg, "button", "Cancel").click();
  await run;
  assert.equal(removed, 0);
});

test("Bluetooth off: says turn it on in Services, and Open Services shows the Services pane", async () => {
  const off = { status: 409, body: { err: "Bluetooth is off: turn it on in Services", code: "bt_off" } };
  const { page } = await openBt({ "/api/bluetooth": off });
  assert.match(text(page), /Bluetooth is off: turn it on in Services\./);
  assert.equal(byText(page, "button", "Scan (8 s)").hidden, true);
  const svcPane = page.find((e) => e.tagName === "SECTION" && /Services/.test(text(e.children[0] || { textContent: "" }))).parentNode;
  assert.equal(svcPane.hidden, true);
  await byText(page, "button", "Open Services").click();
  assert.equal(svcPane.hidden, false);
});

const ME = { ready: true, powered: true, name: "cp0", address: "D8:3A:DD:00:00:01", discoverable: 0, pairing: null,
  settings: { pan: true, spp: false }, pan: { on: true, address: "10.78.0.1", clients: [] }, spp: { on: false, clients: [] }, ble: null };
const btPage = async (o, before) => {
  const p = boot({ routes: routes(Object.assign({ "/api/bluetooth": { devices: [] }, "/api/bluetooth/state": Object.assign({ ok: true }, ME) }, o)),
    scripts: ["system.js", "bluetooth.js", "power.js"] });
  if (before) before(p);
  await settle();
  p.jbw.want = "system:bt";
  await p.go("#system");
  return { p, page: p.doc.getElementById("page") };
};

test("This cp0: Make discoverable counts down 120 s, a pairing shows its code to accept, clients are listed", async () => {
  const posted = [], ticks = [];
  let now = 1000000;
  const { p, page } = await btPage({
    "POST /api/bluetooth/discoverable": (b) => { posted.push(["disc", b]); return { ok: true, left: 120 }; },
    "POST /api/bluetooth/confirm": (b) => { posted.push(["confirm", b]); return { ok: true }; } }, (p) => {
    p.sandbox.setInterval = (f) => { ticks.push(f); return 1; };
    p.sandbox.Date = class extends Date { static now() { return now; } };
  });
  assert.match(text(page), /This cp0\s*On/);
  assert.match(text(page), /cp0 · D8:3A:DD:00:00:01 · network at 10\.78\.0\.1/);
  assert.match(text(page), /Connected to cp0\s*Nobody right now\./);
  const disc = byText(page, "button", "Make discoverable");
  await disc.click();
  await settle();
  assert.deepEqual(posted, [["disc", {}]]);
  ticks.forEach((f) => f());
  assert.match(text(page), /Discoverable: 120 s/);
  assert.equal(disc.disabled, true);
  now += 45000;
  ticks.forEach((f) => f());
  assert.match(text(page), /Discoverable: 75 s/);
  now += 75000;
  ticks.forEach((f) => f());
  assert.doesNotMatch(text(page), /Discoverable: /);
  assert.equal(disc.disabled, false);
  // a phone asks to pair (the SSE "bt" event): its code; the accept button posts accept: true
  p.sandbox.sse.emit("bt", Object.assign({}, ME, { discoverable: 100, pairing: { mac: "AA:BB:CC:DD:EE:01", name: "Pixel 7", code: "042042" } }));
  assert.match(text(page), /Pixel 7 wants to pair\. Code:\s*042 042/);
  assert.match(text(page), /Discoverable: 100 s/);
  await byText(page, "button", "Codes match: pair").click();
  await settle();
  assert.deepEqual(posted.at(-1), ["confirm", { accept: true }]);
  p.sandbox.sse.emit("bt", Object.assign({}, ME, { pan: { on: true, address: "10.78.0.1", clients: [{ mac: "AA:BB:CC:DD:EE:01", name: "Pixel 7" }] } }));
  assert.equal(page.find((e) => e.getAttribute("class") === "warn" && /wants to pair/.test(text(e))).hidden, true);
  assert.match(text(page), /This cp0\s*Connected/);
  assert.match(text(page), /Pixel 7\s*AA:BB:CC:DD:EE:01 · network/);
  p.sandbox.sse.emit("bt", { down: true });
  assert.match(text(page), /Bluetooth is off \(or its helper is not running\)/);
});

test("This cp0: the network and console switches post one setting each; a refusal puts the switch back", async () => {
  const posted = [];
  const { page } = await btPage({ "POST /api/bluetooth/settings": (b) => { posted.push(b);
    return b.pan === false ? { status: 409, body: { err: "Bluetooth is not ready" } } : { ok: true, settings: { pan: true, spp: true } }; } });
  const [pan, spp] = page.all((e) => e.tagName === "INPUT" && e.type === "checkbox" && !e.attributes.role);
  assert.equal(pan.checked, true);
  assert.equal(spp.checked, false);
  spp.checked = true;
  await spp.dispatch("change");
  await settle();
  pan.checked = false;
  await pan.dispatch("change");
  await settle();
  assert.deepEqual(posted, [{ spp: true }, { pan: false }]);
  assert.equal(pan.checked, true);
  assert.match(text(page), /Bluetooth is not ready/);
});

test("Devices: a serial device gets Serial port (then Release), an input device says it stays on the Cardputer", async () => {
  const posted = [];
  const devs = [{ mac: "AA:BB:CC:DD:EE:04", paired: true, trusted: true, connected: false, rssi: -55, kind: "", serial: true, name: "HC-05", port: null },
    { mac: "AA:BB:CC:DD:EE:05", paired: true, trusted: true, connected: true, rssi: null, kind: "input-keyboard", serial: false, name: "Keys", port: null }];
  const { p, page } = await openBt({ "/api/bluetooth": () => ({ devices: devs.map((x) => Object.assign({}, x)) }),   // as JSON would
    "POST /api/bluetooth/serial": (b) => { posted.push(b); devs[0].port = b.on ? "rfcomm0" : null; return { ok: true, port: b.on ? "rfcomm0" : null }; } });
  assert.match(text(page), /Keys.*keyboard.*works on the Cardputer, can't be passed to your phone/);
  await byText(page, "button", "Serial port").click();
  await settle();
  assert.deepEqual(posted, [{ mac: "AA:BB:CC:DD:EE:04", on: true, name: "HC-05" }]);
  assert.match(text(p.doc.getElementById("toasts")), /HC-05 is rfcomm0: open it under Serial/);
  assert.match(text(page), /HC-05.*serial port rfcomm0/);
  await byText(page, "button", "Release rfcomm0").click();
  await settle();
  assert.deepEqual(posted[1], { mac: "AA:BB:CC:DD:EE:04", on: false, name: "HC-05" });
});

// ---- radio switch and Preferred phones ----
const PHONES = [{ mac: "AA:BB:CC:DD:EE:0A", paired: true, trusted: true, connected: false, kind: "phone", name: "Phone A", can_tether: true },
  { mac: "AA:BB:CC:DD:EE:0B", paired: true, trusted: true, connected: false, kind: "phone", name: "Phone B", can_tether: true },
  { mac: "AA:BB:CC:DD:EE:0C", paired: true, trusted: true, connected: false, kind: "phone", name: "Phone C", can_tether: true },
  { mac: "AA:BB:CC:DD:EE:0D", paired: true, trusted: true, connected: false, kind: "audio-card", name: "Speaker D", can_tether: false }];
const dlg = (p) => p.doc.body.find((e) => e.tagName === "DIALOG" && e.open);
const swOf = (page, label) => page.find((e) => e.tagName === "INPUT" && e.attributes.role === "switch" && e.getAttribute("aria-label") === label);
const prefPage = async (o = {}) => {
  const posts = [], ans = {};
  let list = o.pref || [{ mac: PHONES[0].mac, auto: true }, { mac: PHONES[1].mac, auto: true }], aj = { wifi: { state: "idle", name: "", on: true, order_set: true, hotspot: "" }, bt: o.aj || { state: "idle", name: "", on: true } };
  const r = await btPage(Object.assign({ "/api/bluetooth": { devices: PHONES },
    "POST /api/m/jumpbox/radio": (b) => { posts.push(["radio", b]); return ans.radio ? ans.radio(b) : { ok: true, note: "" }; },
    "POST /api/m/jumpbox/autojoin": (b) => { if (b && "bt" in b) { posts.push(["autojoin", b]); aj.bt.on = b.bt; } return aj; },
    "POST /api/m/jumpbox/bt-pref": (b) => { if (b && b.list) { posts.push(["bt-pref", b]); if (ans.pref) return ans.pref(b); list = b.list; } return { list }; } }, o));
  return Object.assign(r, { posts, ans, aj });
};

test("Radio switch: off over Bluetooth alone asks first (strong), Cancel posts nothing, OK posts radio off", async () => {
  const { p, page, posts } = await prefPage({ "/api/status": { service: "up", host: "cp0", bt_radio: 1, you: { zone: "bluetooth", name: "Bluetooth" }, eth: { up: false } } });
  const sw = swOf(page, "Bluetooth");
  assert.equal(sw.checked, true);
  sw.checked = false;
  sw.dispatch("change");
  await settle();
  assert.match(text(dlg(p)), /You're connected over Bluetooth: this page will stop working\. No other way in is up/);
  await byText(dlg(p), "button", "Cancel").click();
  await settle();
  assert.equal(posts.filter((x) => x[0] === "radio").length, 0);
  assert.equal(sw.checked, true);
  sw.checked = false;
  sw.dispatch("change");
  await settle();
  const ok = byText(dlg(p), "button", "Turn Bluetooth off");
  assert.match(ok.className, /danger/);
  await ok.click();
  await settle();
  assert.deepEqual(posts.filter((x) => x[0] === "radio"), [["radio", { radio: "bt", on: false }]]);
});

test("Radio off (btd blocked): Turn on replaces Make discoverable, Scan and Connect; Turn on posts radio on; an action answering Bluetooth is off shows the same", async () => {
  const { page, posts } = await prefPage({ "/api/bluetooth/state": Object.assign({ ok: true }, ME, { blocked: true }) });
  assert.match(text(page), /Bluetooth is off/);
  assert.equal(byText(page, "button", "Make discoverable").hidden, true);
  assert.equal(byText(page, "button", "Scan (8 s)").hidden, true);
  assert.equal(page.all((e) => e.tagName === "BUTTON" && text(e) === "Connect").length, 0);
  assert.equal(swOf(page, "Bluetooth").checked, false);
  await byText(page, "button", "Turn on").click();
  await settle();
  assert.deepEqual(posts.filter((x) => x[0] === "radio"), [["radio", { radio: "bt", on: true }]]);
  const b = await prefPage({ "POST /api/bluetooth/discoverable": { status: 409, body: { err: "Bluetooth is off" } } });
  assert.equal(byText(b.page, "button", "Make discoverable").hidden, false);
  await byText(b.page, "button", "Make discoverable").click();
  await settle();
  assert.equal(byText(b.page, "button", "Make discoverable").hidden, true);
  assert.ok(byText(b.page, "button", "Turn on"));
});

test("Preferred phones: bt_pref order first, then the other tether-capable paired phone; a non-tether device is not listed; Move up saves the whole list", async () => {
  const { page, posts } = await prefPage();
  assert.match(text(page), /Preferred phones/);
  const card = page.find((e) => e.tagName === "SECTION" && e.find((x) => x.tagName === "H2" && text(x) === "Preferred phones"));
  const rows = card.all((e) => /\bli\b/.test(e.attributes.class || "") && e.find((x) => x.tagName === "SPAN" && x.attributes.class === "t" && /^Phone [ABC]$/.test(text(x))));
  assert.deepEqual(rows.map((r) => text(r.find((x) => x.attributes.class === "t"))), ["Phone A", "Phone B", "Phone C"]);
  assert.doesNotMatch(text(card), /Speaker D/);
  assert.equal(swOf(page, "Auto-join Phone C").checked, false);
  await rows[1].find((e) => e.getAttribute("aria-label") === "Move Phone B up").click();
  await settle();
  assert.deepEqual(posts.filter((x) => x[0] === "bt-pref"), [["bt-pref", { list: [{ mac: PHONES[1].mac, auto: true }, { mac: PHONES[0].mac, auto: true }, { mac: PHONES[2].mac, auto: false }] }]]);
});

test("Preferred phones: Auto-join and the master switch post; the state line uses the phone's name; an unpaired entry says not paired with Remove; a refusal comes back", async () => {
  const { p, page, posts, ans } = await prefPage();
  const c = swOf(page, "Auto-join Phone C");
  c.checked = true;
  await c.dispatch("change");
  await settle();
  assert.deepEqual(posts.at(-1), ["bt-pref", { list: [{ mac: PHONES[0].mac, auto: true }, { mac: PHONES[1].mac, auto: true }, { mac: PHONES[2].mac, auto: true }] }]);
  const m = swOf(page, "Auto-join preferred phones");
  m.checked = false;
  await m.dispatch("change");
  await settle();
  assert.deepEqual(posts.at(-1), ["autojoin", { bt: false }]);
  ans.pref = () => ({ status: 409, body: { err: "busy: try again" } });
  const a = swOf(page, "Auto-join Phone A");
  a.checked = false;
  await a.dispatch("change");
  await settle();
  assert.match(text(p.doc.body), /busy: try again/);
  const a2 = swOf(page, "Auto-join Phone A");
  assert.deepEqual([a2.checked, a2.disabled], [true, false]);
});

test("Preferred phones: a listed MAC that is no longer paired says so and can be removed", async () => {
  const { page, posts } = await prefPage({ pref: [{ mac: PHONES[1].mac, auto: true }, { mac: "AA:BB:CC:DD:EE:99", auto: true }] });
  assert.match(text(page), /AA:BB:CC:DD:EE:99.*not paired/);
  await page.find((e) => e.tagName === "BUTTON" && e.getAttribute("aria-label") === "Remove AA:BB:CC:DD:EE:99 from Preferred phones").click();
  await settle();
  assert.deepEqual(posts.at(-1)[1].list.map((x) => x.mac), [PHONES[1].mac, PHONES[0].mac, PHONES[2].mac]);
});

test("Preferred phones: the state line says Joining <the phone's name>, Waiting, Off, Idle and Bluetooth is off", async () => {
  for (const [s, t] of [[{ state: "joining", name: PHONES[1].mac }, "Joining Phone B…"], [{ state: "waiting" }, "No preferred phone found: trying again soon"], [{ state: "off" }, "Off"],
    [{ state: "idle" }, "Idle"], [{ state: "radio-off" }, "Bluetooth is off"]]) {
    const { page } = await prefPage({ aj: Object.assign({ name: "", on: true }, s) });
    assert.ok(text(page.find((e) => e.getAttribute("role") === "status" && e.attributes.class === "s muted")).includes(t), t);
  }
});

test("a bt event during a Pair keeps the device rows: the Pair failure shows on the page", async () => {
  let fail;
  const { p, page } = await btPage({ "/api/bluetooth": { devices: DEVS },
    "POST /api/bluetooth/pair": () => new Promise((res) => { fail = () => res({ status: 500, body: { err: "Failed to pair: no answer" } }); }) });
  const run = byText(page, "button", "Pair").click();
  await settle();
  p.sandbox.sse.emit("bt", Object.assign({}, ME, { discoverable: 50 }));
  await settle();
  fail();
  await run;
  await settle();
  assert.match(text(page), /Failed to pair: no answer/);
});

test("Preferred phones: 8 at most (jumpboxd's cap); unlisted phones fill up to 8 and the save sends 8", async () => {
  const many = Array.from({ length: 10 }, (_, i) => ({ mac: "AA:BB:CC:DD:EE:" + (16 + i).toString(16).toUpperCase(), paired: true, trusted: true, connected: false,
    kind: "phone", name: "Phone " + i, can_tether: true }));
  const { page, posts } = await prefPage({ "/api/bluetooth": { devices: many }, pref: [{ mac: many[9].mac, auto: true }] });
  const card = page.find((e) => e.tagName === "SECTION" && e.find((x) => x.tagName === "H2" && text(x) === "Preferred phones"));
  assert.doesNotMatch(text(card), /Phone 7/);
  assert.match(text(card), /Phone 9.*Phone 0.*Phone 6/);
  const a = swOf(page, "Auto-join Phone 0");
  a.checked = true;
  await a.dispatch("change");
  await settle();
  assert.equal(posts.at(-1)[1].list.length, 8);
  assert.equal(posts.at(-1)[1].list[0].mac, many[9].mac);
});
