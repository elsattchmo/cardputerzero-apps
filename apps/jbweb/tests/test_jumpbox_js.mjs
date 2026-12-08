// The JumpBox page's "cp0's Wi-Fi" card in the fake DOM: status and saved networks, add by scan with a masked password,
// the via select, forget confirm, the connect warning, busy states, and SSIDs staying text.
// Run: node --test apps/jbweb/tests/test_jumpbox_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { boot, settle, byText } from "./dom.mjs";

const text = (e) => (e.tagName === "#TEXT" ? e._text : e.all((x) => x.tagName === "#TEXT").map((x) => x._text).join(" ")).replace(/\s+/g, " ").trim();
const net = (ssid, via, signal, age) => ({ ssid, via, signal, age });
const WF = (o = {}) => Object.assign({
  state: "up", ssid: "Home", signal: 72, step: "idle", to: "", via: "", note: "No Tailscale: stayed on Home",
  nets: [net("Home", "-", 72, 5), net("Van", "Home", -1, 7300), net("Shed", "-", 40, -1)], ts: { state: "Running", addr: "100.64.0.2" } }, o);

async function open(o = {}) {
  const posts = [];
  let cur = WF(), answers = {};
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
  }, o) });
  await settle();
  await p.go("#m/jumpbox");
  await settle();
  const page = p.doc.getElementById("page");
  const card = page.find((e) => e.tagName === "SECTION" && e.find((x) => x.tagName === "H2" && text(x) === "cp0's Wi-Fi"));
  return { p, page, card, posts, answers, set: (w) => { cur = w; }, reload: async () => { await p.timers[p.timers.length - 1].f(); await settle(); } };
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
