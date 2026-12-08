"use strict";
// Maintenance page: web password change, config backup and restore, app updates from GitHub releases (checked daily,
// installed on tap) or by .deb upload (both off by default), the add-on token, update log.
jbw.page("maint", (root) => {
  const { h, api, ui } = jbw;
  const log = h("pre");
  const enabled = h("input", { type: "checkbox", id: "upd-on" });
  let dead = false;
  const fail = (err) => ({ ok: false, j: { err } });

  // raw body, so a 64 KB file or an 8 MB .deb is not wrapped in JSON
  async function send(path, file, headers) {
    try {
      const r = await fetch(path, { method: "POST", credentials: "same-origin", body: file,
        headers: Object.assign({ "X-JBW-CSRF": jbw.csrf() || "" }, headers) });
      let j = {};
      try { j = await r.json(); } catch (e) { /* no body */ }
      return { ok: r.ok, status: r.status, j };
    } catch (e) {
      return { ok: false, status: 0, j: { err: "JumpBox is not reachable." } };
    }
  }

  const restoreFile = h("input", { type: "file", accept: ".txt,text/plain", "aria-label": "backup file" });
  const restoreBtn = h("button", { type: "submit", text: "Restore" });
  const restore = h("form", { class: "form" }, ui.field("Backup file", restoreFile), restoreBtn);
  ui.action(restoreBtn, async () => {
    const f = restoreFile.files[0];
    if (!f) return fail("Pick a backup file first.");
    if (f.size > 65536) return fail("Backup files are at most 64 KB.");
    return send("/api/m/maint/restore", f, { "Content-Type": "text/plain" });
  }, { form: restore, busy: "Restoring…", done: "Restored", confirm: "Replace the JumpBox settings with this backup?", ok: "Restore" });

  const pw = h("input", { type: "password", autocomplete: "current-password", "aria-label": "web password" });
  const debFile = h("input", { type: "file", accept: ".deb", "aria-label": ".deb file" });
  const installBtn = h("button", { type: "submit", class: "primary", text: "Install" });
  const update = h("form", { class: "form" }, ui.field(".deb file (packages jumpbox, jbweb, lanprobe, cydscreen or terminal)", debFile), installBtn);
  ui.action(installBtn, async () => {
    const f = debFile.files[0];
    if (!f) return fail("Pick a .deb file first.");
    if (f.size > 8 * 1024 * 1024) return fail("Packages are at most 8 MB.");
    if (pw.value) { const r = await api("/api/reauth", { password: pw.value }); if (!r.ok) return r; }
    pw.value = "";
    const r = await send("/api/m/maint/update", f, { "Content-Type": "application/octet-stream", "X-JBW-Filename": f.name });
    setTimeout(load, 5000);
    return r;
  }, { form: update, busy: "Uploading…", done: "Update started. The log below follows it; JumpBox may restart." });

  // change the web password: other devices are logged out, this one stays
  const pwField = (ac) => h("input", { type: "password", autocomplete: ac, required: "" });
  const cur = pwField("current-password"), nw = pwField("new-password"), again = pwField("new-password");
  nw.setAttribute("minlength", "8");
  nw.setAttribute("maxlength", "128");
  const showPw = h("input", { type: "checkbox", id: "pw-show", onchange: () => {
    for (const f of [cur, nw, again]) f.type = showPw.checked ? "text" : "password";
  } });
  const pwBtn = h("button", { type: "submit", class: "primary", text: "Change password" });
  const pwForm = h("form", { class: "form" }, ui.field("Current password", cur), ui.field("New password (8-128 characters)", nw),
    ui.field("Repeat new password", again), ui.field("Show passwords", showPw), pwBtn);
  ui.action(pwBtn, async () => {
    if (nw.value !== again.value) return fail("The new passwords do not match.");
    const r = await api("/api/password", { current: cur.value, new: nw.value });
    if (r.ok) cur.value = nw.value = again.value = "";
    return r;
  }, { form: pwForm, busy: "Saving…", done: "Password changed. Other devices are logged out." });

  // ---- updates from GitHub releases ----
  // the password again (within 5 minutes) when the server says so: a sheet, then fn once more; cancelled leaves the 403.
  // btn: the busy button, which waits quietly while the sheet is open and says `then` once the password is in
  const askPassword = () => new Promise((res) => {
    let ok = false;
    const inp = h("input", { type: "password", autocomplete: "current-password", "aria-label": "web password" });
    const b = h("button", { type: "submit", class: "primary", text: "Continue" });
    const form = h("form", { class: "form" }, ui.field("Web password", inp, "Asked again before an install or an add-on change."), b);
    const d = ui.sheet("Web password again", form);
    d.addEventListener("close", () => res(ok));
    ui.action(b, async () => {
      const r = await api("/api/reauth", { password: inp.value });
      inp.value = "";
      if (r.ok) { ok = true; d.close(); }
      return r;
    }, { form, busy: "Checking…" });
  });
  async function elevated(fn, btn, then) {
    const r = await fn();
    if (r.status !== 403 || !/password again/i.test(ui.errText(r))) return r;
    if (btn) ui.busy(btn, true, "Password…");
    if (!(await askPassword())) return r;
    if (btn && then) ui.busy(btn, true, then);
    return fn();
  }
  const pad = (n) => String(n).padStart(2, "0");
  const hm = (s) => { const d = new Date(s * 1000); return pad(d.getHours()) + ":" + pad(d.getMinutes()); };   // local time
  const cap = (t) => t.charAt(0).toUpperCase() + t.slice(1);
  const installable = (u) => u.offers.filter((o) => !o.note);
  const pkgsOf = (o) => [o.pkg, ...(o.pkgs || [])];
  function stateLine(u) {
    const n = installable(u).length;
    if (u.checking) return ["Checking…", "idle"];
    switch (u.state) {
      case "ok": return ["Checked " + hm(u.checked_at) + " · " + (n ? n + (n === 1 ? " update" : " updates") : u.offers.length ? "nothing to install" : "up to date"), "ok"];
      case "offline": return ["Offline", "warn"];
      case "rate_limited": return ["GitHub rate limit, " + (u.reset ? "try after " + hm(u.reset) : "try again later"), "warn"];
      case "token_rejected": return ["Token rejected or expired", "bad"];
      case "error": return [!u.error || /^check failed/i.test(u.error) ? "Check failed" : "Check failed: " + u.error, "bad"];
      default: return ["Not checked yet", "idle"];
    }
  }
  // one timer for every re-read: none while the page is hidden, never two at once
  let st = null, timer = null;
  // an install being followed: its offer, the log's last line when it started, reads left (about 3 minutes)
  let installing = null, mark = null, follow = 0;
  const schedule = (ms) => {
    if (dead || timer || document.visibilityState === "hidden") return;
    timer = setTimeout(() => { timer = null; load(); }, ms);
  };
  const lastLine = (t) => (t || "").trimEnd().split("\n").pop();
  const ENDED = /^\S+ \S+ (done|refused: .*|apt-get failed)$/;   // the helper's last word (packaging/jbweb-update)

  const updLine = h("p", { role: "status" });
  const checkBtn = ui.btn("Check now", "quiet");
  const updBar = ui.bar(updLine, checkBtn);
  const offers = ui.list();
  const offNote = h("p", { class: "note" });
  const tail = h("pre", { class: "upd-tail" });
  ui.action(checkBtn, async () => {
    const r = await api("/api/m/maint/update_check", {}, { timeout: 120000 });
    if (r.ok && st) { st.updates = r.j.updates; render(); }
    return r;
  }, { busy: "Checking…" });

  async function install(o, btn) {
    if (!st.update_enabled) return fail("Turn on “Allow app updates” under App update first.");
    if (pw.value) {
      ui.busy(btn, true, "Password…");
      const a = await api("/api/reauth", { password: pw.value });
      pw.value = "";
      if (!a.ok) return a;
    }
    // jbweb downloads and checks every deb before the helper starts: up to a few minutes on a slow link
    const go = () => api("/api/m/maint/update_install", { pkg: o.pkg }, { timeout: 300000 });
    ui.busy(btn, true, "Downloading…");
    const r = await elevated(go, btn, "Downloading…");
    if (r.ok) { installing = o.pkg; mark = lastLine(st.log); follow = 36; render(); load(); }
    return r;
  }
  // the install is over (the helper's last line, or the window ran out): ask GitHub again so the list is current
  async function finished() {
    installing = null;
    follow = 0;
    render();
    const r = await api("/api/m/maint/update_check", {}, { timeout: 120000 });   // a 429 or 409: the server's own recheck will do
    if (dead) return;
    if (r.ok && st) { st.updates = r.j.updates; render(); }
    load();
  }
  function offerRow(o) {
    const ps = pkgsOf(o);
    const hot = ps.includes("jumpbox"), restarts = hot || ps.includes("jbweb"), addon = ps.some((x) => /-private$/.test(x));
    let btn = null;
    if (!o.note) {
      btn = h("button", { type: "button", class: "primary", text: "Install", "aria-label": "Install " + o.pkg + " " + o.new });
      const ask = () => {
        if (!st.update_enabled || !(hot || addon)) return null;   // updates off: install() says so, nothing to confirm
        return [hot ? "The hotspot restarts; you may need to reconnect." : null,
          addon ? "The add-on comes from " + ((st.updates && st.updates.addons_repo) || "the add-on source") + "." : null,
          "Install " + o.pkg + " " + o.new + "?"].filter(Boolean).join(" ");
      };
      ui.action(btn, () => install(o, btn), { confirm: ask, ok: "Install", busy: "Working…" });
    }
    return h("div", { class: "li upd" }, h("span", { class: "grow" }, h("span", { class: "t", text: o.pkg + " " + o.current + " → " + o.new }),
      o.changes ? h("span", { class: "s muted", text: o.changes }) : null,
      o.note ? h("span", { class: "s warn-t", text: cap(o.note) }) : null,
      installing === o.pkg ? h("span", { class: "s ok-t", text: "Installing… the log below follows it" + (restarts ? "; JumpBox may restart." : ".") }) : null),
    btn ? h("div", { class: "btns" }, btn) : null);
  }

  // the add-on token: written, never read back (the status only says set and its end date)
  const tokState = h("p", { class: "s" });
  const tokIn = h("input", { type: "password", autocomplete: "new-password", "aria-label": "add-on token" });
  const tokSet = h("button", { type: "submit", class: "primary", text: "Set" });
  const tokDel = ui.btn("Remove", "quiet");
  const tokForm = h("form", { class: "form" }, ui.field("New add-on token (read-only access to the add-on releases)", tokIn), h("div", { class: "btns" }, tokSet, tokDel));
  async function saveToken(token) {
    const r = await elevated(() => api("/api/m/maint/update_token", { token }));
    if (r.ok && st) {
      st.updates.token = r.j.token;
      render();
      schedule(4000);   // the server checks again with the new token
    }
    return r;
  }
  ui.action(tokSet, async () => {
    const t = tokIn.value.trim();
    tokIn.value = "";
    if (!t) return fail("Paste the token first.");
    return saveToken(t);
  }, { form: tokForm, busy: "Checking the token…", done: "Token saved" });
  ui.action(tokDel, () => saveToken(null), { confirm: "Remove the add-on token? Add-on updates stop until a new one is set.",
    ok: "Remove", danger: true, busy: "Removing…", done: "Token removed" });

  // the add-on source: the releases repo the token reads (owner/name)
  const srcState = h("p", { class: "s" });
  const srcBtn = ui.btn("Change", "quiet", () => {
    const inp = h("input", { type: "text", maxlength: "100", autocomplete: "off", spellcheck: "false", "aria-label": "add-on source" });
    inp.value = (st && st.updates && st.updates.addons_repo) || "";
    const b = h("button", { type: "submit", class: "primary", text: "Save" });
    const form = h("form", { class: "form" }, ui.field("Add-on releases (owner/name)", inp, "Read with the add-on token. Changing it checks again."), b);
    const d = ui.sheet("Add-on source", form);
    ui.action(b, async () => {
      const repo = inp.value.trim();
      if (!repo) return fail("Enter owner/name.");
      const r = await elevated(() => api("/api/m/maint/update_source", { repo }));
      if (r.ok) {
        if (st && st.updates) st.updates.addons_repo = r.j.addons_repo;
        d.close();
        render();
        schedule(4000);
      }
      return r;
    }, { form, busy: "Saving…", done: "Add-on source saved" });
  });

  const updCard = ui.card("Updates", updBar, offers, offNote, tail,
    h("h3", { class: "k", text: "Add-ons" }), tokState, tokForm, h("div", { class: "row" }, srcState, srcBtn));
  updCard.hidden = true;
  function render() {
    const u = st && st.updates;
    updCard.hidden = !u;
    if (!u) return;
    const [t, tn] = stateLine(u);
    updLine.textContent = t;
    updBar.tone(tn);
    offers.replaceChildren(...u.offers.map(offerRow));
    offNote.textContent = installable(u).length && !st.update_enabled ? "Install needs “Allow app updates” turned on under App update." : "";
    offNote.hidden = !offNote.textContent;
    tail.hidden = !installing;
    tail.textContent = (st.log || "").split("\n").slice(-12).join("\n");
    const tk = u.token || {};
    tokState.textContent = "Add-on token: " + (tk.set ? "set" + (tk.expires ? ", ends " + String(tk.expires).slice(0, 10) : ", no end date") : "not set");
    tokDel.hidden = !tk.set;
    srcState.textContent = "Add-on source: " + (u.addons_repo || "—");
  }

  async function load() {
    clearTimeout(timer);
    timer = null;
    const r = await api("/api/m/maint/status");
    if (dead) return;
    if (r.ok) {
      st = r.j;
      enabled.checked = r.j.update_enabled;
      update.hidden = !r.j.update_enabled;
      log.textContent = r.j.log || "(no update log yet)";
      const u = st.updates;
      // the offer is gone (the server checked again after the helper): nothing left to follow
      if (installing && u && !u.offers.some((o) => o.pkg === installing)) { installing = null; follow = 0; }
      render();
    }
    if (installing) {
      // not reachable while jbweb itself restarts: keep following
      const ll = r.ok ? lastLine(st.log) : null;
      if ((r.ok && ll !== mark && ENDED.test(ll)) || --follow <= 0) return finished();
      return schedule(5000);
    }
    if (r.ok && st.updates && st.updates.checking) schedule(3000);   // until the check is done
  }
  function visibility() {
    if (document.visibilityState === "hidden") { clearTimeout(timer); timer = null; } else load();
  }
  document.addEventListener("visibilitychange", visibility);
  enabled.addEventListener("change", async () => {
    // turning it on needs the password again (type it in the field below first)
    let r = enabled.checked && pw.value ? await api("/api/reauth", { password: pw.value }) : { ok: true };
    if (r.ok) r = await api("/api/m/maint/update_enabled", { on: enabled.checked });
    ui.toast(r.ok ? (enabled.checked ? "App updates allowed" : "App updates off") : ui.errText(r), r.ok ? "ok" : "bad");
    load();
  });

  root.append(ui.head({ title: "Maintenance", sub: "jbweb " + (jbw.version || "?") }),
    ui.cols(ui.card("Web password", pwForm),
      ui.card("Backup and restore", h("a", { href: "/api/m/maint/backup", download: "", class: "btn", text: "Download config backup" }),
        h("p", { class: "muted", text: "Restore: JumpBox must be off. The file is checked before anything changes." }), restore),
      updCard,
      ui.card("App update", ui.field("Web password (asked when enabling and before each update)", pw),
        ui.field("Allow app updates from Updates or by .deb upload (jumpbox, jbweb, lanprobe, CYD Screen or Terminal)", enabled), update),
      ui.card("Update log", log)));
  load();
  return () => { dead = true; clearTimeout(timer); document.removeEventListener("visibilitychange", visibility); };
});
