// The Sub-GHz page and the I/O page's Cap card in the fake DOM. Run: node --test apps/jbweb/tests/test_subghz_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { boot, settle, text, byText } from "./dom.mjs";

const MODS = [{ id: "subghz", title: "Sub-GHz", enabled: true, heavy: true, status: { tool: null, powered: false } }];
const FREQS = [433.05, 433.15, 433.25, 433.35, 433.45, 433.55];
const SWEEP = { tool: "sweep", freqs: FREQS, cur: [-90, -88, -60, -99, -95, -97], peak: [-80, -70, -55, -95, -90, -92],
  avg: [-91, -89, -62, -100, -96, -98], quiet: [0, 3], n: 4, recordings: [{ id: "r1", ts: 1764320000, freq_hz: 433.92e6, baud: 20000, seconds: 0.4, peak: -52 }],
  txlog: [{ ts: 1764320000, who: "10.77.0.5", freq_hz: 433.92e6, dbm: 10, seconds: 2, kind: "carrier", band: "433" }],
  regions: { AE: ["433.05-434.79 MHz SRD, 10 mW, 10% duty", "868.0-868.6 MHz SRD, 25 mW, 1% duty"] }, region: "AE", nfc_dev: false };
const base = (extra = {}) => Object.assign({ "/api/status": { service: "up", host: "cp0" }, "/api/session": { csrf: "tok" },
  "/api/modules": MODS, "/api/m/subghz/status": { tool: "sweep", powered: true, chip: "CC1101 v0x14 on CE1", err: null, region: "AE" },
  "/api/m/subghz/data": SWEEP }, extra);

async function open(routes) {
  const p = boot({ routes, scripts: ["mod/subghz.js"] });
  await settle();
  await p.go("#m/subghz");
  return { p, page: p.doc.getElementById("page") };
}
const calls = (c) => c.getContext("2d").calls.map((x) => x[0]);
const pane = (page, title) => page.find((e) => e.tagName === "SECTION" && e.find((x) => x.tagName === "H2" && text(x) === title)) ||
  page.find((e) => e.tagName === "SECTION" && text(e).startsWith(title));

test("tabs: six tools, one pane shown at a time; the status bar says what runs", async () => {
  const { page } = await open(base());
  const tabs = page.find((e) => e.getAttribute && e.getAttribute("role") === "tablist");
  assert.deepEqual(tabs.children.map(text), ["Spectrum", "Monitor", "Sensors", "Range", "Transmit", "NFC"]);
  assert.match(text(page), /Running: sweep · Cap powered \(CC1101 v0x14 on CE1\) · region AE/);
  const shown = () => tabs.parentNode.children.filter((c) => c.tagName === "DIV" && !c.hidden && c !== tabs && !c.classList.contains("bar"));
  assert.equal(byText(tabs, "button", "Spectrum").getAttribute("aria-selected"), "true");
  await byText(tabs, "button", "Monitor").click();
  assert.equal(byText(tabs, "button", "Monitor").getAttribute("aria-selected"), "true");
  assert.equal(shown().length, 1);
  assert.match(text(shown()[0]), /Activity monitor.*Export CSV.*Your recordings/);
  await byText(tabs, "button", "Sensors").click();
  assert.match(text(shown()[0]), /Fixed-code remotes.*Nexus.*Acurite 592TXR.*Fine Offset WH24/);
  await byText(tabs, "button", "NFC").click();
  assert.match(text(shown()[0]), /add dtoverlay=spi0-spidev2-gpio22-overlay/);
  assert.equal(byText(page, "button", "Read tag").disabled, true);
});

test("charts draw from fake sweep data and from live frames; the quietest channels are named", async () => {
  const { p, page } = await open(base());
  const [spec, fall] = page.all((e) => e.tagName === "CANVAS");
  assert.ok(calls(spec).includes("lineTo"), "spectrum lines drawn");
  assert.ok(calls(spec).filter((c) => c === "fillRect").length >= 2, "quiet marks drawn");
  assert.match(text(page), /Quietest: 433\.050 MHz \(-91 dBm avg\), 433\.350 MHz \(-100 dBm avg\)/);
  const before = calls(fall).length;
  p.sandbox.sse.emit("subghz", { t: "sweep", cur: [-90, -90, -50, -90, -90, -90], n: 5 });
  assert.ok(calls(fall).length > before, "waterfall row added");
  assert.ok(calls(fall).includes("drawImage"), "waterfall scrolls");
  await byText(page, "button", "Monitor").click();
  const rssi = page.all((e) => e.tagName === "CANVAS")[2];
  const n = calls(rssi).length;
  p.sandbox.sse.emit("subghz", { t: "rssi", v: [-80, -79, -40] });
  assert.ok(calls(rssi).length > n);
});

test("transmit: asks the server, confirms with the band and the log note, then starts with confirm", async () => {
  const posted = [];
  const { p, page } = await open(base({
    "POST /api/m/subghz/tx_check": (b) => { posted.push(["check", b]); return { ok: true, band: "433.05-434.79 MHz SRD, 10 mW, 10% duty", max_dbm: 10, seconds: 2, duty_left_s: 358 }; },
    "POST /api/m/subghz/start": (b) => { posted.push(["start", b]); return { ok: true, tool: "tx" }; } }));
  await byText(page, "button", "Transmit").click();
  assert.match(text(page), /433\.05-434\.79 MHz SRD, 10 mW, 10% duty.*868\.0-868\.6 MHz SRD/);
  assert.match(text(page), /10\.77\.0\.5.*433\.920 MHz.*10 dBm.*carrier/);
  const run = byText(page, "button", "Transmit…").click();
  await settle();
  const dlg = p.doc.body.find((e) => e.tagName === "DIALOG" && e.getAttribute("role") === "alertdialog");
  assert.match(text(dlg), /Transmit a carrier on 433\.920 MHz at 0 dBm for 2 s\? Band: 433\.05-434\.79 MHz SRD, 10 mW, 10% duty \(358 s left this hour\)\. It is logged with your address\./);
  await byText(dlg, "button", "Transmit").click();
  await run;
  await settle();
  assert.deepEqual(posted.map((x) => x[0]), ["check", "start"]);
  assert.deepEqual(posted[1][1], { tool: "tx", kind: "carrier", freq_mhz: 433.92, dbm: 0, seconds: 2, confirm: true });
});

test("transmit refused: the server's reason shows, nothing starts", async () => {
  let started = 0;
  const { p, page } = await open(base({
    "POST /api/m/subghz/tx_check": { status: 403, body: { err: "915.000 MHz is not a transmit band in region AE. Allowed: 433.05-434.79 MHz SRD, 10 mW, 10% duty", refused: true } },
    "POST /api/m/subghz/start": () => { started++; return { ok: true }; } }));
  await byText(page, "button", "Transmit").click();
  const f = page.find((e) => e.tagName === "INPUT" && e.getAttribute("value") === "433.92" && !e.parentNode.parentNode.hidden &&
    text(e.parentNode).startsWith("Frequency") && /Test transmit/.test(text(e.parentNode.parentNode)));
  f.value = "915";
  await byText(page, "button", "Transmit…").click();
  await settle();
  assert.equal(started, 0);
  assert.equal(p.doc.body.find((e) => e.tagName === "DIALOG" && e.open), undefined);
  assert.match(text(page), /915\.000 MHz is not a transmit band in region AE\. Allowed: 433\.05-434\.79 MHz/);
});

