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
  for (const a of ["set", "scan", "monitor", "monitor-stop", "bench", "capture-delete", "firmware-update", "video", "video-stop", "video-pause", "video-mute", "video-volume",
    "screens-keyboard", "screens-close", "screens-open", "screens-move-up"]) {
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

const dialog = (p) => p.doc.body.find((e) => e.tagName === "DIALOG" && e.open);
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
