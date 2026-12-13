"use strict";
// Tailscale page: state, log in (link + QR), on/off, log out, exit node, the switches, peers with Ping, VLANs over Tailscale.
// Log out and off ask first; any other question comes from the server (409 {confirm}: an exit node, serve off asked
// through serve).
jbw.page("tailscale", (root) => {
  const { h, api, ui } = jbw;
  const WORD = { Running: "Connected", Reachable: "Connected (login server blocked here)", Starting: "Starting", NeedsLogin: "Needs login",
    NeedsMachineAuth: "Waiting for approval", Stopped: "Stopped", NoState: "Not set up", failed: "Not connecting", missing: "Not installed" };
  const ASK = { logout: "Log out of Tailscale? This JumpBox leaves your tailnet until someone logs in again.", down: "Turn Tailscale off? Remote access over Tailscale stops." };
  const INSTALL = ["curl -fsSL https://tailscale.com/install.sh | sh", "sudo tailscale up"];
  const SUB = "Remote access to this JumpBox and its VLANs";
  const head = ui.head({ title: "Tailscale", sub: SUB });
  const body = h("div", { class: "sect" });
  let st = null, err = "", key = "", dead = false, timer = 0;
  const pings = new Map();   // peer name -> the last Ping's result text

  async function load() {
    clearTimeout(timer);
    const r = await api("/api/m/tailscale/state");
    if (dead) return;
    if (r.ok) { st = r.j; err = ""; } else err = ui.errText(r);
    draw();
    timer = setTimeout(load, 4000);
  }
  // one action; a 409 that carries a question is asked, then sent again with confirm
  async function post(name, b = {}) {
    let r = await api("/api/m/tailscale/" + name, b);
    if (r.status === 409 && r.j.confirm && !b.confirm) {
      if (!(await ui.confirm(r.j.confirm, { ok: "Continue", danger: true }))) return { ok: true, asked: false };
      r = await api("/api/m/tailscale/" + name, Object.assign({}, b, { confirm: true }));
    }
    if (r.ok) { key = ""; load(); }
    return r;
  }
  const btn = (label, name, b, o = {}) => {
    const e = ui.btn(label, o.cls || "");
    ui.action(e, () => post(name, b), Object.assign({ busy: "Working…", done: (r) => (r && r.asked === false ? null : o.done) }, o));
    return e;
  };
  const onOff = (v) => (v == null ? "Unknown" : v ? "On" : "Off");
  const sw = (title, name, v, sub) => ui.li({ title, sub: [onOff(v), sub].filter(Boolean).join(" · "),
    end: btn(v ? "Turn off" : "Turn on", name, { on: !v }, { done: title + (v ? " off" : " on") }) });
  const copyRow = (cmd) => h("div", { class: "li" }, h("code", { class: "grow mono", text: cmd }),
    ui.btn("Copy", "", () => navigator.clipboard && navigator.clipboard.writeText(cmd).then(() => ui.toast("Copied"))));

  async function qr(box, url) {
    try {
      if (!window.qrcodegen) await new Promise((ok, no) => {
        const s = h("script", { src: "/static/vendor/qrcodegen.js" });
        s.onload = ok; s.onerror = no; document.head.append(s);
      });
      const cv = h("canvas", { "aria-label": "Tailscale login QR code" });
      qrcodegen.QrCode.encodeText(url, qrcodegen.QrCode.Ecc.MEDIUM).drawCanvas(6, 4, cv);
      box.prepend(h("div", { class: "qr" }, cv));
    } catch (e) { /* no QR: the link still works */ }
  }

  function exitPicker() {
    const sel = h("select", { "aria-label": "Exit node" }, h("option", { value: "off", text: "Off" }));
    // by address: a name could match a shared node too, and a HostName may hold spaces (ts info names the exit node
    // by name, or by address when status doesn't list it)
    const isCur = (p) => p.name === st.exit_node || p.addr === st.exit_node;
    const caps = st.peers.filter((p) => p.exit_capable || isCur(p));
    for (const p of caps) {
      const o = h("option", { value: p.addr, text: p.name + (p.online ? "" : " (offline)") });
      o.disabled = !p.online && !isCur(p);
      sel.append(o);
    }
    const cur = () => (caps.find(isCur) || { addr: "off" }).addr;
    sel.value = cur();
    const msg = h("p", { class: "err", hidden: "" });
    sel.addEventListener("change", async () => {
      const p = caps.find((x) => x.addr === sel.value);
      if (p && !p.online) {   // all traffic into a peer that's offline would cut this JumpBox off (jumpboxd refuses it too)
        msg.textContent = p.name + " is offline: pick an online exit node.";
        msg.hidden = false;
        sel.value = cur();
        return;
      }
      msg.hidden = true;
      sel.disabled = true;
      const r = await post("exit", { peer: sel.value });   // a peer: the server asks first
      sel.disabled = false;
      if (r.asked === false) sel.value = cur();
      else if (!r.ok) { msg.textContent = ui.errText(r); msg.hidden = false; }
    });
    return h("div", {}, ui.li({ title: "Exit node", sub: "Send this JumpBox's internet traffic through a peer", end: sel }), msg);
  }

  function peerRow(p) {
    const res = h("span", { class: "s muted", text: pings.get(p.name) || "" });
    const b = ui.btn("Ping");
    ui.action(b, async () => {
      const r = await api("/api/m/tailscale/ping", { peer: p.name });
      pings.set(p.name, r.ok ? [r.j.ms == null ? "?" : r.j.ms + " ms", r.j.path, r.j.via].filter(Boolean).join(" · ") : ui.errText(r));
      res.textContent = pings.get(p.name);
      return { ok: true };
    }, { busy: "Pinging…" });
    const sub = [p.addr, p.online ? "online" : "offline", p.exit_capable ? "can be an exit node" : ""].filter(Boolean).join(" · ");
    return h("div", { class: "li" }, h("span", { class: "grow" }, h("span", { class: "t", text: p.name }), h("span", { class: "s muted", text: sub }), res), b);
  }

  function draw() {
    const k = JSON.stringify([st, err]);
    if (k === key) return;
    key = k;
    body.replaceChildren();
    if (!st) { body.append(h("p", { class: err ? "err" : "muted", text: err || "Checking…" })); return; }
    head.sub.textContent = [st.hostname, st.tailnet].filter(Boolean).join(" · ") || SUB;
    if (err) body.append(h("p", { class: "err", text: err }));
    if (!st.installed) {
      body.append(ui.card("Tailscale isn't installed", h("p", { text: "Install it on this JumpBox from a terminal (Remote › Shell, or SSH), then log in:" }),
        ui.list(...INSTALL.map(copyRow))));
      return;
    }
    const on = ["Running", "Reachable", "Starting"].includes(st.state), login = ["NeedsLogin", "NoState", "NeedsMachineAuth"].includes(st.state);
    const acts = [];
    if (login) acts.push(btn("Log in", "login", {}, { cls: "primary", busy: "Starting login…" }));
    if (on) acts.push(btn("Turn off", "down", { confirm: true }, { confirm: ASK.down, ok: "Turn off", danger: true, done: "Tailscale off" }));
    else if (st.state === "Stopped" || st.state === "failed") acts.push(btn("Turn on", "up", {}, { cls: "primary", done: "Tailscale on" }));
    if (!login) acts.push(btn("Log out", "logout", { confirm: true }, { confirm: ASK.logout, ok: "Log out", danger: true, done: "Logged out" }));
    const stText = h("p", { role: "status", text: (WORD[st.state] || st.state) + (st.addr ? " · " + st.addr : "") });
    body.append(ui.bar(stText, ...acts).tone(on ? "ok" : login ? "warn" : "idle"));
    if (st.err) body.append(h("p", { class: "err", text: st.err }));
    const safe = /^https:\/\//.test(st.login_url || "");   // only an https URL becomes a link and a QR; anything else stays text
    if (st.login_url) {
      const box = h("div", { class: "sect" }, h("p", {}, safe ? h("a", { href: st.login_url, target: "_blank", rel: "noopener", text: st.login_url }) : h("span", { class: "mono", text: st.login_url })),
        h("p", { class: "note", text: "Open the link, or scan the code with your phone, and log in to add this JumpBox to your tailnet." }));
      body.append(ui.card("Log in", box));
      if (safe) qr(box, st.login_url);
    }
    if (login) return;
    body.append(ui.card("Settings", ui.list(
      exitPicker(),
      sw("Offer exit node", "offer_exit", st.offer_exit, "Let your devices send their traffic through this JumpBox"),
      sw("Accept routes", "accept_routes", st.accept_routes, "Use subnets other devices advertise"),
      sw("Accept DNS", "accept_dns", st.accept_dns, "Use your tailnet's DNS settings"),
      sw("Serve jbweb", "serve", st.serve, "This page at https://" + (st.dns_name || (st.hostname || "<this JumpBox>") + "." + (st.tailnet || "<tailnet>"))),
      ui.li({ title: "Hostname", end: st.hostname || "—" }))));
    body.append(ui.card("Peers", st.peers.length ? h("div", { class: "list" }, ...st.peers.map(peerRow)) : h("p", { class: "muted", text: "No other devices yet." })));
    body.append(ui.card("VLANs over Tailscale", ui.list(
      sw("VLANs over Tailscale", "vlans", st.vlans_over_ts, "Advertise the static VLAN profiles' networks to your tailnet")),
      ...(st.vlans_over_ts ? (st.routes.length ? st.routes.map((r) => h("p", { class: "mono", text: r.profile + ": " + r.net + " mask " + r.mask }))
        : [h("p", { class: "muted", text: "No static VLAN profiles to advertise." })]) : []),
      st.vlans_over_ts ? h("p", { class: "note", text: "Approve the routes in Tailscale's admin console once." }) : null));
  }

  root.append(head, body);
  draw();
  load();
  return () => { dead = true; clearTimeout(timer); };
});
