// The BLE explorer page (#ble) on the kit. Run: node --test apps/jbweb/tests/test_ble_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { boot, settle, text, byText } from "./dom.mjs";

const DEVS = [{ mac: "C0:FF:EE:00:00:01", name: "Thermo", rssi: -48, uuids: ["0000181a-0000-1000-8000-00805f9b34fb"], connected: false,
  paired: false, type: "random", mfr: { "0059": "0102" } },
{ mac: "AA:BB:CC:DD:EE:02", name: "", rssi: -90, uuids: [], connected: false, paired: false, type: "public", mfr: {} }];
const TREE = [{ id: "service000a", uuid: "0000181a-0000-1000-8000-00805f9b34fb", primary: true, chars: [
  { id: "service000a/char000b", uuid: "00002a6e-0000-1000-8000-00805f9b34fb", flags: ["read", "notify"],
    descs: [{ id: "service000a/char000b/desc000d", uuid: "00002902-0000-1000-8000-00805f9b34fb" }] },
  { id: "service000a/char000e", uuid: "6e400002-b5a3-f393-e0a9-e50e24dcca9e", flags: ["write", "write-without-response"], descs: [] }] }];

async function openBle(extra = {}) {
  const posted = [];
  const rec = (op, reply) => (b) => { posted.push([op, b]); return reply; };
  const routes = Object.assign({ "/api/status": { service: "up", version: "0.5.1", host: "cp0" }, "/api/session": { csrf: "tok" },
    "/api/modules": [], "/api/ble/tree": { ok: true, tree: [], mac: null },
    "POST /api/ble/scan": rec("scan", { ok: true, devices: DEVS }), "POST /api/ble/connect": rec("connect", { ok: true, tree: TREE }),
    "POST /api/ble/read": rec("read", { ok: true, hex: "2c01" }), "POST /api/ble/write": rec("write", { ok: true }),
    "POST /api/ble/notify": rec("notify", { ok: true }), "POST /api/ble/stop": rec("stop", { ok: true }),
    "POST /api/ble/disconnect": rec("disconnect", { ok: true }) }, extra);
  const p = boot({ routes, scripts: ["ble.js"] });
  await settle();
  await p.go("#ble");
  return { p, page: p.doc.getElementById("page"), posted };
}
const buttons = (page, t) => page.all((e) => e.tagName === "BUTTON" && text(e) === t);
const openDialog = (p) => p.doc.body.find((e) => e.tagName === "DIALOG" && e.getAttribute("role") === "alertdialog" && e.open);

test("BLE: scan lists name, RSSI, address, services and manufacturer data; connect shows the tree with standard names", async () => {
  const { page, posted } = await openBle();
  await byText(page, "button", "Scan (8 s)").click();
  await settle();
  assert.deepEqual(posted[0], ["scan", { secs: 8 }]);
  const t = text(page);
  assert.match(t, /Thermos*C0:FF:EE:00:00:01 · -48 dBm · random · Environmental Sensing · mfr 0059: 0102/);
  assert.match(t, /\(no name\)AA:BB:CC:DD:EE:02 · -90 dBm · public/);
  await buttons(page, "Connect")[0].click();
  await settle();
  assert.deepEqual(posted[1], ["connect", { mac: "C0:FF:EE:00:00:01" }]);
  const t2 = text(page);
  assert.match(t2, /Connected: Thermo/);
  assert.match(t2, /Environmental Sensing \(181a\)/);
  assert.match(t2, /Temperature \(2a6e\)read, notify/);
  assert.match(t2, /Notifications \(CCCD\) \(2902\)/);
  assert.match(t2, /UART RX \(write\)/);
  assert.ok(buttons(page, "Connect").every((b) => b.disabled));   // one device at a time
  await byText(page, "button", "Disconnect").click();
  await settle();
  assert.deepEqual(posted.at(-1), ["disconnect", {}]);
  assert.match(text(page), /Not connected/);
});

test("BLE: read shows hex and numbers; write asks first and sends hex or text; notifications log and stop when hidden", async () => {
  const { p, page, posted } = await openBle({ "/api/ble/tree": { ok: true, tree: TREE, mac: "C0:FF:EE:00:00:01" } });
  assert.match(text(page), /Connected: C0:FF:EE:00:00:01/);   // already connected when the page opened
  await buttons(page, "Read").at(-1).click();   // the characteristic (its descriptor has one too)
  await settle();
  assert.deepEqual(posted.at(-1), ["read", { id: "service000a/char000b" }]);
  assert.match(text(page), /hex 2c01 · .*u16 300, i16 300/);
  // write: text "hi" is 6869, asked first; Cancel sends nothing
  const input = page.find((e) => e.tagName === "INPUT" && e.getAttribute("placeholder") === "hex: 01 0a ff, or text");
  const fmt = page.find((e) => e.tagName === "SELECT");
  input.value = "hi";
  fmt.value = "text";
  let run = byText(page, "button", "Write").click();
  await settle();
  assert.match(text(openDialog(p)), /Write 2 byte\(s\) to UART RX \(write\) \(6e400002-b5a3-f393-e0a9-e50e24dcca9e\)\?/);
  await byText(openDialog(p), "button", "Cancel").click();
  await run;
  assert.equal(posted.filter((x) => x[0] === "write").length, 0);
  fmt.value = "hex";
  input.value = "01 0a:FF";
  run = byText(page, "button", "Write").click();
  await settle();
  await byText(openDialog(p), "button", "Write").click();
  await run;
  await settle();
  assert.deepEqual(posted.at(-1), ["write", { id: "service000a/char000e", hex: "010aff", response: true, confirm: true }]);
  input.value = "0g";   // not hex: no question, refused on the page, nothing sent
  await byText(page, "button", "Write").click();
  await settle();
  assert.equal(openDialog(p), undefined);
  assert.match(text(page), /Give 1-512 bytes/);
  assert.equal(posted.filter((x) => x[0] === "write").length, 1);
  // notify: subscribed values show in the log; a characteristic not subscribed is ignored
  await byText(page, "button", "Notify").click();
  await settle();
  assert.deepEqual(posted.at(-1), ["notify", { id: "service000a/char000b", on: true }]);
  assert.ok(byText(page, "button", "Stop notify"));
  p.sandbox.sse.emit("ble", { id: "service000a/char000b", hex: "2d01", t: 1700000000 });
  p.sandbox.sse.emit("ble", { id: "service000a/char000e", hex: "00", t: 1700000001 });
  const log = text(page.find((e) => e.getAttribute("aria-live") === "polite"));
  assert.match(log, /char000b hex 2d01/);
  assert.doesNotMatch(log, /char000e/);
  // the page is hidden: notifications stop at cp0
  p.doc.hidden = true;
  for (const f of p.doc.listeners.visibilitychange) f();
  await settle();
  assert.deepEqual(posted.at(-1), ["stop", {}]);
  assert.ok(byText(page, "button", "Notify"));   // subscribe again by hand
  // the device drops the link
  p.sandbox.sse.emit("ble", { connected: false });
  assert.match(text(page), /Not connected/);
});

test("BLE: Bluetooth off says so and scan is disabled", async () => {
  const { page } = await openBle({ "/api/ble/tree": { status: 409, body: { err: "Bluetooth is off: turn it on in Services", code: "bt_off" } } });
  assert.match(text(page), /Bluetooth is off: turn it on in Services/);
  assert.equal(byText(page, "button", "Scan (8 s)").disabled, true);
});
