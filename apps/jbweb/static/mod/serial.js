"use strict";
// Serial console page: a USB-serial adapter, the Grove UART or a Bluetooth serial port (bound under System -> Bluetooth) in xterm.js, as the web shell (same frames: 0x00 + JSON
// control, 0x01 + bytes; a dropped link resumes with the token within 60 s). Per-port settings live in a gear sheet.
// Nothing opens until Connect. jbw.pickPort (set by the I/O page) preselects a port.
jbw.page("serial", (root) => {
  const { h, api, ui } = jbw;
  let ports = [], logs = [], bauds = [], sel = jbw.pickPort || null;
  jbw.pickPort = null;
  let term = null, ws = null, token = null, dead = false, active = false, retry = null, poll = null, sheet = null, mo = null, ro = null;
  let logging = null;
  const state = h("p", { class: "status", role: "status", text: "Pick a port, then Connect." });
  const connectBtn = ui.btn("Connect", "primary"), closeBtn = ui.btn("Disconnect", "quiet"), breakBtn = ui.btn("Send Break");
  const logBtn = ui.btn("Save to log");
  closeBtn.hidden = breakBtn.hidden = logBtn.hidden = true;
  const bar = ui.bar(state, connectBtn, breakBtn, logBtn, closeBtn);
  const list = ui.list(), logList = ui.list();
  const box = h("div", { class: "term", hidden: "" });
  const empty = h("div", { class: "empty" }, ui.icon("term"), h("p", { class: "t", text: "No port open" }),
    h("p", { text: "Pick a port and press Connect. Settings are under the sliders button." }));
  const say = (t) => {
    state.textContent = t;
    bar.tone(t.startsWith("connected") ? "ok" : t.endsWith("…") ? "warn" : t.startsWith("ended") ? "bad" : "idle");
  };
  const port = () => ports.find((p) => p.id === sel);

  function renderPorts() {
    list.replaceChildren(...(ports.length ? ports.map((p) => {
      const pill = p.why ? ui.pill(p.mode === "i2c" ? "I2C mode" : "Unavailable", "warn") : p.busy ? ui.pill("In use", "live")
        : p.id === sel ? ui.pill("Selected", "ok") : ui.pill(p.kind === "bt" ? "Bluetooth" : p.settings.baud + " baud", "idle");
      const s = p.settings;
      const sub = p.why ? p.why + ": switch Grove to UART mode to use it"
        : p.kind === "bt" ? "Baud and framing are ignored over Bluetooth · Enter sends " + s.ending.toUpperCase()
        : s.data + (s.parity[0].toUpperCase()) + s.stop + (s.flow !== "none" ? " · " + s.flow : "") + " · Enter sends " + s.ending.toUpperCase();
      return ui.li({ title: p.label + (p.kind === "grove" ? " (ttyS0)" : ""), sub, end: pill, onclick: () => { sel = p.id; renderPorts(); renderBar(); } });
    }) : [ui.li({ title: "No serial ports", sub: "Plug a USB-serial adapter into USB-A or USB-C, use the Grove UART, or bind a Bluetooth serial device under System → Bluetooth." })]));
    logList.replaceChildren(...(logs.length ? logs.map((l) => {
      const del = ui.btn("Delete", "quiet");
      ui.action(del, async () => { const r = await api("/api/m/serial/delete_log", { name: l.name }); if (r.ok) load(); return r; },
        { confirm: "Delete " + l.name + "?", ok: "Delete", danger: true, done: "Deleted" });
      const dl = h("a", { href: "/api/m/serial/log?name=" + encodeURIComponent(l.name), download: l.name, class: "btn", text: "Download" });
      return h("div", { class: "li" }, h("span", { class: "grow" }, h("span", { class: "t mono", text: l.name }),
        h("span", { class: "s muted", text: Math.ceil(l.size / 1024) + " KB · " + new Date(l.ts * 1000).toLocaleString() })), h("div", { class: "btns" }, dl, del));
    }) : [ui.li({ title: "No logs yet", sub: "Save to log while connected keeps what the port sends." })]));
  }
  function renderBar() {
    const p = port();
    connectBtn.hidden = active;
    closeBtn.hidden = breakBtn.hidden = logBtn.hidden = !active;
    connectBtn.disabled = !p || !!p.why || (p.busy && !active);
    logBtn.textContent = logging ? "Stop log" : "Save to log";
    empty.hidden = active;
    if (!active && !state.textContent.startsWith("ended")) say(!p ? "Pick a port, then Connect." : p.why ? p.why + "." : p.busy ? "Port in use by another page." : "Ready: " + p.label + ".");
  }
  async function load() {
    const r = await api("/api/m/serial/status");
    if (dead || !r.ok) return;
    ports = r.j.ports; logs = r.j.logs; bauds = r.j.bauds;
    if (!sel && ports.length) sel = (ports.find((p) => !p.why && !p.busy) || ports[0]).id;
    renderPorts();
    renderBar();
  }

  // ---- terminal: the shell page's xterm set-up (vendored xterm, CSP-safe styles, fit to the box) ----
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
  function fit() {
    const d = term._core && term._core._renderService && term._core._renderService.dimensions;
    if (!d || !d.css.cell.width || !d.css.cell.height) return;
    const cols = Math.max(20, Math.floor(box.clientWidth / d.css.cell.width)), rows = Math.max(5, Math.floor(box.clientHeight / d.css.cell.height));
    if (cols !== term.cols || rows !== term.rows) term.resize(cols, rows);
  }
  function build() {
    sheet = new CSSStyleSheet();
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
    mo = new MutationObserver(() => sheet.replaceSync([...box.querySelectorAll("style")].map((s) => s.textContent).join("\n")));
    mo.observe(box, { subtree: true, childList: true, characterData: true });
    term = new window.Terminal({ cursorBlink: true, fontSize: 14, scrollback: 5000 });
    term.open(box);
    term.onData(send);
    ro = new ResizeObserver(fit);
    ro.observe(box);
  }

  function send(text) {
    if (!ws || ws.readyState !== 1) return;
    const b = new TextEncoder().encode(text);
    for (let i = 0; i < b.length; i += 4000) {
      const part = b.subarray(i, i + 4000), m = new Uint8Array(part.length + 1);
      m[0] = 1;
      m.set(part, 1);
      ws.send(m);
    }
  }
  const sendCtrl = (obj) => { if (ws && ws.readyState === 1) ws.send(new Uint8Array([0, ...new TextEncoder().encode(JSON.stringify(obj))])); };

  function stopped(why) {
    active = false; token = null; logging = null;
    box.hidden = true;
    say("ended: " + why);
    renderBar();
    load();
  }
  function connect() {
    const q = token ? "resume=" + encodeURIComponent(token) : "port=" + encodeURIComponent(sel);
    const sock = ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/api/m/serial/ws?" + q, ["jbw." + jbw.csrf()]);
    let opened = false;
    sock.binaryType = "arraybuffer";
    sock.onopen = () => { opened = true; };
    sock.onmessage = (e) => {
      const b = new Uint8Array(e.data);
      if (b[0] === 1) { term.write(b.subarray(1)); return; }
      const c = JSON.parse(new TextDecoder().decode(b.subarray(1)));
      if (c.token) { token = c.token; say("connected: " + c.label); }
      if ("log" in c) { logging = c.log; renderBar(); if (c.log) ui.toast("Saving to " + c.log); }
      if (c.ended) { token = null; stopped(c.ended); }
    };
    sock.onclose = () => {
      if (ws !== sock) return;
      ws = null;
      if (dead || !active) return;
      if (token) { say("reconnecting…"); retry = setTimeout(connect, 2000); }   // the site holds the port 60 s
      else if (!opened) stopped(port() && port().busy ? "Port in use" : "could not open the port (in use or gone)");
      else stopped("connection lost");
    };
  }
  function end() {
    clearTimeout(retry);
    sendCtrl({ end: true });
    if (ws) ws.close();
    ws = token = null;
  }

  ui.action(connectBtn, async () => {
    if (active || !port()) return null;
    try { await loadXterm(); } catch (e) { return { ok: false, j: { err: "The terminal could not load" } }; }
    if (dead) return null;
    active = true;
    box.hidden = false;
    if (term) term.reset(); else build();
    fit();
    term.focus();
    say("Connecting…");
    renderBar();
    connect();
    return null;
  }, { busy: "Connecting…" });
  closeBtn.addEventListener("click", () => { end(); active = false; box.hidden = true; logging = null; say("Closed."); renderBar(); load(); });
  breakBtn.addEventListener("click", () => { sendCtrl({ break: true }); ui.toast("Break sent"); if (term) term.focus(); });
  logBtn.addEventListener("click", () => sendCtrl({ log: !logging }));

  // ---- per-port settings sheet ----
  function settingsSheet() {
    const p = port();
    if (!p) { ui.toast("Pick a port first", "warn"); return; }
    const s = p.settings;
    const opt = (v, t) => h("option", { value: String(v), text: t || String(v) });
    const sel_ = (vals, cur) => { const e = h("select", {}, ...vals.map(([v, t]) => opt(v, t))); e.value = String(cur); return e; };
    const custom = !bauds.includes(s.baud);
    const baud = sel_([...bauds.map((b) => [b, String(b)]), ["custom", "Custom…"]], custom ? "custom" : s.baud);
    const baudN = h("input", { type: "number", min: "50", max: "4000000", inputmode: "numeric" });
    baudN.value = String(s.baud);
    const baudF = ui.field("Custom baud (50-4000000)", baudN);
    baudF.hidden = !custom;
    baud.addEventListener("change", () => { baudF.hidden = baud.value !== "custom"; });
    const data = sel_([[8, "8"], [7, "7"], [6, "6"], [5, "5"]], s.data);
    const parity = sel_([["none", "None"], ["even", "Even"], ["odd", "Odd"]], s.parity);
    const stop = sel_([[1, "1"], [2, "2"]], s.stop);
    const flow = sel_([["none", "None"], ["rtscts", "RTS/CTS"], ["xonxoff", "XON/XOFF"]], s.flow);
    const ending = sel_([["cr", "CR"], ["lf", "LF"], ["crlf", "CR LF"]], s.ending);
    const echo = h("input", { type: "checkbox" });
    echo.checked = !!s.echo;
    const save = h("button", { type: "submit", class: "primary", text: "Save settings" });
    const form = h("form", { class: "form" }, ui.field("Baud", baud), baudF, ui.cols(ui.field("Data bits", data), ui.field("Parity", parity)),
      ui.cols(ui.field("Stop bits", stop), ui.field("Flow control", flow)), ui.field("Enter sends", ending), ui.field("Local echo", echo), save,
      h("p", { class: "note", text: "Kept for " + p.label + ". An open port takes new settings at once." }));
    const d = ui.sheet(p.label + " settings", form);
    ui.action(save, async () => {
      const body = { port: p.id, baud: baud.value === "custom" ? Number(baudN.value) : Number(baud.value), data: Number(data.value),
        parity: parity.value, stop: Number(stop.value), flow: flow.value, ending: ending.value, echo: echo.checked };
      const r = await api("/api/m/serial/configure", body);
      if (r.ok) { d.close(); load(); }
      return r;
    }, { form, busy: "Saving…", done: "Saved" });
  }

  root.append(ui.head({ title: "Serial", sub: "USB-serial adapters and the Grove UART",
    acts: [ui.iconBtn("sliders", "Port settings", settingsSheet), ui.iconBtn("refresh", "Refresh ports", load)] }),
  ui.card("Ports", list), bar, empty, box, ui.card("Session logs", logList),
  h("p", { class: "note", text: "One page per port at a time. Each session is logged with who, which port and how long. "
    + "Grove: yellow is TX, white is RX (3.3 V); Grove must be in UART mode." }));
  load();
  poll = setInterval(() => { if (document.visibilityState !== "hidden") load(); }, 5000);
  return () => {
    dead = true;
    clearInterval(poll);
    end();
    if (ro) ro.disconnect();
    if (mo) mo.disconnect();
    if (sheet) document.adoptedStyleSheets = document.adoptedStyleSheets.filter((x) => x !== sheet);
    if (term) term.dispose();
  };
});
