// The Serial and USB passthrough pages (I/O is Home now: test_home_js.mjs) in the fake DOM. Run: node --test apps/jbweb/tests/test_ports_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { boot, settle, text, byText } from "./dom.mjs";

const MODS = [{ id: "serial", title: "Serial", enabled: true, status: { sessions: 0 } },
  { id: "usbip", title: "USB passthrough", enabled: true, status: { shared: [] } }];
const PORTS = { ports: [
  { name: "eth", st: 2, sum: "100M full, 198.51.100.24", det: ["Link     100 Mb/s full duplex", "eth0     198.51.100.24/24"] },
  { name: "usba", st: 2, sum: "FT232R USB UART -> ttyUSB0", det: ["Device   FT232R USB UART", "ID       0403:6001 (FTDI)", "Driver   ftdi_sio"] },
  { name: "usbc1", st: 2, sum: "Cruzer Blade -> sda", det: ["Device   Cruzer Blade"] },
  { name: "power", st: 2, sum: "in, charging 71%", det: ["Battery  71%  3.98 V  +547 mA"] },
  { name: "grove", st: 2, sum: "I2C, 5V on: 0x44 0x76", det: ["Mode     I2C"] },
  { name: "hdmi", st: 0, sum: "disconnected", det: [] }] };
const USB = { devices: [{ busid: "1-1.2", socket: "USB-A", id: "0403:6001", product: "FT232R USB UART", driver: "ftdi_sio", shared: false },
  { busid: "1-1.3", socket: "USB-C 1", id: "0781:5567", product: "Cruzer Blade", driver: "usb-storage", shared: true, attached: false, idle_left_s: 1800 }],
  shared: ["1-1.3"], port: 3240 };
const SERIAL = { ports: [
  { id: "ttyS0", label: "Grove UART", kind: "grove", mode: "i2c", why: "Grove is in I2C mode", busy: false,
    settings: { baud: 115200, data: 8, parity: "none", stop: 1, flow: "none", ending: "cr", echo: false } },
  { id: "ttyUSB0", label: "ttyUSB0 on USB-A", kind: "usb", why: null, busy: false,
    settings: { baud: 9600, data: 8, parity: "none", stop: 1, flow: "none", ending: "crlf", echo: false } }],
  sessions: 0, open: [], logs: [{ name: "ttyUSB0-20261127-101500.log", size: 2048, ts: 1700000000 }],
  bauds: [1200, 9600, 115200, 921600] };
const base = (extra = {}) => Object.assign({ "/api/status": { service: "up", host: "cp0" }, "/api/session": { csrf: "tok" },
  "/api/modules": MODS, "/api/io": PORTS, "/api/m/usbip/status": USB, "/api/m/serial/status": SERIAL }, extra);
const card = (page, title) => page.find((e) => e.tagName === "SECTION" && e.find((x) => x.tagName === "H2" && text(x) === title));

test("USB passthrough: never-shared devices aren't there, Share asks, a shared one shows attach commands with copy", async () => {
  let posted = [], copied = null;
  const p = boot({ routes: base({ "POST /api/m/usbip/share": (b) => { posted.push(["share", b]); return { ok: true }; },
    "POST /api/m/usbip/unshare": (b) => { posted.push(["unshare", b]); return { ok: true }; } }), scripts: ["mod/usbip.js"] });
  p.sandbox.navigator = { clipboard: { writeText: async (t) => { copied = t; } } };
  await settle();
  await p.go("#m/usbip");
  const page = p.doc.getElementById("page");
  assert.match(text(page), /FT232R USB UART.*USB-A · 1-1\.2 · 0403:6001 · ftdi_sio/);
  assert.match(text(page), /Waiting for a PC · stops in 30 min/);
  const pres = page.all((e) => e.tagName === "PRE").map(text);
  assert.deepEqual(pres, ["usbip attach -r 10.77.0.1 -b 1-1.3", "sudo modprobe vhci-hcd && sudo usbip attach -r 10.77.0.1 -b 1-1.3"]);
  await page.all((e) => e.tagName === "BUTTON" && text(e) === "Copy")[0].click();
  assert.equal(copied, "usbip attach -r 10.77.0.1 -b 1-1.3");
  byText(page, "button", "Share").click();
  await settle();
  await byText(p.doc.body.find((e) => e.tagName === "DIALOG" && e.open), "button", "Share").click();
  await settle();
  await byText(page, "button", "Stop sharing").click();
  await settle();
  assert.deepEqual(posted, [["share", { busid: "1-1.2" }], ["unshare", { busid: "1-1.3" }]]);
});

test("USB passthrough: the attach command uses the Tailscale name the page came through", async () => {
  const p = boot({ routes: base(), scripts: ["mod/usbip.js"] });
  p.sandbox.location.hostname = "cp0.example-tailnet.ts.net";
  await settle();
  await p.go("#m/usbip");
  assert.match(text(p.doc.getElementById("page")), /usbip attach -r cp0\.example-tailnet\.ts\.net -b 1-1\.3/);
});

function serialPage(extra) {
  const p = boot({ routes: base(extra), scripts: ["mod/serial.js"] });
  const sockets = [];
  class WebSocket { constructor(url, protos) { Object.assign(this, { url, protos, readyState: 1, sent: [] }); sockets.push(this); } send(d) { this.sent.push(d); } close() { this.closed = true; } }
  class Terminal { constructor() { this.cols = 80; this.rows = 24; this.out = []; } open() {} onData(f) { this.data = f; } write(b) { this.out.push(new TextDecoder().decode(b)); }
    focus() {} reset() {} dispose() {} resize() {} }
  Object.assign(p.sandbox, { WebSocket, Terminal, TextEncoder, TextDecoder, Uint8Array, CSSStyleSheet: class { replaceSync() {} },
    MutationObserver: class { observe() {} disconnect() {} }, ResizeObserver: class { observe() {} disconnect() {} } });
  return { p, sockets };
}
const ctrlMsg = (o) => { const b = new TextEncoder().encode(JSON.stringify(o)), u = new Uint8Array(b.length + 1); u.set(b, 1); return { data: u.buffer }; };
const sentCtrl = (ws) => ws.sent.filter((m) => m[0] === 0).map((m) => JSON.parse(new TextDecoder().decode(m.subarray(1))));

test("Serial: the Grove row says I2C mode, a picked port connects with the CSRF subprotocol; Break and log go as control", async () => {
  const { p, sockets } = serialPage();
  p.sandbox.jbw.pickPort = "ttyUSB0";
  await settle();
  await p.go("#m/serial");
  const page = p.doc.getElementById("page");
  assert.match(text(page), /Grove UART \(ttyS0\).*I2C mode/);
  assert.match(text(page), /ttyUSB0 on USB-A.*Selected/);
  assert.match(text(page), /8N1 · Enter sends CRLF/);
  assert.match(text(page), /ttyUSB0-20261127-101500\.log/);
  assert.equal(byText(page, "a", "Download").getAttribute("href"), "/api/m/serial/log?name=ttyUSB0-20261127-101500.log");
  await byText(page, "button", "Connect").click();
  await settle();
  const ws = sockets[0];
  assert.equal(ws.url, "wss://10.77.0.1:8780/api/m/serial/ws?port=ttyUSB0");
  assert.deepEqual([...ws.protos], ["jbw.tok"]);
  ws.onopen();
  ws.onmessage(ctrlMsg({ token: "t1", port: "ttyUSB0", label: "ttyUSB0 on USB-A", log: null }));
  assert.match(text(page), /connected: ttyUSB0 on USB-A/);
  await byText(page, "button", "Send Break").click();
  await byText(page, "button", "Save to log").click();
  assert.deepEqual(sentCtrl(ws), [{ break: true }, { log: true }]);
  ws.onmessage(ctrlMsg({ log: "ttyUSB0-x.log" }));
  assert.ok(byText(page, "button", "Stop log"));
  ws.onclose();                                    // a drop: reconnects with the token
  const retry = p.timers.filter((t) => t.ms === 2000).at(-1);
  retry.f();
  assert.equal(sockets[1].url, "wss://10.77.0.1:8780/api/m/serial/ws?resume=t1");
  await byText(page, "button", "Disconnect").click();
  assert.deepEqual(sentCtrl(sockets[1]).at(-1), { end: true });
});

test("Serial: a Bluetooth port bound under System -> Bluetooth is listed by name, its speed marked as ignored, and opens like the rest", async () => {
  const bt = { id: "rfcomm0", label: "Bluetooth: HC-05", kind: "bt", mac: "AA:BB:CC:DD:EE:04", why: null, busy: false,
    note: "Bluetooth: the speed and framing settings are ignored",
    settings: { baud: 115200, data: 8, parity: "none", stop: 1, flow: "none", ending: "cr", echo: false } };
  const { p, sockets } = serialPage({ "/api/m/serial/status": Object.assign({}, SERIAL, { ports: [...SERIAL.ports, bt] }) });
  p.sandbox.jbw.pickPort = "rfcomm0";
  await settle();
  await p.go("#m/serial");
  const page = p.doc.getElementById("page");
  assert.match(text(page), /Bluetooth: HC-05\s*Baud and framing are ignored over Bluetooth · Enter sends CR\s*Selected/);
  await byText(page, "button", "Connect").click();
  await settle();
  assert.equal(sockets[0].url, "wss://10.77.0.1:8780/api/m/serial/ws?port=rfcomm0");
});

test("Serial: the settings sheet saves every field for the selected port, custom baud included", async () => {
  let saved = null;
  const { p } = serialPage({ "POST /api/m/serial/configure": (b) => { saved = b; return { ok: true }; } });
  await settle();
  await p.go("#m/serial");
  const page = p.doc.getElementById("page");
  await page.find((e) => e.getAttribute("aria-label") === "Port settings").click();
  const dlg = p.doc.body.find((e) => e.tagName === "DIALOG" && e.open);
  assert.match(text(dlg), /ttyUSB0 on USB-A settings/);   // the first usable port
  const sels = dlg.all((e) => e.tagName === "SELECT");
  sels[0].value = "custom";
  await sels[0].dispatch("change");
  dlg.find((e) => e.tagName === "INPUT" && e.type === "number").value = "250000";
  sels[2].value = "even";
  sels[4].value = "rtscts";
  dlg.find((e) => e.type === "checkbox").checked = true;
  await dlg.find((e) => e.tagName === "FORM").dispatch("submit");
  await settle();
  assert.deepEqual(saved, { port: "ttyUSB0", baud: 250000, data: 8, parity: "even", stop: 1, flow: "rtscts", ending: "crlf", echo: true });
});
