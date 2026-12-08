// Camera page live view on a jittery link. Run: node --test apps/jbweb/tests/test_camera_js.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";
import fs from "node:fs";
import { stubUi } from "./stub_ui.mjs";
import * as dsp from "../static/mod/intercom-dsp.mjs";

// h264: a secure page with WebCodecs (fake VideoDecoder recording what it is fed); mse: Media Source (a fake whose
// SourceBuffer records appends and throws on an overlapping one); mseType: whether it plays avc1.428029 in MP4;
// worklet: whether the AudioContext offers AudioWorklet (secure pages); without it Listen plays through a ScriptProcessor
function loadPage({ h264 = false, codec = "auto", mse = false, mseType = true, secure = h264 || mse, worklet = true } = {}) {
  const els = [], timers = [], sockets = [], decoders = [], drawn = [], sources = [], docL = {}, ctxs = [], nodes = [];
  let pageFn = null;
  const st = { status: { state: "idle", viewers: 0, fps: 0, kbps: 0, stalled_s: 0, err: null } };
  const h = (tag, attrs = {}) => {
    const e = { tag, attrs, hidden: "hidden" in attrs, textContent: attrs.text || "", value: attrs.value, listeners: {}, classes: new Set(),
      classList: { toggle(c, on) { on ? e.classes.add(c) : e.classes.delete(c); } },
      addEventListener(t, f) { this.listeners[t] = f; }, append() {},
      getAttribute(k) { return k === "src" ? this.src : this.attrs[k]; }, removeAttribute(k) { if (k === "src") this.src = undefined; } };
    if (tag === "canvas") e.getContext = () => ({ drawImage: (f) => drawn.push(f) });
    if (tag === "video") Object.assign(e, { currentTime: 0, paused: true, loads: 0, load() { this.loads++; },
      play() { this.paused = false; return Promise.resolve(); } });
    els.push(e);
    return e;
  };
  const api = async (url) => url.endsWith("/status") ? { ok: true, j: st.status }
    : url.endsWith("/settings") ? { ok: true, j: { defs: {}, values: { live_timeout_min: 5, live_codec: codec } } }
    : { ok: true, j: { days: [], photos: [] } };
  const add = (f, ms) => timers.push({ f, ms, on: true });
  class WebSocket {
    constructor(url, protos) { this.url = url; this.protos = protos; this.closed = false; this.readyState = 1; this.sent = []; sockets.push(this); }
    send(d) { this.sent.push(d); }
    close() { this.closed = true; }
  }
  class AudioContext {
    constructor() {
      this.sampleRate = 48000; this.state = "running"; this.closed = false; this.destination = {}; this.modules = [];
      if (worklet) this.audioWorklet = { addModule: async (u) => { this.modules.push(u); } };
      ctxs.push(this);
    }
    createGain() { const g = { gain: { value: 0 }, connect: (x) => x }; this.gainNode = g; return g; }
    createScriptProcessor(n) { const sp = { n, connect: (x) => x }; this.sp = sp; return sp; }
    close() { this.closed = true; }
  }
  class AudioWorkletNode {
    constructor(_c, name) { this.name = name; this.port = { msgs: [], postMessage(m) { this.msgs.push(m); } }; nodes.push(this); }
    connect(x) { return x; }
  }
  class VideoDecoder {
    constructor(init) { this.init = init; this.state = "unconfigured"; this.fed = []; this.decodeQueueSize = 0; decoders.push(this); }
    configure(c) { this.config = c; this.state = "configured"; }
    decode(chunk) { this.fed.push(chunk); }
    close() { this.state = "closed"; }
  }
  class EncodedVideoChunk { constructor(o) { Object.assign(this, o); } }
  class SourceBuffer {
    constructor(mime) { this.mime = mime; this.updating = false; this.appended = []; this.removed = []; this.ranges = []; this.l = {}; }
    addEventListener(t, f) { this.l[t] = f; }
    get buffered() { const r = this.ranges; return { length: r.length, start: (i) => r[i][0], end: (i) => r[i][1] }; }
    appendBuffer(b) { assert.equal(this.updating, false, "append while updating"); this.updating = true; this.appended.push([...b]); }
    remove(a, b) { assert.equal(this.updating, false, "remove while updating"); this.updating = true; this.removed.push([a, b]); }
    done() { this.updating = false; this.l.updateend(); }
  }
  class MediaSource {
    constructor() { this.readyState = "closed"; this.l = {}; this.sbs = []; sources.push(this); }
    static isTypeSupported(t) { return mseType && t === 'video/mp4; codecs="avc1.428029"'; }
    addEventListener(t, f) { this.l[t] = f; }
    open() { this.readyState = "open"; this.l.sourceopen(); }
    addSourceBuffer(m) { const b = new SourceBuffer(m); this.sbs.push(b); return b; }
  }
  const sandbox = {
    document: { visibilityState: "visible", addEventListener: (t, f) => { docL[t] = f; }, removeEventListener: () => {} },
    jbw: { page: (_n, fn) => { pageFn = fn; }, h, ui: stubUi(h), api, csrf: () => "x" }, Date, confirm: () => true,
    location: { protocol: "https:", host: "cp0" }, WebSocket, EncodedVideoChunk, TextDecoder, TextEncoder, isSecureContext: secure,
    AudioContext, AudioWorkletNode, __dsp: async () => dsp,
    URL: { createObjectURL: () => "blob:ms", revokeObjectURL: () => {} },
    setTimeout: add, setInterval: add, clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].on = false; },
    clearInterval: (id) => { if (timers[id - 1]) timers[id - 1].on = false; },
  };
  if (h264) sandbox.VideoDecoder = VideoDecoder;
  if (mse) sandbox.MediaSource = MediaSource;
  sandbox.window = sandbox;
  const src = fs.readFileSync(new URL("../static/mod/camera.js", import.meta.url), "utf8");
  vm.runInNewContext(src.replace('import("/static/mod/intercom-dsp.mjs")', "__dsp()"), sandbox);   // vm has no import()
  const leave = pageFn({ append() {} });
  const find = (pred) => els.find(pred);
  const hide = (v) => { sandbox.document.visibilityState = v; docL.visibilitychange(); };
  return { els, timers, st, leave, hide, sockets, ctxs, nodes, listenBtn: find((e) => e.textContent === "Listen"),
    lstatus: find((e) => e.attrs.role === "status"), level: find((e) => e.tag === "meter"),
    lvol: find((e) => e.tag === "input" && e.attrs.max === "200"), decoders, drawn, sources, video: find((e) => e.tag === "video"), canvas: find((e) => e.attrs["aria-label"] === "live camera image"),
    view: find((e) => e.attrs.alt === "camera image"), status: find((e) => e.attrs["aria-live"] === "polite"),
    msg: find((e) => e.attrs.role === "alert"), liveBtn: find((e) => e.textContent === "Live") };
}
const flush = () => new Promise((r) => setTimeout(r, 0));
const retries = (p) => p.timers.filter((t) => t.on && t.ms === 3000);

test("error while live: Reconnecting… and a retry in 3 s that reopens the stream", async () => {
  const p = loadPage();
  await flush();
  p.liveBtn.attrs.onclick();
  const first = p.view.src;
  assert.match(first, /live\?t=/);
  await p.view.listeners.error();
  assert.equal(p.status.textContent, "Reconnecting…");
  assert.equal(retries(p).length, 1);
  await new Promise((r) => setTimeout(r, 2));         // a new ?t=
  retries(p)[0].f();
  assert.match(p.view.src, /live\?t=/);
  assert.notEqual(p.view.src, first);
  await p.view.listeners.error();                     // still failing: keeps retrying
  assert.equal(retries(p).length, 2);
});

test("busy keeps retrying but says so", async () => {
  const p = loadPage();
  await flush();
  p.liveBtn.attrs.onclick();
  p.st.status = { state: "busy", viewers: 0, fps: 0, kbps: 0, stalled_s: 0, err: "Camera in use by another app" };
  await p.view.listeners.error();
  assert.equal(p.msg.textContent, "Camera in use by another app: retrying");
  assert.equal(retries(p).length, 1);
});

test("Stop: no retry, and a pending one is cancelled", async () => {
  const p = loadPage();
  await flush();
  p.liveBtn.attrs.onclick();
  await p.view.listeners.error();
  assert.equal(retries(p).length, 1);
  p.liveBtn.attrs.onclick();                          // Stop live
  assert.equal(retries(p).length, 0);
  await p.view.listeners.error();                     // src gone: ignored
  assert.equal(retries(p).length, 0);
});

test("status: flowing shows fps, stalled_s >= 2 shows Stalled with the warn class", async () => {
  const p = loadPage();
  await flush();
  p.liveBtn.attrs.onclick();
  const poll = p.timers.find((t) => t.on && t.ms === 2000);
  p.st.status = { state: "live", viewers: 1, fps: 2, kbps: 50, stalled_s: 0, err: null };
  await poll.f();
  assert.equal(p.status.textContent, "Live · MJPEG · 2 fps · 50 kB/s; MJPEG: open the https address for H.264");
  assert.equal(p.status.classes.has("warn"), false);
  p.st.status = { state: "live", viewers: 1, fps: 0, kbps: 0, stalled_s: 3, err: null };
  await poll.f();
  assert.equal(p.status.textContent, "Stalled 3 s");
  assert.equal(p.status.classes.has("warn"), true);
});

// site -> page messages: 0x00 + JSON control, 0x01 | flags (bit0 key) | ts_ms u32 BE | access unit
const ctrl = (o) => ({ data: new Uint8Array([0, ...new TextEncoder().encode(JSON.stringify(o))]).buffer });
const au = (key, ts, ...bytes) => {
  const b = new Uint8Array(6 + bytes.length);
  b[0] = 1; b[1] = key ? 1 : 0;
  new DataView(b.buffer).setUint32(2, ts);
  b.set(bytes, 6);
  return { data: b.buffer };
};
const HELLO = { codec: "avc1.428029", width: 640, height: 360, fps: 10 };

test("WebCodecs available: Live opens live.ws with the CSRF subprotocol, not the MJPEG img", async () => {
  const p = loadPage({ h264: true });
  await flush();
  p.liveBtn.attrs.onclick();
  assert.equal(p.sockets.length, 1);
  assert.equal(p.sockets[0].url, "wss://cp0/api/m/camera/live.ws");
  assert.deepEqual([...p.sockets[0].protos], ["jbw.x"]);
  assert.equal(p.view.src, undefined);
  assert.equal(p.canvas.hidden, false);
  assert.equal(p.view.hidden, true);
  p.sockets[0].onmessage(ctrl(HELLO));
  assert.equal(p.decoders.length, 1);
  assert.deepEqual({ ...p.decoders[0].config }, { codec: "avc1.428029", optimizeForLatency: true });
});

test("no WebCodecs, or Live codec mjpeg: MJPEG img", async () => {
  for (const opts of [{ h264: false }, { h264: true, codec: "mjpeg" }]) {
    const p = loadPage(opts);
    await flush();
    p.liveBtn.attrs.onclick();
    assert.equal(p.sockets.length, 0, JSON.stringify(opts));
    assert.match(p.view.src, /live\?t=/);
  }
});

test("waits for a keyframe, then feeds every frame; draws and closes each decoded frame", async () => {
  const p = loadPage({ h264: true });
  await flush();
  p.liveBtn.attrs.onclick();
  const s = p.sockets[0];
  s.onmessage(ctrl(HELLO));
  const d = p.decoders[0];
  s.onmessage(au(false, 100, 0, 0, 1, 0x41));
  assert.equal(d.fed.length, 0);                       // a delta before any key: dropped
  s.onmessage(au(true, 200, 0, 0, 1, 0x65));
  s.onmessage(au(false, 300, 0, 0, 1, 0x41));
  assert.deepEqual(d.fed.map((c) => [c.type, c.timestamp, [...c.data]]),
    [["key", 200000, [0, 0, 1, 0x65]], ["delta", 300000, [0, 0, 1, 0x41]]]);
  const f = { displayWidth: 640, displayHeight: 360, closed: false, close() { this.closed = true; } };
  d.init.output(f);
  assert.deepEqual([p.canvas.width, p.canvas.height, p.drawn.length, f.closed], [640, 360, 1, true]);
});

test("decoder backed up: deltas dropped until the next keyframe", async () => {
  const p = loadPage({ h264: true });
  await flush();
  p.liveBtn.attrs.onclick();
  const s = p.sockets[0];
  s.onmessage(ctrl(HELLO));
  const d = p.decoders[0];
  s.onmessage(au(true, 0, 0x65));
  d.decodeQueueSize = 3;
  s.onmessage(au(false, 100, 0x41));
  d.decodeQueueSize = 0;
  s.onmessage(au(false, 200, 0x41));                  // still waiting for a key
  s.onmessage(au(true, 300, 0x65));
  s.onmessage(au(false, 400, 0x41));
  assert.deepEqual(d.fed.map((c) => c.timestamp), [0, 300000, 400000]);
});

test("decode error: a new decoder that waits for a keyframe", async () => {
  const p = loadPage({ h264: true });
  await flush();
  p.liveBtn.attrs.onclick();
  const s = p.sockets[0];
  s.onmessage(ctrl(HELLO));
  s.onmessage(au(true, 0, 0x65));
  p.decoders[0].init.error(new Error("bad"));
  assert.equal(p.decoders.length, 2);
  assert.equal(p.decoders[0].state, "closed");
  s.onmessage(au(false, 100, 0x41));
  s.onmessage(au(true, 200, 0x65));
  assert.deepEqual(p.decoders[1].fed.map((c) => c.type), ["key"]);
});

test("socket closes while live: Reconnecting…, a retry reopens the WebSocket; MJPEG running elsewhere: join it", async () => {
  const p = loadPage({ h264: true });
  await flush();
  p.liveBtn.attrs.onclick();
  await p.sockets[0].onclose();
  await flush();
  assert.equal(p.status.textContent, "Reconnecting…");
  retries(p)[0].f();
  assert.equal(p.sockets.length, 2);
  p.st.status = { state: "live", codec: "mjpeg", viewers: 1, fps: 2, kbps: 50, stalled_s: 0, err: null };
  await p.sockets[1].onclose();                        // refused (409): the other viewer runs MJPEG
  await flush();
  retries(p)[0].f();
  assert.equal(p.sockets.length, 2);
  assert.match(p.view.src, /live\?t=/);
  assert.equal(p.canvas.hidden, true);
});

test("status line names the codec; Stop closes the socket and the decoder", async () => {
  const p = loadPage({ h264: true });
  await flush();
  p.liveBtn.attrs.onclick();
  p.sockets[0].onmessage(ctrl(HELLO));
  const poll = p.timers.find((t) => t.on && t.ms === 2000);
  p.st.status = { state: "live", codec: "h264", viewers: 1, fps: 10, kbps: 120, stalled_s: 0, err: null };
  await poll.f();
  assert.equal(p.status.textContent, "Live · H.264 · 10 fps · 120 kB/s");
  p.liveBtn.attrs.onclick();
  assert.equal(p.sockets[0].closed, true);
  assert.equal(p.decoders[0].state, "closed");
  assert.equal(retries(p).length, 0);
});

test("Live starts only on a press; a hidden page stops it, a visible one does not", async () => {
  const p = loadPage({ h264: true });
  await flush();
  assert.equal(p.sockets.length, 0);
  assert.equal(p.view.src, undefined);
  p.liveBtn.attrs.onclick();
  assert.equal(p.sockets.length, 1);
  p.hide("visible");
  assert.equal(p.sockets[0].closed, false);
  p.hide("hidden");
  assert.equal(p.sockets[0].closed, true);
  assert.equal(p.liveBtn.textContent, "Live");
  const m = loadPage();                                  // MJPEG: the img drops its src
  await flush();
  m.liveBtn.attrs.onclick();
  assert.match(m.view.src, /live\?t=/);
  m.hide("hidden");
  assert.equal(m.view.src, undefined);
});

// ---- Media Source (no WebCodecs: Firefox for Android) ----
const MSE_HELLO = { ...HELLO, mime: 'video/mp4; codecs="avc1.428029"' };
const seg = (type, ...bytes) => ({ data: new Uint8Array([type, ...bytes]).buffer });
const poll = (p) => p.timers.find((t) => t.on && t.ms === 2000);

test("path: WebCodecs first, then Media Source, then MJPEG with the reason in the status line", async () => {
  const cases = [
    [{ h264: true, mse: true }, "wss://cp0/api/m/camera/live.ws", "canvas", "Live · H.264 · 10 fps · 120 kB/s"],
    [{ mse: true }, "wss://cp0/api/m/camera/live.ws?fmt=fmp4", "video", "Live · H.264 (MSE) · 10 fps · 120 kB/s"],
    [{ mse: true, mseType: false }, null, "img", "Live · MJPEG · 2 fps · 50 kB/s; MJPEG: this browser can't play H.264 live"],
    [{ h264: true, mse: true, secure: false }, null, "img", "Live · MJPEG · 2 fps · 50 kB/s; MJPEG: open the https address for H.264"],
    [{ h264: true, mse: true, codec: "mjpeg" }, null, "img", "Live · MJPEG · 2 fps · 50 kB/s"],  // asked for: no reason
  ];
  for (const [opts, url, shown, line] of cases) {
    const p = loadPage(opts);
    await flush();
    p.liveBtn.attrs.onclick();
    const name = JSON.stringify(opts);
    assert.equal(p.sockets.length ? p.sockets[0].url : null, url, name);
    assert.deepEqual([p.view.hidden, p.canvas.hidden, p.video.hidden], [shown !== "img", shown !== "canvas", shown !== "video"], name);
    assert.equal(p.sources.length, shown === "video" ? 1 : 0, name);
    if (!url) assert.match(p.view.src, /live\?t=/, name);
    p.st.status = url ? { state: "live", codec: "h264", viewers: 1, fps: 10, kbps: 120, stalled_s: 0, err: null }
      : { state: "live", codec: "mjpeg", viewers: 1, fps: 2, kbps: 50, stalled_s: 0, err: null };
    await poll(p).f();
    assert.equal(p.status.textContent, line, name);
  }
});

async function mseLive() {
  const p = loadPage({ mse: true });
  await flush();
  p.liveBtn.attrs.onclick();
  return { p, s: p.sockets[0], ms: p.sources[0] };
}

test("MSE: appends wait for sourceopen and the hello, then go one at a time in order", async () => {
  const { p, s, ms } = await mseLive();
  assert.equal(p.video.src, "blob:ms");
  assert.deepEqual([p.video.attrs.muted, p.video.attrs.playsinline, p.video.attrs.autoplay, p.video.muted], ["", "", "", true]);
  s.onmessage(seg(2, 0xa));                               // init before the source is open: queued
  ms.open();
  assert.equal(ms.sbs.length, 0);                         // no mime yet
  s.onmessage(ctrl(MSE_HELLO));
  const sb = ms.sbs[0];
  assert.deepEqual([sb.mime, sb.mode], ['video/mp4; codecs="avc1.428029"', "segments"]);
  assert.deepEqual(sb.appended, [[0xa]]);
  s.onmessage(seg(3, 0xb));                               // updating: waits (the fake throws on an overlap)
  s.onmessage(seg(3, 0xc));
  s.onmessage(seg(9, 0xd));                               // unknown type: ignored
  assert.deepEqual(sb.appended, [[0xa]]);
  sb.done();
  assert.deepEqual(sb.appended, [[0xa], [0xb]]);
  sb.done();
  sb.done();                                              // queue empty: nothing more
  assert.deepEqual(sb.appended, [[0xa], [0xb], [0xc]]);
  assert.equal(p.video.paused, true);                     // nothing buffered yet
  sb.ranges = [[0, 0.1]];
  s.onmessage(seg(3, 0xe));
  assert.equal(p.video.paused, false);                    // plays once there is something to play
});

test("MSE latency chase: over 0.8 s ahead jumps to end - 0.15 s; old buffer past 10 s is removed", async () => {
  const { p, s, ms } = await mseLive();
  ms.open();
  s.onmessage(ctrl(MSE_HELLO));
  s.onmessage(seg(2, 1));
  const sb = ms.sbs[0];
  sb.ranges = [[0, 1.0]];
  p.video.currentTime = 0.5;
  sb.done();
  assert.equal(p.video.currentTime, 0.5);                 // 0.5 s behind: left alone
  sb.ranges = [[0, 3.0]];                                 // a burst after a stall: 2.5 s behind
  s.onmessage(seg(3, 2));
  assert.equal(p.video.currentTime, 2.85);
  sb.done();
  sb.ranges = [[0, 3.0], [3.2, 3.6]];                     // playhead before the newest range (a gap)
  p.video.currentTime = 3.0;
  s.onmessage(seg(3, 3));
  assert.equal(p.video.currentTime, 3.45);
  sb.done();
  sb.ranges = [[0, 20.05]];
  p.video.currentTime = 20;
  sb.done();                                              // idle: trim to the last 10 s
  assert.deepEqual(sb.removed, [[0, 10]]);
  s.onmessage(seg(3, 4));                                 // removing: the append waits
  assert.equal(sb.appended.length, 3);
  sb.ranges = [[10, 20.05]];
  sb.done();
  assert.equal(sb.appended.length, 4);
});

test("MSE: a failed append starts over; hidden page stops it; reconnect opens a new Media Source", async () => {
  const { p, s, ms } = await mseLive();
  ms.open();
  s.onmessage(ctrl(MSE_HELLO));
  ms.sbs[0].appendBuffer = () => { throw new Error("QuotaExceededError"); };
  s.onmessage(seg(2, 1));
  assert.equal(s.closed, true);
  assert.equal(p.video.src, undefined);
  await flush();
  assert.equal(p.status.textContent, "Reconnecting…");
  retries(p)[0].f();
  assert.equal(p.sockets.length, 2);
  assert.equal(p.sockets[1].url, "wss://cp0/api/m/camera/live.ws?fmt=fmp4");
  assert.equal(p.sources.length, 2);
  p.hide("hidden");
  assert.equal(p.sockets[1].closed, true);
  assert.equal(p.video.src, undefined);
  assert.equal(p.video.loads, 2);
  assert.equal(p.liveBtn.textContent, "Live");
  p.sources[1].open();                                    // a late sourceopen after the stop: nothing happens
  p.sockets[1].onmessage(ctrl(MSE_HELLO));
  assert.equal(p.sources[1].sbs.length, 0);
});

test("MSE: Snapshot hides the video and shows the still", async () => {
  const { p } = await mseLive();
  assert.equal(p.video.hidden, false);
  p.els.find((e) => e.tag === "button" && e.textContent === "Snapshot").attrs.onclick();
  assert.deepEqual([p.video.hidden, p.view.hidden], [true, false]);
  assert.match(p.view.src, /snapshot\.jpg/);
  assert.equal(p.sockets[0].closed, true);
});

// ---- Listen: the site's mic over the intercom socket ----
const sentJson = (ws, i) => JSON.parse(new TextDecoder().decode(ws.sent[i].subarray(1)));
const LISTENING = "Listening: the site hears a chime and a beep every 30 s";

async function listening(opts) {
  const p = loadPage(opts);
  await flush();
  await p.listenBtn.attrs.onclick();
  const s = p.sockets.at(-1);
  s.onopen();
  return { p, s };
}

test("Listen opens the intercom socket as a listen; connected says so; audio plays and moves the meter", async () => {
  const { p, s } = await listening();
  assert.equal(s.url, "wss://cp0/api/m/intercom/ws");
  assert.deepEqual([...s.protos], ["jbw.x"]);
  assert.deepEqual(sentJson(s, 0), { listen: true });
  assert.equal(p.listenBtn.textContent, "Stop listening");
  assert.equal(p.lstatus.textContent, "Connecting… the site hears a chime first");
  assert.deepEqual(p.ctxs[0].modules, ["/static/mod/intercom-worklet.mjs"]);
  s.onmessage(ctrl({ state: "connected", token: "t", rate: 8000, aec: false }));
  assert.equal(p.lstatus.textContent, LISTENING);
  const node = p.nodes[0];
  assert.deepEqual({ ...node.port.msgs[0] }, { type: "config", rate: 8000, send: false });
  const pcm = Int16Array.from({ length: 160 }, () => 3000);
  s.onmessage({ data: new Uint8Array([1, ...dsp.ulawEncode(pcm)]).buffer });
  assert.equal(node.port.msgs[1].type, "play");
  assert.ok(Math.abs(node.port.msgs[1].pcm[0] - 3000) < 100);
  assert.ok(p.level.value > 0.5 && p.level.value < 0.7, String(p.level.value));
  p.timers.find((t) => t.on && t.ms === 100).f();     // the heartbeat: 0x04 + frames received (1)
  assert.deepEqual([...s.sent.at(-1)], [4, 0, 0, 0, 1]);
  assert.equal(p.sockets.length, 1);                    // Live is untouched
});

test("Stop: hangup sent, socket and audio closed, button back to Listen", async () => {
  const { p, s } = await listening();
  s.onmessage(ctrl({ state: "connected", token: "t", rate: 8000 }));
  await p.listenBtn.attrs.onclick();
  assert.deepEqual(sentJson(s, s.sent.length - 1), { hangup: true });
  assert.equal(s.closed, true);
  assert.equal(p.ctxs[0].closed, true);
  assert.equal(p.listenBtn.textContent, "Listen");
  assert.equal(p.lstatus.textContent, "");
  s.onclose();                                          // the late close: no reconnect
  assert.equal(p.sockets.length, 1);
});

test("hidden page stops Listen, and Live with it", async () => {
  const p = loadPage({ h264: true });
  await flush();
  p.liveBtn.attrs.onclick();
  await p.listenBtn.attrs.onclick();
  const s = p.sockets[1];
  s.onopen();
  s.onmessage(ctrl({ state: "connected", token: "t", rate: 16000 }));
  p.hide("hidden");
  assert.equal(s.closed, true);
  assert.equal(p.sockets[0].closed, true);              // Live too
  assert.equal(p.lstatus.textContent, "Stopped: the page was hidden");
  assert.equal(p.listenBtn.textContent, "Listen");
});

test("refused while a call is on: says Line busy and stops", async () => {
  const { p, s } = await listening();
  s.onmessage(ctrl({ err: "Line busy" }));
  assert.equal(p.lstatus.textContent, "Line busy: an intercom call or another listen is on");
  assert.equal(p.listenBtn.textContent, "Listen");
  assert.equal(p.ctxs[0].closed, true);
});

test("a drop while listening resumes with the token; ended stops", async () => {
  const { p, s } = await listening();
  s.onmessage(ctrl({ state: "connected", token: "t9", rate: 8000 }));
  s.onclose();
  assert.equal(p.lstatus.textContent, "Reconnecting…");
  p.timers.find((t) => t.on && t.ms === 1000).f();
  const s2 = p.sockets[1];
  s2.onopen();
  assert.deepEqual(sentJson(s2, 0), { resume: "t9" });
  s2.onmessage(ctrl({ state: "ended", reason: "hung up at the site" }));
  assert.equal(p.lstatus.textContent, "hung up at the site");
  assert.equal(p.listenBtn.textContent, "Listen");
});

test("volume slider sets the page-side gain, before and during a listen", async () => {
  const p = loadPage();
  await flush();
  p.lvol.value = "150";
  await p.listenBtn.attrs.onclick();
  assert.equal(p.ctxs[0].gainNode.gain.value, 1.5);
  p.lvol.value = "40";
  p.lvol.listeners.input();
  assert.equal(p.ctxs[0].gainNode.gain.value, 0.4);
});

test("no AudioWorklet (plain http, Firefox for Android): ScriptProcessor playback, 16 kHz s16le", async () => {
  const { p, s } = await listening({ worklet: false });
  assert.equal(p.nodes.length, 0);
  assert.ok(p.ctxs[0].sp);
  s.onmessage(ctrl({ state: "connected", token: "t", rate: 16000 }));
  const pcm = Int16Array.from({ length: 320 }, () => 1000);
  s.onmessage({ data: new Uint8Array([1, ...new Uint8Array(pcm.buffer)]).buffer });
  assert.ok(p.level.value > 0.15 && p.level.value < 0.25, String(p.level.value));
  assert.equal(p.lstatus.textContent, LISTENING);
});
