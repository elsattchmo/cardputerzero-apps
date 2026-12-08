// The Firewall page in the fake DOM: banner, a card per zone with coloured chips, the legend, technical details collapsed,
// the FTP window and FTP over Tailscale quick controls (busy states, confirms), Unblock, and the header shield.
// Run: node --test apps/jbweb/tests/test_firewall_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { boot, settle, byText } from "./dom.mjs";

// the text nodes joined with spaces (dom.mjs's text() runs adjacent elements together)
const text = (e) => (e.tagName === "#TEXT" ? e._text : e.all((x) => x.tagName === "#TEXT").map((x) => x._text).join(" ")).replace(/\s+/g, " ").trim();

const svc = (id, name, state, left_s = null) => ({ id, name, state, left_s });
const zone = (id, name, blurb, ifaces, addr, blocked, services) => ({ id, name, blurb, patterns: ifaces, ifaces, addr, blocked, services });
const FW = (o = {}) => Object.assign({
  service: "up", badge: "temp", guard: true, reason: null, ftp_left: 1320, ftp_tailscale: false, usbip: false,
  zones: [
    zone("eth", "Ethernet + VLANs", "OT network", ["eth0", "eth0.20"], "10.20.4.37", 130,
      [svc("ssh", "SSH", "limited"), svc("sftp", "Backup SFTP", "limited"), svc("ftp", "FTP", "timed", 1320)]),
    zone("hotspot", "Hotspot", "phones and laptops on the JumpBox Wi-Fi", ["ap0"], "10.77.0.1", 0,
      [svc("ssh", "SSH", "limited"), svc("jbweb", "Web", "open"), svc("usbip", "USB/IP", "closed"), svc("ftp", "FTP", "timed", 1320)]),
    zone("tailscale", "Tailscale", "your devices only", ["tailscale0"], "100.64.0.2", 0,
      [svc("ssh", "SSH", "limited"), svc("usbip", "USB/IP", "timed"), svc("ftp", "FTP", "off")]),
    zone("wifi", "Wi-Fi", "the network cp0 joined", ["wlan0"], "198.51.100.24", 12,
      [svc("ssh", "SSH", "limited"), svc("x", "A", "closed"), svc("y", "B", "closed")]),
  ],
  rules: [{ zone: "eth", service: "ssh", proto: "tcp", ports: "22", state: "limited", left_s: null },
    { zone: "eth", service: "ftp-data", proto: "tcp", ports: "50000-50009", state: "timed", left_s: 1320 }],
  blocked_total: 142, bans_total: 1,
  bans: [{ addr: "10.20.4.91", left_s: 660, zone: "eth", zone_name: "Ethernet + VLANs", why: "over 6 SSH tries a minute, 9 failed logins" }],
  fails: [], events: [],
  ftp: { module: true, tailscale: false, on: true, minutes: 30, password_set: true, left_s: 1320 },
  recent: [{ ts: 1764320460, kind: "fail", text: "Failed SSH login from 10.20.4.91 (3×)" },
    { ts: 1764320000, kind: "backups", text: "FTP on for 30 min: ok" }],
}, o);

function page(fw = FW(), extra = {}, scripts = ["firewall.js"]) {
  const posts = [];
  let cur = fw;
  const p = boot({ routes: Object.assign({ "/api/status": { service: "up", host: "cp0", ssid: "JumpBox-B1B8", clients: 3, fw: "ok" },
    "/api/session": { csrf: "tok" }, "/api/modules": [], "/api/firewall": () => cur,
    "POST /api/m/backups/ftp_start": async (b) => { posts.push(["ftp_start", b]); await p.gate; cur = FW(); return { ok: true }; },
    "POST /api/m/backups/ftp_stop": async (b) => { posts.push(["ftp_stop", b]); await p.gate; cur = FW({ ftp: Object.assign({}, fw.ftp, { on: false, left_s: null }) }); return { ok: true }; },
    "POST /api/firewall/ftp_tailscale": (b) => { posts.push(["ftp_tailscale", b]); cur = FW({ ftp: Object.assign({}, cur.ftp, { tailscale: b.on }) }); return { ok: true }; },
    "POST /api/firewall/unban": (b) => { posts.push(["unban", b]); cur = FW({ bans: [] }); return { ok: true }; } }, extra), scripts });
  p.set = (f) => { cur = f; };
  return { p, posts };
}
const pg = (p) => p.doc.getElementById("page");
const card = (p, title) => pg(p).find((e) => e.tagName === "SECTION" && e.find((x) => x.tagName === "H2" && text(x) === title));
const chips = (c) => c.find((e) => /\bfw-chips\b/.test(e.attributes.class || "")).children.map((x) => [text(x), x.attributes.class]);
const dialog = (p) => p.doc.body.find((e) => e.tagName === "DIALOG" && e.open);

test("Firewall: banner, a card per zone with coloured chips, the legend; technical details collapsed", async () => {
  const { p } = page();
  await settle();
  await p.go("#firewall");
  const banner = pg(p).find((e) => /\bfw-banner\b/.test(e.attributes.class || ""));
  assert.match(text(banner), /^Protected Everything not listed below is blocked\. 142 attempts blocked since start-up\.$/);
  assert.match(banner.attributes.class, /\bok\b/);
  const eth = card(p, "Ethernet + VLANs");
  assert.match(text(eth), /OT network · 10\.20\.4\.37 · eth0, eth0\.20.*130 blocked/);
  assert.deepEqual(chips(eth), [["SSH · limited", "pill ok"], ["Backup SFTP · limited", "pill ok"], ["FTP · 22 min left", "pill warn"]]);
  assert.match(text(card(p, "Hotspot")), /JumpBox-B1B8 · 3 phones\/laptops · 10\.77\.0\.1 · ap0.*0 blocked/);
  assert.deepEqual(chips(card(p, "Hotspot")).map((c) => c[0]), ["SSH · limited", "Web", "USB/IP · closed", "FTP · 22 min left"]);
  assert.equal(chips(card(p, "Hotspot"))[2][1], "pill idle");
  assert.deepEqual(chips(card(p, "Tailscale")), [["SSH · limited", "pill ok"], ["USB/IP · while shared", "pill warn"], ["FTP · off here", "pill idle"]]);
  assert.deepEqual(chips(card(p, "Wi-Fi")), [["SSH · limited", "pill ok"], ["everything else closed", "pill idle"]]);
  assert.equal(text(pg(p).find((e) => /\bfw-legend\b/.test(e.attributes.class || ""))), "open open for a while closed");
  const tech = card(p, "Allowed in, per zone"), btn = byText(pg(p), "button", "Show technical details (ports and rules)");
  assert.equal(tech.hidden, true);
  assert.equal(btn.getAttribute("aria-expanded"), "false");
  await btn.click();
  assert.equal(tech.hidden, false);
  assert.equal(btn.getAttribute("aria-expanded"), "true");
  assert.match(text(tech), /Ethernet \+ VLANs ftp-data 50000-50009\/tcp timed \(22 min\)/);
  assert.match(text(tech), /Wi-Fi wlan0 12.*All zones 142.*Banned now 1/);
  assert.match(text(card(p, "Recent")), /Failed SSH login from 10\.20\.4\.91 \(3×\).*FTP on for 30 min: ok/);
  assert.ok(p.timers.some((t) => t.ms === 5000), "polls every 5 s");
  assert.equal(p.doc.getElementById("fw").attributes.class, "warn", "the page's poll sets the header shield");
});

test("Firewall: guard not loaded is red and says why; jumpboxd down can't tell", async () => {
  const { p } = page(FW({ guard: false, badge: "off", reason: "the firewall guard is not loaded", zones: [], rules: [], bans: [] }));
  await settle();
  await p.go("#firewall");
  const banner = pg(p).find((e) => /\bfw-banner\b/.test(e.attributes.class || ""));
  assert.match(text(banner), /^Not protected Why: the firewall guard is not loaded\./);
  assert.match(banner.attributes.class, /\bbad\b/);
  assert.equal(p.doc.getElementById("fw").attributes.class, "bad");
  p.set(FW({ service: "down", guard: false, badge: "unknown", reason: "jumpboxd is not running", zones: [], rules: [], bans: [] }));
  await p.timers.filter((t) => t.ms === 5000).pop().f();
  await settle();
  assert.match(text(banner), /^Can't tell jumpboxd is not running/);
});

test("Firewall: Close now is busy until it answers; Open asks first; FTP over Tailscale Allow asks, Off doesn't", async () => {
  const { p, posts } = page();
  let open;
  p.gate = new Promise((r) => { open = r; });
  await settle();
  await p.go("#firewall");
  const q = card(p, "Quick controls");
  assert.match(text(q), /FTP for backups Open · closes in 22 min Close now/);
  const b = byText(q, "button", "Close now");
  b.click();
  await settle();
  assert.equal(dialog(p), undefined, "closing needs no confirm");
  assert.equal(b.disabled, true);
  assert.equal(text(b), "Closing…");
  open();
  await settle();
  assert.deepEqual(posts.map((x) => x[0]), ["ftp_stop"]);
  assert.deepEqual([b.disabled, text(b)], [false, "Open 30 min"]);
  assert.match(text(q), /FTP for backups Closed/);
  b.click();
  await settle();
  assert.match(text(dialog(p)), /Open FTP for 30 min\?/);
  await byText(dialog(p), "button", "Open FTP").click();
  await settle();
  assert.deepEqual(posts.map((x) => x[0]), ["ftp_stop", "ftp_start"]);
  assert.equal(text(b), "Close now");
  const ts = byText(q, "button", "Allow");
  ts.click();
  await settle();
  assert.match(text(dialog(p)), /Allow FTP over Tailscale\?/);
  await byText(dialog(p), "button", "Allow").click();
  await settle();
  assert.deepEqual(posts[2], ["ftp_tailscale", { on: true }]);
  assert.equal(text(ts), "Off");
  assert.match(text(q), /Allowed: FTP also over Tailscale/);
  ts.click();
  await settle();
  assert.equal(dialog(p), undefined);
  assert.deepEqual(posts[3], ["ftp_tailscale", { on: false }]);
});

test("Firewall: the firewall not following shows inline; no Backup server hides the FTP button", async () => {
  const { p } = page(FW(), { "POST /api/m/backups/ftp_stop": () => ({ ok: true, fw_err: "FTP is off, but the firewall didn't close FTP: firewall guard not loaded" }) });
  await settle();
  await p.go("#firewall");
  const q = card(p, "Quick controls");
  await byText(q, "button", "Close now").click();
  await settle();
  assert.match(text(q), /FTP is off, but the firewall didn't close FTP: firewall guard not loaded/);
  p.set(FW({ ftp: { module: false, tailscale: false } }));
  await p.timers.filter((t) => t.ms === 5000).pop().f();
  await settle();
  assert.match(text(q), /The Backup server is off/);
  assert.equal(q.all((e) => e.tagName === "BUTTON")[0].hidden, true);
});

test("Firewall: Unblock asks, posts the address, and the ban goes", async () => {
  const { p, posts } = page();
  await settle();
  await p.go("#firewall");
  const bans = card(p, "Blocked for guessing");
  assert.match(text(bans), /1 address 10\.20\.4\.91 Ethernet \+ VLANs · over 6 SSH tries a minute, 9 failed logins · 11 min left Unblock/);
  byText(bans, "button", "Unblock").click();
  await settle();
  assert.match(text(dialog(p)), /Unblock 10\.20\.4\.91\?/);
  await byText(dialog(p), "button", "Unblock").click();
  await settle();
  assert.deepEqual(posts, [["unban", { addr: "10.20.4.91" }]]);
  assert.match(text(card(p, "Blocked for guessing")), /Nobody is blocked right now\./);
});

test("Header shield: from /api/status and the firewall event; System links to the page", async () => {
  const { p } = page(FW(), { "/api/system": { mem: {}, cpu: {}, disk: {}, apps: [] }, "/api/scripts": [], "/api/services": [] }, ["firewall.js", "system.js"]);
  await settle();
  const s = p.doc.getElementById("fw");
  assert.deepEqual([s.hidden, s.attributes.class], [false, "ok"]);
  assert.equal(s.getAttribute("aria-label"), "Firewall: protected");
  p.sandbox.sse.emit("firewall", { badge: "off" });
  assert.equal(s.attributes.class, "bad");
  assert.equal(s.getAttribute("aria-label"), "Firewall: the guard is not loaded");
  await p.go("#system");
  await settle();
  const row = pg(p).find((e) => e.tagName === "A" && e.getAttribute("href") === "#firewall");
  assert.ok(row, "System has a Firewall row");
  assert.match(text(row), /Firewall What's open, what's blocked/);
});

test("Firewall: an armed change shows a red countdown banner on top with Confirm (no extra question); the shield is red", async () => {
  const { p, posts } = page(FW({ armed_s: 272, badge: "armed" }), {
    "POST /api/firewall/confirm": (b) => { posts.push(["confirm", b]); p.set(FW()); return { ok: true }; } });
  await settle();
  await p.go("#firewall");
  const top = pg(p).children[1];
  assert.match(top.attributes.class, /\bfw-armed\b/);
  assert.equal(top.getAttribute("role"), "alert");
  assert.equal(top.hidden, false);
  assert.match(text(top), /^The change you're trying will undo itself in 4:3[12] unless you confirm — check you can still reach cp0, then Confirm Confirm$/);
  assert.equal(p.doc.getElementById("fw").attributes.class, "bad");
  assert.equal(p.doc.getElementById("fw").getAttribute("aria-label"), "Firewall: a change will undo itself unless you confirm");
  await byText(top, "button", "Confirm").click();
  await settle();
  assert.equal(dialog(p), undefined, "no second question");
  assert.deepEqual(posts, [["confirm", {}]]);
  assert.equal(top.hidden, true);
  assert.equal(p.doc.getElementById("fw").attributes.class, "warn");
});

test("Home: the Live strip shows a pending firewall change with a link to the page", async () => {
  const { p } = page(FW(), { "/api/live": { live: [{ id: "firewall", title: "Firewall change pending", detail: "undoes itself in 4:32 unless you confirm", href: "#firewall" }], idle: [] },
    "/api/log": [], "/api/system": { mem: {} } });
  await settle();
  const row = pg(p).find((e) => /\blive-row\b/.test(e.attributes.class || ""));
  assert.match(text(row), /Firewall change pending · undoes itself in 4:32 unless you confirm Open/);
  assert.equal(row.find((e) => e.tagName === "A").getAttribute("href"), "#firewall");
});

// a switch as /api/firewall gives it (fwstatus.SWITCH_INFO's words for Cambium)
const CB = (on = true, peers = [{ addr: "198.51.100.15", left_s: 1700 }]) => ({ id: "cambium", label: "Cambium", on, peers,
  allowed: "SNMP replies (UDP 161) and traps (UDP 162) and every Cambium radio heard",
  limited: "radio traps and discovery replies may be blocked",
  risk: "SNMP traps and replies to discovery from PMP 450 radios may then be blocked." });
const SW = (o = {}) => FW(Object.assign({
  you: { zone: "hotspot", name: "Hotspot", addr: "10.77.0.5", via: "hotspot 8780 10.77.0.5" }, switches: [CB()],
  keep: [{ zone: "hotspot", zone_name: "Hotspot", service: "SSH", proto: "tcp", ports: "22" },
    { zone: "hotspot", zone_name: "Hotspot", service: "Web", proto: "tcp", ports: "8780" },
    { zone: "eth", zone_name: "Ethernet + VLANs", service: "SSH", proto: "tcp", ports: "22" }],
  custom: [{ id: 3, action: "allow", zone: "wifi", zone_name: "Wi-Fi", proto: "udp", ports: "161", src: null, service: "SNMP" }],
  safe_s: 0,
  blocked: [{ zone: "wifi", zone_name: "Wi-Fi", proto: "udp", src: "198.51.100.15", dport: 56415, count: 9, first_s: 300, last_s: 4,
    service: null, name: "Cambium peer", first_ts: 1764320000, last_ts: 1764320296 },
  { zone: "eth", zone_name: "Ethernet + VLANs", proto: "tcp", src: "10.20.0.7", dport: 23, count: 1, first_s: 80, last_s: 80,
    service: "Telnet", name: "plc-7", first_ts: 1764320220, last_ts: 1764320220 }],
}, o));

test("Firewall: how you're connected, what's always reachable, a switch and custom rules", async () => {
  const { p, posts } = page(SW(), {
    "POST /api/firewall/switch/cambium": (b) => { posts.push(["cambium", b]); p.set(SW({ switches: [CB(b.on)] })); return { ok: true }; },
    "POST /api/firewall/unallow": (b) => { posts.push(["unallow", b]); p.set(SW({ custom: [] })); return { ok: true }; } });
  await settle();
  await p.go("#firewall");
  assert.equal(text(pg(p).find((e) => /\bfw-you\b/.test(e.attributes.class || ""))), "You're connected via Hotspot (10.77.0.5)");
  assert.match(text(card(p, "Always reachable (can't be turned off)")), /Hotspot SSH 22 · Web 8780 Ethernet \+ VLANs SSH 22/);
  const quick = card(p, "Quick controls");
  assert.match(text(quick), /Cambium traffic Always allowed: SNMP replies \(UDP 161\) and traps \(UDP 162\) and every Cambium radio heard \(1 now\) Limit/);
  byText(quick, "button", "Limit").click();
  await settle();
  assert.match(text(dialog(p)), /Limit Cambium traffic to the port matrix\? SNMP traps and replies to discovery from PMP 450 radios may then be blocked\./);
  await byText(dialog(p), "button", "Limit").click();
  await settle();
  assert.match(text(card(p, "Quick controls")), /Limited to the port matrix: radio traps and discovery replies may be blocked Allow all/);
  assert.match(text(p.doc.getElementById("toasts")), /Cambium traffic limited/);
  await byText(card(p, "Quick controls"), "button", "Allow all").click();   // back on: no question
  await settle();
  assert.deepEqual(posts, [["cambium", { on: false }], ["cambium", { on: true }]]);
  const custom = card(p, "Custom rules");
  assert.match(text(custom), /Allow UDP 161 \(SNMP\) on Wi-Fi #3 Remove/);
  byText(custom, "button", "Remove").click();
  await settle();
  await byText(dialog(p), "button", "Remove").click();
  await settle();
  assert.deepEqual(posts[2], ["unallow", { id: 3 }]);
  assert.match(text(card(p, "Custom rules")), /None\./);
});

test("Firewall: what's being blocked, by source and port with names, a zone filter, and Allow this (from that source)", async () => {
  const { p, posts } = page(SW(), {
    "POST /api/firewall/rule": (b) => { posts.push(["rule", b]); return { ok: true }; } });
  await settle();
  await p.go("#firewall");
  const c = card(p, "What's being blocked");
  assert.match(text(c), /UDP 56415 from 198\.51\.100\.15 \(Cambium peer\) Wi-Fi · 9× · first [^·]+ · last [^·]+ Allow this/);
  assert.match(text(c), /Telnet \(TCP 23\) from 10\.20\.0\.7 \(plc-7\) Ethernet \+ VLANs · 1×/);
  const sel = c.find((e) => e.tagName === "SELECT");
  sel.value = "eth";
  sel.dispatch("change");
  assert.doesNotMatch(text(card(p, "What's being blocked")), /56415/);
  sel.value = "all";
  sel.dispatch("change");
  byText(card(p, "What's being blocked"), "button", "Allow this").click();
  await settle();
  const d = dialog(p);
  assert.match(text(d), /This opens UDP port 56415 on Wi-Fi for 198\.51\.100\.15 only\. It stays open across reboots/);
  const form = d.find((e) => e.tagName === "FORM");
  await form.dispatch("submit");
  await settle();
  assert.deepEqual(posts, [["rule", { action: "allow", zone: "wifi", proto: "udp", port: 56415, src: "198.51.100.15", try: false }]]);
});

test("Firewall: a refusal that would cut you off is shown; safe mode says so", async () => {
  const { p } = page(SW({ safe_s: 1500 }), {
    "POST /api/firewall/unallow": { status: 409, body: { err: "This would cut off your own connection via the hotspot (10.77.0.5, port 8780) - use another route first" } } });
  await settle();
  await p.go("#firewall");
  assert.match(text(pg(p)), /Safe mode: SSH and the web are open on every network for 25 min more/);
  byText(card(p, "Custom rules"), "button", "Remove").click();
  await settle();
  await byText(dialog(p), "button", "Remove").click();
  await settle();
  assert.match(text(card(p, "Custom rules")), /This would cut off your own connection via the hotspot/);
});

test("Header: the via pill says how this browser is connected (jbweb's view of the socket)", async () => {
  const { p } = page(FW(), { "/api/status": { service: "up", host: "cp0", fw: "ok", you: { zone: "eth", name: "Ethernet + VLANs", addr: "10.20.0.7" } } });
  await settle();
  const v = p.doc.getElementById("via");
  assert.equal(text(v), "via Ethernet");
  assert.equal(v.title, "You're connected via Ethernet (10.20.0.7)");
});

test("Firewall: a switch with no words of its own (an add-on's, say) gets plain ones; an older jumpboxd (none) gets no row", async () => {
  const { p, posts } = page(SW({ switches: [CB(), { id: "acme", label: "acme", on: false, peers: [] }] }), {
    "POST /api/firewall/switch/acme": (b) => { posts.push(["acme", b]); return { ok: true }; } });
  await settle();
  await p.go("#firewall");
  const row = (re) => card(p, "Quick controls").find((e) => e.className === "li" && re.test(text(e)));
  assert.ok(row(/^Cambium traffic/));
  assert.equal(text(row(/^acme traffic/)), "acme traffic Limited to the port matrix Allow all");
  await byText(row(/^acme traffic/), "button", "Allow all").click();   // on: no question
  await settle();
  assert.deepEqual(posts, [["acme", { on: true }]]);
  p.set(SW({ switches: [] }));
  await p.go("#more");
  await p.go("#firewall");
  assert.equal(card(p, "Quick controls").all((e) => e.className === "li" && / traffic /.test(text(e))).length, 0);
});
