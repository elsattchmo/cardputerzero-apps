"use strict";
// JumpBox web shell: login, header, nav, routing, SSE with reconnect backoff, Home and More, and the UI kit (jbw.ui)
// every page builds with. A page is static/<id>.js (core) or static/mod/<id>.js (module) calling jbw.page(id, render);
// render(root) fills root and may return a cleanup function.
(function () {
  const $ = (id) => document.getElementById(id);
  let csrf = null, es = null, backoff = 1000, modules = [], status = {};
  const listeners = {};  // SSE event name -> [fn], kept across reconnects

  const h = (tag, attrs, ...kids) => {
    const e = document.createElement(tag);
    for (const k in attrs || {}) {
      if (k.startsWith("on")) e.addEventListener(k.slice(2), attrs[k]);
      else if (k === "text") e.textContent = attrs[k];
      else e.setAttribute(k, attrs[k]);
    }
    e.append(...kids.filter((k) => k !== null && k !== undefined && k !== false));
    return e;
  };

  // GET (no body) or POST; always {ok, status, j}, j the parsed JSON (j.err holds the server's text).
  // A request with no answer in o.timeout ms (default 60 s) ends as not reachable, so a busy button never hangs.
  const api = async (path, body, o = {}) => {
    const ac = typeof AbortController === "function" ? new AbortController() : null;
    const t = ac ? setTimeout(() => ac.abort(), o.timeout || 60000) : null;
    try {
      const r = await (body === undefined ? jbw.get(path, ac && ac.signal) : jbw.post(path, body, ac && ac.signal));
      let j = {};
      try { j = await r.json(); } catch (e) { /* no body */ }
      return { ok: r.ok, status: r.status, j };
    } catch (e) {
      return { ok: false, status: 0, j: { err: ac && ac.signal.aborted ? "No answer from JumpBox (timed out)." : "JumpBox is not reachable." } };
    } finally {
      if (t) clearTimeout(t);
    }
  };

  const jbw = window.jbw = Object.assign(window.jbw || {}, {   // home.js, loaded first, has put deviceView here
    pages: {},
    page: (id, render) => { jbw.pages[id] = render; },
    refreshNav: () => loadModules(true),
    modules: () => modules,
    status: () => status,
    on: (name, fn) => {
      (listeners[name] = listeners[name] || []).push(fn);
      if (es) es.addEventListener(name, fn);
      return () => { listeners[name] = listeners[name].filter((f) => f !== fn); if (es) es.removeEventListener(name, fn); };
    },
    h, api,
    get: (path, signal) => fetch(path, { credentials: "same-origin", signal }),
    csrf: () => csrf,
    post: (path, obj, signal) => fetch(path, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-JBW-CSRF": csrf || "" },
      body: JSON.stringify(obj || {}),
      signal,
    }),
  });

  // ---------------------------------------------------------------- UI kit ----
  const NS = "http://www.w3.org/2000/svg";
  const GEAR = "M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z";
  const ICONS = {
    back: [["path", { d: "M15 18l-6-6 6-6" }]],
    gear: [["circle", { cx: 12, cy: 12, r: 3 }], ["path", { d: GEAR }]],
    sliders: [["path", { d: "M4 6h16M4 12h16M4 18h16" }], ["circle", { cx: 9, cy: 6, r: 2, class: "knob" }],
              ["circle", { cx: 15, cy: 12, r: 2, class: "knob" }], ["circle", { cx: 7, cy: 18, r: 2, class: "knob" }]],
    refresh: [["path", { d: "M21 12a9 9 0 1 1-3-6.7L21 8M21 3v5h-5" }]],
    home: [["path", { d: "M3 11l9-8 9 8v9a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z" }]],
    mesh: [["circle", { cx: 5, cy: 12, r: 2 }], ["circle", { cx: 19, cy: 6, r: 2 }], ["circle", { cx: 19, cy: 18, r: 2 }], ["path", { d: "M7 11l10-4M7 13l10 4" }]],
    camera: [["path", { d: "M23 7l-7 5 7 5V7z" }], ["rect", { x: 1, y: 5, width: 15, height: 14, rx: 2 }]],
    talk: [["path", { d: "M22 16.9v3a2 2 0 0 1-2.2 2 19.8 19.8 0 0 1-8.6-3.1 19.5 19.5 0 0 1-6-6A19.8 19.8 0 0 1 2.1 4.2 2 2 0 0 1 4.1 2h3a2 2 0 0 1 2 1.7c.1 1 .4 1.9.7 2.8a2 2 0 0 1-.5 2.1L8 9.9a16 16 0 0 0 6 6l1.3-1.3a2 2 0 0 1 2.1-.4c.9.3 1.8.6 2.8.7a2 2 0 0 1 1.7 2z" }]],
    more: [["circle", { cx: 5, cy: 12, r: 1.5 }], ["circle", { cx: 12, cy: 12, r: 1.5 }], ["circle", { cx: 19, cy: 12, r: 1.5 }]],
    check: [["path", { d: "M20 6L9 17l-5-5" }]],
    x: [["path", { d: "M18 6L6 18M6 6l12 12" }]],
    term: [["path", { d: "M4 17l6-5-6-5M12 19h8" }]],
    chev: [["path", { d: "M9 18l6-6-6-6" }]],
    link: [["path", { d: "M10 13a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-1 1M14 11a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l1-1" }]],
    // I/O: the nav's plug and the port cards' glyphs
    plug: [["path", { d: "M9 2v6M15 2v6M6 8h12v3a6 6 0 0 1-12 0zM12 17v5" }]],
    usb: [["circle", { cx: 12, cy: 20, r: 2 }], ["path", { d: "M12 18V4M9 6l3-3 3 3M12 14l-5-3V8M12 12l5-3V6" }], ["rect", { x: 15.5, y: 4, width: 3, height: 2.5 }], ["circle", { cx: 7, cy: 7, r: 1.2 }]],
    eth: [["rect", { x: 4, y: 7, width: 16, height: 12, rx: 2 }], ["path", { d: "M8 7V4h8v3M8 12v3M11 12v3M14 12v3M17 12v3" }]],
    bolt: [["path", { d: "M13 2L4 14h7l-1 8 9-12h-7z" }]],
    chip: [["rect", { x: 6, y: 6, width: 12, height: 12, rx: 2 }], ["path", { d: "M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4" }]],
    monitor: [["rect", { x: 2, y: 4, width: 20, height: 13, rx: 2 }], ["path", { d: "M8 21h8M12 17v4" }]],
    audio: [["path", { d: "M3 14v-2a9 9 0 0 1 18 0v2" }], ["rect", { x: 3, y: 14, width: 4, height: 7, rx: 1.5 }], ["rect", { x: 17, y: 14, width: 4, height: 7, rx: 1.5 }]],
    card: [["path", { d: "M7 2h9l4 4v15a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1zM10 6v3M13 6v3M16 7v2" }]],
    // Files: the list's type glyphs
    folder: [["path", { d: "M3 6a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" }]],
    file: [["path", { d: "M14 3H6a1 1 0 0 0-1 1v16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8zM14 3v5h5" }]],
    doc: [["path", { d: "M14 3H6a1 1 0 0 0-1 1v16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8zM14 3v5h5M8 13h8M8 17h6" }]],
    image: [["rect", { x: 3, y: 3, width: 18, height: 18, rx: 2 }], ["circle", { cx: 8.5, cy: 8.5, r: 1.5 }], ["path", { d: "M21 15l-5-5L5 21" }]],
    box: [["path", { d: "M21 8l-9-5-9 5 9 5zM3 8v8l9 5 9-5V8M12 13v8" }]],
    shield: [["path", { d: "M12 3l8 3v6c0 4.5-3.4 8.3-8 9-4.6-.7-8-4.5-8-9V6z" }], ["path", { d: "M8.5 12l2.5 2.5 4.5-5" }]],
  };
  const icon = (name) => {
    const s = document.createElementNS(NS, "svg");
    for (const [k, v] of Object.entries({ viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "1.8",
      "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true", class: "ico" })) s.setAttribute(k, v);
    for (const [tag, a] of ICONS[name] || []) {
      const c = document.createElementNS(NS, tag);
      for (const k in a) c.setAttribute(k, a[k]);
      s.append(c);
    }
    return s;
  };
  const TONES = ["ok", "warn", "bad", "live", "idle"];
  const tone = (el, t) => { for (const x of TONES) el.classList.toggle(x, x === t); return el; };
  const errText = (r) => {
    const j = (r && r.j) || {};
    return j.hint ? j.hint + " (" + (j.err || "") + ")" : j.err || j.error || (r && r.status ? "Failed (" + r.status + ")" : "Failed");
  };

  const ui = jbw.ui = {
    icon, tone, errText,
    btn: (text, cls, onclick) => h("button", Object.assign({ type: "button", text, class: cls || "" }, onclick ? { onclick } : {})),
    iconBtn: (name, label, onclick) => {
      const b = h("button", Object.assign({ type: "button", class: "icon", "aria-label": label, title: label }, onclick ? { onclick } : {}));
      b.append(icon(name));
      return b;
    },
    pill: (text, t) => tone(h("span", { class: "pill", text }), t),
    card: (title, ...kids) => h("section", { class: "card" }, title ? (typeof title === "string" ? h("h2", { text: title }) : title) : null, ...kids),
    section: (title, ...kids) => h("section", { class: "sect" }, title ? h("h2", { text: title }) : null, ...kids),
    cols: (...kids) => h("div", { class: "cols" }, ...kids),
    // tile(label, value, sub, subTone); .set(value, sub, subTone) updates it in place
    tile: (label, value, sub, t) => {
      const v = h("div", { class: "v", text: value == null ? "—" : String(value) }), s = h("div", { class: "s" });
      const el = h("div", { class: "tile" }, h("div", { class: "k", text: label }), v, s);
      el.set = (val, sb, st) => { v.textContent = val == null ? "—" : String(val); s.textContent = sb || ""; s.hidden = !sb; tone(s, st); };
      el.set(value, sub, t);
      return el;
    },
    tiles: (...t) => h("div", { class: "tiles" }, ...t),
    // header of a page: back (to Home), title, subtitle (.sub, settable), action buttons
    head: ({ title, sub, back = "#", acts = [], tag }) => {
      const s = h("div", { class: "sub", text: sub || "" });
      const a = h("a", { href: back, class: "icon", "aria-label": "Back" });
      a.append(icon("back"));
      const t = h("h1", { text: title }, tag);
      const el = h("header", { class: "ph" }, a, h("div", { class: "titles" }, t, s), h("div", { class: "acts" }, ...acts));
      el.sub = s;
      el.h1 = t;
      return el;
    },
    // status bar: dot + text (pass your own element, e.g. a role=status <p>) + actions; .tone(t) colours it
    bar: (text, ...acts) => {
      const dot = h("span", { class: "dot", "aria-hidden": "true" });
      if (typeof text === "string") text = h("p", { text, role: "status" });
      text.classList.add("txt");
      const el = h("div", { class: "bar" }, dot, text, h("div", { class: "btns acts" }, ...acts));
      el.text = text;
      el.tone = (t) => { tone(el, t); tone(dot, t); return el; };
      return el;
    },
    field: (label, input, hint) => {
      if (!input.id) input.id = "f" + Math.random().toString(36).slice(2, 9);
      if (input.type === "checkbox") return h("div", { class: "check" }, input, h("label", { for: input.id, text: label }));
      return h("div", { class: "field" }, h("label", { for: input.id, text: label }), input, hint ? h("p", { class: "note", text: hint }) : null);
    },
    // a list row: title, sub text, end text; a link when href is given
    // the "Private" chip beside a private add-on module's title (m.private from /api/modules), else null
    privTag: (m) => (m && m.private ? h("span", { class: "tag-private", text: "Private" }) : null),
    li: ({ title, sub, end, href, onclick, tag }) => {
      const kids = [h("span", { class: "grow" }, h("span", { class: "t", text: title }, tag), sub ? h("span", { class: "s muted", text: sub }) : null),
        end ? (typeof end === "string" ? h("span", { class: "end", text: end }) : end) : null];
      if (href) return h("a", { class: "li", href }, ...kids);
      if (onclick) { const b = h("button", { type: "button", class: "li quiet", onclick }, ...kids); return b; }
      return h("div", { class: "li" }, ...kids);
    },
    list: (...rows) => h("div", { class: "list" }, ...rows),
    // a table in a scrolling box; rows are arrays of text or elements
    table: (cols, rows) => {
      const body = h("tbody");
      const el = h("div", { class: "tbl" }, h("table", {}, h("thead", {}, h("tr", {}, ...cols.map((c) => h("th", { text: c })))), body));
      el.body = body;
      el.rows = (rs) => {
        body.replaceChildren(...rs.map((r) => h("tr", {}, ...r.map((c) => (c && typeof c === "object" ? h("td", {}, c) : h("td", { text: c == null ? "—" : String(c) }))))));
        if (!rs.length) body.append(h("tr", {}, h("td", { colspan: String(cols.length), class: "muted", text: "None" })));
      };
      el.rows(rows || []);
      return el;
    },
    // busy look: disabled, spinner, the busy label; off puts the label back
    busy: (btn, on, label) => {
      if (on) {
        btn.disabled = true;
        btn.setAttribute("aria-busy", "true");
        btn.classList.add("busy");
        if (label && !btn.classList.contains("icon")) {   // an icon button keeps its icon: the spinner is enough
          if (!btn._kids) btn._kids = Array.from(btn.childNodes || btn.children);
          btn.textContent = label;
        }
      } else {
        btn.disabled = false;
        btn.removeAttribute("aria-busy");
        btn.classList.remove("busy");
        if (btn._kids) btn.replaceChildren(...btn._kids);
        btn._kids = null;
      }
    },
    // Every action goes through here: optional confirm, busy button, then a toast on success or an inline error.
    // fn returns {ok, status, j} (jbw.api's shape) or anything else for success; a throw is a failure.
    // o: busy (label or fn), done (text or fn(r) -> text, none: no toast), confirm (text, or fn -> text or nothing: no
    //    question), ok/danger (confirm button), form (bind to its submit instead of the button's click), err (element to
    //    put the error after). A success whose j.fw_err says jumpboxd's firewall didn't follow shows that inline.
    action: (btn, fn, o = {}) => {
      const run = async (ev) => {
        if (ev && ev.preventDefault && o.form) ev.preventDefault();
        if (btn.disabled) return null;
        const ask = typeof o.confirm === "function" ? o.confirm() : o.confirm;
        if (ask && !(await ui.confirm(ask, { ok: o.ok, danger: o.danger }))) return null;
        clearErr(btn);
        ui.busy(btn, true, typeof o.busy === "function" ? o.busy() : o.busy || "Working…");
        let r;
        try { r = await fn(ev); } catch (e) { r = { ok: false, j: { err: (e && e.message) || String(e) } }; }
        ui.busy(btn, false);
        if (r && r.ok === false) showErr(btn, errText(r), o.err);
        else if (r && r.j && r.j.fw_err) showErr(btn, r.j.fw_err, o.err);
        else {
          const d = typeof o.done === "function" ? o.done(r) : o.done;
          if (d) ui.toast(d, "ok");
        }
        return r;
      };
      if (o.form) o.form.addEventListener("submit", run);
      else btn.addEventListener("click", run);
      return run;
    },
    toast: (text, t = "ok") => {
      let box = $("toasts");
      if (!box) document.body.append(box = h("div", { id: "toasts", class: "toasts", role: "status", "aria-live": "polite" }));
      const el = h("div", { class: "toast " + t }, icon(t === "bad" ? "x" : "check"), h("span", { text }));
      box.append(el);
      setTimeout(() => el.remove(), t === "bad" ? 6000 : 3000);
      return el;
    },
    // a modal sheet (bottom sheet on phones); returns the <dialog>, .close() shuts it
    sheet: (title, ...kids) => {
      const x = ui.iconBtn("x", "Close");
      const d = h("dialog", { class: "sheet", "aria-label": title },
        h("div", { class: "sheet-head" }, h("h2", { text: title }), x), h("div", { class: "sheet-body" }, ...kids));
      x.addEventListener("click", () => d.close());
      d.addEventListener("click", (e) => { if (e.target === d) d.close(); });   // a tap on the backdrop
      d.addEventListener("close", () => d.remove());
      document.body.append(d);
      if (d.showModal) d.showModal(); else d.setAttribute("open", "");
      return d;
    },
    confirm: (text, o = {}) => new Promise((res) => {
      let yes = false;
      const ok = ui.btn(o.ok || "Confirm", o.danger ? "danger" : "primary"), no = ui.btn("Cancel");
      const d = h("dialog", { class: "confirm", role: "alertdialog", "aria-label": o.title || "Confirm" }, h("p", { text }), h("div", { class: "btns" }, no, ok));
      ok.addEventListener("click", () => { yes = true; d.close(); });
      no.addEventListener("click", () => d.close());
      d.addEventListener("close", () => { d.remove(); res(yes); });
      document.body.append(d);
      if (d.showModal) d.showModal(); else d.setAttribute("open", "");
      no.focus();
    }),
    // a module's settings, drawn from the server's definitions (/api/m/<id>/settings); only changed values are sent
    settingsForm: (mid, o = {}) => {
      const form = h("form", { class: "form" });
      const save = h("button", { type: "submit", class: "primary", text: "Save settings" });
      let inputs = {};
      async function load() {
        const r = await api("/api/m/" + mid + "/settings");
        form.textContent = "";
        if (!r.ok) { form.append(h("p", { class: "err", text: r.status === 404 ? "This module is off." : errText(r) })); return; }
        if (o.onLoad) o.onLoad(r.j.values);
        inputs = {};
        for (const [k, d] of Object.entries(r.j.defs)) {
          const v = r.j.values[k];
          let el;
          if (d.type === "choice") {
            el = h("select", {}, ...d.choices.map((c) => h("option", { value: c, text: c })));
            el.value = v;
          } else if (d.type === "bool") {
            el = h("input", { type: "checkbox" });
            el.checked = v === true || v === "1";
          } else if (d.type === "int") {
            el = h("input", { type: "number", min: d.min, max: d.max, inputmode: "numeric" });
            el.value = v == null ? "" : v;
          } else {
            el = h("input", { type: k === "psk" ? "password" : "text", maxlength: "64", autocomplete: "off" });
            el.value = v == null ? "" : v;
          }
          el.id = "set-" + mid + "-" + k;
          const cur = () => (d.type === "bool" ? el.checked : d.type === "int" ? Number(el.value) : el.value);
          inputs[k] = [cur, cur()];
          form.append(ui.field(d.label + (d.type === "int" ? " (" + d.min + "-" + d.max + ")" : ""), el));
          if (el.type === "password") form.append(ui.btn("Show / hide", "", () => { el.type = el.type === "password" ? "text" : "password"; }));
        }
        form.append(save);
      }
      ui.action(save, async () => {
        const out = {};
        for (const [k, [cur, was]] of Object.entries(inputs)) if (cur() !== was) out[k] = cur();
        if (!Object.keys(out).length) return { ok: true, nothing: true };
        const r = await api("/api/m/" + mid + "/settings", out);
        if (r.ok) { await load(); if (o.onSaved) o.onSaved(out); }
        return r;
      }, { form, busy: "Saving…", done: (r) => (r.nothing ? "Nothing changed" : "Saved") });
      load();
      return form;
    },
    settingsSheet: (mid, title, o) => ui.sheet((title || mid) + " settings", ui.settingsForm(mid, o)),
    themeSheet: () => openThemeSheet(),
    // cp0's audio output (PipeWire's default, through the intercom's audio helper): the call, Listen's tones and the
    // soundboard all play there. A card; .reload() reads the list again (a Bluetooth speaker just connected).
    audioOut: () => {
      const sel = h("select", { "aria-label": "Audio output" }), note = h("p", { class: "note" });
      const label = (n) => (/^bluez_/.test(n) ? "Bluetooth " : /usb/i.test(n) ? "USB " : /hdmi/i.test(n) ? "HDMI " : "Speaker ") + "· " + n;
      async function load() {
        const r = await api("/api/m/intercom/sinks", {});
        sel.disabled = !r.ok;
        if (!r.ok) { note.textContent = r.status === 404 ? "Turn the Intercom module on (Power) to pick the output." : errText(r); return; }
        sel.replaceChildren(...r.j.sinks.map((n) => h("option", { value: n, text: label(n) })));
        sel.value = r.j.default;
        note.textContent = "Where cp0 plays the intercom, the Listen chime and the soundboard.";
      }
      sel.addEventListener("change", async () => {
        const r = await api("/api/m/intercom/sink", { name: sel.value });
        if (r.ok) ui.toast("Audio output: " + label(sel.value)); else { ui.toast(errText(r), "bad"); load(); }
      });
      const card = ui.card("Audio output", ui.field("Plays on", sel), note);
      card.reload = load;
      load();
      return card;
    },
  };

  // ---- Theme, Accent & Density (persisted in localStorage, CSP-safe via data-* attrs) ----
  const THEME_KEY = "jbw_theme";
  const THEMES = [
    { id: "dark", label: "Dark Field", sub: "Default low-glare slate" },
    { id: "oled", label: "OLED Black", sub: "Pure black · saves battery" },
    { id: "daylight", label: "Daylight", sub: "High-contrast outdoor sun" },
    { id: "night", label: "Night Vision", sub: "Warm amber · low blue light" },
    { id: "slate", label: "Industrial Slate", sub: "Softer control-room dark" },
  ];
  const ACCENTS = [
    { id: "blue", label: "Blue" },
    { id: "cyan", label: "Cyan" },
    { id: "emerald", label: "Green" },
    { id: "amber", label: "Amber" },
    { id: "violet", label: "Violet" },
    { id: "red", label: "Red" },
  ];
  const DENSITIES = [
    { id: "compact", label: "Compact", sub: "More rows on screen" },
    { id: "normal", label: "Standard", sub: "Balanced thumb targets" },
    { id: "large", label: "Large / Gloves", sub: "Bigger text & buttons" },
  ];
  function loadTheme() {
    try {
      const raw = typeof localStorage !== "undefined" && localStorage.getItem(THEME_KEY);
      if (raw) {
        const o = JSON.parse(raw);
        if (o && typeof o === "object") return { theme: o.theme || "dark", accent: o.accent || "blue", density: o.density || "normal" };
      }
    } catch (e) { /* ignore */ }
    return { theme: "dark", accent: "blue", density: "normal" };
  }
  function applyTheme(t) {
    const root = document.documentElement;
    if (!root || !root.setAttribute) return;
    if (t.theme && t.theme !== "dark") root.setAttribute("data-theme", t.theme); else root.removeAttribute("data-theme");
    if (t.accent && t.accent !== "blue") root.setAttribute("data-accent", t.accent); else root.removeAttribute("data-accent");
    if (t.density && t.density !== "normal") root.setAttribute("data-density", t.density); else root.removeAttribute("data-density");
  }
  function saveTheme(t) {
    applyTheme(t);
    try { if (typeof localStorage !== "undefined") localStorage.setItem(THEME_KEY, JSON.stringify(t)); } catch (e) { /* ignore */ }
  }
  function openThemeSheet() {
    let cur = loadTheme();
    const wrap = h("div", { class: "sect" });
    function draw() {
      const tGrid = h("div", { class: "theme-grid" }, ...THEMES.map((x) => {
        const b = h("button", { type: "button", class: "theme-opt", "aria-pressed": String(cur.theme === x.id),
          onclick: () => { cur.theme = x.id; saveTheme(cur); draw(); ui.toast("Theme: " + x.label, "ok"); } },
          h("span", { text: x.label }), h("span", { class: "s", text: x.sub }));
        return b;
      }));
      const aRow = h("div", { class: "accent-row" }, ...ACCENTS.map((x) =>
        h("button", { type: "button", class: "accent-opt", "aria-pressed": String(cur.accent === x.id),
          onclick: () => { cur.accent = x.id; saveTheme(cur); draw(); } },
          h("span", { class: "sw sw-" + x.id, "aria-hidden": "true" }), h("span", { text: x.label }))
      ));
      const dGrid = h("div", { class: "theme-grid" }, ...DENSITIES.map((x) =>
        h("button", { type: "button", class: "theme-opt", "aria-pressed": String(cur.density === x.id),
          onclick: () => { cur.density = x.id; saveTheme(cur); draw(); } },
          h("span", { text: x.label }), h("span", { class: "s", text: x.sub }))
      ));
      const rst = ui.btn("Reset defaults", "", () => { cur = { theme: "dark", accent: "blue", density: "normal" }; saveTheme(cur); draw(); ui.toast("Theme reset", "ok"); });
      wrap.replaceChildren(
        h("p", { class: "note", text: "Saved on this browser. Daylight boosts outdoor readability; OLED & Night Vision cut glare." }),
        h("h3", { text: "Color theme" }), tGrid,
        h("h3", { text: "Accent color" }), aRow,
        h("h3", { text: "Display density" }), dGrid,
        h("div", { class: "btns" }, rst));
    }
    draw();
    return ui.sheet("Appearance & Theme", wrap);
  }
  applyTheme(loadTheme());
  function clearErr(btn) { if (btn._err) { btn._err.remove(); btn._err = null; } }
  function showErr(btn, text, at) {
    const e = btn._err = h("p", { class: "err", role: "alert", text });
    const p = btn.parentNode;
    const anchor = at || (p && /\b(btns|row|acts)\b/.test(p.className || "") ? p : p ? btn : null);
    if (anchor) anchor.after(e); else ui.toast(text, "bad");
  }

  // ---------------------------------------------------------------- shell ----
  const CORE = ["sched", "log", "power", "system", "files", "firewall", "bluetooth", "ble", "devctl"];   // static/<id>.js
  const BUILTIN = ["home", "more"];   // in this file (Home's cp0 drawing: static/home.js; links: static/mod/links.js, the links module)
  const routeId = () => {
    const m = location.hash.match(/^#(?:m\/([a-z0-9_-]+)|(power|sched|log|system|files|firewall|bluetooth|ble|more|links))$/);
    return m ? m[1] || m[2] : "home";
  };
  // five tabs (each about 78 px wide at 390 px); Home's cp0 drawing replaced the I/O tab in 0.5.9; everything else is in More
  const NAV = [
    { id: "home", href: "#", label: "Home", icon: "home", order: 0 },
    { id: "onsite", href: "#m/onsite", label: "OnSite", icon: "camera", anyMod: ["camera", "intercom"], order: 20 },
    { id: "links", href: "#links", label: "Links", icon: "link", order: 30 },
    { id: "more", href: "#more", label: "More", icon: "more", order: 90 },
  ];
  // plus a tab for each module that declares ui.nav (an add-on's), placed by its order
  const navItems = () => [...NAV, ...modules.filter((m) => m.ui && m.ui.nav).map((m) => ({ id: m.id, href: "#m/" + m.id, mod: 1,
    label: m.ui.nav.label || m.title, icon: m.ui.nav.icon, order: m.ui.nav.order == null ? 50 : m.ui.nav.order, private: m.private }))]
    .sort((a, b) => a.order - b.order);
  const enabled = (id) => modules.some((m) => m.id === id && m.enabled);
  // the battery saver stopped it: still listed (it comes back by itself), never silently gone
  const isPaused = (m) => !m.enabled && (m.status || {}).state === "paused";
  const paused = (id) => modules.some((m) => m.id === id && isPaused(m));
  const PAUSED_WHY = "Paused by the battery saver";
  const shownMod = (id) => enabled(id) || paused(id);
  const navShown = (n) => (n.mod ? shownMod(n.id) : n.anyMod ? n.anyMod.some(shownMod) : true);

  function show(view) {
    $("login").hidden = view !== "login";
    $("page").hidden = $("nav").hidden = view !== "app";
    $("top").hidden = view !== "app" || routeId() !== "home";
  }

  function renderNav() {
    const id = routeId(), nav = $("nav");
    const items = navItems();
    const inNav = items.some((n) => (n.id === id || (n.anyMod && n.anyMod.includes(id))) && navShown(n));
    nav.textContent = "";
    for (const n of items) {
      if (!navShown(n)) continue;
      const a = h("a", { href: n.href }, icon(n.icon), n.label, ui.privTag(n));
      if (n.id === id || (n.anyMod && n.anyMod.includes(id)) || (n.id === "more" && !inNav)) a.setAttribute("aria-current", "page");
      nav.append(a);
    }
  }

  const loadPage = (id) => (jbw.pages[id] || BUILTIN.includes(id) ? Promise.resolve() : new Promise((ok) => {
    const sc = document.createElement("script");
    const m = modules.find((x) => x.id === id);   // a module may name its own page script (an add-on's static/private/)
    sc.src = CORE.includes(id) ? "/static/" + id + ".js" : "/static/" + ((m && m.ui && m.ui.script) || "mod/" + id + ".js");
    sc.onload = sc.onerror = ok;
    document.head.append(sc);
  }));
  // Draws page id into el and returns its cleanup. A module the battery saver paused gets why and Resume anyway instead
  // (its page would only get errors); pane: a part of a combined page (OnSite, Remote, System), where an off module
  // gets one line, not a whole "Not available" page.
  function renderPage(id, el, pane) {
    const pm = modules.find((m) => m.id === id && isPaused(m));
    if (pm) {
      const resume = ui.btn("Resume anyway", "primary");
      ui.action(resume, async () => {   // until the saver next changes; the server logs it
        const r = await api("/api/power/resume", { id: pm.id });
        if (r.ok) { await loadModules(true); route(); }
        return r;
      }, { confirm: "Run " + pm.title + " anyway? It uses more battery. The battery saver stays on, and " + pm.title
        + " stops again the next time the saver switches on.", ok: "Resume", busy: "Starting…", done: pm.title + " resumed" });
      el.append(pane ? h("h2", { text: pm.title + ": " + PAUSED_WHY }) : ui.head({ title: pm.title, sub: PAUSED_WHY, tag: ui.privTag(pm) }), ui.card("",
        h("p", { text: PAUSED_WHY + ": the battery is low, so cp0 stopped it to save power." }),
        h("p", { class: "muted", text: "It comes back by itself when cp0 charges or the battery recovers. Need it now? Resume anyway, or switch the battery saver off under Power." }),
        h("div", { class: "btns" }, resume),
        ui.list(ui.li({ title: "Power", sub: BLURB.power, href: "#power", end: icon("chev") }))));
      return null;
    }
    const known = !pane || CORE.includes(id) || enabled(id);   // a combined page mounts modules that may be off
    if (jbw.pages[id] && known) return jbw.pages[id](el) || null;
    const m = modules.find((x) => x.id === id);
    if (pane) el.append(ui.card("", h("p", { class: "muted", text: (m ? m.title : id) + " is off. Turn it on under Power." })));
    else el.append(ui.head({ title: "Not available" }), ui.card("", h("p", { text: "This module is off or not available. Turn it on under Power." })));
    return null;
  }
  // a page inside another page's pane: loads it, draws it there (its own header stays, without the Back link)
  jbw.mount = async (id, el) => {
    await loadPage(id);
    el.textContent = "";
    el.classList.add("pane");
    return renderPage(id, el, true);
  };

  async function route() {
    // the I/O page is Home now: #io and #io/<port> open Home with that port picked
    const io = location.hash.match(/^#io(?:\/([a-z0-9]+))?$/);
    if (io) {
      jbw.homePick = io[1] || "eth";
      if (window.history && history.replaceState) history.replaceState(null, "", "#"); else location.hash = "#";
    }
    const id = routeId();
    renderNav();
    show("app");
    const el = $("page");
    if (el.cleanup) { el.cleanup(); el.cleanup = null; }
    el.textContent = "";
    await loadPage(id);
    if (routeId() !== id) return;
    el.cleanup = renderPage(id, el, false);
    if (window.scrollTo) window.scrollTo(0, 0);
  }
  addEventListener("hashchange", route);

  // navOnly: after a module is switched on/off, refresh the nav without re-rendering the open page
  async function loadModules(navOnly) {
    const r = await api("/api/modules");
    if (r.ok && Array.isArray(r.j)) modules = r.j;   // offline: nav keeps the last list
    if (navOnly) renderNav(); else await route();
  }

  const setBattery = (pct) => { if (typeof pct === "number") $("battery").textContent = Math.round(pct) + "%"; };
  // ---- one vocabulary for how cp0 is connected (header, Home, JumpBox page; .superpowers/wording-inventory.md) ----
  // Wi-Fi: the network cp0 joined. Hotspot: cp0's own network. JumpBox: hotspot + sharing. Tailscale: tailscaled's real
  // state (status.net, jbweb/netstate.py), never jumpboxd's tailscale= (the "VLANs over Tailscale" setting).
  const LINK = { tailscale: "Tailscale", hotspot: "hotspot", wifi: "Wi-Fi (LAN)", eth: "Ethernet", bluetooth: "Bluetooth", other: "USB" };
  const TS_WORD = { connected: "Connected", starting: "Starting", login: "Needs login", stopped: "Stopped", failed: "Not connecting",
    missing: "Not installed", unknown: "Checking…" };
  const words = {
    // how this browser reaches cp0: jbweb says (/api/status "you": the socket's interface -> zone), else a guess by host name
    via: (st) => {
      const y = (st || status).you, host = location.hostname;
      const z = y ? (y.name === "this device" ? "cp0" : y.zone) : host.endsWith(".ts.net") ? "tailscale" : host === "127.0.0.1" || host === "localhost" ? "cp0" : null;
      return z === "cp0" ? "on cp0" : LINK[z] ? "via " + LINK[z] : y && y.name ? "via " + y.name : null;
    },
    wifiUp: (n) => !!(n && n.wifi && n.wifi.state === "up"),
    wifi: (n) => !n || !n.wifi ? "—" : n.wifi.state === "up" ? n.wifi.ssid || "Joined" : n.wifi.state === "connecting" ? "Joining…" : "Not joined",
    ts: (n) => (n && n.ts ? TS_WORD[n.ts.state] || "—" : "—"),
    tsOn: (n) => !!(n && n.ts && n.ts.state === "connected"),
    // cp0's own internet, measured whenever it has Wi-Fi or Ethernet; "" with no link to measure over
    internet: (n, linked) => (!n ? "" : n.internet === true ? "internet ok" : n.internet === false ? "no internet" : linked ? "checking" : ""),
    // the JumpBox mode (Home's card; the JumpBox page spells out what each mode gives clients)
    mode: (s) => (s.ap === 1 ? (s.routing ? "On" : "Hotspot only") : "Off"),
    // what still works with the JumpBox off: "cp0 is still on Wi-Fi Home and Tailscale."
    still: (s) => {
      const n = s.net, on = [words.wifiUp(n) ? "Wi-Fi " + (n.wifi.ssid || "") : s.eth && s.eth.up ? "Ethernet" : null, words.tsOn(n) ? "Tailscale" : null].filter(Boolean);
      return on.length ? "cp0 is still on " + on.join(" and ") + "." : "";
    },
    // jumpboxd keeps its last auto-off notice in err=: history, not a fault
    autoOff: (err) => {
      const m = /^no clients for (\d+) min: (hotspot|everything) off$/.exec(err || "");
      return m ? "Turned itself off: no clients for " + m[1] + " min" + (m[2] === "hotspot" ? " (VLANs stay reachable over Tailscale)" : "") + "." : null;
    },
    // jumpboxd's internet= and uplink=: what hotspot clients get (only tracked while the JumpBox is on)
    sharing: (s) => (s.ap !== 1 || !s.routing ? "No internet for clients"
      : s.uplink === "wired" || s.uplink === "wifi" ? (s.uplink === "wired" ? "Ethernet" : "Wi-Fi") + (s.internet ? ": sharing its internet" : ": no internet to share")
        : "No internet to share"),
  };
  jbw.words = words;
  const via = () => words.via();

  function renderHeader(s) {
    status = Object.assign({}, status, s);
    $("dev").textContent = status.host || "JumpBox";
    // the real primary link, then the hotspot only while it is on
    const n = status.net;
    $("devsub").textContent = [words.wifiUp(n) ? "Wi-Fi " + (n.wifi.ssid || "") : status.eth && status.eth.up ? "Ethernet" : n && n.wifi ? "no Wi-Fi" : null,
      status.service !== "up" ? "jumpboxd " + (status.service || "down") : status.ap === 1 ? "hotspot " + (status.ssid || "on") : null].filter(Boolean).join(" · ");
    const v = $("via"), w = via();
    v.textContent = w || "";
    v.title = w && status.you && status.you.addr ? "You're connected " + w + " (" + status.you.addr + ")" : "";
    v.hidden = !w;
    tone(v, w === "via Tailscale" ? "ok" : "idle");
    setBattery(status.battery);
    if (status.power) $("battery").title = status.power.text;   // plugged in / on battery (devctl.py)
    setShield(status.fw);
  }
  // the header shield: green protected, amber something open for a while, red no guard (jbweb/firewall.py's badge)
  const SHIELD = { ok: ["ok", "protected"], temp: ["warn", "something is open for a while"], off: ["bad", "the guard is not loaded"],
    armed: ["bad", "a change will undo itself unless you confirm"],
    unknown: ["idle", "state unknown"] };
  function setShield(b) {
    const s = $("fw"), x = SHIELD[b];
    if (!s) return;
    s.hidden = !x;
    if (!x) return;
    tone(s, x[0]);
    s.setAttribute("aria-label", "Firewall: " + x[1]);
    s.title = "Firewall: " + x[1];
  }
  const FW_WORD = { ok: "Protected", temp: "Open for a while", off: "No guard", armed: "Confirm!", unknown: "Unknown" };
  jbw.setShield = (b) => { status.fw = b; setShield(b); };

  function connectEvents() {
    if (es) es.close();
    es = new EventSource("/api/events");
    es.onopen = () => { backoff = 1000; };
    // the JumpBox module's status is a superset of /api/status; health samples carry the battery
    es.addEventListener("jumpbox", (e) => renderHeader(JSON.parse(e.data)));
    es.addEventListener("health", (e) => setBattery(JSON.parse(e.data).battery_pct));
    es.addEventListener("firewall", (e) => jbw.setShield(JSON.parse(e.data).badge));
    for (const name in listeners) for (const fn of listeners[name]) es.addEventListener(name, fn);
    es.onerror = () => {
      // take over reconnecting so a 401/503 does not end the stream for good
      es.close();
      es = null;
      setTimeout(start, backoff);
      backoff = Math.min(backoff * 2, 60000);
    };
  }

  async function start() {
    let r;
    try {
      r = await fetch("/api/status", { credentials: "same-origin" });
    } catch (e) {
      setTimeout(start, backoff);
      backoff = Math.min(backoff * 2, 60000);
      return;
    }
    if (r.status === 401) {
      csrf = null;
      show("login");
      try {  // say when the page came through Tailscale serve (cookie is then Secure)
        const p = await fetch("/api/ping", { credentials: "same-origin" });
        const ts = p.ok && (await p.json()).via === "tailscale";
        $("login-via").textContent = ts ? "via Tailscale" : "";
        $("login-via").hidden = !ts;
      } catch (e) { /* offline: no label */ }
      return;
    }
    if (r.ok) {
      const s = await r.json();
      // with the add-on installed the version reads "<v> private"
      if (s.version) { jbw.version = s.version + (s.edition === "private" ? " private" : ""); $("ver").textContent = "jbweb " + jbw.version; }
      renderHeader(s);
    }
    if (!csrf) {
      // after a reload the token is gone from memory: the server hands it back for the live session
      try {
        const s = await fetch("/api/session", { credentials: "same-origin" });
        if (s.ok) csrf = (await s.json()).csrf || null;
      } catch (e) { /* offline: later calls will fail visibly */ }
    }
    await loadModules();
    connectEvents();
  }

  // ------------------------------------------------------------ Home ----
  const BLURB = { camera: "Snapshots, live view, photos", intercom: "Call the site",
    onsite: "Camera, listen, talk & monitoring", remote: "Web Shell & Screen mirror", bluetooth: "Reach cp0 over Bluetooth; pair, connect, serial, audio",
    shell: "Terminal as pi", screen: "Mirror + remote keys", jumpbox: "Hotspot, clients, VLANs, ping/trace", reach: "Ping or trace",
    health: "Battery, temperature, charts, GPS", location: "GPS fix", maint: "Password, backup, updates",
    serial: "Serial console", usbip: "Share USB with your PC", files: "Pi's home, photos, USB drives", backups: "SFTP/FTP for radio config backups", subghz: "CC1101 Cap: spectrum, sensors, range, NFC",
    cyd: "CYD display: status, settings, firmware, Wi-Fi scan and monitor", nettools: "Find devices, port scan, TLS, DNS, whois, path",
    system: "Versions, configs, scripts, services", firewall: "What's open, what's blocked", power: "Battery saver, modules", sched: "Timed actions", log: "Jobs, alerts, log" };
  // Home's Quick Launch (picked in Customize, kept in this browser). mods: shown while one of these modules is on or
  // paused by the battery saver; no mods: a core page, always there. Modules no entry covers always get a tile.
  // A module that declares ui.quick (an add-on's) gets an entry first, in the defaults too.
  const QL_CORE = [
    { id: "onsite", title: "OnSite", href: "#m/onsite", mods: ["camera", "intercom"] },
    { id: "files", title: "Files", href: "#files" },
    { id: "firewall", title: "Firewall", href: "#firewall" },
    { id: "jumpbox", title: "JumpBox & Reach", mods: ["jumpbox"] },
    { id: "remote", title: "Remote Control", href: "#m/remote", mods: ["shell", "screen"] },
    { id: "serial", title: "Serial", mods: ["serial"] },
    { id: "usbip", title: "USB/IP", mods: ["usbip"] },
    { id: "backups", title: "Backups", mods: ["backups"] },
    { id: "health", title: "Health & GPS", mods: ["health"] },
    { id: "bluetooth", title: "Bluetooth", href: "#system", want: "system:bt" },
    { id: "log", title: "Jobs & Alerts", href: "#log" },
    { id: "system", title: "System & Power", href: "#system" },
    { id: "maint", title: "Maintenance", mods: ["maint"] },
  ];
  const quickMods = () => modules.filter((m) => m.ui && m.ui.quick).map((m) => ({ id: m.id, title: m.title, mods: [m.id], private: m.private }));
  const qlAll = () => [...quickMods(), ...QL_CORE];
  const qlDefault = () => [...quickMods().map((q) => q.id), "onsite", "files", "firewall", "jumpbox", "remote", "serial", "usbip", "backups", "health", "system"];
  const qlCovers = () => new Set(["reach", "location", ...qlAll().flatMap((x) => x.mods || [])]);   // reach, location: inside JumpBox, Health
  const getQL = () => {
    try {
      const x = JSON.parse(localStorage.getItem("jbw_ql") || "null");
      if (Array.isArray(x)) { const ok = x.filter((id) => qlAll().some((q) => q.id === id)); if (ok.length) return ok; }
    } catch (e) { /* no storage */ }
    return qlDefault();
  };
  const setQL = (ids) => { try { localStorage.setItem("jbw_ql", JSON.stringify(ids)); } catch (e) { /* no storage */ } };
  // a tool tile's badge: [text, tone] from the module's own status
  function badge(m) {
    const s = m.status || {};
    if (s.error) return ["Error", "bad"];
    if (s.state === "paused") return ["Paused (battery)", "warn"];
    if (Array.isArray(s.badge)) return s.badge;   // a module that says it itself (an add-on's)
    switch (m.id) {
      case "camera": return s.state === "live" ? ["Live", "live"] : s.state === "nocamera" ? ["No camera", "warn"] : s.state === "busy" ? ["In use", "warn"] : ["Idle", "idle"];
      case "intercom": return s.listen ? ["Listening", "live"] : s.state === "connected" ? ["In call", "live"] : s.state === "ringing_user" ? ["Ringing", "warn"] : s.state === "ringing_site" ? ["Calling", "warn"] : ["Idle", "idle"];
      case "shell": return s.sessions > 0 ? ["Open", "live"] : s.helper === false ? ["No helper", "warn"] : ["Closed", "idle"];
      case "screen": return s.viewers > 0 ? ["Watching", "live"] : ["Idle", "idle"];
      case "serial": return s.sessions > 0 ? ["Open", "live"] : ["Closed", "idle"];
      case "usbip": return (s.shared || []).length ? ["Shared", "live"] : ["Idle", "idle"];
      case "subghz": return s.tool ? ["Radio on", "live"] : s.powered ? ["Cap powered", "warn"] : ["Idle", "idle"];
      case "cyd": return !s.running ? ["Not running", "idle"] : s.busy && s.busy !== "none" ? [s.busy, "live"] : ["Ready", "ok"];
      case "nettools": return s.running ? ["Running", "live"] : ["Idle", "idle"];
      case "backups": return (s.ftp || {}).on ? ["FTP on", "live"] : s.password_set ? ["SFTP ready", "ok"] : ["No password", "warn"];
      case "jumpbox": return s.service !== "up" ? ["Down", "bad"] : s.ap === 1 ? ["On", "ok"] : ["Off", "idle"];
      default: return null;
    }
  }
  function blurb(m) {
    if (isPaused(m)) return PAUSED_WHY;
    return (m.status || {}).line || blurbOf(m);   // line: the module's own live words
  }
  const blurbOf = (m) => BLURB[m.id] || (m.ui && m.ui.blurb) || "";
  const toolTile = (m, b, sub) => h("a", { class: "tool", href: CORE.includes(m.id) ? "#" + m.id : "#m/" + m.id },
    h("div", { class: "head" }, h("span", { class: "t", text: m.title }, ui.privTag(m)), b ? ui.pill(b[0], b[1]) : null), h("div", { class: "s muted", text: sub }));

  jbw.page("home", (root) => {
    let dead = false, timer = null, want = null;
    // the interactive cp0 (static/home.js; it replaced the I/O page): how you're connected, the ports, the inspector
    const devBox = h("div", { class: "sect" });
    const dv = jbw.deviceView ? jbw.deviceView(devBox) : null;

    const big = h("div", { class: "big", text: "…" }), sub = h("div", { class: "s" });
    const hsBtn = ui.btn("Turn on", "primary");
    const jbOpen = h("a", { class: "btn quiet", href: "#m/jumpbox", text: "Open JumpBox ›" });
    ui.action(hsBtn, () => { want = status.ap !== 1; return api("/api/m/jumpbox/" + (want ? "on" : "off"), {}).then((r) => { refreshStatus(); return r; }); },
      { busy: () => (status.ap === 1 ? "Turning off…" : "Turning on…"), done: () => (want ? "Hotspot on" : "Hotspot off") });
    const tWifi = ui.tile("Wi-Fi"), tTs = ui.tile("Tailscale"), tEth = ui.tile("Ethernet");
    const hot = h("section", { class: "card" }, h("div", { class: "head" }, h("div", { class: "sect" }, h("div", { class: "k", text: "JumpBox" }), big, sub),
      h("div", { class: "btns" }, hsBtn, jbOpen)),
      h("div", { class: "tiles t3" }, tWifi, tTs, tEth));
    const liveBox = h("div", { class: "sect" }), liveNote = h("p", { class: "note" });
    const tools = h("div", { class: "tools" });
    const qlCfgBtn = ui.btn("Customize", "quiet", () => openQLSheet());
    const recent = h("div", { class: "card recent" });
    const updNote = h("a", { class: "notice", href: "#m/maint" });   // quiet: only while Maintenance has something to install
    updNote.hidden = true;

    function openQLSheet() {
      const cur = getQL();
      const boxes = qlAll().map((item) => {
        const cb = h("input", { type: "checkbox" }); cb.checked = cur.includes(item.id);
        return { id: item.id, cb, el: h("label", { class: "check" }, cb, " " + item.title + " — " + item.sub) };
      });
      const saveBtn = ui.btn("Save Quick Launch", "primary", () => {
        const picked = boxes.filter((b) => b.cb.checked).map((b) => b.id);
        setQL(picked.length ? picked : qlDefault());
        dlg.close();
        refresh();
        ui.toast("Quick Launch updated");
      });
      const resetBtn = ui.btn("Reset defaults", "", () => { setQL(qlDefault()); dlg.close(); refresh(); ui.toast("Quick Launch reset"); });
      const dlg = ui.sheet("Customize Quick Launch", h("div", { class: "form" }, ...boxes.map((b) => b.el), h("div", { class: "btns" }, saveBtn, resetBtn)));
    }

    function renderHot() {
      const s = status, up = s.service === "up", n = s.net, e = s.eth;
      hsBtn.hidden = !up || !enabled("jumpbox");
      if (!up) { big.textContent = "Not running"; sub.textContent = s.text || s.err || "jumpboxd is not running"; }
      else if (s.ap === 1) {
        big.textContent = words.mode(s) + " · " + (s.clients || 0) + (s.clients === 1 ? " client" : " clients");
        sub.textContent = words.sharing(s) + (s.channel ? " · channel " + s.channel : "");
      } else { big.textContent = "Off"; sub.textContent = ["Hotspot off.", words.still(s), words.autoOff(s.err)].filter(Boolean).join(" "); }
      if (!hsBtn.disabled) { hsBtn.textContent = s.ap === 1 ? "Turn off" : "Turn on"; hsBtn.className = s.ap === 1 ? "quiet" : "primary"; }
      const wUp = words.wifiUp(n), inet = words.internet(n, wUp || !!(e && e.up));
      tWifi.set(words.wifi(n), wUp ? inet : "", wUp ? (n.internet === true ? "ok" : n.internet === false ? "warn" : "") : "");
      tTs.set(words.ts(n), words.tsOn(n) ? (via() === "via Tailscale" ? "your connection" : n.ts.addr || "") : "", words.tsOn(n) ? "ok" : "");
      const shared = up && s.ap === 1 && s.routing && s.uplink === "wired";
      tEth.set(!e ? "—" : e.up ? (e.speed > 0 ? e.speed + "M" : "Link up") : "No link", shared ? "shared with the hotspot" : e && e.up && !wUp ? inet : "", "");
    }
    async function refreshStatus() {
      const r = await api("/api/status");
      if (!dead && r.ok) { renderHeader(r.j); renderHot(); }
    }

    async function refresh() {
      const [l, m, g, y] = await Promise.all([api("/api/live"), api("/api/modules"), api("/api/log?limit=5"), api("/api/system")]);
      if (dead) return;
      if (m.ok && Array.isArray(m.j)) modules = m.j;
      liveBox.replaceChildren(h("h2", { text: "Live right now" }));
      for (const x of (l.ok && l.j.live) || []) {
        liveBox.append(h("div", { class: "live-row" }, h("span", { class: "dot live", "aria-hidden": "true" }),
          h("div", { class: "grow" }, h("strong", { text: x.title }), x.detail ? " · " + x.detail : ""), h("a", { href: x.href, text: "Open" })));
      }
      const idle = (l.ok && l.j.idle) || [];
      liveNote.textContent = !l.ok ? "Couldn't ask what is running." : idle.length
        ? idle.join(", ").replace(/, ([^,]*)$/, " and $1") + (idle.length > 1 ? " are" : " is") + " idle: nothing streams until you start it."
        : (l.j.live || []).length ? "" : "Nothing is streaming.";
      liveBox.append(liveNote);
      if (dv && y.ok) dv.sys(y.j);   // memory and CPU temperature for the drawing and cp0's inspector
      const byId = Object.fromEntries(modules.map((x) => [x.id, x]));
      const mu = byId.maint && byId.maint.enabled && byId.maint.status && byId.maint.status.updates;
      const nUp = mu && Array.isArray(mu.offers) ? mu.offers.filter((o) => !o.note).length : 0;
      updNote.textContent = "Updates available (" + nUp + ")";
      updNote.hidden = !nUp;
      const qlTile = (def) => {
        const ms = (def.mods || []).map((id) => byId[id]).filter((m) => m && (m.enabled || isPaused(m)));
        if (def.mods && !ms.length) return null;
        const allPaused = ms.length > 0 && ms.every(isPaused);
        let b = null;
        if (allPaused) b = ["Paused (battery)", "warn"];
        else if (def.id === "onsite") {
          const cam = (byId.camera || {}).status || {}, icm = (byId.intercom || {}).status || {};
          b = icm.listen ? ["Listening", "live"] : icm.state === "connected" ? ["In call", "live"] : cam.state === "live" ? ["Live", "live"] : ["Idle", "idle"];
        } else if (def.id === "remote") b = badge(ms.find((m) => m.id === "shell") || ms[0]);
        else if (def.id === "system") b = y.ok && y.j.mem && y.j.mem.avail_mb != null ? [y.j.mem.avail_mb + " MB free", "idle"] : null;
        else if (def.id === "firewall" && SHIELD[status.fw]) b = [FW_WORD[status.fw] || status.fw, SHIELD[status.fw][0]];
        else if (ms.length === 1) b = badge(ms[0]);
        const sub = ms.length === 1 ? blurb(ms[0]) : allPaused ? PAUSED_WHY : BLURB[def.id] || "";
        return h("a", { class: "tool", href: def.href || "#m/" + def.id, onclick: def.want ? () => { jbw.want = def.want; } : null },
          h("div", { class: "head" }, h("span", { class: "t", text: def.title }, ui.privTag(def)), b ? ui.pill(b[0], b[1]) : null), h("div", { class: "s muted", text: sub }));
      };
      const all = qlAll(), covers = qlCovers();
      tools.replaceChildren(...getQL().map((id) => qlTile(all.find((q) => q.id === id))).filter(Boolean),
        ...modules.filter((x) => (x.enabled || isPaused(x)) && !covers.has(x.id)).map((x) => toolTile(x, badge(x), blurb(x))));
      recent.replaceChildren(...(g.ok && g.j.length ? g.j : [{ ts: 0, text: "Nothing logged yet." }]).map((x) => h("div", { class: "li" },
        h("span", { class: "when", text: x.ts ? new Date(x.ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "" }),
        h("span", { text: x.text }))));
      renderHot();
      timer = setTimeout(refresh, 15000);
    }

    root.append(devBox, hot, updNote, liveBox, h("section", { class: "sect" }, h("div", { class: "head" }, h("h2", { text: "Quick Launch" }), qlCfgBtn), tools), ui.section("Recent", recent));
    renderHot();
    refresh();
    const off = jbw.on("jumpbox", () => renderHot());   // renderHeader already merged it into status
    return () => { dead = true; clearTimeout(timer); off(); if (dv) dv.stop(); };
  });

  // ------------------------------------------------------------ More ----
  jbw.page("more", (root) => {
    const go = (title, sub, href, onclick) => ui.li({ title, sub, href, onclick, end: icon("chev") });
    const mod = (id, title, sub) => (shownMod(id) ? go(title, paused(id) ? PAUSED_WHY : sub, "#m/" + id) : null);
    const any = (ids) => ids.some(shownMod);
    const field = [
      mod("jumpbox", "JumpBox & Reach", "Hotspot, VLAN profiles, QR join & ping/trace"),
      any(["camera", "intercom"]) ? go("OnSite", BLURB.onsite, "#m/onsite") : null,
      any(["shell", "screen"]) ? go("Remote Control", "Web Shell terminal & Cardputer Screen mirror", "#m/remote") : null,
      mod("serial", "Serial console", BLURB.serial),
      mod("usbip", "USB/IP", BLURB.usbip),
      mod("subghz", "Sub-GHz", BLURB.subghz),
      mod("cyd", "CYD screen", BLURB.cyd),
      mod("nettools", "Net tools", BLURB.nettools),
      go("Files", BLURB.files, "#files"),
      mod("backups", "Backups", BLURB.backups),
      go("Firewall", BLURB.firewall, "#firewall"),
      go("Bluetooth", BLURB.bluetooth, null, () => { jbw.want = "system:bt"; location.hash = "#system"; }),
      go("BLE explorer", "Bluetooth Low Energy: services, read, write, notify", "#ble"),
    ].filter(Boolean);
    const dev = [
      mod("health", "Health & GPS", BLURB.health),
      go("System & Power", "Apps, versions, services, scripts, battery saver & modules", "#system"),
      go("Power", BLURB.power, "#power"),
      go("Appearance & Theme", "Dark Field, OLED, Daylight, Night Vision, accent & size", null, () => openThemeSheet()),
      mod("maint", "Maintenance", BLURB.maint),
    ].filter(Boolean);
    // every module that is on (or paused) by its own name too: nothing is reachable only through a combined page
    const all = modules.filter((m) => m.enabled || isPaused(m));
    root.append(ui.head({ title: "More", sub: "Every tool and page" }),
      ui.card("Field & Remote", ui.list(...field)),
      ui.card("Jobs & Alerts", ui.list(go("Jobs, Alerts & Log", BLURB.log, "#log"), go("Schedule", BLURB.sched, "#sched"))),
      ui.card("Device (cp0)", ui.list(...dev)),
      ui.card("All tools", ui.list(...all.map((m) => ui.li({ title: m.title, sub: isPaused(m) ? PAUSED_WHY : blurbOf(m), href: "#m/" + m.id,
        end: icon("chev"), tag: ui.privTag(m) })))));
  });

  // header gear: the settings menu (the module settings live in sheets, the core pages behind these links)
  $("menu").append(icon("gear"));
  $("fw").append(icon("shield"));
  $("menu").addEventListener("click", () => {
    const go = (href) => () => { d.close(); location.hash = href; };
    const d = ui.sheet("Settings",
      ui.list(
        ui.li({ title: "Appearance & Theme", sub: "Color theme, accent color & display density", onclick: () => { d.close(); openThemeSheet(); } }),
        enabled("jumpbox") ? ui.li({ title: "Hotspot settings", sub: "Name, password, internet for clients", onclick: () => { d.close(); ui.settingsSheet("jumpbox", "Hotspot"); } }) : null,
        ui.li({ title: "Power and modules", sub: BLURB.power, onclick: go("#power") }),
        ui.li({ title: "Alerts", sub: "ntfy, battery and hotspot internet alerts", onclick: go("#log") }),
        enabled("maint") ? ui.li({ title: "Maintenance", sub: BLURB.maint, onclick: go("#m/maint") }) : null,
        ui.li({ title: "System", sub: BLURB.system, onclick: go("#system") })));
  });

  if (!window.isSecureContext) {  // plain http over the hotspot: offer the https listener
    $("login-secure-link").href = "https://" + location.hostname + ":8443/";
    $("login-secure").hidden = false;
  }

  $("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = $("login-msg"), b = $("login-btn");
    msg.textContent = "";
    ui.busy(b, true, "Logging in…");
    try {
      const r = await fetch("/api/login", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: $("password").value }),
      });
      if (!r.ok) { msg.textContent = r.status === 429 ? "Too many tries, wait a minute." : "Wrong password."; return; }
      const j = await r.json();
      csrf = j.csrf || null;
      $("password").value = "";
      start();
    } catch (err) {
      msg.textContent = "JumpBox is not reachable.";
    } finally {
      ui.busy(b, false);
    }
  });

  start();
})();
