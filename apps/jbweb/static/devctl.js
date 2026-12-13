"use strict";
// Device controls (core, mounted on System; GET /api/devctl): where the power comes from, the camera off switch,
// low-power mode with its schedule, and the Cardputer screen PIN (set, idle minutes, Forgot PIN reset: each after your
// web password again). True sleep, wake-on-LAN and timer wake can't be done on the CM0, so low-power mode is the most.
jbw.LOWPOWER_ASK = "Start low-power mode? The Cardputer's screen goes off, the camera turns off, heavy modules pause and the CPU slows. A key on the Cardputer or this button ends it.";
jbw.page("devctl", (root) => {
  const { h, api, ui } = jbw;
  let dead = false, st = null;
  const pwrLine = h("p", { class: "t" }), pwrNote = h("p", { class: "note" });
  const camLine = h("p"), camBtn = ui.btn("…");
  const lpLine = h("p"), lpBtn = ui.btn("…");
  const lpSched = h("input", { type: "checkbox" }), lpStart = h("input", { type: "time", value: "22:00" }), lpEnd = h("input", { type: "time", value: "06:00" });
  const lpSave = ui.btn("Save schedule");
  const pinLine = h("p"), pin = h("input", { type: "password", inputmode: "numeric", autocomplete: "off", pattern: "[0-9]{4,8}", "aria-label": "new screen PIN" });
  const idle = h("input", { type: "number", min: "1", max: "60", value: "5", "aria-label": "lock after, minutes" });
  const webPw = h("input", { type: "password", autocomplete: "current-password", "aria-label": "web password" });
  const pinSet = ui.btn("Set PIN", "primary"), pinIdle = ui.btn("Save minutes"), pinClear = ui.btn("Forgot PIN: remove it", "danger");

  function render() {
    const p = st.power || {};
    pwrLine.textContent = p.text || "Power source unknown";
    pwrNote.textContent = p.sure ? "" : "No charger signal reaches the CPU on this board, so this is read from the fuel gauge's current.";
    camLine.textContent = st.camera_off ? "Camera: Off. Nothing can use it (Live, motion, timelapse, the Cardputer's Camera app)." : "Camera: On";
    camBtn.textContent = st.camera_off ? "Turn camera on" : "Turn camera off";
    camBtn.className = st.camera_off ? "primary" : "";
    lpLine.textContent = st.lowpower ? "Low-power mode: On. Screen off, camera off, heavy modules paused, CPU slowed. A key on the Cardputer ends it."
      : "Low-power mode: Off";
    lpBtn.textContent = st.lowpower ? "End low-power mode" : "Start low-power mode";
    lpBtn.className = st.lowpower ? "primary" : "";
    if (st.sched) { lpSched.checked = st.sched.enabled; lpStart.value = st.sched.start; lpEnd.value = st.sched.end; }
    const pn = st.pin;
    pinLine.textContent = !pn ? "Screen PIN: unknown (" + (st.pin_err || "jumpboxd not running") + ")"
      : pn.set ? "Screen PIN: On. The Cardputer locks after " + pn.idle_min + " min idle and at start; H (hotspot) always works." + (pn.wait_s ? " Wrong tries: next try in " + pn.wait_s + " s." : "")
        : "Screen PIN: Off";
    pinSet.textContent = pn && pn.set ? "Change PIN" : "Set PIN";
    pinClear.hidden = !(pn && pn.set);
    if (pn) idle.value = String(pn.idle_min);
  }

  async function load() {
    const r = await api("/api/devctl");
    if (dead) return;
    if (!r.ok) { pwrLine.textContent = ui.errText(r); return; }
    st = r.j;
    render();
  }

  ui.action(camBtn, async () => {
    const r = await api("/api/devctl/camera", { on: !!st.camera_off }, { timeout: 60000 });
    await load();
    return r;
  }, { confirm: () => (st.camera_off ? null : "Turn the camera off? Live, motion and timelapse stop and nothing can use it until you turn it back on. It stays off after a reboot."),
    ok: "Turn off", busy: "Switching…", done: () => (render(), st.camera_off ? "Camera off" : "Camera on") });

  ui.action(lpBtn, async () => {
    const r = await api("/api/devctl/lowpower", { on: !st.lowpower }, { timeout: 60000 });
    await load();
    return r;
  }, { confirm: () => (st.lowpower ? null : jbw.LOWPOWER_ASK),
    ok: "Start", busy: "Switching…", done: () => (render(), st.lowpower ? "Low-power mode on" : "Low-power mode off") });

  ui.action(lpSave, async () => {
    const r = await api("/api/devctl/lowpower", { sched: { enabled: lpSched.checked, start: lpStart.value, end: lpEnd.value } });
    await load();
    return r;
  }, { busy: "Saving…", done: "Schedule saved" });

  // render() again in each done: the busy state puts the button's old label back when the action ends
  // each PIN change: the web password again first (a fresh login), never kept here
  const elevate = async () => {
    if (!webPw.value) return { ok: false, j: { err: "Enter your web password first" } };
    const a = await api("/api/reauth", { password: webPw.value });
    webPw.value = "";
    return a;
  };
  const pinAct = (btn, body, o) => ui.action(btn, async () => {
    const b = body();
    if (b.err) return { ok: false, j: { err: b.err } };
    const a = await elevate();
    if (!a.ok) return a;
    const r = await api("/api/devctl/pin", b);
    pin.value = "";
    await load();
    return r;
  }, o);
  pinAct(pinSet, () => (/^[0-9]{4,8}$/.test(pin.value) ? { action: "set", pin: pin.value } : { err: "The PIN is 4 to 8 digits" }),
    { busy: "Saving…", done: () => (render(), "Screen PIN saved: the Cardputer locks when idle and at start") });
  pinAct(pinIdle, () => ({ action: "idle", minutes: Number(idle.value) }), { busy: "Saving…", done: "Saved" });
  pinAct(pinClear, () => ({ action: "clear" }), { confirm: "Remove the screen PIN? The Cardputer unlocks and stays unlocked.",
    ok: "Remove", danger: true, busy: "Removing…", done: () => (render(), "Screen PIN removed") });

  root.append(
    ui.card("Power", pwrLine, pwrNote),
    ui.card("Camera", camLine, h("div", { class: "btns" }, camBtn)),
    ui.card("Low-power mode", lpLine, h("div", { class: "btns" }, lpBtn),
      h("label", { class: "check" }, lpSched, " On a schedule"), ui.field("From", lpStart), ui.field("Until", lpEnd), h("div", { class: "btns" }, lpSave),
      h("p", { class: "note", text: "True sleep, wake-on-LAN and timer wake aren't possible: the CM0 has no suspend here and the RTC can't raise a wake alarm." })),
    ui.card("Screen PIN", pinLine, ui.field("New PIN (4-8 digits)", pin), ui.field("Lock after, minutes idle", idle),
      ui.field("Your web password", webPw, "Asked again for every PIN change"), h("div", { class: "btns" }, pinSet, pinIdle, pinClear),
      h("p", { class: "note", text: "Locked, the Cardputer takes only the PIN and H (hotspot on/off, for recovery). Firewall safe mode and everything else wait behind the PIN; so do keys sent from the Screen mirror. 5 wrong tries: 60 s wait, doubling." })));
  load();
  return () => { dead = true; };
});
