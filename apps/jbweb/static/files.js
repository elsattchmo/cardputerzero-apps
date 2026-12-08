"use strict";
// Files page (core page, the Files module's API): pick a place (pi's home, camera photos, jbweb logs, a USB drive),
// walk folders by breadcrumbs, download, and where the place is writable upload (several files, with progress),
// new folder, rename and delete. A USB drive mounts read-only on first look; Make writable and Eject ask first.
// jbw.pickRoot (set by the I/O page's "Open files") opens that drive. The place list polls every 10 s while visible.
jbw.page("files", (root) => {
  const { h, api, ui } = jbw;
  const enc = encodeURIComponent;
  let dead = false, timer = null, roots = [], maxMb = 2048, writable = false, entries = [];
  const cur = { root: jbw.pickRoot || "home", path: "" };
  jbw.pickRoot = null;

  const pick = h("select", { id: "files-root", "aria-label": "Place" });
  const crumbs = h("nav", { class: "crumbs", "aria-label": "Folder" });
  const drive = h("div", { class: "btns" });
  const tools = h("div", { class: "btns" });
  const fileIn = h("input", { type: "file", multiple: "", hidden: "", "aria-label": "Files to upload" });
  const ups = h("div", { class: "uploads", "aria-live": "polite" });
  const rows = h("div", { class: "list files" });
  const state = h("p", { class: "status", role: "status", text: "Loading…" });
  const dav = h("p", { class: "note" });

  const place = () => roots.find((r) => r.id === cur.root);
  const join = (a, b) => (a ? a + "/" + b : b);
  const url = (op, rel, dl) => "/api/m/files/" + op + "?root=" + enc(cur.root) + "&path=" + enc(rel) + (dl ? "&dl=1" : "");
  const size = (n) => (n < 1024 ? n + " B" : n < 1048576 ? (n / 1024).toFixed(0) + " KB" : n < 1073741824 ? (n / 1048576).toFixed(1) + " MB" : (n / 1073741824).toFixed(1) + " GB");
  const when = (t) => new Date(t * 1000).toLocaleString([], { year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  const KINDS = [[/\.(jpe?g|png|gif|webp|bmp|heic)$/i, "image"], [/\.(txt|log|md|csv|json|ya?ml|ini|conf|py|sh|c|h|js|html?|xml)$/i, "doc"],
    [/\.(zip|tar|gz|tgz|xz|7z|deb|bz2)$/i, "box"]];
  const kind = (name) => (KINDS.find(([re]) => re.test(name)) || [0, "file"])[1];

  function davLine() {
    const host = location.hostname, base = host.endsWith(".ts.net") ? "https://" + host : "https://" + host + ":8443";
    dav.textContent = "File server (WebDAV): " + base + "/dav/" + cur.root + "/ · user jbweb, the web password";
  }

  function renderPick() {
    pick.replaceChildren(...roots.map((r) => h("option", { value: r.id, text: r.name + (r.writable ? "" : " (read-only)") })));
    pick.value = cur.root;
  }

  function renderCrumbs() {
    const p = place(), parts = cur.path ? cur.path.split("/") : [];
    const items = [[p ? p.name : cur.root, ""], ...parts.map((n, i) => [n, parts.slice(0, i + 1).join("/")])];
    crumbs.replaceChildren(...items.map(([t, rel], i) => (i === items.length - 1
      ? h("span", { class: "crumb", "aria-current": "page", text: t })
      : h("button", { type: "button", class: "quiet crumb", text: t, onclick: () => go(rel) }))));
  }

  function renderDrive() {
    const p = place();
    drive.replaceChildren();
    if (!p || p.kind !== "usb") {
      if (p && !p.writable) drive.append(ui.pill("Read-only", "idle"));
      return;
    }
    drive.append(ui.pill(!p.mounted ? "Not mounted" : p.writable ? "Writable" : "Read-only", p.writable ? "warn" : "idle"));
    if (p.mounted && !p.writable && p.can_write) {
      const b = ui.btn("Make writable");
      ui.action(b, async () => { const r = await api("/api/m/files/writable", { root: p.id }); await refresh(); if (r.ok) await list(); return r; },
        { confirm: "Make " + p.name + " writable? Files on it can then be changed and deleted from here and over WebDAV. Eject it before you unplug it.",
          ok: "Make writable", busy: "Remounting…", done: p.name + " is writable" });
      drive.append(b);
    }
    const ej = ui.btn("Eject");
    ui.action(ej, async () => {
      const r = await api("/api/m/files/eject", { root: p.id }, { timeout: 120000 });
      if (r.ok) { cur.root = "home"; cur.path = ""; await refresh(); await list(); }
      return r;
    }, { confirm: "Eject " + p.name + "? Everything is written out and the drive is unmounted; then it can be unplugged.",
      ok: "Eject", busy: "Ejecting…", done: p.name + " ejected: you can unplug it" });
    drive.append(ej);
  }

  function nameSheet(title, value, okText, fn) {
    const inp = h("input", { type: "text", maxlength: "255", autocomplete: "off" });
    inp.value = value;
    const save = h("button", { type: "submit", class: "primary", text: okText });
    const form = h("form", { class: "form" }, ui.field("Name", inp), save);
    const d = ui.sheet(title, form);
    ui.action(save, async () => {
      const name = inp.value.trim();
      if (!name || name === "." || name === ".." || name.includes("/")) return { ok: false, j: { err: "Not a usable name." } };
      const r = await fn(name);
      if (r.ok) { d.close(); await list(); }
      return r;
    }, { form, busy: "Saving…", done: "Done" });
    return d;
  }

  function renderTools() {
    tools.replaceChildren();
    if (!writable) return;
    const up = ui.btn("Upload", "primary", () => fileIn.click());
    up.id = "files-upload";
    const mk = ui.btn("New folder", "", () => nameSheet("New folder", "", "Create",
      (name) => api("/api/m/files/mkdir", { root: cur.root, path: cur.path, name })));
    tools.append(up, mk);
  }

  function row(e) {
    const rel = join(cur.path, e.name), k = e.dir ? "folder" : kind(e.name);
    const ic = h("span", { class: "f-ico" }, ui.icon(k));
    if (k === "image") {
      const img = h("img", { class: "thumb", alt: "", loading: "lazy", src: url("thumb", rel) });
      img.addEventListener("error", () => img.remove());   // no thumbnail: the icon stays
      ic.append(img);
    }
    const acts = h("div", { class: "btns f-acts", hidden: "" });
    const toggle = () => { acts.hidden = !acts.hidden; };
    const main = h("button", { type: "button", class: "quiet f-main" }, ic,
      h("span", { class: "grow" }, h("span", { class: "t", text: e.name }),
        h("span", { class: "s muted", text: (e.dir ? "" : size(e.size) + " · ") + when(e.mtime) })));
    main.addEventListener("click", () => (e.dir ? go(rel) : toggle()));
    if (!e.dir) acts.append(h("a", { class: "btn", href: url("get", rel, true), download: e.name, text: "Download" }));
    if (writable) {
      acts.append(ui.btn("Rename", "", () => nameSheet("Rename " + e.name, e.name, "Rename",
        (name) => api("/api/m/files/rename", { root: cur.root, path: rel, name }))));
      const del = ui.btn("Delete", "danger");
      ui.action(del, async () => { const r = await api("/api/m/files/delete", { root: cur.root, path: rel }, { timeout: 600000 }); if (r.ok) await list(); return r; },
        { confirm: "Delete " + e.name + "?" + (e.dir ? " Everything in this folder goes too." : "") + " This can't be undone.",
          ok: "Delete", danger: true, busy: "Deleting…", done: e.name + " deleted" });
      acts.append(del);
    }
    const kids = [main];
    if (acts.children.length) kids.push(ui.iconBtn("more", "Actions for " + e.name, toggle));
    return h("div", { class: "f-row" }, h("div", { class: "f-line" }, ...kids), acts);
  }

  async function list() {
    const p = place();
    state.textContent = p && p.kind === "usb" && !p.mounted ? "Mounting " + p.name + " read-only…" : "Loading…";
    renderCrumbs();
    davLine();
    const r = await api(url("list", cur.path), undefined, { timeout: 90000 });
    if (dead) return;
    if (!r.ok) {
      writable = false;
      entries = [];
      rows.replaceChildren();
      renderTools();
      state.textContent = r.status === 404 && !roots.length ? "Files is off: turn it on under Power." : ui.errText(r);
      return;
    }
    writable = !!r.j.writable;
    entries = r.j.entries;
    rows.replaceChildren(...entries.map(row));
    renderTools();
    if (p && p.kind === "usb" && !p.mounted) refresh();   // it mounted just now
    state.textContent = (entries.length ? entries.length + (entries.length === 1 ? " item" : " items") : "Empty folder")
      + (r.j.truncated ? " (first " + entries.length + " shown)" : "") + (r.j.free != null ? " · " + size(r.j.free) + " free" : "");
  }

  function go(rel) { cur.path = rel; list(); }

  function send(file, bar, pct) {
    return new Promise((res) => {
      const x = new XMLHttpRequest();
      x.open("POST", "/api/m/files/upload?root=" + enc(cur.root) + "&path=" + enc(cur.path) + "&name=" + enc(file.name));
      x.setRequestHeader("X-JBW-CSRF", jbw.csrf() || "");
      x.upload.onprogress = (e) => {
        if (!e.lengthComputable) return;
        const v = Math.floor((e.loaded / e.total) * 100);
        bar.value = v;
        pct.textContent = v + "%";
      };
      x.onload = () => {
        let j = {};
        try { j = JSON.parse(x.responseText); } catch (e) { /* no body */ }
        res({ ok: x.status < 400, status: x.status, j });
      };
      x.onerror = () => res({ ok: false, status: 0, j: { err: "JumpBox is not reachable." } });
      x.send(file);
    });
  }

  async function uploadAll(files) {
    const up = Array.from(tools.children).find((b) => b.id === "files-upload");
    if (up) ui.busy(up, true, "Uploading…");
    let done = 0;
    for (const f of files) {
      const bar = h("progress", { max: "100", value: "0" }), pct = h("span", { class: "muted", text: "0%" });
      const line = h("div", { class: "up" }, h("span", { class: "grow", text: f.name + " · " + size(f.size) }), bar, pct);
      ups.append(line);
      if (f.size > maxMb * 1048576) { pct.textContent = "too big (largest " + maxMb + " MB)"; line.classList.add("bad"); continue; }
      const r = await send(f, bar, pct);
      if (dead) return;
      if (r.ok) { done++; bar.value = 100; pct.textContent = "done"; line.classList.add("ok"); } else { pct.textContent = ui.errText(r); line.classList.add("bad"); }
    }
    if (up) ui.busy(up, false);
    if (done) ui.toast(done + (done === 1 ? " file" : " files") + " uploaded", "ok");
    await list();
  }
  fileIn.addEventListener("change", () => {
    const files = Array.from(fileIn.files || []);
    fileIn.value = "";
    ups.replaceChildren();
    if (files.length) uploadAll(files);
  });

  async function refresh() {
    clearTimeout(timer);
    const r = await api("/api/m/files/status");
    if (dead) return;
    if (r.ok) {
      roots = r.j.roots || [];
      maxMb = r.j.upload_max_mb || maxMb;
      if (!place()) { cur.root = "home"; cur.path = ""; }
      renderPick();
      renderDrive();
      renderCrumbs();
    }
    if (document.visibilityState !== "hidden") timer = setTimeout(refresh, 10000);
    return r;
  }
  function visibility() {
    if (document.visibilityState === "hidden") clearTimeout(timer);
    else refresh();
  }
  document.addEventListener("visibilitychange", visibility);
  pick.addEventListener("change", () => { cur.root = pick.value; cur.path = ""; renderDrive(); list(); });

  root.append(ui.head({ title: "Files", sub: "Pi's home, camera photos, logs and USB drives",
    acts: [ui.iconBtn("refresh", "Refresh", () => { refresh(); list(); }), ui.iconBtn("gear", "Files settings", () => ui.settingsSheet("files", "Files"))] }),
  ui.card("", ui.field("Place", pick), drive), crumbs, tools, fileIn, ups, state, rows, dav);
  (async () => { const r = await refresh(); if (!dead && r && r.ok) await list(); else if (!dead) state.textContent = r && r.status === 404 ? "Files is off: turn it on under Power." : ui.errText(r); })();
  return () => { dead = true; clearTimeout(timer); document.removeEventListener("visibilitychange", visibility); };
});
