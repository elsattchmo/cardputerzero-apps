"use strict";
// Intercom page: call the site or answer it; hold to talk, or open line when echo cancel is up.
// WebSocket messages are binary: 0x00 + JSON control, 0x01 + audio (mu-law at 8 kHz, s16le at 16 kHz).
jbw.page("intercom", (root) => {
  const { h, api, ui } = jbw;
  const secure = window.isSecureContext;
  const state = h("p", { class: "status", role: "status", text: "Loading..." });
  const msg = h("p", { class: "msg", role: "alert" });
  const stats = h("p", { class: "muted" });
  const siteMuted = h("p", { class: "status", text: "Cardputer mic muted", hidden: "" });
  const link = h("p", { class: "status", "aria-label": "Link", hidden: "" });
  const callBtn = h("button", { type: "button", class: "primary", text: "Call site" });
  const hangBtn = h("button", { type: "button", class: "danger", text: "Hang up", hidden: "" });
  const talkBtn = h("button", { type: "button", class: "talk", text: "Hold to talk", hidden: "" });
  const openLine = h("input", { type: "checkbox", "aria-label": "Open line" });
  const openWrap = h("label", { class: "check", hidden: "" }, openLine, " Open line (hands-free)");
  const vol = h("input", { type: "range", min: "0", max: "100", value: "80", "aria-label": "Playback volume" });
  const testBtn = h("button", { type: "button", text: "Link test (60 s)" });
  const bar = ui.bar(state, callBtn, hangBtn);
  const testLive = h("p", { class: "muted", role: "status" });
  const testServer = h("p", { class: "muted" });
  const testGaps = h("p", { class: "muted" });
  const banner = secure ? null : h("div", { class: "warn" },
    h("p", { text: "Talking needs a secure (https) page. On this page you can listen only." }),
    h("p", {}, h("a", { href: "https://" + location.hostname + ":8443/#m/intercom", text: "Open secure page (for talking)" })),
    h("p", { class: "muted", text: "The first visit shows a browser warning: tap Advanced → Proceed, or Show details → visit this website." }),
    h("p", {}, h("a", { href: "/api/tls/cert", text: "Trust this JumpBox" })),
    h("p", { class: "muted", text: "Installing this certificate removes the warning." }));

  let ws = null, ctx = null, node = null, gain = null, mic = null, token = null, rate = 8000, aec = false;
  let talking = false, dead = false, statsTimer = null, bytesIn = 0, bytesOut = 0, lastStats = Date.now();
  let lt = null;   // the running link test
  let rx = 0, lastIn = 0, siteLink = null;   // audio frames in this call, last frame from the site, its figures
  const wsUrl = (name) => (location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/api/m/intercom/" + name;

  const LABEL = { idle: "Idle", ringing_site: "Connecting to the site…", ringing_user: "The site is calling!",
                  connected: "Connected" };

  function show(st) {
    const listen = !!st.listen;   // the Camera page's Listen holds the line: not this page's call
    state.textContent = listen ? "Line busy: someone is listening (Camera page)" : LABEL[st.state] || st.state;
    bar.tone(st.state === "connected" ? "live" : st.state === "ringing_user" || st.state === "ringing_site" ? "warn" : "idle");
    const inCall = !listen && (st.state === "connected" || st.state === "ringing_site");
    callBtn.hidden = inCall || !!lt;
    testBtn.hidden = st.state !== "idle" || !!lt;
    callBtn.textContent = st.state === "ringing_user" ? "Answer" : "Call site";
    hangBtn.hidden = !inCall;
    siteMuted.hidden = !(st.state === "connected" && st.site_muted);
    link.hidden = !inCall || st.state !== "connected";
    talkBtn.hidden = !(inCall && st.state === "connected" && secure);
    // chosen before calling: open line needs the site's echo cancel, which costs the Cardputer a lot of CPU;
    // during a call it can only be switched on if the call started with echo cancel
    openWrap.hidden = !secure;
    openLine.disabled = st.state === "connected" && !aec;
    if (st.result && st.state === "idle") msg.textContent = st.result;
  }

  async function refresh() {
    const r = await api("/api/m/intercom/status");
    if (dead || !r.ok) return;
    if (!ctx && r.j.rate) rate = r.j.rate;   // the next call's rate: the AudioContext is created at it
    show(r.j);
  }

  function sendCtrl(obj) {
    if (ws && ws.readyState === 1) ws.send(new Uint8Array([0, ...new TextEncoder().encode(JSON.stringify(obj))]));
  }

  function updateSend() {
    if (node) node.port.postMessage({ type: "config", rate, send: secure && (talking || openLine.checked) });
  }

  // Browsers only offer AudioWorklet on secure pages. Over the hotspot's plain http (listen only) play through a
  // ScriptProcessorNode with the same jitter buffer and resampler, behind the same port interface as the worklet.
  async function listenOnlyNode() {
    return (await import("/static/mod/intercom-dsp.mjs")).scriptNode(ctx, rate);
  }

  // what happens in the phone's browser, written to the site's call log (we can't see a phone's console)
  function plog(text) { try { sendCtrl({ log: String(text).slice(0, 200) }); } catch (e) { /* not connected */ } }
  if (typeof window.addEventListener === "function") window.addEventListener("error", (e) => plog("js error: " + (e.message || e)));
  if (typeof document !== "undefined" && document.addEventListener)
    document.addEventListener("visibilitychange", () => plog("page " + document.visibilityState));

  async function startAudio() {
    // the phone's own rate: Android Chrome played a context created at 16 kHz at about half speed (buffer
    // overflowing, a third of the audio dropped). The worklet resamples between the call rate and this one.
    ctx = new AudioContext();
    const c = ctx;
    // Android may suspend or interrupt audio when it switches to call mode: say so, and start it again
    c.onstatechange = () => {
      plog("audio " + c.state + " (rate " + c.sampleRate + ")");
      if (c === ctx && c.state !== "running" && c.state !== "closed") c.resume().catch((e) => plog("resume failed: " + e));
    };
    if (ctx.audioWorklet) {
      await ctx.audioWorklet.addModule("/static/mod/intercom-worklet.mjs");
      node = new AudioWorkletNode(ctx, "jbw-intercom", { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1] });
    } else {
      node = await listenOnlyNode();
    }
    if (ctx.state === "suspended") await ctx.resume();
    gain = ctx.createGain();
    gain.gain.value = vol.value / 100;
    node.connect(gain).connect(ctx.destination);
    node.port.onmessage = (e) => {
      const m = e.data;
      if (m.type === "mic" && ws && ws.readyState === 1) {
        const payload = rate === 8000 ? ulawEncode(m.pcm) : new Uint8Array(m.pcm.buffer);
        const out = new Uint8Array(payload.length + 1);
        out[0] = 1;
        out.set(payload, 1);
        ws.send(out);
        bytesOut += out.length;
      } else if (m.type === "stats") {
        const secs = (Date.now() - lastStats) / 1000;
        sendCtrl({ stats: { bufferMs: m.bufferMs || 0, underruns: m.underruns || 0, dropped: m.dropped || 0, target: m.target || 0,
                            ctxRate: ctx ? ctx.sampleRate : 0, playHz: m.playHz || 0,
                            inKbps: Math.round((bytesIn * 8) / 1000 / secs) } });   // for the site's call log
        stats.textContent = "In " + Math.round((bytesIn * 8) / 1000 / secs) + " kbit/s · out "
          + Math.round((bytesOut * 8) / 1000 / secs) + " kbit/s · buffer " + m.bufferMs + " ms (target " + m.target + ") · dropouts " + m.underruns;
        bytesIn = bytesOut = 0;
        lastStats = Date.now();
      }
    };
    if (secure && navigator.mediaDevices) {
      try {
        mic = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
        ctx.createMediaStreamSource(mic).connect(node);
      } catch (e) {   // refused, or this browser can't feed the mic into a context at the call rate
        if (mic) mic.getTracks().forEach((t) => t.stop());
        mic = null;
        msg.textContent = "Microphone not available: you can listen only.";
      }
    }
    updateSend();
    statsTimer = setInterval(() => node && node.port.postMessage({ type: "stats" }), 2000);
  }

  function stopAudio() {
    clearInterval(statsTimer);
    if (mic) mic.getTracks().forEach((t) => t.stop());
    if (ctx) ctx.close();
    ctx = node = gain = mic = null;
  }

  // mu-law encode for 8 kHz; kept here so the page needs no module import (the worklet imports the dsp module)
  function ulawEncode(pcm) {
    const out = new Uint8Array(pcm.length);
    for (let i = 0; i < pcm.length; i++) {
      let s = pcm[i];
      const sign = s < 0 ? 0x80 : 0;
      s = Math.min(s < 0 ? -s : s, 32635) + 0x84;
      const exp = Math.max(0, 31 - Math.clz32(s) - 7);
      out[i] = ~(sign | (exp << 4) | ((s >> (exp + 3)) & 0x0f)) & 0xff;
    }
    return out;
  }
  function ulawDecode(ul) {
    const out = new Int16Array(ul.length);
    for (let i = 0; i < ul.length; i++) {
      const u = ~ul[i] & 0xff, exp = (u >> 4) & 7, s = ((((u & 0x0f) << 3) + 0x84) << exp) - 0x84;
      out[i] = u & 0x80 ? -s : s;
    }
    return out;
  }

  // The link line: the site's figures (each second), unless the site itself has gone quiet (timed here)
  function showLink() {
    const quiet = (performance.now() - lastIn) / 1000;
    link.classList.toggle("warn", quiet > 1);
    if (quiet > 1) link.textContent = "Cardputer ● no reply for " + Math.floor(quiet) + " s";
    else if (siteLink) {
      const l = siteLink;
      link.textContent = "Cardputer ● connected" + (l.got >= 0 ? " · it gets " + l.got + "% of its audio to you" : "")
        + (l.heard > 0 ? " · it hears you" : " · it hears nothing from you")
        + (l.age >= 2 ? " · nothing from you for " + l.age + " s" : "");
    }
  }

  function connect(first) {
    msg.textContent = "";
    if (!first.resume) { rx = 0; siteLink = null; link.textContent = ""; }
    lastIn = performance.now();
    ws = new WebSocket(wsUrl("ws"), ["jbw." + jbw.csrf()]);
    ws.binaryType = "arraybuffer";
    // A phone's Wi-Fi dozes while it sends nothing, and the site's audio then comes in bursts or stops
    // (seen: fine while the phone mic was open, dropouts once it went quiet). So the page always sends a
    // heartbeat every 100 ms: 0x04 + the audio frames it has received this call (u32 BE), for the site's figures.
    const sock = ws, beat = () => {
      if (sock.readyState === 1) sock.send(Uint8Array.of(4, rx >>> 24, rx >>> 16, rx >>> 8, rx));
      if (token) showLink();
    };
    const keepTimer = setInterval(beat, 100);
    ws.onopen = () => sendCtrl(first);
    ws.onmessage = async (e) => {
      const b = new Uint8Array(e.data);
      lastIn = performance.now();
      if (b[0] === 1) {
        rx++;
        bytesIn += b.length;
        if (!node) return;
        const pcm = rate === 8000 ? ulawDecode(b.subarray(1)) : new Int16Array(b.slice(1).buffer);
        node.port.postMessage({ type: "play", pcm }, [pcm.buffer]);
        return;
      }
      const c = JSON.parse(new TextDecoder().decode(b.subarray(1)));
      if (c.link) { siteLink = c.link; showLink(); return; }
      if (c.err) { msg.textContent = c.err; token = null; stopAudio(); refresh(); return; }   // no retry, mic off
      if (c.state === "connected") {
        token = c.token; aec = !!c.aec;
        if (ctx && c.rate !== rate) stopAudio();   // the rate changed since the page asked: rebuild at the new one
        rate = c.rate;
        if (!ctx) await startAudio();
        updateSend();
      }
      if (c.state === "ended") { token = null; msg.textContent = c.reason; stopAudio(); }
      show(c.state === "ended" ? { state: "idle" } : c);
    };
    ws.onclose = () => {
      clearInterval(keepTimer);
      ws = null;
      if (token && !dead) setTimeout(() => token && connect({ resume: token }), 1000);   // brief drop: resume
      else refresh();
    };
  }

  // Link test: the Wi-Fi path alone, no audio. The site sends 0x02 + seq u32 + its ms u32 + padding every 20 ms;
  // the page echoes 0x03 + seq at once (the site times round trips) and times the arrivals itself.
  function linkArrival(t, now) {
    const g = now - t.prev;
    t.longest = Math.max(t.longest, g);
    if (g > 200) t.g200++;
    if (g > 1000) t.at.push([Math.round((t.prev - t.start) / 100) / 10, Math.round(g / 100) / 10]);   // [s into the test, s long]
    t.prev = now;
    t.n++;
  }

  function linkFinish(t, s) {
    const mine = { received: t.n, expected: s.sent, missing: Math.max(0, s.sent - t.n), longest_gap_ms: Math.round(t.longest),
                   gaps_200: t.g200, gaps_1000: t.at.length, gaps_1s_at: t.at.map((a) => a[0]) };
    t.sock.send(new Uint8Array([0, ...new TextEncoder().encode(JSON.stringify({ report: mine }))]));   // for the site's log
    t.sock.close();
    t.done = true;
    testServer.textContent = "Site: sent " + s.sent + ", echoed " + s.echoed + " · round trip avg/p95/max " + s.rtt_avg + "/"
      + s.rtt_p95 + "/" + s.rtt_max + " ms · longest silence " + s.longest_silence_ms + " ms · gaps >200 ms " + s.gaps_200
      + " · >1 s " + s.gaps_1000;
    testLive.textContent = "Page: received " + mine.received + " / expected " + mine.expected + " (missing " + mine.missing
      + ") · longest gap " + mine.longest_gap_ms + " ms · gaps >200 ms " + mine.gaps_200 + " · >1 s " + mine.gaps_1000;
    testGaps.textContent = "Gaps over 1 s at: " + (t.at.length ? t.at.map((a) => a[0] + " s (" + a[1] + " s)").join(", ") : "none");
  }

  testBtn.addEventListener("click", () => {
    msg.textContent = testServer.textContent = testGaps.textContent = "";
    testLive.textContent = "Link test running…";
    const t = lt = { sock: new WebSocket(wsUrl("linktest"), ["jbw." + jbw.csrf()]), start: null, prev: 0, longest: 0,
                     g200: 0, at: [], n: 0, done: false };
    t.sock.binaryType = "arraybuffer";
    testBtn.hidden = callBtn.hidden = true;
    t.sock.onopen = () => { t.start = t.prev = performance.now(); };
    t.sock.onmessage = (e) => {
      const now = performance.now(), b = new Uint8Array(e.data);
      if (b[0] === 2 && b.length >= 5) {
        t.sock.send(Uint8Array.of(3, b[1], b[2], b[3], b[4]));
        if (t.start === null) t.start = t.prev = now;
        linkArrival(t, now);
        testLive.textContent = "received " + t.n + " / expected " + Math.min(3000, Math.floor((now - t.start) / 20) + 1)
          + " · longest gap " + Math.round(t.longest) + " ms · gaps >200 ms " + t.g200 + " · >1 s " + t.at.length;
      } else if (b[0] === 0) {
        const c = JSON.parse(new TextDecoder().decode(b.subarray(1)));
        if (c.summary) linkFinish(t, c.summary);
      }
    };
    t.sock.onclose = () => {
      if (t.start === null) testLive.textContent = "Link test could not start: a call or another link test may be running.";
      else if (!t.done) testLive.textContent += " · stopped early: the connection closed";
      if (lt === t) lt = null;
      refresh();
    };
  });

  callBtn.addEventListener("click", async () => {
    if (!ctx) { try { await startAudio(); } catch (e) { msg.textContent = "Audio unavailable: " + e.message; return; } }
    // talk: ask the site for echo cancel, only for hands-free: push-to-talk never needs it, and it is heavy on the Cardputer
    const wantAec = secure && !!mic && !!openLine.checked;
    connect(callBtn.textContent === "Answer" ? { answer: true, talk: wantAec } : { call: "start", talk: wantAec });
  });
  hangBtn.addEventListener("click", () => { sendCtrl({ hangup: true }); token = null; });
  const talk = (on) => (e) => { e.preventDefault(); talking = on; talkBtn.classList.toggle("on", on); updateSend(); };
  talkBtn.addEventListener("pointerdown", talk(true));
  talkBtn.addEventListener("pointerup", talk(false));
  talkBtn.addEventListener("pointerleave", talk(false));
  talkBtn.addEventListener("pointercancel", talk(false));
  openLine.addEventListener("change", updateSend);
  vol.addEventListener("input", () => { if (gain) gain.gain.value = vol.value / 100; });

  const off = jbw.on("intercom", (e) => {
    let d = {};
    try { d = JSON.parse(e.data); } catch (_) { /* not ours */ }
    if (ws && "site_muted" in d) siteMuted.hidden = !d.site_muted;   // toggled on the Cardputer mid-call
    if (!ws) refresh();
  });
  root.append(ui.head({ title: "Intercom", sub: "Talk to whoever is at the Cardputer",
    acts: [ui.iconBtn("sliders", "Intercom settings", () => ui.settingsSheet("intercom", "Intercom"))] }),
  ...(banner ? [banner] : []), bar, msg,
  ui.cols(ui.card("Call", link, siteMuted, talkBtn, openWrap, h("label", { class: "field" }, "Playback volume", vol), stats,
    h("p", { class: "note" }, "While the line is open the site hears a chime, then a beep every 30 s. ", h("a", { href: "#m/camera", text: "Camera" }))),
  ui.card("Link test", h("p", { class: "muted", text: "The Wi-Fi path alone, no audio: 60 s of small packets both ways." }), testBtn, testLive, testServer, testGaps)));
  refresh();
  return () => { plog("left the intercom page"); dead = true; off(); token = null; if (ws) ws.close(); if (lt) lt.sock.close(); stopAudio(); };
});
