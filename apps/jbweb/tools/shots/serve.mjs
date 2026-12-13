// Docs screenshots without a device: serves static/ and answers the APIs the pages call with made-up sample data.
// Every address, name and network here is a generic example. Run: node apps/jbweb/tools/shots/serve.mjs [port]
// GET /__scenario?name=<s> switches the CYD page's Cast state (see CAST below). Unknown APIs answer {} and are logged.
// cyd-schema.json is cydscreen's SCHEMA (apps/cydscreen/host/cydscreen.py), dumped with json.dump.
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const STATIC = path.join(HERE, "..", "..", "static");
const SCHEMA = JSON.parse(fs.readFileSync(path.join(HERE, "cyd-schema.json"), "utf8"));
const NOW = Math.floor(Date.now() / 1000);
let scenario = "ask";

const mod = (id, title, status = {}, extra = {}) => Object.assign({ id, title, enabled: true, heavy: false, status, ui: null, private: false }, extra);
const CYD_HOME = { running: true, link: "usb", busy: "none", state: "linked", mode: "mirror", connected: "USB", powered: "by cp0 through USB",
  on_battery: false, fps: 14, touch: { down: false, x: 212, y: 140 }, screen: { w: 800, h: 480 }, port: "/dev/ttyACM0", uptime_s: 9240, boots: 3, reset: "power on" };
const OFFERS = [
  { pkg: "cydscreen", current: "0.26.6", new: "0.27.0", changes: "Cast: show a PC or phone on the P4 screen", note: null, pkgs: ["cydscreen"] },
  { pkg: "jbweb", current: "0.15.2", new: "0.16.0", changes: "CYD page: the Cast card", note: null, pkgs: ["jbweb"] },
];
const MODS = [mod("jumpbox", "JumpBox", { service: "up", ap: 1 }), mod("setup", "Set up"), mod("tailscale", "Tailscale", { state: "stopped" }),
  mod("reach", "Reach"), mod("camera", "Camera", { state: "idle" }, { heavy: true }), mod("intercom", "Intercom", { state: "idle" }),
  mod("shell", "Shell", { sessions: 0 }), mod("screen", "Screen", {}), mod("serial", "Serial", { sessions: 0 }), mod("usbip", "USB passthrough", { shared: [] }),
  mod("files", "Files", {}), mod("backups", "Backup server", {}), mod("cyd", "CYD screen", CYD_HOME), mod("nettools", "Net tools", {}, { heavy: true }),
  mod("health", "Device health", {}), mod("location", "Location", {}), mod("links", "Links", {}),
  mod("maint", "Maintenance", { updates: { offers: OFFERS } })];

const STATUS = { service: "up", host: "cp0", version: "0.16.0", edition: "public", ap: 1, routing: 1, ssid: "JumpBox-1A2B", channel: 6, clients: 1,
  uplink: "wifi", internet: 1, battery: 68, eth: null, usb: null, fw: "ok", wifi_radio: 1, bt_radio: 1, phone_bt: "", phone_hs: "",
  power: { state: "battery", pct: 68, sure: true, text: "On battery · 68%" },
  you: { zone: "hotspot", name: "Hotspot", addr: "10.77.0.23", via: null },
  net: { wifi: { state: "up", ssid: "HomeNet", addr: "192.0.2.40" }, ts: { state: "stopped" }, internet: true },
  profiles: [{ name: "plant20", vlan: 20, addr: "10.20.0.5/24", on: true, up: true }, { name: "office", vlan: 30, addr: "dhcp", on: false, up: false }],
  clients_list: [{ mac: "02:00:00:00:00:23", ip: "10.77.0.23" }] };
const PORTS = { ports: [
  { name: "eth", st: 0, sum: "no cable", det: ["Hub port 1 (internal)", "Link     down"] },
  { name: "usba", st: 2, sum: "P4 screen -> ttyACM0", det: ["Device   ESP32-P4 board (CYD Screen)", "Node     /dev/ttyACM0, /dev/sda", "Hub port 2"] },
  { name: "usbc1", st: 0, sum: "empty", det: ["Hub port 3"] },
  { name: "usbc2", st: 0, sum: "not connected", det: ["Data     none (host mode: the hub is on)"] },
  { name: "console", st: 1, sum: "none", det: ["ttyAMA0  Grove/Cap UART (Grove is I2C)"] },
  { name: "power", st: 2, sum: "battery 68%", det: ["Input    no", "Battery  68%  3.86 V  -410 mA", "Gauge    BQ27220, Discharging"] },
  { name: "grove", st: 2, sum: "I2C, 5V on: 0x44", det: ["Mode     I2C (G2 SDA, G3 SCL)", "5V       on (< 500 mA)", "Found    0x44"] },
  { name: "cap", st: 0, sum: "none", det: ["5V OUT   off"] },
  { name: "hdmi", st: 0, sum: "not connected", det: ["Status   disconnected"] },
  { name: "audio", st: 1, sum: "speaker, mic", det: ["Out      speaker", "In       mic"] },
  { name: "cam", st: 2, sum: "IMX219 detected", det: ["Sensor   IMX219", "Bus      CSI"] },
  { name: "sd", st: 2, sum: "31.9 GB, 20.1 GB free", det: ["Card     31.9 GB (mmcblk0)", "Root     20.1 GB free"] }] };
const zone = (id, name, ifaces, addr, services) => ({ id, name, blurb: "", patterns: ifaces, ifaces, addr, blocked: 0, services });
const FW = { guard: true, badge: "ok", zones: [
  zone("hotspot", "Hotspot", ["ap0"], "10.77.0.1", [{ id: "jbweb", name: "Web", state: "open" }, { id: "ssh", name: "SSH", state: "open" }]),
  zone("wifi", "Wi-Fi", ["wlan0"], "192.0.2.40", [{ id: "ssh", name: "SSH", state: "limited" }]),
  zone("eth", "Ethernet + VLANs", ["eth0"], "", [{ id: "ssh", name: "SSH", state: "limited" }])] };
const USB_DRIVE = { id: "usb-sda1", name: "USB-A: cydscrn P4 microSD 32 GB", kind: "usb", dev: "sda1", disk: "sda", busid: "1-1.2", socket: "USB-A",
  label: "P4SD", fstype: "vfat", size: 31914983424, mounted: true, writable: false, can_write: true };
const FILES = { upload_max_mb: 2048, roots: [{ id: "home", name: "Home (pi)", kind: "home", writable: true },
  { id: "photos", name: "Camera photos", kind: "photos", writable: false }, { id: "logs", name: "jbweb logs", kind: "logs", writable: false }, USB_DRIVE] };
const ent = (name, dir, size, ago) => ({ name, dir, size, mtime: NOW - ago });
const LISTS = {
  home: [ent("Videos", true, 0, 86400), ent("captures", true, 0, 7200), ent("debs", true, 0, 3600), ent("notes.txt", false, 2140, 600)],
  "usb-sda1": [ent("DCIM", true, 0, 172800), ent("configs", true, 0, 90000), ent("site-map.png", false, 1830400, 5400),
    ent("switch-backup.cfg", false, 48213, 3000), ent("readme.txt", false, 912, 259200)],
};
const crit = (pct) => ({ values: { crit_enabled: true, crit_pct: "3" }, defs: {
  crit_enabled: { type: "bool", default: true, min: null, max: null, choices: null, label: "Shut down when the battery is critical" },
  crit_pct: { type: "choice", default: "3", min: null, max: null, choices: ["2", "3", "5"], label: "Shut down at, %" } } });
const POWER = {
  battery: { pct: 5, current_ma: -420, status: "Discharging", source: { state: "battery" }, discharging: true, runtime: { kind: "estimate", minutes: 9 } },
  critical: crit(5),
  saver: { values: { saver_enabled: true, saver_pct: 25, saver_mult: 4 }, active: true, defs: {
    saver_enabled: { type: "bool", default: true, label: "Battery saver" }, saver_pct: { type: "int", default: 25, min: 5, max: 50, label: "Start below, %" },
    saver_mult: { type: "int", default: 4, min: 2, max: 10, label: "Slow polling by, x" } } },
  dials: { screen_timeout: "60", wlan_powersave: "1", cpu_governor: "ondemand" }, dials_err: null, dial_defs: {
    screen_timeout: { type: "choice", default: "60", choices: ["30", "60", "120", "300", "0"], label: "Screen timeout, s (0 = never)" },
    wlan_powersave: { type: "bool", default: true, label: "Wi-Fi power save" },
    cpu_governor: { type: "choice", default: "ondemand", choices: ["powersave", "ondemand", "conservative"], label: "CPU governor" } },
  modules: MODS.map((m) => ({ id: m.id, title: m.title, heavy: m.heavy, enabled: m.id !== "camera", private: false, always: m.id === "setup",
    interval: m.id === "health" ? { value: 10, min: 2, max: 300 } : null, paused: m.id === "camera" ? "saver" : undefined })),
  restart_needed: false };

const CYD_VALUES = { setup: "usb", baud: "auto", wifi_ssid: "HomeNet", wifi_pass: "", wifi_radio: "on", bt_radio: "on", sd_mode: "cp0", mode: "mirror",
  fill: "on", layout: "auto", codec: "auto", quality: "80", board: "auto", brightness: "80", follow_backlight: "on", key_bar: "on", status_line: "on",
  keys: "on", touch: "on", wake_touch: "on", sleep_after: "300", battery_sleep_after: "60", screensaver: "off", battery_brightness: "40", battery_low: "10" };
const cydSchema = () => { const s = JSON.parse(JSON.stringify(SCHEMA)); s.wifi_pass.set = true; return s; };
const ALLOWED = [{ name: "Office PC", addr: "192.0.2.20" }, { name: "Tablet", addr: "192.0.2.31" }];
const SAVED = [{ name: "Office PC", host: "192.0.2.20", port: 5900 }];
// the Cast states the docs show: ask (a cast asking with its VNC password), on (casting), off (nothing)
const CAST = {
  ask: { state: "asking", needs_password: true, host: "192.0.2.31", port: 5500, name: "Tablet", incoming: true, accept: true, listening: true, allowed: ALLOWED.slice(0, 1), saved: SAVED },
  on: { state: "on", host: "192.0.2.20", port: 5900, name: "Office PC", w: 1920, h: 1080, accept: true, listening: true, allowed: ALLOWED, saved: SAVED },
  off: { state: "off", host: "192.0.2.20", port: 5900, accept: false, allowed: ALLOWED, saved: SAVED },
};
const cydState = () => ({ ok: true, running: true, version: "0.27.0", link: "usb", port: "/dev/ttyACM0", fw: "1.2.2", fw_bundled: "1.2.2", board: "ESP32-P4 4.3in",
  screen: { w: 800, h: 480 }, fps: 14, mode: "mirror", busy: "none", on_battery: false, state: "linked", touch: { down: false, x: 212, y: 140 },
  connected: { kind: "usb", text: "USB", fps: 14 }, powered: { by: "cp0_usb", text: "by cp0 through USB" }, setup: "usb",
  caps: { firmware: { ok: true, note: "up to date" }, scan: { ok: true }, monitor: { ok: true }, sleep: { ok: true }, bench: { ok: true }, video: { ok: true } },
  radio: true, ble_scan: true, sd: { mode: "cp0", size: 31914983424 }, vnc: true, cast: CAST[scenario], firmware: { state: "idle", pct: 0, msg: "" } });

const R = {
  "/api/status": () => STATUS, "/api/session": { csrf: "sample" }, "/api/ping": { via: "hotspot" }, "/api/modules": MODS, "/api/ui/tabs": { tabs: null },
  "/api/live": { live: [{ title: "CYD screen", detail: "USB · 14 fps", href: "#m/cyd" }], idle: ["Camera", "Intercom"] },
  "/api/log": [{ ts: NOW - 300, text: "maint: updates checked, 2 to install" }, { ts: NOW - 1800, text: "files: USB-A drive mounted read-only" }],
  "/api/system": { mem: { avail_mb: 214, total_mb: 414 }, cpu: { pct: 12, temp_c: 48.3 } },
  "/api/io": PORTS, "/api/io/cap": { cap: null, power: 0, busy: false }, "/api/firewall": FW,
  "/api/devctl": { camera_off: false, lowpower: false, power: STATUS.power },
  "/api/bluetooth/state": { ready: true, name: "cp0", address: "02:00:00:00:00:01", pan: { on: true, address: "10.78.0.1", clients: [] }, spp: { clients: [] }, settings: {} },
  "/api/bluetooth": { ready: true }, "/api/m/serial/status": { ports: [] }, "/api/m/usbip/status": { devices: [], shared: [], port: 3240 },
  "/api/m/files/status": FILES, "/api/m/files/list": (u) => ({ entries: LISTS[u.searchParams.get("root")] || [], writable: u.searchParams.get("root") === "home" }),
  "/api/power": POWER,
  "/api/m/maint/status": { update_enabled: true, log: "2026-12-12 09:14 jbweb 0.15.2 done\n", updates: { state: "ok", error: null, reset: null,
    checked_at: NOW - 600, checking: false, offers: OFFERS, token: { set: false, expires: null }, addons_repo: "" } },
  "/api/m/jumpbox/status": () => STATUS, "/api/m/jumpbox/tabs": { tabs: [] },
  "/api/m/jumpbox/wifi-state": { state: "up", ssid: "HomeNet", signal: 72, step: "idle", to: "", via: "", note: "",
    nets: [{ ssid: "HomeNet", via: "-", signal: 72, age: 5, prio: 20, auto: true }, { ssid: "Workshop", via: "-", signal: 41, age: 90000, prio: 10, auto: true },
      { ssid: "Phone hotspot", via: "-", signal: -1, age: 400000, prio: 0, auto: false }], ts: { state: "Stopped" } },
  "/api/m/jumpbox/autojoin": { wifi: { state: "idle", name: "", on: true, order_set: true, hotspot: "Phone hotspot" }, bt: { state: "idle", name: "", on: true } },
  "/api/m/cyd/state": cydState, "/api/m/cyd/settings": () => ({ ok: true, values: CYD_VALUES, schema: cydSchema() }),
  "/api/m/cyd/firmware": { ok: true, fw: "1.2.2", fw_bundled: "1.2.2", board: "ESP32-P4 4.3in", can_update: true },
  "/api/m/cyd/monitor-state": { ok: true }, "/api/m/cyd/video-state": { ok: true, state: "idle", sources: { pattern: { ok: true }, file: { ok: true }, url: { ok: true } } },
  "/api/m/cyd/screens": { ok: true, apps_mode: false, keyboard: "cp0", top: {}, cp0: { app: "" }, apps: [], error: "" },
  "/api/m/cyd/videos": { ok: true, files: ["demo.mp4"] }, "/api/m/cyd/sinks": { ok: true, sinks: [] }, "/api/m/cyd/captures": { ok: true, files: [] },
  "/api/m/cyd/cast-scan": { ok: true, at: NOW, network: { state: "connected", ssid: "HomeNet", ip: "192.0.2.50" },
    sources: [{ name: "Living room laptop", ip: "192.0.2.27", port: 5900 }, { name: "Workshop PC", ip: "192.0.2.35", port: 5901 }] },
  "/api/m/cyd/ble-scan": { ok: true, at: NOW, devices: [{ name: "Heart rate strap", mac: "C4:7C:8D:12:34:56", addr_type: "public", rssi: -58, company: 107 },
    { name: "", mac: "5A:1B:2C:3D:4E:5F", addr_type: "random", rssi: -71, company: 76 }, { name: "Thermometer", mac: "A4:C1:38:AA:BB:CC", addr_type: "public", rssi: -80, company: null }] },
  "/api/m/cyd/scan": { ok: true, at: NOW, networks: [{ ssid: "HomeNet", bssid: "02:11:22:33:44:55", channel: 6, rssi: -48, auth: "WPA2" },
    { ssid: "Workshop", bssid: "02:11:22:33:44:66", channel: 11, rssi: -70, auth: "WPA2" }] },
};

const TYPES = { ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".html": "text/html", ".svg": "image/svg+xml", ".png": "image/png" };
http.createServer((req, res) => {
  const u = new URL(req.url, "http://x");
  const p = u.pathname;
  if (p === "/__scenario") { scenario = u.searchParams.get("name") || scenario; res.end("ok"); return; }
  if (p === "/api/events") { res.writeHead(200, { "Content-Type": "text/event-stream" }); res.write(": sample\n\n"); return; }   // held open
  if (p.startsWith("/api/")) {
    const v = R[p];
    if (v === undefined) console.log("unknown", req.method, p);
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify(typeof v === "function" ? v(u) : v === undefined ? (req.method === "POST" ? { ok: true } : {}) : v));
    return;
  }
  const rel = p === "/" ? "index.html" : p.startsWith("/static/") && !p.startsWith("/static/private/") ? p.slice(8) : null;
  const f = rel && path.join(STATIC, rel);
  if (!f || !f.startsWith(STATIC) || !fs.existsSync(f) || fs.statSync(f).isDirectory()) { res.writeHead(404); res.end(); return; }
  res.writeHead(200, { "Content-Type": TYPES[path.extname(f)] || "application/octet-stream" });
  fs.createReadStream(f).pipe(res);
}).listen(Number(process.argv[2]) || 8799, "127.0.0.1", () => console.log("shots server on http://127.0.0.1:" + (Number(process.argv[2]) || 8799)));
