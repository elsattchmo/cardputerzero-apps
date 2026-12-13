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
  "/api/io/cap": { cap: { name: "Sub-GHz CC1101 + NFC", time: 1764320000 }, power: 0, busy: false }, "/api/firewall": FW,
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
  assert.match(t, /HotspotOn · 2JumpBox-B1B8/);   // the hotspot stays on Home (the Connections card)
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

test("Cap: a result from before this boot is 'not checked since restart', never the old name", async () => {
  const p = await home({ "/api/io/cap": () => ({ cap: { name: "Sub-GHz CC1101 + NFC", time: 1764320000 }, power: 0, busy: false, stale: true }) }, "#io/cap");
  assert.match(text(insp(p)), /Not checked since restart: Detect powers the Cap for a moment and asks what is on it\. · 5 V off/);
  assert.doesNotMatch(text(insp(p)), /found Sub-GHz/);
  // jumpboxd's stale port has no name either: nowhere on the device view (tile, inspector) is a chip named, no Sub-GHz offer
  const ports = { ports: PORTS.ports.map((x) => x.name !== "cap" ? x : { name: "cap", st: 0, sum: "not checked since restart, 5V OUT off",
    det: ["5V OUT   off", "Pins 1/3 GPIO (not USB)"] }) };
  const q = await home({ "/api/io": ports, "/api/io/cap": () => ({ cap: { name: "cc1101 0x14", time: 1764320000 }, power: 0, busy: false, stale: true }) }, "#io/cap");
  assert.doesNotMatch(text(page(q)), /0x14/);   // (the Sub-GHz module card says "CC1101 Cap" as a description)
  assert.ok(!page(q).find((e) => e.tagName === "A" && text(e) === "Open Sub-GHz"), "no Sub-GHz offer for a hat that may be gone");
});

test("Cap: Detect posts and names it, Open Sub-GHz for the CC1101 Cap; Camera off asks and posts; pins read the live 5 V", async () => {
  const posts = [];
  let camOff = false;
  const p = await home({ "POST /api/io/cap_detect": () => { posts.push("detect"); return { cap: { name: "Sub-GHz CC1101 + NFC", time: 1764320100 } }; },
    "/api/devctl": () => ({ camera_off: camOff }), "POST /api/devctl/camera": (b) => { posts.push(["camera", b]); camOff = !b.on; return { ok: true }; } }, "#io/cap");
  assert.match(text(insp(p)), /The last Detect \(.*\) found Sub-GHz CC1101 \+ NFC\. Caps can be swapped: Detect again to check\. · 5 V off/);
  assert.doesNotMatch(text(insp(p)), /Attached/);   // only Detect looks: Caps come and go
  assert.equal(byText(insp(p), "a", "Open Sub-GHz").href, "#m/subghz");
  await byText(insp(p), "button", "Detect").click();
  await settle();
  assert.match(text(p.doc.getElementById("toasts")), /Cap: Sub-GHz CC1101 \+ NFC/);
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

// ---- Connections (the JumpBox screen app's view, apps/jumpbox/src/screen/conn.c): path banner + six tiles ----
const NOW = { service: "up", host: "cp0", ap: 0, clients: 0, ssid: "JumpBox-B1B8", uplink: "wifi", internet: 1, phone_bt: "10.112.125.217", phone_hs: "-", usb: 1,
  eth: { up: false, speed: null }, you: { zone: "tailscale", name: "Tailscale", addr: "100.64.0.4", via: null },
  net: { wifi: { state: "up", ssid: "The Wifi", addr: "192.0.2.40" }, ts: { state: "connected", addr: "100.64.0.5", tailnet: "t.ts.net" }, internet: true } };
const st = (o) => Object.assign({}, NOW, o);
const tw = (v) => Object.fromEntries(v.tiles.map((t) => [t.label, [t.big, t.detail]]));
const conn = (p, o) => JSON.parse(JSON.stringify(p.sandbox.jbw.words.conn(st(o))));   // out of the sandbox realm
const card = (p) => page(p).find((e) => e.tagName === "SECTION" && text(e).startsWith("Connections"));
const ctile = (p, k) => card(p).find((e) => /\btile\b/.test(e.className) && text(e.find((x) => x.className === "k")) === k);

test("Connections model: the same words as the JumpBox screen app (cases a-f)", async () => {
  const p = await home();
  let v = conn(p, {});   // (a) cp0 now
  assert.deepEqual([v.in_line, v.out_line, v.inet], ["Tailscale, Phone · BT", "Wi-Fi The Wifi → internet ok", true]);
  assert.ok(!("ins" in v) && !("up" in v), "no dead fields");
  assert.deepEqual(v.tiles.map((t) => t.label), ["Wi-Fi", "Ethernet", "Tailscale", "Phone", "USB", "Hotspot"]);
  assert.deepEqual(tw(v), { "Wi-Fi": ["The Wifi", "internet ok"], Ethernet: ["No cable", ""], Tailscale: ["On", "100.64.0.5"],
    Phone: ["Bluetooth", "10.112.125.217"], USB: ["Dev mode", "cz.ps1 web"], Hotspot: ["Off", "tap: hotspot on"] });
  v = conn(p, { uplink: "none", internet: 0, usb: 0, you: { zone: "phone", name: "Phone", addr: "10.112.125.1" },   // (b) field
    net: { wifi: { state: "off", ssid: null }, ts: { state: "failed" }, internet: null } });
  assert.deepEqual([v.in_line, v.out_line, v.inet], ["Phone · BT", "→ no internet", false]);
  assert.deepEqual(tw(v).Tailscale, ["Offline", "needs internet"]);
  assert.equal(v.tiles[2].ok, "bad");
  assert.deepEqual(tw(v)["Wi-Fi"], ["Not joined", "tap: networks"]);
  assert.deepEqual(tw(v).USB, ["Dev mode", "cz.ps1 web"]);
  assert.equal(v.tiles[4].ok, "", "never green: the UDC state cannot prove a computer");
  v = conn(p, { usb: "-", phone_bt: "-" });   // (c)
  assert.deepEqual(tw(v).USB, ["—", "in host mode"]);
  assert.equal(v.in_line, "Tailscale");
  assert.deepEqual(tw(v).Phone, ["Not linked", "tap: set up"]);
  v = conn(p, { service: "down" });   // (d) jumpboxd not running
  assert.deepEqual(v.tiles.map((t) => t.big), ["—", "—", "—", "—", "—", "—"]);
  assert.equal(v.tiles[0].detail, "JumpBox service not running");
  assert.equal(v.in_line, "—");
  v = conn(p, { ap: 1, clients: 2 });   // (e)
  assert.deepEqual(tw(v).Hotspot, ["On · 2", "JumpBox-B1B8"]);
  v = conn(p, { phone_bt: "-", phone_hs: "10.20.10.4" });   // (f)
  assert.deepEqual(tw(v).Phone, ["Hotspot", "10.20.10.4"]);
  assert.equal(v.in_line, "Tailscale, Phone · hotspot");
  // Ethernet: no eth0 with the USB switch toward device (jumpboxd's usb= 0 or 1) is the hub off: "device mode"
  assert.deepEqual(tw(conn(p, { eth: null, usb: 0 })).Ethernet, ["Off", "device mode"]);
  assert.deepEqual(tw(conn(p, { eth: null, usb: "-" })).Ethernet, ["—", "no adapter"]);   // host mode: eth0 not found
});

test("Connections In/Out lines: the JumpBox screen app's (conn.c test_conn_view), in Unicode", async () => {
  const p = await home();
  const io = (o) => { const v = conn(p, o); return [v.in_line, v.out_line]; };
  const home_ = { state: "up", ssid: "HomeNet", addr: "192.0.2.40" }, tsUp = { state: "connected", addr: "100.64.0.1" };
  assert.deepEqual(io({}), ["Tailscale, Phone · BT", "Wi-Fi The Wifi → internet ok"]);   // cp0 now (no " (you)")
  assert.deepEqual(io({ ap: 1, routing: 1, uplink: "none", internet: 0, usb: 0,   // field
    net: { wifi: { state: "off", ssid: null }, ts: { state: "failed" }, internet: null } }), ["Phone · BT", "→ no internet"]);
  assert.deepEqual(io({ ap: 0, routing: 0, uplink: "none", internet: 0, phone_bt: "-", usb: 0,   // JumpBox off: not measured
    net: { wifi: home_, ts: tsUp, internet: null } }), ["Tailscale", "Wi-Fi HomeNet → ?"]);
  assert.deepEqual(io({ ap: 1, routing: 1, uplink: "none", internet: 0, phone_bt: "-", usb: 0,   // JumpBox on: measured, none
    net: { wifi: home_, ts: tsUp, internet: false } }), ["—", "→ no internet"]);
  assert.deepEqual(io({ service: "down" }), ["—", "JumpBox service not running"]);
  assert.equal(io({ phone_hs: "10.20.10.4" })[0], "Tailscale, Phone · BT+hotspot");
});

test("Connections model: never a link up that isn't (Wi-Fi not the uplink, Tailscale without internet, starting, login)", async () => {
  const p = await home();
  let v = conn(p, { uplink: "phone-bt" });
  assert.deepEqual(tw(v)["Wi-Fi"], ["The Wifi", "tap: networks"]);
  assert.equal(v.out_line, "phone BT → internet ok");
  v = conn(p, { uplink: "none", internet: 0, net: Object.assign({}, NOW.net, { internet: false }) });
  assert.deepEqual(tw(v).Tailscale, ["Offline", "needs internet"]);
  assert.ok(!/Tailscale/.test(v.in_line), "no internet: Tailscale is no way in");
  v = conn(p, { net: Object.assign({}, NOW.net, { ts: { state: "starting" } }) });
  assert.deepEqual(tw(v).Tailscale, ["Starting", ""]);
  assert.deepEqual(tw(conn(p, { net: Object.assign({}, NOW.net, { ts: { state: "login" } }) })).Tailscale, ["Log in", "tap: log in"]);
  assert.deepEqual(tw(conn(p, { net: Object.assign({}, NOW.net, { ts: { state: "stopped" } }) })).Tailscale, ["Off", ""]);
  assert.deepEqual(tw(conn(p, { net: Object.assign({}, NOW.net, { ts: { state: "missing" } }) })).Tailscale, ["—", "not installed"]);
  assert.deepEqual(tw(conn(p, { net: Object.assign({}, NOW.net, { ts: { state: "unknown" } }) })).Tailscale, ["Offline", "not connected"]);
  // JumpBox off: jumpboxd tracks no uplink, so the banner goes by cp0's own measured internet
  v = conn(p, { uplink: "none", internet: 0 });
  assert.deepEqual([v.out_line, v.inet, tw(v)["Wi-Fi"][1], tw(v).Tailscale[0]], ["Wi-Fi The Wifi → internet ok", true, "internet ok", "On"]);
  v = conn(p, { uplink: "wired", eth: { up: true, speed: 100 } });
  assert.deepEqual([v.out_line, tw(v).Ethernet], ["Ethernet → internet ok", ["Link up", "internet ok"]]);
  assert.deepEqual(tw(conn(p, { eth: { up: true, speed: 100 } })).Ethernet, ["Link up", "100M"]);
  assert.deepEqual(tw(conn(p, { eth: { up: true, speed: null } })).Ethernet, ["Link up", "LAN only"]);
  assert.equal(conn(p, { usb: 0 }).in_line, "Tailscale, Phone · BT");
});

test("Home's Connections card: In and Out lines and six tiles; taps open Wi-Fi, Ethernet, Tailscale, Phone; USB explains cz.ps1 web", async () => {
  const p = await home({ "/api/status": NOW });
  const c = card(p);
  assert.match(text(c), /InTailscale, Phone · BTOutWi-Fi The Wifi → internet ok/);
  assert.ok(!c.find((e) => /conn-path/.test(e.className)), "no drawn path banner");
  assert.ok(byText(c, "a", "Open JumpBox ›"));
  assert.ok(byText(c, "button", "Turn hotspot on"));
  assert.deepEqual(c.all((e) => /\btile\b/.test(e.className)).map((e) => text(e.find((x) => x.className === "k"))),
    ["Wi-Fi", "Ethernet", "Tailscale", "Phone", "USB", "Hotspot"]);
  assert.equal(text(ctile(p, "Hotspot")), "HotspotOfftap: hotspot on");
  assert.equal(ctile(p, "Wi-Fi").href, "#m/jumpbox");
  assert.equal(ctile(p, "Ethernet").href, "#io/eth");
  assert.equal(ctile(p, "Tailscale").href, "#m/tailscale");
  assert.equal(ctile(p, "Phone").href, "#m/setup");
  await ctile(p, "Wi-Fi").click();
  assert.equal(p.sandbox.jbw.want, "jumpbox:wifi");
  await ctile(p, "USB").click();
  await settle();
  assert.match(text(dialog(p)), /cz\.ps1 web.*adb forward tcp:8780 tcp:8780/);
});

test("Home's Hotspot tile: the Turn on/off action; off with clients on it asks first", async () => {
  const posts = [];
  let s = st({});
  const p = await home({ "/api/status": () => s, "POST /api/m/jumpbox/on": () => { posts.push("on"); s = st({ ap: 1, clients: 2 }); return { ok: true }; },
    "POST /api/m/jumpbox/off": () => { posts.push("off"); s = st({}); return { ok: true }; } });
  await ctile(p, "Hotspot").click();
  await settle(40);
  assert.deepEqual(posts, ["on"]);
  assert.equal(dialog(p), undefined, "turning on never asks");
  assert.equal(text(ctile(p, "Hotspot")), "HotspotOn · 2JumpBox-B1B8");
  ctile(p, "Hotspot").click();
  await settle();
  assert.match(text(dialog(p)), /2 clients/);
  await byText(dialog(p), "button", "Cancel").click();
  await settle();
  assert.deepEqual(posts, ["on"]);
  ctile(p, "Hotspot").click();
  await settle();
  await byText(dialog(p), "button", "Turn off").click();
  await settle(40);
  assert.deepEqual(posts, ["on", "off"]);
});

test("Home's Connections with jumpboxd down: every big —, the first tile says why", async () => {
  const p = await home({ "/api/status": st({ service: "down" }) });
  assert.deepEqual(card(p).all((e) => /\btile\b/.test(e.className)).map((e) => text(e.find((x) => /\bv\b/.test(x.className)))), ["—", "—", "—", "—", "—", "—"]);
  assert.match(text(ctile(p, "Wi-Fi")), /JumpBox service not running/);
});

// ---- Home's CYD card: the cyd module's light status (link, fps, what it shows, touch, cp0's power, diag's stats) ----
const CYD = { running: true, link: "grove", busy: "none", state: "linked", mode: "apps", connected: "Grove, 2.5 Mbaud", fps: 1,
  powered: "USB from cp0", on_battery: false, touch: { x: 3, y: 4, down: false }, screen: { w: 320, h: 240 } };
const DIAG = { uptime_s: 3725.5, boots: 12, reset: "panic", wifi_drops: 2, wifi_reason: "beacon timeout" };
const cydHome = (status) => home({ "/api/modules": MODS.concat([{ id: "cyd", title: "CYD screen", enabled: true, status }]) });
const cydCard = (p) => page(p).find((e) => e.tagName === "SECTION" && text(e).startsWith("CYD"));
const cydTiles = (p) => Object.fromEntries(cydCard(p).all((e) => /\btile\b/.test(e.className) && !e.hidden)
  .map((e) => [text(e.find((x) => x.className === "k")), text(e).slice(text(e.find((x) => x.className === "k")).length)]));

test("Home's CYD card: link and speed, fps, what it shows, touch, cp0 power, uptime, resets, Wi-Fi drops", async () => {
  const p = await cydHome(Object.assign({}, CYD, DIAG));
  const c = cydCard(p);
  assert.ok(c && !c.hidden);
  assert.match(text(c), /CYDConnectedGrove, 2\.5 Mbaud/);
  assert.deepEqual(cydTiles(p), { Link: "Grove2.5 Mbaud · 1 fps", Showing: "Home and apps", "cp0 power": "Plugged inUSB from cp0",
    Touch: "Readylast 3, 4", Uptime: "1 h 2 min", Resets: "12last: panic", "Wi-Fi drops": "2last: beacon timeout" });
});

test("Home's CYD card: diag refused (firmware older than 0.12.1): no uptime, resets or drops, and no error", async () => {
  const p = await cydHome(CYD);
  assert.deepEqual(Object.keys(cydTiles(p)), ["Link", "Showing", "cp0 power", "Touch"]);
  assert.doesNotMatch(text(cydCard(p)), /older|fail|error/i);
});

// ---- the drawing: You under cp0; a linked CYD above it, its line to the port it is on ----
const svgG = (p, label) => page(p).find((e) => e.tagName === "G" && (e.getAttribute("aria-label") || "").startsWith(label));
const bodyRect = (p) => page(p).find((e) => e.tagName === "RECT" && e.getAttribute("class") === "ring body");
const ringY = (g) => +g.find((e) => e.tagName === "RECT" && /\bring\b/.test(e.getAttribute("class"))).getAttribute("y");
const cydLine = (p) => page(p).find((e) => e.tagName === "PATH" && /\bcyd-wire\b/.test(e.getAttribute("class") || ""));

test("the drawing: the You pill is under cp0, with its route, and opens the you inspector", async () => {
  const p = await home();
  const you = svgG(p, "You:"), b = bodyRect(p);
  assert.ok(ringY(you) > +b.getAttribute("y") + +b.getAttribute("height"), "below the cp0 body");
  assert.match(text(you), /YOU \(this browser\)via Tailscale · \d+ ms/);
  assert.equal(svgG(p, "CYD"), undefined, "no CYD module: no box");
  assert.equal(page(p).find((e) => e.tagName === "svg" || e.tagName === "SVG").getAttribute("viewBox"), "0 50 380 342");
  await you.click();
  await settle();
  assert.equal(text(insp(p).find((e) => e.tagName === "H2")), "How you're connected");
});

test("the drawing: a linked CYD above cp0, its stats, a line to the Grove port labelled Grove 2.5M; tap opens the CYD page", async () => {
  const p = await cydHome(Object.assign({}, CYD, { fps: 18, touch: { x: 3, y: 4, down: true } }));
  await p.go("#io/grove");
  await settle(40);
  const g = svgG(p, "CYD"), b = bodyRect(p);
  assert.ok(g, "the CYD box");
  assert.ok(ringY(g) + 46 < +b.getAttribute("y"), "above the cp0 body");
  assert.match(text(g), /CYD · Home and apps/);
  assert.match(text(g), /touch on · 18 fps/);
  assert.match(text(svg(p)), /Grove 2\.5M/);
  const grove = svgPort(p, "GROVE"), gr = grove.find((e) => e.tagName === "RECT" && /\bring\b/.test(e.getAttribute("class")));
  const end = cydLine(p).getAttribute("d").match(/(\S+) (\S+)$/);
  assert.deepEqual([+end[1], +end[2]], [+gr.getAttribute("x"), +gr.getAttribute("y") + 19], "ends at the Grove port");
  assert.doesNotMatch(cydLine(p).getAttribute("class"), /dash/);
  await g.click();
  assert.equal(p.sandbox.location.hash, "#m/cyd");
});

test("the drawing: a CYD on Wi-Fi is a dashed line labelled Wi-Fi; asleep greyed; not linked no box", async () => {
  let p = await cydHome(Object.assign({}, CYD, { link: "wifi", connected: "Wi-Fi \"Site\", -60 dBm, 192.0.2.9" }));
  assert.match(cydLine(p).getAttribute("class"), /\bdash\b/);
  assert.match(text(svg(p)), /Wi-Fi/);
  assert.equal(page(p).find((e) => e.tagName === "svg" || e.tagName === "SVG").getAttribute("viewBox"), "-8 0 396 392");
  p = await cydHome(Object.assign({}, CYD, { state: "asleep", connected: "asleep (on Grove)" }));
  assert.match(text(svgG(p, "CYD")), /CYD asleep/);
  assert.match(svgG(p, "CYD").getAttribute("class"), /\bc-off\b/);
  p = await cydHome(Object.assign({}, CYD, { state: "searching", connected: "not linked" }));
  assert.equal(svgG(p, "CYD"), undefined);
});
const svg = (p) => page(p).find((e) => /\bhm-svg\b/.test(e.getAttribute("class") || ""));

// the x of every vertical segment of a path's points (a Q's control point counts as a point)
const verticalXs = (d) => {
  const n = d.match(/-?[\d.]+/g).map(Number), pts = [];
  for (let i = 0; i + 1 < n.length; i += 2) pts.push([n[i], n[i + 1]]);
  return new Set(pts.slice(1).filter((q, i) => q[0] === pts[i][0] && q[1] !== pts[i][1]).map((q) => q[0]));
};
const youRoute = (p) => svgG(p, "You:").parentNode.find((e) => e.tagName === "PATH" && /\bflow\b/.test(e.getAttribute("class") || ""));
const cydEnd = (p) => cydLine(p).getAttribute("d").match(/(\S+) (\S+)$/).slice(1).map(Number);

test("the drawing: a CYD on USB-A and you on Ethernet: the two lines share no vertical", async () => {
  const p = await home({ "/api/status": Object.assign({}, STATUS, { you: { zone: "eth", name: "Ethernet", addr: "198.51.100.9" } }),
    "/api/modules": MODS.concat([{ id: "cyd", title: "CYD screen", enabled: true, status: Object.assign({}, CYD, { link: "usb", port: "/dev/ttyUSB0", connected: "USB" }) }]) });
  const usba = svgPort(p, "USB-A").find((e) => e.tagName === "RECT" && /\bring\b/.test(e.getAttribute("class")));
  assert.deepEqual(cydEnd(p), [+usba.getAttribute("x"), +usba.getAttribute("y") + 19], "ends at USB-A's edge");
  const a = verticalXs(cydLine(p).getAttribute("d")), b = verticalXs(youRoute(p).getAttribute("d"));
  assert.ok(a.size && b.size);
  assert.deepEqual([...a].filter((x) => b.has(x)), []);
});

test("the drawing: a USB CYD on no known socket, or on Wi-Fi with cp0's Wi-Fi down, ends at cp0's top edge", async () => {
  const body = (p) => +bodyRect(p).getAttribute("y");
  let p = await cydHome(Object.assign({}, CYD, { link: "usb", port: "/dev/ttyACM7", connected: "USB" }));
  assert.equal(cydEnd(p)[1], body(p), "USB, socket unknown: the top edge");
  const down = Object.assign({}, STATUS, { ap: 0, you: { zone: "eth", name: "Ethernet", addr: "198.51.100.9" },
    net: Object.assign({}, STATUS.net, { wifi: { state: "down" } }) });
  const wifiCyd = { id: "cyd", title: "CYD screen", enabled: true, status: Object.assign({}, CYD, { link: "wifi", connected: "Wi-Fi" }) };
  p = await home({ "/api/status": down, "/api/modules": MODS.concat([wifiCyd]) });
  assert.equal(cydEnd(p)[1], body(p), "Wi-Fi down: the top edge");
  p = await home({ "/api/modules": MODS.concat([wifiCyd]) });
  const wifi = svgPort(p, "Wi-Fi").find((e) => e.tagName === "RECT" && /\bring\b/.test(e.getAttribute("class")));
  assert.deepEqual(cydEnd(p), [+wifi.getAttribute("x") + 42, +wifi.getAttribute("y") + 19], "Wi-Fi up: its callout's edge");
});

test("the drawing: a Grove CYD on the Connectivity layer: its label beside the line, outside the Cap box", async () => {
  const p = await cydHome(CYD);
  const lb = svg(p).find((e) => e.tagName === "TEXT" && /^Grove/.test(text(e)));
  const cap = svgG(p, "EXT 14-pin").find((e) => e.tagName === "RECT" && /\bring\b/.test(e.getAttribute("class")));
  const [x, y] = [+lb.getAttribute("x"), +lb.getAttribute("y")], [cx, cy, cw, chh] = ["x", "y", "width", "height"].map((k) => +cap.getAttribute(k));
  assert.ok(!(x >= cx && x <= cx + cw && y >= cy - 9 && y <= cy + chh), "not in the Cap ring");
  const lx = +cydLine(p).getAttribute("d").split(" ")[1];
  assert.ok(x < lx && /\bend\b/.test(lb.getAttribute("class")), "left of the line, anchored at its end");
});

// ---- USB-C2 in device mode: dwc2 never reports an unplug, so "USB gadget" proves no computer (a charger looks the same) ----
const GADGET = { ports: PORTS.ports.map((x) => x.name !== "usbc2" ? x
  : { name: "usbc2", st: 2, sum: "USB gadget (device mode)", det: ["Power    in", "Data     USB gadget (ADB)"] }) };
const chipEl = (p, re) => page(p).find((e) => /\bhm-chip\b/.test(e.className) && re.test(text(e)));
const dotOf = (el) => el.find((e) => /\bhm-dot\b/.test(e.className)).className;

test("USB-C2 in device mode with no one over USB: DEVICE / device mode, the off colour, never live or a lit dot", async () => {
  const p = await home({ "/api/io": GADGET });
  const g = svgPort(p, "USB-C2");
  assert.match(g.getAttribute("aria-label"), /USB-C2: DEVICE$/);
  assert.match(g.parentNode.getAttribute("class"), /^c-off$/);
  assert.equal(g.parentNode.find((e) => e.tagName === "PATH" && /\bflow\b/.test(e.getAttribute("class") || "")), undefined, "no flow");
  const c = chipEl(p, /^USB-C2/);
  assert.equal(text(c), "USB-C2: device mode");
  assert.match(c.className, /\bc-off\b/);
  const t = tile(p, "USB-C 2 power");
  assert.equal(text(t.find((x) => x.className === "s")), "Device mode · cz.ps1 web (adb) if a computer is attached");
  assert.match(dotOf(t), /\bc-off\b/);
  assert.doesNotMatch(dotOf(t), /c-usb|c-ok|c-you/);
  assert.match(text(chipEl(p, /^USB: /)), /USB: Device/);
  await t.click();
  await settle();
  assert.doesNotMatch(text(insp(p)), /Connected/, "the pill: not Connected");
});

test("USB-C2 in device mode with this browser over the USB gadget: YOU, as for Wi-Fi", async () => {
  const p = await home({ "/api/io": GADGET, "/api/status": Object.assign({}, STATUS, { you: { zone: "other", name: "USB", addr: "10.55.0.2" } }) });
  const g = svgPort(p, "USB-C2");
  assert.match(g.getAttribute("aria-label"), /USB-C2: YOU$/);
  assert.match(g.parentNode.getAttribute("class"), /\bc-you\b/);
  assert.match(text(chipEl(p, /^USB-C2/)), /you/);
});

test("CYD fps 0 is idle, in the drawing and the card; 12 fps stays 12 fps", async () => {
  let p = await cydHome(Object.assign({}, CYD, { fps: 0 }));
  assert.match(text(svgG(p, "CYD")), /touch last 3,4 · idle$/);
  assert.equal(cydTiles(p).Link, "Grove2.5 Mbaud · idle");
  p = await cydHome(Object.assign({}, CYD, { fps: 12 }));
  assert.match(text(svgG(p, "CYD")), /· 12 fps$/);
  assert.equal(cydTiles(p).Link, "Grove2.5 Mbaud · 12 fps");
});

// ---- Home leads to settings (Task 8) ----
const sOf = (p, id, o) => {
  const en = (x) => (o.on || []).includes(x);
  const r = p.sandbox.jbw.homeSettingsOf(id, { cap: o.cap || {} }, en);
  return r && JSON.parse(JSON.stringify({ href: r.href, want: r.want, hasClick: !!r.onclick }));
};

test("Home: Connections is the first section; the button says hotspot and so do its busy and done words", async () => {
  let s = st({});
  const p = await home({ "/api/status": () => s, "POST /api/m/jumpbox/on": () => { s = st({ ap: 1, clients: 0 }); return { ok: true }; } });
  assert.ok(text(page(p).children[0]).startsWith("Connections"), "Connections first");
  const b = byText(card(p), "button", "Turn hotspot on");
  assert.ok(b);
  await b.click();
  await settle(40);
  assert.equal(b.textContent, "Turn hotspot off");
  assert.ok(p.doc.body.all((e) => e.className && /toast/.test(e.className)).some((e) => text(e) === "Hotspot on"));
});

test("Home: with the Wi-Fi radio off the button reads Turn Wi-Fi on and posts radio", async () => {
  const posts = [];
  const p = await home({ "/api/status": st({ wifi_radio: 0 }), "POST /api/m/jumpbox/radio": (b) => { posts.push(b); return { ok: true }; } });
  const b = byText(card(p), "button", "Turn Wi-Fi on");
  assert.ok(b);
  assert.equal(text(ctile(p, "Hotspot")), "HotspotOffWi-Fi is off");
  await b.click();
  await settle();
  assert.deepEqual(posts, [{ radio: "wifi", on: true }]);
});

test("SETTINGS_OF: where each interface's settings live", async () => {
  const p = await home({});
  const ALL = { on: ["usbip", "files", "serial", "camera"], cap: { cap: { name: "CC1101" } } };
  assert.deepEqual(sOf(p, "wifi", ALL), { href: "#m/jumpbox", want: "jumpbox:wifi", hasClick: false });
  assert.equal(sOf(p, "eth", ALL).href, "#m/jumpbox");
  for (const id of ["usba", "usbc1"]) {
    assert.equal(sOf(p, id, ALL).href, "#m/usbip");
    assert.equal(sOf(p, id, { on: ["files"] }).href, "#m/files");
    assert.equal(sOf(p, id, { on: [] }), null);
  }
  assert.equal(sOf(p, "usbc2", ALL).hasClick, true);
  assert.equal(sOf(p, "cap", ALL).href, "#m/subghz");
  assert.equal(sOf(p, "cap", { on: ["subghz"], cap: {} }), null);
  assert.equal(sOf(p, "cap", { cap: { stale: true, cap: { name: "CC1101" } } }), null);
  assert.equal(sOf(p, "bt", { on: [] }).href, "#bluetooth");
  assert.equal(sOf(p, "console", ALL).href, "#m/serial");
  assert.equal(sOf(p, "console", { on: [] }), null);
  assert.equal(sOf(p, "cam", ALL).href, "#m/camera");
  assert.equal(sOf(p, "cam", { on: [] }), null);
  assert.equal(sOf(p, "sd", ALL).href, "#m/files");
  assert.equal(sOf(p, "sd", { on: [] }), null);
  assert.equal(sOf(p, "power", { on: [] }).href, "#power");
  for (const id of ["hdmi", "i2c", "hub", "audio"]) assert.equal(sOf(p, id, ALL), null);
});

test("Home tiles: Settings links sit beside the button; Ethernet goes to JumpBox, HDMI has none; Wi-Fi sets want; USB-C 2 opens the USB help; Battery links Power", async () => {
  const p = await home({});
  const wrap = (t) => tile(p, t).parentNode;
  const link = (t) => wrap(t).children.find((e) => e.tagName === "A");
  assert.equal(link("Ethernet").href, "#m/jumpbox");
  assert.equal(link("Ethernet").textContent, "Settings ›");
  assert.ok(!tile(p, "Ethernet").find((e) => e.tagName === "A"), "not nested in the button");
  assert.equal(link("HDMI"), undefined);
  await link("Wi-Fi & Tailscale").click();
  assert.equal(p.sandbox.jbw.want, "jumpbox:wifi");
  await link("USB-C 2 power").click();
  await settle();
  assert.match(text(dialog(p)), /cz\.ps1 web/);
  assert.ok(page(p).find((e) => e.tagName === "A" && e.href === "#power" && /Power settings/.test(text(e))));
});
