"use strict";
// OnSite: Camera with Listen (the Camera page) and Talk (the Intercom page) on one screen, plus the site monitor.
// Both are mounted as their own pages (jbw.mount), so every path is theirs: H.264 by WebCodecs, else Media Source, else
// MJPEG with the reason shown; nothing streams until started; Live and Listen stop when the page is hidden. Audio is
// off both ways until you turn it on: Listen (site -> phone, the device mic only) and Talk (a call, both ways); either
// way the site hears the chime, a beep every 30 s and shows the red bar. One line at a time: the other says Line busy.
// #m/camera and #m/intercom still open each alone. Below: cp0's audio output and the soundboard (both through the
// intercom's audio helper; a clip never plays while the line is open).
jbw.page("onsite", (root) => {
  const { h, api, ui } = jbw;
  let dead = false;
  const cleanups = [];
  const camPane = h("div"), talkPane = h("div");

  // ---- site monitor: motion, timelapse, cp0's battery, temperature and GPS, read when asked ----
  const tMotion = ui.tile("Motion"), tTl = ui.tile("Timelapse"), tBat = ui.tile("Battery"), tTemp = ui.tile("Temp / memory"), tGps = ui.tile("GPS");
  const monBtn = ui.iconBtn("refresh", "Refresh the site monitor");
  async function loadMonitor() {
    const [cs, hs, ls] = await Promise.all([api("/api/m/camera/status"), api("/api/m/health/status"), api("/api/m/location/status")]);
    if (dead) return { ok: true };
    const c = cs.ok ? cs.j : {}, hl = hs.ok ? hs.j : {}, loc = ls.ok ? ls.j : {};
    tMotion.set(cs.ok ? c.motion || "off" : "—", cs.ok ? "" : "camera off");
    tTl.set(c.next_timelapse ? "next " + c.next_timelapse : cs.ok ? "off" : "—", "runs with no page open");
    tBat.set(hl.battery_pct != null ? Math.round(hl.battery_pct) + "%" : "—", hl.tte_min != null ? "~" + Math.round(hl.tte_min) + " min left" : "");
    tTemp.set(hl.temp_c != null ? Math.round(hl.temp_c) + " °C" : "—", hl.mem_pct != null ? Math.round(hl.mem_pct) + "% memory used" : "");
    tGps.set(loc.fix || (loc.gpsd === "down" ? "gpsd down" : "—"), loc.lat != null ? loc.lat.toFixed(4) + ", " + loc.lon.toFixed(4) : "no fix");
    return { ok: true };
  }
  ui.action(monBtn, loadMonitor, {});
  const monCard = ui.card(h("div", { class: "head" }, h("h2", { text: "Site monitor" }), monBtn),
    ui.tiles(tMotion, tTl, tBat, tTemp, tGps),
    h("div", { class: "btns" }, ui.btn("Motion & timelapse settings", "", () => ui.settingsSheet("camera", "Camera", { onSaved: loadMonitor }))));

  // ---- soundboard: short clips in pi's ~/soundboard (uploaded in Files, Home), played on cp0; each play is logged ----
  const clipList = h("div", { class: "btns" }), clipNote = h("p", { class: "note" });
  async function loadClips() {
    const r = await api("/api/m/intercom/clips", {});
    if (dead) return;
    if (!r.ok) {
      clipList.replaceChildren();
      clipNote.textContent = r.status === 404 ? "Turn the Intercom module on (Power) for the soundboard." : ui.errText(r);
      return;
    }
    clipList.replaceChildren(...r.j.clips.map((c) => {
      const b = ui.btn(c.name.replace(/\.[a-z0-9]+$/i, ""), "quiet");
      ui.action(b, () => api("/api/m/intercom/play", { name: c.name }), { busy: "Playing…", done: "Played " + c.name + " on cp0" });
      return b;
    }));
    clipNote.textContent = r.j.clips.length ? "Plays on cp0's audio output, up to 30 s; not while a call or Listen is on."
      : "No clips yet: upload .wav, .ogg, .flac or .mp3 files (up to 5 MB) to the soundboard folder in Files (Home).";
  }
  const board = h("details", { class: "acc" }, h("summary", { text: "Soundboard" }),
    h("div", { class: "abody" }, clipNote, clipList, h("div", { class: "btns" }, h("a", { class: "btn", href: "#files", text: "Open Files" }),
      ui.btn("Reload", "", loadClips))));
  board.addEventListener("toggle", () => { if (board.open) loadClips(); });   // read when opened, not on every visit

  const settings = () => ui.sheet("OnSite settings", h("div", { class: "sect" },
    h("h3", { text: "Camera & monitoring" }), ui.settingsForm("camera", { onSaved: loadMonitor }),
    h("h3", { text: "Intercom (Talk & Listen)" }), ui.settingsForm("intercom")));

  root.append(ui.head({ title: "OnSite", sub: "Camera, listen & talk · audio off until you turn it on",
    acts: [ui.iconBtn("sliders", "OnSite settings", settings)] }),
  ui.cols(camPane, talkPane), monCard, ui.audioOut(), board);
  loadMonitor();
  (async () => {
    for (const [id, el] of [["camera", camPane], ["intercom", talkPane]]) {
      const c = await jbw.mount(id, el);
      if (dead) { if (c) c(); return; }
      if (c) cleanups.push(c);
    }
  })();
  return () => { dead = true; for (const c of cleanups) c(); };
});
