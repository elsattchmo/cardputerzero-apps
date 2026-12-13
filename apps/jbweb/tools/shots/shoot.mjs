// Captures the docs screenshots from serve.mjs with headless Edge (or Chrome) over the DevTools protocol.
// Run serve.mjs first, then: node apps/jbweb/tools/shots/shoot.mjs [only-this-name]  -> apps/jbweb/docs/shots/*.png
// BROWSER=<path to msedge.exe or chrome.exe> overrides the browser.
import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const OUT = path.join(HERE, "..", "..", "docs", "shots");
const BASE = "http://127.0.0.1:8799";
const BROWSER = process.env.BROWSER || ["C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe", "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "/usr/bin/chromium", "/usr/bin/google-chrome"].find((b) => fs.existsSync(b));
const PHONE = [430, 900], DESK = [1280, 900];

// scroll the first card whose heading is `title` to the top
const toCard = (title) => `(() => { const h = [...document.querySelectorAll("#page h2")].find((e) => e.textContent.trim() === ${JSON.stringify(title)});
  if (h) window.scrollTo(0, h.closest("section").getBoundingClientRect().top + window.scrollY - 110); })()`;
const click = (sel, text) => `(() => { const b = [...document.querySelectorAll(${JSON.stringify(sel)})].find((e) => e.textContent.trim().startsWith(${JSON.stringify(text)})); if (b) b.click(); })()`;
const inCard = (title, text) => `(() => { const h = [...document.querySelectorAll("#page h2")].find((e) => e.textContent.trim() === ${JSON.stringify(title)});
  const b = h && [...h.closest("section").querySelectorAll("button")].find((e) => e.textContent.trim() === ${JSON.stringify(text)}); if (b) b.click(); })()`;

// name, hash, size, scenario, steps run in order ([js] or a wait in ms)
const SHOTS = [
  ["home", "#", PHONE, "ask", []],
  ["home-desktop", "#", DESK, "ask", []],
  ["home-connectivity", "#", PHONE, "ask", [`window.scrollTo(0, 390)`]],
  ["home-io", "#", PHONE, "ask", [click("button", "I/O & Buses"), 600, `window.scrollTo(0, 390)`]],
  ["more", "#more", PHONE, "ask", []],
  ["jumpbox-page", "#m/jumpbox", PHONE, "ask", []],
  ["cyd-page", "#m/cyd", PHONE, "ask", []],
  ["cyd-settings", "#m/cyd", [430, 1500], "ask", [toCard("Settings")]],
  ["cyd-cast", "#m/cyd", [430, 1300], "on", [inCard("Cast", "Scan"), 800, toCard("Cast")]],
  ["cyd-cast-ask", "#m/cyd", [430, 1300], "ask", [toCard("Cast")]],
  ["cyd-ble", "#m/cyd", PHONE, "ask", [inCard("Bluetooth scan", "Scan"), 800, toCard("Bluetooth scan")]],
  ["power", "#power", PHONE, "ask", [toCard("Critical battery")]],
  ["power-desktop", "#power", DESK, "ask", []],
  ["files-usb", "#", PHONE, "ask", [`jbw.pickRoot = "usb-sda1"; location.hash = "#files"`, 1500]],
  ["maint", "#m/maint", PHONE, "ask", [toCard("Updates")]],
];

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function main() {
  if (!BROWSER) throw new Error("no Edge or Chrome found: set BROWSER");
  fs.mkdirSync(OUT, { recursive: true });
  const prof = fs.mkdtempSync(path.join(os.tmpdir(), "jbshots-"));
  const br = spawn(BROWSER, ["--headless=new", "--remote-debugging-port=9333", "--user-data-dir=" + prof, "--no-first-run", "--hide-scrollbars", "about:blank"], { stdio: "ignore" });
  try {
    let tgt = null;
    for (let i = 0; i < 50 && !tgt; i++) {
      await sleep(200);
      try { tgt = (await (await fetch("http://127.0.0.1:9333/json/list")).json()).find((t) => t.type === "page"); } catch (e) { /* not up yet */ }
    }
    if (!tgt) throw new Error("browser did not start");
    const ws = new WebSocket(tgt.webSocketDebuggerUrl);
    await new Promise((ok) => ws.addEventListener("open", ok));
    let id = 0;
    const wait = {};
    ws.addEventListener("message", (m) => { const j = JSON.parse(m.data); if (j.id && wait[j.id]) { wait[j.id](j); delete wait[j.id]; } });
    const cdp = (method, params = {}) => new Promise((ok) => { const n = ++id; wait[n] = ok; ws.send(JSON.stringify({ id: n, method, params })); });
    const only = process.argv[2];
    for (const [name, hash, [w, hgt], scen, steps] of SHOTS) {
      if (only && name !== only) continue;
      await fetch(BASE + "/__scenario?name=" + scen);
      await cdp("Emulation.setDeviceMetricsOverride", { width: w, height: hgt, deviceScaleFactor: 1.5, mobile: w < 768 });
      await cdp("Page.navigate", { url: "about:blank" });
      await cdp("Page.navigate", { url: BASE + "/" + hash });
      await sleep(2500);
      for (const s of steps) {
        if (typeof s === "number") await sleep(s);
        else await cdp("Runtime.evaluate", { expression: s });
      }
      await sleep(700);
      await cdp("Runtime.evaluate", { expression: `document.getElementById("toasts").replaceChildren()` });   // a done toast would cover the page
      const r = await cdp("Page.captureScreenshot", { format: "png" });
      fs.writeFileSync(path.join(OUT, name + ".png"), Buffer.from(r.result.data, "base64"));
      console.log("wrote", name + ".png");
    }
    ws.close();
  } finally {
    br.kill();
  }
}
main().catch((e) => { console.error(e); process.exit(1); });
