"use strict";
// Firewall page (core): what can reach cp0, from where. A banner (protected or why not), a card per zone with its
// services as chips (green open, amber open for a while, grey closed), quick controls (the Backup server's FTP window
// and FTP over Tailscale), bans with Unblock, recent events, and the raw matrix behind "Show technical details".
// Everything comes from /api/firewall (jbweb/firewall.py); polls every 5 s while the page is visible. While a change the
// user chose to try safely (opt-in) is armed to undo itself, a red banner on top counts down and offers Confirm.
// Also: how you're connected, what is always reachable, the allow-all switches, what's being blocked (Allow this), custom rules.
jbw.page("firewall", (root) => {
  const { h, api, ui } = jbw;
  let dead = false, timer = null, tick = null, d = null, armedEnd = 0;
  const TONE = { open: "ok", limited: "ok", timed: "warn", closed: "idle", off: "idle" };
  const mins = (s) => Math.max(1, Math.round(s / 60)) + " min";
  const hhmm = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const chipText = (s) => s.name + ({ limited: " · limited", closed: " · closed", off: " · off here" }[s.state]
    || (s.state === "timed" ? (s.left_s != null ? " · " + mins(s.left_s) + " left" : s.id === "usbip" ? " · while shared" : " · for a while") : ""));
  const chip = (text, t) => ui.pill(text, t);

  // ---- armed: a firewall change undoes itself unless confirmed ----
  const armedText = h("p", { class: "grow" }), confirmBtn = ui.btn("Confirm", "primary");
  const armed = h("section", { class: "card fw-armed", role: "alert", hidden: "" }, armedText, h("div", { class: "btns" }, confirmBtn));
  ui.action(confirmBtn, async () => { const r = await api("/api/firewall/confirm", {}); await load(); return r; },
    { busy: "Confirming…", done: "Firewall change kept" });
  function countdown() {
    clearTimeout(tick);
    const left = Math.max(0, Math.round((armedEnd - Date.now()) / 1000));
    armed.hidden = !left;
    if (!left) return;
    armedText.textContent = "The change you're trying will undo itself in " + Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0")
      + " unless you confirm — check you can still reach cp0, then Confirm";
    tick = setTimeout(countdown, 1000);
  }

  // ---- how you're connected ----
  const youLine = h("p", { class: "fw-you", role: "status", hidden: "" });

  // ---- always reachable (the management baseline) ----
  const keepList = ui.list();
  const keepCard = ui.card("Always reachable (can't be turned off)", keepList,
    h("p", { class: "note", text: "Whatever else changes, these stay open so you can always get back in. Lost access? Join the hotspot (H on the Cardputer) or the Bluetooth network, or use Settings > Firewall safe mode on the Cardputer." }));

  // ---- the "<id>: allow all" switches jumpboxd reports (Cambium's, an add-on's): a row each, words from /api/firewall ----
  const swRows = {};
  function swRow(id) {
    const t = h("span", { class: "t" }), sub = h("div", { class: "s" }), btn = ui.btn("Limit");
    const cur = () => (d.switches || []).find((s) => s.id === id) || { id, label: id, on: true, peers: [] };
    const on = () => cur().on !== false;
    ui.action(btn, async () => { const r = await api("/api/firewall/switch/" + id, { on: !on() }); if (r.ok) await load(); return r; },
      { confirm: () => (on() ? "Limit " + cur().label + " traffic to the port matrix?" + (cur().risk ? " " + cur().risk : "") : null),
        ok: "Limit", danger: true, busy: "Saving…", done: () => { render(); return cur().label + (on() ? " traffic always allowed" : " traffic limited"); } });
    const el = h("div", { class: "li" }, h("div", { class: "grow" }, t, sub), btn);
    el.draw = () => {
      const s = cur(), n = (s.peers || []).length;
      t.textContent = s.label + " traffic";
      sub.textContent = on() ? "Always allowed" + (s.allowed ? ": " + s.allowed : "") + (n ? " (" + n + " now)" : "")
        : "Limited to the port matrix" + (s.limited ? ": " + s.limited : "");
      sub.classList.toggle("warn-t", !on());
      if (!btn.disabled) { btn.textContent = on() ? "Limit" : "Allow all"; btn.className = on() ? "" : "primary"; }
    };
    return el;
  }

  // ---- what's being blocked ----
  const ZN = { all: "All networks" };
  const zoneSel = h("select", { "aria-label": "Network" });
  let zoneWant = "all";
  zoneSel.addEventListener("change", () => { zoneWant = zoneSel.value; render(); });
  const blockedList = ui.list();
  const blockedCard = ui.card(h("div", { class: "head" }, h("h2", { text: "What's being blocked" }), zoneSel), blockedList,
    h("p", { class: "note", text: "New connections the firewall dropped, by source and port, newest first (the kernel logs at most 10 a minute per network, so counts are samples). Broadcast chatter is dropped without a log." }));
  const what = (b) => (b.service ? b.service + " (" : "") + (b.proto || "?").toUpperCase() + " " + b.dport + (b.service ? ")" : "");
  function allowSheet(b) {
    const only = h("input", { type: "checkbox", checked: "" }), trial = h("input", { type: "checkbox" });
    only.checked = true;
    const say = h("p", {});
    const upd = () => { say.textContent = "This opens " + (b.proto || "").toUpperCase() + " port " + b.dport + (b.service ? " (" + b.service + ")" : "")
      + " on " + b.zone_name + " for " + (only.checked ? b.src + " only" : "anyone on that network") + ". It stays open across reboots until you remove it under Custom rules."; };
    only.addEventListener("change", upd);
    upd();
    const go = h("button", { type: "submit", class: "primary", text: "Allow" });
    const form = h("form", { class: "form" }, say, h("label", { class: "chk" }, only, " Only from " + b.src),
      h("label", { class: "chk" }, trial, " Try safely: undo by itself in 5 min unless I confirm"), go);
    const dlg = ui.sheet("Allow this?", form);
    ui.action(go, async () => {
      const r = await api("/api/firewall/rule", { action: "allow", zone: b.zone, proto: b.proto, port: b.dport, src: only.checked ? b.src : null, try: trial.checked });
      if (r.ok) { dlg.close(); await load(); }
      return r;
    }, { form, busy: "Allowing…", done: "Allowed" });
    return dlg;
  }
  function blockedRow(b) {
    const btn = ui.btn("Allow this");
    btn.hidden = !b.proto || b.proto === "icmp";
    btn.addEventListener("click", () => allowSheet(b));
    return ui.li({ title: what(b) + " from " + b.src + (b.name ? " (" + b.name + ")" : ""),
      sub: [b.zone_name, b.count + "×", "first " + hhmm(b.first_ts), "last " + hhmm(b.last_ts)].join(" · "), end: btn });
  }

  // ---- custom rules ----
  const customList = ui.list();
  const customCard = ui.card("Custom rules", customList);
  function customRow(c) {
    const btn = ui.btn("Remove");
    const desc = (c.action === "allow" ? "Allow " : "Block ") + c.proto.toUpperCase() + " " + c.ports + (c.service ? " (" + c.service + ")" : "")
      + " on " + c.zone_name + (c.src ? " from " + c.src : "");
    ui.action(btn, async () => { const r = await api("/api/firewall/unallow", { id: c.id }); if (r.ok) await load(); return r; },
      { confirm: "Remove “" + desc + "”?", ok: "Remove", busy: "Removing…", done: "Rule removed" });
    return ui.li({ title: desc, sub: "#" + c.id, end: btn });
  }

  // ---- banner ----
  const bIco = h("span", { class: "fw-ico" }, ui.icon("shield")), bTitle = h("div", { class: "fw-t" }), bSub = h("div", { class: "s" });
  const banner = h("section", { class: "card fw-banner", role: "status" }, bIco, h("div", { class: "grow" }, bTitle, bSub));

  // ---- open right now ----
  const zones = h("div", { class: "sect" });
  const legend = h("div", { class: "fw-legend" }, ...[["ok", "open"], ["warn", "open for a while"], ["idle", "closed"]]
    .map(([t, l]) => h("span", {}, ui.tone(h("span", { class: "dot", "aria-hidden": "true" }), t), l)));

  function zoneCard(z) {
    const st = jbw.status(), shut = (s) => s.state === "closed" || s.state === "off";
    const blurb = z.id === "hotspot" && st.ssid ? st.ssid + " · " + (st.clients || 0) + " phones/laptops" : z.blurb;
    const open = z.services.filter((s) => !shut(s)), closed = z.services.filter(shut);
    const fold = closed.length > open.length;   // mostly closed: say so once instead of a grey row
    const chips = (fold ? open : z.services).map((s) => chip(chipText(s), TONE[s.state] || "idle"));
    if (fold || !z.services.length) chips.push(chip(open.length ? "everything else closed" : "everything closed", "idle"));
    return h("section", { class: "card fw-zone" },
      h("div", { class: "head" }, h("div", { class: "grow" }, h("h2", { text: z.name }),
        h("div", { class: "s muted", text: [blurb, z.addr, z.ifaces.join(", ")].filter(Boolean).join(" · ") })),
      ui.pill(z.blocked + " blocked", z.blocked > 0 ? "warn" : "idle")),
      h("div", { class: "fw-chips" }, ...chips));
  }

  // ---- quick controls ----
  const ftpSub = h("div", { class: "s" }), tsSub = h("div", { class: "s muted" });
  const ftpBtn = ui.btn("Open", "primary"), tsBtn = ui.btn("Allow");
  const tsOn = () => d.ftp.tailscale;
  ui.action(ftpBtn, async () => {
    const r = await api("/api/m/backups/" + (d.ftp.on ? "ftp_stop" : "ftp_start"), {});
    await load();
    return r;
  }, { confirm: () => (d.ftp.on ? null : "Open FTP for " + d.ftp.minutes + " min? Gear on Ethernet, the VLANs and the hotspot can then log in with the backup password."),
    ok: "Open FTP", busy: () => (d.ftp.on ? "Closing…" : "Opening…"), done: () => { render(); return d.ftp.on ? "FTP open" : "FTP closed"; } });
  ui.action(tsBtn, async () => {
    const r = await api("/api/firewall/ftp_tailscale", { on: !tsOn() });
    await load();
    return r;
  }, { confirm: () => (tsOn() ? null : "Allow FTP over Tailscale? Your tailnet devices can then reach FTP while it is open."),
    ok: "Allow", busy: "Saving…", done: () => { render(); return tsOn() ? "FTP over Tailscale allowed" : "FTP over Tailscale off"; } });
  const quick = ui.card("Quick controls",
    h("div", { class: "li" }, h("div", { class: "grow" }, h("span", { class: "t", text: "FTP for backups" }), ftpSub), ftpBtn),
    h("div", { class: "li" }, h("div", { class: "grow" }, h("span", { class: "t", text: "FTP over Tailscale" }), tsSub), tsBtn));

  // ---- bans, recent, technical details ----
  const banPill = ui.pill("", "bad"), bans = ui.list();
  const bansCard = ui.card(h("div", { class: "head" }, h("h2", { text: "Blocked for guessing" }), banPill), bans);
  const recent = h("div", { class: "list fw-recent" });
  const techBtn = ui.btn("Show technical details (ports and rules)", "quiet fw-tech");
  const matrix = ui.table(["Zone", "Service", "Port", "State"], []), counters = ui.table(["Zone", "Interfaces", "Blocked"], []);
  const tech = h("section", { class: "card", hidden: "" }, h("h2", { text: "Allowed in, per zone" }), matrix,
    h("p", { class: "note", text: "Anything not listed is dropped. Limited: more than 6 new connections a minute bans the source for 15 min." }),
    h("h2", { text: "Dropped since the guard started" }), counters);
  techBtn.setAttribute("aria-expanded", "false");
  techBtn.addEventListener("click", () => {
    tech.hidden = !tech.hidden;
    techBtn.setAttribute("aria-expanded", String(!tech.hidden));
    techBtn.textContent = (tech.hidden ? "Show" : "Hide") + " technical details (ports and rules)";
  });

  function unban(b) {
    const btn = ui.btn("Unblock");
    ui.action(btn, async () => { const r = await api("/api/firewall/unban", { addr: b.addr }); await load(); return r; },
      { confirm: "Unblock " + b.addr + "? It can try logging in again straight away.", ok: "Unblock", busy: "Unblocking…", done: b.addr + " unblocked" });
    return h("div", { class: "li" }, h("div", { class: "grow" }, h("span", { class: "t mono", text: b.addr }),
      h("span", { class: "s muted", text: [b.zone_name, b.why, b.left_s != null ? mins(b.left_s) + " left" : null].filter(Boolean).join(" · ") })), btn);
  }

  function render() {
    if (!d) return;
    const up = d.service === "up";
    armedEnd = d.armed_s > 0 ? Date.now() + d.armed_s * 1000 : 0;
    countdown();
    ui.tone(banner, !up ? "idle" : d.guard ? "ok" : "bad");
    ui.tone(bIco, !up ? "idle" : d.guard ? "ok" : "bad");
    bTitle.textContent = !up ? "Can't tell" : d.guard ? "Protected" : "Not protected";
    bSub.textContent = !up ? "jumpboxd is not running, so the firewall's state is unknown."
      : d.guard ? "Everything not listed below is blocked." + (d.blocked_total != null ? " " + d.blocked_total + " attempts blocked since start-up." : "")
        : "Why: " + (d.reason || "the firewall guard is not loaded") + ". Everything is reachable until it is back.";
    zones.replaceChildren(h("h2", { text: "Open right now" }), ...d.zones.map(zoneCard), legend);
    zones.hidden = !d.zones.length;

    const f = d.ftp;
    ftpBtn.hidden = !f.module || !f.password_set;
    ftpSub.textContent = !f.module ? "The Backup server is off (turn it on under Power)" : !f.password_set ? "Set a backup password on the Backup server page first"
      : f.on ? "Open · closes in " + mins(f.left_s || 0) : "Closed";
    ftpSub.classList.toggle("warn-t", !!f.on);
    if (!ftpBtn.disabled) { ftpBtn.textContent = f.on ? "Close now" : "Open " + f.minutes + " min"; ftpBtn.className = f.on ? "" : "primary"; }
    tsBtn.hidden = !up;
    tsSub.textContent = tsOn() ? "Allowed: FTP also over Tailscale while it is open" : "Off: FTP only on Ethernet and hotspot";
    if (!tsBtn.disabled) tsBtn.textContent = tsOn() ? "Off" : "Allow";

    banPill.textContent = d.bans.length + (d.bans.length === 1 ? " address" : " addresses");
    banPill.hidden = !d.bans.length;
    bans.replaceChildren(...(d.bans.length ? d.bans.map(unban) : [h("p", { class: "muted", text: "Nobody is blocked right now." })]));
    recent.replaceChildren(...(d.recent.length ? d.recent : [{ ts: 0, text: "Nothing yet." }]).map((x) => h("div", { class: "li" },
      h("span", { class: "when", text: x.ts ? hhmm(x.ts) : "" }), h("span", { text: x.text }))));
    const zn = Object.fromEntries(d.zones.map((z) => [z.id, z.name]));
    matrix.rows(d.rules.map((x) => [zn[x.zone] || x.zone, x.service, x.ports + "/" + x.proto, x.state + (x.left_s != null ? " (" + mins(x.left_s) + ")" : "")]));
    counters.rows([...d.zones.map((z) => [z.name, z.ifaces.join(", ") || "any other", String(z.blocked)]),
      ["All zones", "", d.blocked_total == null ? "—" : String(d.blocked_total)], ["Banned now", "", String(d.bans_total)]]);
    if (jbw.setShield) jbw.setShield(d.badge);

    youLine.hidden = !d.you;
    if (d.you) youLine.textContent = "You're connected via " + d.you.name + (d.you.addr ? " (" + d.you.addr + ")" : "");
    const byZone = {};
    for (const k of d.keep || []) (byZone[k.zone_name] = byZone[k.zone_name] || []).push(k.service + " " + k.ports);
    keepList.replaceChildren(...Object.entries(byZone).map(([z, s]) => ui.li({ title: z, sub: s.join(" · ") })));
    keepCard.hidden = !(d.keep || []).length;
    for (const el of Object.values(swRows)) el.remove();
    for (const sw of d.switches || []) {
      const el = swRows[sw.id] = swRows[sw.id] || swRow(sw.id);
      el.draw();
      quick.append(el);
    }
    const zs = [...new Set((d.blocked || []).map((b) => b.zone))];
    if (zoneWant !== "all" && !zs.includes(zoneWant)) zoneWant = "all";
    zoneSel.replaceChildren(h("option", { value: "all", text: ZN.all }), ...zs.map((z) => h("option", { value: z, text: (d.blocked.find((b) => b.zone === z) || {}).zone_name || z })));
    zoneSel.value = zoneWant;
    const bl = (d.blocked || []).filter((b) => zoneWant === "all" || b.zone === zoneWant);
    blockedList.replaceChildren(...(bl.length ? bl.map(blockedRow) : [h("p", { class: "muted", text: "Nothing blocked lately." })]));
    customList.replaceChildren(...((d.custom || []).length ? d.custom.map(customRow)
      : [h("p", { class: "muted", text: "None. “Allow this” under What's being blocked adds one." })]));
    safeLine.hidden = !(d.safe_s > 0);
    safeLine.textContent = "Safe mode: SSH and the web are open on every network for " + mins(d.safe_s || 0) + " more (turned on at the Cardputer).";
  }
  const safeLine = h("p", { class: "warn", role: "status", hidden: "" });

  async function load() {
    clearTimeout(timer);
    const r = await api("/api/firewall");
    if (dead) return;
    if (r.ok) { d = r.j; render(); }
    else { bTitle.textContent = "Can't tell"; bSub.textContent = ui.errText(r); ui.tone(banner, "idle"); }
    if (document.visibilityState !== "hidden") timer = setTimeout(load, 5000);
  }
  function visibility() {
    if (document.visibilityState === "hidden") clearTimeout(timer);
    else load();
  }
  document.addEventListener("visibilitychange", visibility);

  root.append(ui.head({ title: "Firewall", sub: "What can reach cp0, from where", back: "#system" }), armed, youLine, safeLine, banner,
    keepCard, zones, quick, blockedCard, customCard, bansCard, ui.card("Recent", recent), techBtn, tech);
  load();
  return () => { dead = true; clearTimeout(timer); clearTimeout(tick); document.removeEventListener("visibilitychange", visibility); };
});
