"use strict";
// Links (Cambium): the PMP 450 on cp0's Ethernet, the alignment tool and the color code (the one
// change, with a preview, a backup first, an explicit confirm and a read back). Secrets go to the server only: the page
// sees "set" and when they were last used.
jbw.page("links", (root) => {
  const { h, ui, api } = jbw;
  const call = (n, b) => api("/api/m/links/" + n, b || {});
  let dead = false, creds = { radios: [] }, radio = null, alTimer = null, tone = null, cn = null;   // cn: the add-on's half, when installed
  const ago = (s) => (s == null ? "never" : s < 90 ? Math.round(s) + " s ago" : s < 5400 ? Math.round(s / 60) + " min ago" : Math.round(s / 3600) + " h ago");
  const used = (c) => (c.last_used ? "last used " + ago(Date.now() / 1000 - c.last_used) + (c.last_ok === false ? " (failed)" : "") : "not used yet");
  const dbm = (v) => (v == null ? "—" : (Math.round(v * 10) / 10).toFixed(1));
  const num = (v, u) => (v == null ? "—" : String(Math.round(v * 10) / 10) + (u || ""));
  const pair = (a, b) => (a == null && b == null ? "—" : num(a) + " / " + num(b));

  const head = ui.head({ title: "Links", sub: "Cambium · PMP 450", acts: [ui.iconBtn("gear", "Saved credentials", () => credSheet())] });
  const offCard = ui.card("", h("p", { text: "The Links module is off. Turn it on under Power." }));
  offCard.hidden = true;

  // ---- the firewall (jumpbox >= 0.3.10): Cambium traffic is always allowed unless someone switched it off ----
  const fwBtn = ui.btn("Allow all", "primary");
  const fwWarn = h("div", { class: "li warn", role: "alert", hidden: "" },
    h("span", { class: "grow", text: "Firewall is limiting Cambium traffic: radio traps and discovery replies may be blocked" }), fwBtn);
  ui.action(fwBtn, async () => { const r = await api("/api/firewall/switch/cambium", { on: true }); if (r.ok) fwWarn.hidden = true; return r; },
    { busy: "Allowing…", done: "Cambium traffic always allowed" });

  // ---- the credential set every radio call uses ----
  const credSel = h("select", { "aria-label": "Radio credentials" });
  const cred = () => credSel.value;
  function drawCreds() {
    const was = credSel.value;
    credSel.replaceChildren(...(creds.radios.length ? creds.radios.map((r) => h("option", { value: r.name, text: r.name }))
      : [h("option", { value: "", text: "No radio credentials saved" })]));
    credSel.value = creds.radios.some((r) => r.name === was) ? was : creds.radios.length ? creds.radios[0].name : "";
    credList.replaceChildren(
      ...(cn ? [cn.credRow()] : []),
      ...creds.radios.map((r) => ui.li({ title: r.name, sub: [r.username ? "user " + r.username : null, r.password_set ? "password set ✓" : null,
        r.community_set ? "SNMP " + r.snmp + " read ✓" : "no read community", r.write_set ? "write ✓" : null, used(r)].filter(Boolean).join(" · ") })));
  }
  async function loadCreds() {
    const r = await call("creds_get");
    if (dead) return false;
    if (r.status === 404) { offCard.hidden = false; for (const c of cards) c.hidden = true; return false; }
    if (r.ok) { creds = r.j; drawCreds(); }
    return r.ok;
  }

  // ---- the jbweb-private add-on's half (static/private/links-cn.js), loaded only when the module's status names its page ----
  const cnSlot = h("div", {});
  async function addCn() {
    const st = await api("/api/m/links/status");
    if (dead || !st.ok || typeof st.j.page !== "string" || !/^private\/[\w-]+\.js$/.test(st.j.page)) return;
    if (!(jbw.links && jbw.links.cn)) {
      await new Promise((done) => {
        const sc = document.createElement("script");
        sc.src = "/static/" + st.j.page;
        sc.onload = sc.onerror = () => done();
        document.head.append(sc);
      });
    }
    if (dead || !(jbw.links && jbw.links.cn)) return;
    cn = jbw.links.cn;
    cn.init({ call, ago, used, pair, creds: () => creds, loadCreds });
    head.sub.textContent = cn.sub;
    cnSlot.append(cn.card());
    drawCreds();
    cn.start();
  }

  // ---- the radio on cp0's Ethernet ----
  const ipIn = h("input", { type: "text", inputmode: "decimal", placeholder: "169.254.1.1", "aria-label": "Radio IP address" });
  const found = ui.list(), info = h("div", {}), radioLine = h("p", { class: "muted", role: "status" });
  const findBtn = ui.btn("Find radio", "primary"), readBtn = ui.btn("Read");
  ui.action(findBtn, async () => {
    const r = await call("detect", { cred: cred() });
    llTicks = 0;   // detect turned the address on: ask again at the next tick
    if (!r.ok) return r;
    const j = r.j;
    radioLine.textContent = (j.link ? "Ethernet link up" : "No Ethernet link: plug cp0 into the radio's LAN (PoE injector's LAN port)")
      + " · tried " + j.tried.join(", ") + (j.note ? " · " + j.note : "");
    found.replaceChildren(...(j.radios.length ? j.radios.map((x) => ui.li({ title: (x.name || x.ip) + " · " + (x.model || "Cambium radio"),
      sub: x.ip + (x.mac ? " · " + x.mac : "") + (x.firmware ? " · " + x.firmware : ""), onclick: () => { ipIn.value = x.ip; readBtn.click(); } }))
      : [h("p", { class: "muted", text: "No PMP 450 answered SNMP with this credential set." })]));
    if (j.radios.length) { ipIn.value = j.radios[0].ip; await read(); }
    return r;
  }, { busy: "Looking…", done: (r) => (r.j.radios.length ? "Found " + r.j.radios.length + " radio" + (r.j.radios.length > 1 ? "s" : "") : null) });
  async function read() {
    const r = await call("radio_info", { ip: ipIn.value.trim(), cred: cred() });
    if (r.ok) drawRadio(r.j);
    return r;
  }
  ui.action(readBtn, read, { busy: "Reading…" });
  function drawRadio(x) {
    radio = x;
    const row = (k, v) => ui.li({ title: k, end: v == null || v === "" ? "—" : String(v) });
    const ccs = x.color_code == null ? null : String(x.color_code) + (x.color_codes_extra.length ? " (also " + x.color_codes_extra.join(", ") + ")" : "")
      + (x.ap_color_code != null ? " · AP uses " + x.ap_color_code : "");
    info.replaceChildren(ui.list(row("Name", x.name), row("Model", x.model), row("Role", x.role), row("Firmware", x.firmware), row("MAC", x.mac),
      row("Link", (x.session || "—") + (x.registered_to ? " to AP " + x.registered_to : "")), row("Color code", ccs),
      row("Frequency", x.freq_mhz == null ? null : x.freq_mhz + " MHz"), row("Tx power", num(x.tx_power_dbm, " dBm")),
      row("Receive power", num(x.rx_dbm, " dBm")), row("SNR V / H", pair(x.snr_v, x.snr_h)),
      ...x.addresses.map((a) => row("IP " + a.ip, "mask " + a.mask)), row("Gateway", x.gateway)));
    ccCur.textContent = x.color_code == null ? "Current color code: unknown" : "Current color code on " + (x.name || x.ip) + ": " + x.color_code;
    ccCard.hidden = false;
  }
  // ---- jumpboxd's temporary 169.254.1.250 on eth0: a switch with its time left (ticks here, asked again every 30 s) ----
  const llSw = h("input", { type: "checkbox", role: "switch", "aria-label": "Link-local 169.254.1.250 on eth0" });
  const llLeft = h("span", { class: "s muted" });
  let ll = null, llAt = 0, llTimer = null, llTicks = 0, llErr = "";
  function llDraw() {
    if (llErr) { llLeft.textContent = llErr; return; }   // a failed status read stays shown until one succeeds
    if (!ll) return;
    const left = Math.max(0, ll.left_s - Math.floor((Date.now() - llAt) / 1000));
    llSw.checked = ll.on;
    llLeft.textContent = ll.on ? "off in " + Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0") : "off";
  }
  const llSet = (r) => { if (r.ok) { ll = r.j; llAt = Date.now(); llErr = ""; llDraw(); } else llLeft.textContent = ui.errText(r); return r; };
  async function llTick() {
    if (dead) return;
    if (document.visibilityState === "hidden") { /* the status poll pauses while the page is hidden */ }
    else if (llTicks++ % 30 === 0) { const r = llSet(await call("linklocal")); if (!r.ok) llErr = ui.errText(r); }
    else llDraw();
    if (!dead) llTimer = setTimeout(llTick, 1000);
  }
  llSw.addEventListener("change", async () => {
    const was = !llSw.checked;
    llSw.disabled = true;
    const r = llSet(await call("linklocal", { set: llSw.checked ? "on" : "off" }));
    llSw.disabled = false;
    if (!r.ok) { ui.toast(ui.errText(r), "bad"); llSw.checked = ll ? ll.on : was; llDraw(); }   // back to the last known state
  });
  const llRow = h("div", { class: "li" }, h("label", { class: "grow" }, llSw, " Link-local 169.254.1.250 on eth0"), llLeft);
  const radioCard = ui.card("Direct radio", h("p", { class: "note", text: "Plug cp0's Ethernet into the radio's LAN side. A factory SM is 169.254.1.1 (mask 255.255.0.0): cp0 adds 169.254.1.250 for 30 min while it looks." }),
    llRow, ui.field("Credentials", credSel), h("div", { class: "btns" }, findBtn), radioLine, found,
    h("div", { class: "row" }, ipIn, readBtn), info);

  // ---- alignment ----
  const big = h("div", { class: "al-big", text: "—" }), unit = h("span", { class: "muted", text: " dBm" });
  const barIn = h("div", { class: "al-fill" }), peakMark = h("div", { class: "al-peak" });
  const bar = h("div", { class: "al-bar", role: "meter", "aria-label": "Receive power" }, barIn, peakMark);
  const alLine = h("p", { class: "muted", role: "status", text: "Stopped" });
  const stats = ui.tiles(ui.tile("SNR V", "—"), ui.tile("SNR H", "—"), ui.tile("Peak (3 s)", "—"), ui.tile("Best so far", "—"), ui.tile("Jitter", "—"));
  const [tV, tH, tPeak, tBest, tJit] = stats.children;
  const graph = h("canvas", { width: 320, height: 80, class: "al-graph", "aria-label": "Receive power, last 30 s" });
  const phoneBeep = h("input", { type: "checkbox" }), devBeep = h("input", { type: "checkbox" });
  const alBtn = ui.btn("Start alignment", "primary");
  let alOn = false;
  ui.action(alBtn, async () => {
    if (alOn) { const r = await call("align_stop"); alOn = false; stopPoll(); draw(r.j || {}); return r; }
    const ip = (radio && radio.ip) || ipIn.value.trim();
    const r = await call("align_start", { ip, cred: cred() });
    if (r.ok) { alOn = true; draw(r.j); poll(); }
    return r;
  }, { busy: () => (alOn ? "Stopping…" : "Starting…") });
  phoneBeep.addEventListener("change", () => {
    if (phoneBeep.checked && !tone && window.AudioContext) {   // a tap starts it: browsers only play sound after one
      const ctx = new window.AudioContext(), osc = ctx.createOscillator(), gain = ctx.createGain();
      gain.gain.value = 0;
      osc.connect(gain).connect(ctx.destination);
      osc.start();
      tone = { ctx, osc, gain };
    }
  });
  devBeep.addEventListener("change", () => call("align_beep", { on: devBeep.checked }));
  function beep(hz) {
    if (!tone) return;
    const t = tone.ctx.currentTime;
    if (!phoneBeep.checked || !hz) { tone.gain.gain.setValueAtTime(0, t); return; }
    tone.osc.frequency.setValueAtTime(hz, t);
    tone.gain.gain.setValueAtTime(0.2, t);
    tone.gain.gain.setValueAtTime(0, t + 0.08);
  }
  function draw(s) {
    alOn = !!s.on;
    alBtn.textContent = alOn ? "Stop alignment" : "Start alignment";
    big.textContent = dbm(s.rx);
    barIn.style.width = (s.bar || 0) + "%";
    peakMark.style.left = s.peak == null ? "0%" : Math.max(0, Math.min(100, (s.peak + 95) * 2)) + "%";
    tV.set(num(s.snr_v, " dB")); tH.set(num(s.snr_h, " dB")); tPeak.set(num(s.peak, " dBm"));
    tBest.set(num(s.best, " dBm"), s.best_ago_s == null ? "" : ago(s.best_ago_s)); tJit.set(num(s.jitter));
    alLine.textContent = alOn ? (s.state || "—").replace(/_/g, " ") + (s.target ? " · " + s.target.ip : "") + (s.age_s > 2 ? " · no fresh reading " + s.age_s + " s" : "")
      : s.why || "Stopped";
    ui.tone(alLine, alOn && s.rx != null ? "ok" : alOn ? "warn" : null);
    const c = graph.getContext && graph.getContext("2d"), tr = s.trend || [];
    if (c) {
      c.clearRect(0, 0, graph.width, graph.height);
      c.beginPath();
      tr.forEach((v, i) => { const x = (i / 149) * graph.width, y = graph.height - ((v + 95) / 50) * graph.height; if (i) c.lineTo(x, y); else c.moveTo(x, y); });
      c.strokeStyle = "#3fb950";
      c.stroke();
    }
    if (alOn) beep(s.tone_hz);
  }
  const stopPoll = () => { clearTimeout(alTimer); alTimer = null; };
  async function poll() {
    stopPoll();
    if (dead || document.visibilityState === "hidden") return;   // hidden: the server stops by itself after 20 s
    const r = await call("align_get");
    if (dead) return;
    if (r.ok) draw(r.j);
    if (r.ok && r.j.on) alTimer = setTimeout(poll, 200);
  }
  const onVis = () => { if (document.visibilityState !== "hidden" && alOn) poll(); };
  document.addEventListener("visibilitychange", onVis);
  const alCard = ui.card("Alignment", h("div", { class: "al-top" }, big, unit), bar, alLine, stats, graph,
    ui.field("Beep on this phone (pitch rises with signal)", phoneBeep), ui.field("Beep on the Cardputer (needs Intercom on)", devBeep),
    h("div", { class: "btns" }, alBtn),
    h("p", { class: "note", text: "Polls the SM over SNMP about 5 times a second. On the Cardputer: press A for the full-screen view. Stops by itself 20 s after nobody is watching." }));

  // ---- color code: the only change, previewed, backed up, confirmed, read back ----
  const ccCur = h("p", { class: "muted" }), ccIn = h("input", { type: "number", min: "0", max: "254", inputmode: "numeric", "aria-label": "New color code" });
  const ccPrev = h("div", { role: "status" }), ccPw = h("input", { type: "password", autocomplete: "current-password", "aria-label": "Your jbweb password" });
  const ccReboot = h("input", { type: "checkbox" });
  ccReboot.checked = true;
  const prevBtn = ui.btn("Preview"), applyBtn = ui.btn("Apply…", "danger");
  applyBtn.hidden = true;
  let preview = null;
  ui.action(prevBtn, async () => {
    const n = Number(ccIn.value);
    if (!radio) return { ok: false, j: { err: "Read a radio first (Direct radio)" } };
    if (ccIn.value === "" || !Number.isInteger(n) || n < 0 || n > 254) return { ok: false, j: { err: "Color code: a whole number from 0 to 254" } };
    const r = await call("cc_preview", { ip: radio.ip, cred: radio.cred || cred(), new: n });
    preview = r.ok ? r.j : null;
    ccPrev.replaceChildren(...(preview ? [h("p", { class: "t", text: preview.summary }), ...preview.warnings.map((w) => h("p", { class: "warn-t", text: w })),
      h("p", { class: "note", text: preview.writable ? "A config backup goes to " + preview.backup_dir + " first." : "This credential set has no SNMP write community: add one to change it." })] : []));
    applyBtn.hidden = !(preview && preview.changes && preview.writable);
    return r;
  }, { busy: "Reading…" });
  ui.action(applyBtn, async () => {
    if (!ccPw.value) return { ok: false, j: { err: "Enter your jbweb password: changes need a fresh login" } };
    const a = await api("/api/reauth", { password: ccPw.value });
    ccPw.value = "";
    if (!a.ok) return a;
    const r = await call("cc_apply", { ip: preview.ip, cred: radio.cred || cred(), new: preview.new, current: preview.current, reboot: ccReboot.checked });
    if (r.ok) {
      ccPrev.replaceChildren(h("p", { class: "ok-t", text: "Done: color code " + r.j.old + " → " + r.j.new + ", read back " + r.j.readback
        + ". Backup " + r.j.backup + (r.j.rebooted ? ". Reboot-if-required sent: the radio may be away for a minute." : ".") }));
      applyBtn.hidden = true;
      preview = null;
    }
    return r;
  }, { confirm: () => (preview ? preview.summary + ". " + preview.warnings.join(" ") + " A config backup is taken first. Apply?" : null),
    ok: "Apply", danger: true, busy: "Backing up and applying…", done: "Color code changed" });
  const ccCard = ui.card("Color code", ccCur, ui.field("New color code (0-254)", ccIn), h("div", { class: "btns" }, prevBtn), ccPrev,
    ui.field("Reboot if the radio needs it", ccReboot), ui.field("Your jbweb password", ccPw, "Required every time: radio changes need a fresh login."),
    h("div", { class: "btns" }, applyBtn),
    h("p", { class: "note", text: "The only setting this page changes. Every change is logged (Jobs, Alerts & Log)." }));
  ccCard.hidden = true;

  // ---- saved credentials ----
  const credList = ui.list();
  const credCard = ui.card(h("div", { class: "head" }, h("h2", { text: "Saved credentials" }), ui.btn("Edit", "", () => credSheet())), credList,
    h("p", { class: "note", text: "Kept on cp0 (readable by jbweb only), never shown again or logged." }));

  function credSheet() {
    const keep = (set) => (set ? "set ✓ (blank keeps it)" : "");
    const pw = h("input", { type: "password", autocomplete: "current-password", "aria-label": "Your jbweb password" });
    const save = async (body) => {
      if (!pw.value) return { ok: false, j: { err: "Enter your jbweb password: saving secrets needs a fresh login" } };
      const a = await api("/api/reauth", { password: pw.value });
      if (!a.ok) return a;
      const r = await call("creds_save", body);
      if (r.ok) { creds = r.j; drawCreds(); for (const i of [rpw, rc, rw, v3a, v3p]) i.value = ""; if (cn) { cnF.clear(); cn.reload(); } }
      return r;
    };
    const cnF = cn ? cn.credFields({ save, pw }) : null;

    const pick = h("select", { "aria-label": "Credential set" }, h("option", { value: "", text: "New set…" }), ...creds.radios.map((r) => h("option", { value: r.name, text: r.name })));
    const nm = h("input", { type: "text", maxlength: "32", placeholder: "e.g. Site PMP", "aria-label": "Set name" });
    const user = h("input", { type: "text", maxlength: "64", autocomplete: "off", placeholder: "admin", "aria-label": "Username" });
    const rpw = h("input", { type: "password", autocomplete: "off", "aria-label": "Password" });
    const ver2 = h("select", { "aria-label": "SNMP version" }, h("option", { value: "v2c", text: "SNMP v2c" }), h("option", { value: "v3", text: "SNMP v3" }));
    const rc = h("input", { type: "password", autocomplete: "off", placeholder: "Canopy", "aria-label": "Read community" });
    const rw = h("input", { type: "password", autocomplete: "off", "aria-label": "Write community" });
    const v3u = h("input", { type: "text", maxlength: "64", autocomplete: "off", "aria-label": "SNMPv3 user" });
    const v3a = h("input", { type: "password", autocomplete: "off", "aria-label": "SNMPv3 auth password" });
    const v3p = h("input", { type: "password", autocomplete: "off", "aria-label": "SNMPv3 privacy password" });
    const fill = () => {
      const r = creds.radios.find((x) => x.name === pick.value) || {};
      nm.value = r.name || ""; nm.disabled = !!r.name; user.value = r.username || ""; ver2.value = r.snmp || "v2c"; v3u.value = r.v3_user || "";
      rpw.placeholder = keep(r.password_set); rc.placeholder = r.community_set ? keep(true) : "Canopy"; rw.placeholder = keep(r.write_set);
      v3a.placeholder = keep(r.v3_auth_set); v3p.placeholder = keep(r.v3_priv_set);
    };
    pick.addEventListener("change", fill);
    fill();
    const rSave = ui.btn("Save radio set", "primary"), rDel = ui.btn("Delete", "danger"), rTest = ui.btn("Test");
    ui.action(rSave, () => save({ kind: "radio", name: nm.value.trim(), username: user.value, password: rpw.value, snmp: ver2.value,
      community: rc.value, write_community: rw.value, v3_user: v3u.value, v3_auth: v3a.value, v3_priv: v3p.value }),
    { busy: "Saving…", done: "Radio credentials saved" });
    ui.action(rDel, () => save({ kind: "radio", name: pick.value, delete: true }),
      { confirm: () => (pick.value ? "Delete the credential set " + pick.value + "?" : null), ok: "Delete", danger: true, busy: "Deleting…", done: "Deleted" });
    ui.action(rTest, async () => {
      const r = await call("test_radio", { ip: (radio && radio.ip) || ipIn.value.trim() || "169.254.1.1", cred: pick.value || nm.value.trim() });
      if (r.ok) await loadCreds();
      return r;
    }, { busy: "Testing…", done: (r) => r.j.text });
    ui.sheet("Saved credentials",
      ...(cnF ? cnF.nodes : []),
      h("h3", { text: "PMP 450 radios" }), ui.field("Set", pick), ui.field("Name", nm), ui.field("Web UI username", user), ui.field("Web UI password", rpw),
      ui.field("SNMP", ver2), ui.field("Read community", rc, "PMP 450 factory: Canopy (read-only)."), ui.field("Write community (only to change the color code)", rw),
      ui.field("SNMPv3 user", v3u), ui.field("SNMPv3 auth password", v3a), ui.field("SNMPv3 privacy password", v3p, "Stored for later: polling uses v2c for now."),
      h("div", { class: "btns" }, rTest, rDel, rSave),
      ui.field("Your jbweb password", pw, "Required to save: secrets need a fresh login."));
  }

  const cards = [cnSlot, radioCard, alCard, ccCard, credCard];
  root.append(head, offCard, fwWarn, cnSlot, radioCard, alCard, ccCard, credCard);
  (async () => {
    if (!(await loadCreds())) return;
    llTick();
    await addCn();
    const f = await api("/api/firewall");
    if (!dead && f.ok) fwWarn.hidden = ((f.j.switches || []).find((s) => s.id === "cambium") || {}).on !== false;
    const a = await call("align_get");
    if (!dead && a.ok) { draw(a.j); devBeep.checked = !!a.j.beep; if (a.j.target) ipIn.value = a.j.target.ip; if (a.j.on) poll(); }
  })();
  return () => {
    dead = true;
    stopPoll();
    clearTimeout(llTimer);
    if (cn) cn.stop();
    document.removeEventListener("visibilitychange", onVis);
    if (tone) { try { tone.osc.stop(); tone.ctx.close(); } catch (e) { /* already closed */ } }
  };
});
