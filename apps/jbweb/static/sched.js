"use strict";
// Schedule page (core): timed jumpbox/module/report actions, plus a quiet-hours helper (off at start, on at end).
jbw.page("sched", (root) => {
  const { h, api, ui } = jbw;
  const list = h("div", { class: "list" });
  let dead = false;
  const ACTIONS = ["jumpbox on", "jumpbox off", "jumpbox ap on", "jumpbox ap off", "jumpbox routing on", "jumpbox routing off", "jumpbox hotspot-only", "report export"];

  const send = (path, obj) => async () => { const r = await api(path, obj()); load(); return r; };
  const sel = (opts) => h("select", {}, ...opts.map((o) => h("option", { value: o, text: o })));
  const num = (v, min, max) => h("input", { type: "number", min, max, value: v, inputmode: "numeric" });
  const time = (v) => h("input", { type: "time", value: v });

  const kind = sel(["daily", "weekdays", "every"]), at = time("07:00"), mins = num(15, 1, 1440), act = sel(ACTIONS);
  const add = ui.btn("Add schedule", "primary");
  ui.action(add, send("/api/sched", () => ({ when: kind.value === "every" ? "every " + mins.value + " min" : kind.value + " " + at.value, action: act.value })),
    { busy: "Adding…", done: "Schedule added" });
  const qs = time("22:00"), qe = time("07:00");
  const quiet = ui.btn("Add quiet hours");
  ui.action(quiet, send("/api/sched/quiet", () => ({ start: qs.value, end: qe.value })), { busy: "Adding…", done: "Quiet hours added" });

  function render(rows) {
    list.textContent = "";
    if (!rows.length) list.append(h("p", { class: "muted", text: "No schedules." }));
    for (const r of rows) {
      const on = h("input", { type: "checkbox", "aria-label": "Enabled: " + r.when + " " + r.action });
      on.checked = r.enabled;
      on.addEventListener("change", async () => {
        const x = await api("/api/sched/update", { id: r.id, enabled: on.checked });
        ui.toast(x.ok ? (on.checked ? "Enabled" : "Paused") : ui.errText(x), x.ok ? "ok" : "bad");
        load();
      });
      const del = ui.btn("Delete", "danger");
      ui.action(del, send("/api/sched/delete", () => ({ id: r.id })), { busy: "Deleting…", done: "Deleted", confirm: "Delete " + r.when + ": " + r.action + "?", ok: "Delete", danger: true });
      list.append(h("div", { class: "li" }, on, h("div", { class: "grow" }, h("span", { class: "t", text: r.when + ": " + r.action }),
        r.next ? h("span", { class: "s muted", text: "next " + new Date(r.next * 1000).toLocaleString() }) : null), del));
    }
  }

  async function load() {
    const r = await api("/api/sched");
    if (dead) return;
    if (r.ok) render(r.j); else list.replaceChildren(h("p", { class: "err", text: ui.errText(r) }));
  }

  root.append(ui.head({ title: "Schedule", sub: "Timed actions in the device's local time" }),
    ui.card("", h("p", { class: "muted", text: "A run missed while the device slept is skipped. A manual change holds until the next scheduled action." }), list),
    ui.cols(ui.card("Add", ui.field("Repeat", kind), ui.field("At", at), ui.field("Every, min (for every)", mins), ui.field("Action", act), add),
      ui.card("Quiet hours", ui.field("Off at", qs), ui.field("On at", qe), quiet)));
  load();
  return () => { dead = true; };
});
