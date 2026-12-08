"use strict";
// Sub-GHz page: the CC1101 + NFC Cap's tools as tabs (Spectrum, Monitor, Sensors, Range, Transmit, NFC), one running at
// a time. Live data comes over SSE ("subghz", at most 20/s) and is drawn on canvases only while the page is visible.
// Every transmit asks the server what the band table allows (tx_check), then confirms with the user, then starts.
jbw.page("subghz", (root) => {
  const { h, api, ui } = jbw;
  let dead = false, st = {}, d = {}, active = "spectrum", fall = [];
  const TABS = [["spectrum", "Spectrum"], ["monitor", "Monitor"], ["sensors", "Sensors"], ["range", "Range"], ["tx", "Transmit"], ["nfc", "NFC"]];
  const mhz = (x) => Number(x).toFixed(3) + " MHz";
  const when = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  const visible = () => !dead && document.visibilityState !== "hidden";

  // ---- inputs ----
  const num = (value, min, max, step) => {
    const e = h("input", { type: "number", value: String(value), min: String(min), max: String(max), step: String(step || "any"), inputmode: "decimal" });
    e.value = String(value);
    return e;
  };
  const sel = (opts, value) => { const s = h("select", {}, ...opts.map(([v, t]) => h("option", { value: v, text: t }))); s.value = value; return s; };
  const chk = () => h("input", { type: "checkbox" });
  const val = (el) => Number(el.value);

  // ---- canvas charts (colours from the theme's tokens) ----
  const css = (name, dflt) => {
    try { return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || dflt; } catch (e) { return dflt; }
  };
  const canvas = (label, hgt) => h("canvas", { class: "sg-chart", width: "640", height: String(hgt || 180), role: "img", "aria-label": label });
  const LO = -115, HI = -25;
  const y = (c, v) => c.height - ((Math.max(LO, Math.min(HI, v)) - LO) / (HI - LO)) * c.height;
  function lines(c, series, marks) {
    const g = c.getContext("2d");
    g.clearRect(0, 0, c.width, c.height);
    g.strokeStyle = css("--line", "#333");
    g.lineWidth = 1;
    for (let v = -110; v <= -30; v += 20) { g.beginPath(); g.moveTo(0, y(c, v)); g.lineTo(c.width, y(c, v)); g.stroke(); }
    for (const [vals, colour] of series) {
      const n = (vals || []).length;
      if (!n) continue;
      g.strokeStyle = colour;
      g.lineWidth = 1.5;
      g.beginPath();
      vals.forEach((v, i) => { const x = n > 1 ? (i / (n - 1)) * c.width : c.width / 2; if (v == null) return; if (i) g.lineTo(x, y(c, v)); else g.moveTo(x, y(c, v)); });
      g.stroke();
    }
    g.fillStyle = css("--ok", "#6fe3a1");
    const n = (series[0][0] || []).length;
    for (const i of marks || []) g.fillRect(n > 1 ? (i / (n - 1)) * c.width - 2 : 0, c.height - 8, 4, 8);
  }
  const heat = (v) => "hsl(" + Math.round(240 - 240 * Math.max(0, Math.min(1, (v - LO) / (HI - LO)))) + ",85%,50%)";
  function waterfall(c, row) {   // scroll down one row, draw the newest at the top
    const g = c.getContext("2d"), rh = 3;
    g.drawImage(c, 0, 0, c.width, c.height - rh, 0, rh, c.width, c.height - rh);
    const w = c.width / row.length;
    row.forEach((v, i) => { g.fillStyle = heat(v == null ? LO : v); g.fillRect(i * w, 0, Math.ceil(w), rh); });
  }

  // ---- status bar: what runs, Stop, Power off ----
  const stText = h("p", { role: "status", text: "…" });
  const stopBtn = ui.btn("Stop", "danger"), offBtn = ui.btn("Power off the Cap", "quiet");
  ui.action(stopBtn, async () => { const r = await api("/api/m/subghz/stop", {}); refresh(); return r; }, { busy: "Stopping…", done: "Stopped" });
  ui.action(offBtn, async () => { const r = await api("/api/m/subghz/power_off", {}); refresh(); return r; }, { busy: "Powering off…", done: "Cap powered off" });
  const bar = ui.bar(stText, stopBtn, offBtn);
  function renderStatus() {
    const run = st.tool;
    stText.textContent = (run ? "Running: " + run : "Idle") + " · Cap " + (st.powered ? "powered" + (st.chip ? " (" + st.chip + ")" : "") : "off")
      + (st.err ? " · last error: " + st.err : "") + " · region " + (st.region || "AE");
    bar.tone(st.err ? "bad" : run ? "live" : st.powered ? "warn" : "idle");
    stopBtn.hidden = !run;
    offBtn.hidden = !st.powered || !!run;
  }
  // start a tool; o.confirm: fn -> question (transmits)
  function starter(label, busy, body, o = {}) {
    const b = ui.btn(label, "primary");
    ui.action(b, async () => {
      const req = body();
      const t = o.tx && o.tx(req);
      if (t) {
        const c = await api("/api/m/subghz/tx_check", t);
        if (!c.ok) return c;
        if (!(await ui.confirm(o.ask(req, c.j), { ok: "Transmit", danger: true }))) return null;
        req.confirm = true;
      }
      const r = await api("/api/m/subghz/start", req);
      if (r.ok) { d = { tool: req.tool }; fall = []; refresh(); }
      return r;
    }, { busy, done: o.done || (label + ": started") });
    return b;
  }

  // ---- Spectrum ----
  const spPreset = sel([["433", "433.05-434.79 MHz"], ["868", "868-870 MHz"], ["915", "902-928 MHz"], ["custom", "Custom"]], "433");
  const spStart = num(433.05, 300, 928, 0.001), spStop = num(434.79, 300, 928, 0.001), spStep = num(100, 5, 5000), spDwell = num(3, 1, 50);
  const spCustom = h("div", { class: "cols" }, ui.field("Start (MHz)", spStart), ui.field("Stop (MHz)", spStop));
  spCustom.hidden = true;
  spPreset.addEventListener("change", () => { spCustom.hidden = spPreset.value !== "custom"; });
  const spChart = canvas("spectrum: current, peak hold and average per channel"), spFall = canvas("waterfall, newest at the top", 150);
  const spQuiet = h("p", { class: "note" });
  const spLegend = h("p", { class: "note", text: "Lines: current (accent), peak hold (amber), average (grey). Green ticks: the quietest channels." });
  const spPane = h("div", {}, ui.card("Sweep", ui.field("Band", spPreset), spCustom,
    h("div", { class: "cols" }, ui.field("Step (kHz)", spStep), ui.field("Dwell per step (ms)", spDwell)),
    h("p", { class: "note", text: "CC1101 ranges: 300-348, 387-464 and 779-928 MHz. A sweep stays inside one. Receive only." }),
    h("div", { class: "btns" }, starter("Start sweep", "Starting…", () => Object.assign({ tool: "sweep", step_khz: val(spStep), dwell_ms: val(spDwell) },
      spPreset.value === "custom" ? { start_mhz: val(spStart), stop_mhz: val(spStop) } : { preset: spPreset.value })))),
  ui.card("Spectrum", spChart, spLegend, spQuiet), ui.card("Waterfall", spFall));
  function drawSweep(f) {
    if (f.cur) d.cur = f.cur;
    for (const k of ["peak", "avg", "quiet", "freqs"]) if (f[k]) d[k] = f[k];
    if (!visible() || active !== "spectrum") return;
    lines(spChart, [[d.cur, css("--accent", "#2f7dd1")], [d.peak, css("--warn", "#f0b44c")], [d.avg, css("--text3", "#8b95a3")]], d.quiet);
    if (f.cur) waterfall(spFall, f.cur);
    if (d.quiet && d.freqs) spQuiet.textContent = "Quietest: " + d.quiet.map((i) => mhz(d.freqs[i]) + " (" + (d.avg || [])[i] + " dBm avg)").join(", ");
  }

  // ---- Monitor ----
  const moFreq = num(433.92, 300, 928, 0.001), moThr = num(-75, -110, -20, 1), moRec = chk(), moAlert = chk();
  const moMode = sel([["raw", "Raw OOK (bursts, recordings)"], ["packet", "Packets (LQI, range-test format)"]], "raw");
  const linkSel = () => sel([["4.8k-2fsk", "4.8 kbaud 2-FSK"], ["1.2k-2fsk", "1.2 kbaud 2-FSK"], ["38.4k-gfsk", "38.4 kbaud GFSK"], ["4.8k-ook", "4.8 kbaud OOK"]], "4.8k-2fsk");
  const moLink = linkSel();
  const moChart = canvas("live RSSI at the monitored frequency", 140);
  const moBursts = ui.table(["Start", "Length", "Peak", "LQI", "Rec"], []);
  const recList = ui.list();
  const csv = h("a", { class: "btn quiet", href: "/api/m/subghz/bursts.csv", download: "subghz-bursts.csv", text: "Export CSV" });
  const moPane = h("div", {}, ui.card("Activity monitor", h("div", { class: "cols" }, ui.field("Frequency (MHz)", moFreq), ui.field("Threshold (dBm)", moThr)),
    ui.field("Mode", moMode), ui.field("Link (packet mode)", moLink), ui.field("Record bursts (for replay)", moRec), ui.field("ntfy alert on activity", moAlert),
    h("div", { class: "btns" }, starter("Start monitor", "Starting…", () => ({ tool: "monitor", freq_mhz: val(moFreq), threshold_dbm: val(moThr),
      mode: moMode.value, link: moLink.value, record: moRec.checked, alert: moAlert.checked })))),
  ui.card("RSSI", moChart), ui.card("Bursts", moBursts, h("div", { class: "btns" }, csv)),
  ui.card("Your recordings", h("p", { class: "note", text: "Raw OOK bursts this cp0 recorded. Replay only what is yours, under the same band, power and duration limits (Transmit tab)." }), recList));
  function drawRssi(c, ring) { if (visible()) lines(c, [[ring, css("--accent", "#2f7dd1")]]); }
  function renderBursts() {
    moBursts.rows((d.bursts || []).slice(-50).reverse().map((b) => [when(b.start), Math.round(b.duration * 1000) + " ms", b.peak + " dBm", b.lqi == null ? "—" : String(b.lqi), b.rec ? "yes" : ""]));
  }
  function renderRecs() {
    recList.replaceChildren(...((d.recordings || []).length ? d.recordings.slice().reverse().map((r) => {
      const play = ui.btn("Replay…", "", () => { pickTab("tx"); txKind.value = "replay"; txRec.value = r.id; txShow(); });
      const del = ui.btn("Delete", "quiet");
      ui.action(del, async () => { const x = await api("/api/m/subghz/rec_delete", { id: r.id }); refresh(); return x; }, { confirm: "Delete this recording?", ok: "Delete", danger: true, busy: "Deleting…", done: "Deleted" });
      return h("div", { class: "li" }, h("span", { class: "grow" }, h("span", { class: "t", text: mhz(r.freq_hz / 1e6) + " · " + r.seconds + " s" }),
        h("span", { class: "s muted", text: when(r.ts) + " · peak " + r.peak + " dBm" })), h("div", { class: "btns" }, play, del));
    }) : [ui.li({ title: "No recordings", sub: "Turn on Record bursts in the monitor (raw mode)." })]));
    txRec.replaceChildren(...(d.recordings || []).map((r) => h("option", { value: r.id, text: mhz(r.freq_hz / 1e6) + " · " + r.seconds + " s · " + when(r.ts) })));
  }

  // ---- Sensors ----
  const seProf = sel([["ook433", "433 MHz OOK (raw)"], ["fsk868", "868.3 MHz FSK (Fine Offset)"], ["fsk915", "915 MHz FSK (Fine Offset)"]], "ook433");
  const seThr = num(-80, -110, -20, 1);
  const seList = h("ul", { class: "note" }), seTable = ui.table(["Device", "ID", "Values", "RSSI", "Last seen"], []);
  const sePane = h("div", {}, ui.card("Sensor decoder (receive only)", ui.field("Profile", seProf), ui.field("Burst threshold (dBm, OOK)", seThr),
    h("div", { class: "btns" }, starter("Start decoder", "Starting…", () => ({ tool: "sensors", profile: seProf.value, threshold_dbm: val(seThr) })))),
  ui.card("Supported", h("p", { class: "note", text: "Only these. Anything else shows up in the Monitor as bursts, not as a device." }), seList),
  ui.card("Heard", seTable));
  const SUPPORTED = [["433 MHz OOK (raw)", "Fixed-code remotes and door/window contacts (EV1527/PT2262, 24-bit)"],
    ["433 MHz OOK (raw)", "Nexus-compatible temperature/humidity"], ["433 MHz OOK (raw)", "Acurite 592TXR tower temperature/humidity"],
    ["868/915 MHz FSK (packet)", "Fine Offset WH24/WH65B weather stations"]];
  function renderSensors() {
    seList.replaceChildren(...(d.supported || SUPPORTED).map(([p, w]) => h("li", { text: w + " · " + p })));
    const devs = Object.values(d.devices || {}).sort((a, b) => b.last - a.last);
    seTable.rows(devs.map((x) => [x.proto === "ev1527" ? "fixed-code remote: id " + x.id : x.model, x.id,
      Object.entries(x.values).map(([k, v]) => k + " " + v).join(", "), x.rssi + " dBm", when(x.last) + " (" + x.count + "x)"]));
  }

  // ---- Range ----
  const raMode = sel([["listen", "Listen (report what arrives)"], ["beacon", "Beacon (send numbered packets)"]], "listen");
  const raFreq = num(433.92, 300, 928, 0.001), raLink = linkSel(), raDbm = num(0, -30, 10, 1), raCount = num(50, 1, 1000, 1), raGap = num(1000, 100, 10000, 100);
  const raBeacon = h("div", { class: "cols" }, ui.field("Power (dBm)", raDbm), ui.field("Packets", raCount), ui.field("Interval (ms)", raGap));
  raBeacon.hidden = true;
  raMode.addEventListener("change", () => { raBeacon.hidden = raMode.value !== "beacon"; });
  const tRx = ui.tile("Received"), tLost = ui.tile("Lost"), tLast = ui.tile("Last packet");
  const raChart = canvas("RSSI per received packet", 140), raTable = ui.table(["Time", "Seq", "RSSI", "LQI"], []);
  const raPane = h("div", {}, ui.card("Range test", ui.field("Mode", raMode), h("div", { class: "cols" }, ui.field("Frequency (MHz)", raFreq), ui.field("Link", raLink)), raBeacon,
    h("p", { class: "note", text: "Packet: preamble 4 bytes, sync D391, length 12, 'RT', version 1, flags, session (2 bytes), sequence (4 bytes), dBm, 0, CRC-16. Both ends use the same link profile; a second Cardputer or an M5 device with this Cap can be the partner." }),
    h("div", { class: "btns" }, starter("Start", "Starting…", () => ({ tool: "range", mode: raMode.value, freq_mhz: val(raFreq), link: raLink.value,
      dbm: val(raDbm), count: val(raCount), interval_ms: val(raGap) }), {
      tx: (r) => (r.mode === "beacon" ? { kind: "packet", freq_mhz: r.freq_mhz, dbm: r.dbm, seconds: 0.1 } : null),
      ask: (r, c) => "Send " + r.count + " packets on " + mhz(r.freq_mhz) + " at " + r.dbm + " dBm? Band: " + c.band + " (" + c.duty_left_s + " s left this hour). It is logged with your address." }))),
  ui.tiles(tRx, tLost, tLast), ui.card("RSSI per packet", raChart), ui.card("Packets", raTable));
  function renderRange() {
    const s = d.stats || {};
    if (s.sent != null) { tRx.set(s.sent + " / " + s.of, "sent"); tLost.set("—"); }
    else { tRx.set(s.received ?? 0); tLost.set(s.lost ?? 0, s.loss_pct != null ? s.loss_pct + "%" : ""); }
    const p = (d.packets || []).slice(-1)[0];
    tLast.set(p ? p.rssi + " dBm" : "—", p ? "LQI " + p.lqi + " · seq " + p.seq : "");
    raTable.rows((d.packets || []).slice(-30).reverse().map((x) => [when(x.t), String(x.seq), x.rssi + " dBm", String(x.lqi)]));
    if (visible() && active === "range") lines(raChart, [[(d.packets || []).map((x) => x.rssi), css("--accent", "#2f7dd1")]]);
  }

  // ---- Transmit ----
  const txKind = sel([["carrier", "Carrier (steady tone)"], ["packet", "Test packets"], ["replay", "Replay your recording (raw OOK)"]], "carrier");
  const txFreq = num(433.92, 300, 928, 0.001), txDbm = num(0, -30, 10, 1), txSecs = num(2, 0.1, 10, 0.1), txRec = h("select", {});
  const txFreqF = ui.field("Frequency (MHz)", txFreq), txSecsF = ui.field("Seconds (at most 10)", txSecs), txRecF = ui.field("Your recording", txRec);
  const bands = h("ul", { class: "note" }), txLog = ui.table(["When", "Who", "Frequency", "Power", "Seconds", "What"], []);
  function txShow() { const rp = txKind.value === "replay"; txFreqF.hidden = txSecsF.hidden = rp; txRecF.hidden = !rp; }
  txKind.addEventListener("change", txShow);
  const txBody = () => (txKind.value === "replay" ? { tool: "tx", kind: "replay", rec: txRec.value, dbm: val(txDbm) }
    : { tool: "tx", kind: txKind.value, freq_mhz: val(txFreq), dbm: val(txDbm), seconds: val(txSecs) });
  const txPane = h("div", {}, ui.card("Test transmit", ui.field("What", txKind), txFreqF, txRecF, h("div", { class: "cols" }, ui.field("Power (dBm)", txDbm), txSecsF),
    h("p", { class: "note", text: "Only inside the region's band table, at or below its power, for at most 10 s, within its duty cycle, after you confirm. No continuous transmit, no jamming, no code sweeps or rolling-code tools." }),
    h("div", { class: "btns" }, starter("Transmit…", "Transmitting…", txBody, {
      tx: (r) => Object.assign({}, r, { tool: undefined }),
      ask: (r, c) => (r.kind === "replay" ? "Replay your recording" : r.kind === "carrier" ? "Transmit a carrier on " + mhz(r.freq_mhz) : "Send test packets on " + mhz(r.freq_mhz))
        + " at " + r.dbm + " dBm for " + c.seconds + " s? Band: " + c.band + " (" + c.duty_left_s + " s left this hour). It is logged with your address.",
      done: "Transmit started" }))),
  ui.card("Region band table", bands, h("p", { class: "note", text: "Change the region in Sub-GHz settings (the sliders above)." })), ui.card("Transmit log", txLog));
  function renderTx() {
    bands.replaceChildren(...((d.regions || {})[d.region || st.region] || []).map((b) => h("li", { text: b })));
    txLog.rows((d.txlog || []).slice().reverse().map((e) => [when(e.ts), e.who, mhz(e.freq_hz / 1e6), e.dbm + " dBm", String(e.seconds), e.kind]));
  }

  // ---- NFC ----
  const nfOut = h("div", {}), nfNote = h("p", { class: "note" });
  const nfKind = sel([["text", "Text"], ["uri", "URL"], ["asset", "Asset tag (URL to this cp0's jbweb)"]], "text");
  const nfText = h("input", { type: "text", maxlength: "200", autocomplete: "off" });
  const readBtn = ui.btn("Read tag", "primary"), writeBtn = ui.btn("Write tag…", "");
  ui.action(readBtn, async () => {
    const r = await api("/api/m/subghz/nfc_read", {}, { timeout: 20000 });
    if (r.ok) nfOut.replaceChildren(h("dl", { class: "kv" }, h("dt", { text: "UID" }), h("dd", { class: "mono", text: r.j.uid }),
      h("dt", { text: "Type" }), h("dd", { text: r.j.type }), ...(r.j.records || []).flatMap((x) => [h("dt", { text: x.kind === "uri" ? "URL" : x.kind === "text" ? "Text" : x.type }),
        h("dd", { class: "mono", text: x.uri || x.text || x.hex || "" })]), r.j.note ? h("dd", { class: "full", text: r.j.note }) : null));
    return r;
  }, { busy: "Reading…", done: "Tag read" });
  const nfBody = () => (nfKind.value === "text" ? { kind: "text", text: nfText.value } : nfKind.value === "uri" ? { kind: "uri", uri: nfText.value }
    : { kind: "asset", name: nfText.value, base: location.protocol + "//" + location.host });
  ui.action(writeBtn, async () => {
    const b = nfBody();
    if (!(await ui.confirm("Write " + (b.kind === "asset" ? "an asset tag for " + b.name : "this " + b.kind) + " to the tag on the Cap? It replaces what is on the tag.", { ok: "Write", danger: true }))) return null;
    return api("/api/m/subghz/nfc_write", Object.assign(b, { confirm: true }), { timeout: 20000 });
  }, { busy: "Writing…", done: "Tag written" });
  const nfPane = h("div", {}, ui.card("NFC (ST25R3916)", nfNote, h("div", { class: "btns" }, readBtn), nfOut),
    ui.card("Write", ui.field("Record", nfKind), ui.field("Text, URL or device name", nfText),
      h("p", { class: "note", text: "NFC Forum Type 2 tags (NTAG, Ultralight) only. The asset tag holds a link to this cp0's jbweb and the device name." }),
      h("div", { class: "btns" }, writeBtn)));
  function renderNfc() {
    nfNote.textContent = d.nfc_dev === false ? "NFC needs /dev/spidev0.2: add dtoverlay=spi0-spidev2-gpio22-overlay to /boot/firmware/config.txt and reboot." : "Hold a tag flat on the Cap, then Read.";
    readBtn.disabled = writeBtn.disabled = d.nfc_dev === false;
  }

  // ---- tabs ----
  const panes = { spectrum: spPane, monitor: moPane, sensors: sePane, range: raPane, tx: txPane, nfc: nfPane };
  const tabBtns = {};
  const tabBar = h("div", { class: "sg-tabs", role: "tablist" }, ...TABS.map(([id, lbl]) => (tabBtns[id] = h("button", { type: "button", role: "tab", text: lbl, onclick: () => pickTab(id) }))));
  function pickTab(id) {
    active = id;
    for (const [k, b] of Object.entries(tabBtns)) b.setAttribute("aria-selected", String(k === id));
    for (const [k, p] of Object.entries(panes)) p.hidden = k !== id;
    renderAll();
  }
  function renderAll() {
    renderStatus();
    renderRecs();
    renderTx();
    renderNfc();
    renderSensors();
    if (d.tool === "sweep") drawSweep({});
    if (d.tool === "monitor") { renderBursts(); if (active === "monitor") drawRssi(moChart, d.rssi || []); }
    if (d.tool === "range") renderRange();
  }

  async function refresh() {
    const [s, x] = await Promise.all([api("/api/m/subghz/status"), api("/api/m/subghz/data")]);
    if (dead) return;
    if (s.ok) st = s.j;
    if (x.ok) d = x.j;
    if (Array.isArray(d.devices)) d.devices = Object.fromEntries(d.devices.map((v) => [v.proto + ":" + v.id, v]));
    renderAll();
  }
  const off = jbw.on("subghz", (e) => {
    const f = JSON.parse(e.data);
    if (f.t === "state") { st.tool = f.tool; if ("powered" in f) st.powered = f.powered; if (f.err !== undefined) st.err = f.err; refresh(); return; }
    if (f.t === "sweep") { d.tool = "sweep"; drawSweep(f); return; }
    if (f.t === "rssi") {
      d.rssi = (d.rssi || []).concat(f.v).slice(-300);
      if (active === "monitor") drawRssi(moChart, d.rssi);
      return;
    }
    if (f.t === "burst") { d.bursts = (d.bursts || []).concat([f.b]).slice(-200); renderBursts(); if (f.b.rec) refresh(); return; }
    if (f.t === "sensor") { d.devices = d.devices || {}; d.devices[f.d.proto + ":" + f.d.id] = f.d; renderSensors(); return; }
    if (f.t === "pkt") { d.packets = (d.packets || []).concat([f.p]).slice(-300); d.stats = f.stats; renderRange(); return; }
    if (f.t === "beacon") { d.stats = f.stats; renderRange(); }
  });
  const onVis = () => { if (visible()) refresh(); };
  document.addEventListener("visibilitychange", onVis);

  root.append(ui.head({ title: "Sub-GHz", sub: "CC1101 + NFC Cap: spectrum, monitor, sensors, range, test transmit",
    acts: [ui.iconBtn("sliders", "Sub-GHz settings", () => ui.settingsSheet("subghz", "Sub-GHz", { onSaved: refresh }))] }),
  bar, tabBar, ...Object.values(panes));
  txShow();
  pickTab("spectrum");
  refresh();
  return () => { dead = true; off(); document.removeEventListener("visibilitychange", onVis); };
});
