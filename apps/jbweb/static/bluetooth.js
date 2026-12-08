"use strict";
// Bluetooth (core; the System page's Bluetooth pane, or #bluetooth alone).
// "This cp0": reach cp0 over Bluetooth (jbweb-btd): Make discoverable (120 s), the pairing code to compare and accept,
// the Bluetooth network (PAN, 10.78.0.1) and the serial console switches, who is connected now.
// "Devices": the devices cp0 knows, nearby ones after a scan; pair, connect, disconnect, trust, remove, and a serial
// port for devices that offer one (then it is in Serial). Every call is one of the root helper's fixed verbs
// (jbweb/bluetooth.py). bluetooth.service may be off (cp0-tune switches it off): then it says so and points at Services.
jbw.page("bluetooth", (root) => {
  const { h, api, ui } = jbw;
  let dead = false, st = null, until = 0;
  const KIND = { "audio-card": "speaker", "audio-headset": "headset", "audio-headphones": "headphones", "input-keyboard": "keyboard",
    "input-mouse": "mouse", "input-gaming": "game controller", "input-tablet": "tablet", phone: "phone", computer: "computer" };
  const state = ui.pill("…", "idle");
  const openSvc = ui.btn("Open Services", "primary", () => { if (jbw.showServices) jbw.showServices(); else location.hash = "#system"; });
  const off = h("div", { class: "warn", hidden: "" }, h("p", { text: "Bluetooth is off: turn it on in Services." }), h("div", { class: "btns" }, openSvc));
  const msg = h("p", { class: "err", role: "alert", hidden: "" });
  const list = ui.list();
  const scan = ui.btn("Scan (8 s)", "primary");
  const out = ui.audioOut();   // a speaker just connected shows up there

  // ---- this cp0 ----
  const meState = ui.pill("…", "idle");
  const meLine = h("p", { class: "muted", role: "status" });
  const disc = ui.btn("Make discoverable", "primary");
  const discLeft = h("span", { class: "muted" });
  const code = h("p", { class: "bt-code mono", "aria-live": "assertive" });
  const codeWho = h("p", {});
  const accept = ui.btn("Codes match: pair", "primary"), reject = ui.btn("Reject", "quiet");
  const pairBox = h("div", { class: "warn", hidden: "" }, codeWho, code,
    h("p", { class: "note", text: "The same code is on the Cardputer (Y accepts there). Pair only if your phone or laptop shows it too." }),
    h("div", { class: "btns" }, accept, reject));
  const pan = h("input", { type: "checkbox" }), spp = h("input", { type: "checkbox" });
  const clients = ui.list();
  const meErr = h("p", { class: "err", role: "alert", hidden: "" });
  const how = h("details", {}, h("summary", { text: "How to connect a phone or laptop" }),
    h("ol", {},
      h("li", { text: "Press Make discoverable here (or B on the Cardputer's Status page)." }),
      h("li", { text: "Windows: Settings → Bluetooth & devices → Add device → Bluetooth → pick cp0. Android: Settings → Connected devices → Pair new device → cp0." }),
      h("li", { text: "Check the 6-digit code matches the one here and on the Cardputer, then accept it on both sides." }),
      h("li", { text: "Network: Windows: Control Panel → Devices and Printers → right-click cp0 → Connect using → Access point; Android: cp0's settings (gear) → turn on Internet access. Then open http://10.78.0.1:8780 (or ssh pi@10.78.0.1)." }),
      h("li", { text: "Serial console (if on): Windows: More Bluetooth settings → COM Ports shows cp0's outgoing COM port; open it in PuTTY at any speed and log in. Android: a Bluetooth serial terminal app." })));
  const meCard = ui.card(h("div", { class: "head" }, h("h2", { text: "This cp0" }), meState), meLine, meErr,
    h("div", { class: "btns" }, disc, discLeft), pairBox,
    ui.field("Bluetooth network (PAN): web page, SSH and file transfer at 10.78.0.1", pan),
    ui.field("Serial console over Bluetooth (a login on RFCOMM channel 1)", spp),
    h("p", { class: "note", text: "Only devices you paired here, with a matching code, can connect. Every pairing and connection is logged." }),
    h("h3", { text: "Connected to cp0" }), clients, how);

  const left = () => Math.max(0, Math.round((until - Date.now()) / 1000));
  function tick() {
    const n = left();
    discLeft.textContent = n ? "Discoverable: " + n + " s" : "";
    disc.textContent = n ? "Discoverable…" : "Make discoverable";
    disc.disabled = !!n || !st || !st.ready;
  }
  function showMe(s) {
    st = s && !s.down ? s : null;
    meErr.hidden = true;
    if (!st) {
      ui.tone(meState, "idle");
      meState.textContent = "Off";
      meLine.textContent = "Bluetooth is off (or its helper is not running): turn it on in Services.";
      pairBox.hidden = true;
      clients.replaceChildren();
      until = 0;
      tick();
      return;
    }
    const c = [...(st.pan.clients || []).map((x) => [x, "network"]), ...(st.spp.clients || []).map((x) => [x, "serial console"])];
    meState.textContent = c.length ? "Connected" : st.ready ? "On" : "Starting";
    ui.tone(meState, c.length ? "ok" : st.ready ? "live" : "idle");
    meLine.textContent = st.ready ? (st.name || "cp0") + " · " + st.address + (st.pan.on ? " · network at " + st.pan.address : "") : "Waiting for the Bluetooth adapter…";
    until = st.discoverable ? Date.now() + st.discoverable * 1000 : 0;
    tick();
    pairBox.hidden = !st.pairing;
    if (st.pairing) {
      codeWho.textContent = (st.pairing.name || st.pairing.mac) + " wants to pair. Code:";
      code.textContent = st.pairing.code.slice(0, 3) + " " + st.pairing.code.slice(3);
    }
    pan.checked = !!st.settings.pan;
    spp.checked = !!st.settings.spp;
    clients.replaceChildren(...(c.length ? c.map(([x, what]) => ui.li({ title: x.name || x.mac || "a device", sub: [x.mac, what].filter(Boolean).join(" · ") }))
      : [h("p", { class: "muted", text: "Nobody right now." })]));
  }
  async function loadMe() {
    const r = await api("/api/bluetooth/state");
    if (!dead) showMe(r.ok ? r.j : null);
  }
  ui.action(disc, async () => { const r = await api("/api/bluetooth/discoverable", {}); if (r.ok) { until = Date.now() + (r.j.left || 120) * 1000; tick(); } return r; },
    { busy: "Starting…", done: "cp0 is discoverable for 2 minutes" });
  const answer = (yes) => async () => { const r = await api("/api/bluetooth/confirm", { accept: yes }); if (r.ok) loadMe(); return r; };
  ui.action(accept, answer(true), { busy: "Pairing…", done: "Paired: it can now use the network and console" });
  ui.action(reject, answer(false), { busy: "…", done: "Pairing rejected" });
  for (const [box, key, what] of [[pan, "pan", "Bluetooth network"], [spp, "spp", "Serial console over Bluetooth"]]) {
    box.addEventListener("change", async () => {
      const want = box.checked;
      const r = await api("/api/bluetooth/settings", { [key]: want });
      if (dead) return;
      if (r.ok) { ui.toast(what + (want ? " on" : " off"), "ok"); showMe(Object.assign({}, st, { settings: r.j.settings || st.settings })); loadMe(); }
      else { box.checked = !want; meErr.textContent = ui.errText(r); meErr.hidden = false; }
    });
  }
  const offBt = jbw.on("bt", (e) => { if (!dead) showMe(JSON.parse(e.data)); });
  const timer = setInterval(() => { if (!dead) tick(); }, 1000);

  // ---- devices ----
  function row(d) {
    const name = d.name || d.mac;
    const act = (label, op, cls, confirm) => {
      const b = ui.btn(label, cls);
      ui.action(b, async () => {
        const r = await api("/api/bluetooth/" + op, { mac: d.mac }, { timeout: 90000 });
        if (r.ok) { load(); out.reload(); setTimeout(() => { if (!dead) out.reload(); }, 4000); }   // PipeWire adds a speaker a moment later
        return r;
      }, { busy: label + "…", done: name + ": " + label.toLowerCase() + " done", confirm, danger: !!confirm, ok: label });
      return b;
    };
    const acts = [!d.paired ? act("Pair", "pair", "primary") : d.connected ? act("Disconnect", "disconnect", "") : act("Connect", "connect", "primary")];
    if (d.paired && !d.trusted) acts.push(act("Trust", "trust", ""));
    if (d.paired && d.serial) {
      const b = ui.btn(d.port ? "Release " + d.port : "Serial port", "");
      ui.action(b, async () => { const r = await api("/api/bluetooth/serial", { mac: d.mac, on: !d.port, name: d.name }, { timeout: 60000 }); if (r.ok) load(); return r; },
        { busy: "…", done: (r) => (d.port ? d.port + " released" : name + " is " + r.j.port + ": open it under Serial") });
      acts.push(b);
    }
    if (d.paired) acts.push(act("Remove", "remove", "quiet", "Remove " + name + "? cp0 forgets the pairing; pair again to use it."));
    const input = /^input-/.test(d.kind);
    const sub = [d.mac, KIND[d.kind] || d.kind, d.rssi != null ? d.rssi + " dBm" : "",
      d.connected ? "connected" : d.paired ? (d.trusted ? "paired, trusted" : "paired") : "not paired",
      d.port ? "serial port " + d.port : "", input ? "works on the Cardputer, can't be passed to your phone" : ""].filter(Boolean).join(" · ");
    return h("div", { class: "li" }, h("div", { class: "grow" }, h("span", { class: "t", text: name }), h("span", { class: "s muted", text: sub })),
      h("div", { class: "btns" }, ...acts));
  }
  function show(r) {
    const isOff = r.status === 409 && r.j.code === "bt_off";
    off.hidden = !isOff;
    scan.hidden = isOff;
    msg.hidden = r.ok || isOff;
    msg.textContent = r.ok || isOff ? "" : ui.errText(r);
    state.textContent = r.ok ? "On" : isOff ? "Off" : "Error";
    ui.tone(state, r.ok ? "ok" : isOff ? "idle" : "bad");
    const ds = r.ok ? r.j.devices || [] : [];
    list.replaceChildren(...(ds.length ? ds.map(row) : r.ok ? [h("p", { class: "muted", text: "No devices yet: put one in pairing mode, then Scan." })] : []));
    return r.ok || isOff ? { ok: true } : r;
  }
  async function load() {
    const r = await api("/api/bluetooth");
    if (!dead) show(r);
  }
  ui.action(scan, async () => { const r = await api("/api/bluetooth/scan", {}, { timeout: 60000 }); return dead ? r : show(r); },
    { busy: "Scanning…", done: "Scan finished" });

  root.append(ui.head({ title: "Bluetooth", sub: "Reach cp0 over Bluetooth; speakers, serial gear and other devices" }), meCard,
    ui.card(h("div", { class: "head" }, h("h2", { text: "Devices" }), state), off, msg,
      h("p", { class: "note", text: "Pairing from here works for devices that need no PIN (speakers, headsets, serial adapters). A device that offers a serial port gets a Serial port button: it then shows under Serial. Every pair, connect and remove is logged." }),
      h("div", { class: "btns" }, scan, h("a", { href: "#ble", class: "btn", text: "BLE explorer" })), list), out);
  load();
  loadMe();
  return () => { dead = true; offBt(); clearInterval(timer); };
});
