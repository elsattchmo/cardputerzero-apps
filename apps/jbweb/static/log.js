"use strict";
// Log page (core): current job, notes, the log and alerts, report download; ntfy alert settings in the gear sheet.
jbw.page("log", (root) => {
  const { h, api, on, ui } = jbw;
  const jobBox = h("div", { class: "sect" }), logBox = h("div", { class: "list" }), alertBox = h("div", { class: "list" });
  let dead = false, settings = null;

  const send = (path, obj) => async () => { const r = await api(path, obj()); load(); return r; };
  const when = (ts) => new Date(ts * 1000).toLocaleString();
  const lines = (box, rows) => {
    box.textContent = "";
    if (!rows.length) box.append(h("p", { class: "muted", text: "Nothing yet." }));
    for (const r of rows) box.append(h("div", { class: "li" }, h("div", { class: "grow" }, h("span", { text: r.text }),
      h("span", { class: "s muted", text: when(r.ts) + " · " + r.who }))));
  };

  const name = h("input", { type: "text", maxlength: 80, placeholder: "Job name", "aria-label": "Job name" });
  const note = h("input", { type: "text", maxlength: 2000, placeholder: "Note", "aria-label": "Note" });
  const noteBtn = ui.btn("Add note");
  ui.action(noteBtn, async () => { const r = await send("/api/jobs/note", () => ({ text: note.value }))(); if (r.ok) note.value = ""; return r; },
    { busy: "Adding…", done: "Note added" });
  const startBtn = ui.btn("Start job", "primary"), endBtn = ui.btn("End job", "danger");
  ui.action(startBtn, send("/api/jobs/start", () => ({ name: name.value })), { busy: "Starting…", done: "Job started" });
  ui.action(endBtn, send("/api/jobs/end", () => ({})), { busy: "Ending…", done: "Job ended", confirm: "End the running job?", ok: "End job" });

  function renderJobs(j) {
    jobBox.textContent = "";
    if (j.current) jobBox.append(h("p", { text: "Running: " + j.current.name + " since " + when(j.current.started) }), note, h("div", { class: "btns" }, noteBtn, endBtn));
    else jobBox.append(h("p", { class: "muted", text: "No job running." }), name, startBtn);
    const past = j.jobs.slice(0, 10);
    if (past.length) jobBox.append(h("div", { class: "list" }, ...past.map((x) => h("div", { class: "li" },
      h("div", { class: "grow" }, h("span", { class: "t", text: x.name }), h("span", { class: "s muted", text: when(x.started) })),
      h("a", { href: "/api/jobs/" + x.id + "/report", download: "job-" + x.id + ".html", text: "Report" })))));
  }

  // alert settings (ntfy): in a sheet, saved as one
  function settingsSheet() {
    const url = h("input", { type: "url", placeholder: "https://ntfy.sh/your-topic" });
    const token = h("input", { type: "password", placeholder: "Token (optional)", autocomplete: "off" });
    const enabled = h("input", { type: "checkbox" });
    const bat = h("input", { type: "number", min: 1, max: 99 }), upl = h("input", { type: "number", min: 1, max: 1440 });
    const save = h("button", { type: "submit", class: "primary", text: "Save" });
    const clear = ui.btn("Clear token");
    const form = h("form", { class: "form" }, ui.field("Alert when battery below, %", bat), ui.field("Alert when hotspot clients have no internet for, min", upl),
      ui.field("Send alerts to ntfy", enabled), ui.field("Topic URL (https only)", url), ui.field("Token", token), save, clear);
    const fill = (a) => {
      url.value = a.ntfy_url; enabled.checked = a.ntfy_enabled; bat.value = a.battery_pct; upl.value = a.uplink_min;
      token.placeholder = a.token_set ? "Token is set (type to replace)" : "Token (optional)";
      clear.hidden = !a.token_set;
    };
    if (settings) fill(settings);
    ui.action(save, async () => {
      const b = { battery_pct: Number(bat.value), uplink_min: Number(upl.value), ntfy_enabled: enabled.checked, ntfy_url: url.value };
      if (token.value) b.ntfy_token = token.value;
      token.value = "";
      const r = await api("/api/alerts", b);
      await load();
      if (settings) fill(settings);
      return r;
    }, { form, busy: "Saving…", done: "Alert settings saved" });
    ui.action(clear, async () => { const r = await api("/api/alerts", { ntfy_token: "" }); await load(); if (settings) fill(settings); return r; },
      { busy: "Clearing…", done: "Token cleared" });
    ui.sheet("Alert settings", form);
  }

  async function load() {
    const [j, l, al, st] = await Promise.all([api("/api/jobs"), api("/api/log?limit=50"), api("/api/log?kind=alert&limit=20"), api("/api/alerts")]);
    if (dead) return;
    if (j.ok) renderJobs(j.j);
    if (l.ok) lines(logBox, l.j);
    if (al.ok) lines(alertBox, al.j);
    if (st.ok) settings = st.j;
  }

  root.append(ui.head({ title: "Log and alerts", sub: "Jobs, notes, everything jbweb logged",
    acts: [ui.iconBtn("sliders", "Alert settings", settingsSheet)] }),
  ui.cols(ui.card("Job", jobBox), ui.card("Alerts", alertBox)), ui.card("Log", logBox));
  load();
  const off = on("alert", load);
  return () => { dead = true; off(); };
});
