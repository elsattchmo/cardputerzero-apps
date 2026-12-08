"use strict";
// Remote Control page: one switcher for Web Shell (terminal as pi) and Screen Mirror (320x170 + remote keys). Each is
// its own page mounted in the pane (jbw.mount), so it keeps its start-on-demand and hidden-page stops, and a module the
// battery saver paused offers Resume anyway here too. #m/shell and #m/screen still open them on their own.
jbw.page("remote", (root) => {
  const { h, ui } = jbw;
  let active = "shell", subCleanup = null, dead = false, gen = 0;
  const seg = h("div", { class: "seg" });
  const body = h("div", { class: "sect" });

  async function mount(id) {
    const g = ++gen;
    active = id;
    renderSeg();
    if (subCleanup) { subCleanup(); subCleanup = null; }
    const c = await jbw.mount(id, body);
    if (dead || g !== gen) { if (c) c(); return; }   // left, or switched again while it loaded
    subCleanup = c;
  }

  function renderSeg() {
    seg.replaceChildren(...[["shell", "Shell (Terminal)"], ["screen", "Screen (Mirror & Keys)"]].map(([id, lbl]) =>
      h("button", { type: "button", text: lbl, "aria-pressed": active === id ? "true" : "false", onclick: () => mount(id) })));
  }

  root.append(ui.head({ title: "Remote Control", sub: "Terminal shell & Cardputer display mirror" }), seg, body);
  mount(active);
  return () => { dead = true; if (subCleanup) subCleanup(); };
});
