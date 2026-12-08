"use strict";
// System page (core), three panes: System & Services (memory, CPU, SD card; app versions and states; every module's
// settings; the fixed scripts; services), Power & Modules (the Power page), Bluetooth.
// The server owns the script list (/api/scripts) and runs only those; each asks first and shows its output below it.
jbw.page("system", (root) => {
  const { h, api, ui } = jbw;
  let dead = false;
  const head = ui.head({ title: "System", sub: "…" });
  const tMem = ui.tile("Memory free"), tCpu = ui.tile("CPU"), tSd = ui.tile("SD card");
  const apps = ui.table(["App", "Version", "State"], []);
  const sets = h("div", { class: "list" });
  const scripts = h("div", { class: "sect" });
  const services = h("div", { class: "list" }, h("p", { class: "muted", text: "Reading…" }));
  const SVC_TONE = { on: "ok", off: "idle", "running but disabled": "warn", stopped: "bad", "not installed": "idle" };
  const STATE_TONE = { running: "ok", connected: "ok", active: "ok", "on demand": "idle", app: "idle", failed: "bad", "not installed": "idle" };
  // the setting values worth a glance in the list
  const SUMMARY = { jumpbox: ["ssid", "uplink"], camera: ["live_res", "live_fps"], intercom: ["quality", "volume"], shell: ["idle_min"], usbip: ["idle_min"],
    health: ["interval"], location: ["interval"] };
  const UNIT = { idle_min: " min idle limit", interval: " s", live_fps: " fps", quality: " Hz", volume: " volume" };

  async function loadSystem() {
    const r = await api("/api/system");
    if (dead) return;
    if (!r.ok) { head.sub.textContent = ui.errText(r); return; }
    const s = Object.assign({ mem: {}, cpu: {}, disk: {}, apps: [] }, r.j), up = s.uptime_s == null ? "" : " · up " + (s.uptime_s >= 86400 ? Math.floor(s.uptime_s / 86400) + " d " : "") + Math.floor((s.uptime_s % 86400) / 3600) + " h " + Math.floor((s.uptime_s % 3600) / 60) + " min";
    head.sub.textContent = [s.host, s.os].filter(Boolean).join(" · ") + up;
    tMem.set(s.mem.avail_mb == null ? "—" : s.mem.avail_mb + " MB", s.mem.total_mb ? "of " + s.mem.total_mb : "");
    tCpu.set(s.cpu.pct == null ? "—" : s.cpu.pct + " %", s.cpu.temp_c == null ? "" : s.cpu.temp_c + " °C", s.cpu.temp_c >= 75 ? "bad" : s.cpu.temp_c >= 65 ? "warn" : "");
    tSd.set(s.disk.free_gb == null ? "—" : s.disk.free_gb + " GB", s.disk.total_gb ? "free of " + s.disk.total_gb : "");
    const ver = (a) => a.version && a.package === "jbweb" && s.edition === "private" ? a.version + " private" : a.version;   // "<v> private" with the add-on
    apps.rows(s.apps.map((a) => [a.name, h("span", { class: "mono", text: ver(a) || "—" }), ui.pill(a.state, STATE_TONE[a.state] || "warn")]));
  }

  async function loadSettings() {
    const mods = jbw.modules().filter((m) => m.enabled);
    const rs = await Promise.all(mods.map((m) => api("/api/m/" + m.id + "/settings")));
    if (dead) return;
    const rows = [];
    mods.forEach((m, i) => {
      const r = rs[i];
      if (!r.ok) return;   // no settings of its own
      const v = r.j.values, keys = SUMMARY[m.id] || Object.keys(v).slice(0, 2);
      const sum = keys.filter((k) => k in v).map((k) => (k === "ssid" && !v[k] ? "default name" : String(v[k]) + (UNIT[k] || ""))).join(" · ");
      rows.push(ui.li({ title: m.title, sub: sum, end: ui.icon("chev"), onclick: () => ui.settingsSheet(m.id, m.title, { onSaved: loadSettings }) }));
    });
    // a module whose page holds its own settings (ui.settings, an add-on's): a row that opens them, not just the page
    for (const m of jbw.modules().filter((x) => x.enabled && x.ui && x.ui.settings)) {
      rows.push(ui.li({ title: m.title, sub: m.ui.settings, end: ui.icon("chev"), tag: ui.privTag(m),
        onclick: () => { jbw.want = m.id + ":settings"; location.hash = "#m/" + m.id; } }));
    }
    rows.push(ui.li({ title: "Firewall", sub: "What's open, what's blocked", href: "#firewall", end: ui.icon("chev") }),
      ui.li({ title: "Alerts (ntfy)", sub: "Battery and hotspot internet alerts, ntfy topic", href: "#log", end: ui.icon("chev") }),
      ui.li({ title: "Power and modules", sub: "Battery saver, modules on and off", href: "#power", end: ui.icon("chev") }));
    sets.replaceChildren(...rows);
  }

  // services cp0-tune can switch off, and an add-on's: on = enable + start now, off = disable + stop.
  // The page sends a row id only; the root helper owns the unit names.
  async function loadServices() {
    const r = await api("/api/services", undefined, { timeout: 60000 });
    if (dead) return;
    if (!r.ok) { services.replaceChildren(h("p", { class: "err", text: ui.errText(r) })); return; }
    services.replaceChildren(...r.j.map((s) => {
      const on = s.state === "on", b = ui.btn(on ? "Turn off" : "Turn on", on ? "" : "primary");
      b.hidden = s.state === "not installed";
      ui.action(b, async () => {
        const x = await api("/api/services/set", { id: s.id, on: !on, confirm: true }, { timeout: 330000 });
        loadServices();
        return x.ok && !x.j.ok ? { ok: false, j: { err: (x.j.out || "").trim() || "Ended with exit code " + x.j.code } } : x;
      }, { confirm: on ? "Turn off " + s.name + "? It stops now and stays off after a reboot."
        : "Turn on " + s.name + "? It starts now and at every boot.", ok: on ? "Turn off" : "Turn on",
      busy: on ? "Turning off…" : "Turning on…", done: s.name + (on ? " off" : " on") });
      return h("div", { class: "li" }, h("div", { class: "grow" }, h("span", { class: "t", text: s.name }), h("span", { class: "s muted", text: s.desc })),
        ui.pill(s.state, SVC_TONE[s.state] || "warn"), b);
    }));
  }

  async function loadScripts() {
    const r = await api("/api/scripts");
    if (dead) return;
    if (!r.ok) { scripts.replaceChildren(h("p", { class: "err", text: ui.errText(r) })); return; }
    scripts.replaceChildren(h("p", { class: "note", text: "Each runs once, after you confirm; its output shows below it. Logged." }),
      ...r.j.map((s) => {
        const b = ui.btn(s.button, s.danger ? "danger" : "");
        const out = h("pre", { class: "out", hidden: "", "aria-label": s.title + " output" });
        ui.action(b, async () => {
          const x = await api("/api/scripts/run", { verb: s.verb, confirm: true }, { timeout: 330000 });
          if (!x.ok) return x;
          out.hidden = !x.j.out;
          out.textContent = x.j.out || "";
          return x.j.code === 0 ? x : { ok: false, j: { err: "Ended with exit code " + x.j.code } };
        }, { confirm: s.confirm, ok: s.button, danger: s.danger, busy: "Running…", done: s.done || "Done" });
        return h("div", { class: "script" }, h("div", { class: "li" }, h("div", { class: "grow" }, h("span", { class: "t", text: s.title }),
          h("span", { class: "s muted", text: s.desc })), b), out);
      }));
  }

  // ---- Sub-tabs: System & Services | Power & Modules | Bluetooth ----
  let subTab = jbw.want === "system:bt" ? "bt" : jbw.want === "system:power" ? "power" : "sys";
  if (jbw.want === "system:bt" || jbw.want === "system:power") delete jbw.want;
  const subSeg = h("div", { class: "seg" });
  // device controls (devctl.js): power source, camera off, low-power mode, screen PIN
  const devPane = h("div", { class: "sect" });
  let devCleanup = null;
  jbw.mount("devctl", devPane).then((c) => { if (dead) { if (c) c(); } else devCleanup = c; });

  const sysPane = h("div", { class: "sect" },
    h("div", { class: "tiles t3" }, tMem, tCpu, tSd), devPane,
    ui.cols(ui.card("Apps and versions", apps), ui.card("Module settings", sets)),
    ui.card("Scripts", scripts),
    ui.card("Services", h("p", { class: "note", text: "Switch back on what the performance tune turned off, or off again. Independent of the tune: revert still puts back what it saved." }), services));

  // Power & Modules: the Power page itself, mounted here when first opened (#power still opens it alone)
  const pwrPane = h("div", { class: "sect", hidden: "" });
  let pwrCleanup = null, pwrLoaded = false;
  async function loadPowerPane() {
    if (pwrLoaded) return;
    pwrLoaded = true;
    const c = await jbw.mount("power", pwrPane);
    if (dead) { if (c) c(); } else pwrCleanup = c;
  }

  // Bluetooth: the Bluetooth page, mounted here when first opened. Its "Open Services" comes back to this pane.
  const btPane = h("div", { class: "sect", hidden: "" });
  let btCleanup = null, btLoaded = false;
  async function loadBtPane() {
    if (btLoaded) return;
    btLoaded = true;
    const c = await jbw.mount("bluetooth", btPane);
    if (dead) { if (c) c(); } else btCleanup = c;
  }
  jbw.showServices = () => { setSub("sys"); if (services.scrollIntoView) services.scrollIntoView(); };

  function setSub(id) {
    subTab = id;
    sysPane.hidden = id !== "sys";
    pwrPane.hidden = id !== "power";
    btPane.hidden = id !== "bt";
    subSeg.replaceChildren(...[["sys", "System & Services"], ["power", "Power & Modules"], ["bt", "Bluetooth"]].map(([k, lbl]) =>
      h("button", { type: "button", text: lbl, "aria-pressed": subTab === k ? "true" : "false", onclick: () => setSub(k) })));
    if (id === "power") loadPowerPane();
    if (id === "bt") loadBtPane();
  }

  root.append(head, subSeg, sysPane, pwrPane, btPane);
  setSub(subTab);
  loadSystem();
  loadSettings();
  loadScripts();
  loadServices();
  return () => { dead = true; delete jbw.showServices; if (devCleanup) devCleanup(); if (pwrCleanup) pwrCleanup(); if (btCleanup) btCleanup(); };
});
