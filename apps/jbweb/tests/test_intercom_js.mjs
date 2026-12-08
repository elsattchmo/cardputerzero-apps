// Pure audio logic of the intercom page. Run: node --test apps/jbweb/tests/test_intercom_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { ulawEncode, ulawDecode, Resampler, resampler, JitterBuffer } from "../static/mod/intercom-dsp.mjs";

test("ulaw matches the Python codec's known values", () => {
  assert.deepEqual([...ulawEncode(Int16Array.of(0, 32767, -32768))], [0xff, 0x80, 0x00]);
  assert.deepEqual([...ulawDecode(Uint8Array.of(0xff, 0x80, 0x00))], [0, 32124, -32124]);
});

test("ulaw round trip stays within the G.711 step", () => {
  for (let v = -32635; v <= 32635; v += 13) {
    const b = ulawEncode(Int16Array.of(v))[0];
    const step = 1 << ((((~b) >> 4) & 7) + 3);
    assert.ok(Math.abs(ulawDecode(Uint8Array.of(b))[0] - v) <= step, String(v));
  }
});

test("downsample 48k to 8k keeps length and level across chunks", () => {
  const r = new Resampler(48000, 8000);
  let out = 0, last = 0;
  for (let i = 0; i < 100; i++) {                    // 100 x 128-sample chunks, like an AudioWorklet
    const y = r.process(new Float32Array(128).fill(0.5));
    out += y.length;
    if (y.length) last = y[y.length - 1];
  }
  assert.ok(Math.abs(out - 12800 / 6) <= 1, String(out));
  assert.ok(Math.abs(last - 0.5) < 1e-6);
});

test("upsample 8k to 48k", () => {
  const r = new Resampler(8000, 48000);
  let n = 0;
  for (let i = 0; i < 10; i++) n += r.process(new Float32Array(160)).length;   // 10 x 20 ms
  assert.ok(Math.abs(n - 9600) <= 6, String(n));
});

test("equal rates: no resampler, and Resampler itself is the identity", () => {
  assert.equal(resampler(16000, 16000), null);
  assert.ok(resampler(8000, 48000) instanceof Resampler);
  const x = Float32Array.of(0.1, -0.2, 0.3), y = new Resampler(16000, 16000).process(x);
  assert.deepEqual([...y], [...x]);
  assert.notEqual(y, x);                             // a copy: worklet input buffers are reused
});

test("jitter buffer waits for its target, then plays in order", () => {
  const j = new JitterBuffer(8000, 150, 1500);      // target 1200 samples
  assert.equal(j.target, 150);
  j.push(new Float32Array(600).fill(0.1));
  assert.equal(j.pull(128).every((s) => s === 0), true);   // priming: silence
  j.push(new Float32Array(600).fill(0.2));
  assert.equal(j.pull(600)[0], Math.fround(0.1));
  assert.equal(j.pull(600)[0], Math.fround(0.2));
});

test("jitter buffer fills underruns with silence, raises its target and re-primes to it", () => {
  const j = new JitterBuffer(8000, 150, 1500);
  j.push(new Float32Array(1200).fill(0.3));
  j.pull(1200);
  assert.equal(j.pull(100).every((x) => x === 0), true);
  assert.equal(j.underruns, 1);
  assert.equal(j.target, 300);
  j.push(new Float32Array(1200).fill(0.4));          // 150 ms: not yet the new 300 ms target
  assert.equal(j.pull(10).every((x) => x === 0), true);
  j.push(new Float32Array(1200).fill(0.4));
  assert.equal(j.pull(10)[0], Math.fround(0.4));
});

test("jitter buffer plays a 1.2 s burst after a 1 s stall in full", () => {
  const rate = 16000, f = rate / 50, j = new JitterBuffer(rate, 150, 1500);
  for (let i = 0; i < 10; i++) j.push(new Float32Array(f).fill(0.5));   // 200 ms, plays
  for (let i = 0; i < 50 + 10; i++) j.pull(f);       // the 200 ms, then a 1 s stall
  j.push(new Float32Array(rate * 1.2).fill(0.7));    // the stalled audio arrives at once
  assert.equal(j.dropped, 0);
  let played = 0;
  for (let i = 0; i < 60; i++) played += j.pull(f).filter((x) => x === Math.fround(0.7)).length;
  assert.equal(played, rate * 1.2);
  assert.equal(j.dropped, 0);
});

test("jitter buffer never drops a steady stream at the right rate", () => {
  const rate = 16000, f = rate / 50, j = new JitterBuffer(rate, 150, 1500);
  for (let i = 0; i < 50 * 60; i++) { j.push(new Float32Array(f).fill(0.1)); j.pull(128); j.pull(f - 128); }
  assert.equal(j.dropped, 0);
});

test("jitter buffer target grows on underruns up to 2 s and decays after 10 s of clean playback", () => {
  const rate = 8000, j = new JitterBuffer(rate, 150, 1500);
  for (let k = 0; k < 15; k++) {                     // prime, play out, run dry
    while (j.target * rate / 1000 > j.size) j.push(new Float32Array(80));
    j.pull(j.size + 1);
  }
  assert.equal(j.underruns, 15);
  assert.equal(j.target, 2000);                      // capped: bursty OT wireless stalls for seconds
  const play = (secs) => { for (let i = 0; i < secs * 100; i++) { j.push(new Float32Array(80)); j.pull(80); } };
  while (j.size < 2 * rate) j.push(new Float32Array(80));
  play(9.9);
  assert.equal(j.target, 2000);
  play(0.2);
  assert.equal(j.target, 1950);
  play(10 * 37);
  assert.equal(j.target, 150);                       // floor
  assert.equal(j.underruns, 15);
});

test("jitter buffer drops the oldest beyond target + 1500 ms, down to the target", () => {
  const j = new JitterBuffer(8000, 150, 1500);       // drops above 13200 samples, down to 1200
  for (let i = 0; i < 20; i++) j.push(new Float32Array(800).fill(i / 20));
  assert.equal(j.dropped, 12400);                    // the 17th frame overflowed: cut to 1200, then 3 more came
  assert.equal(j.size, 3600);
  const rest = j.pull(j.size);
  assert.equal(rest[0], Math.fround(15 / 20));       // late frames went, newest kept
  assert.equal(rest[rest.length - 1], Math.fround(19 / 20));
});

// The page itself, in a stub DOM: a refused resume must free the mic and stop reconnecting (review I4).
import vm from "node:vm";
import fs from "node:fs";
import { stubUi } from "./stub_ui.mjs";

function loadPage({ secure = true, rate = 8000 } = {}) {
  const els = [], sockets = [], timers = [], intervals = [], ctxs = [], track = { stopped: false, stop() { this.stopped = true; } };
  let pageFn = null, ctxClosed = 0;
  const clock = { t: 0 };
  const onFns = {};
  const h = (tag, attrs = {}, ..._kids) => {
    const e = { tag, attrs, hidden: "hidden" in attrs, textContent: attrs.text || "", value: attrs.value, listeners: {},
      classList: { toggle() {} }, addEventListener(t, f) { this.listeners[t] = f; }, append() {} };
    els.push(e);
    return e;
  };
  class WebSocket {
    constructor(url, protos) { this.url = url; this.protos = protos; this.readyState = 1; this.sent = []; this.closed = false; sockets.push(this); }
    send(d) { this.sent.push(d); }
    close() { this.closed = true; }
  }
  class AudioContext {
    constructor(opts = {}) {
      this.audioWorklet = { addModule: async () => {} }; this.destination = {}; this.sampleRate = opts.sampleRate || 48000;
      ctxs.push(this);
    }
    createGain() { return { gain: { value: 0 }, connect: (x) => x }; }
    createMediaStreamSource() { return { connect() {} }; }
    close() { ctxClosed++; }
  }
  class AudioWorkletNode { constructor() { this.port = { postMessage() {} }; } connect(x) { return x; } }
  const sandbox = {
    jbw: { page: (_n, fn) => { pageFn = fn; }, h, ui: stubUi(h), api: async () => ({ ok: true, j: { state: "idle", rate } }),
           csrf: () => "x", on: (n, f) => { onFns[n] = f; return () => {}; } },
    window: { isSecureContext: secure },
    location: secure ? { protocol: "https:", host: "cp0", hostname: "cp0" } : { protocol: "http:", host: "10.77.0.1:8780", hostname: "10.77.0.1" },
    navigator: { mediaDevices: { getUserMedia: async () => ({ getTracks: () => [track] }) } },
    WebSocket, AudioContext, AudioWorkletNode, TextEncoder, TextDecoder, performance: { now: () => clock.t },
    setTimeout: (f) => timers.push(f), setInterval: (f, ms) => intervals.push({ f, ms, on: true }), clearInterval: (id) => { if (intervals[id - 1]) intervals[id - 1].on = false; },
  };
  vm.runInNewContext(fs.readFileSync(new URL("../static/mod/intercom.js", import.meta.url), "utf8"), sandbox);
  pageFn({ append() {} });
  return { els, sockets, timers, intervals, track, ctxs, onFns, clock, ctxClosed: () => ctxClosed };
}

const ctrl = (o) => {
  const b = new TextEncoder().encode(JSON.stringify(o)), u = new Uint8Array(b.length + 1);
  u.set(b, 1);
  return { data: u.buffer };
};

test("refused resume: token cleared, mic stopped, no more reconnects", async () => {
  const p = loadPage();
  await p.els.find((e) => e.textContent === "Call site").listeners.click();
  const ws = p.sockets[0];
  await ws.onmessage(ctrl({ state: "connected", token: "t1", rate: 8000, aec: true }));
  ws.onclose();                                       // brief drop: one resume is scheduled
  assert.equal(p.timers.length, 1);
  p.timers.shift()();
  const ws2 = p.sockets[1];
  await ws2.onmessage(ctrl({ err: "Line busy" }));    // the server refuses it
  ws2.onclose();
  assert.equal(p.timers.length, 0);                   // no further reconnect
  assert.equal(p.sockets.length, 2);
  assert.equal(p.track.stopped, true);                // the mic is released
  assert.equal(p.ctxClosed(), 1);
});

const sentCtrl = (ws) => JSON.parse(new TextDecoder().decode(ws.sent[0].subarray(1)));
const flush = () => new Promise((r) => setTimeout(r, 0));

test("secure page with mic, push-to-talk: no echo cancel asked, audio runs at the call rate", async () => {
  const p = loadPage({ rate: 16000 });
  await flush();                                      // the status read sets the rate
  await p.els.find((e) => e.textContent === "Call site").listeners.click();
  p.sockets[0].onopen();
  assert.deepEqual(sentCtrl(p.sockets[0]), { call: "start", talk: false });
  assert.equal(p.ctxs[0].sampleRate, 48000);   // the phone's own rate: no sampleRate forced
});

test("secure page with mic, open line ticked before calling: echo cancel asked", async () => {
  const p = loadPage({ rate: 16000 });
  await flush();
  p.els.find((e) => e.attrs && e.attrs.type === "checkbox").checked = true;
  await p.els.find((e) => e.textContent === "Call site").listeners.click();
  p.sockets[0].onopen();
  assert.deepEqual(sentCtrl(p.sockets[0]), { call: "start", talk: true });
});

// The phone's Wi-Fi sleeps when it sends nothing, and the site's audio then arrives in bursts or not at all
// (seen: fine while the phone mic was open, dropouts as soon as it went quiet). So the page sends a heartbeat
// every 100 ms whatever the mic is doing: 0x04 + the audio frames it has received this call (u32 BE).
test("heartbeat every 100 ms carries the frames received; no reply per frame; count kept across a resume", async () => {
  const p = loadPage({ rate: 8000 });
  await flush();
  await p.els.find((e) => e.textContent === "Call site").listeners.click();
  const ws = p.sockets[0];
  ws.onopen();
  await ws.onmessage(ctrl({ state: "connected", token: "t1", rate: 8000, aec: false }));
  const before = ws.sent.length;
  for (let i = 0; i < 258; i++) ws.onmessage({ data: Uint8Array.of(1, 255, 255).buffer });
  assert.equal(ws.sent.length, before);                // nothing per frame
  const keep = p.intervals.find((i) => i.ms === 100);
  keep.f();
  assert.deepEqual([...ws.sent.at(-1)], [4, 0, 0, 1, 2]);
  ws.onclose();
  assert.equal(keep.on, false);
  p.timers.shift()();                                  // resume: the count goes on
  const ws2 = p.sockets[1];
  ws2.onmessage({ data: Uint8Array.of(1, 255, 255).buffer });
  p.intervals.filter((i) => i.ms === 100 && i.on).at(-1).f();
  assert.deepEqual([...ws2.sent.at(-1)], [4, 0, 0, 1, 3]);
});

test("link line: the site's figures each second, and no reply once the site goes quiet", async () => {
  const p = loadPage({ rate: 8000 });
  await flush();
  await p.els.find((e) => e.textContent === "Call site").listeners.click();
  const ws = p.sockets[0];
  ws.onopen();
  await ws.onmessage(ctrl({ state: "connected", token: "t1", rate: 8000, aec: false }));
  const line = p.els.find((e) => e.attrs.class === "status" && e.attrs["aria-label"] === "Link");
  assert.equal(line.hidden, false);
  await ws.onmessage(ctrl({ link: { got: 100, heard: 50, age: 0 } }));
  assert.equal(line.textContent, "Cardputer ● connected · it gets 100% of its audio to you · it hears you");
  assert.equal(p.els.find((e) => e.attrs.role === "status").textContent, "Connected");   // not a state change
  p.clock.t = 900;
  await ws.onmessage(ctrl({ link: { got: 60, heard: 0, age: 0 } }));
  assert.equal(line.textContent, "Cardputer ● connected · it gets 60% of its audio to you · it hears nothing from you");
  p.clock.t = 3400;                                    // 2.5 s with nothing from the site
  p.intervals.find((i) => i.ms === 100).f();
  assert.equal(line.textContent, "Cardputer ● no reply for 2 s");
  await ws.onmessage(ctrl({ state: "ended", reason: "hung up" }));
  assert.equal(line.hidden, true);
});

test("plain http: start says no talk", async () => {
  const p = loadPage({ secure: false });
  await flush();
  await p.els.find((e) => e.textContent === "Call site").listeners.click();
  p.sockets[0].onopen();
  assert.deepEqual(sentCtrl(p.sockets[0]), { call: "start", talk: false });
});

test("hello at another rate rebuilds the audio at it", async () => {
  const p = loadPage({ rate: 8000 });
  await flush();
  await p.els.find((e) => e.textContent === "Call site").listeners.click();
  await p.sockets[0].onmessage(ctrl({ state: "connected", token: "t1", rate: 16000, aec: true }));
  assert.equal(p.ctxClosed(), 1);
  assert.equal(p.ctxs.at(-1).sampleRate, 48000);
});

test("plain http: links to the https page and the certificate, each explained", () => {
  const p = loadPage({ secure: false });
  const links = p.els.filter((e) => e.tag === "a" && !e.attrs.href.startsWith("#")).map((e) => [e.attrs.href, e.textContent]);
  assert.deepEqual(links, [["https://10.77.0.1:8443/#m/intercom", "Open secure page (for talking)"],
                           ["/api/tls/cert", "Trust this JumpBox"]]);
  const texts = p.els.map((e) => e.textContent).join("\n");
  assert.match(texts, /Advanced/);
  assert.match(texts, /removes the warning/);
});

test("secure page: no https link", () => {
  const p = loadPage();
  assert.equal(p.els.some((e) => e.tag === "a" && e.attrs.href.startsWith("https:")), false);
});
test("site muted: a line says so while it lasts, and nothing extra otherwise", async () => {
  const p = loadPage();
  await flush();
  const line = () => p.els.find((e) => e.textContent === "Cardputer mic muted");
  assert.ok(line());
  assert.equal(line().hidden, true);
  await p.els.find((e) => e.textContent === "Call site").listeners.click();
  const ws = p.sockets[0];
  await ws.onmessage(ctrl({ state: "connected", token: "t1", rate: 8000, aec: false, site_muted: true }));
  assert.equal(line().hidden, false);
  p.onFns.intercom({ data: JSON.stringify({ state: "connected", site_muted: false }) });
  assert.equal(line().hidden, true);
  p.onFns.intercom({ data: JSON.stringify({ state: "connected", site_muted: true }) });
  assert.equal(line().hidden, false);
  await ws.onmessage(ctrl({ state: "ended", reason: "hung up" }));
  assert.equal(line().hidden, true);
});

// The link test: the page echoes each 0x02 frame as 0x03 + seq at once and times arrivals itself.
const linkFrame = (seq) => { const u = new Uint8Array(409); u[0] = 2; new DataView(u.buffer).setUint32(1, seq); return { data: u.buffer }; };
const allText = (p) => p.els.map((e) => e.textContent).join("\n");

test("link test: echoes every frame at once, counts arrival gaps, reports both sides", async () => {
  const p = loadPage();
  await flush();
  const btn = p.els.find((e) => e.textContent === "Link test (60 s)");
  assert.equal(btn.hidden, false);
  btn.listeners.click();
  const ws = p.sockets[0];
  assert.equal(ws.url, "wss://cp0/api/m/intercom/linktest");
  assert.deepEqual([...ws.protos], ["jbw.x"]);
  assert.equal(btn.hidden, true);
  ws.onopen();                                        // clock 0: arrivals at 20, 40, then gaps of 300 ms and 1.5 s
  for (const [seq, t] of [[0, 20], [1, 40], [2, 340], [3, 1840], [4, 1860]]) { p.clock.t = t; ws.onmessage(linkFrame(seq)); }
  assert.deepEqual(ws.sent.map((b) => [...b]), [0, 1, 2, 3, 4].map((s) => [3, 0, 0, 0, s]));
  assert.match(allText(p), /received 5 \/ expected 94 · longest gap 1500 ms · gaps >200 ms 2 · >1 s 1/);
  ws.onmessage(ctrl({ summary: { sent: 6, echoed: 5, rtt_avg: 4, rtt_p95: 9, rtt_max: 12, longest_silence_ms: 1500,
                                 gaps_200: 2, gaps_1000: 1 } }));
  const last = ws.sent.at(-1);
  assert.equal(last[0], 0);
  assert.deepEqual(JSON.parse(new TextDecoder().decode(last.subarray(1))),
                   { report: { received: 5, expected: 6, missing: 1, longest_gap_ms: 1500, gaps_200: 2, gaps_1000: 1,
                               gaps_1s_at: [0.3] } });
  assert.equal(ws.closed, true);
  assert.match(allText(p), /echoed 5/);
  assert.match(allText(p), /missing 1/);
  assert.match(allText(p), /Gaps over 1 s at: 0\.3 s \(1\.5 s\)/);
  ws.onclose();
  await flush();
  assert.equal(btn.hidden, false);
});

test("link test refused (a call or another test): says so, button back", async () => {
  const p = loadPage();
  await flush();
  const btn = p.els.find((e) => e.textContent === "Link test (60 s)");
  btn.listeners.click();
  p.sockets[0].onclose();
  await flush();
  assert.match(allText(p), /Link test could not start/);
  assert.equal(btn.hidden, false);
});
