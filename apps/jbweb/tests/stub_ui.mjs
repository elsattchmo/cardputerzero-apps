// A stand-in for jbw.ui in the page tests that bring their own minimal h(): it builds through that h, so a test's
// element list sees what the kit would make, and it wires actions straight to clicks. The real kit has its own tests
// (test_ui_js.mjs).
export function stubUi(h) {
  const box = (tag) => (...kids) => {
    const e = h(tag, {}, ...kids.filter((k) => k && typeof k === "object"));
    e.set = e.tone = () => e;
    e.rows = () => {};
    return e;
  };
  const btn = (text, cls, onclick) => {
    const b = h("button", { type: "button", text, class: cls || "" });
    if (onclick) b.addEventListener("click", onclick);
    return b;
  };
  return {
    icon: () => h("svg", {}),
    btn,
    iconBtn: (_n, label, onclick) => { const b = h("button", { type: "button", "aria-label": label }); if (onclick) b.addEventListener("click", onclick); return b; },
    head: (o) => { const e = h("header", {}); e.sub = h("div", { text: o.sub || "" }); e.h1 = h("h1", { text: o.title }); return e; },
    bar: (text, ...acts) => { const e = box("div")(text, ...acts); e.text = text; return e; },
    card: (_t, ...k) => box("section")(...k), section: (_t, ...k) => box("section")(...k),
    cols: box("div"), tiles: box("div"), list: box("div"), tile: () => box("div")(), pill: (text) => h("span", { text }),
    li: () => box("div")(), field: (_l, input) => box("div")(input), table: () => box("div")(), tone: (e) => e,
    busy: (b, on, label) => {
      if (on) { if (b._label == null) b._label = b.textContent; b.disabled = true; if (label) b.textContent = label; }
      else { b.disabled = false; if (b._label != null) b.textContent = b._label; b._label = null; }
    },
    action: (b, fn) => { b.addEventListener("click", fn); return fn; },
    toast: () => {}, sheet: () => ({ close() {} }), confirm: async () => true,
    settingsForm: () => h("form", {}), settingsSheet: () => ({ close() {} }), errText: (r) => (r && r.j && r.j.err) || "Failed",
  };
}
