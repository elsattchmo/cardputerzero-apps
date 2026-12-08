"use strict";
// Reach page: ping or trace an IPv4 address through the uplink or a VLAN profile, polling jumpboxd every 0.5 s.
// The Run button stays busy until the run ends; the output fills in as it goes.
jbw.page("reach", (root) => {
  const { h, api, ui } = jbw;
  const kind = h("select", { "aria-label": "ping or trace" }, h("option", { value: "ping", text: "ping" }), h("option", { value: "trace", text: "trace" }));
  const addr = h("input", { "aria-label": "IPv4 address", placeholder: "10.20.0.1", inputmode: "decimal", maxlength: "15", required: "" });
  const via = h("input", { "aria-label": "via profile", placeholder: "uplink (or profile name)", maxlength: "23" });
  const out = h("pre", { hidden: "" });
  const runBtn = h("button", { type: "submit", class: "primary", text: "Run" });
  let timer = null, dead = false;
  const wait = (ms) => new Promise((r) => { timer = setTimeout(r, ms); });

  async function run() {
    clearTimeout(timer);
    out.textContent = "";
    out.hidden = true;
    let r = await api("/api/m/reach/run", { kind: kind.value, addr: addr.value.trim(), via: via.value.trim() || "uplink" });
    if (!r.ok) return r.j.err === "busy" && !r.j.hint ? { ok: false, j: { err: "busy: another run is still going" } } : r;
    out.hidden = false;
    out.textContent = "running...";
    const id = r.j.id;
    for (;;) {
      r = await api("/api/m/reach/get", { id });
      if (dead) return null;
      if (!r.ok) return r;
      out.textContent = r.j.out;
      if (r.j.state !== "running") return r.j.state === "done" ? r : { ok: false, j: { err: "Failed." } };
      await wait(500);
    }
  }

  const form = h("form", { class: "form" }, ui.field("Test", kind), ui.field("Address", addr),
    ui.field("Via", via, "uplink, or the name of a VLAN profile"), runBtn);
  ui.action(runBtn, run, { form, busy: "Running…", done: (r) => r && "Done" });
  root.append(ui.head({ title: "Reach", sub: "Ping or trace from the JumpBox" }), ui.card("", form, out));
  return () => { dead = true; clearTimeout(timer); };
});
