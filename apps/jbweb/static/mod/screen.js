"use strict";
// Screen mirror page: the Cardputer's display on a canvas, and its keys (keypad, or typing while the screen has
// focus) once this viewer takes control. Nothing starts until "Start mirror" is pressed; Stop, a hidden page, or
// 10 minutes without a key or tap ends it (it costs framebuffer reads on the device). WebSocket messages are binary: 0x00 + JSON control, 0x01 + zlib(RGB565 LE).
// With a CYD linked (the site says apps: true) a cp0 / CYD selector chooses the screen shown; keys go to that screen,
// and on the CYD a click or a finger on the picture is its touchscreen.
jbw.page("screen", (root) => {
  const { h, api, ui } = jbw;
  const state = h("p", { class: "status", role: "status", text: "Stopped. Press Start mirror to watch." });
  const canvas = h("canvas", { class: "screen", tabindex: "0", "aria-label": "Cardputer screen" });
  const ctx = canvas.getContext("2d");
  const ctlBtn = h("button", { type: "button", text: "Take control" });
  const startBtn = h("button", { type: "button", class: "primary", text: "Start mirror" });
  const stopBtn = h("button", { type: "button", class: "quiet", text: "Stop" });
  const pick = h("select", { "aria-label": "Screen shown", hidden: "" }, h("option", { value: "cp0", text: "cp0" }), h("option", { value: "cyd", text: "CYD" }));
  pick.addEventListener("change", () => { arm(); sendCtrl({ screen: pick.value }); });
  const bar = ui.bar(state, startBtn);
  const empty = h("div", { class: "empty" }, h("p", { class: "t", text: "Not mirroring" }),
    h("p", { text: "Nothing is read from the screen until you press Start mirror." }));
  let mirroring = false, idle = null;
  let ws = null, dead = false, retry = null, opened = false, mine = null, want = false, keys = true, drawing = Promise.resolve();
  const say = (t) => {
    state.textContent = t;
    bar.tone(t.startsWith("you have") ? "live" : t.startsWith("watching") ? "ok" : t.endsWith("…") ? "warn" : "idle");
  };
  const IDLE_MS = 600000;
  const arm = () => { clearTimeout(idle); idle = setTimeout(() => stop("Stopped: no key or tap for 10 minutes"), IDLE_MS); };
  function stop(why) {
    mirroring = want = opened = false;
    clearTimeout(retry);
    clearTimeout(idle);
    const old = ws;
    ws = null;
    mine = null;
    if (old) old.close();
    panel.hidden = true;
    startBtn.hidden = false;
    startBtn.disabled = false;
    startBtn.textContent = "Start mirror";
    startBtn.classList.toggle("busy", false);
    empty.hidden = false;
    say(why);
  }
  function start() {
    mirroring = true;
    startBtn.disabled = true;
    startBtn.textContent = "Connecting…";
    startBtn.classList.toggle("busy", true);
    say("Connecting…");
    arm();
    connect();
  }

  function sendCtrl(obj) {
    if (ws && ws.readyState === 1) ws.send(new Uint8Array([0, ...new TextEncoder().encode(JSON.stringify(obj))]));
  }
  const key = (name, down) => { if (mine === "you") { arm(); sendCtrl({ key: name, down }); } };

  function show() {
    ctlBtn.textContent = mine === "you" ? "Release control" : "Take control";
    ctlBtn.disabled = !keys || mine === "other";
    canvas.classList.toggle("touch", mine === "you" && pick.value === "cyd");   // a finger drags on the CYD, not the page
    say(mine === "you" ? "you have control" : mine === "other" ? "watching; another viewer has control"
      : keys ? "watching" : "watching; remote keys are unavailable on the Cardputer");
  }

  async function draw(z) {   // RGB565 little-endian -> RGBA, 5/6-bit channels widened to 8
    const px = new Uint8Array(await new Response(new Blob([z]).stream().pipeThrough(new DecompressionStream("deflate"))).arrayBuffer());
    const img = ctx.createImageData(canvas.width, canvas.height), d = img.data;
    for (let i = 0, o = 0; i + 1 < px.length && o < d.length; i += 2, o += 4) {
      const p = px[i] | (px[i + 1] << 8), r = p >> 11, g = (p >> 5) & 63, b = p & 31;
      d[o] = (r << 3) | (r >> 2); d[o + 1] = (g << 2) | (g >> 4); d[o + 2] = (b << 3) | (b >> 2); d[o + 3] = 255;
    }
    ctx.putImageData(img, 0, 0);
  }

  async function explain() {   // refused before it opened: ask why
    const r = await api("/api/m/screen/status");
    if (dead || ws || !mirroring) return;
    stop(!r.ok ? "could not connect" : r.j.viewers >= r.j.max ? r.j.max + " viewers are watching already" : "could not connect");
  }

  function connect() {
    const sock = ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/api/m/screen/ws",
      ["jbw." + jbw.csrf()]);
    sock.binaryType = "arraybuffer";
    sock.onopen = () => { opened = true; if (want) sendCtrl({ control: true }); };
    sock.onmessage = (e) => {
      const b = new Uint8Array(e.data);
      if (b[0] === 1) { drawing = drawing.then(() => draw(b.subarray(1))).catch(() => {}); return; }
      const c = JSON.parse(new TextDecoder().decode(b.subarray(1)));
      if (c.size) { canvas.width = c.size[0]; canvas.height = c.size[1]; }
      if ("keys" in c) keys = c.keys;
      if ("apps" in c) pick.hidden = !c.apps;
      if (c.screen) pick.value = c.screen;
      if (c.screen && c.screen !== "cyd") touching = false;
      if ("control" in c) { mine = c.control; if (mine !== "you" && !c.err) want = false; }
      panel.hidden = false;   // the first frame is in: Stop and the controls take over
      empty.hidden = startBtn.hidden = true;
      startBtn.classList.toggle("busy", false);
      show();
      if (c.err) say(c.err);
    };
    sock.onclose = () => {
      if (ws !== sock) return;
      ws = null;
      mine = null;
      if (dead) return;
      if (opened) { say("reconnecting…"); retry = setTimeout(connect, 2000); }   // a jittery link: come back
      else explain();
    };
  }

  ctlBtn.addEventListener("click", () => {
    want = mine !== "you";
    arm();
    sendCtrl({ control: want });
    canvas.focus();
  });
  // typed keys go to the Cardputer while the screen has focus; the browser's own shortcuts stay the browser's
  const typed = (down) => (e) => {
    if (mine !== "you" || e.ctrlKey || e.metaKey || e.altKey) return;
    e.preventDefault();
    if (!e.repeat) key(e.key, down);   // the browser's auto-repeat: the Cardputer's apps don't repeat either
  };
  canvas.addEventListener("keydown", typed(true));
  canvas.addEventListener("keyup", typed(false));
  // the CYD's touchscreen: the pointer in the picture's own pixels (the canvas is scaled by CSS); a drag is one touch
  let touching = false, moved = 0;   // a drag: at most 25 moves a second (the site takes 50 events a second)
  const at = (e) => {
    const r = canvas.getBoundingClientRect();
    return [Math.min(canvas.width - 1, Math.max(0, Math.floor((e.clientX - r.left) * canvas.width / r.width))),
      Math.min(canvas.height - 1, Math.max(0, Math.floor((e.clientY - r.top) * canvas.height / r.height)))];
  };
  const touch = (down) => (e) => {
    if (mine !== "you" || pick.value !== "cyd" || (!down && !touching)) return;
    e.preventDefault();
    if (down && e.type === "pointerdown") canvas.setPointerCapture(e.pointerId);
    touching = down;
    moved = e.timeStamp;
    arm();
    sendCtrl({ touch: [...at(e), down] });
  };
  canvas.addEventListener("pointerdown", touch(true));
  canvas.addEventListener("pointermove", (e) => { if (touching && e.timeStamp - moved >= 40) { moved = e.timeStamp; touch(true)(e); } });
  canvas.addEventListener("pointerup", touch(false));
  canvas.addEventListener("pointercancel", touch(false));

  // the keypad: press and release follow the finger, so holding Esc quits the app as on the device
  const PAD = [["Esc", "Escape"], ["Tab", "Tab"], ["←", "ArrowLeft"], ["↑", "ArrowUp"], ["↓", "ArrowDown"], ["→", "ArrowRight"],
               ["Bksp", "Backspace"], ["Enter", "Enter"]];
  const pad = h("div", { class: "keys" }, ...PAD.map(([label, name]) => {
    const b = h("button", { type: "button", text: label });
    let down = false;
    const up = (e) => { e.preventDefault(); if (down) { down = false; key(name, false); } };
    b.addEventListener("pointerdown", (e) => { e.preventDefault(); if (mine === "you") { down = true; key(name, true); } });
    b.addEventListener("pointerup", up);
    b.addEventListener("pointercancel", up);
    b.addEventListener("pointerleave", up);
    return b;
  }));

  const panel = h("div", { hidden: "", class: "sect" }, h("div", { class: "btns" }, pick, ctlBtn, stopBtn), canvas, pad);
  startBtn.addEventListener("click", start);
  stopBtn.addEventListener("click", () => stop("Stopped. Press Start mirror to watch."));
  const visibility = () => { if (document.visibilityState === "hidden" && mirroring) stop("Stopped because the page was hidden"); };
  document.addEventListener("visibilitychange", visibility);
  root.append(ui.head({ title: "Screen", sub: "The Cardputer's display, live" }), bar, empty, panel,
              h("p", { class: "note", text: "The Cardputer's screen, live. With control, the keypad and your keyboard "
                + "(click the screen first) press its keys. The JumpBox screen shows REMOTE CONTROL meanwhile, and it is logged." }));
  return () => {
    dead = true;
    clearTimeout(retry);
    clearTimeout(idle);
    document.removeEventListener("visibilitychange", visibility);
    if (ws) ws.close();
    ws = null;
  };
});
