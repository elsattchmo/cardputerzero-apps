// The UI kit (jbw.ui), Home and a module page in a fake DOM. Run: node --test apps/jbweb/tests/test_ui_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { boot, settle, text, byText } from "./dom.mjs";

const STATUS = { service: "up", ap: 1, routing: 1, ssid: "JumpBox-B1B8", channel: 6, clients: 3, uplink: "wifi", internet: 1,
  tailscale: "on", battery: 82, version: "0.3.0", host: "cp0", eth: { up: true, speed: 100 }, you: { zone: "hotspot", name: "Hotspot", addr: "10.77.0.23" },
  net: { wifi: { state: "up", ssid: "Site Wi-Fi", addr: "198.51.100.24" }, ts: { state: "connected", addr: "100.64.0.2", tailnet: "example.ts.net" }, internet: true } };
const MODS = [{ id: "jumpbox", title: "JumpBox", enabled: true, status: { service: "up", ap: 1 } },
  { id: "shell", title: "Shell", enabled: true, status: { sessions: 1, max: 2, helper: true } },
  { id: "camera", title: "Camera", enabled: true, status: { state: "idle" } },
  { id: "screen", title: "Screen", enabled: false, status: null }];
const base = (extra = {}) => Object.assign({
  "/api/status": STATUS, "/api/session": { csrf: "tok" }, "/api/modules": MODS,
  "/api/live": { live: [{ id: "shell", title: "Web shell open", detail: "1 session", href: "#m/shell" }], idle: ["Camera", "Intercom"] },
  "/api/log": [{ ts: 1700000000, text: "Web shell opened from 100.64.0.4" }, { ts: 1699999000, text: "cp0-tune applied" }],
  "/api/system": { mem: { avail_mb: 214, total_mb: 414 } },
}, extra);

test("busy button: disabled with the busy label while it runs, then back, with a toast", async () => {
  const p = boot({ routes: base() });
  await settle();
  const { ui, h } = p.jbw;
  const row = h("div", { class: "btns" }), b = ui.btn("Open shell", "primary");
  row.append(b);
  p.doc.body.append(row);
  let finish;
  ui.action(b, () => new Promise((r) => { finish = r; }), { busy: "Connecting…", done: "Shell open" });
  const run = b.click();
  await settle();
  assert.equal(b.disabled, true);
  assert.equal(b.textContent, "Connecting…");
  assert.equal(b.getAttribute("aria-busy"), "true");
  assert.ok(b.classList.contains("busy"));
  await b.click();                                    // a second press while busy does nothing
  finish({ ok: true, j: {} });
  await run;
  assert.equal(b.disabled, false);
  assert.equal(b.textContent, "Open shell");
  assert.ok(!b.classList.contains("busy"));
  const toasts = p.doc.getElementById("toasts");
  assert.equal(text(toasts), "Shell open");
});

test("failed action: inline error after the button row, no toast, cleared on the next try", async () => {
  const p = boot({ routes: base() });
  await settle();
  const { ui, h } = p.jbw;
  const row = h("div", { class: "btns" }), b = ui.btn("Turn on");
  row.append(b);
  p.doc.body.append(row);
  let n = 0;
  ui.action(b, async () => (++n === 1 ? { ok: false, status: 409, j: { err: "busy" } } : { ok: true }), { done: "Done" });
  await b.click();
  const err = p.doc.body.find((e) => e.attributes.role === "alert" && e.className === "err");
  assert.equal(err.textContent, "busy");
  assert.equal(err.parentNode, p.doc.body);            // after the row, not inside it
  assert.equal(text(p.doc.getElementById("toasts")), "");
  await b.click();
  assert.equal(p.doc.body.find((e) => e.className === "err"), undefined);
  assert.equal(text(p.doc.getElementById("toasts")), "Done");
});

test("a throw is a failure too, and confirm can cancel", async () => {
  const p = boot({ routes: base() });
  await settle();
  const { ui, h } = p.jbw;
  const b = ui.btn("Reboot");
  p.doc.body.append(h("div", {}, b));
  let ran = 0;
  ui.action(b, async () => { ran++; throw new Error("boom"); }, { confirm: "Reboot cp0?", ok: "Reboot", danger: true });
  let run = b.click();
  await settle();
  const dlg = p.doc.body.find((e) => e.tagName === "DIALOG");
  assert.equal(text(dlg.find((e) => e.tagName === "P")), "Reboot cp0?");
  await byText(dlg, "button", "Cancel").click();
  await run;
  assert.equal(ran, 0);
  run = b.click();
  await settle();
  await byText(p.doc.body.find((e) => e.tagName === "DIALOG"), "button", "Reboot").click();
  await run;
  assert.equal(ran, 1);
  assert.equal(p.doc.body.find((e) => e.className === "err").textContent, "boom");
});

test("home renders the hotspot, live strip, tools with badges and recent from fake status", async () => {
  const p = boot({ routes: base() });
  await settle();
  const page = p.doc.getElementById("page");
  assert.equal(p.doc.getElementById("top").hidden, false);
  assert.equal(text(p.doc.getElementById("dev")), "cp0");
  assert.equal(text(p.doc.getElementById("via")), "via hotspot");
  assert.equal(text(p.doc.getElementById("battery")), "82%");
  assert.equal(text(p.doc.getElementById("ver")), "jbweb 0.3.0");
  const t = text(page);
  assert.match(t, /HotspotOn · 3JumpBox-B1B8/);   // Home's Connections card
  assert.match(t, /OutWi-Fi Site Wi-Fi → internet ok/);
  assert.match(t, /Web shell open · 1 session/);
  assert.match(t, /Camera and Intercom are idle: nothing streams until you start it\./);
  assert.match(t, /Web shell opened from 100\.64\.0\.4/);
  const tile = (name) => page.find((e) => e.className === "tool" && text(e).startsWith(name));
  assert.match(text(tile("Remote Control")), /Open/);   // Shell and Screen share one tile
  assert.match(text(tile("System")), /214 MB free/);
  assert.equal(tile("Screen"), undefined);             // off modules get no tile
  assert.equal(tile("Remote Control").href, "#m/remote");
  const nav = p.doc.getElementById("nav");
  // Home's cp0 replaced I/O (0.5.9); OnSite stands for Camera and Intercom; no add-on: four tabs
  assert.deepEqual(nav.all((e) => e.tagName === "A").map(text), ["Home", "OnSite", "Links", "More"]);
  assert.equal(nav.find((e) => e.getAttribute("aria-current")).textContent, "Home");
});

test("home: Turn off asks (clients on it), posts, shows busy, toasts, and re-reads the status", async () => {
  let off = 0;
  const routes = base({ "POST /api/m/jumpbox/off": () => { off++; routes["/api/status"] = Object.assign({}, STATUS, { ap: 0, routing: 0 }); return { ok: true }; } });
  const p = boot({ routes });
  await settle();
  const page = p.doc.getElementById("page");
  const b = byText(page, "button", "Turn hotspot off");
  b.click();
  await settle();
  const d = p.doc.body.find((e) => e.tagName === "DIALOG" && e.open);
  assert.match(text(d), /Turn the hotspot off\? 3 clients are on it\./);
  await byText(d, "button", "Turn off").click();
  await settle();
  assert.equal(off, 1);
  const post = p.calls.find((c) => c.path === "/api/m/jumpbox/off");
  assert.equal(post.opts.headers["X-JBW-CSRF"], "tok");
  assert.equal(text(p.doc.getElementById("toasts")), "Hotspot off");
  assert.match(text(page), /Off/);
  assert.ok(byText(page, "button", "Turn hotspot on"));
});

test("a module page uses the kit: reach runs with a busy button and shows the output", async () => {
  let polls = 0;
  const routes = base({ "POST /api/m/reach/run": { id: 7 },
    "POST /api/m/reach/get": () => (++polls < 2 ? { state: "running", out: "PING 10.20.0.1" } : { state: "done", out: "PING 10.20.0.1\n1 received" }) });
  const p = boot({ routes, scripts: ["mod/reach.js"] });
  await settle();
  await p.go("#m/reach");
  const page = p.doc.getElementById("page");
  assert.equal(text(page.find((e) => e.tagName === "H1")), "Reach");
  assert.ok(page.find((e) => e.tagName === "A" && e.getAttribute("aria-label") === "Back"));
  page.find((e) => e.tagName === "INPUT" && e.getAttribute("aria-label") === "IPv4 address").value = "10.20.0.1";
  const form = page.find((e) => e.tagName === "FORM"), run = byText(page, "button", "Run");
  const done = form.dispatch("submit");
  await settle(3);
  assert.equal(run.textContent, "Running…");
  assert.equal(run.disabled, true);
  for (let i = 0; i < 5; i++) { const t = p.timers.findIndex((x) => x.ms === 500); if (t >= 0) p.timers.splice(t, 1)[0].f(); await settle(); }
  await done;
  assert.equal(run.textContent, "Run");
  assert.match(text(page.find((e) => e.tagName === "PRE")), /1 received/);
  assert.equal(text(p.doc.getElementById("toasts")), "Done");
});

test("settings sheet: generic form from the definitions, only changed values are saved", async () => {
  let saved = null;
  const routes = base({ "/api/m/shell/settings": { defs: { idle_min: { type: "int", min: 1, max: 240, label: "Idle limit" } }, values: { idle_min: 30 } },
    "POST /api/m/shell/settings": (b) => { saved = b; return { ok: true }; } });
  const p = boot({ routes });
  await settle();
  p.jbw.ui.settingsSheet("shell", "Shell");
  await settle();
  const dlg = p.doc.body.find((e) => e.tagName === "DIALOG");
  assert.equal(dlg.open, true);
  const inp = dlg.find((e) => e.tagName === "INPUT");
  assert.equal(inp.value, 30);
  assert.match(text(dlg), /Idle limit \(1-240\)/);
  await dlg.find((e) => e.tagName === "FORM").dispatch("submit");
  assert.equal(saved, null);
  assert.match(text(p.doc.getElementById("toasts")), /Nothing changed/);
  inp.value = "45";
  await dlg.find((e) => e.tagName === "FORM").dispatch("submit");
  await settle();
  assert.deepEqual(saved, { idle_min: 45 });
});

test("every page renders on the kit with a back link and a title, even with the server saying no", async () => {
  const pages = { jumpbox: "mod/jumpbox.js", health: "mod/health.js", location: "mod/location.js", maint: "mod/maint.js",
    reach: "mod/reach.js", camera: "mod/camera.js", intercom: "mod/intercom.js", shell: "mod/shell.js",
    screen: "mod/screen.js", serial: "mod/serial.js", usbip: "mod/usbip.js", sched: "sched.js", log: "log.js", power: "power.js",
    system: "system.js", files: "files.js", firewall: "firewall.js", backups: "mod/backups.js",
    onsite: "mod/onsite.js", remote: "mod/remote.js", links: "mod/links.js" };
  const p = boot({ routes: base(), scripts: Object.values(pages).filter(Boolean) });
  await settle();
  for (const id of Object.keys(pages)) {
    await p.go(["sched", "log", "power", "system", "files", "firewall", "links"].includes(id) ? "#" + id : "#m/" + id);
    const page = p.doc.getElementById("page");
    assert.ok(page.find((e) => e.tagName === "H1"), id + ": a title");
    assert.ok(page.find((e) => e.tagName === "A" && e.getAttribute("aria-label") === "Back"), id + ": a back link");
    assert.equal(p.doc.getElementById("top").hidden, true, id + ": the device header is Home's");
  }
  await p.go("#more");
  await p.go("#links");
  assert.match(text(p.doc.getElementById("page")), /The Links module is off. Turn it on under Power./);   // a 404 from the module
  await p.go("#more");
  const more = text(p.doc.getElementById("page"));
  // every page of this line is one tap from More, whatever Home's Quick Launch holds
  for (const t of ["JumpBox & Reach", "OnSite", "Remote Control", "Files", "Firewall",
    "Bluetooth", "Schedule", "System & Power", "Power", "Appearance & Theme", "All tools"]) assert.ok(more.includes(t), "More lists " + t);
  assert.ok(!more.includes("Serial console"), "a module that is off is not listed");
  assert.equal(p.doc.getElementById("nav").find((e) => e.getAttribute("aria-current")).textContent, "More");
});

test("theme sheet: switches color theme, accent and density on documentElement", async () => {
  const p = boot({ routes: base() });
  await settle();
  const dlg = p.jbw.ui.themeSheet();
  assert.equal(dlg.open, true);
  const btn = (s) => dlg.find((e) => e.tagName === "BUTTON" && text(e).includes(s));
  await btn("Daylight").click();
  if (p.doc.documentElement) assert.equal(p.doc.documentElement.getAttribute("data-theme"), "daylight");
  await btn("Amber").click();
  if (p.doc.documentElement) assert.equal(p.doc.documentElement.getAttribute("data-accent"), "amber");
  await btn("Compact").click();
  if (p.doc.documentElement) assert.equal(p.doc.documentElement.getAttribute("data-density"), "compact");
  await btn("Reset defaults").click();
  if (p.doc.documentElement) assert.equal(p.doc.documentElement.getAttribute("data-theme"), null);
});

test("system page: a service row asks first, posts only its id, and re-reads the states", async () => {
  let posted = null, reads = 0;
  const rows = (st) => [{ id: "bluetooth", name: "Bluetooth", desc: "Bluetooth radio", state: st, units: [] },
    { id: "caddy", name: "Caddy", desc: "web server", state: "not installed", units: [] }];
  const routes = base({ "/api/scripts": [], "/api/services": () => rows(++reads > 1 ? "on" : "off"),
    "POST /api/services/set": (b) => { posted = b; return { ok: true, code: 0, out: "bluetooth.service: active" }; } });
  const p = boot({ routes, scripts: ["system.js"] });
  await settle();
  await p.go("#system");
  const page = p.doc.getElementById("page");
  const card = page.find((e) => e.tagName === "SECTION" && text(e).startsWith("Services"));
  assert.match(text(card), /Bluetooth.*off/);
  assert.equal(byText(card, "button", "Turn on").hidden, false);
  assert.equal(card.all((e) => e.tagName === "BUTTON" && !e.hidden).length, 1);   // not installed: no button
  const run = byText(card, "button", "Turn on").click();
  await settle();
  await byText(p.doc.body.find((e) => e.tagName === "DIALOG"), "button", "Turn on").click();
  await run;
  await settle();
  assert.deepEqual(posted, { id: "bluetooth", on: true, confirm: true });
  assert.equal(text(p.doc.getElementById("toasts")), "Bluetooth on");
  assert.ok(byText(card, "button", "Turn off"));
});

// an add-on module (jbweb-private): it declares its own UI, and every place its title shows says Private
const ADDON = { id: "addon", title: "Add-on", enabled: true, private: true, status: { badge: ["Meshed", "ok"], line: "AG1-Trailer04 · 2 peers" },
  ui: { nav: { label: "Add-on", icon: "link", order: 10 }, quick: true, blurb: "From an add-on", settings: "Its own settings", private: true } };

test("an add-on module with ui: a tab by its order, a Quick Launch tile with its own badge and line, More, all marked Private", async () => {
  const p = boot({ routes: base({ "/api/modules": [...MODS, ADDON] }) });
  await settle();
  const nav = p.doc.getElementById("nav");
  assert.deepEqual(nav.all((e) => e.tagName === "A").map(text), ["Home", "Add-onPrivate", "OnSite", "Links", "More"]);
  assert.ok(nav.find((e) => e.className === "tag-private"));
  const page = p.doc.getElementById("page");
  const tiles = page.all((e) => e.className === "tool");
  assert.match(text(tiles[0]), /^Add-onPrivateMeshed.*AG1-Trailer04 · 2 peers/);   // first: an add-on's quick entry leads the defaults
  assert.equal(tiles[0].href, "#m/addon");
  assert.equal(tiles.filter((e) => /^Add-on/.test(text(e))).length, 1);   // its quick entry covers it: no second tile
  await p.go("#more");
  const row = p.doc.getElementById("page").find((e) => e.tagName === "A" && e.href === "#m/addon");
  assert.match(text(row), /^Add-onPrivateFrom an add-on/);
});

test("a module's page script: static/mod/<id>.js, or the ui.script it names (an add-on's static/private/)", async () => {
  const p = boot({ routes: base({ "/api/modules": [...MODS, Object.assign({}, ADDON, { ui: Object.assign({}, ADDON.ui, { script: "private/addon.js" }) })] }) });
  await settle();
  for (const h of ["#m/addon", "#m/usbip"]) { p.go(h); await settle(); }   // not awaited: no script ever loads in the fake DOM
  assert.deepEqual(p.doc.head.all((e) => e.tagName === "SCRIPT").map((e) => e.src), ["/static/private/addon.js", "/static/mod/usbip.js"]);
});

test("a module without ui and without private: no tag anywhere (an empty /api/modules entry is the public case)", async () => {
  const p = boot({ routes: base() });
  await settle();
  assert.equal(p.doc.body.find((e) => e.className === "tag-private"), undefined);
  await p.go("#more");
  assert.equal(p.doc.body.find((e) => e.className === "tag-private"), undefined);
});

test("system page: a module with ui.settings gets a row that opens its settings, not just its page", async () => {
  const routes = base({ "/api/scripts": [], "/api/services": [], "/api/modules": [ADDON] });
  const p = boot({ routes, scripts: ["system.js"] });
  await settle();
  await p.go("#system");
  const row = p.doc.getElementById("page").find((e) => e.className && /\bli\b/.test(e.className) && text(e).startsWith("Add-on"));
  assert.match(text(row), /^Add-onPrivateIts own settings/);
  await row.click();
  assert.equal(p.sandbox.jbw.want, "addon:settings");
  assert.equal(p.sandbox.location.hash, "#m/addon");
});
// a module the battery saver paused stays visible, saying why, instead of vanishing
const SERIAL = { id: "serial", title: "Serial", enabled: true, status: { sessions: 0 } };
const paused = (m) => Object.assign({}, m, { enabled: false, status: { state: "paused" } });
const PAUSED = [...MODS.map((m) => (m.id === "screen" ? paused(m) : m)), paused(ADDON), paused(SERIAL)];

test("battery saver: a paused module keeps its tile, nav and More entry, marked Paused", async () => {
  const p = boot({ routes: base({ "/api/modules": PAUSED }) });
  await settle();
  const page = p.doc.getElementById("page");
  const tile = (name) => page.find((e) => e.className === "tool" && text(e).startsWith(name));
  assert.match(text(tile("Add-on")), /Paused \(battery\).*Paused by the battery saver/);
  assert.match(text(tile("Serial")), /Paused \(battery\).*Paused by the battery saver/);
  const nav = p.doc.getElementById("nav");
  assert.deepEqual(nav.all((e) => e.tagName === "A").map(text), ["Home", "Add-onPrivate", "OnSite", "Links", "More"]);
  await p.go("#more");
  assert.match(text(p.doc.getElementById("page")), /Screen.*Paused by the battery saver/);
});

test("battery saver: opening a paused module says why and links to Power, and asks it nothing", async () => {
  const p = boot({ routes: base({ "/api/modules": PAUSED }), scripts: ["mod/serial.js"] });
  await settle();
  await p.go("#m/serial");
  const page = p.doc.getElementById("page");
  assert.match(text(page), /Serial.*Paused by the battery saver/);
  assert.match(text(page), /comes back by itself/);
  assert.ok(page.find((e) => e.tagName === "A" && e.href === "#power"), "a link to Power");
  assert.ok(!p.calls.some((c) => c.path.startsWith("/api/m/serial/")), "the paused module is not asked anything");
});

test("battery saver: Resume anyway asks first, runs the paused module, and opens its page", async () => {
  let posted = null, mods = PAUSED;
  const routes = base({ "/api/modules": () => mods, "POST /api/power/resume": (b) => { posted = b; mods = [...MODS, SERIAL]; return { ok: true, id: b.id }; },
    "/api/m/serial/status": { sessions: [], logs: [], ports: [] } });
  const p = boot({ routes, scripts: ["mod/serial.js"] });
  await settle();
  await p.go("#m/serial");
  const page = p.doc.getElementById("page");
  const run = byText(page, "button", "Resume anyway").click();
  await settle();
  const dlg = p.doc.body.find((e) => e.tagName === "DIALOG");
  assert.match(text(dlg), /battery saver stays on.*stops again the next time/i);
  await byText(dlg, "button", "Resume").click();
  await run;
  await settle();
  assert.deepEqual(posted, { id: "serial" });
  assert.match(text(p.doc.getElementById("toasts")), /Serial resumed/);
  assert.ok(p.calls.some((c) => c.path === "/api/m/serial/status"), "its page runs now");
});

test("More and Home reach every tool of this line when its module is on: Serial, USB/IP, Backups, Health & GPS", async () => {
  const mods = [...MODS, ...["serial", "usbip", "backups", "health", "reach", "location"].map((id) => ({ id, title: id, enabled: true, status: {} }))];
  const p = boot({ routes: base({ "/api/modules": mods }) });
  await settle();
  const tiles = p.doc.getElementById("page").all((e) => e.className === "tool").map((e) => e.href);
  for (const h of ["#files", "#firewall", "#m/serial", "#m/usbip", "#m/backups", "#m/health", "#m/remote", "#m/onsite"])
    assert.ok(tiles.includes(h), "Home Quick Launch has " + h);
  await p.go("#more");
  const more = text(p.doc.getElementById("page"));
  for (const t of ["Serial console", "USB/IP", "Backups", "Health & GPS"]) assert.ok(more.includes(t), "More lists " + t);
  const links = p.doc.getElementById("page").all((e) => e.tagName === "A").map((e) => e.href);
  for (const h of ["#m/reach", "#m/location", "#m/shell", "#m/camera"]) assert.ok(links.includes(h), "All tools links " + h);
});

test("edition: the version reads '<v> private' in the header and System's apps when the add-on is installed, plain without", async () => {
  const sys = (edition) => ({ host: "cp0", mem: {}, cpu: {}, disk: {}, edition, version: "0.3.0",
    apps: [{ name: "jbweb", package: "jbweb", version: "0.3.0", state: "running" }, { name: "JumpBox", package: "jumpbox", version: "0.3.1", state: "running" }] });
  for (const [edition, want] of [["private", "0.3.0 private"], ["public", "0.3.0"], [undefined, "0.3.0"]]) {
    const p = boot({ routes: base({ "/api/status": Object.assign({}, STATUS, { edition }), "/api/system": sys(edition),
      "/api/scripts": [], "/api/services": [] }), scripts: ["system.js"] });
    await settle();
    assert.equal(text(p.doc.getElementById("ver")), "jbweb " + want, String(edition));
    await p.go("#system");
    await settle();
    const t = text(p.doc.getElementById("page"));
    assert.ok(t.includes("jbweb" + want), edition + ": " + t.slice(0, 300));   // the name cell, then the version cell
    assert.ok(t.includes("JumpBox0.3.1"), t.slice(0, 300));
  }
});

test("menu: Log out posts /api/logout, stops the open page and shows the login form", async () => {
  let out = false, posted = null;
  const p = boot({ routes: base({ "/api/status": () => (out ? { status: 401, body: { err: "login" } } : STATUS),
    "POST /api/logout": (b) => { posted = b; out = true; return { ok: true }; } }) });
  await settle();
  let stopped = false;
  p.jbw.page("x", () => () => { stopped = true; });
  await p.go("#m/x");
  await p.doc.getElementById("menu").click();
  const sheet = p.doc.body.find((e) => e.tagName === "DIALOG" && e.open);
  const items = sheet.all((e) => e.attributes && /\bli\b/.test(e.attributes.class || ""));
  assert.match(text(items[items.length - 1]), /^Log out/);
  await items[items.length - 1].click();
  await settle();
  const csrf = p.calls.find((c) => c.path === "/api/logout").opts.headers["X-JBW-CSRF"];
  assert.deepEqual([posted, csrf, stopped], [{}, "tok", true]);
  assert.equal(p.doc.getElementById("login").hidden, false);
  assert.equal(p.doc.getElementById("page").hidden, true);
});

// ---- Power page: Low-power mode and the CYD sleep rows (Task 8) ----
const CRIT = { values: { crit_enabled: true, crit_pct: "3" }, defs: {
  crit_enabled: { type: "bool", label: "Shut down when the battery is critical" }, crit_pct: { type: "choice", choices: ["2", "3", "5"], label: "Shut down at, %" } } };
async function powerPage(cyd, battery = null, critical = CRIT) {
  const posts = [];
  const mods = [{ id: "shell", title: "Shell", heavy: false, enabled: true }, { id: "cyd", title: "CYD", heavy: false, enabled: cyd }];
  const p = boot({ scripts: ["power.js", "devctl.js"], routes: base({
    "/api/power": { battery, critical, saver: { values: {}, active: false, defs: {} }, dials: null, dials_err: "x", dial_defs: {}, modules: mods },
    "POST /api/power/settings": (b) => { posts.push(["power", b]); return { ok: true }; },
    "/api/devctl": { lowpower: false },
    "POST /api/m/cyd/settings": { ok: true, values: { sleep_after: "60", battery_sleep_after: "30" }, schema: {
      sleep_after: { type: "choice", choices: ["0", "30", "60"], names: ["Never", "30 s", "1 min"], label: "x" },
      battery_sleep_after: { type: "choice", choices: ["0", "30", "60"], names: ["Never", "30 s", "1 min"], label: "y" } } },
    "POST /api/m/cyd/set": (b) => { posts.push(["cyd", b]); return { ok: true }; },
    "POST /api/devctl/lowpower": (b) => { posts.push(["lp", b]); return { ok: true }; } }) });
  await settle();
  await p.go("#power");
  await settle();
  return { p, posts, page: p.doc.getElementById("page") };
}
const rowSel = (page, label) => { const l = page.find((e) => e.tagName === "LABEL" && text(e).startsWith(label)); return l && page.find((e) => e.id === l.attributes.for); };

test("Power page: Low-power mode asks first; the CYD sleep rows save the key and value", async () => {
  const { p, posts, page } = await powerPage(true);
  const lp = rowSel(page, "Low-power mode");
  lp.checked = true;
  lp.dispatch("change");
  await settle();
  const dlg = p.doc.body.find((e) => e.tagName === "DIALOG" && e.open);
  assert.match(text(dlg), /Start low-power mode\?/);
  await byText(dlg, "button", "Start").click();
  await settle();
  assert.deepEqual(posts, [["lp", { on: true }]]);
  assert.ok(rowSel(page, "CYD sleep (plugged in)"));
  const bat = rowSel(page, "CYD sleep on battery");
  assert.equal(bat.value, "30");
  bat.value = "60";
  await bat.dispatch("change");
  await settle();
  assert.deepEqual(posts[1], ["cyd", { key: "battery_sleep_after", value: "60" }]);
});

test("Power page: no CYD rows while the CYD module is off", async () => {
  const { page, p } = await powerPage(false);
  assert.ok(rowSel(page, "Low-power mode"));
  assert.equal(rowSel(page, "CYD sleep (plugged in)"), undefined);
  assert.ok(!p.calls.some((c) => c.path === "/api/m/cyd/settings"));
});

test("Power page: critical-battery setting saves; the shut-down line shows only when armed and close", async () => {
  const bat = (pct, discharging = true) => ({ pct, discharging, current_ma: -300, runtime: { kind: "unknown" } });
  let { page, posts } = await powerPage(false, bat(5));
  const warn = (pg) => pg.find((e) => e.tagName === "P" && /will shut down at/.test(text(e)));
  assert.equal(text(warn(page)), "cp0 will shut down at 3% battery. Plug in the charger to keep it on.");
  assert.equal(rowSel(page, "Shut down when the battery is critical").checked, true);
  const sel = rowSel(page, "Shut down at, %");
  sel.value = "5";
  await sel.dispatch("change");
  await settle();
  assert.deepEqual(posts, [["power", { crit_pct: "5" }]]);
  assert.equal(warn((await powerPage(false, bat(6))).page), undefined);          // more than 2 % above
  assert.equal(warn((await powerPage(false, bat(4, false))).page), undefined);   // charging
  assert.equal(warn((await powerPage(false, bat(3), { values: { crit_enabled: false, crit_pct: "3" }, defs: CRIT.defs })).page), undefined);
});

// custom bottom tabs: Home first, More last, up to three of the user's choice between (store key ui.tabs)
const navOf = (p) => p.doc.getElementById("nav").all((e) => e.tagName === "A").map(text);
const tabsRoutes = (tabs, mods = MODS, posts = []) => base({ "/api/modules": mods, "/api/ui/tabs": () => ({ tabs: tabs.v }),
  "POST /api/ui/tabs": (b) => { posts.push(b); tabs.v = b.tabs; return { ok: true }; } });

test("custom tabs: unset keeps today's bar; a saved list goes between Home and More; hidden or surplus ids drop", async () => {
  const tabs = { v: null };
  let p = boot({ routes: tabsRoutes(tabs) });
  await settle();
  assert.deepEqual(navOf(p), ["Home", "OnSite", "Links", "More"]);
  tabs.v = ["bluetooth", "jumpbox"];
  p = boot({ routes: tabsRoutes(tabs) });
  await settle();
  assert.deepEqual(navOf(p), ["Home", "Bluetooth", "JumpBox", "More"]);
  tabs.v = ["jumpbox", "screen", "bluetooth"];   // Screen is off: gone
  p = boot({ routes: tabsRoutes(tabs) });
  await settle();
  assert.deepEqual(navOf(p), ["Home", "JumpBox", "Bluetooth", "More"]);
  tabs.v = ["links", "onsite", "shell", "jumpbox", "bluetooth"];   // written directly: only three show
  p = boot({ routes: tabsRoutes(tabs) });
  await settle();
  assert.deepEqual(navOf(p), ["Home", "Links", "OnSite", "Shell", "More"]);
});

test("custom tabs: the Tabs sheet refuses a 4th switch, Save posts the order with Up applied, Reset posts null", async () => {
  const tabs = { v: null }, posts = [];
  const p = boot({ routes: tabsRoutes(tabs, MODS, posts) });
  await settle();
  const dlg = () => p.doc.body.all((e) => e.tagName === "DIALOG").find((d) => d.getAttribute("aria-label") === "Tabs");
  const openTabs = async () => {
    await p.doc.getElementById("menu").click();
    await p.doc.body.find((e) => e.tagName === "DIALOG").find((e) => /^TabsChoose/.test(text(e)) && e.listeners.click).click();
  };
  await openTabs();
  assert.ok(dlg());
  const row = (label) => dlg().find((e) => e.className === "row" && text(e).startsWith(label));
  const sw = (label) => row(label).find((e) => e.tagName === "INPUT");
  assert.deepEqual([sw("OnSite").checked, sw("Links").checked, sw("JumpBox").checked], [true, true, false]);
  sw("JumpBox").checked = true; await sw("JumpBox").dispatch("change");   // the third: fine
  assert.equal(sw("JumpBox").checked, true);
  sw("Bluetooth").checked = true; await sw("Bluetooth").dispatch("change");   // the fourth: refused
  assert.equal(sw("Bluetooth").checked, false);
  assert.match(text(p.doc.getElementById("toasts")), /Five tabs fit a phone: turn one off first/);
  await byText(row("Links"), "button", "Up").click();   // Links above OnSite
  await byText(dlg(), "button", "Save").click();
  await settle();
  assert.deepEqual(posts, [{ tabs: ["links", "onsite", "jumpbox"] }]);
  assert.deepEqual(navOf(p), ["Home", "Links", "OnSite", "JumpBox", "More"]);
  await openTabs();
  await byText(dlg(), "button", "Reset").click();
  await settle();
  assert.deepEqual(posts[1], { tabs: null });
  assert.deepEqual(navOf(p), ["Home", "OnSite", "Links", "More"]);
});

test("custom tabs: a stale stored id (module off) is not counted by the sheet and Save drops it; duplicates show once", async () => {
  const tabs = { v: ["screen", "links", "links", "jumpbox"] }, posts = [];   // Screen is off
  const p = boot({ routes: tabsRoutes(tabs, MODS, posts) });
  await settle();
  assert.deepEqual(navOf(p), ["Home", "Links", "JumpBox", "More"]);
  await p.doc.getElementById("menu").click();
  await p.doc.body.find((e) => e.tagName === "DIALOG").find((e) => /^TabsChoose/.test(text(e)) && e.listeners.click).click();
  const dlg = p.doc.body.all((e) => e.tagName === "DIALOG").find((d) => d.getAttribute("aria-label") === "Tabs");
  const sw = (l) => dlg.find((e) => e.className === "row" && text(e).startsWith(l)).find((e) => e.tagName === "INPUT");
  sw("OnSite").checked = true; await sw("OnSite").dispatch("change");   // the third: allowed, Screen does not count
  assert.equal(sw("OnSite").checked, true);
  await byText(dlg, "button", "Save").click();
  await settle();
  assert.deepEqual(posts, [{ tabs: ["links", "jumpbox", "onsite"] }]);
});
