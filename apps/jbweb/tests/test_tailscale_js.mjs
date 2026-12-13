// The Tailscale page (module tailscale) in the fake DOM: each state, the login link and QR, the switches, peers with Ping,
// the exit node (offline peers refused), ask-first for log out / off / serve off, VLANs over Tailscale, and not installed.
// Run: node --test apps/jbweb/tests/test_tailscale_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { boot, settle, byText } from "./dom.mjs";

const text = (e) => (e.tagName === "#TEXT" ? e._text : e.all((x) => x.tagName === "#TEXT").map((x) => x._text).join(" ")).replace(/\s+/g, " ").trim();
const LONG = "tower-of-the-north-with-a-name-longer-than-23";
const ST = (o = {}) => Object.assign({
  installed: true, state: "Running", addr: "100.64.0.2", tailnet: "tail.ts.net", login_url: null, err: null, hostname: "cp0",
  exit_node: null, offer_exit: false, accept_routes: true, accept_dns: null, serve: true, dns_name: "cp0-2.tail.ts.net",
  peers: [{ name: LONG, addr: "100.64.0.5", online: true, exit_capable: true }, { name: "phone", addr: "100.64.0.9", online: false, exit_capable: true },
    { name: "laptop", addr: "100.64.0.7", online: true, exit_capable: false }],
  vlans_over_ts: true, routes: [{ profile: "mgmt", net: "10.20.0.0", mask: "255.255.255.0" }] }, o);

async function open(st, o = {}) {
  const posts = [], answers = {};
  let cur = st;
  const post = (name) => (b) => { posts.push([name, b]); return answers[name] ? answers[name](b) : name === "ping" ? { ms: 12, path: "direct", via: "192.0.2.7:41641" } : { ok: true }; };
  const routes = {
    "/api/status": Object.assign({ service: "up", host: "cp0" }, o.status || {}), "/api/session": { csrf: "tok" },
    "/api/modules": [{ id: "tailscale", title: "Tailscale", enabled: true, status: {}, ui: { blurb: "x", quick: true } }],
    "/api/m/tailscale/state": () => cur,
  };
  for (const n of ["login", "logout", "up", "down", "exit", "offer_exit", "accept_routes", "accept_dns", "serve", "ping", "vlans"]) routes["POST /api/m/tailscale/" + n] = post(n);
  const p = boot({ scripts: ["vendor/qrcodegen.js", "mod/tailscale.js"], routes });
  await settle();
  await p.go("#m/tailscale");
  await settle();
  return { p, page: p.doc.getElementById("page"), posts, answers, set: (s) => { cur = s; } };
}
const dialog = (p) => p.doc.body.find((e) => e.tagName === "DIALOG" && e.open);
const row = (page, title) => page.find((e) => /\bli\b/.test(e.attributes.class || "") && e.find((x) => x.attributes.class === "t" && text(x).startsWith(title)));
const answer = async (p, yes) => { const d = dialog(p); await byText(d, "button", yes ? d.find((b) => b.tagName === "BUTTON" && text(b) !== "Cancel").textContent : "Cancel").click(); await settle(); };

test("Running: state, address, tailnet, hostname, the switches and the peers", async () => {
  const { page, p } = await open(ST());
  const t = text(page);
  assert.match(t, /Connected/);
  assert.match(t, /100\.64\.0\.2/);
  assert.match(t, /tail\.ts\.net/);
  assert.match(t, /cp0/);
  assert.match(text(row(page, "Offer exit node")), /Off/);
  assert.match(text(row(page, "Accept routes")), /On/);
  assert.match(text(row(page, "Accept DNS")), /Unknown/);
  assert.match(text(row(page, "Serve jbweb")), /On/);
  assert.match(text(row(page, LONG)), /100\.64\.0\.5 · online · can be an exit node/);
  assert.match(text(row(page, "phone")), /offline/);
  assert.doesNotMatch(text(row(page, "laptop")), /exit node/);
  assert.ok(byText(page, "button", "Turn off") && byText(page, "button", "Log out"));
  assert.equal(byText(page, "button", "Log in"), undefined);
  assert.ok(p.timers.some((x) => x.ms === 4000), "polls");
});

test("NeedsLogin: Log in sends login; the URL shows as a link and a QR canvas", async () => {
  const w = await open(ST({ state: "NeedsLogin", addr: null, tailnet: null, peers: [], serve: false }));
  assert.match(text(w.page), /Needs login/);
  assert.equal(w.page.find((e) => e.tagName === "CANVAS"), undefined, "no QR before there is a URL");
  await byText(w.page, "button", "Log in").click();
  await settle();
  assert.deepEqual(w.posts[0][0], "login");
  w.set(ST({ state: "NeedsLogin", addr: null, tailnet: null, peers: [], login_url: "https://login.tailscale.com/a/abc123" }));
  await w.p.timers[w.p.timers.length - 1].f();
  await settle();
  const a = w.page.find((e) => e.tagName === "A" && e.href === "https://login.tailscale.com/a/abc123");
  assert.ok(a, "login link");
  const cv = w.page.find((e) => e.tagName === "CANVAS");
  assert.ok(cv, "QR canvas");
  assert.ok(cv.getContext().calls.some((c) => c[0] === "fillRect"), "QR drawn");
});

test("A login URL that isn't https is plain text: no link, no QR", async () => {
  const w = await open(ST({ state: "NeedsLogin", addr: null, tailnet: null, peers: [], login_url: "javascript:alert(1)" }));
  assert.match(text(w.page), /javascript:alert\(1\)/);
  assert.equal(w.page.find((e) => e.tagName === "A" && /javascript/.test(e.href)), undefined);
  assert.equal(w.page.find((e) => e.tagName === "CANVAS"), undefined);
});

test("Stopped: Turn on sends up, no question", async () => {
  const w = await open(ST({ state: "Stopped", peers: [] }));
  assert.match(text(w.page), /Stopped/);
  await byText(w.page, "button", "Turn on").click();
  await settle();
  assert.equal(dialog(w.p), undefined);
  assert.deepEqual(w.posts, [["up", {}]]);
});

test("Log out and Turn off ask first; Cancel sends nothing, the answer sends confirm", async () => {
  const w = await open(ST());
  byText(w.page, "button", "Log out").click();
  await settle();
  assert.match(text(dialog(w.p)), /^Log out of Tailscale\? This JumpBox leaves your tailnet until someone logs in again\./);
  await answer(w.p, false);
  assert.deepEqual(w.posts, []);
  byText(w.page, "button", "Log out").click();
  await settle();
  await answer(w.p, true);
  assert.deepEqual(w.posts, [["logout", { confirm: true }]]);
  byText(w.page, "button", "Turn off").click();
  await settle();
  assert.match(text(dialog(w.p)), /^Turn Tailscale off\? Remote access over Tailscale stops\./);
  await answer(w.p, true);
  assert.deepEqual(w.posts[1], ["down", { confirm: true }]);
});

test("Serve off through serve: the server's question is asked, then sent again with confirm", async () => {
  const w = await open(ST(), { status: { you: { zone: "tailscale", name: "Tailscale", via: null } } });
  w.answers.serve = (b) => (b.confirm ? { ok: true } : { status: 409, body: { err: "q", confirm: "Turn off Serve jbweb? You're on this page through it, so it stops loading." } });
  byText(row(w.page, "Serve jbweb"), "button", "Turn off").click();
  await settle();
  assert.match(text(dialog(w.p)), /Turn off Serve jbweb\? You're on this page through it/);
  await answer(w.p, true);
  assert.deepEqual(w.posts, [["serve", { on: false }], ["serve", { on: false, confirm: true }]]);
});

test("Switches send their verb with on", async () => {
  const w = await open(ST());
  await byText(row(w.page, "Offer exit node"), "button", "Turn on").click();
  await settle();
  await byText(row(w.page, "Accept routes"), "button", "Turn off").click();
  await settle();
  await byText(row(w.page, "Accept DNS"), "button", "Turn on").click();   // unknown: the button turns it on
  await settle();
  assert.deepEqual(w.posts, [["offer_exit", { on: true }], ["accept_routes", { on: false }], ["accept_dns", { on: true }]]);
});

test("Exit node: online exit-capable peers can be picked by address, an offline one is marked and refused", async () => {
  const w = await open(ST());
  const sel = w.page.find((e) => e.tagName === "SELECT" && e.attributes["aria-label"] === "Exit node");
  const opts = sel.children.map((o) => [o.attributes.value, text(o), o.disabled]);
  assert.deepEqual(opts, [["off", "Off", false], ["100.64.0.5", LONG, false], ["100.64.0.9", "phone (offline)", true]]);
  sel.value = "100.64.0.9";
  await sel.dispatch("change");
  await settle();
  assert.deepEqual(w.posts, []);
  assert.match(text(w.page), /phone is offline/);
  sel.value = "100.64.0.5";
  await sel.dispatch("change");
  await settle();
  assert.deepEqual(w.posts, [["exit", { peer: "100.64.0.5" }]]);
});

test("Exit node: the server's question is asked; Cancel puts the picker back, yes sends confirm", async () => {
  const w = await open(ST({ exit_node: "phone" }));
  const q = "Send this JumpBox's internet traffic through " + LONG + "? The LAN and hotspot stay reachable.";
  w.answers.exit = (b) => (b.confirm || b.peer === "off" ? { ok: true } : { status: 409, body: { err: q, confirm: q } });
  const sel = w.page.find((e) => e.tagName === "SELECT" && e.attributes["aria-label"] === "Exit node");
  assert.equal(sel.value, "100.64.0.9");   // the current one, by name from ts info, offline but still shown
  sel.value = "100.64.0.5";
  sel.dispatch("change");   // its handler waits for the answer
  await settle();
  assert.equal(text(dialog(w.p)).indexOf(q), 0);
  await answer(w.p, false);
  assert.equal(sel.value, "100.64.0.9");
  assert.deepEqual(w.posts, [["exit", { peer: "100.64.0.5" }]]);
  sel.value = "100.64.0.5";
  sel.dispatch("change");   // its handler waits for the answer
  await settle();
  await answer(w.p, true);
  assert.deepEqual(w.posts.slice(1), [["exit", { peer: "100.64.0.5" }], ["exit", { peer: "100.64.0.5", confirm: true }]]);
});

test("Serve jbweb: the MagicDNS name, else this JumpBox's name and the tailnet; never a fixed device name", async () => {
  assert.match(text(row((await open(ST())).page, "Serve jbweb")), /This page at https:\/\/cp0-2\.tail\.ts\.net/);
  const w = await open(ST({ dns_name: null, hostname: null, peers: [] }));
  assert.match(text(row(w.page, "Serve jbweb")), /https:\/\/<this JumpBox>\.tail\.ts\.net/);
  assert.doesNotMatch(text(w.page), /cp0/);
});

test("Ping a peer shows the result inline", async () => {
  const w = await open(ST());
  await byText(row(w.page, "laptop"), "button", "Ping").click();
  await settle();
  assert.deepEqual(w.posts, [["ping", { peer: "laptop" }]]);
  assert.match(text(row(w.page, "laptop")), /12 ms · direct · 192\.0\.2\.7:41641/);
  w.answers.ping = () => ({ status: 400, body: { err: "no such peer" } });
  await byText(row(w.page, "phone"), "button", "Ping").click();
  await settle();
  assert.match(text(row(w.page, "phone")), /no such peer/);
});

test("VLANs over Tailscale: the routes with full masks, and the switch", async () => {
  const w = await open(ST());
  const r = row(w.page, "VLANs over Tailscale");
  assert.match(text(w.page), /mgmt: 10\.20\.0\.0 mask 255\.255\.255\.0/);
  assert.doesNotMatch(text(w.page), /\/\d+\b/);
  await byText(r, "button", "Turn off").click();
  await settle();
  assert.deepEqual(w.posts, [["vlans", { on: false }]]);
});

test("Not installed: says so and gives the copyable install commands", async () => {
  const w = await open(ST({ installed: false, state: "missing", err: "tailscale not installed", peers: [], routes: [] }));
  const t = text(w.page);
  assert.match(t, /Tailscale isn't installed/);
  assert.ok(t.indexOf("curl -fsSL https://tailscale.com/install.sh | sh") < t.indexOf("sudo tailscale up"));
  assert.equal(byText(w.page, "button", "Log in"), undefined);
  const copies = w.page.all((e) => e.tagName === "BUTTON" && text(e) === "Copy");
  for (const c of copies) await c.click();
  assert.deepEqual(w.p.sandbox.copied, ["curl -fsSL https://tailscale.com/install.sh | sh", "sudo tailscale up"]);
});

test("A peer named like an Object property has no ping result until pinged", async () => {
  const w = await open(ST({ peers: [{ name: "constructor", addr: "100.64.0.5", online: true, exit_capable: false }] }));
  assert.doesNotMatch(text(row(w.page, "constructor")), /function/);
});

test("Peer names stay text", async () => {
  const w = await open(ST({ peers: [{ name: "<img src=x>", addr: "100.64.0.5", online: true, exit_capable: true }] }));
  assert.equal(w.page.all((e) => e.tagName === "IMG").length, 0);
});
