// The CYD screen page (module cyd) and the Net tools page (module nettools) render and talk to their actions.
// Run: node --test apps/jbweb/tests/test_cydscreen_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { boot, settle, text, byText } from "./dom.mjs";

const MODS = [{ id: "cyd", title: "CYD screen", enabled: true, status: { running: true } }, { id: "nettools", title: "Net tools", enabled: true, status: {} },
  { id: "jumpbox", title: "JumpBox", enabled: true, status: { service: "up" } }];
const BASE = { "/api/status": { service: "up", net: {} }, "/api/session": { csrf: "t" }, "/api/modules": MODS, "/api/live": { live: [], idle: [] },
  "/api/log": [], "/api/io": { ports: [] }, "/api/firewall": { guard: true, zones: [] } };
const NOW = Date.now() / 1000;
const STATUS = { ok: true, running: true, version: "0.2.0", link: "usb", port: "/dev/ttyACM0", fw: "1.0", fw_bundled: "1.1", board: "ESP32-2432S028",
  screen: { w: 320, h: 240 }, fps: 14, mode: "mirror", busy: "monitor", on_battery: null, net: null, touch: true, firmware: { state: "idle", pct: 0, msg: "" } };
const MON = { ok: true, at: NOW, running: true, file: "cyd-20261203-101500.pcap", ap_count: 2, client_count: 1, alert_count: 1, deauth_count: 40, frames: 900,
  dropped: 0, channel: 0, full: false, seconds: 300, deauth: { "aa:bb:cc:dd:ee:ff": 40 }, channels: { 1: 300, 6: 600 }, rates: {},
  alerts: ["Deauth flood on aa:bb:cc:dd:ee:ff (40 frames)"], aps: [{ bssid: "aa:bb:cc:dd:ee:ff", ssid: "Site", channel: 6, rssi: -55, clients: ["11:22:33:44:55:66"] }],
  clients: [{ mac: "11:22:33:44:55:66", bssid: "aa:bb:cc:dd:ee:ff", probes: ["Home"], rssi: -60 }] };

const SCREENS = { ok: true, apps_mode: true, keyboard: "cp0", top: { app: "Notes", id: "notes", frozen: false }, cp0: { app: "Terminal" },
  apps: [{ id: "notes", name: "Notes" }, { id: "calc", name: "Calculator" }], error: "" };

async function cydPage(extra, posts) {
  const routes = Object.assign({}, BASE, {
    "POST /api/m/cyd/state": STATUS,
    "POST /api/m/cyd/firmware": { ok: true, fw: "1.0", fw_bundled: "1.1", board: "x", can_update: false, why: "The CYD is linked over Wi-Fi: plug it in by USB to update." },
    "POST /api/m/cyd/settings": { ok: true, values: { brightness: 80, rotate: "90", touch: true }, schema: {
      brightness: { type: "int", min: 1, max: 100, label: "Brightness", group: "Display" },
      rotate: { type: "choice", choices: ["0", "90", "180", "270"], names: ["None", "90°", "180°", "270°"], label: "Rotation", group: "Display" },
      touch: { type: "bool", label: "Touch" } } },
    "POST /api/m/cyd/monitor-state": MON,
    "POST /api/m/cyd/video-state": { ok: true, state: "idle", source: "", msg: "", fps: 0, dropped: 0, frames: 0, errors: 0,
      sources: { pattern: { ok: true }, file: { ok: true }, url: { ok: false, why: "yt-dlp isn't installed" } } },
    "POST /api/m/cyd/screens": SCREENS,
    "POST /api/m/cyd/videos": { ok: true, files: ["a.mp4", "My Clip.mkv"] },
    "POST /api/m/cyd/sinks": { ok: true, default: "alsa_out", sinks: ["alsa_out", "bt_speaker"] },
    "POST /api/m/cyd/captures": { ok: true, files: [{ name: "cyd-20261203-101500.pcap", size: 20480, mtime: NOW }] },
    "/api/m/jumpbox/status": { service: "up" },
  }, extra);
  for (const a of ["set", "scan", "ble-scan", "monitor", "monitor-stop", "bench", "capture-delete", "firmware-update", "video", "video-stop", "video-pause", "video-mute", "video-volume",
    "screens-keyboard", "screens-close", "screens-open", "screens-move-up", "cast-scan", "cast-start", "cast-stop", "cast-resume",
    "cast-accept", "cast-approve", "cast-forget"]) {
    const k = "POST /api/m/cyd/" + a;
    const given = routes[k];
    routes[k] = (b) => { posts.push([a, b]); return typeof given === "function" ? given(b) : given || { ok: true }; };
  }
  const p = boot({ routes, scripts: ["mod/cyd.js"] });
  await settle();
  await p.go("#m/cyd");
  await settle(60);
  return p;
}
const page = (p) => p.doc.getElementById("page");
const card = (p, title) => page(p).find((e) => e.tagName === "SECTION" && e.children[0] && text(e.children[0]) === title);

test("CYD page: not running says so and nothing else", async () => {
  const p = await cydPage({ "POST /api/m/cyd/state": { running: false, msg: "CYD Screen isn't running (or isn't installed)" } }, []);
  assert.match(text(page(p)), /CYD Screen isn't running \(or isn't installed\)/);
  assert.ok(card(p, "Status").parentNode.hidden);
});

test("CYD page: an asleep CYD shows as waking, not as an error", async () => {
  const p = await cydPage({ "POST /api/m/cyd/state": Object.assign({}, STATUS, { state: "asleep" }) }, []);
  assert.match(text(card(p, "Status")), /Waking…/);
  assert.doesNotMatch(text(card(p, "Status")), /no CYD link/);
});

test("CYD page: status, firmware reason, settings from the schema, monitor, captures", async () => {
  const posts = [];
  const p = await cydPage({}, posts);
  const st = text(card(p, "Status"));
  assert.match(st, /USB/);
  assert.match(st, /bundled 1\.1/);
  assert.match(st, /plug it in by USB/);
  const fwBtn = card(p, "Status").find((e) => e.tagName === "BUTTON" && text(e) === "Update firmware");
  assert.equal(fwBtn.disabled, true);
  const scr = card(p, "Settings");
  // sections from the schema's group, in its order; a setting without one goes under "Other"
  assert.deepEqual(scr.all((e) => e.tagName === "H3").map(text), ["Display", "Other"]);
  // a choice shows its names, sends its value
  const rot = scr.find((e) => e.tagName === "SELECT");
  assert.match(text(rot), /90°/);
  const bright = scr.find((e) => e.tagName === "INPUT" && e.type === "number");
  bright.value = "40";
  await bright.dispatch("change");
  assert.deepEqual(posts.find((x) => x[0] === "set")[1], { key: "brightness", value: 40 });
  const mon = text(card(p, "Monitor (listen only)"));
  assert.match(mon, /Deauth flood/);
  assert.match(mon, /Listening/);
  assert.match(mon, /cyd-20261203-101500\.pcap/);
  const dl = card(p, "Monitor (listen only)").find((e) => e.tagName === "A" && text(e) === "Download");
  assert.equal(dl.href, "/api/m/cyd/capture?name=cyd-20261203-101500.pcap");
});

const CAPS = { firmware: { ok: true }, scan: { ok: false, why: "the CYD is on Grove: its radio is off" }, monitor: { ok: false, why: "the CYD is on Grove: its radio is off" },
  sleep: { ok: true }, bench: { ok: true }, video: { ok: true } };
const NEW = { setup: "grove", connected: { kind: "grove", text: "Grove at 2 Mbaud", fps: 14 }, powered: { by: "cp0", text: "powered by cp0 over Grove" }, caps: CAPS };
const btn = (root, t) => root.find((e) => e.tagName === "BUTTON" && text(e) === t);

test("CYD page: status lines and caps", async () => {
  const p = await cydPage({ "POST /api/m/cyd/state": Object.assign({}, STATUS, NEW) }, []);
  const st = card(p, "Status"), t = text(st);
  assert.match(t, /Connected: Grove at 2 Mbaud/);
  assert.match(t, /Powered: powered by cp0 over Grove/);
  assert.match(t, /Can: .*Firmware update.*Benchmark.*Video/);
  assert.match(t, /Can't: .*Scan.*its radio is off/);
  assert.ok(t.indexOf("Connected:") < t.indexOf("Link"));   // the four lines come before the tiles
  const sc = card(p, "Wi-Fi scan (CYD radio)");
  assert.equal(btn(sc, "Scan").disabled, true);
  assert.match(text(sc), /its radio is off/);
  assert.equal(btn(card(p, "Monitor (listen only)"), "Start").disabled, true);
  assert.equal(btn(card(p, "Benchmark"), "Run").disabled, false);
});

test("CYD page: firmware already on the CYD shows under Can as up to date", async () => {
  const caps = Object.assign({}, CAPS, { firmware: { ok: true, note: "up to date" } });
  const p = await cydPage({ "POST /api/m/cyd/state": Object.assign({}, STATUS, NEW, { caps }) }, []);
  const t = text(card(p, "Status"));
  assert.match(t, /Can: Firmware update \(up to date\)/);
  assert.doesNotMatch(t, /Can't: [^L]*Firmware update/);   // the Can't line, up to the Link tile
});

test("CYD page: monitor stored on the CYD says when it is back", async () => {
  const p = await cydPage({ "POST /api/m/cyd/monitor-state": { ok: true, state: "stored", running: true, back_at: new Date(2026, 11, 3, 14, 5).getTime() / 1000 } }, []);
  const m = card(p, "Monitor (listen only)");
  assert.match(text(m), /off the network until 14:05/);
  assert.match(text(m), /Stop isn't possible/);
  assert.equal(btn(m, "Stop").disabled, true);
});

const SETUP = { type: "choice", choices: ["grove", "usb", "grove_wifi", "wifi"], names: ["Grove", "USB", "Grove power + Wi-Fi picture", "Own power + Wi-Fi"],
  help: ["h-grove", "h-usb", "h-gw", "h-wifi"], label: "Setup", group: "Connection" };
const SETTINGS = (setup) => ({ ok: true, values: { setup, wifi_ssid: "Site", wifi_pass: "" }, schema: { setup: SETUP,
  wifi_ssid: { type: "str", label: "Wi-Fi network name (SSID)", group: "Connection" }, wifi_pass: { type: "str", label: "Wi-Fi password", group: "Connection", set: true },
  brightness: { type: "int", min: 1, max: 100, label: "Brightness", group: "Display" } } });
const shown = (e) => { for (; e; e = e.parentNode) if (e.hidden) return false; return true; };
const radio = (c, v) => c.find((e) => e.tagName === "INPUT" && e.type === "radio" && e.getAttribute("value") === v);

test("CYD page: setup switch shows the check and its failure", async () => {
  const posts = [];
  let done;
  const slow = new Promise((r) => { done = r; });
  const p = await cydPage({ "POST /api/m/cyd/settings": SETTINGS("grove"), "POST /api/m/cyd/set": () => slow }, posts);
  const c = card(p, "Settings");
  for (const h of ["h-grove", "h-usb", "h-gw", "h-wifi"]) assert.match(text(c), new RegExp(h));
  assert.equal(shown(c.find((e) => e.tagName === "INPUT" && e.type === "password")), true);   // the network fields show on a cable setup too
  assert.equal(radio(c, "grove").checked, true);
  radio(c, "grove_wifi").checked = true;
  const pending = radio(c, "grove_wifi").dispatch("change");
  await settle(10);
  assert.deepEqual(posts.find((x) => x[0] === "set")[1], { key: "setup", value: "grove_wifi" });
  assert.match(text(c), /checking the CYD joins first \(up to 20 s\)…/);
  done({ status: 409, body: { ok: false, err: "didn't join Site: wrong password or out of range" } });
  await pending;
  await settle(10);
  assert.match(text(c), /didn't join Site: wrong password or out of range\. Enter the network below, then pick Grove power \+ Wi-Fi picture again\./);
  assert.equal(radio(c, "grove").checked, true);   // stays on what is stored
  assert.equal(shown(c.find((e) => e.tagName === "INPUT" && e.type === "password")), true);   // the password to fix
});

test("CYD page: a fresh install picks a Wi-Fi setup: the network fields open, then the switch is picked again", async () => {
  const posts = [];
  let replies = [{ status: 409, body: { ok: false, err: "set the Wi-Fi network first" } }, { ok: true }];
  let done;
  const fresh = SETTINGS("grove");
  fresh.values.wifi_ssid = "";
  const p = await cydPage({ "POST /api/m/cyd/settings": fresh, "POST /api/m/cyd/state": Object.assign({}, STATUS, NEW),
    "POST /api/m/cyd/set": (b) => (b.key === "setup" ? new Promise((r) => { done = () => r(replies.shift()); }) : { ok: true }) }, posts);
  const c = card(p, "Settings");
  const ssid = c.find((e) => e.tagName === "INPUT" && e.getAttribute("maxlength") === "64" && e.type !== "password");
  assert.equal(shown(ssid), true);   // always on show: set it before picking a Wi-Fi setup
  radio(c, "wifi").checked = true;
  let pending = radio(c, "wifi").dispatch("change");
  await settle(10);
  assert.equal(shown(ssid), true);   // open while the pick is checked
  done();
  await pending;
  await settle(10);
  assert.match(text(c), /set the Wi-Fi network first\. Enter the network below, then pick Own power \+ Wi-Fi again\./);
  assert.equal(radio(c, "grove").checked, true);
  assert.equal(shown(ssid), true);   // still open after the refusal
  p.timers.filter((x) => x.ms === 2000).pop().f();   // the next status poll (setup still grove) doesn't close them
  await settle(40);
  assert.equal(shown(ssid), true);
  ssid.value = "Site";
  await ssid.dispatch("change");
  assert.deepEqual(posts.filter((x) => x[0] === "set").pop()[1], { key: "wifi_ssid", value: "Site" });
  radio(c, "wifi").checked = true;
  pending = radio(c, "wifi").dispatch("change");
  await settle(10);
  done();
  await pending;
  await settle(10);
  assert.deepEqual(posts.filter((x) => x[0] === "set").map((x) => x[1].value), ["wifi", "Site", "wifi"]);
  assert.match(text(c), /Own power \+ Wi-Fi saved\./);
});

test("CYD page: a Wi-Fi setup shows the network fields with the cable note", async () => {
  const p = await cydPage({ "POST /api/m/cyd/settings": SETTINGS("wifi"), "POST /api/m/cyd/state": Object.assign({}, STATUS, NEW, { setup: "wifi" }) }, []);
  const c = card(p, "Settings");
  const pw = c.find((e) => e.tagName === "INPUT" && e.type === "password");
  assert.equal(shown(pw), true);
  assert.match(text(c), /gets it over a cable/);
});

test("CYD page: video card plays and stops", async () => {
  const posts = [];
  const vs = { ok: true, state: "playing", source: "pattern", msg: "", fps: 13.5, dropped: 4, frames: 200, errors: 1,
    frame_bytes: 4096, frame_ms: 70.2, cyd_ms: 31.5, worker_ms: 12, half: true, quality: 50,
    sources: { pattern: { ok: true }, file: { ok: true }, url: { ok: false, why: "yt-dlp isn't installed" } } };
  const p = await cydPage({ "POST /api/m/cyd/state": Object.assign({}, STATUS, NEW) }, posts);
  const v = card(p, "Video test");
  assert.match(text(v), /YouTube's terms don't allow this kind of playback; links are your call\./);
  assert.match(text(v), /yt-dlp isn't installed/);   // the link source is greyed out with its reason
  const snd = v.all((e) => e.tagName === "SELECT")[1];
  assert.deepEqual(snd.all((e) => e.tagName === "OPTION").map(text), ["Off", "alsa_out (default)", "bt_speaker"]);
  snd.value = "bt_speaker";
  const [, , pic, q] = v.all((e) => e.tagName === "SELECT");
  assert.deepEqual(pic.all((e) => e.tagName === "OPTION").map(text), ["Half resolution (faster)", "Full"]);
  assert.deepEqual(q.all((e) => e.tagName === "OPTION").map(text), ["30 (fastest)", "40", "50", "60", "70", "80",
    "90 (full colour detail: bigger, slower)", "95 (best, slowest)"]);
  assert.deepEqual([pic.value, q.value], ["half", "50"]);   // the defaults
  await btn(v, "Play").click();
  await settle(10);
  assert.deepEqual(posts.find((x) => x[0] === "video")[1], { source: "pattern", sink: "bt_speaker", seconds: 0, picture: "half", quality: 50 });
  pic.value = "full"; q.value = "70";
  await btn(v, "Play").click();
  await settle(10);
  assert.deepEqual(posts.filter((x) => x[0] === "video")[1][1], { source: "pattern", sink: "bt_speaker", seconds: 0, picture: "full", quality: 70 });
  const posts2 = [];
  const live = await cydPage({ "POST /api/m/cyd/video-state": vs }, posts2);
  const lv = text(card(live, "Video test"));
  assert.match(lv, /13\.5/);
  assert.match(lv, /dropped.*4/i);
  assert.match(lv, /errors.*1/i);
  assert.match(lv, /Per frame\s*4\.0 KB\s*70\.2 ms a frame in all/);
  assert.match(lv, /CYD decode\s*31\.5 ms\s*\+ 12 ms on core 0/);
  assert.equal(btn(card(live, "Video test"), "Stop").disabled, false);
  assert.equal(btn(card(live, "Video test"), "Play").disabled, true);
  await btn(card(live, "Video test"), "Stop").click();
  await settle(10);
  assert.ok(posts2.some((x) => x[0] === "video-stop"));
});

test("CYD page: a pasted share text plays its link", async () => {
  const posts = [];
  const idle = { ok: true, state: "idle", source: "", msg: "", sources: { pattern: { ok: true }, file: { ok: true }, url: { ok: true } } };
  const p = await cydPage({ "POST /api/m/cyd/state": Object.assign({}, STATUS, NEW), "POST /api/m/cyd/video-state": idle }, posts);
  const v = card(p, "Video test");
  const src = v.all((e) => e.tagName === "SELECT")[0];
  src.value = "url";
  await src.dispatch("change");
  v.find((e) => e.tagName === "INPUT" && e.getAttribute("inputmode") === "url").value = "Watch this! https://youtu.be/aqz-KE-bpKQ?si=Ab12 \n";
  await btn(v, "Play").click();
  await settle(10);
  assert.equal(posts.find((x) => x[0] === "video")[1].source, "url:https://youtu.be/aqz-KE-bpKQ?si=Ab12");
});

test("CYD page: scan lists what the CYD's radio hears", async () => {
  const posts = [];
  const p = await cydPage({ "POST /api/m/cyd/scan": { ok: true, at: NOW, networks: [{ bssid: "aa:bb:cc:dd:ee:ff", rssi: -50, channel: 6, auth: "WPA2", ssid: "Radio Setup" }] } }, posts);
  const sc = card(p, "Wi-Fi scan (CYD radio)");
  await sc.find((e) => e.tagName === "BUTTON" && text(e) === "Scan").click();
  await settle(20);
  assert.match(text(sc), /Radio Setup/);
  assert.match(text(sc), /aa:bb:cc:dd:ee:ff/);
  assert.equal(sc.find((e) => e.tagName === "BUTTON" && text(e) === "Use this network"), undefined);
  assert.equal(card(p, "CYD Wi-Fi"), undefined);
});

const RADIO_SETTINGS = { ok: true, values: { brightness: 80, wifi_radio: "on", bt_radio: "on" }, schema: {
  brightness: { type: "int", min: 1, max: 100, label: "Brightness", group: "Display" },
  wifi_radio: { type: "choice", choices: ["on", "off"], names: ["On", "Off"], label: "Wi-Fi radio", group: "Connection" },
  bt_radio: { type: "choice", choices: ["on", "off"], names: ["On", "Off"], label: "Bluetooth radio", group: "Connection" } } };
const switchOf = (c, label) => c.find((e) => e.tagName === "DIV" && e.children[1] && text(e.children[1]) === label)?.children[0];

test("CYD page: no radio switches or Bluetooth scan on a board without them", async () => {
  const p = await cydPage({ "POST /api/m/cyd/settings": RADIO_SETTINGS }, []);
  assert.doesNotMatch(text(card(p, "Settings")), /Wi-Fi radio|Bluetooth radio/);
  assert.equal(card(p, "Bluetooth scan").hidden, true);
});

test("CYD page: a board's radio switches and its Bluetooth scan", async () => {
  const posts = [];
  const p = await cydPage({ "POST /api/m/cyd/state": Object.assign({}, STATUS, { radio: true, ble_scan: true }), "POST /api/m/cyd/settings": RADIO_SETTINGS,
    "POST /api/m/cyd/ble-scan": { ok: true, at: NOW, devices: [{ mac: "aa:bb:cc:dd:ee:01", addr_type: "random", rssi: -48, company: 76, name: "Phone" },
      { mac: "aa:bb:cc:dd:ee:02", addr_type: "public", rssi: -90, company: null, name: "" }] } }, posts);
  const sw = switchOf(card(p, "Settings"), "Bluetooth radio");
  assert.equal(sw.getAttribute("role"), "switch");
  assert.equal(sw.checked, true);
  assert.equal(switchOf(card(p, "Settings"), "Wi-Fi radio").checked, true);
  sw.checked = false;
  await sw.dispatch("change");
  await settle(20);
  assert.deepEqual(posts.find(([a]) => a === "set")[1], { key: "bt_radio", value: "off" });
  const bc = card(p, "Bluetooth scan");
  assert.equal(bc.hidden, false);
  await btn(bc, "Scan").click();
  await settle(20);
  assert.deepEqual(posts.find(([a]) => a === "ble-scan")[1], { seconds: 10 });
  const t = text(bc);
  assert.match(t, /Phoneaa:bb:cc:dd:ee:01 \(random\) -48 dBm0x004C/);
  assert.match(t, /\(no name\)aa:bb:cc:dd:ee:02 -90 dBm—/);
  assert.match(t, /Scanned/);
});

const dialog = (p) => p.doc.body.find((e) => e.tagName === "DIALOG" && e.open);

test("CYD page: Wi-Fi radio off over a Wi-Fi link asks first; cancel sends nothing", async () => {
  const posts = [];
  const p = await cydPage({ "POST /api/m/cyd/state": Object.assign({}, STATUS, { link: "wifi", radio: true }), "POST /api/m/cyd/settings": RADIO_SETTINGS }, posts);
  const sw = switchOf(card(p, "Settings"), "Wi-Fi radio");
  sw.checked = false;
  let pending = sw.dispatch("change");
  await settle();
  assert.match(text(dialog(p)), /its only link/);
  assert.equal(sw.disabled, true);   // busy while it asks
  await byText(dialog(p), "button", "Cancel").click();
  await pending; await settle();
  assert.equal(sw.checked, true);
  assert.equal(sw.disabled, false);
  assert.equal(posts.filter(([a]) => a === "set").length, 0);
  sw.checked = false;
  pending = sw.dispatch("change");
  await settle();
  await byText(dialog(p), "button", "Turn Wi-Fi off").click();
  await pending; await settle();
  assert.deepEqual(posts.find(([a]) => a === "set")[1], { key: "wifi_radio", value: "off" });
  assert.equal(sw.checked, false);
});

test("CYD page: a radio switch that fails to save goes back, with the service's reason", async () => {
  const posts = [];
  const p = await cydPage({ "POST /api/m/cyd/state": Object.assign({}, STATUS, { radio: true }), "POST /api/m/cyd/settings": RADIO_SETTINGS,
    "POST /api/m/cyd/set": { status: 409, body: { err: "no CYD link" } } }, posts);
  const sw = switchOf(card(p, "Settings"), "Wi-Fi radio");   // a USB link: no question
  sw.checked = false;
  await sw.dispatch("change");
  await settle();
  assert.equal(dialog(p), undefined);
  assert.deepEqual(posts.find(([a]) => a === "set")[1], { key: "wifi_radio", value: "off" });
  assert.equal(sw.checked, true);
  assert.equal(sw.disabled, false);
  assert.match(text(card(p, "Settings")), /no CYD link/);
});

test("CYD page: a board with radios that links after the page opened gets its switches", async () => {
  let st = STATUS;
  const p = await cydPage({ "POST /api/m/cyd/state": () => st, "POST /api/m/cyd/settings": RADIO_SETTINGS }, []);
  assert.equal(switchOf(card(p, "Settings"), "Wi-Fi radio"), undefined);
  st = Object.assign({}, STATUS, { radio: true, ble_scan: true });
  p.timers.filter((x) => x.ms === 2000).pop().f();   // the next status poll
  await settle(40);
  assert.equal(switchOf(card(p, "Settings"), "Wi-Fi radio").checked, true);
  assert.equal(card(p, "Bluetooth scan").hidden, false);
});

test("Net tools page: banner, a run, the result table, not installed", async () => {
  const posts = [];
  const data = { tools: { find: { installed: true, binary: "nmap", package: "nmap" }, ports: { installed: true, binary: "nmap", package: "nmap" },
    tls: { installed: true }, web: { installed: true }, dns: { installed: true }, whois: { installed: true }, mtr: { installed: true, binary: "mtr", package: "mtr-tiny" },
    sweep: { installed: true }, netbios: { installed: false, binary: "nbtscan", package: "nbtscan" } },
  subnets: [{ iface: "wlan0", addr: "192.0.2.24", subnet: "192.0.2.0/255.255.255.0" }], current: null, history: [] };
  const run = { id: 7, tool: "find", args: { subnet: "192.0.2.0/255.255.255.0" }, who: "10.77.0.20", start: NOW, dur: 8, state: "done", err: null, raw: "Starting Nmap",
    result: { up: 1, total: 256, elapsed: 8.2, hosts: [{ ip: "192.0.2.1", name: "router.lan", mac: "a4:2b:b0:11:22:33", vendor: "TP-Link", latency_ms: 2.1 }] } };
  const routes = Object.assign({}, BASE, { "/api/m/nettools/data": data, "/api/m/nettools/run": run,
    "POST /api/m/nettools/run": (b) => { posts.push(b); return { id: 7 }; } });
  const p = boot({ routes, scripts: ["mod/nettools.js"] });
  await settle();
  await p.go("#m/nettools");
  await settle(40);
  assert.match(text(page(p)), /Only scan networks you're allowed to\./);
  const sub = page(p).find((e) => e.tagName === "INPUT" && e.getAttribute("aria-label") === "192.0.2.0/255.255.255.0");
  assert.equal(sub.value, "192.0.2.0/255.255.255.0");
  const form = page(p).find((e) => e.tagName === "FORM");
  await form.dispatch("submit");
  await settle(20);
  assert.deepEqual(posts[0], { tool: "find", subnet: "192.0.2.0/255.255.255.0" });
  p.sandbox.sse.emit("nettools", { id: 7, state: "running", lines: ["Stats: 50% done"] });
  p.sandbox.sse.emit("nettools", { id: 7, state: "done", lines: [], end: true });
  await settle(40);
  const res = text(page(p).find((e) => e.tagName === "SECTION" && text(e.children[0]) === "Result"));
  assert.match(res, /router\.lan/);
  assert.match(res, /TP-Link/);
  await page(p).find((e) => e.tagName === "BUTTON" && text(e) === "NetBIOS names").click();
  assert.match(text(page(p)), /nbtscan not installed \(sudo apt install nbtscan\)/);
});

test("CYD page: uses no mock-only DOM helpers (.all/.find on elements)", async () => {
  const fs = await import("node:fs");
  const src = fs.readFileSync(new URL("../static/mod/cyd.js", import.meta.url), "utf8");
  assert.doesNotMatch(src, /\.all\(/);
  assert.doesNotMatch(src, /\.find\((?!\s*\(?[a-z]\b)/);
});

test("CYD page: Wi-Fi to Wi-Fi shows no join check", async () => {
  const posts = [];
  const p = await cydPage({ "POST /api/m/cyd/settings": SETTINGS("wifi"), "POST /api/m/cyd/state": Object.assign({}, STATUS, NEW, { setup: "wifi" }) }, posts);
  const c = card(p, "Settings");
  radio(c, "grove_wifi").checked = true;
  await radio(c, "grove_wifi").dispatch("change");
  assert.doesNotMatch(text(c), /checking the CYD joins/);
  assert.match(text(c), /saved/);
});

test("CYD page: video controls post and show state", async () => {
  const posts = [];
  const vs = { ok: true, state: "playing", source: "pattern", msg: "", fps: 13.5, dropped: 0, frames: 200, errors: 0, paused: false, muted: false, sound: true,
    volume: 100, position_s: 42, length_s: 596, sources: { pattern: { ok: true }, file: { ok: true }, url: { ok: true } } };
  const p = await cydPage({ "POST /api/m/cyd/state": Object.assign({}, STATUS, NEW), "POST /api/m/cyd/video-state": vs }, posts);
  const v = card(p, "Video test");
  assert.match(text(v), /0:42 \/ 9:56 · vol 100 %/);
  assert.deepEqual(v.all((e) => e.tagName === "DATALIST")[0].all((e) => e.tagName === "OPTION").map((o) => o.getAttribute("value")), ["a.mp4", "My Clip.mkv"]);
  await btn(v, "Pause").click(); await settle(10);
  assert.deepEqual(posts.find((x) => x[0] === "video-pause")[1], {});
  await btn(v, "Mute").click(); await settle(10);
  assert.ok(posts.some((x) => x[0] === "video-mute"));
  await btn(v, "Vol +").click(); await btn(v, "Vol −").click(); await settle(10);
  assert.deepEqual(posts.filter((x) => x[0] === "video-volume").map((x) => x[1]), [{ step: 1 }, { step: -1 }]);
  for (const [extra, want, label] of [[{ paused: true, position_s: 42, length_s: null }, /paused · 0:42(?! \/)/, "Resume"], [{ muted: true }, /0:42 \/ 9:56 · muted/, "Unmute"],
    [{ sound: false, length_s: null }, /0:42 · no sound/, "Pause"]]) {
    const q = await cydPage({ "POST /api/m/cyd/state": Object.assign({}, STATUS, NEW), "POST /api/m/cyd/video-state": Object.assign({}, vs, extra) }, []);
    const c = card(q, "Video test");
    assert.match(text(c), want);
    assert.ok(btn(c, label));
  }
  const idle = await cydPage({ "POST /api/m/cyd/state": Object.assign({}, STATUS, NEW) }, []);
  assert.equal(btn(card(idle, "Video test"), "Pause").disabled, true);
});

const MODE_SCHEMA = { mode: { type: "choice", choices: ["mirror", "extend", "swap", "apps", "off"], names: ["Mirror", "Extend", "Swap", "Apps", "Off"], label: "Mode", group: "Display" } };

test("CYD page: the mode list has Apps", async () => {
  const p = await cydPage({ "POST /api/m/cyd/settings": { ok: true, values: { mode: "apps" }, schema: MODE_SCHEMA } }, []);
  assert.deepEqual(card(p, "Settings").find((e) => e.tagName === "SELECT").all((e) => e.tagName === "OPTION").map(text), ["Mirror", "Extend", "Swap", "Apps", "Off"]);
});

test("CYD page: Screens section shows each screen and posts its commands, closes confirm that unsaved work is lost", async () => {
  const posts = [];
  const p = await cydPage({}, posts);
  const c = card(p, "Screens"), t = text(c);
  assert.match(t, /Apps mode: On/);
  assert.match(t, /cp0: Terminal/);
  assert.match(t, /CYD: Notes/);
  assert.match(t, /Keyboard: cp0/);
  assert.match(t, /no move down/i);
  await btn(c, "Keyboard to the CYD").click(); await settle(10);
  assert.deepEqual(posts.find((x) => x[0] === "screens-keyboard")[1], { to: "cyd" });
  await btn(c, "Notes").click(); await settle(10);   // opening on the CYD asks nothing (the app list)
  assert.deepEqual(posts.find((x) => x[0] === "screens-open")[1], { id: "notes" });
  assert.ok(btn(c, "Calculator"));
  for (const [label, body, cmd] of [["Open cp0 app on the CYD", {}, "screens-move-up"], ["Close cp0 app", { which: "cp0" }, "screens-close"],
    ["Close CYD app", { which: "cyd" }, "screens-close"], ["Close both", { which: "both" }, "screens-close"]]) {
    const n = posts.filter((x) => x[0] === cmd).length;
    btn(c, label).click(); await settle(10);
    assert.match(text(dialog(p)), /unsaved|hadn't saved/i, label);
    assert.equal(posts.filter((x) => x[0] === cmd).length, n, "nothing before the confirm");
    await byText(dialog(p), "button", "Cancel").click(); await settle(10);
    assert.equal(posts.filter((x) => x[0] === cmd).length, n);
    btn(c, label).click(); await settle(10);
    await dialog(p).all((e) => e.tagName === "BUTTON").find((e) => text(e) !== "Cancel").click(); await settle(10);
    assert.deepEqual(posts.filter((x) => x[0] === cmd).at(-1)[1], body, label);
  }
});

test("CYD page: Screens section with Apps mode off, frozen, and the service's error", async () => {
  const off = await cydPage({ "POST /api/m/cyd/screens": Object.assign({}, SCREENS, { apps_mode: false, top: { app: null, id: null, frozen: false }, cp0: { app: null } }) }, []);
  const o = card(off, "Screens"), ot = text(o);
  assert.match(ot, /Apps mode: Off/);
  assert.match(ot, /CYD: Apps mode is off/);
  assert.equal(btn(o, "Notes").disabled, true);
  assert.equal(btn(o, "Close both").disabled, true);
  assert.equal(btn(o, "Open cp0 app on the CYD").disabled, true);
  const z = await cydPage({ "POST /api/m/cyd/screens": Object.assign({}, SCREENS, { top: { app: "Notes", id: "notes", frozen: true }, error: "cpzs-slot failed" }) }, []);
  assert.match(text(card(z, "Screens")), /CYD: frozen \(CYD not connected\)/);
  assert.match(text(card(z, "Screens")), /cpzs-slot failed/);
});

test("CYD page: Apps mode on and off through the mode setting (off goes back to Mirror)", async () => {
  const posts = [];
  const p = await cydPage({ "POST /api/m/cyd/screens": Object.assign({}, SCREENS, { apps_mode: false }) }, posts);
  await btn(card(p, "Screens"), "Turn Apps mode on").click(); await settle(10);
  assert.deepEqual(posts.find((x) => x[0] === "set")[1], { key: "mode", value: "apps" });
  const q = await cydPage({ "POST /api/m/cyd/state": Object.assign({}, STATUS, { mode: "apps" }) }, posts);
  await btn(card(q, "Screens"), "Turn Apps mode off").click(); await settle(10);
  assert.deepEqual(posts.filter((x) => x[0] === "set").at(-1)[1], { key: "mode", value: "mirror" });
});

test("CYD page: Diagnostics loads on Refresh only, shows resets, loops, drops, heap and the last crash", async () => {
  const posts = [];
  let ans = { ok: true, diag: { reset: "panic", reset_code: 4, boots: 12, uptime_s: 3725.4, max_loop_ms: 180, max_loop_tag: "wifi",
    recent_loop_ms: 9, recent_loop_tag: "draw", wifi_drops: 2, wifi_reason: "beacon timeout", heap_free: 81234, heap_min: 40960,
    crash: { task: "loopTask", pc: "0x400d1234", cause: "LoadProhibited", cause_code: 28, vaddr: "0x00000000", backtrace: [], corrupted: false } } };
  const p = await cydPage({ "POST /api/m/cyd/diag": (b) => { posts.push(["diag", b]); return ans; } }, posts);
  const c = card(p, "Diagnostics");
  assert.ok(c);
  assert.ok(!posts.some((x) => x[0] === "diag"), "not polled: only on Refresh");
  await byText(c, "button", "Refresh").click();
  await settle();
  const t = text(c);
  for (const s of ["panic (code 4)", "12", "1 h 2 m", "180 ms (wifi)", "2 (beacon timeout)", "79 KB free", "40 KB min", "LoadProhibited", "loopTask", "0x400d1234"])
    assert.ok(t.includes(s), s + " in " + t);
  ans = { status: 409, body: { err: "firmware older than 0.12.1" } };
  await byText(c, "button", "Refresh").click();
  await settle();
  assert.match(text(c), /firmware older than 0\.12\.1/);
  assert.ok(!/LoadProhibited/.test(text(c)));
  ans = { ok: true, diag: { boots: 3, wifi_drops: 0, heap_free: 81234, crash: { task: "loopTask" } } };   // partial: missing rows are left out
  await byText(c, "button", "Refresh").click();
  await settle();
  const u = text(c);
  assert.ok(!/undefined|NaN|null/.test(u), u);
  for (const s of ["Boots", "3", "Wi-Fi drops", "79 KB free"]) assert.ok(u.includes(s), s + " in " + u);
  for (const s of ["Last reset", "Uptime", "Longest loop", "min", "Last crash"]) assert.ok(!u.includes(s), s + " not in " + u);
});

// ---- Cast (a board with CAPS vnc) ----
const EVIL = "<img src=x onerror=alert(1)>";
const CAST = { state: "idle", why: "", reason: "", host: "", port: 0, name: "", w: 0, h: 0, saved_pw: false,
  saved: [{ host: "office-pc", port: 5901, name: "Office" }] };
const castSt = (c) => Object.assign({}, STATUS, { vnc: true, cast: Object.assign({}, CAST, c) });
const castCard = (p) => card(p, "Cast");
const vis = (c, t) => { const b = btn(c, t); return !!b && shown(b); };
const imgs = (root) => root.all((e) => e.tagName === "IMG");

test("CYD page: cast card hidden without vnc, shown with it", async () => {
  const p = await cydPage({}, []);
  assert.equal(castCard(p).hidden, true);
  const q = await cydPage({ "POST /api/m/cyd/state": castSt({}) }, []);
  const c = castCard(q);
  assert.equal(c.hidden, false);
  assert.match(text(c), /Show a PC or phone on the board over Wi-Fi \(VNC\)\. Touch is the mouse\./);
  assert.match(text(c), /On a Mac: switch on "VNC viewers may control screen with password" in Screen Sharing\./);
  assert.match(text(c), /Office/);   // saved sources show before any scan
  assert.match(text(c), /office-pc:5901/);
  assert.equal(vis(c, "Resume last"), false);   // no last source
  assert.equal(vis(c, "Stop"), false);
  assert.equal(vis(c, "Turn Wi-Fi on"), false);
  const pw = c.find((e) => e.tagName === "INPUT" && e.type === "password" && shown(e));
  assert.equal(pw.getAttribute("autocomplete"), "off");
  assert.equal(pw.getAttribute("maxlength"), "8");
});

test("CYD page: cast card renders names as text", async () => {
  const posts = [];
  const p = await cydPage({ "POST /api/m/cyd/state": castSt({ state: "failed", why: "protocol", reason: EVIL, host: EVIL, name: EVIL,
    saved: [{ host: "pc", port: 5900, name: EVIL }] }),
    "POST /api/m/cyd/cast-scan": { ok: true, at: NOW, network: { state: "connected", ssid: EVIL, ip: "192.0.2.40" },
      sources: [{ ip: "192.0.2.20", port: 5900, name: EVIL, host: EVIL }], saved: [] } }, posts);
  const c = castCard(p);
  await btn(c, "Scan").click();
  await settle(20);
  assert.deepEqual(posts.find(([a]) => a === "cast-scan")[1], { seconds: 3 });
  const t = text(c);
  assert.ok(t.includes("Board on " + EVIL + " · 192.0.2.40"), t);
  assert.ok(t.split(EVIL).length >= 5, t);   // network, state, reason, the source, the saved one: all as text
  assert.match(t, /192\.0\.2\.20:5900/);
  assert.deepEqual(imgs(p.doc.body), []);   // no element made from a name
});

test("CYD page: cast card says nothing undefined when the board leaves fields out", async () => {
  const p = await cydPage({ "POST /api/m/cyd/state": castSt({ state: "on", host: undefined, port: 0, saved: [{ port: 5900 }] }),
    "POST /api/m/cyd/cast-scan": { ok: true, at: NOW, network: { state: "connected" }, sources: [{ port: 5900 }], saved: [] } }, []);
  const c = castCard(p);
  await btn(c, "Scan").click(); await settle(20);
  assert.doesNotMatch(text(c), /undefined|null|NaN/);
  assert.match(text(c), /Board on Wi-Fi/);
});

test("CYD page: the cast scan's list goes when the board without vnc links", async () => {
  let s = castSt({});
  const p = await cydPage({ "POST /api/m/cyd/state": () => s,
    "POST /api/m/cyd/cast-scan": { ok: true, at: NOW, network: { state: "connected", ssid: "Site", ip: "10.0.0.2" }, sources: [{ ip: "10.0.0.9", port: 5900, name: "Stranger" }], saved: [] } }, []);
  await btn(castCard(p), "Scan").click(); await settle(20);
  assert.match(text(castCard(p)), /Stranger/);
  s = STATUS;
  p.timers.filter((x) => x.ms === 2000).pop().f(); await settle(40);
  s = castSt({});
  p.timers.filter((x) => x.ms === 2000).pop().f(); await settle(40);
  assert.doesNotMatch(text(castCard(p)), /Stranger/);
  assert.equal(shown(castCard(p).find((e) => e.tagName === "P" && text(e).startsWith("Board on"))), false);
});

test("CYD page: cast sends host, port, password, save and clears the password", async () => {
  const posts = [];
  let ans = { ok: true };
  const p = await cydPage({ "POST /api/m/cyd/state": castSt({}), "POST /api/m/cyd/cast-start": () => ans }, posts);
  const c = castCard(p);
  const input = (pred) => c.find((e) => e.tagName === "INPUT" && shown(e) && pred(e));
  const host = input((e) => e.type !== "password" && e.type !== "checkbox"), pw = input((e) => e.type === "password"), save = input((e) => e.type === "checkbox");
  const form = c.find((e) => e.tagName === "FORM"), go = () => form.dispatch("submit");
  host.value = "my-pc.local:1"; pw.value = "Se3ret!x"; save.checked = true;
  await go(); await settle(20);
  assert.deepEqual(posts.filter(([a]) => a === "cast-start").at(-1)[1], { host: "my-pc.local", port: 5901, password: "Se3ret!x", save: true });
  assert.equal(pw.value, "");
  ans = { status: 409, body: { err: "a cast is on: stop it first" } };
  host.value = "10.0.0.5:5905"; pw.value = "x"; save.checked = false;
  await go(); await settle(20);
  assert.deepEqual(posts.filter(([a]) => a === "cast-start").at(-1)[1], { host: "10.0.0.5", port: 5905, password: "x", save: false });
  assert.equal(pw.value, "");   // cleared on a failure too
  assert.match(text(c), /a cast is on/);
  assert.ok(!text(p.doc.body).includes("Se3ret"));
  host.value = "pc"; ans = { ok: true };
  await go(); await settle(20);
  assert.equal(posts.filter(([a]) => a === "cast-start").at(-1)[1].port, 5900);
  // a row's Cast never sends the typed password (rows can come from anyone's mDNS), nor Remember
  const row = c.find((e) => e.tagName === "TR" && text(e).includes("office-pc:5901"));
  pw.value = "Typed123"; save.checked = true;
  await btn(row, "Cast").click(); await settle(20);
  assert.deepEqual(posts.filter(([a]) => a === "cast-start").at(-1)[1], { host: "office-pc", port: 5901, password: "", save: false });
  // its Use puts it in the form; the form's Cast sends the password once
  await btn(row, "Use").click();
  assert.equal(host.value, "office-pc:5901");
  const n = posts.filter(([a]) => a === "cast-start").length;
  await go(); await settle(20);
  const sent = posts.filter(([a]) => a === "cast-start");
  assert.equal(sent.length, n + 1);
  assert.deepEqual(sent.at(-1)[1], { host: "office-pc", port: 5901, password: "Typed123", save: true });
  assert.equal(pw.value, "");
  // a bad port is caught here, the password still cleared, nothing sent
  for (const v of ["pc:", "pc:x", "pc:70000"]) {
    host.value = v; pw.value = "abc";
    await go(); await settle(20);
    assert.equal(posts.filter(([a]) => a === "cast-start").length, n + 1, v);
    assert.equal(pw.value, "", v);
    assert.match(text(c), /After the colon: a display/, v);
  }
});

test("CYD page: cast turn wifi on appears only for wifi_off and sets wifi_radio on", async () => {
  const posts = [];
  const p = await cydPage({ "POST /api/m/cyd/state": castSt({ state: "failed", why: "connect", reason: "no answer", host: "pc", port: 5900 }) }, posts);
  assert.equal(vis(castCard(p), "Turn Wi-Fi on"), false);
  const q = await cydPage({ "POST /api/m/cyd/state": castSt({ state: "failed", why: "wifi_off", host: "pc", port: 5900 }) }, posts);
  const c = castCard(q);
  assert.equal(vis(c, "Turn Wi-Fi on"), true);
  await btn(c, "Turn Wi-Fi on").click(); await settle(20);
  assert.deepEqual(posts.find(([a]) => a === "set")[1], { key: "wifi_radio", value: "on" });
  assert.equal(vis(c, "Resume last"), true);
  await btn(c, "Resume last").click(); await settle(20);
  assert.ok(posts.some(([a]) => a === "cast-resume"));
});

test("CYD page: cast stop shows only while connecting or on", async () => {
  for (const [state, shown_] of [["idle", false], ["connecting", true], ["on", true], ["failed", false]]) {
    const posts = [];
    const p = await cydPage({ "POST /api/m/cyd/state": castSt({ state, host: "pc", port: 5900, name: "Desk", w: 1920, h: 1080 }) }, posts);
    assert.equal(vis(castCard(p), "Stop"), shown_, state);
    if (shown_) { const b = btn(castCard(p), "Stop"); await b.click(); await settle(20); assert.ok(posts.some(([a]) => a === "cast-stop"), state); }
  }
});

// ---- Accept casts (CAPS vnc_listen: status.cast.accept not null) ----
const LISTEN = { accept: false, allowed: [{ addr: "10.0.0.9", name: EVIL }, { addr: "10.0.0.7", name: "" }] };

test("CYD page: accept casts shows only when the board can, and its switch sends cast-accept", async () => {
  const p = await cydPage({ "POST /api/m/cyd/state": castSt({}) }, []);
  assert.equal(shown(castCard(p).find((e) => e.tagName === "P" && text(e).includes("port 5500"))), false);
  const posts = [];
  const q = await cydPage({ "POST /api/m/cyd/state": castSt(LISTEN) }, posts);
  const c = castCard(q), t = text(c);
  assert.match(t, /Accept casts from PCs and phones/);
  assert.match(t, /port 5500/);
  assert.match(t, /a convenience, not a check of who it is/);
  const sw = c.all((e) => e.tagName === "INPUT" && e.type === "checkbox").at(-1);
  assert.equal(sw.checked, false);
  sw.checked = true;
  await sw.dispatch("change"); await settle(20);
  assert.deepEqual(posts.filter(([a]) => a === "cast-accept").at(-1)[1], { on: true });
});

test("CYD page: allowed devices render as text and forget one or all", async () => {
  const posts = [];
  const p = await cydPage({ "POST /api/m/cyd/state": castSt(LISTEN) }, posts);
  const c = castCard(p);
  const t = text(c);
  assert.ok(t.includes(EVIL), t);
  assert.match(t, /\(no desktop name\)/);
  assert.deepEqual(imgs(p.doc.body), []);
  const row = c.find((e) => e.tagName === "TR" && text(e).includes("10.0.0.7"));
  await btn(row, "Forget").click(); await settle(20);
  assert.deepEqual(posts.filter(([a]) => a === "cast-forget").at(-1)[1], { addr: "10.0.0.7", name: "" });
  assert.equal(vis(c, "Forget all"), true);
  const q = await cydPage({ "POST /api/m/cyd/state": castSt(Object.assign({}, LISTEN, { allowed: [] })) }, []);
  assert.match(text(castCard(q)), /No devices allowed always/);
  assert.equal(vis(castCard(q), "Forget all"), false);
});

test("CYD page: accept on but the board not listening says so", async () => {
  const note = (p) => castCard(p).find((e) => e.tagName === "P" && text(e).startsWith("The board isn't listening"));
  const p = await cydPage({ "POST /api/m/cyd/state": castSt(Object.assign({}, LISTEN, { accept: true, listening: false })) }, []);
  assert.equal(shown(note(p)), true);
  const q = await cydPage({ "POST /api/m/cyd/state": castSt(Object.assign({}, LISTEN, { accept: true, listening: true })) }, []);
  assert.equal(shown(note(q)), false);
});

test("CYD page: a cast asking shows who, as text, and the answers", async () => {
  const posts = [];
  const p = await cydPage({ "POST /api/m/cyd/state": castSt(Object.assign({}, LISTEN, { state: "asking", host: "10.0.0.5", name: EVIL, incoming: true })) }, posts);
  const c = castCard(p);
  assert.ok(text(c).includes(EVIL + " (10.0.0.5) asks to cast here"), text(c));
  assert.deepEqual(imgs(p.doc.body), []);
  assert.equal(vis(c, "Resume last"), false);   // an incoming cast is no source to resume
  for (const [label, answer] of [["Allow this time", "once"], ["Always allow", "always"], ["Deny", "deny"]]) {
    assert.equal(vis(c, label), true, label);
    await btn(c, label).click(); await settle(20);
    assert.deepEqual(posts.filter(([a]) => a === "cast-approve").at(-1)[1], { answer }, label);
  }
  const q = await cydPage({ "POST /api/m/cyd/state": castSt(LISTEN) }, []);
  assert.equal(vis(castCard(q), "Always allow"), false);   // nothing asking: no answers
});

test("CYD page: a cast asking for its VNC password sends it with the answer, once", async () => {
  const posts = [];
  const p = await cydPage({ "POST /api/m/cyd/state": castSt(Object.assign({}, LISTEN, { state: "asking", host: "10.0.0.5", name: "", incoming: true, needs_password: true })) }, posts);
  const c = castCard(p);
  assert.ok(text(c).includes("10.0.0.5 asks to cast here with its VNC password"), text(c));
  const pw = c.find((e) => e.tagName === "INPUT" && e.type === "password" && shown(e));
  const save = c.find((e) => e.tagName === "INPUT" && e.type === "checkbox" && shown(e));
  assert.ok(pw && save);
  assert.equal(pw.getAttribute("maxlength"), "8");
  pw.value = "s3cret"; save.checked = true;
  await btn(c, "Always allow").click(); await settle(20);
  assert.deepEqual(posts.filter(([a]) => a === "cast-approve").at(-1)[1], { answer: "always", password: "s3cret", save: true });
  assert.equal(pw.value, "");   // sent once
  assert.ok(!text(c).includes("s3cret"));
  pw.value = "x";
  await btn(c, "Deny").click(); await settle(20);
  assert.deepEqual(posts.filter(([a]) => a === "cast-approve").at(-1)[1], { answer: "deny" });   // a denial carries no password
  assert.equal(pw.value, "");
  await btn(c, "Allow this time").click(); await settle(20);   // empty: what was typed on the Cardputer
  assert.deepEqual(posts.filter(([a]) => a === "cast-approve").at(-1)[1], { answer: "once", password: "", save: true });
  const q = await cydPage({ "POST /api/m/cyd/state": castSt(Object.assign({}, LISTEN, { state: "asking", host: "10.0.0.5", name: "Desk", incoming: true })) }, []);
  const cq = castCard(q), first = cq.find((e) => e.tagName === "INPUT" && e.type === "password" && shown(e));
  assert.ok(cq.find((e) => e.tagName === "FORM").find((e) => e === first), "no password field with the answers");
});

test("CYD page: Board Wi-Fi off only when it is", async () => {
  for (const [net, words] of [[{ state: "off", ssid: "Site", radio: false }, "Board Wi-Fi off"], [{ state: "off", ssid: "Site", radio: true }, "Board not on Site"],
    [{ state: "off", ssid: "", radio: true }, "Board has no Wi-Fi network set"]]) {
    const p = await cydPage({ "POST /api/m/cyd/state": castSt({}), "POST /api/m/cyd/cast-scan": { ok: true, at: NOW, network: net, sources: [], saved: [] } }, []);
    await btn(castCard(p), "Scan").click(); await settle(20);
    assert.match(text(castCard(p)), new RegExp(words), words);
    if (words !== "Board Wi-Fi off") assert.doesNotMatch(text(castCard(p)), /Board Wi-Fi off/);
  }
});

test("CYD page: a row's cast that wants a password puts its address in the form", async () => {
  let s = castSt({});
  const p = await cydPage({ "POST /api/m/cyd/state": () => s }, []);
  const c = castCard(p);
  const host = c.find((e) => e.tagName === "INPUT" && e.type !== "password" && e.type !== "checkbox");
  await btn(c.find((e) => e.tagName === "TR" && text(e).includes("office-pc:5901")), "Cast").click(); await settle(20);
  s = castSt({ state: "failed", why: "password", reason: "This source needs its password", host: "office-pc", port: 5901 });
  p.timers.filter((x) => x.ms === 2000).pop().f(); await settle(40);
  assert.equal(host.value, "office-pc:5901");
});
