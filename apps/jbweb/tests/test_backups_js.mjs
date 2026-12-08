// The Backup server page in the fake DOM: status, the values to type into a PTP 820 (address on the radio's subnet,
// SFTP/FTP), copy buttons, Start/Stop FTP busy states, the password sheet, the backups list, and the I/O link.
// Run: node --test apps/jbweb/tests/test_backups_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { boot, settle, text, byText } from "./dom.mjs";

const MODS = [{ id: "backups", title: "Backup server", enabled: true, status: { password_set: true, ftp: { on: false } } },
  { id: "files", title: "Files", enabled: true, status: {} }];
const ADDRS = [{ ifname: "eth0", addr: "192.0.2.250", prefix: 24, kind: "eth", vlan: null },
  { ifname: "eth0.20", addr: "10.20.0.250", prefix: 24, kind: "vlan", vlan: 20 },
  { ifname: "ap0", addr: "10.77.0.1", prefix: 24, kind: "hotspot", vlan: null }];
const status = (o = {}) => Object.assign({ password_set: true, user: "jbbackup", path: "/", sftp_port: 2222, sftp_alt_port: 22,
  ftp: { on: false, left_s: null, port: 21, pasv: "50000-50009", tailscale: false, minutes: 30 },
  addresses: ADDRS, site: "hilltop", suggest: "hilltop-20261128.cfg",
  files: [{ name: "hilltop-20261128.cfg", size: 20480, mtime: 1764320000 }], files_err: null,
  activity: ["2026-11-28 10:00:00 login jbbackup from 192.0.2.10"] }, o);

function page(extra = {}) {
  const posts = [];
  let st = status();
  const p = boot({ routes: Object.assign({ "/api/status": { service: "up", host: "cp0" }, "/api/session": { csrf: "tok" }, "/api/modules": MODS,
    "/api/m/backups/status": () => st,
    "POST /api/m/backups/ftp_start": async (b) => { posts.push(["ftp_start", b]); await p.gate; st = status({ ftp: Object.assign({}, st.ftp, { on: true, left_s: 1800 }) }); return { ok: true }; },
    "POST /api/m/backups/ftp_stop": (b) => { posts.push(["ftp_stop", b]); st = status(); return { ok: true }; },
    "POST /api/reauth": (b) => { posts.push(["reauth", b]); return { ok: true }; },
    "POST /api/m/backups/password": (b) => { posts.push(["password", b]); return { ok: true }; },
    "POST /api/m/files/delete": (b) => { posts.push(["delete", b]); return { ok: true }; } }, extra), scripts: ["mod/backups.js"] });
  p.set = (o) => { st = status(o); };
  return { p, posts };
}
const pg = (p) => p.doc.getElementById("page");
const card = (p, title) => pg(p).find((e) => e.tagName === "SECTION" && e.find((x) => x.tagName === "H2" && text(x) === title));
const valueRows = (p) => card(p, "Type this into the PTP 820").all((e) => e.attributes.class === "li")
  .map((li) => li.all((x) => x.tagName === "SPAN" && /\b(t|s)\b/.test(x.attributes.class || "")).map(text).slice(0, 2).join(": "));

test("Backup server: status, the values to type, and copy", async () => {
  const { p } = page();
  await settle();
  await p.go("#m/backups");
  const srv = card(p, "Server");
  assert.match(text(srv), /SFTP.*Always on, port 2222 \(jbbackup only\), user jbbackup; port 22 also works from the hotspot or Tailscale.*Ready/);
  assert.match(text(srv), /FTP.*On demand, port 21 \(passive 50000-50009\), off after 30 min.*Off.*Start FTP/);
  assert.ok(byText(srv, "button", "Change password"));
  assert.deepEqual(valueRows(p), ["Protocol: SFTP", "Server IP: 192.0.2.250", "Port: 2222", "User name: jbbackup", "Password: —",
    "Path: /", "File name: hilltop-20261128.cfg"]);
  const typed = card(p, "Type this into the PTP 820");
  assert.match(text(typed), /Other addresses: 10\.20\.0\.250 \(eth0\.20\), 10\.77\.0\.1 \(ap0\)/);
  await typed.find((e) => e.tagName === "BUTTON" && e.getAttribute("aria-label") === "Copy Server IP").click();
  await settle();
  assert.deepEqual(p.sandbox.copied, ["192.0.2.250"]);
  assert.equal(typed.find((e) => e.tagName === "BUTTON" && e.getAttribute("aria-label") === "Copy Password"), undefined, "the password is never shown or copied");
  assert.match(text(card(p, "Backups")), /hilltop-20261128\.cfg.*20 KB/);
  assert.equal(card(p, "Backups").find((e) => e.tagName === "A" && text(e) === "Download").getAttribute("href"),
    "/api/m/files/get?root=backups&path=hilltop-20261128.cfg&dl=1");
  assert.match(text(card(p, "FTP activity")), /login jbbackup from 192\.0\.2\.10/);
  assert.ok(p.timers.some((t) => t.ms === 10000), "polls every 10 s");
});

test("Backup server: the radio's IP picks the address on its subnet; FTP shows port 21 and says when it's off", async () => {
  const { p } = page();
  await settle();
  await p.go("#m/backups");
  const typed = card(p, "Type this into the PTP 820");
  const inp = typed.find((e) => e.tagName === "INPUT");
  inp.value = "10.20.0.7";
  await inp.dispatch("input");
  assert.equal(valueRows(p)[1], "Server IP: 10.20.0.250");
  assert.match(text(typed), /On the radio's subnet \(eth0\.20, VLAN 20\)/);
  await byText(typed, "button", "FTP").click();
  assert.deepEqual(valueRows(p).slice(0, 3), ["Protocol: FTP", "Server IP: 10.20.0.250", "Port: 21"]);
  assert.equal(byText(typed, "button", "FTP").getAttribute("aria-pressed"), "true");
  assert.match(text(typed), /FTP is off: Start FTP above before the radio connects\./);
});

test("Backup server: Start FTP is busy until it answers, then shows the time left and Stop FTP", async () => {
  const { p, posts } = page();
  let open;
  p.gate = new Promise((r) => { open = r; });
  await settle();
  await p.go("#m/backups");
  const srv = card(p, "Server");
  const b = byText(srv, "button", "Start FTP");
  b.click();
  await settle();
  assert.equal(b.disabled, true);
  assert.equal(text(b), "Starting FTP…");
  open();
  await settle();
  assert.deepEqual(posts.map((x) => x[0]), ["ftp_start"]);
  assert.equal(b.disabled, false);
  assert.equal(text(b), "Stop FTP");
  assert.match(text(card(p, "Server")), /On · 30 min left/);
  b.click();
  await settle();
  assert.deepEqual(posts.map((x) => x[0]), ["ftp_start", "ftp_stop"]);
  assert.equal(text(b), "Start FTP");
});

test("Backup server: no password yet hides Start FTP; the password sheet checks the repeat and reauths first", async () => {
  const { p, posts } = page();
  p.set({ password_set: false });
  await settle();
  await p.go("#m/backups");
  const srv = card(p, "Server");
  assert.match(text(srv), /Password not set/);
  assert.equal(byText(srv, "button", "Start FTP").hidden, true);
  await byText(srv, "button", "Set password").click();
  const d = p.doc.body.find((e) => e.tagName === "DIALOG" && e.open);
  const [pw, pw2, web] = d.all((e) => e.tagName === "INPUT");
  const form = d.find((e) => e.tagName === "FORM");
  pw.value = "radio-pass-1"; pw2.value = "radio-pass-2"; web.value = "web";
  await form.dispatch("submit");
  await settle();
  assert.match(text(d), /The two passwords differ\./);
  assert.deepEqual(posts, []);
  pw2.value = "radio-pass-1";
  await form.dispatch("submit");
  await settle();
  assert.deepEqual(posts, [["reauth", { password: "web" }], ["password", { pw: "radio-pass-1" }]]);
});

test("Backup server: delete asks first", async () => {
  const { p, posts } = page();
  await settle();
  await p.go("#m/backups");
  byText(card(p, "Backups"), "button", "Delete").click();
  await settle();
  const dlg = p.doc.body.find((e) => e.tagName === "DIALOG" && e.open);
  assert.match(text(dlg), /Delete hilltop-20261128\.cfg\? This can't be undone\./);
  await byText(dlg, "button", "Delete").click();
  await settle();
  assert.deepEqual(posts, [["delete", { root: "backups", path: "hilltop-20261128.cfg" }]]);
});
