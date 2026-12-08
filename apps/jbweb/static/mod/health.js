"use strict";
// Device health page: latest readings as tiles plus 24 h / 7 d line charts (inline SVG, drawn here, no library).
jbw.page("health", (root) => {
  const { h, api, on, ui } = jbw;
  const NS = "http://www.w3.org/2000/svg";
  const svg = (tag, attrs) => {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    return e;
  };
  const SERIES = [
    ["battery_pct", "Battery %"], ["temp_c", "Temperature C"], ["current_ma", "Current mA"], ["tte_min", "Time to empty min"],
    ["load1", "Load"], ["cpu_mhz", "CPU MHz"], ["mem_pct", "Memory used %"], ["zram_mb", "zram MB"], ["wifi_dbm", "Wi-Fi dBm"],
  ];
  const fmt = (v) => (v === null || v === undefined ? "unknown" : String(v));
  let range = 86400, dead = false, seq = 0;
  const tiles = Object.fromEntries(SERIES.map(([k, label]) => [k, ui.tile(label, "…")]));
  const upTile = ui.tile("Uptime h", "…");
  const charts = h("div", { class: "cols" });
  const msg = h("p", { class: "msg", role: "alert" });

  function showLive(s) {
    for (const [k] of SERIES) tiles[k].set(fmt(s[k]));
    upTile.set(s.uptime_s == null ? "unknown" : (s.uptime_s / 3600).toFixed(1));
  }

  function line(points, x0, x1) {
    const W = 300, H = 60;
    const g = svg("svg", { viewBox: "0 0 " + W + " " + H, width: "100%", height: String(H), role: "img", "aria-label": "chart" });
    if (points.length < 2) return g;
    const ys = points.map((p) => p[1]);
    const y0 = Math.min(...ys), y1 = Math.max(...ys);
    const sx = (x) => ((x - x0) / (x1 - x0 || 1)) * W, sy = (y) => H - 4 - ((y - y0) / (y1 - y0 || 1)) * (H - 8);
    g.append(svg("polyline", { points: points.map((p) => sx(p[0]).toFixed(1) + "," + sy(p[1]).toFixed(1)).join(" "), fill: "none", stroke: "currentColor", "stroke-width": "1.5" }));
    return g;
  }

  async function draw() {
    const now = Date.now() / 1000, since = now - range, mine = ++seq;
    const rs = await Promise.all(SERIES.map(([k]) => api("/api/m/health/hist?series=" + k + "&since=" + since)));
    if (dead || mine !== seq) return;  // stale: the range changed while loading
    charts.textContent = "";
    SERIES.forEach(([k, label], i) => {
      const pts = rs[i].ok ? rs[i].j.points : [];
      const last = pts.length ? pts[pts.length - 1][1] : null;
      charts.append(h("div", { class: "card chart" }, h("h3", { text: label + ": " + fmt(last) }), line(pts, since, now)));
    });
  }

  const picks = [];
  const pick = (secs, text) => {
    const b = h("button", { type: "button", text, "aria-pressed": String(secs === range) });
    b.addEventListener("click", () => { range = secs; for (const p of picks) p.setAttribute("aria-pressed", String(p === b)); draw(); });
    picks.push(b);
    return b;
  };
  // Embedded GPS Location (gpsd) card right inside Device Health
  const locFix = ui.tile("GPS Fix", "…"), locPos = ui.tile("Coordinates", "…"), locSats = ui.tile("Satellites", "…");
  const locLink = h("a", { target: "_blank", rel: "noopener", text: "Open in OpenStreetMap", hidden: "" });
  function showLoc(l) {
    if (!l) return;
    locFix.set(l.fix || (l.gpsd === "down" ? "gpsd down" : "No fix"), l.age_s != null ? l.age_s + " s ago" : "");
    locPos.set(l.lat != null ? l.lat.toFixed(5) + ", " + l.lon.toFixed(5) : "—");
    locSats.set(l.sats_used != null ? l.sats_used + " / " + (l.sats_seen ?? "?") : "—");
    if (l.osm) { locLink.href = l.osm; locLink.hidden = false; } else locLink.hidden = true;
  }

  const off = on("health", (e) => showLive(JSON.parse(e.data)));
  const offLoc = on("location", (e) => showLoc(JSON.parse(e.data)));
  root.append(ui.head({ title: "Device health & GPS", sub: "Battery, temperature, memory, Wi-Fi & gpsd",
    acts: [ui.iconBtn("sliders", "Health settings", () => ui.settingsSheet("health", "Health"))] }),
  msg, ui.tiles(...SERIES.map(([k]) => tiles[k]), upTile),
  ...(jbw.modules().some((m) => m.id === "location" && m.enabled) ? [ui.card("GPS Location (gpsd)", ui.tiles(locFix, locPos, locSats), locLink)] : []),
  ui.section("History", h("div", { class: "seg" }, pick(86400, "24 h"), pick(604800, "7 d")), charts));
  api("/api/m/health/status").then((r) => { if (!dead) { if (r.ok) showLive(r.j); else msg.textContent = r.j.err || "failed"; } });
  api("/api/m/location/status").then((r) => { if (!dead && r.ok) showLoc(r.j); });
  draw();
  return () => { dead = true; off(); offLoc(); };
});
