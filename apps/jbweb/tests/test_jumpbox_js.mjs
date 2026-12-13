// The JumpBox page's "cp0's Wi-Fi" card in the fake DOM: status and saved networks, add by scan with a masked password,
// the via select, forget confirm, the connect warning, busy states, and SSIDs staying text.
// Run: node --test apps/jbweb/tests/test_jumpbox_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { boot, settle, byText } from "./dom.mjs";

const text = (e) => (e.tagName === "#TEXT" ? e._text : e.all((x) => x.tagName === "#TEXT").map((x) => x._text).join(" ")).replace(/\s+/g, " ").trim();
const net = (ssid, via, signal, age, prio = 0, extra = {}) => Object.assign({ ssid, via, signal, age, prio, auto: true }, extra);
const WF = (o = {}) => Object.assign({
  state: "up", ssid: "Home", signal: 72, step: "idle", to: "", via: "", note: "No Tailscale: stayed on Home",
  nets: [net("Home", "-", 72, 5), net("Van", "Home", -1, 7300), net("Shed", "-", 40, -1)], ts: { state: "Running", addr: "100.64.0.2" } }, o);

async function open(o = {}) {
  const posts = [];
  let cur = WF(), answers = {};
  const aj = { wifi: { state: "idle", name: "", on: true, order_set: true, hotspot: "Pixel" }, bt: { state: "idle", name: "", on: true } };
  const post = (name, ans) => (b) => { posts.push([name, b]); return answers[name] ? answers[name](b) : ans; };
  const p = boot({ scripts: ["mod/jumpbox.js"], routes: Object.assign({
    "/api/status": { service: "up", host: "cp0" }, "/api/session": { csrf: "tok" },
    "/api/modules": [{ id: "jumpbox", title: "JumpBox", enabled: true, status: {} }],
    "/api/m/jumpbox/status": { service: "up", ap: 0, profiles: [], clients_list: [] },
    "POST /api/m/jumpbox/wifi-state": () => cur,
    "POST /api/m/jumpbox/wifi-scan": post("scan", { nets: [{ ssid: "Cafe <img src=x onerror=alert(1)>", signal: 55, secure: true }, { ssid: "Guest", signal: 80, secure: false }] }),
    "POST /api/m/jumpbox/wifi-add": post("add", { ok: true }),
    "POST /api/m/jumpbox/wifi-connect": post("connect", { ok: true }),
    "POST /api/m/jumpbox/wifi-forget": post("forget", { ok: true }),
    "POST /api/m/jumpbox/wifi-via": post("via", { ok: true }),
    "POST /api/m/jumpbox/radio": post("radio", { ok: true, note: "" }),
    "POST /api/m/jumpbox/wifi-order": post("order", { ok: true }),
    "POST /api/m/jumpbox/wifi-auto": post("auto", { ok: true }),
    "POST /api/m/jumpbox/autojoin": (b) => { if (b && Object.keys(b).length) posts.push(["autojoin", b]); if (answers.autojoin) return answers.autojoin(b); if (b && "wifi" in b) aj.wifi.on = b.wifi; return aj; },
  }, o) });
  await settle();
  await p.go("#m/jumpbox");
  await settle();
  const page = p.doc.getElementById("page");
  const card = page.find((e) => e.tagName === "SECTION" && e.find((x) => x.tagName === "H2" && text(x) === "cp0's Wi-Fi"));
  return { p, page, card, posts, answers, aj, set: (w) => { cur = w; }, reload: async () => { await p.timers[p.timers.length - 1].f(); await settle(); } };
}
const save = (card) => card.find((e) => e.tagName === "FORM").dispatch("submit");   // Save is the form's submit button
const dialog = (p) => p.doc.body.find((e) => e.tagName === "DIALOG" && e.open);
const rowOf = (card, ssid) => card.find((e) => /\bli\b/.test(e.attributes.class || "") && e.find((x) => x.tagName === "SPAN" && x.attributes.class === "t" && text(x).startsWith(ssid)));

test("Wi-Fi card: Tailscale Reachable says the login server is blocked here", async () => {
  const w = await open();
  const { card } = w;
  w.set(WF({ ts: { state: "Reachable", addr: "100.64.0.2" }, note: "Joined Public1 (Tailscale works; login server blocked)" }));
  await w.reload();
  assert.match(text(card), /Tailscale: Connected \(login server blocked here\)/);
  assert.match(text(card), /Joined Public1 \(Tailscale works; login server blocked\)/);
});

test("Wi-Fi card: status, Tailscale, last note and the saved networks", async () => {
  const { card, p } = await open();
  const t = text(card);
  assert.match(t, /Connected to Home · signal 72%/);
  assert.match(t, /Tailscale: Connected/);
  assert.match(t, /No Tailscale: stayed on Home/);
  assert.match(text(rowOf(card, "Home")), /Home \(connected\) 72% · used just now/);
  assert.match(text(rowOf(card, "Van")), /Van not in range · used 2 h ago · goes via Home/);
  assert.match(text(rowOf(card, "Shed")), /Shed 40% · never used/);
  assert.ok(p.timers.some((x) => x.ms === 4000), "polls");
  assert.equal(byText(rowOf(card, "Home"), "button", "Connect").disabled, true, "already on it");
});

test("Add: scan, tap a secured network, masked password with show/hide, save, then connect now via the current network", async () => {
  const w = await open();
  const { card, p, posts } = w;
  await byText(card, "button", "Scan for networks").click();
  await settle();
  assert.equal(card.all((e) => e.tagName === "IMG").length, 0, "an SSID is text, never markup");
  assert.match(text(card), /Cafe <img src=x onerror=alert\(1\)> 55% Secured/);
  assert.match(text(card), /Guest 80% Open/);
  await card.find((e) => e.tagName === "BUTTON" && text(e).startsWith("Cafe")).click();
  const pw = card.find((e) => e.tagName === "INPUT" && e.attributes.name === "psk");
  assert.equal(pw.type, "password");
  pw.value = "pass word 1";
  await byText(card, "button", "Show").click();
  assert.equal(pw.type, "text");
  await byText(card, "button", "Hide").click();
  assert.equal(pw.type, "password");
  w.set(WF({ nets: WF().nets.concat(net("Cafe <img src=x onerror=alert(1)>", "-", 55, -1)) }));
  await save(card);
  await settle();
  assert.deepEqual(posts.find((x) => x[0] === "add"), ["add", { ssid: "Cafe <img src=x onerror=alert(1)>", psk: "pass word 1" }]);
  assert.match(text(card), /Via Home keeps Tailscale reachable/);
  assert.match(text(card), /goes back to Home if Tailscale doesn't come up/);
  await byText(card, "button", "Connect now via Home").click();
  await settle();
  assert.deepEqual(posts.slice(-2), [["via", { ssid: "Cafe <img src=x onerror=alert(1)>", via: "Home" }], ["connect", { ssid: "Cafe <img src=x onerror=alert(1)>" }]]);
  assert.equal(card.find((e) => e.tagName === "INPUT" && e.attributes.name === "psk"), undefined);
});

test("Add: an open network has no password field; a hidden network is typed and the empty password is left out", async () => {
  const { card, posts } = await open();
  await byText(card, "button", "Scan for networks").click();
  await settle();
  await card.find((e) => e.tagName === "BUTTON" && text(e).startsWith("Guest")).click();
  assert.equal(card.find((e) => e.tagName === "INPUT" && e.attributes.name === "psk"), undefined);
  await save(card);
  await settle();
  assert.deepEqual(posts.find((x) => x[0] === "add"), ["add", { ssid: "Guest" }]);
  await byText(card, "button", "Other network…").click();
  card.find((e) => e.tagName === "INPUT" && e.attributes.name === "ssid").value = "Hidden One";
  await save(card);
  await settle();
  assert.deepEqual(posts.filter((x) => x[0] === "add")[1], ["add", { ssid: "Hidden One" }]);
});

test("Add: the server's complaint (a short password) shows inline and nothing is offered", async () => {
  const w = await open();
  w.answers.add = () => ({ status: 400, body: { err: "the password must be 8-63 characters (or empty for an open network)" } });
  await byText(w.card, "button", "Other network…").click();
  w.card.find((e) => e.tagName === "INPUT" && e.attributes.name === "ssid").value = "X";
  w.card.find((e) => e.tagName === "INPUT" && e.attributes.name === "psk").value = "short";
  await save(w.card);
  await settle();
  assert.match(text(w.card), /8-63 characters/);
  assert.doesNotMatch(text(w.card), /Connect now/);
});

test("Via select: lists the other saved networks and sends the change", async () => {
  const { card, posts } = await open();
  const sel = rowOf(card, "Shed").find((e) => e.tagName === "SELECT");
  assert.deepEqual(sel.children.map((o) => o.attributes.value), ["", "Home", "Van"]);
  assert.equal(rowOf(card, "Van").find((e) => e.tagName === "SELECT").value, "Home");
  sel.value = "Van";
  await sel.dispatch("change");
  await settle();
  assert.deepEqual(posts.pop(), ["via", { ssid: "Shed", via: "Van" }]);
  sel.value = "";
  await sel.dispatch("change");
  await settle();
  assert.deepEqual(posts.pop(), ["via", { ssid: "Shed", via: "" }]);
});

test("Forget: asks by name first; Cancel sends nothing", async () => {
  const { card, p, posts } = await open();
  const btn = byText(rowOf(card, "Shed"), "button", "Forget");
  btn.click();
  await settle();
  assert.match(text(dialog(p)), /Forget Shed\?/);
  await byText(dialog(p), "button", "Cancel").click();
  await settle();
  assert.equal(posts.length, 0);
  btn.click();
  await settle();
  await byText(dialog(p), "button", "Forget").click();
  await settle();
  assert.deepEqual(posts, [["forget", { ssid: "Shed" }]]);
});

test("Connect without a via over Tailscale warns first; with a via it doesn't", async () => {
  const { card, p, posts } = await open({ "/api/status": { service: "up", host: "cp0", you: { zone: "tailscale", name: "phone" } } });
  byText(rowOf(card, "Shed"), "button", "Connect").click();
  await settle();
  assert.match(text(dialog(p)), /jbweb may drop if Tailscale doesn't come up on Shed/);
  await byText(dialog(p), "button", "Cancel").click();
  await settle();
  assert.equal(posts.length, 0);
  byText(rowOf(card, "Shed"), "button", "Connect").click();
  await settle();
  await byText(dialog(p), "button", "Connect").click();
  await settle();
  assert.deepEqual(posts, [["connect", { ssid: "Shed" }]]);
  byText(rowOf(card, "Van"), "button", "Connect").click();   // has a via: no warning
  await settle();
  assert.equal(dialog(p), undefined);
  assert.equal(posts.length, 2);
});

test("Busy: the chain step shows, actions are disabled, and the server's busy error passes through", async () => {
  const w = await open();
  w.set(WF({ state: "connecting", step: "ts", to: "Van", via: "Home", note: "" }));
  await w.reload();
  assert.match(text(w.card), /On Home, waiting for Tailscale…/);
  for (const b of w.card.all((e) => e.tagName === "BUTTON" && ["Connect", "Forget"].includes(text(e)))) assert.equal(b.disabled, true, text(b));
  for (const s of w.card.all((e) => e.tagName === "SELECT")) assert.equal(s.disabled, true);
  assert.ok(w.p.timers.some((t) => t.ms === 1500), "polls faster while it runs");
  w.set(WF({ step: "target", to: "Van", via: "Home", state: "connecting" }));
  await w.reload();
  assert.match(text(w.card), /Joining Van, then waiting for Tailscale…/);
  w.set(WF({ step: "back", to: "Van", via: "Home", state: "connecting" }));
  await w.reload();
  assert.match(text(w.card), /Tailscale didn't come up on Van: going back to Home…/);
  w.set(WF());
  await w.reload();
  w.answers.connect = () => ({ status: 409, body: { err: "busy connecting: wait" } });
  byText(rowOf(w.card, "Shed"), "button", "Connect").click();
  await settle();
  assert.match(text(w.card), /busy connecting: wait/);
});

test("jumpboxd down: the card says so and offers no networks", async () => {
  const { card } = await open({ "POST /api/m/jumpbox/wifi-state": { status: 503, body: { err: "jumpboxd not running" } } });
  assert.match(text(card), /jumpboxd not running/);
  assert.equal(card.all((e) => e.tagName === "SELECT").length, 0);
});

test("Forget the network cp0 is on (or its via) over Tailscale adds the drop warning; another network doesn't", async () => {
  const { card, p } = await open({ "/api/status": { service: "up", host: "cp0", you: { zone: "tailscale", name: "phone" } } });
  for (const [ssid, warn] of [["Home", true], ["Shed", false]]) {
    byText(rowOf(card, ssid), "button", "Forget").click();
    await settle();
    assert.match(text(dialog(p)), new RegExp("Forget " + ssid + "\?"));
    assert.equal(/jbweb may drop/.test(text(dialog(p))), warn, ssid);
    await byText(dialog(p), "button", "Cancel").click();
    await settle();
  }
  const w = await open({ "/api/status": { service: "up", host: "cp0", you: { zone: "tailscale", name: "phone" } } });
  w.set(WF({ ssid: "Van", nets: [net("Home", "-", 72, 5), net("Van", "Home", 60, 5)] }));
  await w.reload();
  byText(rowOf(w.card, "Home"), "button", "Forget").click();   // Van, the network cp0 is on, goes via Home
  await settle();
  assert.match(text(dialog(w.p)), /jbweb may drop/);
});

test("Connect: a via that is no longer saved counts as no via", async () => {
  const w = await open({ "/api/status": { service: "up", host: "cp0", you: { zone: "tailscale", name: "phone" } } });
  w.set(WF({ nets: [net("Home", "-", 72, 5), net("Van", "Gone", 40, 5)] }));
  await w.reload();
  byText(rowOf(w.card, "Van"), "button", "Connect").click();
  await settle();
  assert.match(text(dialog(w.p)), /jbweb may drop if Tailscale doesn't come up on Van/);
});

test("Scan entries with control characters or bad UTF-8 are listed but can't be picked", async () => {
  const { card } = await open({ "POST /api/m/jumpbox/wifi-scan": { nets: [{ ssid: "Ok Net", signal: 50, secure: true }, { ssid: "bad�name", signal: 40, secure: true }, { ssid: "tab	name", signal: 30, secure: false }] } });
  await byText(card, "button", "Scan for networks").click();
  await settle();
  assert.match(text(card), /Ok Net 50% Secured/);
  assert.equal((text(card).match(/can't be added from here/g) || []).length, 2);
  assert.equal(card.all((e) => e.tagName === "BUTTON" && /name/.test(text(e))).length, 0);
});

// ---- Screen tabs editor ----
async function tabsPage({ saved = "", cyd = false, installed = cyd, edition = "public" } = {}) {   // "": jumpboxd's "-", unset
  const posts = [];
  let cur = saved ? saved.split(",") : [];
  const r = await open({
    "/api/status": { service: "up", host: "cp0", edition },
    "/api/modules": [{ id: "jumpbox", title: "JumpBox", enabled: true, status: {} }, { id: "cyd", title: "CYD screen", enabled: true, status: cyd ? { running: true } : { running: false, installed } }],
    "POST /api/m/jumpbox/tabs": (b) => { posts.push(b); if (b.tabs) cur = b.tabs; return { tabs: cur }; } });
  const card = r.page.find((e) => e.tagName === "SECTION" && e.find((x) => x.tagName === "H2" && text(x) === "Screen tabs"));
  const row = (label) => card.find((e) => /\bli\b/.test(e.attributes.class || "") && e.find((x) => x.tagName === "SPAN" && x.attributes.class === "t" && text(x) === label));
  const box = (label) => row(label).find((e) => e.tagName === "INPUT");
  const labels = () => card.all((e) => e.tagName === "SPAN" && e.attributes.class === "t").map(text);
  return Object.assign(r, { tcard: card, row, box, labels, tposts: posts });
}

test("Screen tabs: the saved order with show/hide; Connect and Settings fixed; CYD and Mesh only when present", async () => {
  const t = await tabsPage({ saved: "conn,wifi,status,settings" });
  assert.deepEqual(t.labels(), ["Connect", "Wi-Fi", "Status", "Settings", "Ports", "Tailscale", "Join", "VLANs"]);
  assert.deepEqual(["Connect", "Settings"].map((l) => [t.box(l).checked, t.box(l).disabled]), [[true, true], [true, true]]);
  assert.equal(t.box("Ports").checked, false);
  assert.ok(!t.labels().includes("CYD") && !t.labels().includes("Mesh"));
  t.box("Ports").checked = true;
  await t.box("Ports").dispatch("change");
  t.box("Status").checked = false;
  await t.box("Status").dispatch("change");
  await t.row("Ports").find((e) => e.getAttribute("aria-label") === "Move Ports up").click();
  assert.equal(t.row("Wi-Fi").find((e) => e.getAttribute("aria-label") === "Move Wi-Fi up").disabled, true, "nothing goes above Connect");
  await byText(t.tcard, "button", "Save tabs").click();
  await settle();
  assert.deepEqual(t.tposts.pop(), { tabs: ["conn", "wifi", "ports", "settings"] });
});

test("Screen tabs: unset shows every tab here, CYD when it runs and Mesh with the add-on; saved ids stay", async () => {
  let t = await tabsPage({ cyd: true, edition: "private" });
  assert.deepEqual(t.labels(), ["Connect", "Status", "Ports", "Wi-Fi", "Tailscale", "Join", "VLANs", "CYD", "Settings", "Mesh"]);
  assert.ok(t.labels().every((l) => t.box(l).checked));
  // hiding only CYD and Mesh sends the 8 built-ins, exact (jumpboxd keeps that list, the screen shows just those)
  t.box("CYD").checked = false;
  t.box("Mesh").checked = false;
  await t.box("CYD").dispatch("change");
  await t.box("Mesh").dispatch("change");
  await byText(t.tcard, "button", "Save tabs").click();
  await settle();
  assert.deepEqual(t.tposts.pop(), { tabs: ["conn", "status", "ports", "wifi", "ts", "join", "vlans", "settings"] });
  assert.deepEqual([t.box("CYD").checked, t.box("Mesh").checked, t.box("Settings").checked], [false, false, true]);
  assert.doesNotMatch(text(t.tcard), /every tab/);
  t = await tabsPage({ saved: "conn,cyd,mesh,settings" });
  assert.deepEqual(t.labels().slice(0, 4), ["Connect", "CYD", "Mesh", "Settings"]);
  // installed but not running right now (the screen's /run/cydscreen is there): CYD is listed, and an unset save keeps it
  t = await tabsPage({ installed: true });
  assert.deepEqual(t.labels(), ["Connect", "Status", "Ports", "Wi-Fi", "Tailscale", "Join", "VLANs", "CYD", "Settings"]);
  await byText(t.tcard, "button", "Save tabs").click();
  await settle();
  assert.deepEqual(t.tposts.pop(), { tabs: ["conn", "status", "ports", "wifi", "ts", "join", "vlans", "cyd", "settings"] });
});

test("Screen tabs: Connect and Settings are always on, even if a saved list lacks them", async () => {
  const t = await tabsPage({ saved: "wifi,status" });
  assert.deepEqual(["Connect", "Settings"].map((l) => [t.box(l).checked, t.box(l).disabled]), [[true, true], [true, true]]);
  await byText(t.tcard, "button", "Save tabs").click();
  await settle();
  const sent = t.tposts.pop().tabs;
  assert.ok(sent.includes("conn") && sent.includes("settings"), sent.join(","));
});

// ---- Wi-Fi radio switch and Preferred networks ----
const PN = (o = {}) => WF(Object.assign({ nets: [net("Home", "-", 72, 5, 30), net("Van", "Home", -1, 7300, 20), net("Shed", "-", 40, -1, 10), net("Pixel", "-", -1, 100, 0)] }, o));
const swOf = (card, label) => card.find((e) => e.tagName === "INPUT" && e.attributes.role === "switch" && e.getAttribute("aria-label") === label);
const names = (card) => card.all((e) => e.tagName === "SPAN" && e.attributes.class === "t" && /\bli\b/.test((e.parentNode.parentNode.attributes || {}).class || "")).map((e) => text(e).replace(/ \(connected\)$/, ""));
let pn = PN();   // what wifi-state answers in these tests
const withWifi = (o = {}) => { pn = PN(); return open(Object.assign({ "/api/m/jumpbox/status": { service: "up", ap: 0, profiles: [], clients_list: [], wifi_radio: 1 }, "POST /api/m/jumpbox/wifi-state": () => pn }, o)); };
const youWifi = { service: "up", host: "cp0", you: { zone: "wifi", name: "Wi-Fi" }, eth: { up: false } };

test("Radio: On by default; Off over Wi-Fi alone asks first, Cancel posts nothing, OK posts radio off", async () => {
  const w = await withWifi({ "/api/status": youWifi });
  const sw = swOf(w.card, "Wi-Fi");
  assert.equal(sw.checked, true);
  sw.checked = false;
  sw.dispatch("change");
  await settle();
  assert.match(text(dialog(w.p)), /You're connected over Wi-Fi: this page will stop working\. No other way in is up: the only way back is the Cardputer's screen\./);
  await byText(dialog(w.p), "button", "Cancel").click();
  await settle();
  assert.equal(w.posts.filter((x) => x[0] === "radio").length, 0);
  assert.equal(sw.checked, true, "back to on");
  sw.checked = false;
  sw.dispatch("change");
  await settle();
  const ok = byText(dialog(w.p), "button", "Turn Wi-Fi off");
  assert.match(ok.className, /danger/);
  await ok.click();
  await settle();
  assert.deepEqual(w.posts.filter((x) => x[0] === "radio"), [["radio", { radio: "wifi", on: false }]]);
});

test("Radio: no risk means no question; the note shows; off shows 'Wi-Fi is off' with Turn on and no list", async () => {
  const w = await withWifi({
    "/api/m/jumpbox/status": { service: "up", ap: 0, profiles: [], clients_list: [], wifi_radio: 0 } });
  assert.match(text(w.card), /Wi-Fi is off/);
  assert.equal(names(w.card).length, 0);
  assert.equal(swOf(w.card, "Wi-Fi").checked, false);
  await byText(w.card, "button", "Turn on").click();
  await settle();
  assert.deepEqual(w.posts.filter((x) => x[0] === "radio"), [["radio", { radio: "wifi", on: true }]]);
  const w2 = await withWifi();
  w2.answers.radio = () => ({ ok: true, note: "the hotspot is off too" });
  const sw = swOf(w2.card, "Wi-Fi");
  sw.checked = false;
  sw.dispatch("change");
  await settle();
  assert.equal(dialog(w2.p), undefined);
  assert.deepEqual(w2.posts.filter((x) => x[0] === "radio"), [["radio", { radio: "wifi", on: false }]]);
  assert.match(text(w2.p.doc.body), /the hotspot is off too/);
});

test("Preferred networks: rows in priority order, hotspot placed by Uplink order, via rows' Auto-join disabled", async () => {
  const w = await withWifi();
  assert.match(text(w.card), /Preferred networks/);
  assert.deepEqual(names(w.card), ["Home", "Van", "Shed", "Pixel"]);
  assert.equal(rowOf(w.card, "Pixel").all((e) => e.tagName === "BUTTON" && /^Move/.test(e.getAttribute("aria-label") || "")).length, 0);
  assert.match(text(rowOf(w.card, "Pixel")), /placed by Uplink order/);
  assert.equal(rowOf(w.card, "Home").find((e) => e.getAttribute("aria-label") === "Move Home up").disabled, true);
  assert.equal(swOf(w.card, "Auto-join Van").disabled, true);
  assert.match(text(rowOf(w.card, "Van")), /joins through Home: connect by hand/);
  assert.equal(swOf(w.card, "Auto-join Shed").disabled, false);
  assert.equal(swOf(w.card, "Auto-join Shed").checked, true);
  assert.doesNotMatch(text(w.card), /No order set/);
  w.aj.wifi.order_set = false;
  await w.reload();
  assert.match(text(w.card), /No order set: NetworkManager's own choice/);
});

test("Preferred networks: Move up saves the full list minus the hotspot at once; Auto-join and the master switch post", async () => {
  const w = await withWifi();
  await rowOf(w.card, "Van").find((e) => e.getAttribute("aria-label") === "Move Van up").click();
  await settle();
  assert.deepEqual(w.posts.filter((x) => x[0] === "order"), [["order", { ssids: ["Van", "Home", "Shed"] }]]);
  await rowOf(w.card, "Shed").find((e) => e.getAttribute("aria-label") === "Move Shed up").click();
  await settle();
  assert.deepEqual(w.posts.filter((x) => x[0] === "order")[1], ["order", { ssids: ["Home", "Shed", "Van"] }]);
  const sh = swOf(w.card, "Auto-join Shed");
  sh.checked = false;
  sh.dispatch("change");
  await settle();
  assert.deepEqual(w.posts.filter((x) => x[0] === "auto"), [["auto", { ssid: "Shed", on: false }]]);
  const m = swOf(w.card, "Auto-join preferred networks");
  m.checked = false;
  m.dispatch("change");
  await settle();
  assert.deepEqual(w.posts.filter((x) => x[0] === "autojoin").pop(), ["autojoin", { wifi: false }]);
});

test("Preferred networks: a refused order shows jbweb's words; the state line follows autojoin; SSIDs stay text", async () => {
  const w = await withWifi({ "POST /api/m/jumpbox/wifi-order": { status: 400, body: { err: "too many long network names to save at once" } } });
  await rowOf(w.card, "Van").find((e) => e.getAttribute("aria-label") === "Move Van up").click();
  await settle();
  assert.match(text(w.p.doc.body), /too many long network names to save at once/);
  const states = [[{ state: "joining", name: "Shed" }, "Joining Shed…"], [{ state: "waiting" }, "Waiting: the link is in use"], [{ state: "off" }, "Off"],
    [{ state: "no-order" }, "No order set: NetworkManager's own choice"], [{ state: "idle" }, "Idle"], [{ state: "radio-off" }, "Wi-Fi is off"]];
  for (const [s, t] of states) { Object.assign(w.aj.wifi, s); await w.reload(); assert.ok(text(w.card).includes(t), t); }
  pn = (PN({ nets: [net("<img src=x onerror=alert(1)>", "-", 50, 5, 5)] }));
  await w.reload();
  assert.equal(w.card.all((e) => e.tagName === "IMG").length, 0);
  assert.match(text(w.card), /<img src=x onerror=alert\(1\)>/);
});

test("A failed row switch (409) comes back: Auto-join is re-enabled and unchecked-back; so is the via select", async () => {
  const w = await withWifi();
  w.answers.auto = () => ({ status: 409, body: { err: "joins through Home: connect by hand" } });
  const sh = swOf(w.card, "Auto-join Shed");
  sh.checked = false;
  await sh.dispatch("change");
  await settle();
  const again = swOf(w.card, "Auto-join Shed");
  assert.deepEqual([again.checked, again.disabled], [true, false]);
  assert.match(text(w.p.doc.body), /connect by hand/);
  w.answers.via = () => ({ status: 409, body: { err: "busy connecting: wait" } });
  const sel = rowOf(w.card, "Shed").find((e) => e.tagName === "SELECT");
  sel.value = "Van";
  await sel.dispatch("change");
  await settle();
  const sel2 = rowOf(w.card, "Shed").find((e) => e.tagName === "SELECT");
  assert.deepEqual([sel2.value, sel2.disabled], ["", false]);
});

test("The order note shows only while auto-join can act (idle, joining, waiting), not for Off", async () => {
  const w = await withWifi();
  w.aj.wifi.order_set = false;
  for (const [s, note] of [["off", false], ["idle", true], ["joining", true], ["waiting", true]]) {
    w.aj.wifi.state = s; w.aj.wifi.name = "Shed"; await w.reload();
    assert.equal(/· No order set/.test(text(w.card)), note, s);
  }
});
