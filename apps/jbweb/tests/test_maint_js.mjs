// The Maintenance page's Updates card in the fake DOM: the state line for each check result, one row per offer, Install
// posts {pkg} (jumpbox warns first, the password again on a 403, update off explains), the add-on token row (never filled
// from status, cleared after Set, Remove posts null), the add-on source row, following an install until it ends, and polling
// that pauses while the page is hidden. Run: node --test apps/jbweb/tests/test_maint_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { boot, settle, text, byText } from "./dom.mjs";

const T0 = Date.UTC(2026, 11, 8, 8, 12) / 1000;
const hm = (s) => { const d = new Date(s * 1000), p = (n) => String(n).padStart(2, "0"); return p(d.getHours()) + ":" + p(d.getMinutes()); };
const OFFERS = [
  { pkg: "jumpbox", current: "0.4.0", new: "0.4.1", changes: "Faster hotspot start", note: null, pkgs: ["jumpbox"] },
  { pkg: "cydscreen", current: "0.20.1", new: "0.21.0", changes: "New status screen", note: null, pkgs: ["cydscreen"] },
  { pkg: "terminal", current: "0.1.1", new: "0.2.0", changes: "Copy and paste", note: "no checksums: not offered", pkgs: [] },
];
const upd = (o = {}) => Object.assign({ state: "ok", error: null, reset: null, checked_at: T0, checking: false, offers: OFFERS,
  token: { set: false, expires: null }, addons_repo: "example-owner/example-addons" }, o);

function page({ updates = upd(), enabled = true, elevated = true, busyCheck = false } = {}) {
  const posts = [];
  let reads = 0;
  let st = { update_enabled: enabled, log: "Setting up jumpbox (0.4.1) ...\ndone", updates };
  let elev = elevated;
  const needElev = () => ({ status: 403, body: { err: "Enter the web password again first." } });
  const p = boot({ routes: {
    "/api/status": { service: "up", host: "cp0" }, "/api/session": { csrf: "tok" },
    "/api/modules": [{ id: "maint", title: "Maintenance", enabled: true, status: null }],
    "/api/m/maint/status": () => { reads++; return st; },
    "POST /api/reauth": (b) => { posts.push(["reauth", b]); if (b.password !== "right") return { status: 403, body: { err: "wrong password" } }; elev = true; return { ok: true }; },
    "POST /api/m/maint/update_check": (b) => { posts.push(["check", b]);
      if (busyCheck) return { status: 429, body: { err: "checked less than a minute ago, try again in 30 s" } };
      st = Object.assign({}, st, { updates: upd({ checked_at: T0 + 600 }) }); return { ok: true, updates: st.updates }; },
    "POST /api/m/maint/update_install": (b) => { posts.push(["install", b]); return elev ? { ok: true, unit: "jbweb-update@set-1.service" } : needElev(); },
    "POST /api/m/maint/update_token": (b) => { posts.push(["token", b]); if (!elev) return needElev();
      const token = b.token ? { set: true, expires: "2027-03-01 00:00:00 UTC" } : { set: false, expires: null };
      st = Object.assign({}, st, { updates: Object.assign({}, st.updates, { token }) });
      return { ok: true, token }; },
    "POST /api/m/maint/update_source": (b) => { posts.push(["source", b]); if (!elev) return needElev();
      if (!/^[\w.-]+\/[\w.-]+$/.test(b.repo)) return { status: 400, body: { err: "owner/name of letters, digits, . _ -" } };
      st = Object.assign({}, st, { updates: Object.assign({}, st.updates, { addons_repo: b.repo }) });
      return { ok: true, addons_repo: b.repo }; },
  }, scripts: ["mod/maint.js"] });
  p.set = (o) => { st = Object.assign({}, st, o); };
  p.reads = () => reads;
  return { p, posts };
}
async function open(o) {
  const r = page(o);
  await settle();
  await r.p.go("#m/maint");
  await settle(40);
  return r;
}
const pg = (p) => p.doc.getElementById("page");
const card = (p, title) => pg(p).find((e) => e.tagName === "SECTION" && e.find((x) => x.tagName === "H2" && text(x) === title));
const rows = (p) => card(p, "Updates").all((e) => /(^|\s)upd(\s|$)/.test(e.className));
const line = (p) => text(card(p, "Updates").find((e) => e.getAttribute("role") === "status"));
const dialog = (p) => p.doc.body.all((e) => e.tagName === "DIALOG" && e.open).at(-1);   // the top one
const tokIn = (p) => card(p, "Updates").find((e) => e.getAttribute("aria-label") === "add-on token");

test("Updates: the state line and one row per offer, Install only where nothing stops it", async () => {
  const { p } = await open();
  assert.equal(line(p), "Checked " + hm(T0) + " · 2 updates");
  const rs = rows(p);
  assert.equal(rs.length, 3);
  assert.match(text(rs[0]), /^jumpbox 0\.4\.0 → 0\.4\.1Faster hotspot start/);
  assert.match(text(rs[1]), /^cydscreen 0\.20\.1 → 0\.21\.0New status screen/);
  assert.match(text(rs[2]), /^terminal 0\.1\.1 → 0\.2\.0Copy and pasteNo checksums: not offered/);
  assert.ok(byText(rs[0], "button", "Install") && byText(rs[1], "button", "Install"));
  assert.equal(rs[2].find((e) => e.tagName === "BUTTON"), undefined, "a row with a note has no Install");
});

test("Updates: the state line for every check result", async () => {
  const cases = [
    [upd({ checking: true }), "Checking…"],
    [upd({ state: null, checked_at: null, offers: [] }), "Not checked yet"],
    [upd({ offers: [] }), "Checked " + hm(T0) + " · up to date"],
    [upd({ offers: [OFFERS[2]] }), "Checked " + hm(T0) + " · nothing to install"],
    [upd({ offers: [OFFERS[1]] }), "Checked " + hm(T0) + " · 1 update"],
    [upd({ state: "offline", error: "no internet" }), "Offline"],
    [upd({ state: "rate_limited", reset: T0 + 3180 }), "GitHub rate limit, try after " + hm(T0 + 3180)],
    [upd({ state: "rate_limited", reset: null }), "GitHub rate limit, try again later"],
    [upd({ state: "token_rejected" }), "Token rejected or expired"],
    [upd({ state: "error", error: "release list unreadable" }), "Check failed: release list unreadable"],
    [upd({ state: "error", error: "check failed" }), "Check failed"],
  ];
  for (const [u, want] of cases) {
    const { p } = await open({ updates: u });
    assert.equal(line(p), want);
  }
  // a failed check keeps the last offers on screen
  const { p } = await open({ updates: upd({ state: "offline" }) });
  assert.equal(rows(p).length, 3);
});

test("Updates: Check now posts and redraws from the reply", async () => {
  const { p, posts } = await open();
  await byText(card(p, "Updates"), "button", "Check now").click();
  await settle();
  assert.deepEqual(posts, [["check", {}]]);
  assert.equal(line(p), "Checked " + hm(T0 + 600) + " · 2 updates");
});

test("Updates: Install posts {pkg}, then says installing and shows the log tail", async () => {
  const { p, posts } = await open();
  byText(rows(p)[1], "button", "Install").click();
  await settle();
  assert.equal(dialog(p), undefined, "no hotspot warning for cydscreen");
  assert.deepEqual(posts, [["install", { pkg: "cydscreen" }]]);
  await settle(40);
  const c = card(p, "Updates");
  assert.match(text(rows(p)[1]), /Installing…/);
  assert.match(text(c), /Setting up jumpbox \(0\.4\.1\) \.\.\.\s*done/);
  assert.ok(p.timers.some((x) => x.ms === 5000), "follows the log");
});

test("Updates: jumpbox (or a set holding it) warns about the hotspot first", async () => {
  const set = { pkg: "jbweb", current: "0.9.0", new: "0.10.0", changes: "Updates", note: null, pkgs: ["jumpbox", "jbweb"] };
  const { p, posts } = await open({ updates: upd({ offers: [OFFERS[0], set] }) });
  for (const [i, pkg] of [[0, "jumpbox"], [1, "jbweb"]]) {
    byText(rows(p)[i], "button", "Install").click();
    await settle();
    const d = dialog(p);
    assert.match(text(d), /The hotspot restarts; you may need to reconnect/);
    assert.ok(!posts.some((x) => x[0] === "install" && x[1].pkg === pkg), "nothing before the yes");
    await byText(d, "button", "Install").click();
    await settle();
    assert.deepEqual(posts.at(-1), ["install", { pkg }]);
  }
  // Cancel sends nothing
  const n = posts.length;
  byText(rows(p)[0], "button", "Install").click();
  await settle();
  await byText(dialog(p), "button", "Cancel").click();
  await settle();
  assert.equal(posts.length, n);
});

test("Updates: a 403 asks for the password again, then installs", async () => {
  const { p, posts } = await open({ elevated: false });
  byText(rows(p)[1], "button", "Install").click();
  await settle();
  const d = dialog(p);
  assert.ok(d, "the password sheet");
  const inp = d.find((e) => e.tagName === "INPUT");
  assert.equal(inp.type, "password");
  inp.value = "wrong";
  await d.find((e) => e.tagName === "FORM").dispatch("submit");
  await settle();
  assert.match(text(d), /wrong password/);
  assert.equal(dialog(p), d, "stays open on a wrong password");
  assert.equal(inp.value, "");
  inp.value = "right";
  await d.find((e) => e.tagName === "FORM").dispatch("submit");
  await settle(40);
  assert.equal(dialog(p), undefined);
  assert.deepEqual(posts, [["install", { pkg: "cydscreen" }], ["reauth", { password: "wrong" }], ["reauth", { password: "right" }],
    ["install", { pkg: "cydscreen" }]]);
  assert.match(text(rows(p)[1]), /Installing…/);
});

test("Updates: closing the password sheet installs nothing", async () => {
  const { p, posts } = await open({ elevated: false });
  byText(rows(p)[1], "button", "Install").click();
  await settle();
  dialog(p).close();
  await settle();
  assert.deepEqual(posts, [["install", { pkg: "cydscreen" }]]);
});

test("Updates: with app updates off, Install explains and posts nothing", async () => {
  const { p, posts } = await open({ enabled: false });
  await byText(rows(p)[1], "button", "Install").click();
  await settle();
  assert.deepEqual(posts, []);
  assert.match(text(card(p, "Updates")), /Turn on “Allow app updates” under App update first/);
});

test("Updates: the add-on token is never filled from status, cleared after Set; Remove posts null", async () => {
  const { p, posts } = await open({ updates: upd({ token: { set: true, expires: "2027-03-01 00:00:00 UTC", value: "github_pat_x" } }) });
  const c = card(p, "Updates");
  assert.match(text(c), /Add-on token: set, ends 2027-03-01/);
  assert.equal(tokIn(p).type, "password");
  assert.equal(tokIn(p).value, "");
  assert.ok(!JSON.stringify(text(pg(p))).includes("github_pat"));
  byText(c, "button", "Remove").click();
  await settle();
  await byText(dialog(p), "button", "Remove").click();
  await settle();
  assert.deepEqual(posts, [["token", { token: null }]]);
  assert.match(text(c), /Add-on token: not set/);
  assert.equal(byText(c, "button", "Remove").hidden, true);
  tokIn(p).value = "  secret-token-1  ";
  await c.find((e) => e.tagName === "FORM" && e.contains(tokIn(p))).dispatch("submit");
  await settle();
  assert.deepEqual(posts.at(-1), ["token", { token: "secret-token-1" }]);
  assert.equal(tokIn(p).value, "");
  assert.match(text(c), /Add-on token: set, ends 2027-03-01/);
  assert.ok(p.timers.some((x) => x.ms === 4000), "re-reads the status after the background recheck");
});

test("Updates: the token Set asks for the password again on a 403", async () => {
  const { p, posts } = await open({ elevated: false });
  tokIn(p).value = "secret-token-2";
  const c = card(p, "Updates");
  c.find((e) => e.tagName === "FORM" && e.contains(tokIn(p))).dispatch("submit");
  await settle();
  assert.equal(tokIn(p).value, "", "cleared at once");
  const d = dialog(p);
  d.find((e) => e.tagName === "INPUT").value = "right";
  await d.find((e) => e.tagName === "FORM").dispatch("submit");
  await settle(40);
  assert.deepEqual(posts, [["token", { token: "secret-token-2" }], ["reauth", { password: "right" }], ["token", { token: "secret-token-2" }]]);
});

// fire the newest pending timer of ms (a cleared one is a no-op), then let the page settle
const fire = async (p, ms) => { const t = p.timers.filter((x) => x.ms === ms).at(-1); assert.ok(t, "a timer of " + ms); t.f(); await settle(40); };
const END = (w) => "2026-12-08 09:20:00 update set-1\n2026-12-08 09:20:05 installing cydscreen 0.21.0\n2026-12-08 09:21:00 " + w;

test("Updates: Install buttons say what they install; no settings button for the add-on source", async () => {
  const { p } = await open();
  assert.deepEqual(rows(p).map((r) => (r.find((e) => e.tagName === "BUTTON") || { getAttribute: () => null }).getAttribute("aria-label")),
    ["Install jumpbox 0.4.1", "Install cydscreen 0.21.0", null]);
  assert.equal(pg(p).find((e) => e.getAttribute("aria-label") === "Update settings"), undefined);
});

test("Updates: the may-restart wording only for jumpbox or jbweb", async () => {
  const jb = { pkg: "jbweb", current: "0.9.0", new: "0.10.0", changes: "", note: null, pkgs: ["jbweb"] };
  const { p } = await open({ updates: upd({ offers: [OFFERS[1], jb] }) });
  byText(rows(p)[0], "button", "Install").click();
  await settle(40);
  assert.match(text(rows(p)[0]), /Installing…/);
  assert.doesNotMatch(text(rows(p)[0]), /may restart/);
  byText(rows(p)[1], "button", "Install").click();
  await settle(40);
  assert.match(text(rows(p)[1]), /Installing….*JumpBox may restart/);
});

test("Updates: with updates off, jumpbox's Install asks nothing and says to turn them on", async () => {
  const { p, posts } = await open({ enabled: false });
  await byText(rows(p)[0], "button", "Install").click();
  await settle();
  assert.equal(dialog(p), undefined, "no hotspot question first");
  assert.deepEqual(posts, []);
  assert.match(text(card(p, "Updates")), /Turn on “Allow app updates”/);
});

test("Updates: no Downloading… while the password is asked", async () => {
  const { p } = await open({ elevated: false });
  const b = byText(rows(p)[1], "button", "Install");
  b.click();
  await settle();
  assert.ok(dialog(p));
  assert.doesNotMatch(text(b), /Downloading/);
  const d = dialog(p);
  d.find((e) => e.tagName === "INPUT").value = "right";
  await d.find((e) => e.tagName === "FORM").dispatch("submit");
  await settle(40);
  assert.match(text(rows(p)[1]), /Installing…/);
});

test("Updates: an add-on set names the add-on source in the confirm", async () => {
  const pair = { pkg: "cydscreen", current: "0.20.1", new: "0.21.0", changes: "", note: null, pkgs: ["cydscreen", "cydscreen-private"] };
  const { p, posts } = await open({ updates: upd({ offers: [pair] }) });
  byText(rows(p)[0], "button", "Install").click();
  await settle();
  assert.match(text(dialog(p)), /example-owner\/example-addons/);
  assert.doesNotMatch(text(dialog(p)), /hotspot/);
  await byText(dialog(p), "button", "Install").click();
  await settle();
  assert.deepEqual(posts.at(-1), ["install", { pkg: "cydscreen" }]);
});

test("Updates: the add-on source row shows the repo; Change asks for the password again and saves", async () => {
  const { p, posts } = await open({ elevated: false });
  const c = card(p, "Updates");
  assert.match(text(c), /Add-on source: example-owner\/example-addons/);
  await byText(c, "button", "Change").click();
  await settle();
  const s = dialog(p);
  const inp = s.find((e) => e.getAttribute("aria-label") === "add-on source");
  assert.equal(inp.value, "example-owner/example-addons");
  inp.value = " other-owner/other-addons ";
  s.find((e) => e.tagName === "FORM").dispatch("submit");
  await settle();
  const d = dialog(p);
  assert.notEqual(d, s, "the password sheet on top");
  d.find((e) => e.tagName === "INPUT").value = "right";
  await d.find((e) => e.tagName === "FORM").dispatch("submit");
  await settle(40);
  assert.deepEqual(posts, [["source", { repo: "other-owner/other-addons" }], ["reauth", { password: "right" }], ["source", { repo: "other-owner/other-addons" }]]);
  assert.equal(dialog(p), undefined, "both sheets closed");
  assert.match(text(c), /Add-on source: other-owner\/other-addons/);
  // a bad name stays in the sheet with the server's words
  await byText(c, "button", "Change").click();
  await settle();
  dialog(p).find((e) => e.getAttribute("aria-label") === "add-on source").value = "no slash";
  await dialog(p).find((e) => e.tagName === "FORM").dispatch("submit");
  await settle();
  assert.match(text(dialog(p)), /owner\/name of letters/);
});

test("Updates: when the log says done, a check runs and Installing… and the tail clear", async () => {
  for (const w of ["done", "refused: version mismatch", "apt-get failed"]) {
    const { p, posts } = await open();
    byText(rows(p)[1], "button", "Install").click();
    await settle(40);
    const tail = card(p, "Updates").find((e) => e.tagName === "PRE");
    assert.equal(tail.hidden, false);
    await fire(p, 5000);
    assert.ok(!posts.some((x) => x[0] === "check"), "no check while it runs");
    p.set({ log: END(w) });
    await fire(p, 5000);
    assert.deepEqual(posts.at(-1), ["check", {}], w);
    assert.doesNotMatch(text(card(p, "Updates")), /Installing…/);
    assert.equal(tail.hidden, true);
  }
});

test("Updates: Installing… clears once the status no longer has that offer", async () => {
  const { p, posts } = await open();
  byText(rows(p)[1], "button", "Install").click();
  await settle(40);
  p.set({ updates: upd({ offers: [OFFERS[0]] }) });
  await fire(p, 5000);
  assert.doesNotMatch(text(card(p, "Updates")), /Installing…/);
  assert.equal(card(p, "Updates").find((e) => e.tagName === "PRE").hidden, true);
  assert.ok(!posts.some((x) => x[0] === "check"));
});

test("Updates: the follow window ends with a check, a 429 ignored", async () => {
  const { p, posts } = await open({ busyCheck: true });
  byText(rows(p)[1], "button", "Install").click();
  await settle(40);
  for (let i = 0; i < 60 && !posts.some((x) => x[0] === "check"); i++) await fire(p, 5000);
  assert.ok(posts.some((x) => x[0] === "check"));
  assert.doesNotMatch(text(card(p, "Updates")), /Installing…|try again in/);
  assert.equal(p.doc.getElementById("toasts").find((e) => /try again in/.test(text(e))), undefined);
});

test("Updates: polling pauses while the page is hidden, one timer at a time", async () => {
  const { p } = await open({ updates: upd({ checking: true }) });
  const pending = () => p.timers.filter((t) => t.ms === 3000 && /timer = null; load\(\)/.test(String(t.f)));   // not cleared, not a toast
  assert.equal(pending().length, 1);
  const vis = async (v) => { p.doc.visibilityState = v; await Promise.all((p.doc.listeners.visibilitychange || []).map((f) => f())); await settle(40); };
  const n = p.reads();
  await vis("hidden");
  assert.equal(pending().length, 0, "cleared while hidden");
  await vis("visible");
  assert.equal(p.reads(), n + 1, "read once on coming back");
  assert.equal(pending().length, 1);
  // a token change while a read is pending does not add a second timer
  tokIn(p).value = "secret-token-3";
  await card(p, "Updates").find((e) => e.tagName === "FORM" && e.contains(tokIn(p))).dispatch("submit");
  await settle();
  assert.deepEqual(p.timers.filter((t) => /timer = null; load\(\)/.test(String(t.f))).map((t) => t.ms), [3000], "no 4000 beside the pending read");
  assert.equal(pending().length, 1);
});
