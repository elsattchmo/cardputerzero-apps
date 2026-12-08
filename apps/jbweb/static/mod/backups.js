"use strict";
// Backup server page: SFTP always (account jbbackup, chrooted by sshd), FTP on demand with auto-off, the exact values to
// type into a Cambium PTP 820's backup form, the backups radios left (download, rename, delete through the Files
// module's Backups place) and the FTP log. Every rule lives in jbweb/modules/backups.py and the root helper.
jbw.page("backups", (root) => {
  const { h, api, ui } = jbw;
  const call = (path, body) => api("/api/m/backups/" + path, body || {});
  const enc = encodeURIComponent;
  const enabled = (id) => jbw.modules().some((m) => m.id === id && m.enabled);
  let dead = false, timer = null, s = null, proto = "sftp", radio = "";
  const size = (n) => (n >= 1e6 ? (n / 1e6).toFixed(1) + " MB" : n >= 1e3 ? Math.round(n / 1e3) + " KB" : n + " B");
  const when = (t) => new Date(t * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  const ip4 = (a) => a.split(".").reduce((n, x) => n * 256 + Number(x), 0);
  const inNet = (ip, a) => /^\d+\.\d+\.\d+\.\d+$/.test(ip)
    && Math.floor(ip4(ip) / 2 ** (32 - a.prefix)) === Math.floor(ip4(a.addr) / 2 ** (32 - a.prefix));
  const KIND = { eth: "Ethernet", vlan: "VLAN", hotspot: "hotspot" };

  async function copy(text) {   // the clipboard API needs https; on the hotspot's http page a selected textarea does it
    const nav = window.navigator;
    if (nav && nav.clipboard && window.isSecureContext) return nav.clipboard.writeText(text);
    const t = h("textarea", { readonly: "" });
    t.value = text;
    document.body.append(t);
    t.select();
    const ok = document.execCommand && document.execCommand("copy");
    t.remove();
    if (!ok) throw new Error("Couldn't copy: select the text instead");
    return null;
  }
  function row(label, value, sub) {
    const kids = [h("span", { class: "grow" }, h("span", { class: "s muted", text: label }), h("span", { class: "t mono", text: value }),
      sub ? h("span", { class: "s muted", text: sub }) : null)];
    if (value && value !== "—") {
      const b = ui.btn("Copy", "quiet");
      b.setAttribute("aria-label", "Copy " + label);
      ui.action(b, () => copy(value), { busy: "Copying…", done: label + " copied" });
      kids.push(b);
    }
    return h("div", { class: "li" }, ...kids);
  }

  // ---- status ----
  const sftpLine = h("div", { class: "li" }), ftpLine = h("div", { class: "li" });
  const pwBtn = ui.btn("Set password", "primary", () => pwSheet());
  const ftpBtn = ui.btn("Start FTP", "primary");
  ui.action(ftpBtn, async () => {
    const r = await call(s && s.ftp.on ? "ftp_stop" : "ftp_start");
    await load();
    return r;
  }, { busy: () => (s && s.ftp.on ? "Stopping FTP…" : "Starting FTP…"), done: () => { render(); return s && s.ftp.on ? "FTP on" : "FTP off"; } });   // render: busy put the old label back

  // ---- values to type ----
  const radioIn = h("input", { type: "text", inputmode: "decimal", autocomplete: "off", placeholder: "e.g. 192.0.2.10" });
  radioIn.addEventListener("input", () => { radio = radioIn.value.trim(); render(); });
  const sftpBtn = ui.btn("SFTP", "", () => { proto = "sftp"; render(); });
  const ftpPick = ui.btn("FTP", "", () => { proto = "ftp"; render(); });
  const values = ui.list(), valNote = h("p", { class: "note" });

  const files = ui.list(), activity = h("pre", { class: "mono log" });

  function pick() {   // the address on the radio's subnet, else Ethernet or a VLAN, else the hotspot gateway
    const a = s.addresses || [];
    return a.find((x) => radio && inNet(radio, x)) || a.find((x) => x.kind !== "hotspot") || a[0] || null;
  }

  function render() {
    if (!s) return;
    sftpLine.replaceChildren(h("span", { class: "grow" }, h("span", { class: "t", text: "SFTP" }),
      h("span", { class: "s muted", text: "Always on, port " + s.sftp_port + " (jbbackup only), user " + s.user
        + (s.sftp_alt_port ? "; port " + s.sftp_alt_port + " also works from the hotspot or Tailscale" : "") })),
    s.password_set ? ui.pill("Ready", "ok") : ui.pill("Password not set", "warn"));
    const f = s.ftp;
    ftpLine.replaceChildren(h("span", { class: "grow" }, h("span", { class: "t", text: "FTP" }),
      h("span", { class: "s muted", text: "On demand, port " + f.port + " (passive " + f.pasv + "), off after " + f.minutes + " min"
        + (f.tailscale ? ", also over Tailscale" : "") })),
    f.on ? ui.pill("On · " + Math.ceil(f.left_s / 60) + " min left", "live") : ui.pill("Off", "idle"), ftpBtn);
    if (!ftpBtn.disabled) { ftpBtn.textContent = f.on ? "Stop FTP" : "Start FTP"; ftpBtn.className = f.on ? "quiet" : "primary"; }
    ftpBtn.hidden = !s.password_set && !f.on;
    pwBtn.textContent = s.password_set ? "Change password" : "Set password";

    sftpBtn.setAttribute("aria-pressed", String(proto === "sftp"));
    ftpPick.setAttribute("aria-pressed", String(proto === "ftp"));
    sftpBtn.className = proto === "sftp" ? "primary" : "";
    ftpPick.className = proto === "ftp" ? "primary" : "";
    const a = pick(), others = (s.addresses || []).filter((x) => x !== a);
    values.replaceChildren(
      row("Protocol", proto === "sftp" ? "SFTP" : "FTP"),
      row("Server IP", a ? a.addr : "—", a ? (radio && inNet(radio, a) ? "On the radio's subnet (" : "cp0's ") + a.ifname + ", "
        + KIND[a.kind] + (a.vlan ? " " + a.vlan : "") + (radio && inNet(radio, a) ? ")" : "")
        : "cp0 has no address on Ethernet, a VLAN or the hotspot"),
      proto === "sftp" ? row("Port", String(s.sftp_port), s.sftp_alt_port ? "From the hotspot or Tailscale, " + s.sftp_alt_port + " works too" : "")
        : row("Port", String(f.port)),
      row("User name", s.user),
      row("Password", "—", s.password_set ? "The backup password you set here" : "Set a backup password first"),
      row("Path", s.path, "Relative to the backup folder: \"/\" means the folder itself"),
      row("File name", s.suggest, "A suggestion: <site>-<date>.cfg"));
    valNote.textContent = (others.length ? "Other addresses: " + others.map((x) => x.addr + " (" + x.ifname + ")").join(", ") + ". " : "")
      + (proto === "ftp" && !f.on ? "FTP is off: Start FTP above before the radio connects." : "");

    const fm = enabled("files");
    files.replaceChildren(...(s.files.length ? s.files.map((x) => {
      const acts = [];
      if (fm) {
        acts.push(h("a", { class: "btn", href: "/api/m/files/get?root=backups&path=" + enc(x.name) + "&dl=1", download: x.name, text: "Download" }));
        acts.push(ui.btn("Rename", "", () => renameSheet(x.name)));
        const del = ui.btn("Delete", "danger");
        ui.action(del, async () => { const r = await api("/api/m/files/delete", { root: "backups", path: x.name }); if (r.ok) load(); return r; },
          { confirm: "Delete " + x.name + "? This can't be undone.", ok: "Delete", danger: true, busy: "Deleting…", done: x.name + " deleted" });
        acts.push(del);
      }
      return h("div", { class: "li" }, h("span", { class: "grow" }, h("span", { class: "t", text: x.name }),
        h("span", { class: "s muted", text: size(x.size) + " · " + when(x.mtime) })), h("div", { class: "btns" }, ...acts));
    }) : [ui.li({ title: s.files_err ? "Can't read the backup folder" : "No backups yet", sub: s.files_err || "What radios upload shows here." })]),
    ...(fm ? [] : [h("p", { class: "note", text: "Turn on Files (Power page) to download, rename or delete." })]));
    activity.textContent = (s.activity || []).length ? s.activity.join("\n") : "No FTP activity yet.";
  }

  function renameSheet(name) {
    const inp = h("input", { type: "text", autocomplete: "off", maxlength: "255" });
    inp.value = name;
    const b = h("button", { type: "submit", class: "primary", text: "Rename" });
    const form = h("form", { class: "form" }, ui.field("New name", inp), b);
    const d = ui.sheet("Rename " + name, form);
    ui.action(b, async () => {
      const r = await api("/api/m/files/rename", { root: "backups", path: name, name: inp.value.trim() });
      if (r.ok) { d.close(); load(); }
      return r;
    }, { form, busy: "Renaming…", done: "Renamed" });
  }

  function pwSheet() {   // the new one twice, and your jbweb password in one step
    const pw = h("input", { type: "password", autocomplete: "new-password", maxlength: "64" });
    const pw2 = h("input", { type: "password", autocomplete: "new-password", maxlength: "64" });
    const webPw = h("input", { type: "password", autocomplete: "current-password" });
    const b = h("button", { type: "submit", class: "primary", text: "Save password" });
    const form = h("form", { class: "form" },
      ui.field("Backup password", pw, "8-64 characters: letters, digits, symbols. The radios log in with it as "
        + (s ? s.user : "jbbackup") + " over SFTP and FTP. Never shown again."),
      ui.field("Backup password again", pw2),
      ui.field("Your jbweb password", webPw, "Needed to change a stored credential: a borrowed session can't."), b);
    const d = ui.sheet("Backup password", form);
    ui.action(b, async () => {
      if (pw.value !== pw2.value) return { ok: false, j: { err: "The two passwords differ." } };
      if (webPw.value) {
        const a = await api("/api/reauth", { password: webPw.value });
        webPw.value = "";
        if (!a.ok) return a;
      }
      const r = await call("password", { pw: pw.value });
      if (r.status === 403) return { ok: false, j: { err: "Type your jbweb password in the third box too." } };
      if (r.ok) { pw.value = pw2.value = ""; d.close(); load(); }
      return r;
    }, { form, busy: "Saving…", done: "Backup password saved" });
  }

  async function load() {
    clearTimeout(timer);
    const r = await api("/api/m/backups/status");
    if (dead) return;
    if (r.ok) { s = r.j; render(); }
    if (document.visibilityState !== "hidden") timer = setTimeout(load, 10000);
  }

  root.append(ui.head({ title: "Backup server", sub: "Config backups from Cambium PTP 820 radios",
    acts: [ui.iconBtn("sliders", "Backup server settings", () => ui.settingsSheet("backups", "Backup server")), ui.iconBtn("refresh", "Refresh", load)] }),
  ui.card("Server", ui.list(sftpLine, ftpLine), h("div", { class: "btns" }, pwBtn)),
  ui.card("Type this into the PTP 820", h("p", { class: "muted", text: "Platform > Configuration > Configuration Management: backup to (or restore from) a server." }),
    h("div", { class: "btns" }, sftpBtn, ftpPick), ui.field("Radio's IP (optional: picks the address on its subnet)", radioIn), values, valNote),
  ui.card("Backups", files),
  ui.card("FTP activity", activity, h("p", { class: "note", text: "Logins, uploads, downloads and deletes over FTP. SFTP logins are in the system journal (sshd)." })));
  load();
  return () => { dead = true; clearTimeout(timer); };
});
