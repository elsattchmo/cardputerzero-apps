// One vocabulary for how cp0 is connected (app.js jbw.words; .superpowers/wording-inventory.md): the header, Home's
// JumpBox card and cp0 drawing, and the JumpBox page say the same thing. The user's screenshot: JumpBox off (it turned
// itself off), hotspot off, cp0 on home Wi-Fi with internet, Tailscale connected, the phone in via Tailscale.
// Run: node --test apps/jbweb/tests/test_wording_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { boot, settle, text } from "./dom.mjs";

const NET = { wifi: { state: "up", ssid: "The Wifi", addr: "198.51.100.24" }, ts: { state: "connected", addr: "100.64.0.2", tailnet: "example-tailnet.ts.net" },
  internet: true };
// jumpboxd's real reply then (tailscale= is the hotspot-clients setting; uplink/internet only tracked while on)
const OFF = { service: "up", host: "cp0", ap: 0, routing: 0, busy: 0, ssid: "JumpBox-B1B8", channel: 0, clients: 0, uplink: "none", internet: 0,
  tailscale: "off", profiles: [], clients_list: [], err: "no clients for 30 min: everything off", battery: 70, eth: { up: false, speed: null },
  you: { zone: "tailscale", name: "Tailscale", addr: "100.64.0.3", via: null }, net: NET };
const ON = Object.assign({}, OFF, { ap: 1, routing: 1, channel: 6, clients: 2, uplink: "wifi", internet: 1, err: null });
const ONLY = Object.assign({}, ON, { routing: 0, uplink: "none", internet: 0 });
const zone = (id, name, ifaces, addr) => ({ id, name, blurb: "", patterns: ifaces, ifaces, addr, blocked: 0, services: [] });
const FW = { guard: true, badge: "ok", zones: [zone("hotspot", "Hotspot", ["ap0"], ""), zone("tailscale", "Tailscale", ["tailscale0"], "100.64.0.2"),
  zone("wifi", "Wi-Fi", ["wlan0"], "198.51.100.24")] };
const MODS = [{ id: "jumpbox", title: "JumpBox", enabled: true, status: { service: "up", ap: 0 } }];

async function at(st, hash) {
  const p = boot({ routes: { "/api/status": st, "/api/session": { csrf: "t" }, "/api/modules": MODS, "/api/firewall": FW, "/api/m/jumpbox/status": st,
    "/api/live": { live: [], idle: [] }, "/api/log": [], "/api/io": { ports: [] } }, scripts: ["mod/jumpbox.js"] });
  await settle();
  if (hash) await p.go(hash);
  await settle(40);
  return p;
}
const page = (p) => p.doc.getElementById("page");
const tileOf = (p, k) => page(p).find((e) => e.className === "tile" && text(e.find((x) => x.className === "k")) === k);
const tileText = (p, k) => tileOf(p, k).children.filter((e) => e.className !== "k" && !e.hidden).map(text).filter(Boolean).join(" ");
const kvs = (el) => Object.fromEntries(el.all((e) => e.className === "kv").map((k) => [text(k.find((x) => x.className === "k")), text(k.find((x) => x.className === "v"))]));
const red = (p) => p.doc.body.all((e) => /(^|\s)(bad|err|bad-box)(\s|$)/.test(e.className || "") && !e.hidden && text(e)).map(text);
// what the screens must never say when Wi-Fi is up with internet and Tailscale is connected
function noContradictions(p) {
  const t = text(p.doc.body);
  assert.ok(!/Tailscale\s*Off\b|Tailscale off\b/.test(t), "no 'Tailscale Off'");   // the fake DOM joins elements without spaces
  assert.ok(!/no internet/.test(t), "no 'no internet' for a measured-OK Wi-Fi");
  assert.ok(!/Internet\s*none|Uplink\s*none|you are here|Phones can't join/i.test(t), "no old wording");
  assert.ok(!/uplink/i.test(t), "Wi-Fi is never called an uplink");
  assert.deepEqual(red(p).filter((x) => /no clients/.test(x)), [], "the auto-off notice is not an error");
}

test("screenshot: header names the real link and says via Tailscale; no 'hotspot' while it is off", async () => {
  const p = await at(OFF);
  assert.equal(text(p.doc.getElementById("devsub")), "Wi-Fi The Wifi");
  assert.equal(text(p.doc.getElementById("via")), "via Tailscale");
  assert.match(p.doc.getElementById("via").title, /You're connected via Tailscale \(100\.64\.0\.3\)/);
});

test("screenshot: Home's JumpBox card says what still works; Wi-Fi and Tailscale tiles show the real state", async () => {
  const p = await at(OFF);
  const t = text(page(p));
  assert.match(t, /JumpBoxOffHotspot off\. cp0 is still on Wi-Fi The Wifi and Tailscale\. Turned itself off: no clients for 30 min\./);
  assert.equal(tileText(p, "Wi-Fi"), "The Wifi internet ok");
  assert.equal(tileText(p, "Tailscale"), "Connected your connection");
  assert.equal(tileText(p, "Ethernet"), "No link");
  noContradictions(p);
});

test("screenshot: Home's cp0 Wi-Fi tile and inspector, and 'how you're connected' agree with the header", async () => {
  const p = await at(OFF);
  const t = text(page(p));
  assert.match(t, /Wi-Fi & TailscaleWi-Fi The Wifi · hotspot off · Tailscale connected/);
  assert.match(t, /Hotspot offWi-Fi onTailscale connected/);
  const you = page(p).find((e) => /\bhm-insp\b/.test(e.className));
  assert.equal(kvs(you)["How you're connected"], "via Tailscale");
  page(p).find((e) => /\bhm-tile\b/.test(e.className) && /^Wi-Fi & Tailscale/.test(text(e))).click();
  await settle();
  const k = kvs(page(p).find((e) => /\bhm-insp\b/.test(e.className)));
  assert.equal(k["Wi-Fi"], "The Wifi");
  assert.equal(k["cp0 on Wi-Fi"], "198.51.100.24");
  assert.equal(k["Internet"], "internet ok");
  assert.equal(k["Hotspot"], "off");
  assert.equal(k["Tailscale"], "Connected");
  assert.equal(k["Tailscale address"], "100.64.0.2");
  assert.equal(k["VLANs over Tailscale"], "off");
  assert.ok(!("Uplink" in k) && !("Hotspot clients' internet" in k), "nothing about sharing while the JumpBox is off");
  noContradictions(p);
});

test("screenshot: the JumpBox page says off but cp0 still on Wi-Fi and Tailscale; the auto-off is neutral history", async () => {
  const p = await at(OFF, "#m/jumpbox");
  const t = text(page(p));
  assert.match(t, /JumpBox off: hotspot off\. cp0 is still on Wi-Fi The Wifi and Tailscale\./);
  const note = page(p).find((e) => e.tagName === "P" && /no clients/.test(text(e)));
  assert.equal(text(note), "Turned itself off: no clients for 30 min.");
  assert.equal(note.className, "note");
  assert.equal(tileText(p, "Wi-Fi"), "The Wifi internet ok");
  assert.equal(tileText(p, "Tailscale"), "Connected VLANs over Tailscale: off");
  assert.equal(tileText(p, "Hotspot name"), "JumpBox-B1B8 off");
  noContradictions(p);
});

test("JumpBox on: hotspot + internet for clients, sharing Wi-Fi; header adds the hotspot", async () => {
  const p = await at(ON);
  assert.equal(text(p.doc.getElementById("devsub")), "Wi-Fi The Wifi · hotspot JumpBox-B1B8");
  assert.match(text(page(p)), /JumpBoxOn · 2 clientsWi-Fi: sharing its internet · channel 6/);
  await p.go("#m/jumpbox");
  const t = text(page(p));
  assert.match(t, /On \(hotspot \+ internet for clients\) · Wi-Fi: sharing its internet/);
  assert.ok(!/no clients for/.test(t));
  assert.equal(tileText(p, "Hotspot name"), "JumpBox-B1B8 on · channel 6");
  noContradictions(p);
});

test("Hotspot only: no internet for clients, said once; cp0's own internet still ok", async () => {
  const p = await at(ONLY);
  const t = text(page(p));
  assert.match(t, /JumpBoxHotspot only · 2 clientsNo internet for clients · channel 6/);
  assert.equal(tileText(p, "Wi-Fi"), "The Wifi internet ok");
  await p.go("#m/jumpbox");
  assert.match(text(page(p)), /Hotspot only \(no internet for clients\)/);
  assert.equal(tileText(p, "Wi-Fi"), "The Wifi internet ok");
});

test("a real jumpboxd error stays an error; internet not checked yet says checking, never none", async () => {
  const p = await at(Object.assign({}, OFF, { err: "cannot write /var/lib/jumpbox/last", net: Object.assign({}, NET, { internet: null }) }), "#m/jumpbox");
  assert.deepEqual(red(p), ["cannot write /var/lib/jumpbox/last"]);
  assert.equal(tileText(p, "Wi-Fi"), "The Wifi checking");
  const q = await at(Object.assign({}, OFF, { net: { wifi: { state: "off", ssid: null, addr: null }, ts: { state: "stopped", addr: null, tailnet: null }, internet: null },
    you: { zone: "hotspot", name: "Hotspot", addr: "10.77.0.23" } }));
  assert.equal(text(q.doc.getElementById("devsub")), "no Wi-Fi");
  assert.equal(text(q.doc.getElementById("via")), "via hotspot");
  assert.equal(tileText(q, "Tailscale"), "Stopped");
  assert.equal(tileText(q, "Wi-Fi"), "Not joined");
});
