"use strict";
// Home's interactive cp0 (core, drawn on Home by app.js; it replaced the I/O page in 0.5.9). The user's prototype
// (cardputer-zero-interactive.html) on real data only: how you reach cp0 (/api/status "you", the round trip timed here,
// cp0's address on that link and what the guard lets through, from /api/firewall), a drawing of cp0 whose ports are
// jumpboxd's (GET /api/io), status chips, port tiles, an inspector with every action the I/O page had (Replug, Share over
// USB/IP, Open files, Eject, Open console, Scan I2C, Cap Detect, Open Sub-GHz, Camera off/on, Backup server), the
// battery bar, and the EXT 14-pin map and Grove wires (docs/HARDWARE.md, with the live 5 V and mode). Two layers:
// Connectivity, and I/O & Buses. Reads every 5 s while the page is visible. jbw.homePick (from #io/<port>) picks a port.
// Where an interface's settings live: {href, want?, onclick?} or null. enabled(id): the module is on; d.cap: /api/io/cap.
const SETTINGS_OF = (id, d, enabled) => {
  const usb = enabled("usbip") ? "#m/usbip" : enabled("files") ? "#m/files" : null;
  switch (id) {
    case "wifi": return { href: "#m/jumpbox", want: "jumpbox:wifi" };
    case "eth": return { href: "#m/jumpbox" };
    case "usba": case "usbc1": return usb && { href: usb };
    case "usbc2": return { href: "#", onclick: () => jbw.usbHelp && jbw.usbHelp() };
    case "cap": return !d.cap.stale && (d.cap.cap || {}).name ? { href: "#m/subghz" } : null;
    case "bt": return { href: "#bluetooth" };
    case "console": return enabled("serial") ? { href: "#m/serial" } : null;
    case "cam": return enabled("camera") ? { href: "#m/camera" } : null;
    case "sd": return enabled("files") ? { href: "#m/files" } : null;
    case "power": return { href: "#power" };
    default: return null;
  }
};
(window.jbw = window.jbw || {}).homeSettingsOf = SETTINGS_OF;
jbw.deviceView = (root) => {   // loaded before app.js: jbw's kit is there by the time Home calls it
  const { h, api, ui } = jbw;
  const NS = "http://www.w3.org/2000/svg";
  const S = (tag, a, ...kids) => {
    const e = document.createElementNS(NS, tag);
    for (const k in a) e.setAttribute(k, a[k]);
    e.append(...kids.filter((x) => x !== null && x !== undefined && x !== false));
    return e;
  };
  const enabled = (id) => jbw.modules().some((m) => m.id === id && m.enabled);
  const SOCKET = { usba: "USB-A", usbc1: "USB-C 1", cap: "Cap" };   // the usbip and files modules' socket names
  const IO_IDS = ["grove", "audio", "cam", "i2c", "hub", "sd"];     // the I/O & Buses layer (cap, power and bt: both)
  const TITLE = { you: "How you're connected", cp0: "CardputerZero (cp0)", wifi: "Wi-Fi & Tailscale", eth: "Ethernet (RJ45)",
    usba: "USB-A", usbc1: "USB-C 1", usbc2: "USB-C 2 (power)", console: "Console (USB serial)", power: "Power & battery",
    grove: "Grove (HY2.0-4P)", cap: "Cap (EXT 14-pin)", hdmi: "HDMI", audio: "Audio jack", cam: "Camera", sd: "SD card",
    bt: "Bluetooth", i2c: "I2C1 bus", hub: "USB hub (GL852G)" };
  // docs/HARDWARE.md: JP3 as you face the socket, top row pins 1-7, bottom row pins 14-8, left to right
  const PINS = [
    [1, "G26", "USB4 D+", "usb", "GPIO26; USB 2.0 D+ of hub port 4 when HAT_SW is high."],
    [2, "G23", "USB4 D−", "usb", "GPIO23; USB 2.0 D− of hub port 4 when HAT_SW is high."],
    [3, "G22", "CE2", "spi", "SPI0 CE2, a software chip select (/dev/spidev0.2 at 20 MHz with spi0-spidev2-gpio22)."],
    [4, "G11", "SCLK", "spi", "SPI0 clock, shared with the LCD (up to 60 MHz)."],
    [5, "G10", "MOSI", "spi", "SPI0 MOSI, through a 33 Ω resistor and a TXB0104 translator."],
    [6, "G9", "MISO", "spi", "SPI0 MISO, through a 33 Ω resistor and a TXB0104 translator."],
    [7, "G7", "CE1", "spi", "SPI0 CE1 (/dev/spidev0.1); CE0 is the LCD."],
    [14, "5V IN", "5V IN", "pwr", "5 V in through OVP and an ideal diode: powers cp0 and charges the battery."],
    [13, "GND", "GND", "gnd", "Ground."],
    [12, "5V OUT", "5V OUT", "pwr", "Switched 5 V out (HAT_EN, ext_5v_out); also feeds the EXT_3V3 translators. Budget 1-1.5 W for a Cap."],
    [11, "G2", "SDA", "i2c", "I2C1 SDA (100 kHz), shared with the internal chips and Grove in I2C mode."],
    [10, "G3", "SCL", "i2c", "I2C1 SCL (100 kHz)."],
    [9, "G14", "TX", "uart", "UART TX, the same UART as Grove: don't use both at once."],
    [8, "G15", "RX", "uart", "UART RX, the same UART as Grove: don't use both at once."]];
  const I2C = [["0x10", "ES8389 audio codec"], ["0x32", "RX8130CE RTC"], ["0x34", "TCA8418 keyboard"], ["0x4F", "M5IOE1 I/O expander"],
    ["0x55", "BQ27220 fuel gauge"], ["0x68", "BMI270 IMU"]];
  const FW_TONE = { open: "ok", limited: "ok", timed: "warn", closed: "idle", off: "idle" };
  const FW_WORD = { open: "open", limited: "limited", timed: "for a while", closed: "closed", off: "off here" };

  let dead = false, timer = null, busyN = 0, holdUntil = 0, layer = "conn", sel = jbw.homePick || "you", btDevs = null;
  jbw.homePick = null;
  if (!TITLE[sel] && !/^p\d+$/.test(sel)) sel = "you";
  if (IO_IDS.includes(sel) || /^p\d+$/.test(sel)) layer = "io";
  const d = { st: jbw.status(), ports: {}, ioErr: null, cap: {}, fw: null, usb: [], drives: [], dev: null, bt: null, serial: [], rtt: null, sys: null };

  // ---- reading the data ----
  const P = (n) => d.ports[n] || null;
  const mask = (p) => [0, 1, 2, 3].map((i) => 256 - 2 ** (8 - Math.max(0, Math.min(8, p - 8 * i)))).join(".");
  const CIDR = /^(\d{1,3}(?:\.\d{1,3}){3})\/(\d{1,2})$/;
  // a port's "Key      value" detail lines as [key, value] pairs; an address/prefix becomes the address and a full mask
  function kv(p) {
    const out = [];
    for (const line of (p && p.det) || []) {
      const m = line.match(/^(\S+(?: \S+)?)\s{2,}(.*)$/);
      if (!m) { out.push(["", line.trim()]); continue; }
      const c = m[2].match(CIDR);
      if (c) out.push([m[1], c[1]], ["Mask", mask(+c[2])]);
      else out.push([m[1], m[2]]);
    }
    return out;
  }
  const det = (p, key) => (kv(p).find(([k]) => k === key) || [])[1] || "";
  const withMasks = (s) => String(s || "").replace(/(\d{1,3}(?:\.\d{1,3}){3})\/(\d{1,2})\b/g, (_, a, n) => a + " mask " + mask(+n));
  const deviceMode = () => ["usba", "usbc1", "eth"].some((n) => /device mode/.test((P(n) || {}).sum || "")) || /gadget/.test((P("usbc2") || {}).sum || "");
  const capRails = () => { const c = P("cap"); return { v5: det(c, "5V OUT"), usb: /^USB/.test(det(c, "Pins 1/3")) }; };
  const capName = () => d.cap.stale ? null : (d.cap.cap || {}).name;   // a result from before this boot names nothing: the hat may be gone
  const grove = () => { const g = P("grove"); return { i2c: /^I2C/.test((g || {}).sum || ""), v5: /^on/.test(det(g, "5V")), found: det(g, "Found") }; };
  const battery = () => {   // "71%  3.98 V  +547 mA" from jumpboxd's power port
    const m = det(P("power"), "Battery").match(/(\d+)%\s+([\d.]+) V\s+([+-]?\d+) mA/);
    return m ? { pct: +m[1], v: +m[2], ma: +m[3], w: (+m[2] * +m[3]) / 1000 } : null;
  };
  const zone = (id) => ((d.fw && d.fw.zones) || []).find((z) => z.id === id) || null;
  const you = () => d.st.you || null;
  const W = jbw.words;   // app.js: the shared wording for Wi-Fi, hotspot, JumpBox, Tailscale and "via"
  // the port your browser comes in on: Tailscale rides cp0's Wi-Fi (else Ethernet), USB networking the gadget port
  const youPort = () => {
    const z = (you() || {}).zone;
    return z === "eth" ? "eth" : z === "tailscale" ? (!W.wifiUp(d.st.net) && d.st.eth && d.st.eth.up ? "eth" : "wifi") : z === "wifi" || z === "hotspot" ? "wifi"
      : z === "bluetooth" ? "bt" : z === "other" ? "usbc2" : null;
  };
  const youZone = () => zone((you() || {}).zone);

  // [pill text, kit tone] for a jumpboxd port (the I/O page's words)
  function pill(p) {
    if (!p) return ["Not reported", "idle"];
    const usbish = /^usb|^cap/.test(p.name);
    if (p.name === "usbc2" && /gadget/.test(p.sum)) return ["Device mode", "idle"];   // see look("usbc2")
    if (p.st === 3) return ["cam", "audio"].includes(p.name) ? ["In use", "live"] : ["Fault", "bad"];
    if (p.st === 1) return ["Busy", "warn"];
    if (p.st === 2) {
      if (p.name === "power") return /charging/.test(p.sum) ? ["Charging", "ok"] : /^in/.test(p.sum) ? ["Powered", "ok"] : ["On battery", "idle"];
      return [usbish || p.name === "console" || p.name === "hdmi" ? "Connected" : p.name === "eth" ? "Linked" : "On", "ok"];
    }
    return [usbish ? "Empty" : p.name === "eth" ? "No link" : "Off", "idle"];
  }
  // each item's [colour class, short word for the drawing, tile line]
  function look(id) {
    const s = d.st, p = P(id), up = p && p.st === 2, bad = p && p.st === 3 && !["cam", "audio"].includes(id);
    const node = p && (p.sum.match(/-> (\S+)/) || [])[1];
    const c = (cls) => (bad ? "c-bad" : p && p.st === 1 ? "c-warn" : up ? cls : "c-off");
    switch (id) {
      case "eth": return [c("c-ok"), !p ? "—" : up ? (p.sum.match(/^(\d+M)/) || [, "UP"])[1] : deviceMode() ? "OFF" : "NO LINK", p ? p.sum : "Not reported"];
      case "usba": case "usbc1": return [c("c-usb"), !p ? "—" : up ? (node || "IN USE").toUpperCase().slice(0, 7) : deviceMode() ? "OFF" : "EMPTY", p ? p.sum : "Not reported"];
      case "usbc2": {
        // dwc2 on the CM0 never reports an unplug, so "USB gadget" can't prove a computer (a charger looks the same); only you over it can
        if (p && /gadget/.test(p.sum)) return youPort() === "usbc2" ? ["c-you", "YOU", "Device mode · this browser over USB"]
          : ["c-off", "DEVICE", "Device mode · cz.ps1 web (adb) if a computer is attached"];
        return [!p ? "c-off" : /power in/.test(p.sum) ? "c-pwr" : "c-off", !p ? "—" : /power in/.test(p.sum) ? "5V IN" : "EMPTY", p ? p.sum : "Not reported"];
      }
      case "hdmi": return [c("c-io"), !p ? "—" : up ? (p.sum.match(/(\d+x\d+)/) || [, "ON"])[1] : "IDLE", p ? p.sum : "Not reported"];
      case "wifi": {
        const wUp = W.wifiUp(s.net), word = youPort() === "wifi" ? "YOU" : s.ap === 1 ? "AP" : wUp ? "JOINED" : "OFF";
        const line = [W.wifiUp(s.net) ? "Wi-Fi " + (s.net.wifi.ssid || "") : "Wi-Fi " + W.wifi(s.net).toLowerCase(),
          s.service !== "up" ? "jumpboxd " + (s.service || "down") : s.ap === 1 ? "hotspot on · " + (s.clients || 0) + (s.clients === 1 ? " client" : " clients") : "hotspot off",
          W.tsOn(s.net) ? "Tailscale connected" : null].filter(Boolean).join(" · ");
        return [youPort() === "wifi" ? "c-you" : s.ap === 1 || wUp ? "c-rf" : "c-off", word, line];
      }
      case "bt": {
        const b = d.bt, n = b ? (b.pan.clients || []).length + (b.spp.clients || []).length : 0;
        return [!b ? "c-off" : n ? "c-ok" : "c-rf", !b ? "OFF" : n ? n + " IN" : "ON", !b ? "Off" : n ? n + " connected to cp0" : b.ready ? "On · " + (b.name || "cp0") : "Starting"];
      }
      case "power": {
        const b = battery(), pw = s.power || {};
        return [pw.state === "charging" || pw.state === "full" ? "c-pwr" : b && b.pct < 20 ? "c-bad" : "c-ok", b ? b.pct + "%" : typeof s.battery === "number" ? s.battery + "%" : "—",
          pw.text || (p ? p.sum : "Not reported")];
      }
      case "cap": {
        const r = capRails(), name = capName();
        return [!p ? "c-off" : r.v5 === "on" ? "c-io" : "c-off", !p ? "Cap: not reported" : "5V " + (r.v5 || "?").toUpperCase() + " · " + (r.usb ? "USB4" : "GPIO"),
          !p ? "Not reported" : (name ? name + " · " : "") + "5V OUT " + (r.v5 || "?")];
      }
      case "console": return [c("c-usb"), !p ? "—" : up ? "TTY" : "NONE", p ? p.sum : "Not reported"];
      case "grove": { const g = grove(); return [!p ? "c-off" : g.i2c ? "c-rf" : "c-warn", !p ? "—" : g.i2c ? "I2C" : "UART", p ? p.sum : "Not reported"]; }
      case "audio": return [c("c-io"), !p ? "—" : up ? "IN" : "EMPTY", p ? p.sum : "Not reported"];
      case "cam": {
        const off = d.dev && d.dev.camera_off;
        return [off ? "c-warn" : c("c-io"), off ? "OFF" : !p ? "—" : (det(p, "Sensor") || "ON").slice(0, 7), off ? "Off: nothing can use it" : p ? p.sum : "Not detected"];
      }
      case "sd": return [c("c-io"), !p ? "—" : (p.sum.match(/^([\d.]+ GB)/) || [, "SD"])[1], p ? p.sum : "Not reported"];
      case "i2c": { const g = grove(); const n = g.found ? g.found.split(/\s+/).filter(Boolean).length : 0;
        return [g.i2c ? "c-rf" : "c-off", g.found ? n + " FOUND" : "SCAN", (g.found ? "Grove: " + g.found + " · " : "") + I2C.length + " internal chips"]; }
      case "hub": return [deviceMode() ? "c-warn" : "c-usb", deviceMode() ? "DEVICE" : "HOST", deviceMode() ? "Off: USB device mode" : "Host mode · 4 ports"];
      default: return ["c-off", "", ""];
    }
  }

  // ---- the elements ----
  const tabConn = h("button", { type: "button", role: "tab", onclick: () => setLayer("conn") });
  const tabIO = h("button", { type: "button", role: "tab", onclick: () => setLayer("io") });
  const youBtn = h("button", { type: "button", class: "hm-you", onclick: () => pick("you") });
  const svg = S("svg", { viewBox: "0 0 380 342", class: "hm-svg", role: "group", "aria-label": "cp0: tap a port" });
  const chips = h("div", { class: "hm-chips" });
  const body = h("section", { class: "card hm-card" });
  const insp = h("section", { class: "card hm-card hm-insp", "aria-live": "polite" });
  const power = h("section", { class: "card hm-card" });
  const state = h("p", { class: "note", role: "status", text: "Reading the ports…" });
  root.append(h("div", { class: "hm" },
    h("div", { class: "hm-layers", role: "tablist", "aria-label": "Home layers" }, tabConn, tabIO),
    h("div", { class: "hm-grid" },
      h("div", { class: "hm-col" }, youBtn, h("section", { class: "hm-dev" }, svg, chips), body),
      h("div", { class: "hm-col" }, insp, power, state))));

  function pick(id) { sel = id; holdUntil = 0; if (id === "bt") loadBt(); render(); }
  function setLayer(l) {
    layer = l;
    holdUntil = 0;
    if (l === "io" && !IO_IDS.includes(sel) && !/^p\d+$/.test(sel) && !["cap", "power", "bt"].includes(sel)) sel = "cap";
    if (l === "conn" && (IO_IDS.includes(sel) || /^p\d+$/.test(sel))) sel = "you";
    render();
  }

  function render() {
    renderTabs();
    renderYou();
    renderSvg();
    renderChips();
    renderBody();
    if (!busyN && Date.now() >= holdUntil) renderInsp();   // a running action keeps its busy button, a failed one its error
    renderPower();
  }

  function renderTabs() {
    const upIn = (ids) => ids.filter((id) => !["c-off", "c-bad"].includes(look(id)[0])).length;
    for (const [b, l, name, ids] of [[tabConn, "conn", "Connectivity", ["wifi", "eth", "usba", "usbc1", "usbc2", "bt", "hdmi", "console"]],
      [tabIO, "io", "I/O & Buses", ["cap", "grove", "audio", "cam", "sd"]]]) {
      b.replaceChildren(h("span", { text: name }), h("span", { class: "cnt", text: String(upIn(ids)) }));
      b.setAttribute("aria-selected", String(layer === l));
      b.classList.toggle("active", layer === l);
    }
  }

  function renderYou() {
    const y = you(), z = youZone(), port = youPort(), v = W.via(d.st);
    const name = !y ? "…" : y.name === "this device" ? "cp0 itself" : y.name;
    const iface = z ? (z.ifaces || []).join(", ") + (z.addr ? " " + z.addr : "") : "";
    youBtn.classList.toggle("sel", sel === "you");
    youBtn.replaceChildren(
      h("span", { class: "hm-you-top" }, h("span", { class: "pulse " + (port ? "c-you" : "c-off"), "aria-hidden": "true" }),
        h("span", { class: "t", text: "Connected to " + (d.st.host || "cp0") + (d.rtt != null ? " · " + d.rtt + " ms" : "") }),
        ui.pill(v || "…", y && y.zone ? "ok" : "idle")),
      h("span", { class: "hm-hops mono" }, h("span", { text: "You" + (y && y.addr ? " " + y.addr : "") }), h("span", { class: "arr", text: "→" }),
        h("span", { class: "via", text: name }), h("span", { class: "arr", text: "→" }), h("span", { text: (d.st.host || "cp0") + (iface ? " (" + iface + ")" : "") })));
  }

  // ---- the drawing ----
  const BX = 54, BY = 108, BW = 272, BH = 178;
  const SLOT = [BY + 20, BY + 70, BY + 120];   // the three callouts down each side
  function hit(id, label, kids) {
    const g = S("g", { class: "hm-hit" + (sel === id ? " sel" : ""), role: "button", tabindex: "0", "aria-label": label }, ...kids);
    g.addEventListener("click", () => pick(id));
    g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { if (e.preventDefault) e.preventDefault(); pick(id); } });
    return g;
  }
  function side(id, label, left, y) {
    const [cls, word] = look(id), x = left ? 4 : 334, lx = left ? 46 : 334, bx = left ? BX : BX + BW;
    const live = !["c-off", "c-bad"].includes(cls);
    return S("g", { class: cls },
      S("line", { x1: lx, y1: y + 19, x2: bx, y2: y + 19, class: "wire" }),
      live ? S("path", { d: "M " + lx + " " + (y + 19) + " L " + bx + " " + (y + 19), class: "flow" + (left ? "" : " rev") }) : null,
      hit(id, label + ": " + word, [S("rect", { x: x - 4, y: y - 6, width: 50, height: 50, class: "pad" }),
        S("rect", { x, y, width: 42, height: 38, rx: 8, class: "ring" }),
        S("text", { x: x + 21, y: y + 16, class: "lb" }, label), S("text", { x: x + 21, y: y + 29, class: "val" }, word)]));
  }
  function chassis() {
    const sys = d.sys || {}, b = battery(), pw = d.st.power || {};
    const tmp = sys.cpu && sys.cpu.temp_c != null ? Math.round(sys.cpu.temp_c) + "°C" : "--°C";
    const pct = b ? b.pct : typeof d.st.battery === "number" ? d.st.battery : null;
    const lcd = (x, cls, a, z) => [S("rect", { x: BX + x, y: BY + 23, width: 40, height: 36, rx: 5, class: "lcd-tile " + cls }),
      S("text", { x: BX + x + 20, y: BY + 37, class: "lcd-a " + cls }, a), S("text", { x: BX + x + 20, y: BY + 50, class: "lcd-b" }, z)];
    const kids = [
      S("rect", { x: BX, y: BY, width: BW, height: BH, rx: 12, class: "ring body" }),
      S("rect", { x: BX + 54, y: BY + 3, width: 4, height: 72, rx: 1.5, class: "rib" }), S("rect", { x: BX + 214, y: BY + 3, width: 4, height: 72, rx: 1.5, class: "rib" }),
      S("text", { x: BX + 10, y: BY + 25, class: "m5" }, "M5"),
      S("rect", { x: BX + 6, y: BY + 31, width: 45, height: 24, rx: 3, class: "plate" }),
      S("text", { x: BX + 28.5, y: BY + 40, class: "pl1" }, "CARDPUTER"), S("text", { x: BX + 28.5, y: BY + 51, class: "pl2" }, "ZERO"),
      S("rect", { x: BX + 6, y: BY + 58, width: 27, height: 12, rx: 2.5, class: "blk" }), S("text", { x: BX + 19.5, y: BY + 67, class: "tiny" }, "ESC HOME"),
      S("rect", { x: BX + 64, y: BY + 6, width: 144, height: 72, rx: 4, class: "lcd" }),
      S("text", { x: BX + 70, y: BY + 16, class: "lcd-zero" }, "ZERO"),
      S("rect", { x: BX + 150, y: BY + 9, width: 24, height: 8, rx: 2, class: "lcd-temp" }), S("text", { x: BX + 162, y: BY + 15.5, class: "lcd-s" }, tmp),
      S("rect", { x: BX + 177, y: BY + 9, width: 26, height: 8, rx: 2, class: pct != null && pct < 20 ? "lcd-low" : "lcd-bat" }),
      S("text", { x: BX + 190, y: BY + 15.5, class: "lcd-s" }, pct != null ? pct + "%" : "--%"),
      ...lcd(71, layer === "conn" ? "c-you" : "c-io", layer === "conn" ? "LINK" : "EXT", layer === "conn" ? (d.rtt != null ? d.rtt + " ms" : "--") : "5V " + (capRails().v5 || "?").toUpperCase()),
      ...lcd(116, deviceMode() ? "c-warn" : "c-usb", "USB", deviceMode() ? "DEV" : "HOST"),
      ...lcd(161, "c-pwr", b ? Math.abs(b.w).toFixed(1) + "W" : "--", pw.state === "charging" || pw.state === "full" ? "IN" : "BAT"),
      S("text", { x: BX + 136, y: BY + 71, class: "lcd-sel" }, (TITLE[sel] || sel).toUpperCase().slice(0, 30)),
      S("rect", { x: BX + 221, y: BY + 6, width: 45, height: 64, rx: 4, class: "plate" }),
      S("rect", { x: BX + 224, y: BY + 9, width: 15, height: 12, rx: 3, class: "sw-on" }), S("text", { x: BX + 236, y: BY + 28, class: "pl1" }, "POWER"),
      S("text", { x: BX + 250, y: BY + 39, class: "pl1" }, "USB C2"), S("text", { x: BX + 250, y: BY + 48, class: "pl-red" }, "5V CHG"),
      S("rect", { x: BX + 222, y: BY + 55, width: 43, height: 14, rx: 2.5, class: "blk" }),
      S("text", { x: BX + 232, y: BY + 66.5, class: "tiny" }, "LOCK"), S("text", { x: BX + 254, y: BY + 66.5, class: "tiny" }, "TAB")];
    const rows = [["1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "DEL"], ["sym", "Q", "W", "E", "R", "T", "Y", "U", "I", "O", "P"],
      ["shift", "A", "S", "D", "F", "G", "H", "J", "K", "L", "OK"], ["fn", "ctrl", "alt", "Z", "X", "C", "V", "B", "N", "M", "␣"]];
    rows.forEach((row, r) => {
      const ry = BY + 84 + r * 22, w = (BW - 16) / row.length;
      kids.push(S("rect", { x: BX + 6, y: ry, width: BW - 12, height: 9, rx: 1.5, class: "legend" }));
      row.forEach((k, i) => {
        const kx = BX + 8 + i * w;
        if (["sym", "shift", "fn", "ctrl", "alt"].includes(k)) kids.push(S("rect", { x: (kx + 1).toFixed(1), y: ry + 1, width: (w - 2).toFixed(1), height: 7, rx: 1.5, class: "mod-" + k }));
        kids.push(S("text", { x: (kx + w / 2).toFixed(1), y: ry + 6.6, class: ["sym", "shift", "fn", "alt"].includes(k) ? "key-m" : "key" }, k),
          S("rect", { x: (kx + 2).toFixed(1), y: ry + 10.5, width: (w - 4).toFixed(1), height: 8.5, rx: 4.2, class: "cap-key" }));
      });
    });
    return hit("cp0", "cp0 itself", kids);
  }
  // the cyd module's light status (Home's CYD card reads the same) while a CYD is linked or asleep; else null
  const cyd = () => {
    const m = jbw.modules().find((x) => x.id === "cyd" && x.enabled), c = m && m.status;
    return c && c.running && (c.state === "linked" || c.state === "asleep") ? c : null;
  };
  const CYD_MODE = { mirror: "cp0's screen", extend: "Extended", swap: "Swapped", apps: "Home and apps", off: "Off" };
  // where a line to port id ends: its callout's outer edge when this layer draws it, else cp0's top edge on that side
  function portEnd(id) {
    const at = (layer === "conn" ? [["eth", "usba", "hdmi"], ["usbc2", "wifi", "usbc1"]] : [["grove", "audio", "cam"], ["i2c", "hub", "sd"]])
      .map((ids) => ids.indexOf(id));
    const left = at[0] >= 0 || (at[1] < 0 && ["grove", "usba", "eth", "hdmi", "audio", "cam"].includes(id));
    return at[0] >= 0 || at[1] >= 0 ? { left, y: SLOT[Math.max(...at)] + 19 } : { left, y: null };
  }
  // a CYD above cp0: what it shows, touch, fps; a line to the port it is on, labelled with how (Grove + rate, USB, Wi-Fi)
  function cydBox(c) {
    const asleep = c.state === "asleep", t = c.touch;
    // "top" (no callout: cp0's top edge) for a USB socket no port names, or Wi-Fi while cp0's is down
    const port = c.link === "grove" ? "grove" : c.link === "wifi" ? (look("wifi")[0] !== "c-off" ? "wifi" : "top") : c.link === "usb"
      ? (["usba", "usbc1"].find((n) => c.port && (P(n) || {}).sum && P(n).sum.includes(c.port.replace(/^\/dev\//, ""))) || "top") : null;
    const rate = (String(c.connected || "").match(/Grove, ([\d.]+) Mbaud/) || [])[1];
    const how = c.link === "grove" ? "Grove" + (rate ? " " + rate + "M" : "") : c.link === "usb" ? "USB" : "Wi-Fi";
    const kids = [];
    if (port) {
      // its own lane (-4 / 384), outside You's (2 / 378), so the two never share a vertical; it ends at the callout's edge
      const e = portEnd(port), x = e.left ? 88 : 292, lane = e.left ? -4 : 384, sgn = e.left ? 1 : -1, tx = e.left ? 100 : 280;
      const d = e.y == null ? "M " + tx + " 50 L " + tx + " " + BY
        : "M " + x + " 27 L " + (lane + 10 * sgn) + " 27 Q " + lane + " 27 " + lane + " 37 L " + lane + " " + e.y + " L " + (e.left ? 4 : 376) + " " + e.y;
      kids.push(S("path", { d, class: "wire cyd-wire" + (c.link === "wifi" ? " dash" : "") }),
        !asleep && c.link !== "wifi" ? S("path", { d, class: "flow" }) : null,
        e.y == null ? S("text", { x: tx - 4 * sgn, y: 80, class: "sub " + (e.left ? "end" : "start") }, how)   // beside the line, away from the Cap box
          : S("text", { x: e.left ? 46 : 334, y: 22, class: "sub" }, how));
    }
    const cls = asleep ? "c-off" : "c-io";
    const g = S("g", { class: "hm-hit " + cls, role: "button", tabindex: "0", "aria-label": "CYD" + (asleep ? " asleep" : ": " + how) + ": open the CYD page" },
      S("rect", { x: 88, y: 0, width: 204, height: 54, class: "pad" }), S("rect", { x: 88, y: 4, width: 204, height: 46, rx: 8, class: "ring" }),
      S("text", { x: 190, y: 21, class: "lb" }, asleep ? "CYD asleep" : "CYD · " + (CYD_MODE[c.mode] || c.mode || "?")),
      S("text", { x: 190, y: 36, class: "val" }, asleep ? "tap: the CYD page" : "touch " + (!t ? "—" : t.down ? "on" : "last " + t.x + "," + t.y) + " · " + (c.fps ? c.fps + " fps" : "idle")));
    const open = () => { location.hash = "#m/cyd"; };
    g.addEventListener("click", open);
    g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { if (e.preventDefault) e.preventDefault(); open(); } });
    return S("g", { class: cls }, ...kids, g);
  }
  function renderSvg() {
    const conn = layer === "conn", kids = [], c = cyd();
    const yp = youPort();
    // conn: You under cp0 (y 342-392); the top (y 0-50) is the CYD's, shown only with one
    // with a CYD, 8 more on each side for its lane
    svg.setAttribute("viewBox", !conn ? (c ? "-8 0 396 342" : "0 0 380 342") : c ? "-8 0 396 392" : "0 50 380 342");
    if (conn) {
      const ys = { eth: SLOT[0], usba: SLOT[1], hdmi: SLOT[2], usbc2: SLOT[0], wifi: SLOT[1], usbc1: SLOT[2] };
      const left = ["eth", "usba", "hdmi"].includes(yp) || yp === "bt";
      const route = !yp ? null : yp === "bt" ? "M 88 366 L 12 366 Q 2 366 2 356 L 2 315 L 54 315"
        : left ? "M 88 366 L 12 366 Q 2 366 2 356 L 2 " + (ys[yp] + 19) + " L 4 " + (ys[yp] + 19)
          : "M 292 366 L 368 366 Q 378 366 378 356 L 378 " + (ys[yp] + 19) + " L 376 " + (ys[yp] + 19);
      const y = you();
      kids.push(S("g", { class: "c-you" }, route ? S("path", { d: route, class: "glow" }) : null, route ? S("path", { d: route, class: "flow" }) : null,
        hit("you", "You: " + (y ? y.name : "…"), [S("rect", { x: 88, y: 342, width: 204, height: 50, class: "pad" }),
          S("rect", { x: 88, y: 348, width: 204, height: 36, rx: 18, class: "ring you" }), S("circle", { cx: 106, cy: 366, r: 5, class: "dotc" }),
          S("text", { x: 118, y: 363, class: "lb start" }, "YOU (this browser)"),
          S("text", { x: 118, y: 376, class: "val start" }, (W.via(d.st) || "…") + (d.rtt != null ? " · " + d.rtt + " ms" : ""))])));
    }
    const topY = conn || c ? 60 : 28, [capCls, capWord] = look("cap");
    kids.push(S("g", { class: capCls }, S("line", { x1: 190, y1: topY + 32, x2: 190, y2: BY, class: "wire dash" }),
      hit("cap", "EXT 14-pin Cap bus: " + capWord, [S("rect", { x: 108, y: topY - 9, width: 164, height: 50, class: "pad" }),
        S("rect", { x: 108, y: topY, width: 164, height: 32, rx: 9, class: "ring" }),
        S("text", { x: 190, y: topY + 14, class: "lb" }, "EXT 14-pin Cap bus (JP3)"), S("text", { x: 190, y: topY + 26, class: "val" }, capWord)])));
    const sides = conn ? [["eth", "RJ45", 1, 0], ["usba", "USB-A", 1, 1], ["hdmi", "HDMI", 1, 2], ["usbc2", "USB-C2", 0, 0], ["wifi", "Wi-Fi", 0, 1], ["usbc1", "USB-C1", 0, 2]]
      : [["grove", "GROVE", 1, 0], ["audio", "3.5mm", 1, 1], ["cam", "CAM", 1, 2], ["i2c", "I2C1", 0, 0], ["hub", "HUB", 0, 1], ["sd", "SD", 0, 2]];
    for (const [id, label, l, i] of sides) kids.push(side(id, label, !!l, SLOT[i]));
    kids.push(chassis());
    const [btCls, , btLine] = look("bt"), [pwCls, pwWord] = look("power"), b = battery(), pw = d.st.power || {};
    kids.push(S("g", { class: btCls }, hit("bt", "Bluetooth: " + btLine, [S("rect", { x: 54, y: 294, width: 130, height: 48, class: "pad" }),
      S("rect", { x: 54, y: 298, width: 130, height: 34, rx: 9, class: "ring" }), S("circle", { cx: 68, cy: 315, r: 4, class: "dotc" }),
      S("text", { x: 78, y: 313, class: "lb start" }, "Bluetooth"), S("text", { x: 78, y: 324, class: "sub start" }, btLine.slice(0, 24))])));
    const pwSub = pw.state === "charging" ? "charging" : pw.state === "full" ? "plugged in, full" : b && b.ma < 0 ? Math.abs(b.w).toFixed(1) + " W out" : pw.state || "";
    kids.push(S("g", { class: pwCls }, hit("power", "Battery " + pwWord, [S("rect", { x: 196, y: 294, width: 130, height: 48, class: "pad" }),
      S("rect", { x: 196, y: 298, width: 130, height: 34, rx: 9, class: "ring" }), S("circle", { cx: 210, cy: 315, r: 4, class: "dotc" }),
      S("text", { x: 220, y: 313, class: "lb start" }, "Li-Po " + pwWord), S("text", { x: 220, y: 324, class: "sub start" }, pwSub)])));
    if (c) kids.push(cydBox(c));   // last: Home's CYD card is the first section whose text starts "CYD"
    svg.replaceChildren(...kids);
  }

  // ---- chips, the layer's tiles, the pin map ----
  function chip(text, cls, id) {
    return h("button", { type: "button", class: "hm-chip " + cls, "aria-label": text + ": show " + (TITLE[id] || id), onclick: () => pick(id) },
      h("span", { class: "d", "aria-hidden": "true" }), h("span", { text }));
  }
  function renderChips() {
    const s = d.st, g = grove(), r = capRails(), cam = d.dev ? !d.dev.camera_off : null;
    chips.replaceChildren(...(layer === "conn" ? [
      chip("USB: " + (deviceMode() ? "Device" : "Host"), deviceMode() ? "c-warn" : "c-usb", "usbc1"),
      chip("USB-C2: " + ({ DEVICE: "device mode", YOU: "you (device mode)" }[look("usbc2")[1]] || look("usbc2")[1]), look("usbc2")[0], "usbc2"),
      chip("Hotspot " + (s.ap === 1 ? "on" : "off"), s.ap === 1 ? "c-ok" : "c-off", "wifi"),
      chip("Wi-Fi " + (W.wifiUp(s.net) ? "on" : "off"), W.wifiUp(s.net) ? "c-ok" : "c-off", "wifi"),
      chip("Tailscale " + W.ts(s.net).toLowerCase(), W.tsOn(s.net) ? "c-ok" : "c-off", "wifi"),
      chip("BT " + (d.bt ? "on" : "off"), d.bt ? "c-rf" : "c-off", "bt")]
      : [chip("Cap 5V " + (r.v5 || "?"), r.v5 === "on" ? "c-ok" : "c-off", "cap"), chip("HAT_SW: " + (r.usb ? "USB4" : "GPIO"), r.usb ? "c-usb" : "c-off", "p1"),
        chip("Grove: " + (g.i2c ? "I2C" : "UART"), g.i2c ? "c-rf" : "c-warn", "grove"), chip("Grove 5V " + (g.v5 ? "on" : "off"), g.v5 ? "c-ok" : "c-off", "grove"),
        chip("Camera " + (cam == null ? "?" : cam ? "on" : "off"), cam ? "c-ok" : "c-warn", "cam")]));
  }
  // a link beside (not inside) its button: real <a href>, so the keyboard reaches it
  const settingsLink = (id, cls) => {
    const t = SETTINGS_OF(id, d, enabled);
    if (!t) return null;
    return h("a", { class: cls, href: t.href, text: "Settings ›", "aria-label": (TITLE[id] || id) + " settings",
      onclick: (ev) => { if (t.want) jbw.want = t.want; if (t.onclick) { if (ev && ev.preventDefault) ev.preventDefault(); t.onclick(); } } });
  };
  const tile = (id, title) => {
    const [cls, , line] = look(id);
    const lnk = settingsLink(id, "hm-set");
    const btn = h("button", { type: "button", class: "hm-tile" + (sel === id ? " sel" : ""), "aria-pressed": String(sel === id), onclick: () => pick(id) },
      h("span", { class: "hm-tile-top" }, h("span", { class: "t", text: title }), h("span", { class: "hm-dot " + cls, "aria-hidden": "true" })), h("span", { class: "s", text: line }));
    return h("div", { class: "hm-tilewrap" }, btn, lnk);
  };
  function renderBody() {
    if (layer === "conn") {
      body.replaceChildren(h("div", { class: "head" }, h("h2", { text: "Connected interfaces" }), h("span", { class: "note", text: "Tap to inspect" })),
        h("div", { class: "hm-tiles" }, tile("wifi", "Wi-Fi & Tailscale"), tile("eth", "Ethernet"), tile("usba", "USB-A"), tile("usbc1", "USB-C 1"),
          tile("usbc2", "USB-C 2 power"), tile("cap", "EXT Cap bus"), tile("bt", "Bluetooth"), tile("hdmi", "HDMI"), tile("console", "Console")));
      return;
    }
    const r = capRails(), g = grove(), on = r.v5 === "on";
    const pins = PINS.map(([n, gp, alt, type]) => {
      const usb = type === "usb" && r.usb;
      return h("button", { type: "button", class: "hm-pin" + (sel === "p" + n ? " sel" : "") + (!on && !["pwr", "gnd"].includes(type) || type === "pwr" && n === 12 && !on ? " off" : ""),
        "aria-label": "Pin " + n + ": " + (usb ? alt : gp), onclick: () => pick("p" + n) },
      h("span", { class: "pn", text: "P" + n }), h("span", { class: "pd t-" + (usb ? "usb" : type), "aria-hidden": "true" }), h("span", { class: "pl", text: usb ? alt : gp }));
    });
    const wire = (cls, a, b) => h("div", { class: "hm-wire" }, h("div", { class: "sw " + cls }), h("div", { class: "w1 mono", text: a }), h("div", { class: "w2", text: b }));
    const gp = P("grove");
    body.replaceChildren(...[
      h("div", { class: "head" }, h("h2", { text: "EXT 14-pin Cap bus (JP3)" }), ui.pill(!P("cap") ? "Not reported" : on ? "EXT_3V3 on" : "5V OUT off", on ? "ok" : "idle")),
      !on && P("cap") ? h("p", { class: "warn", text: "5V OUT is off, so the EXT translators are unpowered: no EXT signal works until it is on (Detect turns it on only for the probe)." }) : null,
      h("div", { class: "hm-pins" }, ...pins),
      h("div", { class: "head" }, h("h2", { text: "Grove (HY2.0-4P)" }), ui.pill(!gp ? "Not reported" : g.i2c ? "I2C mode" : "UART mode", g.i2c ? "ok" : "warn")),
      h("button", { type: "button", class: "hm-wires quiet", "aria-label": "Grove: show details", onclick: () => pick("grove") },
        wire("w-black", "GND", "Black"), wire("w-red", "5V " + (g.v5 ? "on" : "off"), "Red"),
        wire("w-yellow", g.i2c ? "G2 SDA" : "G14 TX", "Yellow"), wire("w-white", g.i2c ? "G3 SCL" : "G15 RX", "White")),
      !g.i2c && on ? h("p", { class: "warn", text: "Grove UART and the EXT UART (G14/G15) are the same UART: don't use both at once." }) : null,
      h("div", { class: "head" }, h("h2", { text: "Buses & I/O" }), h("span", { class: "note", text: "Tap to inspect" })),
      h("div", { class: "hm-tiles" }, tile("i2c", "I2C1 bus"), tile("hub", "USB hub"), tile("audio", "Audio jack"), tile("cam", "Camera"), tile("sd", "SD card"), tile("power", "Power"))].filter(Boolean));
  }

  // ---- the inspector ----
  const kvGrid = (pairs) => h("div", { class: "hm-kv" }, ...pairs.filter((x) => x && x[1] != null && x[1] !== "").map(([k, v]) =>
    h("div", { class: "kv" + (k ? "" : " full") }, k ? h("span", { class: "k", text: k }) : null, h("span", { class: "v", text: String(v) }))));
  const sysfs = (t) => h("p", { class: "hm-sysfs mono", text: t });
  const link = (text, href, cls, before) => h("a", Object.assign({ href, class: "btn " + (cls || ""), text }, before ? { onclick: before } : {}));
  // the kit's action, with the inspector held while it runs and while its error shows (polls redraw it), redrawn on success
  const act = (btn, fn, o) => ui.action(btn, async (e) => {
    busyN++;
    try { const r = await fn(e); if (r && r.ok === false) holdUntil = Date.now() + 10000; return r; } finally { busyN--; }
  }, Object.assign({}, o, { done: (r) => { const t = typeof o.done === "function" ? o.done(r) : o.done; renderInsp(); return t; } }));
  const reach = (z) => !z ? null : h("div", { class: "sect" }, h("h3", { text: "Reachable on " + z.name }),
    h("div", { class: "fw-chips" }, ...(z.services.length ? z.services.map((s) => ui.pill(s.name + " · " + (FW_WORD[s.state] || s.state), FW_TONE[s.state] || "idle"))
      : [h("span", { class: "note", text: "Nothing is let in here." })])));
  const fwNote = () => (!d.fw ? h("p", { class: "note", text: "The firewall's view is not available." }) : null);

  function portActs(p) {   // what the I/O page offered on a port's card, plus Eject for a drive
    const out = [];
    const tty = (p.sum.match(/\b(tty(?:USB|ACM)\d+)\b/) || [])[1];
    if (tty && enabled("serial")) out.push(ui.btn("Open console", "primary", () => { jbw.pickPort = tty; location.hash = "#m/serial"; }));
    if (SOCKET[p.name] && enabled("files")) {
      const mine = d.drives.filter((r) => r.socket === SOCKET[p.name]);
      for (const r of mine) {
        const nm = mine.length > 1 ? ": " + (r.label || r.dev) : "";
        out.push(ui.btn("Open files" + nm, "primary", () => { jbw.pickRoot = r.id; location.hash = "#files"; }));
        const ej = ui.btn("Eject" + nm);
        act(ej, async () => { const x = await api("/api/m/files/eject", { root: r.id }, { timeout: 120000 }); load(); return x; },
          { confirm: "Eject " + r.name + "? Everything is written out and the drive is unmounted; then it can be unplugged.",
            ok: "Eject", busy: "Ejecting…", done: r.name + " ejected: you can unplug it" });
        out.push(ej);
      }
    }
    if (SOCKET[p.name] && enabled("usbip")) {
      for (const u of d.usb.filter((x) => x.socket === SOCKET[p.name])) {
        if (u.shared) { out.push(link("Shared over USB/IP", "#m/usbip")); continue; }
        const b = ui.btn("Share over USB/IP");
        act(b, async () => { const x = await api("/api/m/usbip/share", { busid: u.busid }); load(); return x; },
          { confirm: "Share " + u.product + " over USB/IP? cp0 stops using it, and a PC on Tailscale or the hotspot can attach it.",
            ok: "Share", busy: "Sharing…", done: u.product + " shared: the attach command is on USB passthrough" });
        out.push(b);
      }
    }
    if (SOCKET[p.name] && p.st !== 0) {   // power-cycle the hub port (devctl.py); refused while mounted or shared
      const b = ui.btn("Replug");
      act(b, async () => { const x = await api("/api/io/replug", { port: p.name, confirm: true }, { timeout: 30000 }); setTimeout(load, 3000); return x; },
        { confirm: "Replug " + SOCKET[p.name] + "? Its power goes off for 2 s and the device starts again, as if unplugged.", ok: "Replug",
          busy: "Replugging…", done: SOCKET[p.name] + " replugged" });
      out.push(b);
    }
    return out;
  }
  function scanBtn() {
    const scan = ui.btn("Scan I2C");
    act(scan, async () => { const r = await api("/api/io/grove_scan", {}); if (r.ok) setTimeout(load, 1500); return r; },
      { busy: "Scanning…", done: "Scan started: addresses appear in a moment" });
    return scan;
  }
  // what the last Detect found and when, never "attached": Caps come and go, and only Detect looks (it powers the Cap).
  // It knows three chips; any other Cap answers as nothing. The 5 V state after.
  function capLine() {
    const c = d.cap.cap, when = c && c.time ? " (" + new Date(c.time * 1000).toLocaleString([], { dateStyle: "short", timeStyle: "short" }) + ")" : "";
    const what = !c ? "Not detected yet: Detect powers the Cap for a moment and asks what is on it."
      : d.cap.stale ? "Not checked since restart: Detect powers the Cap for a moment and asks what is on it."
      : c.name === "none detected" ? "The last Detect" + when + " found no chip it knows (Sub-GHz CC1101, LoRa SX1262, NFC ST25R3916): another Cap may be fitted, or none."
      : "The last Detect" + when + " found " + c.name + ". Caps can be swapped: Detect again to check.";
    return h("p", { class: "note", text: what + (d.cap.power != null ? " · 5 V " + (d.cap.power ? "on" : "off") : "") + (d.cap.busy ? " · in use by Sub-GHz" : "") });
  }
  function camActs() {
    if (!d.dev) return [];
    const off = d.dev.camera_off, b = ui.btn(off ? "Turn camera on" : "Turn camera off", off ? "primary" : "");
    act(b, async () => { const r = await api("/api/devctl/camera", { on: !!off }, { timeout: 60000 }); await load(); return r; },
      { confirm: off ? null : "Turn the camera off? Live, motion and timelapse stop and nothing can use it until you turn it back on. It stays off after a reboot.",
        ok: "Turn off", busy: "Switching…", done: () => (d.dev.camera_off ? "Camera off" : "Camera on") });
    return [b, enabled("camera") || enabled("intercom") ? link("Open OnSite", "#m/onsite") : null];
  }

  function view(id) {   // [pill text, tone, ...body]
    const s = d.st, p = P(id);
    const pin = id.match(/^p(\d+)$/) && PINS.find((x) => "p" + x[0] === id);
    if (pin) {
      const r = capRails(), [n, gp, alt, type, desc] = pin;
      return [type === "pwr" || type === "gnd" ? "Power" : r.v5 === "on" ? "Active" : "Unpowered", r.v5 === "on" || type === "gnd" ? "ok" : "idle",
        h("p", { class: "muted", text: desc }),
        kvGrid([["Pin", n + (n <= 7 ? " (top row, column " + n + ")" : " (bottom row, column " + (15 - n) + ")")], ["Default", gp], ["Other use", alt !== gp ? alt : ""],
          ["EXT_3V3", r.v5 === "on" ? "on" : r.v5 ? "off" : "unknown"], type === "usb" ? ["HAT_SW", r.usb ? "USB (hub port 4)" : "GPIO"] : null, ["Protection", type === "pwr" || type === "gnd" ? "" : "33 Ω + level translator"]]),
        sysfs("/sys/class/leds/ext_5v_out/brightness → " + (r.v5 === "on" ? 1 : r.v5 === "off" ? 0 : "?") + (type === "usb" ? " · ext_usb_gpio_fun → " + (r.usb ? 1 : 0) : "")),
        h("p", { class: "note", text: "Read only here: Detect switches 5V OUT on just for its probe. Hot-plugging a Cap is not supported: power off first." })];
    }
    switch (id) {
      case "you": {
        const y = you() || {}, z = youZone();
        return [W.via(d.st) || "…", y.zone ? "ok" : "idle",
          kvGrid([["How you're connected", W.via(d.st)], ["Encryption", y.zone === "tailscale" ? "Tailscale (encrypted VPN)" : ""], ["Your address", y.addr], ["cp0 on this link", z ? z.addr : ""], ["Interface", z ? z.ifaces.join(", ") : ""],
            ["Round trip", d.rtt != null ? d.rtt + " ms (this page to jbweb)" : ""], ["USB", deviceMode() ? "Device mode (gadget)" : "Host mode (hub on)"]]),
          y.via === null && y.zone === "tailscale" ? h("p", { class: "note", text: "Through tailscale serve: the guard never sees this path." }) : null,
          reach(z), fwNote(), h("div", { class: "btns" }, link("Firewall", "#firewall"), ui.btn("I/O & Buses layer", "", () => setLayer("io")))];
      }
      case "cp0": {
        const y = d.sys || {}, m = y.mem || {}, c = y.cpu || {};
        return [c.temp_c != null ? c.temp_c + " °C" : "cp0", "ok",
          kvGrid([["Host", s.host], ["jbweb", jbw.version], ["Memory free", m.avail_mb != null ? m.avail_mb + " of " + m.total_mb + " MB" : ""],
            ["CPU", c.pct != null ? c.pct + "%" + (c.temp_c != null ? " · " + c.temp_c + " °C" : "") : ""], ["SD card", (P("sd") || {}).sum],
            ["Module", "Raspberry Pi CM0 (RP3A0, 4× A53 at 1 GHz, 512 MB)"], ["Display", "1.9\" ST7789V3, 320 × 170"]]),
          sysfs("/dev/fb_lcd · /dev/input/cardputer-zero-internal"), h("div", { class: "btns" }, link("System & Power", "#system"))];
      }
      case "wifi": {
        const hz = zone("hotspot"), wz = zone("wifi"), tz = zone("tailscale"), n = s.net, wUp = W.wifiUp(n), jb = s.service === "up";
        const opt = (k) => ({ on: "on", off: "off", missing: "on, but Tailscale is not installed" }[k] || "");
        return [s.ap === 1 ? "Hotspot on" : wUp ? "On Wi-Fi" : "Off", s.ap === 1 || wUp ? "ok" : "idle",
          kvGrid([["Wi-Fi", W.wifi(n)], ["cp0 on Wi-Fi", wUp ? n.wifi.addr || (wz && wz.addr) : ""], ["Internet", W.internet(n, wUp || !!(s.eth && s.eth.up))],
            ["Hotspot", !jb ? "jumpboxd " + (s.service || "down") : s.ap === 1 ? "on · " + (s.clients || 0) + (s.clients === 1 ? " client" : " clients") + (s.channel ? " · ch " + s.channel : "") : "off"],
            ["Hotspot name", s.ssid], ["cp0 on the hotspot", s.ap === 1 ? hz && hz.addr : ""], ["Hotspot clients' internet", jb && s.ap === 1 ? W.sharing(s) : ""],
            ["Tailscale", W.ts(n)], ["Tailscale address", W.tsOn(n) ? n.ts.addr || (tz && tz.addr) : ""], ["Tailnet", W.tsOn(n) ? n.ts.tailnet : ""],
            ["VLANs over Tailscale", jb ? opt(s.tailscale) : ""]]),
          s.ap !== 1 && jb ? h("p", { class: "note", text: ["JumpBox off: hotspot off.", W.still(s)].filter(Boolean).join(" ") }) : null,
          reach(hz), reach(tz), reach(wz), fwNote(),
          h("p", { class: "note", text: "Turn the hotspot on or off on the JumpBox card below." }),
          enabled("jumpbox") ? h("div", { class: "btns" }, link("Open JumpBox", "#m/jumpbox")) : null];
      }
      case "eth": {
        const profs = (s.profiles || []).map((x) => [x.name + (x.vlan ? " (VLAN " + x.vlan + ")" : ""), withMasks(x.addr) + (x.up ? " · up" : x.on ? " · down" : " · off")]);
        return [...pill(p), p ? null : h("p", { class: "muted", text: "jumpboxd doesn't report Ethernet now." }),
          h("p", { class: "bad-box", text: "Not passive-PoE safe: the HR961160C magjack's centre taps are terminated (4 × 75 Ω). Never plug it into a passive PoE injector." }),
          kvGrid(kv(p)), profs.length ? h("h3", { text: "VLAN profiles" }) : null, profs.length ? kvGrid(profs) : null,
          reach(zone("eth")), fwNote(), sysfs("/sys/class/net/eth0"),
          h("div", { class: "btns" }, ...(p ? portActs(p) : []), enabled("backups") ? link("Backup server", "#m/backups") : null, enabled("jumpbox") ? link("VLAN profiles", "#m/jumpbox") : null)];
      }
      case "usba": case "usbc1": case "usbc2": case "hdmi": case "audio": case "sd": case "console": {
        const tips = { hdmi: "HDMI may take /dev/fb0: the built-in LCD is always /dev/fb_lcd.", usbc2: "Charging is through this port in either USB mode.",
          usbc1: deviceMode() ? "USB device mode: the hub, USB-A, Ethernet and EXT USB are off." : "Host mode: hub port 3." };
        const ser = id === "console" && enabled("serial") ? d.serial.map((x) => ui.btn("Open " + x.label, x.busy ? "" : "primary", () => { jbw.pickPort = x.id; location.hash = "#m/serial"; })) : [];
        return [...pill(p), p ? null : h("p", { class: "muted", text: "jumpboxd doesn't report this port now." }), tips[id] ? h("p", { class: "note", text: tips[id] }) : null,
          kvGrid(kv(p)), h("div", { class: "btns" }, ...(p && id !== "console" ? portActs(p) : []), ...ser, id === "console" && enabled("serial") ? link("Serial", "#m/serial") : null)];
      }
      case "power": {
        const b = battery();
        return [...pill(p), kvGrid([["Source", (s.power || {}).text], b ? ["Battery", b.pct + "% · " + b.v.toFixed(2) + " V"] : null,
          b ? ["Current", (b.ma > 0 ? "+" : "") + b.ma + " mA (" + (b.ma > 0 ? "in" : "out") + " " + Math.abs(b.w).toFixed(2) + " W)"] : null,
          ...kv(p).filter(([k]) => k !== "Battery")]),
          (s.power && !s.power.sure) ? h("p", { class: "note", text: "No charger signal reaches the CPU on this board, so plugged in is read from the fuel gauge's current." }) : null,
          sysfs("/sys/class/power_supply/bq27220-0"), h("div", { class: "btns" }, link("Power & battery saver", "#power"))];
      }
      case "grove": {
        const g = grove();
        return [...pill(p), kvGrid(kv(p)),
          sysfs("/sys/class/leds/grove_fun/brightness → " + (g.i2c ? "1 (I2C)" : "0 (UART)") + " · grove_5v_out → " + (g.v5 ? 1 : 0)),
          h("p", { class: "note", text: "The mode and 5 V are read here; in UART mode Grove is the Serial page's Grove UART." }),
          h("div", { class: "btns" }, ...(p && g.i2c ? [scanBtn()] : []), ...(p ? portActs(p) : []), !g.i2c && enabled("serial") ? link("Grove UART", "#m/serial") : null)];
      }
      case "i2c": {
        const g = grove();
        return [g.found ? g.found.split(/\s+/).filter(Boolean).length + " on Grove" : I2C.length + " internal", "ok",
          kvGrid([["Bus", "I2C1: G2 SDA, G3 SCL, 100 kHz"], ["Found on Grove", g.found || (g.i2c ? "none yet: Scan I2C" : "Grove is in UART mode")]]),
          h("h3", { text: "Internal chips (skipped by the scan)" }), kvGrid(I2C), h("div", { class: "btns" }, g.i2c && P("grove") ? scanBtn() : null)];
      }
      case "hub": {
        const dm = deviceMode(), r = capRails();
        return [dm ? "Device mode" : "Host mode", dm ? "warn" : "ok",
          h("p", { class: "muted", text: dm ? "The USB switch is toward device: cp0 is a USB gadget on USB-C 2, and the hub with USB-A, Ethernet and the Cap's USB is off."
            : "The CM0 feeds the GL852G hub." }),
          kvGrid([["Port 1", "Ethernet · " + ((P("eth") || {}).sum || "—")], ["Port 2", "USB-A · " + ((P("usba") || {}).sum || "—")],
            ["Port 3", "USB-C 1 · " + ((P("usbc1") || {}).sum || "—")], ["Port 4", "Cap pins · " + (r.usb ? "USB" : "GPIO (not USB)")]])];
      }
      case "cap": {
        const subghz = /cc1101/i.test(capName() || "") && enabled("subghz") ? link("Open Sub-GHz", "#m/subghz", "primary") : null;
        const detBtn = ui.btn("Detect");
        act(detBtn, async () => { const r = await api("/api/io/cap_detect", {}, { timeout: 90000 }); if (r.ok) load(); return r; },
          { busy: "Detecting…", done: (r) => "Cap: " + r.j.cap.name });
        return [...pill(p), capLine(), kvGrid(kv(p)), sysfs("/sys/class/leds/{ext_5v_out,ext_usb_gpio_fun}"),
          h("div", { class: "btns" }, detBtn, subghz, ...(p ? portActs(p) : []), ui.btn("Pin map", "", () => { sel = "p1"; setLayer("io"); }))];
      }
      case "cam":
        return [d.dev && d.dev.camera_off ? "Off" : pill(p)[0], d.dev && d.dev.camera_off ? "warn" : pill(p)[1],
          d.dev && d.dev.camera_off ? h("p", { class: "warn", text: "Camera off: nothing can use it (Live, motion, timelapse, the Cardputer's Camera app)." }) : null,
          kvGrid(kv(p)), h("div", { class: "btns" }, ...camActs())];
      case "bt": {
        const b = d.bt, z = zone("bluetooth");
        const conns = [...((b && b.pan.clients) || []).map((x) => [x.name || x.mac || "a device", "network"]), ...((b && b.spp.clients) || []).map((x) => [x.name || x.mac || "a device", "serial console"])];
        const devs = (btDevs || []).filter((x) => x.connected).map((x) => [x.name || x.mac, "connected from cp0"]);
        return [b ? "On" : "Off", b ? "ok" : "idle",
          kvGrid([["State", !b ? "Off (or its helper is not running)" : b.ready ? "On" : "Starting"], ["cp0", b && b.ready ? (b.name || "cp0") + " · " + b.address : ""],
            ["Network (PAN)", b ? (b.pan.on ? "on · " + b.pan.address : "off") : ""]]),
          conns.length || devs.length ? h("h3", { text: "Connected" }) : null, conns.length || devs.length ? kvGrid([...conns, ...devs]) : null,
          reach(z), h("div", { class: "btns" }, link("Open Bluetooth", "#system", "", () => { jbw.want = "system:bt"; }))];
      }
      default: return ["", "idle"];
    }
  }
  function renderInsp() {
    const [pt, tn, ...kids] = view(sel);
    insp.replaceChildren(h("div", { class: "head" }, h("h2", { text: TITLE[sel] || (sel[0] === "p" ? "EXT pin " + sel.slice(1) : sel) }), pt ? ui.pill(pt, tn) : null), ...kids.filter(Boolean));
  }

  function renderPower() {
    const b = battery(), pw = d.st.power || {}, s = d.st;
    const pct = b ? b.pct : typeof s.battery === "number" ? s.battery : null;
    const fill = h("div", { class: "hm-pwr-fill " + (pw.state === "charging" || pw.state === "full" ? "c-pwr" : pct != null && pct < 20 ? "c-bad" : "c-ok") });
    fill.style.width = (pct || 0) + "%";
    const left = b && b.ma < 0 && b.w ? (6.475 * b.pct / 100) / Math.abs(b.w) : null;   // 1750 mAh at 3.7 V (docs/HARDWARE.md)
    const rails = det(P("power"), "Cap 5V").replace(/\s+/g, " ");
    power.replaceChildren(
      h("div", { class: "head" }, h("h2", { text: "Battery & 5 V rails" }), h("a", { class: "hm-set", href: "#power", text: "Power settings ›" }), ui.pill(b ? (b.ma > 0 ? "+" : "−") + Math.abs(b.w).toFixed(2) + " W" : pct != null ? pct + "%" : "—",
        pw.state === "charging" ? "ok" : pct != null && pct < 20 ? "bad" : "idle")),
      h("div", { class: "hm-pwr", role: "img", "aria-label": "Battery " + (pct != null ? pct + "%" : "unknown") }, fill),
      h("div", { class: "hm-pwr-leg num" }, h("span", { text: pw.text || "Power source unknown" }), b ? h("span", { text: b.v.toFixed(2) + " V · " + (b.ma > 0 ? "+" : "") + b.ma + " mA" }) : null,
        rails ? h("span", { text: "Cap 5V " + rails }) : null),
      h("p", { class: "note", text: (det(P("power"), "Budget") ? "Budget " + det(P("power"), "Budget") + " on battery. " : "")
        + (left ? "About " + left.toFixed(1) + " h left at this draw." : "") }));
  }

  // ---- loading ----
  async function loadBt() {
    if (!d.bt) return;
    const r = await api("/api/bluetooth");   // the root helper's bt-list: only when you look at Bluetooth
    if (dead) return;
    btDevs = r.ok ? r.j.devices || [] : null;
    if (sel === "bt" && !busyN && Date.now() >= holdUntil) renderInsp();
  }
  async function load() {
    clearTimeout(timer);
    const none = Promise.resolve({ ok: false });
    const t0 = Date.now();
    const stP = api("/api/status").then((r) => { d.rtt = Date.now() - t0; return r; });
    const [st, io, cap, fw, u, f, dv, bt, se] = await Promise.all([stP, api("/api/io"), api("/api/io/cap"), api("/api/firewall"),
      enabled("usbip") ? api("/api/m/usbip/status") : none, enabled("files") ? api("/api/m/files/status") : none, api("/api/devctl"),
      api("/api/bluetooth/state"), enabled("serial") ? api("/api/m/serial/status") : none]);
    if (dead) return;
    if (st.ok) d.st = Object.assign({}, jbw.status(), st.j); else { d.st = jbw.status(); d.rtt = null; }
    d.ports = io.ok ? Object.fromEntries(io.j.ports.map((p) => [p.name, p])) : {};
    d.cap = cap.ok ? cap.j : {};
    d.fw = fw.ok ? fw.j : null;
    d.usb = u.ok ? u.j.devices || [] : [];
    d.drives = f.ok ? (f.j.roots || []).filter((x) => x.kind === "usb") : [];
    d.dev = dv.ok ? dv.j : null;
    d.bt = bt.ok && bt.j && !bt.j.down && bt.j.pan ? bt.j : null;
    d.serial = se.ok ? se.j.ports || [] : [];
    state.textContent = io.ok ? "Updated " + new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "Ports: " + ui.errText(io);
    render();
    if (document.visibilityState !== "hidden") timer = setTimeout(load, 5000);
  }
  function visibility() {
    if (document.visibilityState === "hidden") clearTimeout(timer);
    else load();
  }
  document.addEventListener("visibilitychange", visibility);
  render();
  load();
  if (sel === "bt") loadBt();
  return {
    stop: () => { dead = true; clearTimeout(timer); document.removeEventListener("visibilitychange", visibility); },
    sys: (j) => { d.sys = j; if (!dead) render(); },
  };
};
