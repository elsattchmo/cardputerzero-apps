"use strict";
// Net tools page: recon and diagnostics from the Kali toolbox (module nettools). Pick a tool, fill its form, Run; the
// progress lines come over SSE ("nettools"), the result is drawn as tables and the raw output sits in a collapsible
// block. One run at a time, Stop kills it; History re-opens the last 20 results. Wi-Fi is the CYD page's scan/monitor.
jbw.page("nettools", (root) => {
  const { h, api, ui } = jbw;
  let dead = false, data = null, tool = "find", curId = null;
  const TOOLS = [["find", "Find devices"], ["ports", "Port scan"], ["tls", "TLS / certificate"], ["web", "Web check"], ["dns", "DNS"],
    ["whois", "Whois"], ["mtr", "Path (MTR)"], ["sweep", "Ping sweep"], ["netbios", "NetBIOS names"], ["wifi", "Wi-Fi (CYD radio)"]];
  const NAME = Object.fromEntries(TOOLS);
  const inp = (ph, o) => h("input", Object.assign({ placeholder: ph, "aria-label": ph, autocomplete: "off", autocapitalize: "off", spellcheck: "false", maxlength: "253" }, o || {}));
  const sel = (opts, v) => { const s = h("select", {}, ...opts.map(([k, t]) => h("option", { value: k, text: t }))); s.value = v; return s; };
  const bar = (pct, t) => { const i = h("i"); i.style.width = Math.max(0, Math.min(100, pct)) + "%"; return h("span", { class: "hb" + (t ? " " + t : "") }, i); };
  const when = (t) => new Date(t * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  const kv = (pairs) => h("dl", { class: "kv" }, ...pairs.filter(([, v]) => v != null && v !== "").flatMap(([k, v]) => [h("dt", { text: k }), typeof v === "object" ? h("dd", {}, v) : h("dd", { text: String(v) })]));

  // ---- status: what runs, its progress, Stop ----
  const stText = h("p", { role: "status", text: "Nothing running." });
  const stopBtn = ui.btn("Stop", "danger");
  stopBtn.hidden = true;
  ui.action(stopBtn, () => api("/api/m/nettools/stop", {}), { busy: "Stopping…", done: "Stopped" });
  const status = ui.bar(stText, stopBtn);
  const live = h("pre", { class: "out", hidden: "" });

  // ---- forms ----
  const subnetBox = () => {
    const e = inp("192.0.2.0/255.255.255.0", { maxlength: "40" });
    const picks = h("div", { class: "btns" });
    e.fillDefaults = () => {
      const s = (data && data.subnets) || [];
      if (!e.value && s.length) e.value = s[0].subnet;
      picks.replaceChildren(...s.map((x) => ui.btn(x.iface + " " + x.subnet, "quiet", () => { e.value = x.subnet; })));
    };
    e.wrap = h("div", {}, ui.field("Subnet", e, "network/full dotted mask, at most 255.255.0.0"), picks);
    return e;
  };
  const forms = {};
  const F = (id, fields, values) => { forms[id] = { fields, values }; };
  const fSub = subnetBox();
  F("find", [fSub.wrap], () => ({ subnet: fSub.value.trim() }));
  const pTgt = inp("host, IP, or network/mask"), pProf = sel([["quick", "Quick (top 100 ports)"], ["common", "Common (top 1000)"], ["all", "All (1-65535, slow)"], ["custom", "Custom list"]], "quick");
  const pPorts = inp("22,80,443,8000-8100", { maxlength: "600" }), pSv = h("input", { type: "checkbox" });
  const pPortsF = ui.field("Ports", pPorts);
  pPortsF.hidden = true;
  pProf.addEventListener("change", () => { pPortsF.hidden = pProf.value !== "custom"; });
  F("ports", [ui.field("Target", pTgt, "one host, or a network/mask like 192.0.2.0/255.255.255.0"), ui.field("Ports", pProf), pPortsF, ui.field("Service versions (slower)", pSv)],
    () => ({ target: pTgt.value.trim(), profile: pProf.value, ports: pPorts.value.trim(), versions: pSv.checked }));
  const tHost = inp("example.com or 192.0.2.1"), tPort = h("input", { type: "number", min: "1", max: "65535", inputmode: "numeric" });
  tPort.value = "443";
  F("tls", [ui.field("Host", tHost), ui.field("Port", tPort)], () => ({ host: tHost.value.trim(), port: Number(tPort.value) }));
  const wUrl = inp("https://192.0.2.1/", { maxlength: "300", type: "url" });
  F("web", [ui.field("URL", wUrl)], () => ({ url: wUrl.value.trim() }));
  const dName = inp("example.com (an IP for PTR)"), dType = sel(["A", "AAAA", "MX", "TXT", "NS", "CNAME", "SOA", "PTR"].map((t) => [t, t]), "A"), dSrv = inp("server IP (optional)", { maxlength: "15" });
  F("dns", [ui.field("Name", dName), ui.field("Type", dType), ui.field("DNS server", dSrv, "empty: cp0's own resolver")],
    () => Object.assign({ name: dName.value.trim(), type: dType.value }, dSrv.value.trim() ? { server: dSrv.value.trim() } : {}));
  const qWho = inp("example.com or 203.0.113.8");
  F("whois", [ui.field("Domain or IP", qWho)], () => ({ query: qWho.value.trim() }));
  const mHost = inp("203.0.113.1 or example.com");
  F("mtr", [ui.field("Host", mHost, "10 probes per hop")], () => ({ host: mHost.value.trim() }));
  const sSub = subnetBox();
  F("sweep", [sSub.wrap], () => ({ subnet: sSub.value.trim() }));
  const nSub = subnetBox();
  F("netbios", [nSub.wrap], () => ({ subnet: nSub.value.trim() }));

  const picker = h("div", { class: "seg wrap", role: "group", "aria-label": "Tool" });
  const formBox = h("div", { class: "sect" });
  const runBtn = h("button", { type: "submit", class: "primary", text: "Run" });
  const form = h("form", { class: "form" }, formBox, runBtn);
  ui.action(runBtn, async () => {
    const r = await api("/api/m/nettools/run", Object.assign({ tool }, forms[tool].values()));
    if (r.ok) { curId = r.j.id; live.textContent = ""; live.hidden = false; resultBox.replaceChildren(); refresh(); }
    return r;
  }, { form, busy: "Starting…", done: () => NAME[tool] + " started" });

  function pick(id) {
    tool = id;
    for (const b of picker.children) b.setAttribute("aria-pressed", String(b.getAttribute("data-id") === id));
    if (id === "wifi") {
      formBox.replaceChildren(h("p", { text: "Wi-Fi uses the CYD's own radio: its scan and listen-only monitor are on the CYD screen page." }),
        h("a", { class: "btn", href: "#m/cyd", text: "Open the CYD page" }));
      runBtn.hidden = true;
      return;
    }
    const t = data && data.tools[id];
    if (t && !t.installed) {
      formBox.replaceChildren(h("p", { class: "err", text: t.binary + " not installed (sudo apt install " + t.package + ")" }));
      runBtn.hidden = true;
      return;
    }
    formBox.replaceChildren(...forms[id].fields);
    runBtn.hidden = false;
  }
  picker.append(...TOOLS.map(([id, t]) => { const b = h("button", { type: "button", text: t, "aria-pressed": "false", "data-id": id }); b.addEventListener("click", () => pick(id)); return b; }));

  // ---- results ----
  const resultBox = h("div", { class: "sect" });
  const SHOW = {
    find: (r) => [h("p", { text: (r.up == null ? r.hosts.length : r.up) + " up of " + (r.total || "?") + (r.elapsed ? " · " + r.elapsed + " s" : "") }),
      ui.table(["IP", "Hostname", "MAC", "Vendor", "Latency"], r.hosts.map((x) => [x.ip, x.name, x.mac || "not known (not on cp0's link)", x.vendor, x.latency_ms == null ? null : x.latency_ms + " ms"]))],
    ports: (r) => [h("p", { text: (r.up == null ? r.hosts.length : r.up) + " host(s) up of " + (r.total || "?") + (r.elapsed ? " · " + r.elapsed + " s" : "") }),
      ...(r.hosts.length ? r.hosts.flatMap((x) => [h("h3", { text: x.ip + (x.name ? " (" + x.name + ")" : "") }),
        x.ports.length ? ui.table(["Port", "Proto", "State", "Service", "Version"], x.ports.map((p) => [p.port, p.proto, ui.pill(p.state, p.state === "open" ? "ok" : "idle"), p.service, p.version]))
          : h("p", { class: "muted", text: "No open ports in this list." })]) : [h("p", { class: "muted", text: "No host answered." })])],
    tls: (r) => {
      const c = r.cert, out = [];
      if (r.state && r.state !== "open") out.push(h("p", { class: "err", text: "Port is " + r.state + "." }));
      if (c) {
        const days = c.days_left == null ? null : h("span", { class: c.days_left < 30 ? "red" : "", text: c.days_left < 0 ? "expired " + -c.days_left + " days ago" : c.days_left + " days left" });
        out.push(kv([["Subject", c.subject], ["Issuer", c.issuer], ["Valid from", c.not_before], ["Valid until", c.not_after], ["Expires", days],
          ["Key", c.key], ["Signature", c.sig], ["Names (SAN)", c.sans.join(", ")]]));
      } else out.push(h("p", { class: "muted", text: "No certificate read (not TLS on this port?)." }));
      if (r.protocols.length) {
        out.push(h("h3", { text: "Protocols" + (r.least ? " · weakest cipher grade " + r.least : "") }),
          ui.table(["Protocol", "Grade", "Ciphers"], r.protocols.map((p) => [p.name, ui.pill(p.grade || "?", p.grade === "A" ? "ok" : p.grade === "B" ? "warn" : "bad"), p.ciphers.length])));
        for (const p of r.protocols) out.push(h("details", {}, h("summary", { text: p.name + " ciphers" }),
          ui.table(["Cipher", "Key exchange", "Grade"], p.ciphers.map((x) => [x.name, x.kex, x.grade]))));
      }
      return out;
    },
    web: (r) => [kv([["Status", r.status == null ? "no answer" : r.status + " " + (r.reason || "")], ["Title", r.title], ["Server", r.server],
      ["Port", r.port_state], ["Methods", r.methods.join(" ")]]),
    h("h3", { text: "Security headers" }),
    ui.table(["Header", ""], [...r.present.map((x) => [x, ui.pill("present", "ok")]), ...r.missing.map((x) => [x, ui.pill("missing", "warn")])]),
    h("details", {}, h("summary", { text: "All headers" }), ui.table(["Header", "Value"], Object.entries(r.headers || {})))],
    dns: (r) => [h("p", { text: "Status: " + (r.status || "?") }), ui.table(["Name", "TTL", "Type", "Data"], r.records.map((x) => [x.name, x.ttl, x.type, x.data]))],
    whois: (r) => [Object.keys(r).length > 1 || r.name_servers.length ? kv([["Registrar", r.registrar], ["Organisation", r.org], ["Network", r.netrange], ["Net name", r.netname],
      ["Country", r.country], ["Created", r.created], ["Updated", r.updated], ["Expires", r.expires], ["Name servers", r.name_servers.join(", ")]])
      : h("p", { class: "muted", text: "No known fields found: see the raw output." })],
    mtr: (r) => [h("p", { text: "To " + (r.dst || "?") }), ui.table(["Hop", "Host", "Loss", "Avg", "Best", "Worst"], r.hops.map((x) => {
      const worst = Math.max(1, ...r.hops.map((y) => y.worst || 0));
      return [x.hop, x.host, h("span", {}, bar(x.loss, x.loss >= 50 ? "bad" : x.loss > 0 ? "warn" : ""), " " + x.loss + " %"),
        h("span", {}, bar((x.avg / worst) * 100), " " + x.avg + " ms"), x.best + " ms", x.worst + " ms"];
    }))],
    sweep: (r) => [h("p", { text: r.count + " of " + r.total + " addresses answered" }), h("p", {}, bar((r.count / Math.max(1, r.total)) * 100)),
      ui.table(["Alive"], r.alive.map((x) => [x]))],
    netbios: (r) => [ui.table(["IP", "Name", "Server", "User", "MAC"], r.hosts.map((x) => [x.ip, x.name, x.server ? "yes" : "no", x.user, x.mac]))],
  };
  function showRun(run) {
    const head = h("p", { class: "muted", text: NAME[run.tool] + " · " + Object.entries(run.args || {}).map(([k, v]) => k + " " + v).join(" · ")
      + " · " + when(run.start) + (run.dur != null ? " · " + run.dur + " s" : "") + " · by " + run.who });
    const kids = [head];
    if (run.err) kids.push(h("p", { class: run.state === "stopped" ? "note" : "err", text: run.err }));
    if (run.result) {
      try { kids.push(...SHOW[run.tool](run.result)); } catch (e) { kids.push(h("p", { class: "err", text: "Couldn't show this result." })); }
    }
    if (run.raw) kids.push(h("details", {}, h("summary", { text: "Raw output" }), h("pre", { class: "out", text: run.raw })));
    resultBox.replaceChildren(ui.card("Result", ...kids));
  }
  async function open(id) {
    const r = await api("/api/m/nettools/run?id=" + id);
    if (r.ok) showRun(r.j); else ui.toast(ui.errText(r), "bad");
  }

  // ---- history ----
  const hist = h("div", { class: "list" });
  function renderHist() {
    const rows = (data && data.history) || [];
    hist.replaceChildren(...rows.map((x) => ui.li({ title: NAME[x.tool] + " · " + Object.values(x.args || {}).join(" "),
      sub: when(x.start) + " · " + x.state + (x.dur != null ? " · " + x.dur + " s" : "") + " · " + x.who, onclick: () => open(x.id) })));
    if (!rows.length) hist.append(h("p", { class: "muted", text: "No runs yet." }));
  }

  async function refresh() {
    const r = await api("/api/m/nettools/data");
    if (dead) return;
    if (!r.ok) { stText.textContent = ui.errText(r); return; }
    data = r.j;
    const c = data.current;
    stText.textContent = c ? NAME[c.tool] + " running since " + when(c.start) : "Nothing running.";
    status.tone(c ? "live" : "idle");
    stopBtn.hidden = !c;
    if (c && !curId) { curId = c.id; live.hidden = false; live.textContent = c.raw || ""; }
    for (const s of [fSub, sSub, nSub]) s.fillDefaults();
    pick(tool);
    renderHist();
  }
  const off = jbw.on("nettools", (e) => {
    const d = JSON.parse(e.data);
    if (d.id !== curId) return;
    if (d.lines.length) {
      live.hidden = false;
      live.textContent = (live.textContent + d.lines.join("\n") + "\n").slice(-20000);
      live.scrollTop = live.scrollHeight;
    }
    if (d.end) { live.hidden = true; open(d.id); curId = null; refresh(); }
  });

  root.append(ui.head({ title: "Net tools", sub: "Find devices, ports, TLS, web, DNS, whois, path, sweeps" }),
    h("p", { class: "banner", text: "Only scan networks you're allowed to." }),
    status, ui.card("Tool", picker, form), live, resultBox, ui.card("History", hist));
  refresh();
  return () => { dead = true; off(); };
});
