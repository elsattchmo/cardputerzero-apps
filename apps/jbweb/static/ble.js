"use strict";
// BLE explorer (core, #ble): scan for Bluetooth Low Energy devices (RSSI, name, address, advertised services,
// manufacturer data), connect to one (one at a time), browse its services, characteristics and descriptors (standard
// UUIDs by name), read (hex, UTF-8, numbers), write (hex or text, with or without response, asked first) and subscribe
// to notifications (a live log; they stop when this page is hidden or left). All through jbweb-btd (jbweb/bluetooth.py).
jbw.page("ble", (root) => {
  const { h, api, ui } = jbw;
  let dead = false, conn = null, notifying = new Set(), lastTree = [], lastDevs = null;
  const NAMES = { "1800": "Generic Access", "1801": "Generic Attribute", "180a": "Device Information", "180f": "Battery",
    "180d": "Heart Rate", "1809": "Health Thermometer", "181a": "Environmental Sensing", "1816": "Cycling Speed and Cadence",
    "1818": "Cycling Power", "1819": "Location and Navigation", "1812": "Human Interface Device", "1805": "Current Time",
    "2a00": "Device Name", "2a01": "Appearance", "2a04": "Connection Parameters", "2a05": "Service Changed", "2a19": "Battery Level",
    "2a29": "Manufacturer Name", "2a24": "Model Number", "2a25": "Serial Number", "2a26": "Firmware Revision",
    "2a27": "Hardware Revision", "2a28": "Software Revision", "2a23": "System ID", "2a37": "Heart Rate Measurement",
    "2a38": "Body Sensor Location", "2a6e": "Temperature", "2a6f": "Humidity", "2a6d": "Pressure", "2a1c": "Temperature Measurement",
    "2a2b": "Current Time", "2902": "Notifications (CCCD)", "2901": "User Description", "2904": "Presentation Format",
    "6e400001-b5a3-f393-e0a9-e50e24dcca9e": "Nordic UART", "6e400002-b5a3-f393-e0a9-e50e24dcca9e": "UART RX (write)",
    "6e400003-b5a3-f393-e0a9-e50e24dcca9e": "UART TX (notify)" };
  const short = (u) => { const m = /^0000([0-9a-f]{4})-0000-1000-8000-00805f9b34fb$/.exec(u); return m ? m[1] : u; };
  const uname = (u) => NAMES[short(u)] || NAMES[u] || null;
  const label = (u) => { const n = uname(u); return n ? n + " (" + short(u) + ")" : short(u); };
  const bytes = (hex) => (hex.match(/../g) || []).map((x) => parseInt(x, 16));
  function views(hex) {   // hex, UTF-8 (if printable), little-endian numbers for 1, 2 and 4 bytes
    const b = bytes(hex), out = ["hex " + (hex || "(empty)")];
    let s = "";
    try { s = decodeURIComponent(b.map((x) => "%" + x.toString(16).padStart(2, "0")).join("")); } catch (e) { s = ""; }
    if (s && /^[\x20-\x7e -￿\r\n\t]*$/.test(s)) out.push("text \"" + s + "\"");
    if (b.length === 1) out.push("u8 " + b[0] + ", i8 " + (b[0] << 24 >> 24));
    if (b.length === 2) { const u = b[0] | (b[1] << 8); out.push("u16 " + u + ", i16 " + (u << 16 >> 16)); }
    if (b.length === 4) { const u = (b[0] | (b[1] << 8) | (b[2] << 16) | (b[3] << 24)) >>> 0; out.push("u32 " + u + ", i32 " + (u | 0)); }
    return out.join(" · ");
  }

  const scanBtn = ui.btn("Scan (8 s)", "primary");
  const found = ui.list();
  const msg = h("p", { class: "err", role: "alert", hidden: "" });
  const connName = h("h2", { text: "Not connected" });
  const discBtn = ui.btn("Disconnect", "quiet");
  discBtn.hidden = true;
  const tree = h("div", {});
  const logBox = h("div", { class: "list mono", "aria-live": "polite" });
  const clearLog = ui.btn("Clear", "quiet", () => logBox.replaceChildren());

  function devRow(d) {
    const b = ui.btn(d.connected ? "Connected" : "Connect", "primary");
    b.disabled = !!conn;
    ui.action(b, async () => { const r = await api("/api/ble/connect", { mac: d.mac }, { timeout: 60000 }); if (r.ok && !dead) setConn(d, r.j.tree); return r; },
      { busy: "Connecting…", done: "Connected to " + (d.name || d.mac) });
    const svcs = (d.uuids || []).map((u) => uname(u) || short(u)).join(", ");
    const mfr = Object.entries(d.mfr || {}).map(([k, v]) => "mfr " + k + ": " + v).join(", ");
    const sub = [d.mac, d.rssi + " dBm", d.type, svcs, mfr].filter(Boolean).join(" · ");
    return h("div", { class: "li" }, h("div", { class: "grow" }, h("span", { class: "t", text: d.name || "(no name)" }), h("span", { class: "s muted", text: sub })),
      h("div", { class: "btns" }, b));
  }
  function renderFound() {
    if (lastDevs) found.replaceChildren(...(lastDevs.length ? lastDevs.map(devRow) : [h("p", { class: "muted", text: "Nothing heard: is the device advertising?" })]));
  }
  ui.action(scanBtn, async () => {
    const r = await api("/api/ble/scan", { secs: 8 }, { timeout: 30000 });
    if (r.ok && !dead) { lastDevs = r.j.devices; renderFound(); }
    return r;
  }, { busy: "Scanning…", done: (r) => r.j.devices.length + " found" });

  function valueOut() { return h("p", { class: "s mono ble-val" }); }
  function readBtn(id, out) {
    const b = ui.btn("Read", "");
    ui.action(b, async () => { const r = await api("/api/ble/read", { id }, { timeout: 35000 }); if (r.ok) out.textContent = views(r.j.hex); return r; }, { busy: "Reading…" });
    return b;
  }
  function writeForm(c) {
    const input = h("input", { type: "text", placeholder: "hex: 01 0a ff, or text", autocomplete: "off" });
    const fmt = h("select", {}, h("option", { value: "hex", text: "hex" }), h("option", { value: "text", text: "text" }));
    const resp = h("input", { type: "checkbox" });
    resp.checked = c.flags.includes("write");
    const go = ui.btn("Write", "");
    const toHex = () => (fmt.value === "hex" ? input.value.replace(/[\s:,-]/g, "").toLowerCase()
      : Array.from(unescape(encodeURIComponent(input.value)), (ch) => ch.charCodeAt(0).toString(16).padStart(2, "0")).join(""));
    const ok = () => /^([0-9a-f]{2}){1,512}$/.test(toHex());   // bad input: no question, just the error
    ui.action(go, async () => {
      const hx = toHex();
      if (!ok()) return { ok: false, j: { err: "Give 1-512 bytes (hex pairs, or text)" } };
      return api("/api/ble/write", { id: c.id, hex: hx, response: resp.checked, confirm: true }, { timeout: 35000 });
    }, { busy: "Writing…", done: "Written", confirm: () => (ok() ? "Write " + toHex().length / 2 + " byte(s) to " + label(c.uuid) + "?" : null), ok: "Write" });
    return h("div", { class: "row" }, input, fmt, ui.field("with response", resp), go);
  }
  function notifyBtn(c) {
    const b = ui.btn(notifying.has(c.id) ? "Stop notify" : "Notify", "");
    ui.action(b, async () => {
      const on = !notifying.has(c.id);
      const r = await api("/api/ble/notify", { id: c.id, on }, { timeout: 35000 });
      if (r.ok) { if (on) notifying.add(c.id); else notifying.delete(c.id); }
      return r;
    }, { busy: "…", done: () => { b.textContent = notifying.has(c.id) ? "Stop notify" : "Notify"; } });   // after busy puts the old label back
    return b;
  }
  function renderTree(svcs) {
    lastTree = svcs;
    tree.replaceChildren(...svcs.map((s) => ui.card(h("h3", { text: label(s.uuid) + (s.primary ? "" : " (secondary)") }),
      ...s.chars.map((c) => {
        const out = valueOut(), acts = [];
        if (c.flags.includes("read")) acts.push(readBtn(c.id, out));
        if (c.flags.includes("notify") || c.flags.includes("indicate")) acts.push(notifyBtn(c));
        const canWrite = c.flags.includes("write") || c.flags.includes("write-without-response");
        return h("div", { class: "li ble-char" }, h("div", { class: "grow" }, h("span", { class: "t", text: label(c.uuid) }),
          h("span", { class: "s muted", text: c.flags.join(", ") }), out, canWrite ? writeForm(c) : null,
          ...c.descs.map((d) => { const o = valueOut(); return h("div", { class: "row" }, h("span", { class: "s", text: "· " + label(d.uuid) }), readBtn(d.id, o), o); })),
        h("div", { class: "btns" }, ...acts));
      }))));
  }
  function setConn(d, svcs) {
    conn = d;
    notifying = new Set();
    connName.textContent = d ? "Connected: " + (d.name || d.mac) : "Not connected";
    discBtn.hidden = !d;
    renderTree(d ? svcs || [] : []);
    renderFound();
  }
  ui.action(discBtn, async () => { const r = await api("/api/ble/disconnect", {}); if (r.ok) setConn(null); return r; }, { busy: "…", done: "Disconnected" });

  const offBle = jbw.on("ble", (e) => {
    const ev = JSON.parse(e.data);
    if (dead) return;
    if (ev.connected === false) { setConn(null); ui.toast("The device disconnected", "bad"); return; }
    if (!ev.id || !notifying.has(ev.id)) return;
    const c = new Date(ev.t * 1000).toLocaleTimeString();
    logBox.prepend(h("div", { class: "li", text: c + " " + ev.id.split("/").pop() + " " + views(ev.hex) }));
    while (logBox.children.length > 200) logBox.lastChild.remove();
  });
  // hidden or left: notifications stop at cp0 (they would only pile up); coming back, subscribe again by hand
  const stopAll = () => { if (notifying.size) { notifying.clear(); api("/api/ble/stop", {}); if (conn) renderTree(lastTree); } };
  const onVis = () => { if (document.hidden) stopAll(); };
  document.addEventListener("visibilitychange", onVis);
  (async () => {
    const r = await api("/api/ble/tree");
    if (dead) return;
    if (!r.ok) { msg.textContent = ui.errText(r); msg.hidden = false; scanBtn.disabled = r.status === 409 && r.j.code === "bt_off"; return; }
    if (r.j.mac) setConn({ mac: r.j.mac, name: "" }, r.j.tree);
  })();

  root.append(ui.head({ title: "BLE explorer", sub: "Bluetooth Low Energy devices: services, read, write, notify", back: "#system" }), msg,
    ui.card(h("div", { class: "head" }, h("h2", { text: "Nearby" }), scanBtn), found),
    ui.card(h("div", { class: "head" }, connName, discBtn), h("p", { class: "note", text: "One device at a time. Connects and writes are logged." }), tree),
    ui.card(h("div", { class: "head" }, h("h2", { text: "Notifications" }), clearLog), logBox));
  return () => { dead = true; offBle(); if (document.removeEventListener) document.removeEventListener("visibilitychange", onVis); stopAll(); };
});
