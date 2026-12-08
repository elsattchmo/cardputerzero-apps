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
  const [pan, spp] = page.all((e) => e.tagName === "INPUT" && e.type === "checkbox");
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
