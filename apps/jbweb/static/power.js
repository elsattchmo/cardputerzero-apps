"use strict";
// Power page (core): battery, saver settings, critical-battery shutdown, per-module on/off and interval, device dials, restart.
// Every control saves on change and says so (toast) or why not (toast); the page then re-reads the server.
jbw.page("power", (root) => {
  const { h, api, on, ui } = jbw;
  const body = h("div", { class: "sect" });
  let dead = false;

  const send = async (path, obj, ok) => {
    const r = await api(path, obj);
    ui.toast(r.ok ? ok || "Saved" : ui.errText(r), r.ok ? "ok" : "bad");
    load();
    return r;
  };
  const field = (def, value, label, onsave) => {
    let el;
    if (def.type === "bool") el = h("input", { type: "checkbox" });
    else if (def.type === "choice") el = h("select", {}, ...def.choices.map((c) => h("option", { value: c, text: c })));
    else el = h("input", { type: "number", min: def.min, max: def.max, inputmode: "numeric" });
    if (def.type === "bool") el.checked = !!value; else el.value = value == null ? "" : value;
    el.addEventListener("change", () => onsave(def.type === "bool" ? el.checked : def.type === "int" ? Number(el.value) : el.value));
    return ui.field(label, el);
  };

  function render(p, lp, cyd) {
    body.textContent = "";
    const b = p.battery;
    const rt = b && b.runtime.kind !== "unknown" ? Math.floor(b.runtime.minutes / 60) + " h " + (b.runtime.minutes % 60) + " min" : "unknown";
    const saver = ui.card("Battery saver", h("p", { class: "muted", text: "Below the start level while discharging, the saver slows polling and stops heavy modules." }));
    for (const k in p.saver.defs) saver.append(field(p.saver.defs[k], p.saver.values[k], p.saver.defs[k].label, (v) => send("/api/power/settings", { [k]: v })));
    // critical battery: jbweb powers cp0 off cleanly instead of letting it brown out in a reboot loop (power.py)
    const cv = p.critical.values, cpct = Number(cv.crit_pct);
    const crit = ui.card("Critical battery", h("p", { class: "muted", text: "On battery at or below this level for 2 minutes, jbweb shuts cp0 down cleanly (not in the first 2 minutes after boot)." }));
    for (const k in p.critical.defs) crit.append(field(p.critical.defs[k], cv[k], p.critical.defs[k].label, (v) => send("/api/power/settings", { [k]: v })));
    if (cv.crit_enabled && b && b.discharging && b.pct <= cpct + 2) crit.append(h("p", { class: "warn", text: "cp0 will shut down at " + cpct + "% battery. Plug in the charger to keep it on." }));
    const mods = ui.card("Modules", h("p", { class: "muted", text: "Off modules use no memory after a restart." }));
    for (const m of p.modules) {
      const box = h("input", { type: "checkbox" });
      box.checked = m.enabled;
      box.disabled = !!m.always;   // the setup module: its sign-in and busy signals must keep running
      box.addEventListener("change", async () => {
        box.disabled = true;
        await send("/api/modules/" + m.id + "/enabled", { on: box.checked }, m.title + (box.checked ? " on" : " off"));
        jbw.refreshNav();
      });
      const f = ui.field(m.title + (m.heavy ? " (heavy)" : "") + (m.paused ? " · paused by saver" : "") + (m.always ? " (always on)" : ""), box);
      f.append(...[ui.privTag(m)].filter(Boolean));
      const row = h("div", { class: "sect" }, f);
      if (m.interval) row.append(field({ type: "int", min: m.interval.min, max: m.interval.max }, m.interval.value, "every, s", (v) => send("/api/m/" + m.id + "/settings", { interval: v })));
      mods.append(row);
    }
    const dev = ui.card("Device");
    if (!p.dials) dev.append(h("p", { class: "err", text: p.dials_err || "unavailable" }));
    else for (const k in p.dial_defs) dev.append(field(p.dial_defs[k], k === "wlan_powersave" ? p.dials[k] === "1" : p.dials[k], p.dial_defs[k].label, (v) => send("/api/power/settings", { [k]: v })));
    // Low-power mode: the same switch and question as System's device controls (devctl.js)
    if (lp) {
      const box = h("input", { type: "checkbox" });
      box.checked = !!lp.lowpower;
      box.addEventListener("change", async () => {
        if (box.checked) {   // the question's words live in devctl.js, which may not be loaded yet
          if (!jbw.LOWPOWER_ASK) await jbw.loadPage("devctl");
          if (!(await ui.confirm(jbw.LOWPOWER_ASK, { ok: "Start" }))) { box.checked = false; return; }
        }
        send("/api/devctl/lowpower", { on: box.checked }, "Low-power mode " + (box.checked ? "on" : "off"));
      });
      dev.append(ui.field("Low-power mode", box));
    }
    // the CYD's own sleep timers, only while the CYD module is on (cydscreen's schema names the choices)
    for (const k of cyd ? ["sleep_after", "battery_sleep_after"] : []) {
      const def = cyd.schema[k];
      if (!def) continue;
      const sel = h("select", {}, ...def.choices.map((c, i) => h("option", { value: c, text: (def.names || def.choices)[i] })));
      sel.value = String(cyd.values[k]);
      sel.addEventListener("change", () => send("/api/m/cyd/set", { key: k, value: sel.value }));
      dev.append(ui.field(k === "sleep_after" ? "CYD sleep (plugged in)" : "CYD sleep on battery", sel));
    }
    if (p.restart_needed) {
      const rb = ui.btn("Restart to free memory", "primary");
      ui.action(rb, () => api("/api/restart", {}), { busy: "Restarting…", done: "Restarting: the page reconnects in a few seconds" });
      dev.append(h("p", { class: "warn", text: "A module was turned off. Restart to free its memory." }), rb);
    }
    body.append(ui.tiles(ui.tile("Charge", b ? b.pct + "%" : "unreadable"),
      ui.tile("Current", b ? b.current_ma + " mA" : "unknown", b && b.discharging ? "discharging" : ""),
      ui.tile("Runtime left", b && b.discharging ? rt : "unknown"),
      ui.tile("Saver", p.saver.active ? "active" : "idle", "", p.saver.active ? "warn" : "")),
    ui.cols(saver, crit, dev, mods));
  }

  async function load() {
    const r = await api("/api/power");
    if (dead) return;
    if (!r.ok) { body.replaceChildren(h("p", { class: "err", text: ui.errText(r) })); return; }
    const [dv, cs] = await Promise.all([api("/api/devctl"), r.j.modules.some((m) => m.id === "cyd" && m.enabled) ? api("/api/m/cyd/settings", {}) : null]);
    if (dead) return;
    render(r.j, dv.ok ? dv.j : null, cs && cs.ok && cs.j.schema && cs.j.values ? cs.j : null);
  }

  root.append(ui.head({ title: "Power", sub: "Battery, saver, modules, device dials" }), body);
  load();
  const off = on("power", load);
  return () => { dead = true; off(); };
});
