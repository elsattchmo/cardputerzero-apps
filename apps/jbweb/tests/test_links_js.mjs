// The Links page (Cambium) on the real kit in the fake DOM: find and read a radio (full masks),
// the alignment meter and its polling, the color code preview -> confirm -> fresh login -> apply, the credentials sheet
// (secrets only ever sent, never shown), the firewall warning, and the module-off state.
// Run: node --test apps/jbweb/tests/test_links_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { boot, settle, text, byText } from "./dom.mjs";

const CREDS = { radios: [{ name: "Site PMP", username: "admin", snmp: "v2c", password_set: true, community_set: true, write_set: true, v3_user: "",
  v3_auth_set: false, v3_priv_set: false, last_used: null, last_ok: null }] };
const INFO = { ip: "169.254.1.1", cred: "Site PMP", name: "Tower3-SM7", model: "5 GHz MU-MIMO OFDM - Subscriber Module", firmware: "CANOPY 20.0.1",
  mac: "0a:00:3e:11:22:33", role: "SM", session: "REGISTERED", registered_to: "0a:00:3e:aa:bb:cc", color_code: 12, ap_color_code: 12,
  color_codes_extra: [40], freq_mhz: 5745, tx_power_dbm: 25, rx_dbm: -63, snr_v: 28, snr_h: 26,
  addresses: [{ ip: "169.254.1.1", mask: "255.255.0.0" }], gateway: "169.254.0.1" };
const SAMPLE = (o = {}) => Object.assign({ on: true, rx: -63, snr_v: 28, snr_h: 26, jitter: 2, state: "registered", age_s: 0.1, peak: -61.5,
  best: -60, best_ago_s: 4, bar: 64, tone_hz: 1260, samples: 12, misses: 0, trend: [-70, -66, -63], target: { ip: "169.254.1.1", cred: "Site PMP" },
  why: null, beep: false }, o);

function open(o = {}) {
  const posts = [];
  const rec = (name, ans) => (b) => { posts.push([name, b]); return typeof ans === "function" ? ans(b) : ans; };
  const p = boot({ scripts: ["mod/links.js"], routes: Object.assign({
    "/api/status": { service: "up", host: "cp0" }, "/api/session": { csrf: "tok" },
    "/api/modules": [{ id: "links", title: "Links", enabled: true, status: {} }],
    "/api/firewall": { switches: [{ id: "cambium", label: "Cambium", on: true, peers: [] }] },
    "/api/m/links/status": { radios: 1, align: false }, "POST /api/m/links/creds_get": CREDS,
    "POST /api/m/links/align_get": SAMPLE({ on: false, rx: null, trend: [], target: null }),
    "POST /api/m/links/detect": rec("detect", { link: true, tried: ["169.254.1.1"], radios: [{ ip: "169.254.1.1", name: "Tower3-SM7", model: "PMP 450i", firmware: "20.0.1", mac: "0a:00:3e:11:22:33" }], note: null }),
    "POST /api/m/links/radio_info": rec("radio_info", INFO),
    "POST /api/m/links/align_start": rec("align_start", SAMPLE()), "POST /api/m/links/align_stop": rec("align_stop", SAMPLE({ on: false, why: "stopped from the page" })),
    "POST /api/m/links/cc_preview": rec("cc_preview", { ip: "169.254.1.1", name: "Tower3-SM7", role: "SM", current: 12, new: 27, changes: true,
      summary: "Color code 12 → 27 on SM Tower3-SM7: the SM will re-register (and may reboot)",
      warnings: ["This SM is registered to an AP with color code 12."], writable: true, backup_dir: "/srv/backups/files/cambium" }),
    "POST /api/reauth": rec("reauth", { ok: true }),
    "POST /api/m/links/cc_apply": rec("cc_apply", { ok: true, old: 12, new: 27, readback: 27, backup: "pmp450_0a003e112233_x.json", rebooted: true }),
    "POST /api/m/links/creds_save": rec("creds_save", CREDS),
    "POST /api/firewall/switch/cambium": rec("fw", { ok: true }),
  }, o) });
  return { p, posts };
}
async function go(o) {
  const r = open(o);
  await settle();
  await r.p.go("#links");
  await settle();
  r.page = r.p.doc.getElementById("page");
  return r;
}
const card = (page, title) => page.find((e) => e.tagName === "SECTION" && e.find((x) => x.tagName === "H2" && text(x) === title));
const dialog = (p) => p.doc.body.find((e) => e.tagName === "DIALOG" && e.open);

test("Without the add-on: no cn card, no cn row, no cn calls", async () => {
  const { page, posts, p } = await go();
  assert.ok(!/maestro/i.test(text(page)));
  assert.match(text(card(page, "Saved credentials")), /Site PMP.*password set ✓.*SNMP v2c read ✓.*write ✓/);
  assert.ok(!p.calls.some((c) => /cn_|test_cn|links-cn/.test(c.path)));
  assert.match(text(page), /Cambium · PMP 450/);
});

test("Direct radio: find, read, and the IP config with full dotted masks", async () => {
  const { page, posts } = await go();
  await byText(page, "button", "Find radio").click();
  await settle();
  assert.deepEqual(posts.slice(0, 2), [["detect", { cred: "Site PMP" }], ["radio_info", { ip: "169.254.1.1", cred: "Site PMP" }]]);
  const r = text(card(page, "Direct radio"));
  for (const s of ["Ethernet link up", "Tower3-SM7", "SM", "CANOPY 20.0.1", "0a:00:3e:11:22:33", "REGISTERED to AP 0a:00:3e:aa:bb:cc",
    "12 (also 40) · AP uses 12", "5745 MHz", "25 dBm", "mask 255.255.0.0", "169.254.0.1"]) assert.ok(r.includes(s), s);
  assert.ok(!/\/16|\/24/.test(r), "no prefix lengths, full masks only");
  assert.equal(card(page, "Color code").hidden, false);
});

test("Alignment: start, the big number, bar, peak, best, trend; polls 5 a second; stop", async () => {
  let on = false;
  const { p, page, posts } = await go({
    "POST /api/m/links/align_get": () => (on ? SAMPLE() : SAMPLE({ on: false, rx: null, trend: [], target: null })),
    "POST /api/m/links/align_start": (b) => { on = true; posts.push(["align_start", b]); return SAMPLE(); },
    "POST /api/m/links/align_stop": (b) => { on = false; posts.push(["align_stop", b]); return SAMPLE({ on: false, why: "stopped from the page" }); } });
  await byText(page, "button", "Find radio").click();
  await settle();
  const n = p.timers.length;
  await byText(page, "button", "Start alignment").click();
  await settle();
  assert.deepEqual(posts.find((x) => x[0] === "align_start"), ["align_start", { ip: "169.254.1.1", cred: "Site PMP" }]);
  const a = card(page, "Alignment");
  assert.equal(text(a.find((e) => e.className === "al-big")), "-63.0");
  assert.equal(a.find((e) => e.className === "al-fill").style.width, "64%");
  assert.match(text(a), /SNR V28 dB.*SNR H26 dB.*Peak \(3 s\)-61.5 dBm.*Best so far-60 dBm4 s ago/);
  assert.match(text(a), /registered · 169.254.1.1/);
  assert.ok(p.timers.slice(n).some((t) => t.ms === 200), "the next poll in 200 ms");
  const g = a.find((e) => e.tagName === "CANVAS").getContext("2d");
  const last = g.calls.map((c) => c[0]).lastIndexOf("clearRect");
  assert.equal(g.calls.slice(last).filter((c) => c[0] === "lineTo").length, 2);   // 3 trend points: one line, redrawn each poll
  await byText(a, "button", "Stop alignment").click();
  await settle();
  assert.ok(posts.some((x) => x[0] === "align_stop"));
  assert.match(text(a), /stopped from the page/);
});

test("Alignment: a hidden page stops polling (the server stops itself 20 s later)", async () => {
  let gets = 0;
  const { p, page } = await go({ "POST /api/m/links/align_get": () => { gets++; return SAMPLE(); } });
  const before = gets;   // the page found a running alignment and polls it
  p.doc.visibilityState = "hidden";
  const next = p.timers.filter((t) => t.ms === 200).at(-1);
  await next.f();
  await settle();
  assert.equal(gets, before, "no request while hidden");
  assert.ok(page);
});

test("Color code: preview, then confirm with the exact change, a fresh login, apply, read back", async () => {
  const { p, page, posts } = await go();
  await byText(page, "button", "Find radio").click();
  await settle();
  const cc = card(page, "Color code");
  assert.match(text(cc), /Current color code on Tower3-SM7: 12/);
  const apply = byText(cc, "button", "Apply…");
  assert.equal(apply.hidden, true, "no Apply before a preview");
  cc.find((e) => e.tagName === "INPUT" && e.getAttribute("aria-label") === "New color code").value = "255";
  await byText(cc, "button", "Preview").click();
  await settle();
  assert.match(text(page), /a whole number from 0 to 254/);
  assert.ok(!posts.some((x) => x[0] === "cc_preview"));
  cc.find((e) => e.getAttribute("aria-label") === "New color code").value = "27";
  await byText(cc, "button", "Preview").click();
  await settle();
  assert.deepEqual(posts.find((x) => x[0] === "cc_preview")[1], { ip: "169.254.1.1", cred: "Site PMP", new: 27 });
  assert.match(text(cc), /Color code 12 → 27 on SM Tower3-SM7: the SM will re-register \(and may reboot\)/);
  assert.match(text(cc), /A config backup goes to \/srv\/backups\/files\/cambium first/);
  assert.equal(apply.hidden, false);
  cc.find((e) => e.getAttribute("aria-label") === "Your jbweb password").value = "web-pw";
  apply.click();
  await settle();
  const d = dialog(p);
  assert.match(text(d), /Color code 12 → 27 on SM Tower3-SM7.*registered to an AP with color code 12.*backup is taken first/);
  assert.ok(!posts.some((x) => x[0] === "cc_apply"), "nothing before the confirm");
  await byText(d, "button", "Apply").click();
  await settle();
  assert.deepEqual(posts.filter((x) => x[0] === "reauth" || x[0] === "cc_apply"),
    [["reauth", { password: "web-pw" }], ["cc_apply", { ip: "169.254.1.1", cred: "Site PMP", new: 27, current: 12, reboot: true }]]);
  assert.match(text(cc), /Done: color code 12 → 27, read back 27. Backup pmp450_0a003e112233_x.json. Reboot-if-required sent/);
  assert.equal(cc.find((e) => e.getAttribute("aria-label") === "Your jbweb password").value, "");
});

test("Saved credentials: secrets are sent after a fresh login, never shown, and the fields clear", async () => {
  const { p, page, posts } = await go();
  await byText(card(page, "Saved credentials"), "button", "Edit").click();
  await settle();
  const s = dialog(p);
  const inp = (label) => s.find((e) => e.getAttribute("aria-label") === label);
  inp("Credential set").value = "";
  inp("Set name").value = "Tower B";
  inp("Password").value = "pw-Hunter2";
  inp("Read community").value = "Canopy";
  inp("Write community").value = "Private";
  await byText(s, "button", "Save radio set").click();
  await settle();
  assert.match(text(s), /saving secrets needs a fresh login/);
  assert.ok(!posts.some((x) => x[0] === "creds_save"));
  inp("Your jbweb password").value = "web-pw";
  await byText(s, "button", "Save radio set").click();
  await settle();
  const saved = posts.find((x) => x[0] === "creds_save")[1];
  assert.deepEqual([saved.kind, saved.name, saved.password, saved.community, saved.write_community], ["radio", "Tower B", "pw-Hunter2", "Canopy", "Private"]);
  for (const l of ["Password", "Read community", "Write community"]) assert.equal(inp(l).value, "", l + " cleared");
  for (const secret of ["pw-Hunter2", "Private"]) assert.ok(!text(p.doc.body).includes(secret), "never shown: " + secret);
});

test("Firewall limiting Cambium: a warning with Allow all; module off: one clear line", async () => {
  let { page, posts } = await go({ "/api/firewall": { switches: [{ id: "cambium", label: "Cambium", on: false, peers: [] }] } });
  const w = page.find((e) => e.getAttribute && e.getAttribute("role") === "alert" && /limiting Cambium/.test(text(e)));
  assert.equal(w.hidden, false);
  await byText(w, "button", "Allow all").click();
  await settle();
  assert.deepEqual(posts.find((x) => x[0] === "fw"), ["fw", { on: true }]);
  assert.equal(w.hidden, true);
  ({ page } = await go({ "POST /api/m/links/creds_get": { status: 404, body: { err: "not found" } } }));
  assert.match(text(page), /The Links module is off. Turn it on under Power./);
});

test("Link-local switch: shows the time left, counts down locally, refreshes every 30 s, turns off", async () => {
  let ll = { on: true, left_s: 1500 };
  const posts = [];
  const { p, page } = await go({ "POST /api/m/links/linklocal": (b) => { posts.push(["linklocal", b]); if (b.set) ll = b.set === "on" ? { on: true, left_s: 1800 } : { on: false, left_s: 0 }; return ll; } });
  const sw = page.find((e) => e.getAttribute && e.getAttribute("role") === "switch");
  const row = sw.parentNode.parentNode;
  assert.match(text(row), /Link-local 169\.254\.1\.250 on eth0/);
  assert.equal(sw.checked, true);
  assert.match(text(row), /off in 25:00/);
  const real = Date.now, t0 = real();
  let secs = 0;
  Date.now = () => t0 + secs * 1000;   // the countdown reads the clock, not the tick count
  const tick = async () => { secs++; const t = p.timers.filter((x) => x.ms === 1000).pop(); await t.f(); await settle(); };
  try {
  await tick();
  assert.match(text(row), /off in 24:5\d/);
  const n = posts.filter((x) => x[0] === "linklocal").length;
  for (let i = 0; i < 29; i++) await tick();
  assert.equal(posts.filter((x) => x[0] === "linklocal").length, n + 1, "status again after 30 s");
  sw.checked = false;
  await sw.dispatch("change");
  await settle();
  assert.deepEqual(posts.filter((x) => x[0] === "linklocal").pop(), ["linklocal", { set: "off" }]);
  assert.match(text(row), /eth0 ?off$/);
  assert.ok(!/off in/.test(text(row)));
  } finally { Date.now = real; }
});

test("Link-local: a failed status read stays shown until one succeeds; the poll pauses while the page is hidden", async () => {
  let fail = false, reads = 0;
  const { p, page } = await go({ "POST /api/m/links/linklocal": () => { reads++; return fail ? { status: 503, body: { err: "jumpboxd not running" } } : { on: true, left_s: 600 }; } });
  const row = page.find((e) => e.getAttribute && e.getAttribute("role") === "switch").parentNode.parentNode;
  const tick = async () => { const t = p.timers.filter((x) => x.ms === 1000).pop(); await t.f(); await settle(); };
  assert.match(text(row), /off in 10:00/);
  fail = true;
  for (let i = 0; i < 30; i++) await tick();
  assert.match(text(row), /jumpboxd not running/);
  await tick();
  assert.match(text(row), /jumpboxd not running/, "the next tick keeps the error");
  fail = false;
  for (let i = 0; i < 29; i++) await tick();
  assert.match(text(row), /off in \d+:\d\d/);
  assert.ok(!/not running/.test(text(row)));
  const n = reads;
  p.doc.visibilityState = "hidden";
  for (let i = 0; i < 60; i++) await tick();
  assert.equal(reads, n, "no status reads while hidden");
  p.doc.visibilityState = "visible";
  for (let i = 0; i < 30; i++) await tick();
  assert.equal(reads, n + 1, "polling again once visible");
});

test("Link-local: the first read failed and a switch fails too: the switch goes back to where it was", async () => {
  const { page } = await go({ "POST /api/m/links/linklocal": () => ({ status: 503, body: { err: "jumpboxd not running" } }) });
  const sw = page.find((e) => e.getAttribute && e.getAttribute("role") === "switch");
  assert.equal(!!sw.checked, false);
  sw.checked = true;
  await sw.dispatch("change");
  await settle();
  assert.equal(!!sw.checked, false, "not left on: nothing was switched");
  assert.equal(sw.disabled, false);
});
