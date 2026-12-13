"use strict";
// Set up (the Connect wizard): one card per step (password, Bluetooth, Wi-Fi, Tailscale, uplink order, auto-find, summary),
// each saving and testing through the real APIs. Progress is kept on cp0 (/api/m/setup/progress), so the wizard opens
// where it was left and the Cardputer shows the same steps. A link shows "works" only after its test passed on this page.
jbw.page("setup", (root) => {
  const { h, api, ui } = jbw;
  const PAGES = ["password", "bluetooth", "wifi", "tailscale", "order", "autofind", "summary"];
  const TITLE = { password: "Set your password", bluetooth: "Bluetooth", wifi: "Wi-Fi", tailscale: "Tailscale", order: "Uplink order",
    autofind: "Auto-find", summary: "Summary" };
  const DONE = { link: "Signed in", password: "Password", bluetooth: "Bluetooth", wifi: "Wi-Fi", tailscale: "Tailscale", order: "Uplink order", autofind: "Auto-find" };
  const KIND = { ethernet: "Ethernet", wifi: "Wi-Fi", "phone-hotspot": "Phone's hotspot", "phone-bt": "Phone's Bluetooth internet" };
  // the Bluetooth test can only see that some device is on pan0 (CSP keeps the page from fetching 10.78.0.1 itself)
  const LABEL = Object.assign({ bluetooth: "A device joined this JumpBox's Bluetooth network", tailscale: "Tailscale" }, KIND);
  const WHY = { "no code method": "your phone asked for a PIN; this JumpBox only pairs by comparing a 6-digit code",
    "window closed": "the JumpBox wasn't discoverable: tap Make discoverable first", "another pairing pending": "another phone was pairing at the same time",
    "timed out": "nobody confirmed the code in time", rejected: "the code was rejected" };
  const WARN = "trying… your phone will reconnect to the JumpBox hotspot in a few seconds";
  const NOT_ON_PAN = "no device is on this JumpBox's Bluetooth network yet: in your phone's Bluetooth settings, tap the JumpBox and turn on Internet access";
  const IPHONE = /iPhone|iPad/.test((navigator && navigator.userAgent) || "");
  const results = {};   // link -> {ok, why}: the tests run on this page only
  const lines = {};     // link -> [[element, label]] showing its result
  const body = h("div", { class: "sect" });
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  let prog = null, dead = false, poll = 0;

  const resText = (k) => (results[k] ? (results[k].ok ? "works" : "doesn't work: " + results[k].why) : "not tested");
  function line(k, label = LABEL[k]) {
    const e = h("p", { class: "s", role: "status", text: label + ": " + resText(k) });
    (lines[k] = lines[k] || []).push([e, label]);
    return e;
  }
  function setResult(k, ok, why, say) {
    if (say == null) results[k] = { ok, why };
    for (const [e, label] of lines[k] || []) {
      e.textContent = label + ": " + (say == null ? resText(k) : say);
      ui.tone(e, say == null ? (ok ? "ok" : "bad") : "warn");
    }
    if (ok && say == null && DONE[k] && !prog.done[k]) save({ done: { [k]: true } });
  }
  async function save(b) {
    const r = await api("/api/m/setup/progress", b);
    if (r.ok) prog = r.j;
    return r;
  }
  const go = async (step) => { await save({ step }); draw(); };
  const btn = (label, fn, o = {}) => { const b = ui.btn(label, o.cls || ""); ui.action(b, fn, o); return b; };

  // uplink try: say it first, then wait for the page to come back (the hotspot blinks) and for the uplink to be that kind
  async function tryLink(kind) {
    setResult(kind, false, null, WARN);
    const r = await api("/api/m/setup/try", { kind });
    if (!r.ok) { setResult(kind, false, ui.errText(r)); return r; }
    for (let i = 0; i < 30 && !dead; i++) {
      await sleep(2000);
      if (dead || !(await api("/api/ping", undefined, { timeout: 5000 })).ok) continue;
      const u = await api("/api/m/setup/uplink", {});
      if (u.ok && u.j.current === kind) { setResult(kind, true); return { ok: true }; }
    }
    const u = await api("/api/m/setup/uplink", {});
    setResult(kind, false, u.ok ? u.j.reason || "not in use" : ui.errText(u));
    return { ok: true };
  }

  // ---- the live tests ----
  const TESTS = {
    bluetooth: async () => {
      const r = await api("/api/bluetooth/state");
      setResult("bluetooth", r.ok && r.j.pan && r.j.pan.clients.length > 0, r.ok ? NOT_ON_PAN : ui.errText(r));
    },
    wifi: async () => {
      const r = await api("/api/m/jumpbox/wifi-state", {});
      setResult("wifi", r.ok && r.j.state === "up", r.ok ? (r.j.note && r.j.note !== "-" ? r.j.note : "not connected (" + r.j.state + ")") : ui.errText(r));
    },
    "phone-hotspot": () => tryLink("phone-hotspot"),
    "phone-bt": () => tryLink("phone-bt"),
    tailscale: async () => {
      const r = await api("/api/m/tailscale/state");
      setResult("tailscale", r.ok && r.j.state === "Running", r.ok ? "not connected (" + r.j.state + ")" : ui.errText(r));
    },
  };
  const testBtn = (k, label = "Test") => btn(label, async () => { await TESTS[k](); return { ok: true }; }, { busy: "Testing…" });

  // ---- the cards ----
  const CARDS = {
    password: () => {
      const a = h("input", { type: "password", autocomplete: "new-password" }), b = h("input", { type: "password", autocomplete: "new-password" });
      return [h("p", { text: "Pick the password for this page (8 characters or more). Saving it logs out every other browser." }),
        ui.field("New password", a), ui.field("Again", b),
        h("div", { class: "btns" }, btn("Save password", async () => {
          if (a.value !== b.value) return { ok: false, j: { err: "The two passwords don't match." } };
          const r = await api("/api/m/setup/password", { new: a.value });
          if (r.ok) { a.value = b.value = ""; await save({ done: { password: true } }); }
          return r;
        }, { cls: "primary", busy: "Saving…", done: "Password saved" }))];
    },
    bluetooth: () => {
      if (IPHONE) return [h("p", { text: "An iPhone can't join the JumpBox's Bluetooth network (iOS doesn't offer it), so this step is skipped. Reach the JumpBox over its Wi-Fi hotspot instead." }),
        h("p", { class: "s muted", text: "Bluetooth: not available on iPhone" })];
      const live = h("div", {}), tether = h("div", {});
      async function refresh() {
        clearTimeout(poll);
        const [s, d] = await Promise.all([api("/api/bluetooth/state"), api("/api/bluetooth/diag")]);
        if (dead || !body.contains(live)) return;
        const kids = [];
        if (s.ok && s.j.pairing) kids.push(h("p", { text: "Does your phone show " + s.j.pairing.code + "?" }), h("div", { class: "btns" },
          btn("Yes, they match", () => confirm(true), { cls: "primary" }), btn("No", () => confirm(false))));
        else if (s.ok && s.j.discoverable) kids.push(h("p", { class: "s", text: "Discoverable for " + s.j.discoverable + " s: pick the JumpBox in your phone's Bluetooth settings." }));
        const last = d.ok && (d.j.last_refusals || []).slice(-1)[0];
        if (last && Date.now() / 1000 - last.t < 600) {
          const why = WHY[last.why] || (/^failed: /.test(last.why) ? "pairing failed (" + last.why.slice(8) + ")" : last.why);
          kids.push(h("p", { class: "err", text: "Pairing didn't finish: " + why + "." }));
        }
        live.replaceChildren(...kids);
        const phones = d.ok ? (d.j.paired || []).filter((p) => p.can_tether) : [];
        if (phones.length && !tether.children.length) tether.append(...phones.map((p) => h("div", {},
          h("p", { class: "s", text: p.name + " can share its internet with the JumpBox." }),
          btn("Use my phone's Bluetooth internet", async () => {
            const r = await api("/api/m/setup/phone-bt", { mac: p.mac });
            return r.ok ? tryLink("phone-bt") : r;
          }, { busy: "Connecting…" }))), line("phone-bt"));
        poll = setTimeout(refresh, 2000);
      }
      async function confirm(accept) {
        const r = await api("/api/bluetooth/confirm", { accept });
        refresh();
        return r;
      }
      refresh();
      return [h("p", { text: "Pair your phone with the JumpBox, then join its Bluetooth network: on Android, tap the JumpBox in Bluetooth settings and turn on Internet access." }),
        h("div", { class: "btns" }, btn("Make discoverable", async () => { const r = await api("/api/bluetooth/discoverable", {}); refresh(); return r; })),
        live, h("div", { class: "btns" }, testBtn("bluetooth")), line("bluetooth"), tether];
    },
    wifi: () => {
      const ssid = h("input", { type: "text", maxlength: "32", autocomplete: "off" }), psk = h("input", { type: "password", autocomplete: "off" });
      const found = h("div", { class: "btns" });
      const hs = h("input", { type: "text", name: "hs-ssid", maxlength: "32", autocomplete: "off" }), hsPsk = h("input", { type: "password", autocomplete: "off" });
      return [h("p", { text: "A Wi-Fi network the JumpBox can use for internet." }),
        h("div", { class: "btns" }, btn("Scan", async () => {
          const r = await api("/api/m/jumpbox/wifi-scan", {});
          if (r.ok) found.replaceChildren(...r.j.nets.map((n) => ui.btn(n.ssid, "", () => { ssid.value = n.ssid; psk.focus(); })));
          return r;
        }, { busy: "Scanning…" })), found,
        ui.field("Network name", ssid), ui.field("Password (empty for an open network)", psk),
        h("div", { class: "btns" }, btn("Add network", async () => {
          const r = await api("/api/m/jumpbox/wifi-add", { ssid: ssid.value, psk: psk.value });
          if (r.ok) await save({ done: { wifi: true } });
          return r;
        }, { cls: "primary", busy: "Adding…", done: "Network added" }), testBtn("wifi", "Test Wi-Fi")), line("wifi"),
        h("h3", { text: "My phone's hotspot" }),
        h("p", { class: "s muted", text: "Turn on your phone's hotspot and type its name and password exactly as the phone shows them." }),
        ui.field("Hotspot name", hs), ui.field("Hotspot password", hsPsk),
        h("div", { class: "btns" }, btn("Save phone's hotspot", () => api("/api/m/setup/phone-hotspot", { ssid: hs.value, psk: hsPsk.value }),
          { busy: "Saving…", done: "Phone's hotspot saved" }), testBtn("phone-hotspot", "Try my phone's hotspot")), line("phone-hotspot")];
    },
    tailscale: () => {
      const box = h("div", {}, h("p", { class: "muted", text: "Checking…" }));
      async function load() {
        const r = await api("/api/m/tailscale/state");
        if (dead) return;
        if (!r.ok) { box.replaceChildren(h("p", { class: "err", text: r.status === 404 ? "The Tailscale module is off: turn it on under System." : ui.errText(r) })); return; }
        const kids = [h("p", { role: "status", text: "Tailscale: " + (r.j.installed ? r.j.state : "not installed") })];
        if (/^https:\/\//.test(r.j.login_url || "")) {
          kids.push(h("p", {}, h("a", { href: r.j.login_url, target: "_blank", rel: "noopener", text: r.j.login_url })),
            h("p", { class: "note", text: "Open the link, or scan the code with another device, and log in." }));
        } else if (["NeedsLogin", "NoState"].includes(r.j.state)) kids.push(btn("Log in", async () => {
          const x = await api("/api/m/tailscale/login", {});
          if (x.ok) await load();   // the login link may already be there
          return x;
        }, { cls: "primary", busy: "Starting login…", done: "Login started: Test Tailscale shows the link once it's ready" }));
        box.replaceChildren(...kids);
        if (/^https:\/\//.test(r.j.login_url || "")) qr(box, r.j.login_url);   // after: it prepends to the box
      }
      load();
      return [h("p", { text: "Tailscale lets you reach this JumpBox from anywhere." }), box,
        h("div", { class: "btns" }, btn("Test Tailscale", async () => { await TESTS.tailscale(); await load(); return { ok: true }; }, { busy: "Testing…" })),
        line("tailscale"),
        h("p", {}, h("a", { href: "#m/tailscale", text: "Open the Tailscale page" }))];
    },
    order: () => {
      const list = h("div", { class: "list" }), info = h("p", { class: "s muted" });
      let order = [];
      const move = (i, by) => { const o = order.slice(); [o[i], o[i + by]] = [o[i + by], o[i]]; order = o; rows(); };
      const arrow = (label, i, by) => { const b = ui.btn(by < 0 ? "↑" : "↓", "icon", () => move(i, by)); b.setAttribute("aria-label", label); b.disabled = !order[i + by]; return b; };
      function rows() {
        list.replaceChildren(...order.map((k, i) => ui.li({ title: KIND[k] || k, end: h("span", { class: "btns" },
          arrow("Move " + (KIND[k] || k) + " up", i, -1), arrow("Move " + (KIND[k] || k) + " down", i, 1)) })));
      }
      (async () => {
        const r = await api("/api/m/setup/uplink", {});
        if (dead) return;
        if (!r.ok) { info.textContent = ui.errText(r); return; }
        order = r.j.order;
        info.textContent = "Now using: " + (KIND[r.j.current] || "nothing") + (r.j.in_range.length ? " · in range: " + r.j.in_range.map((k) => KIND[k] || k).join(", ") : "");
        rows();
      })();
      return [h("p", { text: "The JumpBox uses the first of these that is in range. Move your favourite to the top." }), info, list,
        h("div", { class: "btns" }, btn("Save order", async () => {
          const r = await api("/api/m/setup/order", { order });
          if (r.ok) { order = r.j.order; rows(); await save({ done: { order: true } }); }
          return r;
        }, { cls: "primary", busy: "Saving…", done: "Order saved" }))];
    },
    autofind: () => {
      const on = h("input", { type: "checkbox" }), every = h("input", { type: "number", min: "30", max: "600", inputmode: "numeric" }), pre = h("input", { type: "checkbox" });
      const form = h("div", {}, h("p", { class: "muted", text: "Loading…" }));
      (async () => {
        const r = await api("/api/m/setup/uplink", {});
        if (dead) return;
        if (!r.ok) { form.replaceChildren(h("p", { class: "err", text: ui.errText(r) })); return; }
        on.checked = r.j.autofind; every.value = r.j.autofind_every == null ? 60 : r.j.autofind_every; pre.checked = r.j.autofind_preempt;
        form.replaceChildren(ui.field("Find an uplink by itself", on), ui.field("Look every (seconds, 30-600)", every),
          ui.field("Move to a better uplink even while one is in use", pre));
      })();
      return [h("p", { text: "Auto-find joins the best uplink in range, in your order, when the one in use goes away." }), form,
        h("div", { class: "btns" }, btn("Save auto-find", async () => {
          const r = await api("/api/m/setup/autofind", { on: on.checked, every: Number(every.value), preempt: pre.checked });
          if (r.ok) await save({ done: { autofind: true } });
          return r;
        }, { cls: "primary", busy: "Saving…", done: "Auto-find saved" }))];
    },
    summary: () => {
      const list = h("div", { class: "list" }, h("p", { class: "muted", text: "Checking…" }));
      (async () => {
        const [u, w] = await Promise.all([api("/api/m/setup/uplink", {}), api("/api/m/jumpbox/wifi-state", {})]);
        if (dead) return;
        const has = { bluetooth: !prog.skipped.includes("bluetooth"), wifi: w.ok && w.j.nets.length > 0, "phone-hotspot": u.ok && !!u.j.phone_hotspot,
          "phone-bt": u.ok && !!u.j.phone_bt, tailscale: !!prog.done.tailscale };
        const rows = Object.keys(TESTS).filter((k) => has[k]).map((k) => (k === "bluetooth" && IPHONE
          ? h("div", { class: "li" }, h("span", { class: "grow", text: "Bluetooth: not available on iPhone" }))
          : h("div", { class: "li" }, h("span", { class: "grow" }, line(k)), testBtn(k))));
        list.replaceChildren(...(rows.length ? rows : [h("p", { class: "muted", text: "No links set up yet." })]));
      })();
      return [h("p", { text: "Test each link once. A link counts only after its test here." }), list,
        h("div", { class: "btns" }, btn("Finish", async () => {
          const r = await api("/api/m/setup/finish", {});
          if (r.ok) location.hash = "#";
          return r;
        }, { cls: "primary", busy: "Finishing…", done: "All set" }))];
    },
  };

  async function qr(box, url) {   // as the Tailscale page draws it; no QR: the link still works
    try {
      if (!window.qrcodegen) await new Promise((ok, no) => {
        const s = h("script", { src: "/static/vendor/qrcodegen.js" });
        s.onload = ok; s.onerror = no; document.head.append(s);
      });
      const cv = h("canvas", { "aria-label": "Tailscale login QR code" });
      qrcodegen.QrCode.encodeText(url, qrcodegen.QrCode.Ecc.MEDIUM).drawCanvas(6, 4, cv);
      box.prepend(h("div", { class: "qr" }, cv));
    } catch (e) { /* the link is there */ }
  }

  function draw() {
    clearTimeout(poll);
    for (const k in lines) delete lines[k];
    const step = PAGES.includes(prog.step) ? prog.step : "password", i = PAGES.indexOf(step);
    const done = Object.keys(DONE).filter((k) => prog.done[k]).map((k) => DONE[k]);
    const nav = [i > 0 ? ui.btn("Back", "", () => go(PAGES[i - 1])) : null];
    if (step !== "summary") nav.push(ui.btn("Skip", "", async () => { await save({ skipped: [...new Set([...prog.skipped, step])] }); go(PAGES[i + 1]); }),
      ui.btn("Next", "primary", () => go(PAGES[i + 1])));
    body.replaceChildren(h("p", { class: "s muted", text: "Step " + (i + 1) + " of " + PAGES.length + (done.length ? " · Done: " + done.join(", ") : "") }),
      ui.card(TITLE[step], ...CARDS[step]()), h("div", { class: "btns" }, ...nav));
  }

  root.append(ui.head({ title: "Set up", sub: "Connect your phone and this JumpBox" }), body);
  (async () => {
    const r = await api("/api/m/setup/progress");
    if (dead) return;
    if (!r.ok) { body.replaceChildren(h("p", { class: "err", text: ui.errText(r) })); return; }
    prog = r.j;
    draw();
  })();
  return () => { dead = true; clearTimeout(poll); };
});
