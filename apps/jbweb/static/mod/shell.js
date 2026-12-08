"use strict";
// Web shell page: a login shell as pi on the Cardputer, in xterm.js (vendored, served by jbweb).
// WebSocket messages are binary: 0x00 + JSON control, 0x01 + terminal bytes. A dropped connection comes back with
// the session token and gets the output it missed; the site keeps the shell 60 s for that. Nothing starts until
// "Open shell" is pressed; a page hidden for 60 s lets the shell end, back sooner it reconnects.
jbw.page("shell", (root) => {
  const { h, api, ui } = jbw;
  const state = h("p", { class: "status", role: "status", text: "Closed. Press Open shell to start one." });
  const box = h("div", { class: "term", hidden: "" });
  const newBtn = h("button", { type: "button", text: "New session", hidden: "" });
  const openBtn = h("button", { type: "button", class: "primary", text: "Open shell" });
  const closeBtn = h("button", { type: "button", class: "quiet", text: "Close shell", hidden: "" });
  const bar = ui.bar(state, openBtn, closeBtn, newBtn);
  const empty = h("div", { class: "empty" }, ui.icon("term"), h("p", { class: "t", text: "No shell open" }),
    h("p", { text: "Nothing runs until you press Open shell. The Cardputer shows WEB SHELL OPEN while it is." }));
  let active = false, hideTimer = null, hiddenAt = 0;
  let term = null, ws = null, token = null, dead = false, ctrl = false, retry = null, sheet = null, mo = null, ro = null;
  const say = (t) => {
    state.textContent = t;
    bar.tone(t === "connected" ? "ok" : t.endsWith("…") ? "warn" : t.startsWith("ended") ? "bad" : "idle");
  };
  const setOpen = (on) => {   // a shell is running: Close/New show; otherwise Open shows again
    openBtn.hidden = on; closeBtn.hidden = newBtn.hidden = !on;
    openBtn.disabled = false; openBtn.textContent = "Open shell";
    openBtn.classList.toggle("busy", false);
    empty.hidden = on || !box.hidden;
  };

  // phone keyboards lack these; arrows follow the terminal's cursor-key mode (nano, less, top switch it)
  const ARROW = { "←": "D", "↑": "A", "↓": "B", "→": "C" };
  const keyBtn = (label, fn) => { const b = h("button", { type: "button", text: label }); b.addEventListener("click", () => { fn(b); if (term) term.focus(); }); return b; };
  const ctrlBtn = keyBtn("Ctrl", (b) => { ctrl = !ctrl; b.classList.toggle("on", ctrl); });
  const keys = h("div", { class: "keys", hidden: "" }, keyBtn("Esc", () => send("\x1b")), keyBtn("Tab", () => send("\t")), ctrlBtn,
    ...Object.keys(ARROW).map((a) => keyBtn(a, () => send((term.modes.applicationCursorKeysMode ? "\x1bO" : "\x1b[") + ARROW[a]))));

  function send(text) {
    if (!ws || ws.readyState !== 1) return;
    const b = new TextEncoder().encode(text);
    for (let i = 0; i < b.length; i += 4000) {   // the site takes messages up to 4 KB
      const part = b.subarray(i, i + 4000), m = new Uint8Array(part.length + 1);
      m[0] = 1;
      m.set(part, 1);
      ws.send(m);
    }
  }
  function sendCtrl(obj) {
    if (ws && ws.readyState === 1) ws.send(new Uint8Array([0, ...new TextEncoder().encode(JSON.stringify(obj))]));
  }

  async function explain() {   // the socket was refused before it opened: ask why
    const r = await api("/api/m/shell/status");
    if (dead || ws) return;
    active = false;
    box.hidden = keys.hidden = true;
    setOpen(false);
    say("ended: " + (!r.ok ? "could not connect" : !r.j.helper ? "the shell helper is not running on the Cardputer"
      : r.j.sessions >= r.j.max ? r.j.max + " shells are open already" : "could not connect"));
  }

  function connect() {
    const sock = ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/api/m/shell/ws"
      + (token ? "?resume=" + encodeURIComponent(token) : ""), ["jbw." + jbw.csrf()]);
    let opened = false;
    sock.binaryType = "arraybuffer";
    sock.onopen = () => { opened = true; sendCtrl({ size: [term.cols, term.rows] }); };
    sock.onmessage = (e) => {
      const b = new Uint8Array(e.data);
      if (b[0] === 1) { term.write(b.subarray(1)); return; }
      const c = JSON.parse(new TextDecoder().decode(b.subarray(1)));
      if (c.token) { token = c.token; say("connected"); }
      if (c.ended) { token = null; active = false; setOpen(false); say("ended: " + c.ended); }
    };
    sock.onclose = () => {
      if (ws !== sock) return;   // replaced by a new session
      ws = null;
      if (dead) return;
      if (token) { say("reconnecting…"); retry = setTimeout(connect, 2000); }   // the site holds the shell 60 s
      else if (!opened) explain();
      else if (!state.textContent.startsWith("ended")) { active = false; setOpen(false); say("ended: connection lost"); }
    };
  }

  function end() {
    clearTimeout(retry);
    sendCtrl({ end: true });
    if (ws) ws.close();
    ws = token = null;
  }

  // Size the terminal to its box. xterm keeps its cell size private; this is how its own fit addon reads it.
  function fit() {
    const d = term._core && term._core._renderService && term._core._renderService.dimensions;
    if (!d || !d.css.cell.width || !d.css.cell.height) return;
    const bar = (term._core.viewport && term._core.viewport.scrollBarWidth) || 0;
    const cols = Math.max(20, Math.floor((box.clientWidth - bar) / d.css.cell.width));
    const rows = Math.max(5, Math.floor(box.clientHeight / d.css.cell.height));
    if (cols !== term.cols || rows !== term.rows) term.resize(cols, rows);
  }

  // xterm's DOM renderer writes its colours and cell sizes into <style> elements, which the page's CSP
  // (style-src 'self') blocks; a constructed stylesheet (CSSOM, which CSP allows) carries the same text.
  function adoptStyles() {
    sheet = new CSSStyleSheet();
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
    const sync = () => sheet.replaceSync([...box.querySelectorAll("style")].map((s) => s.textContent).join("\n"));
    mo = new MutationObserver(sync);
    mo.observe(box, { subtree: true, childList: true, characterData: true });
  }

  function loadXterm() {
    if (window.Terminal) return Promise.resolve();
    const css = document.createElement("link");
    css.rel = "stylesheet";
    css.href = "/static/vendor/xterm/xterm.css";
    document.head.append(css);
    return new Promise((ok, fail) => {
      const sc = document.createElement("script");
      sc.src = "/static/vendor/xterm/xterm.js";
      sc.onload = ok;
      sc.onerror = fail;
      document.head.append(sc);
    });
  }

  function build() {
    adoptStyles();
    term = new window.Terminal({ cursorBlink: true, fontSize: 14, scrollback: 2000 });
    term.open(box);
    term.onData((d) => {
      if (ctrl && d.length === 1) {   // Ctrl then a key: that key's control code
        const c = d.toUpperCase().charCodeAt(0);
        if (c >= 64 && c < 96) d = String.fromCharCode(c - 64);
        ctrl = false;
        ctrlBtn.classList.toggle("on", false);
      }
      send(d);
    });
    term.onResize(({ cols, rows }) => sendCtrl({ size: [cols, rows] }));
    ro = new ResizeObserver(fit);
    ro.observe(box);
  }

  async function openShell() {
    if (active) return;
    active = true;
    token = null;
    openBtn.disabled = true;
    openBtn.textContent = "Connecting…";
    openBtn.classList.toggle("busy", true);
    say("Connecting…");
    try { await loadXterm(); } catch (e) { active = false; setOpen(false); say("ended: the terminal could not load"); return; }
    if (dead || !active) return;
    box.hidden = keys.hidden = false;   // xterm measures its box, so show it first
    if (term) term.reset(); else build();
    setOpen(true);
    fit();
    term.focus();
    connect();
  }

  function closeShell() {
    active = false;
    end();
    box.hidden = keys.hidden = true;
    setOpen(false);
    say("Closed. Press Open shell to start one.");
  }

  // A hidden page (phone locked, tab switched) keeps its shell for the site's 60 s hold, then lets it end.
  function expire() {
    hideTimer = null;
    if (!active) return;
    active = false;
    end();
    setOpen(false);
    say("ended: closed after 60 s with the page hidden");
  }
  function visibility() {
    if (document.visibilityState === "hidden") {
      if (!active || hideTimer) return;
      hiddenAt = Date.now();
      hideTimer = setTimeout(expire, 60000);
      return;
    }
    if (!hideTimer) return;
    clearTimeout(hideTimer);
    hideTimer = null;
    if (Date.now() - hiddenAt >= 60000) { expire(); return; }   // timers sleep with the phone
    if (active && token && !ws) { clearTimeout(retry); say("reconnecting…"); connect(); }
  }
  document.addEventListener("visibilitychange", visibility);

  newBtn.addEventListener("click", () => {
    end();
    term.reset();
    say("Connecting…");
    connect();
  });
  root.append(ui.head({ title: "Shell", sub: "Terminal on the Cardputer as pi",
    acts: [ui.iconBtn("sliders", "Shell settings", () => ui.settingsSheet("shell", "Shell"))] }), bar, empty, box, keys,
              h("p", { class: "note", text: "A login shell as pi on the Cardputer; sudo asks for pi's password. "
                + "The Cardputer's screen shows WEB SHELL OPEN while a shell is open, and each one is logged." }));
  openBtn.addEventListener("click", openShell);
  closeBtn.addEventListener("click", closeShell);
  return () => {
    dead = true;
    clearTimeout(hideTimer);
    document.removeEventListener("visibilitychange", visibility);
    end();
    if (ro) ro.disconnect();
    if (mo) mo.disconnect();
    if (sheet) document.adoptedStyleSheets = document.adoptedStyleSheets.filter((s) => s !== sheet);
    if (term) term.dispose();
  };
});
