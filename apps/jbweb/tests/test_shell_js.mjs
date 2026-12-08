// The web shell page in a stub DOM. Run: node --test apps/jbweb/tests/test_shell_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";
import fs from "node:fs";
import { stubUi } from "./stub_ui.mjs";

function loadPage({ status = { sessions: 0, max: 2, helper: true } } = {}) {
  const els = [], sockets = [], timers = [], terms = [], docL = {}, tm = [];
  let pageFn = null;
  const h = (tag, attrs = {}, ...kids) => {
    const e = { tag, attrs, kids, hidden: "hidden" in attrs, textContent: attrs.text || "", listeners: {}, on: false,
      classList: { toggle(_c, v) { e.on = !!v; }, remove() { e.on = false; } },
      addEventListener(t, f) { this.listeners[t] = f; }, append() {}, clientWidth: 800, clientHeight: 400 };
    els.push(e);
    return e;
  };
  class WebSocket {
    constructor(url, protos) { this.url = url; this.protos = protos; this.readyState = 1; this.sent = []; this.closed = false; sockets.push(this); }
    send(d) { this.sent.push(d); }
    close() { this.closed = true; }
  }
  class Terminal {
    constructor(opts) { this.opts = opts; this.cols = 80; this.rows = 24; this.out = []; this.modes = { applicationCursorKeysMode: false }; terms.push(this); }
    open(el) { this.el = el; }
    onData(f) { this.data = f; }
    onResize(f) { this.resized = f; }
    write(b) { this.out.push(new TextDecoder().decode(b)); }
    focus() {}
    reset() { this.out = []; }
    dispose() { this.disposed = true; }
  }
  const sandbox = {
    jbw: { page: (_n, fn) => { pageFn = fn; }, h, ui: stubUi(h), api: async () => ({ ok: true, j: status }), csrf: () => "x" },
    window: { Terminal },
    document: { adoptedStyleSheets: [], visibilityState: "visible", addEventListener: (t, f) => { docL[t] = f; }, removeEventListener: () => {} },
    CSSStyleSheet: class { replaceSync() {} },
    MutationObserver: class { observe() {} disconnect() {} },
    ResizeObserver: class { observe() {} disconnect() {} },
    location: { protocol: "https:", host: "cp0" },
    WebSocket, TextEncoder, TextDecoder, Date,
    setTimeout: (f, ms) => { timers.push(f); tm.push({ f, ms, off: false }); return tm.length; }, clearTimeout: (id) => { if (tm[id - 1]) tm[id - 1].off = true; },
  };
  vm.runInNewContext(fs.readFileSync(new URL("../static/mod/shell.js", import.meta.url), "utf8"), sandbox);
  const cleanup = pageFn({ append() {} });
  const flush0 = () => new Promise((r) => setTimeout(r, 0));
  const hide = (v) => { sandbox.document.visibilityState = v; docL.visibilitychange(); };
  return { els, sockets, timers, tm, terms, cleanup, hide, sandbox,
           open: async () => { els.find((e) => e.textContent === "Open shell").listeners.click(); await flush0(); }, status: () => els.find((e) => e.attrs.role === "status").textContent,
           button: (t) => els.find((e) => e.tag === "button" && e.textContent === t) };
}

const flush = () => new Promise((r) => setTimeout(r, 0));
const ctrl = (o) => { const b = new TextEncoder().encode(JSON.stringify(o)), u = new Uint8Array(b.length + 1); u.set(b, 1); return { data: u.buffer }; };
const out = (s) => { const b = new TextEncoder().encode(s), u = new Uint8Array(b.length + 1); u[0] = 1; u.set(b, 1); return { data: u.buffer }; };
const sentCtrl = (ws) => ws.sent.filter((m) => m[0] === 0).map((m) => JSON.parse(new TextDecoder().decode(m.subarray(1))));
const sentKeys = (ws) => ws.sent.filter((m) => m[0] === 1).map((m) => new TextDecoder().decode(m.subarray(1))).join("");

test("connects with the CSRF subprotocol, sends its size first, says connected", async () => {
  const p = loadPage();
  await p.open();
  const ws = p.sockets[0];
  assert.equal(ws.url, "wss://cp0/api/m/shell/ws");
  assert.deepEqual([...ws.protos], ["jbw.x"]);
  ws.onopen();
  assert.deepEqual(sentCtrl(ws), [{ size: [80, 24] }]);
  ws.onmessage(ctrl({ token: "t1" }));
  assert.equal(p.status(), "connected");
});

test("output goes to the terminal, keystrokes and resizes to the site", async () => {
  const p = loadPage();
  await p.open();
  const ws = p.sockets[0], term = p.terms[0];
  ws.onopen();
  ws.onmessage(ctrl({ token: "t1" }));
  ws.onmessage(out("pi@cp0:~ $ "));
  assert.deepEqual(term.out, ["pi@cp0:~ $ "]);
  term.data("ls\r");
  assert.equal(sentKeys(ws), "ls\r");
  term.resized({ cols: 100, rows: 30 });
  assert.deepEqual(sentCtrl(ws).at(-1), { size: [100, 30] });
});

test("a drop reconnects with the token and the held output arrives", async () => {
  const p = loadPage();
  await p.open();
  const ws = p.sockets[0];
  ws.onopen();
  ws.onmessage(ctrl({ token: "t 1" }));
  ws.onclose();
  assert.equal(p.status(), "reconnecting…");
  assert.equal(p.timers.length, 1);
  p.timers.shift()();
  const ws2 = p.sockets[1];
  assert.equal(ws2.url, "wss://cp0/api/m/shell/ws?resume=t%201");
  ws2.onopen();
  ws2.onmessage(ctrl({ token: "t 1" }));
  ws2.onmessage(out("held"));
  assert.equal(p.status(), "connected");
  assert.deepEqual(p.terms[0].out, ["held"]);
  ws2.onclose();                                        // still failing while the link is down: keeps trying
  p.timers.shift()();
  p.sockets[2].onclose();
  assert.equal(p.timers.length, 1);
  assert.equal(p.status(), "reconnecting…");
});

test("ended: says why and stops reconnecting", async () => {
  const p = loadPage();
  await p.open();
  const ws = p.sockets[0];
  ws.onopen();
  ws.onmessage(ctrl({ token: "t1" }));
  ws.onmessage(ctrl({ ended: "shell exited" }));
  ws.onclose();
  assert.equal(p.status(), "ended: shell exited");
  assert.equal(p.timers.length, 0);
});

test("refused before it opened: the status explains", async () => {
  const p = loadPage({ status: { sessions: 2, max: 2, helper: true } });
  await p.open();
  p.sockets[0].onclose();
  await flush();
  assert.equal(p.status(), "ended: 2 shells are open already");
  const q = loadPage({ status: { sessions: 0, max: 2, helper: false } });
  await q.open();
  q.sockets[0].onclose();
  await flush();
  assert.equal(q.status(), "ended: the shell helper is not running on the Cardputer");
});

test("phone keys: Esc, arrows, and Ctrl then a letter", async () => {
  const p = loadPage();
  await p.open();
  const ws = p.sockets[0];
  ws.onopen();
  p.button("Esc").listeners.click();
  p.button("↑").listeners.click();
  p.terms[0].modes.applicationCursorKeysMode = true;    // nano, less: the other arrow sequence
  p.button("↑").listeners.click();
  p.button("Ctrl").listeners.click();
  assert.equal(p.button("Ctrl").on, true);
  p.terms[0].data("c");
  p.terms[0].data("c");
  assert.equal(sentKeys(ws), "\x1b\x1b[A\x1bOA\x03c");
  assert.equal(p.button("Ctrl").on, false);
});

test("New session ends the old one and starts afresh; leaving the page ends it", async () => {
  const p = loadPage();
  await p.open();
  const ws = p.sockets[0];
  ws.onopen();
  ws.onmessage(ctrl({ token: "t1" }));
  p.button("New session").listeners.click();
  assert.deepEqual(sentCtrl(ws).at(-1), { end: true });
  assert.equal(ws.closed, true);
  ws.onclose();                                         // the old socket's close: no resume of it
  assert.equal(p.timers.length, 0);
  const ws2 = p.sockets[1];
  assert.equal(ws2.url, "wss://cp0/api/m/shell/ws");
  ws2.onopen();
  p.cleanup();
  assert.deepEqual(sentCtrl(ws2).at(-1), { end: true });
  assert.equal(p.terms[0].disposed, true);
});

test("opening the page starts nothing; Open shell connects, Close shell ends it", async () => {
  const p = loadPage();
  await flush();
  assert.equal(p.sockets.length, 0);
  assert.equal(p.terms.length, 0);
  assert.equal(p.button("Open shell").hidden, false);
  p.button("Open shell").listeners.click();
  assert.equal(p.button("Connecting…").disabled, true);   // busy until connected or failed
  assert.equal(p.status(), "Connecting…");
  await flush();
  assert.equal(p.sockets.length, 1);
  p.sockets[0].onopen();
  p.sockets[0].onmessage(ctrl({ token: "t1" }));
  assert.equal(p.button("Open shell").hidden, true);
  p.button("Close shell").listeners.click();
  assert.deepEqual(sentCtrl(p.sockets[0]).at(-1), { end: true });
  assert.equal(p.sockets[0].closed, true);
  assert.equal(p.button("Open shell").hidden, false);
  assert.equal(p.button("Open shell").disabled, false);
  p.button("Open shell").listeners.click();             // and it opens again, in the same terminal
  await flush();
  assert.equal(p.sockets.length, 2);
  assert.equal(p.terms.length, 1);
});

test("hidden page: shell kept 60 s, then ended; back sooner it reconnects", async () => {
  const p = loadPage();
  await p.open();
  p.sockets[0].onopen();
  p.sockets[0].onmessage(ctrl({ token: "t1" }));
  p.hide("hidden");
  const hold = p.tm.find((t) => t.ms === 60000 && !t.off);
  assert.ok(hold);
  assert.equal(p.sockets[0].closed, false);              // kept while hidden
  p.sockets[0].onclose();                                // the phone dropped the link
  p.hide("visible");                                     // back within 60 s
  assert.equal(hold.off, true);
  assert.equal(p.sockets.length, 2);
  assert.match(p.sockets[1].url, /resume=t1/);
  p.hide("hidden");
  const hold2 = p.tm.filter((t) => t.ms === 60000 && !t.off).at(-1);
  hold2.f();                                               // 60 s pass
  assert.equal(p.sockets[1].closed, true);
  assert.match(p.status(), /^ended/);
  assert.equal(p.button("Open shell").hidden, false);
});
