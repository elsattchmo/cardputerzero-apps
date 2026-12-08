"use strict";
// Camera page: snapshot, live view, Save, settings, photo browser. Live is H.264 over a WebSocket on a secure page
// (Live codec "auto", nobody watching in MJPEG): decoded with WebCodecs onto a canvas, or, without WebCodecs (Firefox
// for Android), as fragmented MP4 into a <video> through Media Source. Else MJPEG in an <img> (multipart, the session
// cookie authenticates it), and the status line says why.
// Listen: the Cardputer's mic, one way, over the intercom's socket as a "listen" (mic only, with the intercom's chime,
// 30 s beep and red bar on the Cardputer). Separate from Live, so sound and picture may drift up to about 0.25 s.
jbw.page("camera", (root) => {
  const { h, api, ui } = jbw;
  const M = "/api/m/camera/";
  const status = h("p", { "aria-live": "polite" });
  const msg = h("p", { class: "msg", role: "alert" });
  const view = h("img", { class: "cam", alt: "camera image", hidden: "" });
  const canvas = h("canvas", { class: "cam", role: "img", "aria-label": "live camera image", hidden: "" });
  const video = h("video", { class: "cam", muted: "", playsinline: "", autoplay: "", "aria-label": "live camera video", hidden: "" });
  video.muted = true;  // the attribute alone is only the default; autoplay needs it muted
  const MIME = 'video/mp4; codecs="avc1.428029"';
  const resume = h("button", { type: "button", text: "Live paused: tap to resume", hidden: "", onclick: () => startLive() });
  const liveBtn = h("button", { type: "button", class: "primary", text: "Live", onclick: () => (live ? stopLive("") : startLive()) });
  const listenBtn = h("button", { type: "button", text: "Listen", onclick: () => (listening ? stopListen("") : startListen()) });
  const bar = ui.bar(status, liveBtn, listenBtn);
  let power = null;   // the off switch, made below
  let dead = false, live = false, poll = null, limit = null, retry = null, timeoutMin = 5, notLive = 0;
  let liveCodec = "auto", last = null, sock = null, dec = null, waitKey = true;
  let path = "mjpeg", fallback = "", ms = null, sb = null, mime = null, queue = [];  // path: wc, mse or mjpeg

  const TEXT = { idle: "Idle", still: "Taking a snapshot", motion: "Watching for motion", busy: "Camera in use by another app",
    nocamera: "No camera found (no IMX219 detected)", paused: "Paused by battery saver", off: "Camera is off" };
  // the camera off switch (devctl.py): off unbinds the IMX219 so nothing can use it; stays off across reboots
  power = h("button", { type: "button", text: "Turn camera off" });
  ui.action(power, async () => {
    const r = await api("/api/devctl/camera", { on: last && last.state === "off" }, { timeout: 60000 });
    if (live && r.ok) stopLive("");
    return r;
  }, { confirm: () => (last && last.state === "off" ? null : "Turn the camera off? Live, motion and timelapse stop, and nothing (the Cardputer's Camera app too) can use it until you turn it on."),
    ok: "Turn off", busy: "Switching…", done: () => { const was = last && last.state === "off"; loadStatus(); return was ? "Camera on" : "Camera off"; } });
  function showStatus(s) {
    const stalled = s.state === "live" && s.stalled_s >= 2;
    status.classList.toggle("warn", stalled);
    if (live && retry) status.textContent = "Reconnecting…";
    else if (stalled) status.textContent = "Stalled " + s.stalled_s + " s";
    else if (s.state === "live") {
      const kind = s.codec !== "h264" ? "MJPEG" : live && path === "mse" ? "H.264 (MSE)" : "H.264";
      if (s.fps > 0 || !live) status.textContent = "Live · " + kind + " · " + s.fps + " fps · " + s.kbps + " kB/s";
      if (live && path === "mjpeg" && fallback) status.textContent += "; " + fallback;
    } else status.textContent = TEXT[s.state] || s.err || s.state;
    if (s.motion === "paused (live)") status.textContent += "; motion paused while live";
    if (s.next_timelapse) status.textContent += "; timelapse next at " + s.next_timelapse;
    bar.tone(stalled || ["busy", "nocamera", "error"].includes(s.state) ? "warn" : s.state === "live" ? "live" : "idle");
    power.textContent = s.state === "off" ? "Turn on" : "Turn camera off";
    power.className = s.state === "off" ? "primary" : "";
    liveBtn.disabled = s.state === "off";
  }
  async function loadStatus() {
    const r = await api(M + "status");
    if (dead) return null;
    if (r.ok) { last = r.j; showStatus(r.j); return r.j; }
    if (r.status === 404) {  // module off: its routes are gone; /api/modules says whether the saver paused it
      const m = await api("/api/modules");
      const cam = m.ok ? m.j.find((x) => x.id === "camera") : null;
      status.textContent = cam && cam.status && cam.status.state === "paused" ? TEXT.paused : "Camera module is off.";
      return { off: true };
    }
    return null;  // a dropped poll (cellular, Tailscale): not a reason to end Live on its own
  }

  // ---- live ----
  function stopLive(why) {
    live = false;
    clearInterval(poll);
    clearTimeout(limit);
    clearTimeout(retry);
    retry = null;
    view.removeAttribute("src");  // drops the connection: the server stops rpicam when the last viewer leaves
    dropWs();
    liveBtn.textContent = "Live";
    if (why === "paused") resume.hidden = false;
    setTimeout(loadStatus, 500);
  }
  function startLive() {
    msg.textContent = "";
    resume.hidden = true;
    live = true;
    liveBtn.textContent = "Stop live";
    status.textContent = "Starting camera… (about 8 s)";
    connect();
    poll = setInterval(async () => {
      const s = await loadStatus();
      if (!live) return;
      if (s && s.off) { stopLive(""); return; }  // module off or paused by the saver: no resume offer
      // a dropped poll (jittery link) proves nothing; two polls without our stream: it ended, reconnect
      notLive = s && s.state !== "live" ? notLive + 1 : 0;
      if (s && s.state === "live" && !retry && msg.textContent.endsWith(": retrying")) msg.textContent = "";
      if (notLive >= 2) reconnect(s);
    }, 2000);
    limit = setTimeout(() => stopLive("paused"), timeoutMin * 60000);  // the server ends the stream then too
  }
  function connect() {
    notLive = 0;
    dropWs();
    [path, fallback] = pick();
    if (path !== "mjpeg" && !(last && last.state === "live" && last.codec === "mjpeg")) { openWs(); return; }
    path = "mjpeg";  // another viewer runs Live in MJPEG (one camera, one mode): join that
    show(view);
    view.src = M + "live?t=" + Date.now();
  }
  function pick() {
    if (liveCodec === "mjpeg") return ["mjpeg", ""];
    if (!window.isSecureContext) return ["mjpeg", "MJPEG: open the https address for H.264"];
    if ("VideoDecoder" in window) return ["wc", ""];
    if (window.MediaSource && MediaSource.isTypeSupported(MIME)) return ["mse", ""];
    return ["mjpeg", "MJPEG: this browser can't play H.264 live"];
  }
  const show = (el) => { for (const e of [view, canvas, video]) e.hidden = e !== el; };
  function dropWs() {
    if (sock) { sock.onclose = null; sock.close(); sock = null; }
    if (dec) { if (dec.state !== "closed") dec.close(); dec = null; }
    if (ms) { ms = sb = null; queue = []; video.removeAttribute("src"); video.load(); }
  }
  function openWs() {
    view.removeAttribute("src");
    const mse = path === "mse";
    show(mse ? video : canvas);
    const s = sock = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + M + "live.ws" +
      (mse ? "?fmt=fmp4" : ""), ["jbw." + jbw.csrf()]);
    s.binaryType = "arraybuffer";
    if (mse) startMse();
    s.onmessage = (e) => {
      const b = new Uint8Array(e.data);
      if (mse) { onMse(b); return; }
      if (b[0] === 0) { decoder(JSON.parse(new TextDecoder().decode(b.subarray(1)))); return; }
      if (b[0] !== 1 || !dec) return;
      const key = (b[1] & 1) === 1;
      if (!key && dec.decodeQueueSize > 2) waitKey = true;  // the decoder falls behind: skip to the next keyframe
      if (waitKey && !key) return;
      waitKey = false;
      const ts = new DataView(b.buffer, b.byteOffset + 2, 4).getUint32(0);
      try {
        dec.decode(new EncodedVideoChunk({ type: key ? "key" : "delta", timestamp: ts * 1000, data: b.subarray(6) }));
      } catch (err) { decoder(dec.cfg); }
    };
    s.onclose = () => { if (sock !== s) return null; sock = null; return lost(); };
  }
  // A new decoder after (re)connect or a decode error: it waits for a keyframe (SPS/PPS ride with each one).
  function decoder(c) {
    if (dec && dec.state !== "closed") dec.close();
    waitKey = true;
    const d = dec = new VideoDecoder({
      output: (f) => {
        if (canvas.width !== f.displayWidth || canvas.height !== f.displayHeight) {
          canvas.width = f.displayWidth;
          canvas.height = f.displayHeight;
        }
        canvas.getContext("2d").drawImage(f, 0, 0);
        f.close();
      },
      error: () => { if (dec === d && sock) decoder(c); },
    });
    d.cfg = c;
    d.configure({ codec: c.codec, optimizeForLatency: true });  // no description: Annex-B input
  }
  // Media Source: 0x00 hello (mime), 0x02 init segment (again after every server-side skip), 0x03 one fragment per
  // frame. Appends go one at a time (a SourceBuffer takes one while not updating); the rest wait in the queue.
  function startMse() {
    mime = null;
    const m = ms = new MediaSource();
    video.src = URL.createObjectURL(m);
    m.addEventListener("sourceopen", () => { if (ms === m) { URL.revokeObjectURL(video.src); pump(); } });
  }
  function onMse(b) {
    if (b[0] === 0) mime = JSON.parse(new TextDecoder().decode(b.subarray(1))).mime || MIME;
    else if (b[0] === 2 || b[0] === 3) queue.push(b.subarray(1));
    pump();
  }
  function pump() {
    if (!ms || ms.readyState !== "open" || !mime) return;
    try {
      if (!sb) {
        sb = ms.addSourceBuffer(mime);
        sb.mode = "segments";
        sb.addEventListener("updateend", pump);
      }
      if (sb.updating) return;
      chase();
      const r = sb.buffered, t = video.currentTime;
      if (queue.length) sb.appendBuffer(queue.shift());
      else if (r.length && t - r.start(0) > 12) sb.remove(r.start(0), t - 10);  // keep the last 10 s
    } catch (err) {  // quota, a closed source or a bad fragment: start over
      dropWs();
      lost();
    }
  }
  // Latency: more than 0.8 s buffered ahead (a burst after a stall) or a playhead before the newest range: jump to
  // 0.15 s before its end, so the picture is current, not a replay of the backlog.
  function chase() {
    const r = sb.buffered;
    if (!r.length) return;
    const start = r.start(r.length - 1), end = r.end(r.length - 1), t = video.currentTime;
    if (end - t > 0.8 || t < start) video.currentTime = Math.max(start, end - 0.15);
    if (video.paused) video.play().catch(() => {});
  }
  video.addEventListener("error", () => (ms ? (dropWs(), lost()) : null));
  // The link stalls for seconds (OT wireless) and the server drops a viewer stalled 15 s: keep retrying every 3 s
  // until it works, Stop, leaving the page, or the live timeout.
  function reconnect(s) {
    if (retry) return;
    msg.textContent = s && s.err ? s.err + ": retrying" : s && s.viewers >= 2 ? "Too many viewers: retrying" : "";
    status.classList.toggle("warn", false);
    status.textContent = "Reconnecting…";
    retry = setTimeout(() => { retry = null; if (live) connect(); }, 3000);
  }
  view.addEventListener("error", () => (view.getAttribute("src") ? lost() : null));
  async function lost() {
    const s = await loadStatus();
    if (!live) { msg.textContent = s && s.err ? s.err : "No image."; return; }
    // no status: the module is off or paused by the battery saver (the status line says which)
    if (s && s.off) stopLive("");
    else reconnect(s);
  }

  // ---- listen: 0x00 + JSON control and 0x01 + audio from the site (mu-law at 8 kHz, s16le at 16 kHz); the page
  // sends 0x04 + the audio frames it got (u32 BE) every 100 ms, as the intercom page does, for the site's link figures
  const lstatus = h("p", { role: "status" });
  const level = h("meter", { min: "0", max: "1", value: "0" });
  const lvol = h("input", { type: "range", min: "0", max: "200", value: "100" });
  const lbox = h("div", { hidden: "" }, ui.field("Sound level", level), ui.field("Listen volume", lvol));
  let listening = false, lsock = null, lctx = null, lnode = null, lgain = null, dsp = null, lrate = 8000, ltoken = null, lrx = 0;
  const LISTENING = "Listening: the site hears a chime and a beep every 30 s";
  async function startListen() {
    listening = true;
    listenBtn.textContent = "Stop listening";
    lstatus.textContent = "Connecting… the site hears a chime first";
    lbox.hidden = false;
    const c = lctx = new AudioContext();   // made in the click: a gesture lets it play
    lgain = c.createGain();
    lgain.gain.value = lvol.value / 100;
    lgain.connect(c.destination);
    try {
      dsp = await import("/static/mod/intercom-dsp.mjs");
      if (c.audioWorklet) {   // secure pages only; else (plain http) the ScriptProcessor fallback
        await c.audioWorklet.addModule("/static/mod/intercom-worklet.mjs");
        lnode = new AudioWorkletNode(c, "jbw-intercom", { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1] });
      } else lnode = dsp.scriptNode(c, lrate);
      if (c.state === "suspended") await c.resume();
    } catch (e) { if (lctx === c) stopListen("Audio unavailable: " + e.message); return; }
    if (lctx !== c) return;   // stopped meanwhile
    lnode.connect(lgain);
    lconnect({ listen: true });
  }
  function lconnect(first) {
    const s = lsock = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/api/m/intercom/ws",
      ["jbw." + jbw.csrf()]);
    s.binaryType = "arraybuffer";
    const beat = setInterval(() => { if (s.readyState === 1) s.send(Uint8Array.of(4, lrx >>> 24, lrx >>> 16, lrx >>> 8, lrx)); }, 100);
    s.onopen = () => lsend(s, first);
    s.onmessage = (e) => {
      const b = new Uint8Array(e.data);
      if (b[0] === 1) {
        lrx++;
        const pcm = lrate === 8000 ? dsp.ulawDecode(b.subarray(1)) : new Int16Array(b.slice(1).buffer);
        let sum = 0;
        for (const x of pcm) sum += x * x;
        level.value = Math.min(1, Math.sqrt(sum / (pcm.length || 1)) / 5000);   // the site's AGC aims at 3000
        if (lnode) lnode.port.postMessage({ type: "play", pcm }, [pcm.buffer]);
        return;
      }
      const m = JSON.parse(new TextDecoder().decode(b.subarray(1)));
      if (m.err) stopListen(m.err === "Line busy" ? "Line busy: an intercom call or another listen is on" : m.err);
      else if (m.state === "ended") stopListen(m.reason);
      else if (m.state === "connected") {
        ltoken = m.token;
        lrate = m.rate;
        lnode.port.postMessage({ type: "config", rate: lrate, send: false });
        lstatus.textContent = LISTENING + (m.site_muted ? " (the site has muted its mic)" : "");
      }
    };
    s.onclose = () => {
      clearInterval(beat);
      if (lsock !== s) return;
      lsock = null;
      if (!listening) return;
      if (!ltoken) { stopListen("Listen ended"); return; }
      lstatus.textContent = "Reconnecting…";   // a brief drop: the site keeps the line 10 s for us
      setTimeout(() => { if (listening && !lsock) lconnect({ resume: ltoken }); }, 1000);
    };
  }
  const lsend = (s, o) => s.send(new Uint8Array([0, ...new TextEncoder().encode(JSON.stringify(o))]));
  function stopListen(why) {
    listening = false;
    ltoken = null;
    const s = lsock;
    lsock = null;
    if (s) {
      if (s.readyState === 1) lsend(s, { hangup: true });   // ends it now; a bare close would hold the line 10 s
      s.close();
    }
    if (lctx) lctx.close();
    lctx = lnode = lgain = null;
    level.value = 0;
    lbox.hidden = true;
    listenBtn.textContent = "Listen";
    lstatus.textContent = why;
  }
  lvol.addEventListener("input", () => { if (lgain) lgain.gain.value = lvol.value / 100; });

  // ---- snapshot / save ----
  const snap = () => {
    if (live) stopLive("");
    msg.textContent = "";
    status.textContent = "Taking a snapshot…";
    show(view);
    view.src = M + "snapshot.jpg?t=" + Date.now();
  };
  view.addEventListener("load", () => { if (!live) loadStatus(); });
  // a fresh still takes 2-10 s: the button stays busy (one save at a time), then a toast names the photo
  const save = async () => {
    msg.textContent = "";
    const r = await api(M + "snapshot", {});
    if (r.ok) loadDays();
    return r;
  };

  // ---- settings: edited in the gear sheet (the kit's generic form); Live reads two of them ----
  const useSettings = (v) => { timeoutMin = v.live_timeout_min || 5; liveCodec = v.live_codec || "auto"; };
  async function loadSettings() {
    const r = await api(M + "settings");
    if (!dead && r.ok) useSettings(r.j.values);
  }

  // ---- photos: one at a time (no thumbnails: no JPEG decoder here, and a thin link) ----
  const day = h("select", { "aria-label": "day" });
  const slider = h("input", { type: "range", min: "0", max: "0", value: "0", "aria-label": "photo" });
  const label = h("p");
  const photo = h("img", { class: "cam", alt: "saved photo", hidden: "" });
  let list = [], idx = 0;
  function showPhoto(i) {
    if (!list.length) { photo.hidden = true; photo.removeAttribute("src"); label.textContent = "No photos."; return; }
    idx = Math.max(0, Math.min(list.length - 1, i));
    slider.value = String(idx);
    const p = list[idx];
    label.textContent = p.time + (p.tag ? " " + p.tag : "") + " (" + (idx + 1) + " of " + list.length + ")";
    photo.hidden = false;
    photo.src = M + "photo?day=" + encodeURIComponent(day.value) + "&name=" + encodeURIComponent(p.name);
  }
  async function loadPhotos() {
    if (!day.value) { list = []; showPhoto(0); return; }
    const r = await api(M + "photos", { day: day.value });
    if (dead) return;
    list = r.ok ? r.j.photos : [];
    slider.max = String(Math.max(0, list.length - 1));
    showPhoto(0);
  }
  async function loadDays() {
    const r = await api(M + "days", {});
    if (dead || !r.ok) return;
    const was = day.value;
    day.textContent = "";
    for (const d of r.j.days) day.append(h("option", { value: d, text: d }));
    if (r.j.days.includes(was)) day.value = was;
    loadPhotos();
  }
  day.addEventListener("change", loadPhotos);
  slider.addEventListener("input", () => showPhoto(Number(slider.value)));
  const del = async () => {
    const p = list[idx];
    if (!p || !(await ui.confirm("Delete " + day.value + " " + p.time + "?", { ok: "Delete", danger: true }))) return;
    const r = await api(M + "delete", { day: day.value, name: p.name });
    msg.textContent = r.ok ? "" : r.j.err || "failed";
    if (r.ok) ui.toast("Photo deleted");
    loadDays();
  };

  const btn = (text, fn) => h("button", { type: "button", text, onclick: fn });
  const saveBtn = h("button", { type: "button", text: "Save" });
  ui.action(saveBtn, save, { busy: "Saving…", done: (r) => "Saved " + r.j.name });
  root.append(ui.head({ title: "Camera", sub: "Nothing streams until you press Live or Listen",
    acts: [ui.iconBtn("sliders", "Camera settings", () => ui.settingsSheet("camera", "Camera", { onSaved: loadSettings }))] }),
  bar, lstatus, msg, ui.card("", lbox, view, canvas, video, resume, h("div", { class: "btns" }, btn("Snapshot", snap), saveBtn, power),
    h("p", { class: "note", text: "Live or Motion on: the Cardputer's Camera app can't use the camera." })),
  ui.card("Photos", ui.field("Day", day), photo, label, slider,
    h("div", { class: "btns" }, btn("Previous", () => showPhoto(idx - 1)), btn("Next", () => showPhoto(idx + 1)), h("button", { type: "button", class: "danger", text: "Delete", onclick: del }))));
  loadStatus().then(() => { if (!dead) { loadSettings(); loadDays(); } });
  const hide = () => {  // no resume offer: it was not asked for
    if (document.visibilityState !== "hidden") return;
    if (live) stopLive("");
    if (listening) stopListen("Stopped: the page was hidden");
  };
  document.addEventListener("visibilitychange", hide);
  return () => { dead = true; document.removeEventListener("visibilitychange", hide); if (live) stopLive(""); if (listening) stopListen(""); };
});
