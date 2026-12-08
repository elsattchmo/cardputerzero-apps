"use strict";
// USB passthrough page: the USB devices on cp0 by socket, Share / Stop sharing (the root helper binds the device to
// usbip-host and runs usbipd while anything is shared), and the attach command for the PC. The internal hub and
// the Ethernet adapter are never listed (the server refuses them too).
jbw.page("usbip", (root) => {
  const { h, api, ui } = jbw;
  let dead = false, poll = null;
  const list = ui.list(), cmds = h("div", { class: "sect" });
  // the PC reaches cp0 the way this page did: the Tailscale name, or the hotspot gateway
  const host = () => (location.hostname === "127.0.0.1" || location.hostname === "localhost" ? "10.77.0.1" : location.hostname);
  const mins = (s) => (s >= 60 ? Math.round(s / 60) + " min" : s + " s");

  function cmdBlock(label, text) {
    const copy = ui.btn("Copy", "quiet");
    ui.action(copy, async () => { await navigator.clipboard.writeText(text); return null; }, { busy: "Copying…", done: "Copied" });
    return h("div", { class: "field" }, h("label", { text: label }), h("pre", { class: "mono", text }), h("div", { class: "btns" }, copy));
  }

  function render(j) {
    const devs = j.devices || [];
    list.replaceChildren(...(devs.length ? devs.map((d) => {
      const b = d.shared ? ui.btn("Stop sharing", "quiet") : ui.btn("Share", "primary");
      ui.action(b, async () => {
        const r = await api("/api/m/usbip/" + (d.shared ? "unshare" : "share"), { busid: d.busid });
        load();
        return r;
      }, d.shared ? { busy: "Stopping…", done: d.product + " no longer shared" }
        : { confirm: "Share " + d.product + " on " + d.socket + "? cp0 stops using it, and a PC on Tailscale or the hotspot can attach it.",
            ok: "Share", busy: "Sharing…", done: d.product + " shared" });
      const state = !d.shared ? null : d.attached ? ui.pill("Attached to a PC", "live")
        : ui.pill("Waiting for a PC · stops in " + mins(d.idle_left_s), "warn");
      return h("div", { class: "li" }, h("span", { class: "grow" }, h("span", { class: "t", text: d.product }),
        h("span", { class: "s muted", text: [d.socket, d.busid, d.id, d.shared ? "usbip-host" : d.driver].join(" · ") })),
        h("div", { class: "btns" }, state, b));
    }) : [ui.li({ title: "No USB devices to share", sub: "Plug one into USB-A, USB-C or the Cap. The internal hub and Ethernet are never shared." })]));
    const shared = devs.filter((d) => d.shared);
    cmds.replaceChildren(h("h2", { text: "Attach on your PC" }), ...(shared.length ? shared.flatMap((d) => [
      h("p", { class: "muted", text: d.product + " (" + d.busid + ")" }),
      cmdBlock("Windows (usbip-win2, an admin terminal)", "usbip attach -r " + host() + " -b " + d.busid),
      cmdBlock("Linux", "sudo modprobe vhci-hcd && sudo usbip attach -r " + host() + " -b " + d.busid)])
      : [h("p", { class: "muted", text: "Share a device to get its attach command." })]),
    h("p", { class: "note", text: "The PC must reach cp0 over Tailscale or the hotspot (port 3240). Detach on the PC before Stop sharing." }));
  }

  async function load() {
    const r = await api("/api/m/usbip/status");
    if (!dead && r.ok) render(r.j);
  }

  root.append(ui.head({ title: "USB passthrough", sub: "Share a USB device with your PC (USB/IP)",
    acts: [ui.iconBtn("sliders", "USB passthrough settings", () => ui.settingsSheet("usbip", "USB passthrough")), ui.iconBtn("refresh", "Refresh", load)] }),
  ui.card("Devices", list), cmds,
  h("p", { class: "note", text: "A shared device stops being shared after the idle time in settings with no PC attached. "
    + "The Cardputer shows USB SHARED while one is, and each share is logged with who, which device and how long." }));
  load();
  poll = setInterval(() => { if (document.visibilityState !== "hidden") load(); }, 5000);
  return () => { dead = true; clearInterval(poll); };
});
