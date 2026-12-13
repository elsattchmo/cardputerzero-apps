"use strict";
// CYD screen page: the cydscreen service's controls over its app socket (module cyd). Status and firmware, every screen
// setting from cydscreen's own schema (the screen link's Wi-Fi too), the CYD radio's Wi-Fi scan, a board's Bluetooth scan, Cast (a board's VNC viewer), the listen-only monitor with its captures, and the benchmark. Reads every 2 s while visible.
// Screens: Apps mode on/off, what each screen runs, the keyboard, open and close. With no cydscreen the page says so and shows nothing else.
jbw.page("cyd", (root) => {
  const { h, api, ui } = jbw;
  let dead = false, timer = null, st = null, mon = null, schemaKeys = "";
  const A = (name, body) => api("/api/m/cyd/" + name, body || {});
  const ago = (t) => { const s = Math.max(0, Math.round(Date.now() / 1000 - t)); return s < 60 ? s + " s ago" : Math.round(s / 60) + " min ago"; };
  const bar = (pct, t) => { const i = h("i"); i.style.width = Math.max(0, Math.min(100, pct)) + "%"; return h("span", { class: "hb" + (t ? " " + t : "") }, i); };
  const sig = (rssi) => (rssi == null ? null : h("span", {}, bar((rssi + 100) * 2, rssi < -80 ? "bad" : rssi < -67 ? "warn" : ""), " " + rssi + " dBm"));
  const num = (v, min, max) => { const e = h("input", { type: "number", min: String(min), max: String(max), inputmode: "numeric" }); e.value = String(v); return e; };
  const sel = (opts, v) => { const s = h("select", {}, ...opts.map(([k, t]) => h("option", { value: k, text: t }))); s.value = v; return s; };

  // what the service says each button can do (status.caps); the reason is its own text
  const CAPN = { firmware: "Firmware update", scan: "Scan", monitor: "Monitor", sleep: "Sleep", bench: "Benchmark", video: "Video" };
  const why = (c) => { const x = st && st.caps && st.caps[c]; return x && !x.ok ? x.why || "Not available now" : ""; };
  const gate = (btn, c, note, extra) => { const w = why(c); btn.disabled = !!(w || extra); btn.title = w; note.textContent = w; note.hidden = !w; };

  const head = ui.head({ title: "CYD screen", sub: "The CYD display, its firmware and its Wi-Fi radio" });
  const downP = h("p", { text: "…" });
  const downCard = ui.card("", downP);
  const body = h("div", { class: "sect", hidden: "" });

  // ---- Status ----
  const tLink = ui.tile("Link"), tFw = ui.tile("Firmware"), tFps = ui.tile("Frame rate"), tMode = ui.tile("Mode"),
    tBusy = ui.tile("Busy"), tBat = ui.tile("Battery");
  const fwBtn = ui.btn("Update firmware", "primary");
  const fwWhy = h("p", { class: "note", hidden: "" });
  const fwProg = h("progress", { max: "100", hidden: "" }), fwMsg = h("p", { class: "note", hidden: "" });
  let fw = null;
  ui.action(fwBtn, () => A("firmware-update", { force: false }).then((r) => { tick(); return r; }),
    { confirm: () => "Update the CYD's firmware to " + ((fw && fw.fw_bundled) || "the bundled version") + "? The screen goes dark for about a minute; don't unplug it.",
      ok: "Update", busy: "Starting…", done: "Firmware update started" });
  const lConn = h("p"), lPow = h("p"), lCan = h("p"), lCant = h("p");
  const lines = h("div", {}, lConn, lPow, lCan, lCant);
  const statusCard = ui.card("Status", lines, ui.tiles(tLink, tFw, tFps, tMode, tBusy, tBat), h("div", { class: "btns" }, fwBtn), fwWhy, fwProg, fwMsg);
  async function loadFw() {
    const r = await A("firmware");
    fw = r.ok ? r.j : null;
    fwBtn.disabled = !(fw && fw.can_update) || !!why("firmware");
    fwWhy.textContent = fw ? (fw.can_update ? why("firmware") : fw.why || "Can't update now.") : ui.errText(r);
    fwWhy.hidden = !fwWhy.textContent;
  }
  function renderStatus(s) {
    const asleep = s.state === "asleep";   // the page keeps it awake: it wakes within a few seconds
    const link = asleep ? "Waking…" : { usb: "USB", grove: "Grove", wifi: "Wi-Fi", none: "Not linked" }[s.link] || s.link || "—";
    tLink.set(link, asleep ? "the CYD was asleep" : [s.port, s.board].filter(Boolean).join(" · "), s.link === "none" || asleep ? "warn" : "");
    tFw.set(s.fw || "—", s.fw_bundled ? "bundled " + s.fw_bundled : "", s.fw && s.fw_bundled && s.fw !== s.fw_bundled ? "warn" : "");
    tFps.set(s.fps == null ? "—" : s.fps, s.screen ? s.screen.w + " × " + s.screen.h : "");
    tMode.set(s.mode || "—", s.touch != null ? "touch " + (s.touch ? "on" : "off") : "");
    tBusy.set(s.busy && s.busy !== "none" ? s.busy : "No", "", s.busy && s.busy !== "none" ? "live" : "");
    tBat.set(s.on_battery == null ? "Not known" : s.on_battery ? "On battery" : "Plugged in", "");
    const line = (el, k, v) => el.replaceChildren(h("strong", { text: k + " " }), v);
    line(lConn, "Connected:", s.state === "asleep" ? "asleep" : (s.connected && s.connected.text) || "—");
    line(lPow, "Powered:", (s.powered && s.powered.text) || "—");
    const caps = s.caps || {}, ks = Object.keys(caps);
    line(lCan, "Can:", ks.filter((k) => caps[k].ok).map((k) => (CAPN[k] || k) + (caps[k].note ? " (" + caps[k].note + ")" : "")).join(", ") || "—");
    line(lCant, "Can't:", ks.filter((k) => !caps[k].ok).map((k) => (CAPN[k] || k) + " — " + (caps[k].why || "not now")).join("; ") || "—");
    if (syncSetup) syncSetup(s.setup);
    gate(scanBtn, "scan", scanWhy); gate(bBtn, "bench", benchWhy); gate(vPlay, "video", vWhy, vPlaying);
    const f = s.firmware || {};
    fwProg.hidden = f.state !== "running";
    fwProg.value = f.pct || 0;
    fwMsg.hidden = !(f.state && f.state !== "idle");
    fwMsg.textContent = f.state === "running" ? "Updating: " + (f.pct || 0) + "% " + (f.msg || "")
      : f.state === "done" ? "Firmware updated. " + (f.msg || "") : f.state === "error" ? "Firmware update failed: " + (f.msg || "") : "";
    fwMsg.className = f.state === "error" ? "err" : "note";
  }

  // ---- Screen settings, from cydscreen's schema ----
  const RADIO_KEYS = ["wifi_radio", "bt_radio"];
  const setForm = h("div", { class: "form" });
  const screenCard = ui.card("Settings", setForm);
  async function loadSettings() {
    const r = await A("settings");
    if (!r.ok) { setForm.replaceChildren(h("p", { class: "err", text: ui.errText(r) })); return; }
    const schema = r.j.schema || {}, vals = r.j.values || {};
    // the radio switches only on a board that has them (status.radio)
    const keys = Object.keys(schema).filter((k) => (st && st.radio) || !RADIO_KEYS.includes(k));
    if (keys.join() === schemaKeys) return;   // already drawn: keep what the user is typing
    schemaKeys = keys.join();
    // sections in the order cydscreen lists them (its schema's "group"); one without a group goes under "Other"
    const groups = {};
    for (const k of keys) (groups[schema[k].group || "Other"] = groups[schema[k].group || "Other"] || []).push(k);
    const kids = [];
    if (!keys.length) kids.push(h("p", { class: "muted", text: "CYD Screen has no settings to show." }));
    for (const g of Object.keys(groups)) {
      kids.push(h("h3", { text: g }));
      for (const k of groups[g]) {
        if (k === "setup") kids.push(setupField(schema[k], vals[k]));
        else if (k === "wifi_ssid" || k === "wifi_pass") { wifiBox.append(settingField(k, schema[k] || {}, vals[k])); if (k === "wifi_ssid") kids.push(wifiBox); }
        else kids.push(settingField(k, schema[k] || {}, vals[k]));
      }
    }
    setForm.replaceChildren(...kids);
  }
  // Setup: radio cards with each option's help. A Wi-Fi setup is checked by the service first (up to ~20 s); on a failure the old choice stays.
  let syncSetup = null;
  const wifiSetup = (v) => v === "grove_wifi" || v === "wifi";
  // the network fields always show: set it first, then pick a Wi-Fi setup
  const wifiBox = h("div", { class: "form" }, h("p", { class: "note", text: "The Wi-Fi setups use this network. The CYD gets it over a cable, and it must be a network cp0 is on too." }));
  function setupField(d, v) {
    let cur = String(v), busy = false;
    const msg = h("p", { role: "status", class: "note", hidden: "" });
    const radios = (d.choices || []).map((c, i) => {
      const r = h("input", { type: "radio", name: "cyd-setup", value: String(c) });
      r.checked = String(c) === cur;
      r.addEventListener("change", async () => {
        if (!r.checked) return;
        const wf = wifiSetup(c), check = wf && !wifiSetup(cur);   // the service checks the join only when coming from a cable setup
        busy = true;
        msg.className = "note"; msg.hidden = false;
        msg.textContent = check ? "The picture moves to Wi-Fi; checking the CYD joins first (up to 20 s)…" : "Saving…";
        radios.forEach((x) => { x.disabled = true; });
        const res = await A("set", { key: "setup", value: String(c) });
        radios.forEach((x) => { x.disabled = false; });
        busy = false;
        if (res.ok) { cur = String(c); msg.textContent = ((d.names || [])[i] || c) + " saved."; ui.toast("Setup saved"); tick(); }
        else { radios.forEach((x, j) => { x.checked = String(d.choices[j]) === cur; }); msg.className = "err";
          const e = ui.errText(res);   // a network to fix: the fields below stay open for it, then the setup is picked again
          msg.textContent = e + (wf && /Wi-Fi network first|didn't join/.test(e) ? ". Enter the network below, then pick " + ((d.names || [])[i] || c) + " again." : ""); }
      });
      return r;
    });
    syncSetup = (sv) => { if (busy || sv == null || String(sv) === cur) return; cur = String(sv); radios.forEach((x, j) => { x.checked = String(d.choices[j]) === cur; }); };
    return h("div", { class: "field" }, h("label", { text: d.label || "Setup" }), h("div", { class: "list" },
      ...(d.choices || []).map((c, i) => h("label", { class: "li" }, radios[i], h("span", { class: "grow" }, h("span", { class: "t", text: String((d.names || [])[i] ?? c) }),
        h("span", { class: "s muted", text: (d.help || [])[i] || "" }))))), msg);
  }
  function settingField(k, d, v) {
    const label = d.label || k;
    let el, onOff = false;
    if (d.type === "bool") { el = h("input", { type: "checkbox" }); el.checked = !!v; }
    else if (RADIO_KEYS.includes(k)) { el = h("input", { type: "checkbox", role: "switch" }); el.checked = v === "on"; onOff = true; }   // on/off, shown as a switch
    else if (d.type === "choice") el = sel((d.choices || []).map((c, i) => [String(c), String((d.names || [])[i] ?? c)]), String(v));
    else if (d.type === "int") el = num(v == null ? "" : v, d.min, d.max);
    else {
      el = h("input", { maxlength: "64", autocomplete: "off" });
      el.value = v == null ? "" : String(v);
      // a password comes back "" with set: true (never the value)
      if ("set" in d || /pass|psk|secret/i.test(k)) { el.type = "password"; el.placeholder = d.set ? "set (type to change)" : "not set"; }
    }
    const err = h("p", { class: "err", hidden: "" });
    el.addEventListener("change", async () => {
      if (onOff) {   // a radio switch: off over its own link asks first; busy while saving; a failure goes back
        const on = el.checked;
        el.disabled = true;
        const go = on || k !== "wifi_radio" || !st || st.link !== "wifi" || await ui.confirm(jbw.words.cydWifiOff, { ok: "Turn Wi-Fi off", danger: true });
        const r = go ? await A("set", { key: k, value: on ? "on" : "off" }) : null;
        if (!r || !r.ok) el.checked = !on;
        el.disabled = false;
        err.hidden = !r || r.ok;
        err.textContent = r && !r.ok ? ui.errText(r) : "";
        if (r && r.ok) ui.toast(label + " saved");
        return;
      }
      const value = d.type === "bool" ? el.checked : d.type === "int" ? Number(el.value) : d.type === "choice" && typeof (d.choices || [])[0] === "number" ? Number(el.value) : el.value;
      const r = await A("set", { key: k, value });
      err.hidden = r.ok;
      err.textContent = r.ok ? "" : ui.errText(r);
      if (r.ok) ui.toast(label + " saved");
    });
    const f = ui.field(label, el, d.type === "int" && d.min != null ? d.min + "–" + d.max : null);
    f.append(err);
    return f;
  }

  // ---- Wi-Fi scan (the CYD radio) ----
  const scanBtn = ui.btn("Scan", "primary"), scanWhy = h("p", { class: "note", hidden: "" }), scanAge = h("p", { class: "note", hidden: "" });
  const scanTbl = ui.table(["SSID", "BSSID", "Ch", "Signal", "Security"], []);
  let scanAt = null;
  ui.action(scanBtn, async () => {
    const r = await A("scan");
    if (!r.ok) return r;
    scanAt = r.j.at;
    const n = (r.j.networks || []).slice().sort((a, b) => (b.rssi || -999) - (a.rssi || -999));
    scanTbl.rows(n.map((x) => [x.ssid || "(hidden)", x.bssid, x.channel, sig(x.rssi), x.auth || "open"]));
    showAge();
    return r;
  }, { busy: "Scanning (up to 8 s)…", done: (r) => (r.j.networks || []).length + " networks" });
  const showAge = () => {
    scanAge.hidden = !scanAt; if (scanAt) scanAge.textContent = "Scanned " + ago(scanAt);
    bleAge.hidden = !bleAt; if (bleAt) bleAge.textContent = "Scanned " + ago(bleAt);
  };
  const scanCard = ui.card("Wi-Fi scan (CYD radio)", h("p", { class: "muted", text: "What the CYD's own radio hears. It can't scan while it monitors." }),
    h("div", { class: "btns" }, scanBtn), scanWhy, scanAge, scanTbl);

  // ---- Bluetooth scan (a board with its own Bluetooth: status.ble_scan). Names come from the air: text nodes only. ----
  const bleBtn = ui.btn("Scan", "primary"), bleAge = h("p", { class: "note", hidden: "" });
  const bleTbl = ui.table(["Name", "MAC", "Signal", "Company"], []);
  let bleAt = null;
  const company = (c) => (c == null ? "—" : "0x" + c.toString(16).toUpperCase().padStart(4, "0"));
  ui.action(bleBtn, async () => {
    const r = await A("ble-scan", { seconds: 10 });
    if (!r.ok) return r;
    bleAt = r.j.at;
    bleTbl.rows((r.j.devices || []).map((x) => [x.name || "(no name)", x.mac + (x.addr_type === "random" ? " (random)" : ""), sig(x.rssi), company(x.company)]));
    showAge();
    return r;
  }, { busy: "Scanning (10 s)…", done: (r) => (r.j.devices || []).length + " devices" });
  const bleCard = ui.card("Bluetooth scan", h("p", { class: "muted", text: "Bluetooth LE devices the board's own radio hears in 10 s, strongest first." }),
    h("div", { class: "btns" }, bleBtn), bleAge, bleTbl);
  bleCard.hidden = true;

  // ---- Cast (a board with CAPS vnc: status.vnc): the board shows a PC or phone over Wi-Fi (VNC). Names come from the
  // network: text nodes only. Only the form's Cast sends a password (once, then the field is cleared, success or not); a row's
  // Cast never does: scan rows come from mDNS, and anyone on the board's network can advertise one. Its Use puts it in the form.
  // Accept casts (status.cast.accept not null): the switch, the answer to a cast that is asking, the devices allowed always.
  let castFound = [], castRows = "", allowRows = "", castTried = null;
  const castNet = h("p", { class: "note", hidden: "" }), castLine = h("p", { role: "status" });
  const castTbl = ui.table(["Name", "Address", ""], []);
  const cHost = h("input", { maxlength: "69", autocomplete: "off", placeholder: "my-pc.local or 192.0.2.20:1" });
  const cPass = h("input", { type: "password", autocomplete: "off", maxlength: "8" }), cSave = h("input", { type: "checkbox" });
  const cGo = h("button", { type: "submit", class: "primary", text: "Cast" });
  const cForm = h("form", { class: "form" }, ui.field("Host[:port]", cHost, "After the colon: a display (0–99) or a port"),
    ui.field("Password", cPass, "Up to 8 characters; empty if none or saved on the board"), ui.field("Remember password on the board", cSave), h("div", { class: "btns" }, cGo));
  const castThen = (r) => { tick(); return r; };
  const castTo = (host, port, password, save) => A("cast-start", { host, port, password, save }).then(castThen);
  const netWords = (n) => n.state === "connected" ? "Board on " + ([n.ssid, n.ip].filter(Boolean).join(" · ") || "Wi-Fi")
    : n.state === "connecting" ? "Board joining " + (n.ssid || "its network") + "…"
    : n.radio === false ? "Board Wi-Fi off" : n.ssid ? "Board not on " + n.ssid : "Board has no Wi-Fi network set";
  const cAccept = h("input", { type: "checkbox" }), acceptNote = h("p", { class: "note", hidden: "" });
  const listenNote = h("p", { class: "note", hidden: "", text: "The board isn't listening now: its Wi-Fi isn't joined, it is asleep, or it is short of memory." });
  cAccept.addEventListener("change", async () => {
    const on = cAccept.checked, r = await A("cast-accept", { on });
    acceptNote.hidden = r.ok;
    if (!r.ok) { cAccept.checked = !on; acceptNote.textContent = ui.errText(r); }
    tick();
  });
  const aOnce = ui.btn("Allow this time", "primary"), aAlways = ui.btn("Always allow"), aDeny = ui.btn("Deny", "danger");
  // a cast asking for its VNC password (status.cast.needs_password): the field goes with the answer once, then is cleared;
  // empty: what was typed on the Cardputer. Saved on the board only with Save and Always allow
  const aPass = h("input", { type: "password", autocomplete: "off", maxlength: "8" }), aSave = h("input", { type: "checkbox" });
  const askPw = h("div", { hidden: "" }, ui.field("Its VNC password", aPass, "Up to 8 characters; or type it on the Cardputer"), ui.field("Save it on the board (with Always allow)", aSave));
  for (const [b, answer] of [[aOnce, "once"], [aAlways, "always"], [aDeny, "deny"]])
    ui.action(b, () => {
      const body = { answer };
      if (!askPw.hidden && answer !== "deny") Object.assign(body, { password: aPass.value, save: aSave.checked });
      aPass.value = "";
      return A("cast-approve", body).then(castThen);
    }, { busy: "Answering…", done: answer === "deny" ? "Denied" : "Allowed" });
  const castAsk = h("div", { hidden: "" }, askPw, h("div", { class: "btns" }, aOnce, aAlways, aDeny));
  const allowTbl = ui.table(["Allowed device", "Address", ""], []), allowNone = h("p", { class: "muted", text: "No devices allowed always." });
  const aForgetAll = ui.btn("Forget all", "danger");
  ui.action(aForgetAll, () => A("cast-forget", { all: true }).then(castThen), { confirm: () => "Forget every device allowed always? They will be asked again.", ok: "Forget all", busy: "Forgetting…", done: "Forgotten" });
  const castListen = h("div", { hidden: "" }, ui.field("Accept casts from PCs and phones", cAccept), h("p", { class: "note", text: "The PC or phone connects to the board's port 5500: droidVNC-NG's reverse connection, TightVNC's \"attach listening viewer\", x11vnc -connect. A device not allowed yet is asked on the board (and here)." }),
    acceptNote, listenNote, h("p", { class: "note", text: "Allowed always: these start at once, without asking. A device is known by its address and desktop name: a convenience, not a check of who it is." }),
    allowNone, allowTbl, h("div", { class: "btns" }, aForgetAll));
  ui.action(cGo, () => {   // host, host:N (N < 100: display N, port 5900 + N) or host:port, as on the board
    const password = cPass.value, v = cHost.value.trim(), i = v.indexOf(":"), host = i < 0 ? v : v.slice(0, i), p = i < 0 ? "0" : v.slice(i + 1);
    cPass.value = "";
    if (!/^[0-9]{1,5}$/.test(p) || Number(p) > 65535) return { ok: false, j: { err: "After the colon: a display (0–99) or a port (100–65535)." } };
    const n = Number(p);
    return castTo(host, n < 100 ? 5900 + n : n, password, cSave.checked);
  }, { form: cForm, busy: "Connecting…", done: "Connecting…" });
  const cScan = ui.btn("Scan", "primary"), cResume = ui.btn("Resume last"), cStop = ui.btn("Stop", "danger"), cWifi = ui.btn("Turn Wi-Fi on");
  ui.action(cScan, async () => {
    const r = await A("cast-scan", { seconds: 3 });
    if (!r.ok) return r;
    const n = r.j.network || {};
    castNet.hidden = false;
    castNet.textContent = netWords(n);
    castFound = r.j.sources || [];
    if (st && st.cast) renderCast(st.cast);
    return r;
  }, { busy: "Looking (3 s)…", done: (r) => (r.j.sources || []).length + " found" });
  ui.action(cResume, () => A("cast-resume").then(castThen), { busy: "Connecting…", done: "Connecting…" });
  ui.action(cStop, () => A("cast-stop").then(castThen), { busy: "Stopping…", done: "Cast stopped" });
  ui.action(cWifi, () => A("set", { key: "wifi_radio", value: "on" }).then(castThen), { busy: "Turning on…", done: "Wi-Fi on" });
  const castCard = ui.card("Cast", h("p", { class: "muted", text: "Show a PC or phone on the board over Wi-Fi (VNC). Touch is the mouse." }),
    h("p", { class: "note", text: jbw.words.castMac }), castNet, castLine, castAsk, h("div", { class: "btns" }, cScan, cResume, cStop, cWifi), castTbl, cForm, castListen);
  castCard.hidden = true;
  function renderCast(c) {   // status.cast: state, why, reason, host, port, name, w, h, saved; accept, allowed, incoming
    const at = (c.host || "") + (c.port && c.port !== 5900 ? ":" + c.port : "");
    castLine.textContent = c.state === "asking" && c.needs_password ? (c.host || "A device") + " asks to cast here with its VNC password: type it here or on the Cardputer"
      : c.state === "asking" ? (c.name || "A device") + " (" + (c.host || "—") + ") asks to cast here: answer here or on the board"
      : c.state === "on" ? "Casting " + (c.name ? c.name + " (" + (c.incoming ? "from " : "") + at + ")" : at) + (c.w ? " · " + c.w + " × " + c.h : "")
      : c.state === "connecting" ? (c.incoming ? "Cast coming in from " : "Connecting to ") + at + "…"
      : c.state === "failed" ? "Failed: " + (c.reason || c.why || "no reason given") + (at ? " (" + at + ")" : "")
      : c.why === "denied" ? "Denied a cast from " + (c.name ? c.name + " (" + at + ")" : at) : "Not casting";
    castLine.className = c.state === "failed" ? "err" : "";
    castAsk.hidden = c.state !== "asking";
    if (askPw.hidden !== !(c.state === "asking" && c.needs_password)) { askPw.hidden = !askPw.hidden; aPass.value = ""; aSave.checked = false; }
    // a row's cast (no password sent) that wants one: the form gets its address (its saved password may be under a name)
    if (castTried && c.state === "failed" && c.why === "password" && castTried === c.host + ":" + c.port) {
      cHost.value = castTried; castTried = null; cPass.focus();
    } else if (c.state === "on" || c.state === "failed") castTried = null;
    castListen.hidden = c.accept == null;
    if (c.accept != null && document.activeElement !== cAccept) cAccept.checked = !!c.accept;
    listenNote.hidden = !(c.accept && c.listening === false);
    const al = c.allowed || [], akey = JSON.stringify(al);
    if (akey !== allowRows) {
      allowRows = akey;
      allowNone.hidden = al.length > 0; allowTbl.hidden = !al.length; aForgetAll.hidden = !al.length;
      allowTbl.rows(al.map((d) => {   // forgotten by who it is (address and name), not by its place in this list
        const f = ui.btn("Forget");
        ui.action(f, () => A("cast-forget", { addr: d.addr || "", name: d.name || "" }).then(castThen), { busy: "Forgetting…", done: "Forgotten" });
        return [d.name || "(no desktop name)", d.addr || "—", f];
      }));
    }
    cResume.hidden = !c.host || !!c.incoming;   // resume dials the last source: an incoming cast is none
    cStop.hidden = c.state !== "connecting" && c.state !== "on";
    cWifi.hidden = c.why !== "wifi_off";
    const rows = castFound.map((x) => [x.name || x.host || x.ip || "—", x.ip || "", x.port]).concat((c.saved || []).map((x) => [x.name || x.host || "—", x.host || "", x.port]));
    const key = JSON.stringify(rows);
    if (key === castRows) return;   // the same rows: keep the buttons (one may be busy)
    castRows = key;
    castTbl.rows(rows.map(([name, host, port]) => {
      const b = ui.btn("Cast"), use = ui.btn("Use");   // no password: the board's saved one, or it fails asking for one
      ui.action(b, () => { castTried = host + ":" + port; return castTo(host, port, "", false); }, { busy: "Connecting…", done: "Connecting…" });
      use.addEventListener("click", () => { cHost.value = host + ":" + port; cPass.focus(); });
      return [name, host + ":" + port, h("div", { class: "btns" }, b, use)];
    }));
  }

  // ---- Monitor (listen only) ----
  const mChan = sel([["hop", "Hop channels 1-13"], ...Array.from({ length: 13 }, (_, i) => [String(i + 1), "Channel " + (i + 1)])], "hop");
  const mSecs = num(300, 10, 3600), mFull = sel([["0", "Headers only"], ["1", "Full frames"]], "0");
  const mStart = h("button", { type: "submit", class: "primary", text: "Start" }), mStop = ui.btn("Stop", "danger");
  const mForm = h("form", { class: "form" }, ui.field("Channel", mChan), ui.field("Seconds", mSecs, "10–3600"), ui.field("Capture", mFull), h("div", { class: "btns" }, mStart, mStop));
  ui.action(mStart, () => A("monitor", { hop: mChan.value === "hop", channel: mChan.value === "hop" ? 1 : Number(mChan.value), seconds: Number(mSecs.value), full: mFull.value === "1" })
    .then((r) => { tick(); return r; }), { form: mForm, busy: "Starting…", done: "Monitor started" });
  ui.action(mStop, () => A("monitor-stop").then((r) => { tick(); return r; }), { busy: "Stopping…", done: "Monitor stopped" });
  const mWhy = h("p", { class: "note", hidden: "" });
  const mState = h("p", { role: "status", class: "muted", text: "Not running." });
  const tFrames = ui.tile("Frames"), tAps = ui.tile("Access points"), tCli = ui.tile("Clients"), tAl = ui.tile("Alerts"), tDe = ui.tile("Deauth frames"), tDrop = ui.tile("Dropped");
  const alertsBox = h("div", { class: "alerts", role: "alert", hidden: "" });
  const apTbl = ui.table(["SSID", "BSSID", "Ch", "RSSI", "Clients"], []), cliTbl = ui.table(["MAC", "AP", "Probes"], []);
  const chBars = h("div", { class: "chbars", "aria-label": "Frames per channel" });
  const capList = h("div", { class: "list" });
  const monCard = ui.card("Monitor (listen only)",
    h("p", { class: "muted", text: "Listens to Wi-Fi around the CYD and counts access points, clients and deauth frames. It never transmits. It doesn't start by itself." }),
    mForm, mWhy, mState, alertsBox, ui.tiles(tFrames, tAps, tCli, tAl, tDe, tDrop), h("h3", { text: "Frames per channel" }), chBars,
    h("h3", { text: "Access points" }), apTbl, h("h3", { text: "Clients" }), cliTbl, h("h3", { text: "Captures" }), capList);
  function renderMon(m) {
    mon = m;
    const live = !!(m && m.running && m.at && Date.now() / 1000 - m.at < 10);
    const stored = !!(m && m.state === "stored"), lost = !!(m && m.state === "lost");   // stored: the CYD has it and is off the network
    gate(mStart, "monitor", mWhy, live || stored); mStop.disabled = !live || stored;
    if (stored) mState.textContent = "The CYD is off the network until " + new Date(m.back_at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false }) + ". Stop isn't possible meanwhile.";
    else if (lost) mState.textContent = "The monitor was lost: " + (m.msg || "");
    else if (!m || !m.at) { mState.textContent = "Not running."; }
    else mState.textContent = (live ? "Listening" : "Ended") + " · " + (m.channel ? "channel " + m.channel : "hopping") + (m.full ? " · full frames" : " · headers")
      + (m.seconds ? " · " + m.seconds + " s" : "") + (m.file ? " · " + m.file : "") + " · updated " + ago(m.at);
    const n = (x) => (x == null ? "—" : x);
    tFrames.set(n(m && m.frames)); tAps.set(n(m && m.ap_count)); tCli.set(n(m && m.client_count));
    tAl.set(n(m && m.alert_count), "", m && m.alert_count ? "bad" : ""); tDe.set(n(m && m.deauth_count), "", m && m.deauth_count ? "warn" : ""); tDrop.set(n(m && m.dropped));
    const al = (m && m.alerts) || [];
    alertsBox.hidden = !al.length;
    alertsBox.replaceChildren(h("strong", { text: al.length + (al.length === 1 ? " alert" : " alerts") }), ...al.slice(-10).reverse().map((t) => h("div", { text: t })));
    apTbl.rows(((m && m.aps) || []).slice().sort((a, b) => (b.rssi || -999) - (a.rssi || -999))
      .map((a) => [a.ssid || "(hidden)", a.bssid, a.channel, sig(a.rssi), (a.clients || []).length]));
    cliTbl.rows(((m && m.clients) || []).map((c) => [c.mac, c.bssid || "not joined", (c.probes || []).join(", ") || "—"]));
    const ch = (m && m.channels) || {}, max = Math.max(1, ...Object.values(ch).map(Number));
    chBars.replaceChildren(...Array.from({ length: 13 }, (_, i) => {
      const v = Number(ch[i + 1] || ch[String(i + 1)] || 0), bar_ = h("i");
      bar_.style.height = Math.round((v / max) * 100) + "%";
      return h("div", { title: "Channel " + (i + 1) + ": " + v + " frames" }, bar_, String(i + 1));
    }));
  }
  async function loadCaps() {
    const r = await A("captures");
    if (!r.ok) { capList.replaceChildren(h("p", { class: "err", text: ui.errText(r) })); return; }
    const f = r.j.files || [];
    capList.replaceChildren(...f.map((c) => {
      const del = ui.btn("Delete", "danger");
      ui.action(del, () => A("capture-delete", { name: c.name }).then((x) => { loadCaps(); return x; }),
        { confirm: "Delete " + c.name + "?", ok: "Delete", danger: true, busy: "Deleting…", done: c.name + " deleted" });
      return h("div", { class: "li" }, h("div", { class: "grow" }, h("span", { class: "t", text: c.name }),
        h("span", { class: "s muted", text: Math.round(c.size / 1024) + " KB · " + new Date(c.mtime * 1000).toLocaleString() })),
      h("div", { class: "btns" }, h("a", { class: "btn", href: "/api/m/cyd/capture?name=" + encodeURIComponent(c.name), download: c.name, text: "Download" }), del));
    }));
    if (!f.length) capList.append(h("p", { class: "muted", text: "No captures yet." }));
  }

  // ---- Benchmark ----
  const benchWhy = h("p", { class: "note", hidden: "" });
  const bSecs = num(5, 1, 10), bBtn = h("button", { type: "submit", class: "primary", text: "Run" }), bOut = h("dl", { class: "kv" });
  const bForm = h("form", { class: "form" }, ui.field("Seconds", bSecs, "1–10"), bBtn, benchWhy);
  ui.action(bBtn, async () => {
    const r = await A("bench", { seconds: Number(bSecs.value) });
    if (!r.ok) return r;
    bOut.replaceChildren(...Object.entries(r.j).filter(([k]) => k !== "ok").flatMap(([k, v]) =>
      [h("dt", { text: k.replace(/_/g, " ") }), h("dd", { text: typeof v === "number" ? String(Math.round(v * 100) / 100) : JSON.stringify(v) })]));
    return r;
  }, { form: bForm, busy: "Running…", done: "Benchmark done" });
  const benchCard = ui.card("Benchmark", bForm, bOut);

  // ---- Diagnostics: the CYD's own counters (firmware 0.12.1+), read on Refresh only ----
  const dOut = h("dl", { class: "kv" }), dBtn = ui.btn("Refresh");
  const kb = (b) => Math.round(b / 1024) + " KB";
  ui.action(dBtn, async () => {
    const r = await A("diag");
    if (!r.ok) { dOut.replaceChildren(h("p", { class: "muted", text: ui.errText(r) })); return { ok: true }; }   // old firmware: its words are the card's text
    const d = r.j.diag || {}, up = Math.floor(d.uptime_s || 0), c = d.crash, has = (x) => x != null;
    const paren = (x) => has(x) ? " (" + x + ")" : "";
    const rows = [[has(d.reset) && "Last reset", d.reset + paren(has(d.reset_code) ? "code " + d.reset_code : null)],
      [has(d.boots) && "Boots", String(d.boots)],
      [has(d.uptime_s) && "Uptime", Math.floor(up / 3600) + " h " + Math.floor(up % 3600 / 60) + " m"],
      [has(d.max_loop_ms) && "Longest loop", d.max_loop_ms + " ms" + paren(d.max_loop_tag)],
      [has(d.wifi_drops) && "Wi-Fi drops", d.wifi_drops + paren(d.wifi_reason || null)],
      [has(d.heap_free) && "Heap", kb(d.heap_free) + " free" + (has(d.heap_min) ? " · " + kb(d.heap_min) + " min" : "")],
      [c && (c.unreadable || c.cause) && "Last crash", c && (c.unreadable ? "a crash dump that couldn't be read"
        : c.cause + (c.task ? " in " + c.task : "") + (c.pc ? " at " + c.pc : ""))]].filter(([k]) => k);   // a partial reply: missing rows left out
    dOut.replaceChildren(...rows.flatMap(([k, v]) => [h("dt", { text: k }), h("dd", { text: v })]));
    return r;
  }, { busy: "Reading…" });
  const diagCard = ui.card("Diagnostics", h("div", { class: "btns" }, dBtn), dOut);

  // ---- Video test: plays as the CYD's picture; fps and drops from the service ----
  const vSrc = sel([["pattern", "Test pattern"], ["file", "File in Videos"], ["url", "Link"]], "pattern");
  const vFile = h("input", { maxlength: "80", autocomplete: "off", placeholder: "name.mp4" }), vUrl = h("input", { maxlength: "496", autocomplete: "off", placeholder: "https://…", inputmode: "url" });
  const vSnd = sel([["", "Off"]], "");
  const vPic = sel([["half", "Half resolution (faster)"], ["full", "Full"]], "half"), vQ = sel([["30", "30 (fastest)"], ["40", "40"], ["50", "50"], ["60", "60"], ["70", "70"], ["80", "80"],
    ["90", "90 (full colour detail: bigger, slower)"], ["95", "95 (best, slowest)"]], "50");
  const vPlay = ui.btn("Play", "primary"), vStop = ui.btn("Stop", "danger"), vPause = ui.btn("Pause"), vMute = ui.btn("Mute"),
    vDown = ui.btn("Vol −"), vUp = ui.btn("Vol +"), vLine = h("p", { role: "status", class: "muted", hidden: "" }), vWhy = h("p", { class: "note", hidden: "" });
  const vFileF = ui.field("File name", vFile, "In /home/pi/Videos"), vUrlF = ui.field("Link", vUrl);
  const vList = h("datalist", { id: "cyd-videos" });   // the names in Videos; typing another is still allowed
  vFile.setAttribute("list", "cyd-videos");
  const vInfo = h("p", { role: "status", class: "muted", text: "Not playing." });
  const tVf = ui.tile("Frame rate"), tVd = ui.tile("Dropped"), tVe = ui.tile("Errors"), tVn = ui.tile("Frames"),
    tVb = ui.tile("Per frame"), tVc = ui.tile("CYD decode");
  let vPlaying = false;
  const vShow = () => { vFileF.hidden = vSrc.value !== "file"; vUrlF.hidden = vSrc.value !== "url"; };
  vSrc.addEventListener("change", vShow); vShow();
  ui.action(vPlay, async () => {
    // a link: the first http(s) one in what was pasted (a phone's share can add a title around it)
    const link = (vUrl.value.match(/https?:\/\/\S+/) || [vUrl.value.trim()])[0];
    const source = vSrc.value === "pattern" ? "pattern" : vSrc.value + ":" + (vSrc.value === "file" ? vFile.value.trim() : link);
    const r = await A("video", { source, sink: vSnd.value, seconds: 0, picture: vPic.value, quality: Number(vQ.value) });
    tick();
    return r;
  }, { busy: "Starting…", done: "Video started" });
  const ctl = (cmd, body, busy) => ui.action(cmd === "video-pause" ? vPause : cmd === "video-mute" ? vMute : body.step < 0 ? vDown : vUp,
    () => A(cmd, body).then(async (r) => { await tick(); return r; }), { busy });
  ctl("video-pause", {}, "…"); ctl("video-mute", {}, "…"); ctl("video-volume", { step: -1 }, "…"); ctl("video-volume", { step: 1 }, "…");
  ui.action(vStop, () => A("video-stop").then((r) => { tick(); return r; }), { busy: "Stopping…", done: "Video stopped" });
  const videoCard = ui.card("Video test", h("p", { class: "muted", text: "Plays as the CYD's picture (not on cp0's screen) and shows the frame rate the link reaches." }),
    h("p", { class: "note", text: "YouTube's terms don't allow this kind of playback; links are your call." }),
    h("div", { class: "form" }, ui.field("Source", vSrc), vFileF, vUrlF, ui.field("Sound", vSnd), ui.field("Picture", vPic), ui.field("Quality", vQ, "JPEG quality"),
      h("div", { class: "btns" }, vPlay, vStop, vPause, vMute, vDown, vUp), vList), vWhy, vInfo, vLine, ui.tiles(tVf, tVd, tVe, tVn, tVb, tVc));
  async function loadSinks() {
    const r = await A("sinks");
    const k = r.ok ? r.j.sinks || [] : [], keep = vSnd.value;
    vSnd.replaceChildren(h("option", { value: "", text: "Off" }), ...k.map((n) => h("option", { value: n, text: n + (n === r.j.default ? " (default)" : "") })));
    vSnd.value = k.includes(keep) ? keep : "";
  }
  async function loadVideos() {
    const r = await A("videos");
    vList.replaceChildren(...(r.ok ? r.j.files || [] : []).map((n) => h("option", { value: n })));
  }
  const clock = (s) => { s = Math.floor(s); return s >= 3600 ? Math.floor(s / 3600) + ":" + String(Math.floor(s / 60) % 60).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0") : Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0"); };
  function renderVideo(v) {
    vPlaying = !!(v && v.state === "playing");
    const srcs = (v && v.sources) || {}, opts = Array.from(vSrc.children);
    opts.forEach((o, i) => {
      const key = ["pattern", "file", "url"][i], x = srcs[key], base = ["Test pattern", "File in Videos", "Link"][i];
      o.disabled = !!(x && !x.ok); o.textContent = base + (x && !x.ok ? " (" + (x.why || "not available") + ")" : "");
    });
    if (srcs[vSrc.value] && !srcs[vSrc.value].ok) vSrc.value = "pattern", vShow();
    gate(vPlay, "video", vWhy, vPlaying); vStop.disabled = !vPlaying;
    // the same line as the CYD's bar: "0:42 / 9:56 · vol 60 %", "paused · 0:42", "0:42 · muted", "0:42 · no sound"
    const t = vPlaying ? clock(v.position_s || 0) + (v.length_s ? " / " + clock(v.length_s) : "") : "";
    vLine.hidden = !vPlaying;
    vLine.textContent = !vPlaying ? "" : v.paused ? "paused · " + t : t + " · " + (v.muted ? "muted" : v.sound ? "vol " + v.volume + " %" : "no sound");
    vPause.textContent = vPlaying && v.paused ? "Resume" : "Pause"; vMute.textContent = vPlaying && v.muted ? "Unmute" : "Mute";
    for (const b of [vPause, vMute, vDown, vUp]) b.disabled = !vPlaying;
    vInfo.textContent = !v || v.state === "idle" ? "Not playing." : { playing: "Playing", done: "Finished", error: "Stopped with an error" }[v.state] + " · " + (v.source || "") + (v.msg ? " · " + v.msg : "");
    vInfo.className = v && v.state === "error" ? "err" : "muted";
    const n = (x) => (x == null ? "—" : x);
    // bytes per frame (the link's share) against the CYD's decode and draw time per frame (its share; + core 0 on a cable)
    tVb.set(v && v.frame_bytes != null ? (v.frame_bytes / 1024).toFixed(1) + " KB" : "—", v && v.frame_ms != null ? v.frame_ms + " ms a frame in all" : "");
    tVc.set(v && v.cyd_ms != null ? v.cyd_ms + " ms" : "—", v && v.worker_ms ? "+ " + v.worker_ms + " ms on core 0" : "");
    tVf.set(v && v.fps != null ? Math.round(v.fps * 10) / 10 : "—"); tVd.set(n(v && v.dropped)); tVe.set(n(v && v.errors), "", v && v.errors ? "warn" : ""); tVn.set(n(v && v.frames));
  }

  // ---- Screens (Apps mode): what cp0's screen and the CYD run, the keyboard, open and close ----
  // shortcut: the mode to go back to when Apps mode is turned off is the one before it while this page stays open, else Mirror.
  let prevMode = "", scr = null;
  const sLine = h("p", { role: "status" }), sErr = h("p", { class: "err", hidden: "" });
  const sBtn = (label, run, o) => { const b = ui.btn(label, o && o.cls); ui.action(b, () => run().then((r) => { tick(); return r; }), Object.assign({ busy: "…" }, o)); return b; };
  const sMode = sBtn("Turn Apps mode on", () => {
    if (scr && scr.apps_mode) return A("set", { key: "mode", value: prevMode && prevMode !== "apps" ? prevMode : "mirror" });
    prevMode = (st && st.mode) || prevMode;
    return A("set", { key: "mode", value: "apps" });
  });
  const sKey = sBtn("Keyboard to the CYD", () => A("screens-keyboard", { to: scr && scr.keyboard === "cyd" ? "cp0" : "cyd" }));
  const lost = "It loses what it hadn't saved.";
  const sMove = sBtn("Open cp0 app on the CYD", () => A("screens-move-up"), { confirm: () => "Open " + (scr && scr.cp0.app) + " on the CYD instead? It is closed on cp0 and opens on the CYD. " + lost, ok: "Open on the CYD" });
  const sCloseCp0 = sBtn("Close cp0 app", () => A("screens-close", { which: "cp0" }), { confirm: () => "Close " + (scr && scr.cp0.app) + " on cp0? " + lost, ok: "Close", danger: true });
  const sCloseCyd = sBtn("Close CYD app", () => A("screens-close", { which: "cyd" }), { confirm: () => "Close " + (scr && scr.top.app) + " on the CYD? " + lost, ok: "Close", danger: true });
  const sCloseBoth = sBtn("Close both", () => A("screens-close", { which: "both" }), { confirm: () => "Close the apps on both screens? They lose what they hadn't saved.", ok: "Close both", danger: true });
  const sList = h("div", { class: "btns" });
  const screensCard = ui.card("Screens", h("p", { class: "muted", text: "With Apps mode on, the CYD is a second screen: cp0's launcher stays on cp0 and apps open on either." }),
    sLine, sErr, h("div", { class: "btns" }, sMode, sKey), h("div", { class: "btns" }, sMove, sCloseCp0, sCloseCyd, sCloseBoth),
    h("p", { class: "note", text: "There is no move down: close the app on the CYD, then open it from cp0's launcher." }), h("h3", { text: "Open on the CYD" }), sList);
  function renderScreens(r) {
    scr = r;
    if (!r) { sLine.textContent = "Screens aren't available."; sErr.hidden = true; for (const b of [sMode, sKey, sMove, sCloseCp0, sCloseCyd, sCloseBoth]) b.disabled = true; sList.replaceChildren(); return; }
    const on = r.apps_mode, cp0 = r.cp0 && r.cp0.app, top = r.top || {};
    sLine.replaceChildren(...[["Apps mode", on ? "On" : "Off"], ["cp0", cp0 || "launcher"],
      ["CYD", !on ? "Apps mode is off" : top.frozen ? "frozen (CYD not connected)" : top.app || "list"], ["Keyboard", r.keyboard === "cyd" ? "CYD" : "cp0"]]
      .flatMap(([k, v], i) => [i ? " · " : "", h("strong", { text: k + ": " }), v]));
    sErr.hidden = !r.error; sErr.textContent = r.error || "";
    sMode.textContent = on ? "Turn Apps mode off" : "Turn Apps mode on";
    sKey.textContent = r.keyboard === "cyd" ? "Keyboard to cp0" : "Keyboard to the CYD";
    sKey.disabled = !on && r.keyboard !== "cyd";
    sMove.disabled = !on || !cp0; sCloseCp0.disabled = !cp0; sCloseCyd.disabled = !on || !top.app; sCloseBoth.disabled = !cp0 && !(on && top.app);
    sList.replaceChildren(...(r.apps || []).map((a) => {
      const b = ui.btn(a.name || a.id); b.disabled = !on;
      ui.action(b, () => A("screens-open", { id: a.id }).then((x) => { tick(); return x; }), { busy: "Opening…", done: a.name + " opened on the CYD" });
      return b;
    }));
    if (!(r.apps || []).length) sList.append(h("p", { class: "muted", text: "No apps to open." }));
  }

  body.append(statusCard, screensCard, screenCard, scanCard, bleCard, castCard, monCard, benchCard, diagCard, videoCard);
  root.append(head, downCard, body);

  let wasUp = null, lastFw = null, lastRadio = false;
  async function tick() {
    clearTimeout(timer);
    if (dead) return;
    if (document.visibilityState !== "hidden") {
      const r = await A("state");
      if (dead) return;
      const up = r.ok && r.j.running;
      downCard.hidden = up;
      body.hidden = !up;
      downP.textContent = r.ok ? r.j.msg || "CYD Screen isn't running (or isn't installed)" : ui.errText(r);
      if (up) {
        st = r.j;
        try { renderStatus(st); } catch (e) { console.error(e); }
        head.sub.textContent = "CYD Screen " + (st.version || "") + (st.board ? " · " + st.board : "");
        const fs = (st.firmware || {}).state;
        if (!wasUp) { loadFw(); loadSettings(); loadCaps(); loadSinks(); loadVideos(); }
        else {
          if (fs !== lastFw) loadFw();   // an update just started or ended: the button and versions follow
          if (!!st.radio !== lastRadio) loadSettings();   // a board with radio switches linked or left
        }
        lastFw = fs; lastRadio = !!st.radio;
        bleCard.hidden = !st.ble_scan;
        castCard.hidden = !st.vnc;
        if (!st.vnc) { castFound = []; castNet.hidden = true; }   // another board: its scan is gone
        if (st.vnc && st.cast) try { renderCast(st.cast); } catch (e) { console.error(e); }
        const m = await A("monitor-state");
        const before = mon && mon.running;
        try { renderMon(m.ok ? m.j : null); } catch (e) { console.error(e); }
        if (before && !(mon && mon.running)) loadCaps();   // a run just ended: its capture is in the list now
        showAge();
        const vr = await A("video-state");
        if (!dead) try { renderVideo(vr.ok ? vr.j : null); } catch (e) { console.error(e); }
        const sr = await A("screens");
        if (!dead) try { renderScreens(sr.ok ? sr.j : null); } catch (e) { console.error(e); }
      }
      wasUp = up;
    }
    timer = setTimeout(tick, 2000);
  }
  tick();
  return () => { dead = true; clearTimeout(timer); };
});
