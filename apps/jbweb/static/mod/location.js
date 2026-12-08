"use strict";
// Location page: last gpsd fix as tiles and an OpenStreetMap link. No map tiles are loaded.
jbw.page("location", (root) => {
  const { h, api, on, ui } = jbw;
  const msg = h("p", { class: "msg", role: "alert" });
  const link = h("p");
  const u = (v) => (v === null || v === undefined ? "unknown" : String(v));
  const KEYS = [["gpsd", "gpsd"], ["fix", "Fix"], ["lat", "Latitude"], ["lon", "Longitude"], ["sats_used", "Satellites used"], ["sats_seen", "Satellites seen"], ["time", "GPS time"]];
  const tiles = KEYS.map(([, label]) => ui.tile(label, "…"));

  function show(s) {
    KEYS.forEach(([k], i) => tiles[i].set(u(s[k])));
    link.textContent = "";
    if (s.osm) link.append(h("a", { href: s.osm, target: "_blank", rel: "noopener noreferrer", text: "Open in OpenStreetMap" }));
  }

  const off = on("location", (e) => show(JSON.parse(e.data)));
  root.append(ui.head({ title: "Location", sub: "Last GPS fix",
    acts: [ui.iconBtn("sliders", "Location settings", () => ui.settingsSheet("location", "Location"))] }), msg, ui.tiles(...tiles), link);
  let dead = false;
  api("/api/m/location/status").then((r) => { if (!dead) { if (r.ok) show(r.j); else msg.textContent = r.j.err || "failed"; } });
  return () => { dead = true; off(); };
});
