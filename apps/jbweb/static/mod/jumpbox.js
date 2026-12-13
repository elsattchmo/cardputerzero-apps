"use strict";
// JumpBox page: power, clients, VLAN profiles, Wi-Fi join QR, cp0's own Wi-Fi networks; its settings are in the gear sheet.
jbw.page("jumpbox", (root) => {
  const { h, api, ui } = jbw;
  const stateText = h("p", { role: "status", text: "…" });
  const onBtn = ui.btn("On", "primary"), onlyBtn = ui.btn("Hotspot only"), offBtn = ui.btn("Off");
  const bar = ui.bar(stateText, onBtn, onlyBtn, offBtn);
  const note = h("p", { class: "note", hidden: "" });   // the last auto-off (history) or a real jumpboxd error
  const tSsid = ui.tile("Hotspot name"), tClients = ui.tile("Clients"), tWifi = ui.tile("Wi-Fi"), tTs = ui.tile("Tailscale");
  const clients = ui.table(["MAC", "IP"], []);
  const profs = h("div", { class: "list" });
  let st = {};

  const act = (name, obj) => () => api("/api/m/jumpbox/" + name, obj || {}).then((r) => { load(); return r; });
  ui.action(onBtn, act("on"), { busy: "Turning on…", done: "JumpBox on: hotspot + internet for clients" });
  ui.action(onlyBtn, act("hotspot-only"), { busy: "Switching…", done: "Hotspot only: no internet for clients" });
  ui.action(offBtn, act("off"), { busy: "Turning off…", done: "JumpBox off: hotspot off" });

  function render() {
    const up = st.service === "up";
    for (const b of [onBtn, onlyBtn, offBtn]) b.hidden = !up;
    if (!up) {
      stateText.textContent = st.text || "jumpboxd not running";
      bar.tone("bad");
      note.hidden = true;
      return;
    }
    const w = jbw.words, n = st.net, wUp = w.wifiUp(n);
    stateText.textContent = st.ap !== 1 ? ["JumpBox off: hotspot off.", w.still(Object.assign({ eth: jbw.status().eth }, st))].filter(Boolean).join(" ")
      : st.routing ? "On (hotspot + internet for clients) · " + w.sharing(st) : "Hotspot only (no internet for clients)";
    bar.tone(st.ap === 1 ? "ok" : "idle");
    const auto = w.autoOff(st.err), fault = st.err && !auto;   // the last auto-off is history (shown while off); any other err a fault
    note.hidden = !(fault || (auto && st.ap !== 1));
    note.textContent = fault ? st.err : auto || "";
    note.className = fault ? "err" : "note";
    tSsid.set(st.ssid, st.ap === 1 ? (st.channel ? "on · channel " + st.channel : "on") : "off");
    tClients.set(st.ap === 1 ? (st.clients == null ? "—" : st.clients) : "—", st.ap === 1 ? "" : "hotspot off");
    tWifi.set(w.wifi(n), wUp ? w.internet(n, true) : "", wUp ? (n.internet === true ? "ok" : n.internet === false ? "warn" : "") : "");
    tTs.set(w.ts(n), "VLANs over Tailscale: " + ({ on: "on", off: "off", missing: "on (not installed)" }[st.tailscale] || "?"), w.tsOn(n) ? "ok" : "");
    clients.rows((st.clients_list || []).map((c) => [c.mac, c.ip || ""]));
    profs.replaceChildren(...(st.profiles || []).map((p) => {
      const tog = ui.btn(p.on ? "Turn off" : "Turn on"), del = ui.btn("Delete", "danger");
      ui.action(tog, act("profile-toggle", { name: p.name, on: !p.on }), { busy: "…", done: p.name + (p.on ? " off" : " on") });
      ui.action(del, act("profile-del", { name: p.name }), { busy: "Deleting…", done: p.name + " deleted", confirm: "Delete profile " + p.name + "?", ok: "Delete", danger: true });
      return h("div", { class: "li" }, h("div", { class: "grow" }, h("span", { class: "t", text: p.name }),
        h("span", { class: "s muted", text: "VLAN " + p.vlan + " · " + p.addr + (p.on ? (p.up ? " · up" : " · on, no reply") : " · off") })),
      h("div", { class: "btns" }, tog, del));
    }));
    if (!(st.profiles || []).length) profs.append(h("p", { class: "muted", text: "No profiles yet." }));
  }

  function addForm() {
    const f = (n, ph) => h("input", { name: n, placeholder: ph, "aria-label": ph, maxlength: "40" });
    const name = f("name", "name"), vlan = f("vlan", "VLAN 1-4094 or native"), addr = f("addr", "dhcp or 10.20.0.250/24"),
      gw = f("gateway", "gateway (static only)"), dns = f("dns", "dns (optional)");
    const add = h("button", { type: "submit", class: "primary", text: "Add profile" });
    const form = h("form", { class: "form" }, ui.field("Name", name), ui.field("VLAN", vlan), ui.field("Address", addr),
      ui.field("Gateway", gw), ui.field("DNS", dns), add);
    ui.action(add, () => {
      const v = vlan.value.trim();
      return act("profile-add", { name: name.value.trim(), vlan: /^\d+$/.test(v) ? Number(v) : v,
        addr: addr.value.trim(), gateway: gw.value.trim(), dns: dns.value.trim() })();
    }, { form, busy: "Adding…", done: "Profile added" });
    return form;
  }

  // Wi-Fi join string; the QR is drawn here by the vendored nayuki generator onto a canvas
  const wifi = h("div", { class: "sect" });
  const qrBtn = ui.btn("Show QR for Wi-Fi");
  ui.action(qrBtn, async () => {
    const r = await api("/api/m/jumpbox/wifi", {});
    wifi.textContent = "";
    if (!r.ok) return r;
    const j = r.j.join;
    wifi.append(h("p", { class: "mono", text: j }), ui.btn("Copy", "", () => navigator.clipboard && navigator.clipboard.writeText(j).then(() => ui.toast("Copied"))));
    try {
      if (!window.qrcodegen) await new Promise((ok, no) => {
        const s = h("script", { src: "/static/vendor/qrcodegen.js" });
        s.onload = ok; s.onerror = no; document.head.append(s);
      });
      const cv = h("canvas", { "aria-label": "Wi-Fi join QR code" });
      qrcodegen.QrCode.encodeText(j, qrcodegen.QrCode.Ecc.MEDIUM).drawCanvas(6, 3, cv);
      wifi.prepend(h("div", { class: "qr" }, cv));
    } catch (e) { /* no QR: the text and copy button above still work */ }
    return r;
  }, { busy: "Loading…" });

  // Embedded Reach (Ping / Trace) card so ping/trace lives right beside JumpBox's VLAN profiles
  const rIp = h("input", { type: "text", placeholder: "10.20.0.1", "aria-label": "Reach IPv4 address", maxlength: "15" });
  const rKind = h("select", { "aria-label": "Reach test" }, h("option", { value: "ping", text: "Ping" }), h("option", { value: "trace", text: "Trace" }));
  const rVia = h("select", { "aria-label": "Reach via" }, h("option", { value: "uplink", text: "JumpBox uplink (Wi-Fi or Ethernet)" }));
  const rOut = h("pre", { class: "out", hidden: "" });
  const rBtn = h("button", { type: "submit", class: "primary", text: "Run" });
  const rForm = h("form", { class: "form" }, ui.field("IPv4 address", rIp), ui.field("Test", rKind), ui.field("Via", rVia), rBtn, rOut);
  let rDead = false;
  ui.action(rBtn, async () => {
    const r = await api("/api/m/reach/run", { ip: rIp.value.trim(), kind: rKind.value, via: rVia.value });
    if (!r.ok) return r;
    const id = r.j.id;
    rOut.hidden = false; rOut.textContent = "Running…";
    for (let i = 0; i < 60 && !rDead; i++) {
      await new Promise((ok) => setTimeout(ok, 500));
      const g = await api("/api/m/reach/get", { id });
      if (!g.ok) return g;
      rOut.textContent = g.j.out || "";
      if (g.j.state !== "running") return { ok: true };
    }
    return { ok: true };
  }, { form: rForm, busy: "Running…", done: "Reach done" });

  function syncVia() {
    const cur = rVia.value;
    rVia.replaceChildren(h("option", { value: "uplink", text: "JumpBox uplink (Wi-Fi or Ethernet)" }),
      ...(st.profiles || []).filter((p) => p.on).map((p) => h("option", { value: p.name, text: "Profile: " + p.name })));
    if ([...rVia.children].some((o) => o.value === cur)) rVia.value = cur;
  }

  // ---- cp0's Wi-Fi: status, saved networks, add one from a scan. SSIDs come from the air: text nodes only. ----
  const wApi = (name, o) => api("/api/m/jumpbox/" + name, o || {});
  const TS_W = { Running: "Connected", Reachable: "Connected (login server blocked here)", Starting: "Starting", NeedsLogin: "Needs login", Stopped: "Stopped", NoState: "Not set up", failed: "Not connecting", missing: "Not installed" };
  const wStat = h("p", { role: "status", text: "Checking…" }), wTs = h("p", { class: "muted" }), wNote = h("p", { class: "note", hidden: "" });
  const wList = h("div", { class: "list" }), wAdd = h("div", { class: "sect" }), wOffer = h("div", { class: "sect" });
  // the radio switch (status wifi_radio; absent on an older jumpboxd = on) and the Preferred networks header: master Auto-join + its state line
  const S = () => Object.assign({}, jbw.status(), st), radioOn = () => S().wifi_radio !== 0;
  const rSw = h("input", { type: "checkbox", role: "switch", "aria-label": "Wi-Fi" }), rOff = h("div", { class: "sect", hidden: "" });
  const turnOn = ui.btn("Turn on", "primary");
  const setRadio = async (on) => {
    const r = await wApi("radio", { radio: "wifi", on });
    if (r.ok) { st.wifi_radio = on ? 1 : 0; if (r.j.note) ui.toast(r.j.note); load(); wLoad(); } else ui.toast(ui.errText(r), "bad");
    return r;
  };
  ui.action(turnOn, () => setRadio(true), { busy: "Turning on…", done: "Wi-Fi on" });
  rSw.addEventListener("change", async () => {
    const on = rSw.checked, risk = on ? null : jbw.words.radioRisk("wifi", S());
    rSw.disabled = true;
    const go = !risk || await ui.confirm(risk.text, { ok: "Turn Wi-Fi off", danger: true });
    if (!go || !(await setRadio(on)).ok) rSw.checked = !on;
    rSw.disabled = false;
  });
  const ajSw = h("input", { type: "checkbox", role: "switch", "aria-label": "Auto-join preferred networks" }), ajLine = h("span", { class: "s muted" });
  const ajRow = h("div", { class: "li", hidden: "" }, h("label", { class: "grow" }, ajSw, " Auto-join preferred networks"), ajLine);
  ajSw.addEventListener("change", async () => {
    ajSw.disabled = true;
    const r = await wApi("autojoin", { wifi: ajSw.checked });
    if (r.ok) aj = r.j; else ui.toast(ui.errText(r), "bad");
    ajSw.disabled = false; wKey = ""; drawW();
  });
  const wOn = h("div", {});   // everything that needs the radio on
  let aj = null, wSeq = 0, wf = null, wErr = "", wTimer = 0, wKey = "", scan = null, pick = null, offer = null;
  const wBusy = () => !!wf && (wf.step !== "idle" || wf.state === "connecting");
  const none = (v) => (v && v !== "-" ? v : "");
  const sigText = (n) => (n < 0 ? "not in range" : n + "%");
  const ago = (s) => (s < 0 ? "never used" : s < 60 ? "used just now" : s < 3600 ? "used " + Math.floor(s / 60) + " min ago" : s < 86400 ? "used " + Math.floor(s / 3600) + " h ago" : "used " + Math.floor(s / 86400) + " d ago");
  const stepText = (w) => w.step === "via" ? "Joining " + w.via + " first…" : w.step === "ts" ? "On " + w.via + ", waiting for Tailscale…"
    : w.step === "target" ? "Joining " + w.to + ", then waiting for Tailscale…" : w.step === "back" ? "Tailscale didn't come up on " + w.to + ": going back to " + w.via + "…" : "";
  // reached over Tailscale or the Wi-Fi LAN: a join without a via can cut this page off
  const dropWarn = (ssid) => {
    const v = jbw.words.via(), n = wf && wf.nets.find((x) => x.ssid === ssid);
    return (v === "via Tailscale" || v === "via Wi-Fi (LAN)") && !(n && wf.nets.some((x) => x.ssid === n.via)) && !(wf && wf.state === "up" && wf.ssid === ssid)
      ? "jbweb may drop if Tailscale doesn't come up on " + ssid + ". Connect anyway?" : "";
  };
  // forgetting the network cp0 is on (or the one it went via) can cut this page off the same way
  const forgetAsk = (ssid) => {
    const base = "Forget " + ssid + "? cp0 will stop joining it.", v = jbw.words.via(), cur = wf && wf.state === "up" ? wf.nets.find((x) => x.ssid === wf.ssid) : null;
    return (v === "via Tailscale" || v === "via Wi-Fi (LAN)") && cur && (cur.ssid === ssid || cur.via === ssid)
      ? base + " jbweb may drop if Tailscale doesn't come up on another network." : base;
  };
  const wDone = (r) => { wLoad(); return r; };

  function drawW() {
    const saved = wf ? wf.nets : [];
    const rows = saved.map((n) => [n.ssid, none(n.via), sigText(n.signal), ago(n.age), n.prio, n.auto]);
    const key = JSON.stringify([wf && [wf.state, wf.ssid, wf.signal, wf.step, wf.to, wf.via, wf.note, wf.ts], rows, wErr, offer, radioOn(), aj]);
    if (key === wKey) return;
    wKey = key;
    rSw.checked = radioOn(); wOn.hidden = !radioOn(); rOff.hidden = radioOn();
    if (!radioOn()) { wList.replaceChildren(); wOffer.replaceChildren(); return; }
    if (!wf) {
      wStat.textContent = wErr || "Checking…"; wTs.textContent = ""; wNote.hidden = true; wList.replaceChildren(); wOffer.replaceChildren();
      return;
    }
    const step = stepText(wf);
    wStat.textContent = step || (wf.state === "up" ? "Connected to " + wf.ssid + " · signal " + sigText(wf.signal) : wf.state === "connecting" ? "Joining…"
      : wf.state === "failed" ? "Couldn't join a network" : "Not connected to Wi-Fi");
    wTs.textContent = wf.ts ? "Tailscale: " + (TS_W[wf.ts.state] || wf.ts.state) : "";
    wNote.hidden = !wf.note;
    wNote.textContent = wf.note || "";
    ajRow.hidden = !aj;
    if (aj) {
      ajSw.checked = aj.wifi.on;
      const s = aj.wifi.state, orderNote = aj.wifi.order_set ? "" : "No order set: NetworkManager's own choice";
      ajLine.textContent = jbw.words.ajState(s, aj.wifi.name, "Wi-Fi");
      if (!aj.wifi.order_set && ["idle", "joining", "waiting"].includes(s)) ajLine.textContent += " · " + orderNote;
    }
    const ordered = saved.slice().sort((a, b) => (b.prio || 0) - (a.prio || 0)), hs = aj ? aj.wifi.hotspot : "", movable = ordered.filter((n) => n.ssid !== hs).map((n) => n.ssid);
    const move = (n, by) => {
      const i = movable.indexOf(n.ssid), list = movable.slice();
      [list[i], list[i + by]] = [list[i + by], list[i]];
      const b = ui.btn(by < 0 ? "↑" : "↓", "icon");
      b.setAttribute("aria-label", "Move " + n.ssid + (by < 0 ? " up" : " down"));
      b.disabled = wBusy() || !movable[i + by];
      ui.action(b, () => wApi("wifi-order", { ssids: list }).then(wDone), { busy: "Saving…" });
      return b;
    };
    wList.replaceChildren(...ordered.map((n) => {
      const on = wf.state === "up" && wf.ssid === n.ssid, via = none(n.via);
      const con = ui.btn("Connect"), fg = ui.btn("Forget", "danger");
      const sel = h("select", { "aria-label": "Via for " + n.ssid }, h("option", { value: "", text: "No via" }),
        ...saved.filter((o) => o.ssid !== n.ssid).map((o) => h("option", { value: o.ssid, text: "Via " + o.ssid })));
      sel.value = via;
      sel.addEventListener("change", async () => {
        sel.disabled = true;
        const r = await wApi("wifi-via", { ssid: n.ssid, via: sel.value });
        ui.toast(r.ok ? (sel.value ? n.ssid + " now joins via " + sel.value : n.ssid + " joins directly") : ui.errText(r), r.ok ? "ok" : "bad");
        wKey = ""; wLoad();   // the same list would not redraw: a failed change must rebuild the row
      });
      ui.action(con, () => wApi("wifi-connect", { ssid: n.ssid }).then(wDone), { busy: "Connecting…", done: "Connecting to " + n.ssid + "…", confirm: () => dropWarn(n.ssid), ok: "Connect" });
      ui.action(fg, () => wApi("wifi-forget", { ssid: n.ssid }).then(wDone), { busy: "Forgetting…", done: n.ssid + " forgotten", confirm: () => forgetAsk(n.ssid), ok: "Forget", danger: true });
      con.disabled = on || wBusy(); fg.disabled = wBusy(); sel.disabled = wBusy();
      const au = h("input", { type: "checkbox", role: "switch", "aria-label": "Auto-join " + n.ssid });
      au.checked = n.auto !== false; au.disabled = !!via || wBusy();
      au.addEventListener("change", async () => {
        au.disabled = true;
        const r = await wApi("wifi-auto", { ssid: n.ssid, on: au.checked });
        if (!r.ok) { ui.toast(ui.errText(r), "bad"); au.checked = !au.checked; }
        wKey = ""; wLoad();
      });
      return h("div", { class: "li" }, h("div", { class: "grow" }, h("span", { class: "t", text: n.ssid + (on ? " (connected)" : "") }),
        h("span", { class: "s muted", text: [sigText(n.signal), ago(n.age), via ? "goes via " + via : "", n.ssid === hs ? "placed by Uplink order" : "", via ? "joins through " + via + ": connect by hand" : ""].filter(Boolean).join(" · ") })),
      h("div", { class: "btns" }, n.ssid === hs ? null : move(n, -1), n.ssid === hs ? null : move(n, 1), h("label", {}, au, " Auto-join"), con, sel, fg));
    }));
    if (!saved.length) wList.append(h("p", { class: "muted", text: "No saved networks yet." }));
    drawOffer();
  }

  // after Save: join it now, by default via the network cp0 is on (keeps Tailscale reachable)
  function drawOffer() {
    wOffer.replaceChildren();
    if (!offer || !wf) return;
    const listed = wf.nets.some((n) => n.ssid === offer), cur = wf.state === "up" && wf.ssid !== offer && wf.nets.some((n) => n.ssid === wf.ssid) ? wf.ssid : "";
    const go = (viaName) => async () => {
      if (viaName) { const v = await wApi("wifi-via", { ssid: offer, via: viaName }); if (!v.ok) return v; }
      return wApi("wifi-connect", { ssid: offer }).then((r) => { if (r.ok) { offer = null; wKey = ""; } return wDone(r); });
    };
    const btns = [];
    if (cur) { const b = ui.btn("Connect now via " + cur, "primary"); ui.action(b, go(cur), { busy: "Connecting…", done: "Connecting to " + offer + " via " + cur + "…" }); btns.push(b); }
    const plain = ui.btn(cur ? "Connect now, no via" : "Connect now", cur ? "" : "primary");
    ui.action(plain, go(""), { busy: "Connecting…", done: "Connecting to " + offer + "…", confirm: () => dropWarn(offer), ok: "Connect" });
    const later = ui.btn("Not now", "", () => { offer = null; wKey = ""; drawW(); });
    btns.push(plain, later);
    for (const b of btns.slice(0, -1)) b.disabled = !listed || wBusy();
    wOffer.append(h("p", { text: listed ? "Saved " + offer + "." : "Saving " + offer + "…" }), h("div", { class: "btns" }, ...btns),
      cur ? h("p", { class: "note", text: "Via " + cur + " keeps Tailscale reachable: cp0 joins " + cur + " first, waits for Tailscale, then joins " + offer + ", and goes back to " + cur + " if Tailscale doesn't come up." }) : null);
  }

  function addPassword(ssidIn, secure) {
    const pw = h("input", { type: "password", name: "psk", maxlength: "63", autocomplete: "new-password", autocapitalize: "off", spellcheck: "false", "aria-label": "Wi-Fi password" });
    const eye = ui.btn("Show", "", () => { const s = pw.type === "password"; pw.type = s ? "text" : "password"; eye.textContent = s ? "Hide" : "Show"; });
    const save = h("button", { type: "submit", class: "primary", text: "Save" });
    const form = h("form", { class: "form" }, ssidIn ? ui.field("Network name", ssidIn) : h("p", { class: "t", text: pick.ssid }),
      secure ? ui.field(ssidIn ? "Password (empty if open)" : "Password", pw) : h("p", { class: "muted", text: "Open network: no password." }), secure ? eye : null,
      h("div", { class: "btns" }, ui.btn("Cancel", "", () => { pick = null; drawAdd(); }), save));
    ui.action(save, async () => {
      const ssid = ssidIn ? ssidIn.value : pick.ssid, body = { ssid };
      if (secure && pw.value) body.psk = pw.value;
      const r = await wApi("wifi-add", body);
      if (r.ok) { pw.value = ""; pick = null; scan = null; offer = ssid; wKey = ""; drawAdd(); wLoad(); }
      return r;
    }, { form, busy: "Saving…", done: "Network saved" });
    return form;
  }

  function drawAdd() {
    if (pick) { wAdd.replaceChildren(pick.hidden ? addPassword(h("input", { type: "text", name: "ssid", maxlength: "32", "aria-label": "Network name", autocapitalize: "off" }), true) : addPassword(null, pick.secure)); return; }
    const scanBtn = ui.btn("Scan for networks", "primary"), other = ui.btn("Other network…", "", () => { pick = { hidden: true }; drawAdd(); });
    ui.action(scanBtn, async () => {
      const r = await wApi("wifi-scan");
      if (r.ok) { scan = r.j.nets; drawAdd(); }
      return r;
    }, { busy: "Scanning…" });
    wAdd.replaceChildren(...[h("div", { class: "btns" }, scanBtn, other),
      scan ? ui.list(...scan.map((n) => (/[\u0000-\u001f\u007f�]/.test(n.ssid)
        ? ui.li({ title: n.ssid.replace(/[\u0000-\u001f\u007f]/g, "�"), sub: sigText(n.signal), end: "can't be added from here" })
        : ui.li({ title: n.ssid, sub: sigText(n.signal), end: n.secure ? "Secured" : "Open", onclick: () => { pick = { ssid: n.ssid, secure: n.secure }; drawAdd(); } }))), ...(scan.length ? [] : [h("p", { class: "muted", text: "No new networks in range." })])) : null].filter(Boolean));
  }

  async function wLoad() {
    clearTimeout(wTimer);
    const seq = ++wSeq, hid = document.visibilityState === "hidden", [r, a] = hid ? [null] : await Promise.all([wApi("wifi-state"), wApi("autojoin")]);
    if (r && seq === wSeq) { // an older answer that arrives late is dropped
      aj = a.ok ? a.j : null;
      wf = r.ok ? r.j : null; wErr = r.ok ? "" : ui.errText(r); drawW();
    }
    if (!wDead) wTimer = setTimeout(wLoad, wBusy() || (offer && !(wf && wf.nets.some((n) => n.ssid === offer))) ? 1500 : 4000);
  }
  let wDead = false;
  drawAdd();

  // ---- the CardputerZero screen's tabs: order and show/hide (jumpboxd's "tabs"); Connect first, Settings always shown ----
  const TABS = { conn: "Connect", status: "Status", ports: "Ports", wifi: "Wi-Fi", ts: "Tailscale", join: "Join", vlans: "VLANs", cyd: "CYD", settings: "Settings", mesh: "Mesh" };
  const tList = h("div", { class: "list" }, h("p", { class: "muted", text: "Loading…" }));
  let tabs = [];   // [{id, on}], conn first
  function drawTabs() {
    tList.replaceChildren(...tabs.map((t, i) => {
      const fixed = t.id === "conn" || t.id === "settings", name = TABS[t.id];
      const cb = h("input", { type: "checkbox", "aria-label": "Show " + name });
      cb.checked = t.on; cb.disabled = fixed;
      cb.addEventListener("change", () => { t.on = cb.checked; });
      const arrow = (by) => {
        const b = ui.btn(by < 0 ? "↑" : "↓", "icon", () => { [tabs[i], tabs[i + by]] = [tabs[i + by], tabs[i]]; drawTabs(); });
        b.setAttribute("aria-label", "Move " + name + (by < 0 ? " up" : " down"));
        b.disabled = t.id === "conn" || !tabs[i + by] || tabs[i + by].id === "conn";
        return b;
      };
      return ui.li({ title: name, end: h("span", { class: "btns" }, cb, arrow(-1), arrow(1)) });
    }));
  }
  function setTabs(saved) {
    const m = jbw.modules().find((x) => x.id === "cyd");
    // cyd: as the screen app has it, cydscreen installed (/run/cydscreen, made at boot), running or not
    const here = (id) => (id === "mesh" ? jbw.edition === "private" : id === "cyd" ? !!(m && m.status && (m.status.running || m.status.installed)) : true);
    const all = Object.keys(TABS).filter(here);
    saved = saved.filter((id) => TABS[id]);   // [] (jumpboxd's "-", unset): every tab here, in the default order
    tabs = !saved.length ? all.map((id) => ({ id, on: true }))
      : saved.map((id) => ({ id, on: true })).concat(all.filter((id) => !saved.includes(id)).map((id) => ({ id, on: id === "conn" || id === "settings" })));
    drawTabs();
  }
  const tSave = ui.btn("Save tabs", "primary");
  ui.action(tSave, async () => {
    const list = tabs.filter((t) => t.on).map((t) => t.id);   // exact: jumpboxd shows just these
    const r = await api("/api/m/jumpbox/tabs", { tabs: list });
    if (r.ok) setTabs(r.j.tabs);
    return r;
  }, { busy: "Saving…", done: "Screen tabs saved" });
  (async () => {
    const r = await api("/api/m/jumpbox/tabs", {});
    if (r.ok) setTabs(r.j.tabs); else tList.replaceChildren(h("p", { class: "muted", text: ui.errText(r) }));   // e.g. an older jumpboxd without tabs
  })();

  async function load() {
    const r = await api("/api/m/jumpbox/status");
    st = r.ok ? r.j : { service: "down", text: "JumpBox is not reachable." };
    render(); syncVia();
  }
  const off = jbw.on("jumpbox", (e) => { st = JSON.parse(e.data); render(); syncVia(); });
  rOff.append(h("p", { text: "Wi-Fi is off" }), h("div", { class: "btns" }, turnOn));
  wOn.append(wStat, wTs, wNote, h("h3", { text: "Preferred networks" }), ajRow, wList, h("h3", { text: "Add a network" }), wAdd, wOffer);
  let wCard;
  root.append(ui.head({ title: "JumpBox", sub: "Hotspot, VLAN profiles, QR join & Reach",
    acts: [ui.iconBtn("sliders", "JumpBox settings", () => ui.settingsSheet("jumpbox", "JumpBox", { onSaved: load }))] }),
  bar, note, ui.tiles(tSsid, tClients, tWifi, tTs),
  ui.cols(wCard = ui.card("cp0's Wi-Fi", h("div", { class: "li" }, h("label", { class: "grow" }, rSw, " Wi-Fi")), rOff, wOn), ui.card("Clients", clients), ui.card("VLAN profiles", profs), jbw.modules().some((m) => m.id === "reach" && m.enabled) ? ui.card("Reach (Ping / Trace)", rForm) : null,
    ui.card("Add profile", addForm()), ui.card("Join by QR", h("p", { class: "muted", text: "Phones scan this to join the hotspot." }), qrBtn, wifi),
    ui.card("Screen tabs", h("p", { class: "muted", text: "The tabs on cp0's screen, in this order. Connect stays first; Settings is always shown." }), tList, h("div", { class: "btns" }, tSave))));
  if (jbw.want === "jumpbox:wifi") { delete jbw.want; if (wCard.scrollIntoView) wCard.scrollIntoView(); }   // Home's Wi-Fi tile
  load();
  wLoad();
  return () => { rDead = true; wDead = true; clearTimeout(wTimer); off(); };
});
