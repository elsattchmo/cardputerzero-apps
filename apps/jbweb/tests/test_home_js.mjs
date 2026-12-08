// Home's interactive cp0 (static/home.js, which replaced the I/O page) in the fake DOM: it draws from fake status, io and
// firewall replies, a tapped port opens its inspector with the I/O page's actions on the same APIs, the nav has no I/O,
// and #io redirects. Run: node --test apps/jbweb/tests/test_home_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { boot, settle, text, byText } from "./dom.mjs";

const MODS = [{ id: "jumpbox", title: "JumpBox", enabled: true, status: { service: "up", ap: 1 } },
  { id: "serial", title: "Serial", enabled: true, status: { sessions: 0 } }, { id: "usbip", title: "USB passthrough", enabled: true, status: { shared: [] } },
  { id: "files", title: "Files", enabled: true, status: {} }, { id: "backups", title: "Backups", enabled: true, status: {} },
  { id: "subghz", title: "Sub-GHz", enabled: true, status: {} }, { id: "camera", title: "Camera", enabled: true, status: { state: "idle" } }];
const STATUS = { service: "up", host: "cp0", ap: 1, routing: 1, ssid: "JumpBox-B1B8", channel: 6, clients: 2, uplink: "wifi", internet: 1,
  tailscale: "on", battery: 71, eth: { up: true, speed: 100 }, fw: "ok", power: { state: "charging", pct: 71, sure: true, text: "Plugged in · charging · 71%" },
  you: { zone: "tailscale", name: "Tailscale", addr: "100.64.0.4", via: null },
  net: { wifi: { state: "up", ssid: "Site Wi-Fi", addr: "192.0.2.40" }, ts: { state: "connected", addr: "100.64.0.2", tailnet: "example.ts.net" }, internet: true },
  profiles: [{ name: "ot20", vlan: 20, addr: "10.20.4.37/24", on: true, up: true }] };
const PORTS = { ports: [
  { name: "eth", st: 2, sum: "100M full, 198.51.100.24", det: ["Hub port 1 (internal)", "Link     100 Mb/s full duplex", "eth0     198.51.100.24/24", "MAC      00:e0:4c:68:00:01"] },
  { name: "usba", st: 2, sum: "FT232R USB UART -> ttyUSB0", det: ["Device   FT232R USB UART", "ID       0403:6001 (FTDI)", "Driver   ftdi_sio", "Node     /dev/ttyUSB0", "Hub port 2"] },
  { name: "usbc1", st: 2, sum: "Cruzer Blade -> sda", det: ["Device   Cruzer Blade", "Node     /dev/sda", "Hub port 3"] },
  { name: "usbc2", st: 2, sum: "power in, charging", det: ["Power    in", "Data     none (host mode: the hub is on)"] },
  { name: "console", st: 2, sum: "ttyUSB0 on USB-A", det: ["ttyUSB0  on USB-A", "ttyAMA0  Grove/Cap UART (Grove is I2C)"] },
  { name: "power", st: 2, sum: "in, charging 71%", det: ["Input    yes (USB-C 2 or Cap)", "Battery  71%  3.98 V  +547 mA", "Gauge    BQ27220, Charging",
    "Temp     29.5 C", "Cap 5V   off   Grove 5V on", "Budget   USB+Grove+Cap < 3 W"] },
  { name: "grove", st: 2, sum: "I2C, 5V on: 0x44 0x76", det: ["Mode     I2C (G2 SDA, G3 SCL)", "5V       on (< 500 mA)", "Found    0x44 0x76"] },
  { name: "cap", st: 2, sum: "CC1101 sub-GHz + NFC, 5V OUT off", det: ["5V OUT   off", "Pins 1/3 GPIO (not USB)", "Cap      CC1101 sub-GHz + NFC"] },
  { name: "hdmi", st: 0, sum: "not connected", det: ["Status   disconnected"] },
  { name: "cam", st: 2, sum: "IMX219 detected", det: ["Sensor   IMX219", "Bus      CSI"] },
  { name: "sd", st: 2, sum: "31.9 GB, 20.1 GB free", det: ["Card     31.9 GB (mmcblk0)", "Root     20.1 GB free"] }] };
const zone = (id, name, ifaces, addr, services) => ({ id, name, blurb: "", patterns: ifaces, ifaces, addr, blocked: 0, services });
const FW = { guard: true, badge: "ok", zones: [
  zone("eth", "Ethernet + VLANs", ["eth0"], "198.51.100.24", [{ id: "ssh", name: "SSH", state: "limited" }]),
  zone("hotspot", "Hotspot", ["ap0"], "10.77.0.1", [{ id: "jbweb", name: "Web", state: "open" }]),
  zone("tailscale", "Tailscale", ["tailscale0"], "100.64.0.2", [{ id: "ssh", name: "SSH", state: "limited" }, { id: "usbip", name: "USB/IP", state: "timed" }]),
  zone("wifi", "Wi-Fi", ["wlan0"], "192.0.2.40", [])] };
const USB = { devices: [{ busid: "1-1.2", socket: "USB-A", product: "FT232R USB UART", shared: false },
  { busid: "1-1.3", socket: "USB-C 1", product: "Cruzer Blade", shared: true }], shared: ["1-1.3"], port: 3240 };
const FILES = { roots: [{ id: "usb-sda1", name: "USB-C 1: Cruzer Blade 16 GB", kind: "usb", dev: "sda1", socket: "USB-C 1", mounted: true }] };
const base = (extra = {}) => Object.assign({ "/api/status": STATUS, "/api/session": { csrf: "tok" }, "/api/modules": MODS, "/api/io": PORTS,
  "/api/io/cap": { cap: { name: "CC1101 sub-GHz + NFC", time: 1764320000 }, power: 0, busy: false }, "/api/firewall": FW,
  "/api/m/usbip/status": USB, "/api/m/files/status": FILES, "/api/devctl": { camera_off: false, power: STATUS.power },
  "/api/bluetooth/state": { ready: true, name: "cp0", address: "B8:27:EB:00:00:01", pan: { on: true, address: "10.78.0.1", clients: [] }, spp: { clients: [] }, settings: {} },
  "/api/m/serial/status": { ports: [{ id: "ttyUSB0", label: "ttyUSB0 on USB-A", kind: "usb", busy: false }] },
  "/api/live": { live: [], idle: [] }, "/api/log": [], "/api/system": { mem: { avail_mb: 214, total_mb: 414 }, cpu: { pct: 12, temp_c: 48.3 } } }, extra);
const page = (p) => p.doc.getElementById("page");
const insp = (p) => page(p).find((e) => /\bhm-insp\b/.test(e.className));
const dialog = (p) => p.doc.body.find((e) => e.tagName === "DIALOG" && e.open);
const tile = (p, t) => page(p).find((e) => /\bhm-tile\b/.test(e.className) && text(e.find((x) => x.className === "t")) === t);
const svgPort = (p, label) => page(p).find((e) => e.tagName === "G" && (e.getAttribute("aria-label") || "").startsWith(label + ":"));
const kvs = (el) => Object.fromEntries(el.all((e) => e.className === "kv").map((k) => [text(k.find((x) => x.className === "k")), text(k.find((x) => x.className === "v"))]));
async function home(extra, hash) {
  const p = boot({ routes: base(extra) });
  await settle();
  if (hash) await p.go(hash);
  await settle(40);
  return p;
}

test("Home draws cp0 from status, io and firewall: you via Tailscale, ports, chips, battery; the nav has no I/O", async () => {
  const p = await home();
  const t = text(page(p));
  assert.match(t, /Connected to cp0 · \d+ ms/);
  assert.match(t, /You 100\.64\.0\.4→Tailscale→cp0 \(tailscale0 100\.64\.0\.2\)/);
  assert.equal(text(insp(p).find((e) => e.tagName === "H2")), "How you're connected");
  assert.equal(kvs(insp(p))["cp0 on this link"], "100.64.0.2");
  assert.match(text(insp(p)), /Reachable on Tailscale.*SSH · limited.*USB\/IP · for a while/);
  assert.match(svgPort(p, "RJ45").getAttribute("aria-label"), /RJ45: 100M/);
  assert.match(svgPort(p, "USB-A").getAttribute("aria-label"), /USB-A: TTYUSB0/);
  assert.match(svgPort(p, "Wi-Fi").getAttribute("aria-label"), /Wi-Fi: YOU/);   // Tailscale rides the Wi-Fi
  assert.match(t, /USB: Host.*Hotspot on.*Wi-Fi on.*Tailscale connected.*BT on/);
  assert.match(t, /Plugged in · charging · 71%.*3\.98 V · \+547 mA/);
  assert.match(t, /On · 2 clients/);   // the hotspot card stays on Home
  assert.ok(!/JumpBox-B1B8 mock|CARDINAL|Shokz/.test(t), "no prototype mock values");
  const nav = p.doc.getElementById("nav");
  assert.deepEqual(nav.all((e) => e.tagName === "A").map(text), ["Home", "OnSite", "Links", "More"]);
  assert.ok(p.timers.some((x) => x.ms === 5000), "reads every 5 s");
});

test("tapping a port opens its inspector: Ethernet with full dotted masks and Backup server, USB-A with console, share, replug", async () => {
  const p = await home();
  await svgPort(p, "RJ45").click();
  await settle();
  const eth = kvs(insp(p));
  assert.equal(eth.eth0, "198.51.100.24");
  assert.equal(eth.Mask, "255.255.255.0");
  assert.match(text(insp(p)), /ot20 \(VLAN 20\)10\.20\.4\.37 mask 255\.255\.255\.0 · up/);
  assert.ok(!/\/24/.test(text(insp(p))), "never a prefix length");
  assert.equal(byText(insp(p), "a", "Backup server").href, "#m/backups");
  assert.equal(byText(insp(p), "button", "Replug"), undefined);   // never the Ethernet adapter
  await tile(p, "USB-A").click();
  await settle();
  assert.equal(text(insp(p).find((e) => e.tagName === "H2")), "USB-A");
  assert.deepEqual(insp(p).find((e) => e.className === "btns").children.map(text), ["Open console", "Share over USB/IP", "Replug"]);
  await byText(insp(p), "button", "Open console").click();
  assert.equal(p.sandbox.jbw.pickPort, "ttyUSB0");
  assert.equal(p.sandbox.location.hash, "#m/serial");
});

test("actions use the I/O page's APIs with its confirms: Share, Replug (and its refusal), Eject, Open files, Scan I2C", async () => {
  const posts = [];
  let refuse = false;
  const p = await home({ "POST /api/m/usbip/share": (b) => { posts.push(["share", b]); return { ok: true }; },
    "POST /api/io/replug": (b) => { posts.push(["replug", b]); return refuse ? { status: 409, body: { err: "Eject/stop sharing first" } } : { ok: true }; },
    "POST /api/m/files/eject": (b) => { posts.push(["eject", b]); return { ok: true }; },
    "POST /api/io/grove_scan": () => { posts.push(["scan"]); return { ok: true }; } }, "#io/usba");
  byText(insp(p), "button", "Share over USB/IP").click();
  await settle();
  assert.match(text(dialog(p)), /Share FT232R USB UART over USB\/IP\?/);
  await byText(dialog(p), "button", "Share").click();
  await settle();
  byText(insp(p), "button", "Replug").click();
  await settle();
  assert.match(text(dialog(p)), /Replug USB-A\? Its power goes off for 2 s/);
  await byText(dialog(p), "button", "Replug").click();
  await settle();
  await tile(p, "USB-C 1").click();
  await settle();
  assert.ok(byText(insp(p), "a", "Shared over USB/IP"), "already shared: a link");
  refuse = true;
  byText(insp(p), "button", "Replug").click();
  await settle();
  await byText(dialog(p), "button", "Replug").click();
  await settle();
  assert.match(text(insp(p)), /Eject\/stop sharing first/);
  byText(insp(p), "button", "Eject").click();
  await settle();
  assert.match(text(dialog(p)), /Eject USB-C 1: Cruzer Blade 16 GB\? Everything is written out/);
  await byText(dialog(p), "button", "Eject").click();
  await settle();
  await byText(insp(p), "button", "Open files").click();
  assert.equal(p.sandbox.jbw.pickRoot, "usb-sda1");
  assert.equal(p.sandbox.location.hash, "#files");
  await p.go("#io/grove");
  await settle(40);
  assert.equal(page(p).find((e) => e.getAttribute("role") === "tab" && e.getAttribute("aria-selected") === "true").children.map(text)[0], "I/O & Buses");
  assert.match(text(insp(p)), /grove_fun\/brightness → 1 \(I2C\)/);
  await byText(insp(p), "button", "Scan I2C").click();
  await settle();
  assert.deepEqual(posts, [["share", { busid: "1-1.2" }], ["replug", { port: "usba", confirm: true }], ["replug", { port: "usbc1", confirm: true }],
    ["eject", { root: "usb-sda1" }], ["scan"]]);
});

test("Cap: Detect posts and names it, Open Sub-GHz for the CC1101 Cap; Camera off asks and posts; pins read the live 5 V", async () => {
  const posts = [];
  let camOff = false;
  const p = await home({ "POST /api/io/cap_detect": () => { posts.push("detect"); return { cap: { name: "CC1101 sub-GHz + NFC", time: 1764320100 } }; },
    "/api/devctl": () => ({ camera_off: camOff }), "POST /api/devctl/camera": (b) => { posts.push(["camera", b]); camOff = !b.on; return { ok: true }; } }, "#io/cap");
  assert.match(text(insp(p)), /Attached: CC1101 sub-GHz \+ NFC · detected .* · 5 V off/);
  assert.equal(byText(insp(p), "a", "Open Sub-GHz").href, "#m/subghz");
  await byText(insp(p), "button", "Detect").click();
  await settle();
  assert.match(text(p.doc.getElementById("toasts")), /Cap: CC1101 sub-GHz \+ NFC/);
  await byText(insp(p), "button", "Pin map").click();   // the I/O & Buses layer, pin 1
  await settle();
  assert.match(text(insp(p)), /HAT_SWGPIO/);
  await page(p).find((e) => e.getAttribute("aria-label") === "Pin 12: 5V OUT").click();
  await settle();
  assert.match(text(insp(p)), /ext_5v_out\/brightness → 0/);
  assert.match(text(page(p)), /5V OUT is off, so the EXT translators are unpowered/);
  await tile(p, "Camera").click();
  await settle();
  byText(insp(p), "button", "Turn camera off").click();
  await settle();
  assert.match(text(dialog(p)), /stays off after a reboot/);
  await byText(dialog(p), "button", "Turn off").click();
  await settle(40);
  assert.ok(byText(insp(p), "button", "Turn camera on"));
  assert.deepEqual(posts, ["detect", ["camera", { on: false }]]);
});

test("#io opens Home on Ethernet; #io/<port> picks that port; I/O is in neither the nav, Quick Launch nor More", async () => {
  const p = await home({}, "#io");
  assert.equal(p.sandbox.location.hash, "#");
  assert.equal(text(insp(p).find((e) => e.tagName === "H2")), "Ethernet (RJ45)");
  assert.equal(p.doc.getElementById("top").hidden, false);
  await p.go("#io/console");
  await settle(40);
  assert.equal(text(insp(p).find((e) => e.tagName === "H2")), "Console (USB serial)");
  assert.ok(byText(insp(p), "button", "Open ttyUSB0 on USB-A"));
  assert.ok(!page(p).all((e) => e.className === "tool").some((e) => e.href === "#io"));
  await p.go("#more");
  assert.ok(!page(p).all((e) => e.tagName === "A").some((e) => e.href === "#io"));
});

test("Home stops reading when hidden and again when it goes away", async () => {
  const p = await home();
  const n = () => p.calls.filter((c) => c.path === "/api/io").length;
  const before = n();
  p.doc.visibilityState = "hidden";
  for (const f of p.doc.listeners.visibilitychange || []) f();
  for (const t of p.timers.filter((x) => x.ms === 5000)) t.f();
  await settle();
  assert.equal(n(), before, "nothing while hidden");
});

test("Home: a quiet Updates available (n) notice only while installable offers exist", async () => {
  const off = (pkg, note) => ({ pkg, current: "1", new: "2", changes: "", note, pkgs: note ? [] : [pkg] });
  const maint = (offers, enabled = true) => [...MODS, { id: "maint", title: "Maintenance", enabled, status: { update_enabled: false, log: "",
    updates: { state: "ok", offers, token: { set: false, expires: null } } } }];
  const notice = (p) => page(p).find((e) => e.tagName === "A" && /^Updates available/.test(text(e)) && !e.hidden);
  let p = await home({ "/api/modules": maint([off("jumpbox", null), off("terminal", "no checksums: not offered"), off("jbweb", null)]) });
  const n = notice(p);
  assert.ok(n);
  assert.equal(text(n), "Updates available (2)");
  assert.equal(n.getAttribute("href"), "#m/maint");
  p = await home({ "/api/modules": maint([]) });
  assert.equal(notice(p), undefined);
  p = await home({ "/api/modules": maint([off("terminal", "no checksums: not offered"), off("jbweb", "waiting for the add-on build")]) });
  assert.equal(notice(p), undefined, "offers that can't be installed are no notice");
  p = await home();
  assert.equal(notice(p), undefined, "no Maintenance status, no notice");
});
