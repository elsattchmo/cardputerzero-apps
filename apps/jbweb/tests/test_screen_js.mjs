// The screen mirror page in a stub DOM. Run: node --test apps/jbweb/tests/test_screen_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";
import fs from "node:fs";
import { stubUi } from "./stub_ui.mjs";
import zlib from "node:zlib";

function loadPage({ status = { viewers: 0, max: 2, keys: true } } = {}) {
  const els = [], sockets = [], timers = [], drawn = [], tm = [], docL = {};
  let pageFn = null;
  const h = (tag, attrs = {}, ...kids) => {
    const e = { tag, attrs, kids, hidden: "hidden" in attrs, textContent: attrs.text || "", listeners: {}, width: 0, height: 0,
      disabled: false, classList: { toggle() {} },
      addEventListener(t, f) { this.listeners[t] = f; }, append() {}, focus() {} };
    if (tag === "canvas") Object.assign(e, { getBoundingClientRect: () => ({ left: 0, top: 0, width: 2 * e.width, height: 2 * e.height }),
      setPointerCapture() {} });   // drawn at twice its pixels
    if (tag === "canvas") e.getContext = () => ({
      createImageData: (w, hh) => ({ width: w, height: hh, data: new Uint8ClampedArray(w * hh * 4) }),
      putImageData: (img) => drawn.push(img),
    });
    els.push(e);
    return e;
  };
  class WebSocket {
    constructor(url, protos) { this.url = url; this.protos = protos; this.readyState = 1; this.sent = []; this.closed = false; sockets.push(this); }
    send(d) { this.sent.push(d); }
    close() { this.closed = true; }
  }
  const sandbox = {
    jbw: { page: (_n, fn) => { pageFn = fn; }, h, ui: stubUi(h), api: async () => ({ ok: true, j: status }), csrf: () => "x" },
    location: { protocol: "http:", host: "cp0" },
    WebSocket, TextEncoder, TextDecoder, Blob, Response, DecompressionStream, Uint8Array, Uint8ClampedArray,
    document: { visibilityState: "visible", addEventListener: (t, f) => { docL[t] = f; }, removeEventListener: () => {} },
    setTimeout: (f, ms) => { timers.push(f); tm.push({ f, ms, off: false }); return tm.length; }, clearTimeout: (id) => { if (tm[id - 1]) tm[id - 1].off = true; },
  };
  vm.runInNewContext(fs.readFileSync(new URL("../static/mod/screen.js", import.meta.url), "utf8"), sandbox);
  const cleanup = pageFn({ append() {} });
  return { els, sockets, timers, tm, drawn, cleanup, sandbox,
           start: () => els.find((e) => e.textContent === "Start mirror").listeners.click(),
           hide: (v) => { sandbox.document.visibilityState = v; docL.visibilitychange(); },
           panel: () => els.find((e) => e.tag === "div" && "hidden" in e.attrs), status: () => els.find((e) => e.attrs.role === "status").textContent,
           button: (t) => els.find((e) => e.tag === "button" && e.textContent === t),
           canvas: () => els.find((e) => e.tag === "canvas") };
}

const flush = () => new Promise((r) => setTimeout(r, 20));
const ctrl = (o) => { const b = new TextEncoder().encode(JSON.stringify(o)), u = new Uint8Array(b.length + 1); u.set(b, 1); return { data: u.buffer }; };
const frame = (px) => { const z = zlib.deflateSync(Buffer.from(new Uint16Array(px).buffer)), u = new Uint8Array(z.length + 1); u[0] = 1; u.set(z, 1); return { data: u.buffer }; };
const sent = (ws) => ws.sent.map((m) => JSON.parse(new TextDecoder().decode(m.subarray(1))));

test("connects with the CSRF subprotocol and draws inflated RGB565 frames", async () => {
  const p = loadPage();
  p.start();
  const ws = p.sockets[0];
  assert.equal(ws.url, "ws://cp0/api/m/screen/ws");
  assert.deepEqual([...ws.protos], ["jbw.x"]);
  ws.onopen();
  ws.onmessage(ctrl({ size: [2, 1], control: null, keys: true }));
  assert.equal(p.canvas().width, 2);
  assert.equal(p.canvas().height, 1);
  ws.onmessage(frame([0xF800, 0xFFFF]));
  for (let i = 0; i < 100 && !p.drawn.length; i++) await flush();   // inflating is async
  assert.equal(p.drawn.length, 1);
  assert.deepEqual([...p.drawn[0].data], [255, 0, 0, 255, 255, 255, 255, 255]);
  assert.equal(p.status(), "watching");
});

test("take control, keypad presses and releases, typed keys while focused", async () => {
  const p = loadPage();
  p.start();
  const ws = p.sockets[0];
  ws.onopen();
  ws.onmessage(ctrl({ size: [2, 1], control: null, keys: true }));
  p.button("Take control").listeners.click();
  assert.deepEqual(sent(ws).at(-1), { control: true });
  ws.onmessage(ctrl({ control: "you" }));
  assert.equal(p.status(), "you have control");
  p.button("↑").listeners.pointerdown({ preventDefault() {} });
  p.button("↑").listeners.pointerup({ preventDefault() {} });
  p.button("Esc").listeners.pointerdown({ preventDefault() {} });
  p.button("Esc").listeners.pointerup({ preventDefault() {} });
  let stopped = 0;
  const ev = (key, extra = {}) => ({ key, repeat: false, ctrlKey: false, metaKey: false, altKey: false, preventDefault() { stopped++; }, ...extra });
  p.canvas().listeners.keydown(ev("A"));
  p.canvas().listeners.keyup(ev("A"));
  p.canvas().listeners.keydown(ev("A", { repeat: true }));   // the browser's auto-repeat: not sent
  p.canvas().listeners.keydown(ev("r", { ctrlKey: true }));   // the browser's shortcuts stay the browser's
  assert.deepEqual(sent(ws).slice(1), [{ key: "ArrowUp", down: true }, { key: "ArrowUp", down: false },
    { key: "Escape", down: true }, { key: "Escape", down: false }, { key: "A", down: true }, { key: "A", down: false }]);
  assert.equal(stopped, 3);
  p.button("Release control").listeners.click();
  assert.deepEqual(sent(ws).at(-1), { control: false });
});

test("on the CYD, the controller's pointer is its touchscreen, in the picture's pixels", async () => {
  const p = loadPage();
  p.start();
  const ws = p.sockets[0];
  ws.onopen();
  ws.onmessage(ctrl({ size: [10, 8], control: null, keys: true, apps: true, screen: "cp0" }));
  const c = p.canvas(), at = (x, y, t = 0) => ({ clientX: x, clientY: y, timeStamp: t, pointerId: 1, type: "pointerdown", preventDefault() {} });
  c.listeners.pointerdown(at(4, 4));   // no control: nothing
  p.button("Take control").listeners.click();
  ws.onmessage(ctrl({ control: "you" }));
  c.listeners.pointerdown(at(4, 4));   // cp0 shown: nothing (its keys only)
  ws.onmessage(ctrl({ screen: "cyd", size: [10, 8] }));
  const n = ws.sent.length;
  c.listeners.pointerdown(at(5, 7, 100));
  c.listeners.pointermove({ ...at(9, 7, 110), type: "pointermove" });   // within 40 ms: skipped
  c.listeners.pointermove({ ...at(99, 7, 200), type: "pointermove" });  // off the picture: clamped to its edge
  c.listeners.pointerup({ ...at(99, 7, 210), type: "pointerup" });
  c.listeners.pointerup({ ...at(1, 1, 300), type: "pointerup" });   // no touch down: nothing
  assert.deepEqual(sent(ws).slice(n), [{ touch: [2, 3, true] }, { touch: [9, 3, true] }, { touch: [9, 3, false] }]);
});

test("keys are not sent without control", async () => {
  const p = loadPage();
  p.start();
  const ws = p.sockets[0];
  ws.onopen();
  ws.onmessage(ctrl({ size: [2, 1], control: "other", keys: true }));
  assert.equal(p.status(), "watching; another viewer has control");
  p.button("Enter").listeners.pointerdown({ preventDefault() {} });
  p.canvas().listeners.keydown({ key: "a", repeat: false, preventDefault() {} });
  assert.equal(ws.sent.length, 0);
});

test("a drop reconnects and asks for control again", async () => {
  const p = loadPage();
  p.start();
  const ws = p.sockets[0];
  ws.onopen();
  ws.onmessage(ctrl({ size: [2, 1], control: null, keys: true }));
  p.button("Take control").listeners.click();
  ws.onmessage(ctrl({ control: "you" }));
  ws.onclose();
  assert.equal(p.status(), "reconnecting…");
  p.tm.find((t) => t.ms === 2000).f();
  const ws2 = p.sockets[1];
  ws2.onopen();
  assert.deepEqual(sent(ws2), [{ control: true }]);
});

test("refused: the status explains; leaving the page closes", async () => {
  const p = loadPage({ status: { viewers: 2, max: 2, keys: true } });
  p.start();
  p.sockets[0].onclose();
  await flush();
  assert.equal(p.status(), "2 viewers are watching already");
  assert.equal(p.tm.filter((t) => t.ms === 2000).length, 0);
  assert.equal(p.button("Start mirror").disabled, false);   // failed: ready to try again
  const q = loadPage();
  q.start();
  q.cleanup();
  assert.equal(q.sockets[0].closed, true);
});

test("opening the page starts nothing; Start mirror connects (busy until the first frame), Stop closes", async () => {
  const p = loadPage();
  assert.equal(p.sockets.length, 0);
  assert.equal(p.panel().hidden, true);                  // no control buttons yet
  p.button("Start mirror").listeners.click();
  assert.equal(p.sockets.length, 1);
  assert.equal(p.button("Connecting…").disabled, true);
  assert.equal(p.status(), "Connecting…");
  p.sockets[0].onopen();
  p.sockets[0].onmessage(ctrl({ size: [2, 1], control: null, keys: true }));
  assert.equal(p.panel().hidden, false);
  assert.equal(p.status(), "watching");
  p.button("Stop").listeners.click();
  assert.equal(p.sockets[0].closed, true);
  assert.equal(p.panel().hidden, true);
  assert.equal(p.button("Start mirror").disabled, false);
  p.sockets[0].onclose();                                // no reconnect after Stop
  assert.equal(p.tm.filter((t) => t.ms === 2000).length, 0);
});

test("a hidden page stops the mirror at once; a visible one does nothing", async () => {
  const p = loadPage();
  p.hide("hidden");                                      // not mirroring: nothing to stop
  assert.equal(p.status(), "Stopped. Press Start mirror to watch.");
  p.start();
  p.sockets[0].onopen();
  p.sockets[0].onmessage(ctrl({ size: [2, 1], control: null, keys: true }));
  p.hide("hidden");
  assert.equal(p.sockets[0].closed, true);
  assert.equal(p.status(), "Stopped because the page was hidden");
});

test("10 minutes without a key or tap stops it with a note; a key resets the clock", async () => {
  const p = loadPage();
  p.start();
  const ws = p.sockets[0];
  ws.onopen();
  ws.onmessage(ctrl({ size: [2, 1], control: "you", keys: true }));
  const first = p.tm.find((t) => t.ms === 600000 && !t.off);
  p.button("Enter").listeners.pointerdown({ preventDefault() {} });
  assert.equal(first.off, true);
  p.tm.filter((t) => t.ms === 600000 && !t.off).at(-1).f();
  assert.equal(ws.closed, true);
  assert.equal(p.status(), "Stopped: no key or tap for 10 minutes");
});

test("Apps mode: a cp0 / CYD selector sends the choice, follows the site's size and screen, and shows a refusal", async () => {
  const p = loadPage();
  const pick = () => p.els.find((e) => e.attrs["aria-label"] === "Screen shown");
  p.start();
  const ws = p.sockets[0];
  ws.onopen();
  ws.onmessage(ctrl({ size: [2, 1], control: null, keys: true, apps: false, screen: "cp0" }));
  assert.equal(pick().hidden, true);                    // outside Apps mode: no selector
  ws.onmessage(ctrl({ size: [2, 1], control: null, keys: true, apps: true, screen: "cp0" }));
  assert.equal(pick().hidden, false);
  assert.deepEqual(pick().kids.map((o) => [o.attrs.value, o.textContent]), [["cp0", "cp0"], ["cyd", "CYD"]]);
  pick().value = "cyd";
  pick().listeners.change();
  assert.deepEqual(sent(ws).at(-1), { screen: "cyd" });
  ws.onmessage(ctrl({ size: [6, 3], screen: "cyd", control: null, keys: true }));
  assert.equal(p.canvas().width, 6);
  assert.equal(pick().value, "cyd");
  assert.equal(pick().hidden, false);
  ws.onmessage(ctrl({ size: [2, 1], screen: "cp0", control: null, keys: true, err: "the CYD's screen is gone (Apps mode ended)" }));
  assert.equal(pick().value, "cp0");
  assert.equal(p.status(), "the CYD's screen is gone (Apps mode ended)");
});
