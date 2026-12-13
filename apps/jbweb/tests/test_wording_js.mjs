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
const tileOf = (p, k) => page(p).find((e) => /(^|\s)tile(\s|$)/.test(e.className) && text(e.find((x) => x.className === "k")) === k);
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

test("screenshot: Home's Connections card says how cp0 is reached and its internet; the tiles show the real state", async () => {
  const p = await at(OFF);
  const t = text(page(p));
  assert.match(t, /ConnectionsInTailscaleOutWi-Fi The Wifi → internet ok/);   // JumpBox off: cp0's own internet
  assert.equal(tileText(p, "Wi-Fi"), "The Wifi internet ok");
  assert.equal(tileText(p, "Tailscale"), "On 100.64.0.2");
  assert.equal(tileText(p, "Ethernet"), "No cable");
  assert.equal(tileText(p, "Hotspot"), "Off tap: hotspot on");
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
  assert.equal(tileText(p, "Hotspot"), "On · 2 JumpBox-B1B8");
  await p.go("#m/jumpbox");
  const t = text(page(p));
  assert.match(t, /On \(hotspot \+ internet for clients\) · Wi-Fi: sharing its internet/);
  assert.ok(!/no clients for/.test(t));
  assert.equal(tileText(p, "Hotspot name"), "JumpBox-B1B8 on · channel 6");
  noContradictions(p);
});

test("JumpBox on through the phone: the uplink is named, never 'No internet to share'", async () => {
  for (const [uplink, label, up] of [["phone-bt", "Phone \\(Bluetooth\\)", "phone BT"], ["phone-hotspot", "Phone \\(hotspot\\)", "phone hotspot"]]) {
    const p = await at(Object.assign({}, ON, { uplink }));
    assert.match(text(page(p)), new RegExp("Out" + up + " → internet ok"));   // Home's Out line
    await p.go("#m/jumpbox");
    assert.match(text(page(p)), new RegExp(label + ": sharing its internet"));
    assert.ok(!/No internet to share/.test(text(page(p))));
  }
});

test("Hotspot only: no internet for clients, said once; cp0's own internet still ok", async () => {
  const p = await at(ONLY);
  assert.match(text(page(p)), /OutWi-Fi The Wifi → internet ok/);   // jumpboxd tracks no uplink: cp0's own internet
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
  assert.equal(tileText(q, "Tailscale"), "Off");
  assert.equal(tileText(q, "Wi-Fi"), "Not joined tap: networks");
});

// words.radioRisk: would turning a radio off cut this browser off, and is there another way back in
test("radioRisk: over Wi-Fi it warns, strong only when nothing else is up; other ways in; Bluetooth alike", async () => {
  const { jbw } = await at(OFF);
  const risk = (radio, st) => { const r = jbw.words.radioRisk(radio, st); return r && JSON.parse(JSON.stringify(r)); };   // out of the vm realm
  const strong = " No other way in is up: the only way back is the Cardputer's screen.";
  const WIFI = "You're connected over Wi-Fi: this page will stop working.";
  assert.deepEqual(risk("wifi", { you: { zone: "wifi" }, eth: { up: true } }), { strong: false, text: WIFI });
  assert.deepEqual(risk("wifi", { you: { zone: "wifi" }, eth: { up: false } }), { strong: true, text: WIFI + strong });
  assert.deepEqual(risk("wifi", { you: { zone: "hotspot" }, usb: 1 }), { strong: false, text: WIFI });
  assert.deepEqual(risk("wifi", { you: { zone: "wifi" }, phone_bt: "10.0.0.2" }).strong, false, "the other radio's link is a way in");
  assert.equal(risk("wifi", { you: { zone: "eth" }, eth: { up: true } }), null);
  assert.equal(risk("wifi", { you: { zone: "phone" }, phone_hs: "-", phone_bt: "10.0.0.2" }), null, "the phone link is Bluetooth");
  assert.equal(risk("wifi", { you: { zone: "phone" }, phone_hs: "192.0.2.2" }).strong, true);
  assert.equal(risk("wifi", { you: { zone: "tailscale" }, uplink: "wired" }), null);
  assert.equal(risk("wifi", { you: { zone: "tailscale" }, uplink: "wifi" }).strong, true, "Tailscale riding Wi-Fi alone");
  assert.equal(risk("wifi", { you: { zone: "bluetooth" } }), null);
  assert.equal(risk("bt", { you: { zone: "bluetooth" } }).text, "You're connected over Bluetooth: this page will stop working." + strong);
  assert.equal(risk("bt", { you: { zone: "tailscale" }, uplink: "phone-bt", net: NET }).strong, false, "Wi-Fi is up");
  assert.equal(risk("bt", { you: { zone: "wifi" } }), null);
});

test("ajState: Bluetooth's waiting is the back-off (no phone found), Wi-Fi's the idle rule", async () => {
  const { jbw } = await at(OFF);
  assert.equal(jbw.words.ajState("waiting", "", "Bluetooth"), "No preferred phone found: trying again soon");
  assert.equal(jbw.words.ajState("waiting", "", "Wi-Fi"), "Waiting: the link is in use");
});
