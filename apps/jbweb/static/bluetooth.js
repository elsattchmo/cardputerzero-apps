"use strict";
// Bluetooth (core; the System page's Bluetooth pane, or #bluetooth alone).
// "This cp0": reach cp0 over Bluetooth (jbweb-btd): Make discoverable (120 s), the pairing code to compare and accept,
// the Bluetooth network (PAN, 10.78.0.1) and the serial console switches, who is connected now.
// "Devices": the devices cp0 knows, nearby ones after a scan; pair, connect, disconnect, trust, remove, and a serial
// port for devices that offer one (then it is in Serial). Every call is one of the root helper's fixed verbs
// (jbweb/bluetooth.py). bluetooth.service may be off (cp0-tune switches it off): then it says so and points at Services.
jbw.page("bluetooth", (root) => {
  const { h, api, ui } = jbw;
  let dead = false, st = null, until = 0, rad = null, lastR = null, shownOff = null;   // rad: 1|0 right after our own radio post, until the next state read; shownOff: btOff() when the devices were drawn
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
  // the radio switch (status bt_radio, btd's blocked); off swaps Make discoverable, Scan and Connect for Turn on
  const btOff = () => (rad != null ? !rad : st ? !!st.blocked : jbw.status().bt_radio === 0);
  const rSw = h("input", { type: "checkbox", role: "switch", "aria-label": "Bluetooth" });
  const turnOn = ui.btn("Turn on", "primary");
  const offBox = h("div", { class: "sect", hidden: "" }, h("p", { text: "Bluetooth is off" }), h("div", { class: "btns" }, turnOn));
  const setRadio = async (on) => {
    const r = await api("/api/m/jumpbox/radio", { radio: "bt", on });
    if (r.ok) { rad = on ? 1 : 0; if (r.j.note) ui.toast(r.j.note); drawRadio(); loadMe(); load(); } else ui.toast(ui.errText(r), "bad");
    return r;
  };
  const seenOff = (r) => { if (!r.ok && /^Bluetooth is off/.test(ui.errText(r))) { rad = 0; drawRadio(); } return r; };   // an action found it off
  ui.action(turnOn, () => setRadio(true), { busy: "Turning on…", done: "Bluetooth on" });
  rSw.addEventListener("change", async () => {
    const on = rSw.checked, risk = on ? null : jbw.words.radioRisk("bt", Object.assign({}, jbw.status()));
    rSw.disabled = true;
    const go = !risk || await ui.confirm(risk.text, { ok: "Turn Bluetooth off", danger: true });
    if (!go || !(await setRadio(on)).ok) rSw.checked = !on;
    rSw.disabled = false;
  });
  function drawRadio() {
    const o = btOff();
    rSw.checked = !o; offBox.hidden = !o; disc.hidden = o; discLeft.hidden = o;
    if (lastR && o !== shownOff) show(lastR);   // only on a change: a redraw mid-Pair would detach the row its error lands on
    drawPref();
  }
  const meCard = ui.card(h("div", { class: "head" }, h("h2", { text: "This cp0" }), meState), h("div", { class: "li" }, h("label", { class: "grow" }, rSw, " Bluetooth")), offBox, meLine, meErr,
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
    if (st) rad = null;
    meErr.hidden = true;
    drawRadio();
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
  ui.action(disc, async () => { const r = await api("/api/bluetooth/discoverable", {}); if (r.ok) { until = Date.now() + (r.j.left || 120) * 1000; tick(); } return seenOff(r); },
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

  // ---- preferred phones: cp0 joins the first one in range that offers internet (jumpboxd's bt-pref, autojoin) ----
  let devs = [], pref = [], aj = null, pKey = "";
  const nameOf = (mac) => { const d = devs.find((x) => x.mac === mac); return (d && d.name) || mac; };
  const ajSw = h("input", { type: "checkbox", role: "switch", "aria-label": "Auto-join preferred phones" }), ajLine = h("span", { class: "s muted", role: "status" });
  const ajRow = h("div", { class: "li", hidden: "" }, h("label", { class: "grow" }, ajSw, " Auto-join preferred phones"), ajLine);
  const prefList = h("div", { class: "list" });
  const prefCard = ui.card(h("h2", { text: "Preferred phones" }), h("p", { class: "note", text: "Tried in this order, for internet over Bluetooth. Only paired phones that offer internet sharing are listed." }), ajRow, prefList);
  ajSw.addEventListener("change", async () => {
    ajSw.disabled = true;
    const r = await api("/api/m/jumpbox/autojoin", { bt: ajSw.checked });
    if (r.ok) aj = r.j; else ui.toast(ui.errText(r), "bad");
    ajSw.disabled = false; pKey = ""; drawPref();
  });
  // the saved order, then the paired tether-capable phones not in it (auto off), 8 at most (jumpboxd's bt_pref cap); every change saves this whole list
  const PREF_MAX = 8;
  const prefAll = () => pref.concat(devs.filter((d) => d.paired && d.can_tether && !pref.some((e) => e.mac === d.mac)).map((d) => ({ mac: d.mac, auto: false }))
    .slice(0, Math.max(0, PREF_MAX - pref.length)));
  async function savePref(list) {
    const r = await api("/api/m/jumpbox/bt-pref", { list });
    if (r.ok) { pref = r.j.list; pKey = ""; drawPref(); }
    return r;
  }
  function drawPref() {
    const all = prefAll(), key = JSON.stringify([all, aj, devs.map((d) => [d.mac, d.name, d.paired]), btOff()]);
    if (key === pKey) return;
    pKey = key;
    ajRow.hidden = !aj;
    if (aj) { ajSw.checked = aj.bt.on; ajLine.textContent = jbw.words.ajState(aj.bt.state, nameOf(aj.bt.name), "Bluetooth"); }
    prefList.replaceChildren(...(all.length ? all.map((e, i) => {
      const d = devs.find((x) => x.mac === e.mac), name = nameOf(e.mac), paired = !!(d && d.paired);
      const move = (by) => {
        const b = ui.btn(by < 0 ? "↑" : "↓", "icon"), l = all.slice();
        b.setAttribute("aria-label", "Move " + name + (by < 0 ? " up" : " down"));
        b.disabled = !all[i + by];
        ui.action(b, () => { [l[i], l[i + by]] = [l[i + by], l[i]]; return savePref(l); }, { busy: "Saving…" });
        return b;
      };
      const au = h("input", { type: "checkbox", role: "switch", "aria-label": "Auto-join " + name });
      au.checked = e.auto; au.disabled = !paired;
      au.addEventListener("change", async () => {
        au.disabled = true;
        const r = await savePref(all.map((x, j) => (j === i ? { mac: x.mac, auto: au.checked } : x)));
        if (!r.ok) { ui.toast(ui.errText(r), "bad"); pKey = ""; drawPref(); }
      });
      const rm = ui.btn("Remove", "quiet");
      rm.setAttribute("aria-label", "Remove " + name + " from Preferred phones");
      ui.action(rm, () => savePref(all.filter((x, j) => j !== i)), { busy: "Removing…" });
      return h("div", { class: "li" }, h("div", { class: "grow" }, h("span", { class: "t", text: name }), h("span", { class: "s muted", text: [e.mac !== name ? e.mac : "", paired ? "" : "not paired"].filter(Boolean).join(" · ") })),
        h("div", { class: "btns" }, move(-1), move(1), h("label", {}, au, " Auto-join"), paired ? null : rm));
    }) : [h("p", { class: "muted", text: "No paired phones that offer internet sharing yet." })]));
  }
  async function loadPref() {
    const [p, a] = await Promise.all([api("/api/m/jumpbox/bt-pref", {}), api("/api/m/jumpbox/autojoin", {})]);
    if (dead) return;
    prefCard.hidden = !p.ok;   // an older jumpboxd has no preferred phones
    if (p.ok) pref = p.j.list;
    aj = a.ok ? a.j : null;
    drawPref();
  }

  // ---- devices ----
  function row(d) {
    const name = d.name || d.mac;
    const act = (label, op, cls, confirm) => {
      const b = ui.btn(label, cls);
      ui.action(b, async () => {
        const r = await api("/api/bluetooth/" + op, { mac: d.mac }, { timeout: 90000 });
        seenOff(r);
        if (r.ok) { load(); out.reload(); setTimeout(() => { if (!dead) out.reload(); }, 4000); }   // PipeWire adds a speaker a moment later
        return r;
      }, { busy: label + "…", done: name + ": " + label.toLowerCase() + " done", confirm, danger: !!confirm, ok: label });
      return b;
    };
    const acts = [!d.paired ? act("Pair", "pair", "primary") : d.connected ? act("Disconnect", "disconnect", "") : btOff() ? null : act("Connect", "connect", "primary")].filter(Boolean);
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
    lastR = r, shownOff = btOff();
    const isOff = r.status === 409 && r.j.code === "bt_off";
    off.hidden = !isOff;
    scan.hidden = isOff || btOff();
    devs = r.ok ? r.j.devices || [] : devs;
    msg.hidden = r.ok || isOff;
    msg.textContent = r.ok || isOff ? "" : ui.errText(r);
    state.textContent = r.ok ? "On" : isOff ? "Off" : "Error";
    ui.tone(state, r.ok ? "ok" : isOff ? "idle" : "bad");
    const ds = r.ok ? r.j.devices || [] : [];
    drawPref();
    list.replaceChildren(...(ds.length ? ds.map(row) : r.ok ? [h("p", { class: "muted", text: "No devices yet: put one in pairing mode, then Scan." })] : []));
    return r.ok || isOff ? { ok: true } : r;
  }
  async function load() {
    const r = await api("/api/bluetooth");
    if (!dead) show(r);
  }
  ui.action(scan, async () => { const r = await api("/api/bluetooth/scan", {}, { timeout: 60000 }); return dead ? r : show(seenOff(r)); },
    { busy: "Scanning…", done: "Scan finished" });

  root.append(ui.head({ title: "Bluetooth", sub: "Reach cp0 over Bluetooth; speakers, serial gear and other devices" }), meCard, prefCard,
    ui.card(h("div", { class: "head" }, h("h2", { text: "Devices" }), state), off, msg,
      h("p", { class: "note", text: "Pairing from here works for devices that need no PIN (speakers, headsets, serial adapters). A device that offers a serial port gets a Serial port button: it then shows under Serial. Every pair, connect and remove is logged." }),
      h("div", { class: "btns" }, scan, h("a", { href: "#ble", class: "btn", text: "BLE explorer" })), list), out);
  load();
  loadMe();
  loadPref();
  const pTimer = setInterval(() => { if (!dead && document.visibilityState !== "hidden") loadPref(); }, 5000);
  return () => { dead = true; offBt(); clearInterval(timer); clearInterval(pTimer); };
});
