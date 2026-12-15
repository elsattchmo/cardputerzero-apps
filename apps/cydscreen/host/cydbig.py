"""The 800x480 big-screen UI (pycairo): theme, drawing primitives and BigSource, the rail with Home, Apps, Net, Tools
and Settings; an open app, the maze and the detail pages are cydhome.HomeSource's, scaled 2x."""
import collections
import math
import socket
import time

import cydbar
import cydhome
import p4stream

try:
    import cairo
except ImportError:
    cairo = None
try:
    import numpy as np
except ImportError:
    np = None

THEME = {"bg": (10, 12, 16), "panel": (22, 26, 34), "edge": (48, 54, 66), "fg": (232, 234, 238),
         "dim": (138, 146, 158), "accent": (0, 174, 239), "green": (59, 178, 115),
         "amber": (240, 180, 41), "red": (229, 72, 77)}


def available():
    return cairo is not None and np is not None   # BigSource scales HomeSource's views with numpy


def _rgb(ctx, colour, alpha=1.0):
    r, g, b = (v / 255 for v in THEME[colour])
    ctx.set_source_rgba(r, g, b, alpha)


def font(ctx, size, bold=False):
    ctx.select_font_face("DejaVu Sans", cairo.FONT_SLANT_NORMAL,
                         cairo.FONT_WEIGHT_BOLD if bold else cairo.FONT_WEIGHT_NORMAL)
    ctx.set_font_size(size)


def _round_rect(ctx, x, y, w, h, r):
    ctx.new_sub_path()
    ctx.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    ctx.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    ctx.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    ctx.arc(x + r, y + r, r, math.pi, 1.5 * math.pi)
    ctx.close_path()


def card(ctx, x, y, w, h, r=8):
    _round_rect(ctx, x + .5, y + .5, w - 1, h - 1, r)
    _rgb(ctx, "panel")
    ctx.fill_preserve()
    _rgb(ctx, "edge")
    ctx.set_line_width(1)
    ctx.stroke()


def text(ctx, x, y, s, size, colour="fg", bold=False, anchor="left"):
    """Draw s with its baseline at y; return its width."""
    font(ctx, size, bold)
    w = ctx.text_extents(s).x_advance
    ctx.move_to(x - (w if anchor == "right" else w / 2 if anchor == "centre" else 0), y)
    _rgb(ctx, colour)
    ctx.show_text(s)
    return w


def spark(ctx, x, y, w, h, values, colour="accent", vmax=None):
    """A None in values (a failed read) is a gap: the line breaks there."""
    if len(values) < 2:
        return
    top = vmax if vmax else (max((v for v in values if v is not None), default=0) or 1)
    pts = [None if v is None else (x + w * i / (len(values) - 1), y + h - h * min(max(v, 0), top) / top)
           for i, v in enumerate(values)]
    runs, run = [], []
    for p in pts + [None]:
        if p is not None:
            run.append(p)
            continue
        if len(run) > 1:
            runs.append(run)
        run = []

    def line(run):
        ctx.move_to(*run[0])
        for (x0, y0), (x1, y1) in zip(run, run[1:]):
            mx = (x0 + x1) / 2
            ctx.curve_to(mx, y0, mx, y1, x1, y1)

    ctx.save()
    ctx.set_line_width(2)
    ctx.set_line_join(cairo.LINE_JOIN_ROUND)
    for run in runs:
        line(run)
        ctx.line_to(run[-1][0], y + h)
        ctx.line_to(run[0][0], y + h)
        ctx.close_path()
        _rgb(ctx, colour, 0.18)
        ctx.fill()
        line(run)
        _rgb(ctx, colour)
        ctx.stroke()
    if pts[-1] is not None:
        _rgb(ctx, colour)
        ctx.arc(*pts[-1], 3.5, 0, 2 * math.pi)
        ctx.fill()
    ctx.restore()


def ring(ctx, cx, cy, r, frac, colour):
    frac = min(max(frac, 0.0), 1.0)
    ctx.save()
    ctx.set_line_width(8)
    ctx.set_line_cap(cairo.LINE_CAP_ROUND)
    ctx.new_path()
    ctx.arc(cx, cy, r, 0, 2 * math.pi)
    _rgb(ctx, "edge")
    ctx.stroke()
    if frac > 0:
        ctx.new_path()
        ctx.arc(cx, cy, r, -math.pi / 2, -math.pi / 2 + 2 * math.pi * frac)
        _rgb(ctx, colour)
        ctx.stroke()
    ctx.restore()


def bars(ctx, x, y, w, h, series):
    """Grouped bars: series is [(values, colour)], one group per index, scaled to the overall max."""
    n = max((len(v) for v, _ in series), default=0)
    top = max((max(v, default=0) for v, _ in series), default=0) or 1
    if not n:
        return
    gw = w / n
    bw = gw * 0.8 / len(series)
    for g in range(n):
        for k, (vals, colour) in enumerate(series):
            if g >= len(vals):
                continue
            bh = max(h * vals[g] / top, 1)
            bx = x + g * gw + gw * 0.1 + k * bw
            r = min(3, bw / 2, bh)
            ctx.new_sub_path()
            ctx.arc(bx + bw - r, y + h - bh + r, r, -math.pi / 2, 0)
            ctx.line_to(bx + bw, y + h)
            ctx.line_to(bx, y + h)
            ctx.arc(bx + r, y + h - bh + r, r, math.pi, 1.5 * math.pi)
            ctx.close_path()
            _rgb(ctx, colour)
            ctx.fill()


def temp_colour(c):
    return "dim" if c is None else "accent" if c < 60 else "amber" if c < 75 else "red"


def surface_to_565(surf):
    """Little-endian RGB565 bytes of a FORMAT_RGB16_565 surface, stride padding removed."""
    surf.flush()
    data, stride, row = bytes(surf.get_data()), surf.get_stride(), surf.get_width() * 2
    return b"".join(data[i * stride:i * stride + row] for i in range(surf.get_height()))


# ---- BigSource ----
W, H = 800, 480
NA = "—"
_clock = time.localtime   # tests replace it
RAIL = (("rail_home", "home", "Home"), ("rail_apps", "grid", "Apps"), ("rail_net", "net", "Net"),
        ("rail_tools", "tools", "Tools"), ("rail_settings", "custom", "Settings"))
RAIL_BOX = {k: (0, 396 if k == "rail_settings" else 8 + 80 * i, 72, 76) for i, (k, _, _) in enumerate(RAIL)}
CLOCK, STATUS, NET_CARD = (84, 12, 412, 68), (508, 12, 284, 68), (84, 92, 412, 196)
TEMP_RING = (760, 46, 22)   # the temperature gauge: centre and radius
TILE_BOX = [(84 + 140 * i, 300, 132, 168) for i in range(3)]
ACT_BOX = [(508, 92 + 96 * i, 284, 84) for i in range(4)]
HEAD = (84, 0, 708, 56)   # a page's title
TOOLS = (("tool_cast", "Cast", "Show a PC or phone here (VNC)"), ("tool_scan", "Wi-Fi scan", "Networks in range"),
         ("tool_ble", "Bluetooth scan", "Devices nearby (10 s)"),
         ("tool_ping", "Ping", "Is a host answering?"),
         ("tool_reach", "Reach test", "Which services answer, and how fast"))
TOOL_BOX = [(84, 64 + 82 * i, 708, 74) for i in range(len(TOOLS))]
BLE_TOOL_S = 10   # Tools' Bluetooth scan: this long; the page gives up 5 s after
BLE_ROWS, BLE_ROW_H = 10, 40   # the Bluetooth page: the strongest devices, one row each
CAST_ROWS = 6   # the Cast page: sources found, then saved ones
CAST_MSG = (84, 372, 708, 32)   # Cast's message line (both pages)
CAST_BUTTONS = {"cast_scan": (84, 410, 220, 60), "cast_add": (328, 410, 220, 60), "cast_resume": (572, 410, 220, 60)}
CAST_ACCEPT = {"cast_accept": (84, 320, 460, 46), "cast_allowed": (556, 320, 236, 46)}   # boards with Accept casts:
# the switch and the allowed devices' page in the last row's place
ALLOWED_MAX, ALLOWED_Y, ALLOWED_H = 8, 100, 34   # 8 rows end above the message line   # the allowed devices' page: one row each, Forget at its right
ALLOWED_BUTTONS = {"cast_forget_all": (84, 410, 340, 60), "cast_back": (452, 410, 340, 60)}
CAST_ADD = {"cast_host": (84, 80, 708, 64), "cast_pass": (84, 170, 708, 64), "cast_save": (84, 260, 708, 56),
            "cast_go": (84, 410, 340, 60), "cast_cancel": (452, 410, 340, 60)}
DELEGATED = ("app", "maze", "detail")   # drawn by cydhome.HomeSource, 2x, centred
SMALL_X = (W - 2 * cydhome.W) // 2
SYNC = ("view", "page", "apps", "menu", "confirm", "strip", "pressed", "back_app", "hud", "warn", "installed", "busy",
        "order", "stats", "actions", "any_size", "full", "fill", "app_fb", "maze_cap", "running", "label", "kb", "frame")


def grid_layout(n_apps, page):
    """The Apps page as cydhome.grid_layout gives it, 5 x 3 tiles of 136 x 112 a page; prev / next when there is one."""
    pages = max(1, -(-n_apps // 15))
    page = max(0, min(page, pages - 1))
    g = {"pages": pages, "page": page}
    for i in range(min(15, n_apps - page * 15)):
        g["cell%d" % i] = ((84 + 136 * (i % 5), 60 + 112 * (i // 5), 136, 112), page * 15 + i)
    if page > 0:
        g["prev"] = (84, 412, 160, 56)
    if page < pages - 1:
        g["next"] = (632, 412, 160, 56)
    return g


RADIOS = {"wifi_radio": "Wi-Fi radio", "bt_radio": "Bluetooth radio"}   # Settings rows (boards with radio switches)
SD_MODES = {"board": "Board", "cp0": "cp0 drive", "off": "Off"}   # Settings' microSD row (boards with the slot)


# Labels, persisted values, display names and defaults shared by drawing and touch.
def _switch(label, default="on"):
    return label, {"off": "Off", "on": "On"}, default


def _levels(label, numbers, default):
    return label, {str(n): ("%d%%" % n if n else "Never") for n in numbers}, default


_TIMES = {"0": "Never", "30": "30 sec", "60": "1 min", "300": "5 min", "900": "15 min"}
CONTROLS = {
    "p4_stream": ("Video profile", p4stream.MODES, "auto"),
    "p4_fps": ("Frame cap", {n: n + " FPS" for n in p4stream.RATES}, "30"),
    "brightness": _levels("Brightness", (25, 40, 60, 80, 100), "60"),
    "battery_brightness": _levels("Battery brightness", (20, 30, 40, 60), "40"),
    "battery_low": _levels("Low battery sleep", (0, 10, 15, 25), "15"),
    "follow_backlight": _switch("Follow CP0 light"),
    "wake_touch": _switch("Wake on touch"),
    "fill": ("Picture fit", {"off": "1:1", "on": "Stretch", "zoom": "Zoom", "full": "Full screen"}, "off"),
    "codec": ("Encoding", {"auto": "Auto", "zlib": "Lossless", "jpeg": "JPEG"}, "auto"),
    "quality": ("Mirror JPEG quality", {s: s for s in ("60", "70", "80", "90")}, "80"),
    "sleep_after": ("Sleep on power", _TIMES, "60"),
    "battery_sleep_after": ("Sleep on battery", _TIMES, "30"),
    "app_idle": _switch("Slow idle apps"),
    "keys": _switch("Touch keys"),
    "key_bar": _switch("Key bar"),
    "status_line": _switch("Status line"),
    "touch": _switch("Touch to CP0", "off"),
    "screensaver": ("Screensaver", {"off": "Off", "maze": "Maze"}, "off"),
}
DIALS = {"brightness", "battery_brightness", "battery_low", "quality", "p4_fps"}
QUICK = ("p4_stream", "p4_fps", "brightness", "fill", "sleep_after", "wake_touch")
SECTIONS = {
    "Video": ("p4_stream", "p4_fps", "codec", "quality", "fill", "status_line"),
    "Power": ("brightness", "battery_brightness", "sleep_after", "battery_sleep_after", "battery_low", "follow_backlight"),
    "Touch": ("keys", "touch", "wake_touch", "key_bar", "screensaver", "more"),
    "Device": ("app_idle", "more", "wifi_radio", "bt_radio", "sd_mode"),
    "Home": ("order", "ca0", "ca1", "ca2", "ca3"),
}
PROFILE_HINT = {"auto": "Adaptive resolution", "sharp": "800 x 480 locked", "balanced": "640 x 384 locked",
                "smooth": "480 x 288 locked", "performance": "400 x 240 locked"}


def custom_layout(section="Quick", advanced=False, sd=False, radio=True, gpio=False):
    tabs = tuple(SECTIONS) + (("GPIO",) if gpio else ()) if advanced else ("Quick", "Home")
    if section not in tabs:
        section = tabs[0]
    lay = {"ui_easy": (84, 58, 97, 48), "ui_advanced": (181, 58, 121, 48)}
    for i, tab in enumerate(tabs):
        x = 316 + 476*i//len(tabs)
        lay["tab_" + tab] = (x, 58, 316 + 476*(i+1)//len(tabs) - x, 48)
    if section == "GPIO":
        return lay
    keys = QUICK if section == "Quick" else SECTIONS[section]
    visible = [k for k in keys if (k != "sd_mode" or sd) and (k not in RADIOS or radio)]
    for i, k in enumerate(visible):
        x, y = 84 + 360*(i%2), 118 + 108*(i//2)
        if k in DIALS:
            lay["dec_" + k] = (x, y, 64, 98)
            lay[k] = (x+64, y, 284, 98)
        else:
            lay[k] = (x, y, 348, 98)
    return lay


def _fill(ctx, box, colour, r=10):
    x, y, w, h = box
    _round_rect(ctx, x, y, w, h, r)
    _rgb(ctx, colour)
    ctx.fill()


def fit(ctx, s, size, w, bold=False):
    font(ctx, size, bold)
    if ctx.text_extents(s).x_advance <= w:
        return s
    while s and ctx.text_extents(s + "…").x_advance > w:
        s = s[:-1]
    return s + "…"


def _rate(v):
    return NA if v is None else "%.1f MB/s" % (v / 1e6) if v >= 1e6 else "%.0f kB/s" % (v / 1e3) if v >= 1e3 else \
        "%.0f B/s" % v


def _bars(ctx, x, y, dbm, on=True):
    """Wi-Fi's four signal bars, bottom at y."""
    n = 0 if dbm is None or not on else sum(dbm >= t for t in (-85, -75, -65, -55))
    for b in range(4):
        ctx.rectangle(x + 6 * b, y - 4 * (b + 1), 4, 4 * (b + 1))
        _rgb(ctx, "accent" if b < n else "edge")
        ctx.fill()


def _icon_surface(app, size):
    """An app's icon (cydhome.icon_tile, Pillow RGBA) as a cairo surface; None without Pillow."""
    if cydhome.Image is None or np is None:
        return None
    im = cydhome.icon_tile(app.get("icon", ""), app.get("name", "?"), size)
    a = np.asarray(im, np.uint16)
    al = a[..., 3]
    bgra = np.dstack([a[..., 2] * al // 255, a[..., 1] * al // 255, a[..., 0] * al // 255, al]).astype(np.uint8)
    # shortcut: BGRA is ARGB32 on little-endian hosts only (cp0, x86); a big-endian host would need ARGB
    return cairo.ImageSurface.create_for_data(bytearray(bgra.tobytes()), cairo.FORMAT_ARGB32, size, size, size * 4)


class BigSource:
    """Mode Apps' own screens drawn natively at 800x480 for big screens, the same interface as cydhome.HomeSource
    (Top sets the state; read() gives RGB565 LE). Each read draws again only the parts whose inputs changed."""
    w, h = W, H
    PER_PAGE, COLS = 15, 5   # the Apps grid (Top's keyboard moves by them)

    def __init__(self, dash=None):
        self._small = cydhome.HomeSource(dash)   # app, maze, detail; its defaults are ours
        for k in SYNC:
            setattr(self, k, getattr(self._small, k))
        self.hist = self._small.hist
        self.events, self.rates, self.addrs = cydhome.EventLog(), {}, {}
        self.pins = []   # pinned app ids (grid hold): they fill Quick actions the settings leave "none"
        self.host = socket.gethostname()
        self._surf = cairo.ImageSurface(cairo.FORMAT_RGB16_565, W, H) if cairo else None
        self._keys, self._scene, self._out = {}, None, None
        self._net, self._rates_seen = collections.deque(maxlen=24), None   # (rx, tx) totals, one per HUD tick
        self._icons = {}
        self.radios = {k: "on" for k in RADIOS}  # the Settings page's radio rows: wifi_radio, bt_radio as the settings say (Top.refresh_home)
        self.ble = None   # the Bluetooth page: None scanning, a reason it failed, or the devices strongest first
        self.sd = ""      # the board's microSD card in a few words (boards with CAPS sd): Tools' title shows it
        self.sd_mode = "board"   # the Settings page's microSD row (shown once the board reported a card slot)
        self.p4_stream = "auto"
        self.p4_fps = "30"
        self.advanced, self.section = False, "Quick"
        self.has_gpio, self.jp1 = False, ()
        self.values = {k: default for k, (_, _, default) in CONTROLS.items()}
        self.connection = ""
        # the Cast page (Top fills it): rows None while scanning, [((host, port), title, sub)]; last (host, port);
        # accept: Accept casts on or off (None: the board can't); allowed: its devices allowed always [(addr, name)]
        self.cast = {"network": "", "rows": None, "msg": "", "wifi_off": False, "last": None, "accept": None,
                     "allowed": ()}
        self.cast_add = {"host": "", "pass_len": 0, "focus": "host", "save": False}   # never the password itself

    @property
    def fast(self):
        return self.view == "app" or self.view == "maze" and cydhome.MAZE_CAPS[self.maze_cap] in (0, 10)

    @property
    def motion(self):
        return self.view == "maze"

    @property
    def app_changed_at(self):
        return self._small.app_changed_at

    def _sync(self):
        for k in SYNC:
            setattr(self._small, k, getattr(self, k))

    def layout(self):
        if self.view in DELEGATED or self.menu:
            self._sync()
            lay = {k: (SMALL_X + 2 * v[0], 2 * v[1], 2 * v[2], 2 * v[3]) if isinstance(v, tuple) else v
                   for k, v in self._small.layout().items()}
            return dict(RAIL_BOX, **lay) if not self.menu else lay
        if self.confirm:
            return {"no": (200, 270, 190, 60), "yes": (410, 270, 190, 60)}
        lay = dict(RAIL_BOX)
        if self.view == "home":
            lay.update(clock=CLOCK, net=NET_CARD)
            lay.update((k, box) for box, k, a in self._slots() if a != "none")
        elif self.view == "grid":
            lay.update(grid_layout(len(self.apps), self.page))
        elif self.view == "tools":
            lay.update((k, TOOL_BOX[i]) for i, (k, _, _) in enumerate(TOOLS))
        elif self.view == "custom":
            lay.update(self._settings_layout())
        elif self.view == "cast":
            n = min(len(self.cast["rows"] or ()), self._cast_nrows())
            lay.update(("cast_row%d" % i, (84, 60 + 52 * i, 708, 46)) for i in range(n))
            lay.update(self._cast_buttons())
            if self.cast["accept"] is not None:
                lay.update(CAST_ACCEPT)
        elif self.view == "cast_allowed":
            n = min(len(self.cast["allowed"]), ALLOWED_MAX)
            lay.update(("cast_forget%d" % i, (692, ALLOWED_Y + ALLOWED_H * i, 100, ALLOWED_H - 4)) for i in range(n))
            lay.update((k, b) for k, b in ALLOWED_BUTTONS.items() if n or k == "cast_back")
        elif self.view == "cast_add":
            lay.update(CAST_ADD)
        return lay

    def _cast_nrows(self):   # the switch's row takes the last source row's place
        return CAST_ROWS - (self.cast["accept"] is not None)

    def _cast_buttons(self):
        """Cast's bottom row: Scan (Turn Wi-Fi on while the board's Wi-Fi is off), Add, Resume with a last source."""
        b = {"cast_wifi" if self.cast["wifi_off"] else "cast_scan": CAST_BUTTONS["cast_scan"],
             "cast_add": CAST_BUTTONS["cast_add"]}
        if self.cast["last"]:
            b["cast_resume"] = CAST_BUTTONS["cast_resume"]
        return b

    # ---- reading ----
    def read(self):
        if not cairo:
            return bytes(2 * W * H)
        p = self.pressed if self.pressed and time.monotonic() < self.pressed[1] else None
        pk = p and p[0]
        hud = self.hud or {}
        if self.rates is not self._rates_seen:   # a HUD tick: the traffic bars' next sample
            self._rates_seen = self.rates
            if self.rates:
                self._net.append(tuple(sum(v[i] for v in self.rates.values()) for i in (0, 1)))
        small = self.view in DELEGATED or self.menu
        scene = (self.view, bool(self.confirm), small,
                 (self.advanced, self.section, bool(self.sd), bool(self.radios), self.has_gpio, len(self.jp1)) if self.view == "custom" else None)
        if scene != self._scene:
            self._scene, self._keys = scene, {}
            ctx = cairo.Context(self._surf)
            _rgb(ctx, "bg")
            ctx.paint()
        rail_pk = pk if (pk or "").startswith("rail") else None
        parts = [((0, 0, 72, H), (None if small else self.view, rail_pk), lambda c: self._rail(c, rail_pk))]
        if not small:
            parts += getattr(self, "_" + self.view + "_parts", lambda hud, pk: [])(hud, pk)
        ctx = cairo.Context(self._surf)
        drawn = False
        for box, key, draw in parts:
            if self._keys.get(box) != key:
                self._keys[box], drawn = key, True
                ctx.save()
                ctx.rectangle(*box)
                ctx.clip()
                _rgb(ctx, "bg")
                ctx.paint()
                draw(ctx)
                ctx.restore()
        if self.confirm and not small and (drawn or self._keys.get("ask") != (self.confirm, pk)):
            self._keys["ask"], drawn = (self.confirm, pk), True
            self._ask(ctx, pk)
        if small:
            self._sync()
            f = self._small.read()
            if not drawn and self._out and self._out[0] == f:   # a new object each read: same content, no work
                return self._out[2]
            a = np.frombuffer(surface_to_565(self._surf), "<u2").reshape(H, W).copy()
            a[:, SMALL_X:SMALL_X + 2 * cydhome.W] = np.frombuffer(f, "<u2").reshape(
                cydhome.H, cydhome.W).repeat(2, 0).repeat(2, 1)
            out = a.tobytes()
            self._out = (f, None, out)
            return out
        over = (self.label, self.frame)
        if not drawn and self._out and self._out[1] == over:
            return self._out[2]
        img = bytearray(surface_to_565(self._surf))
        if self.label:
            cydbar.draw_label(img, self.label, W)
        if self.frame is not None:
            cydbar.draw_frame(img, self.frame, 0, W - 1, H - 1, W)
        out = bytes(img)
        self._out = (None, over, out)
        return out

    # ---- parts: [(box, key, draw(ctx))], each draws only inside its box and only from its key ----
    def _home_parts(self, hud, pk):
        now = _clock()
        warn = self.warn or {}
        up = hud.get("uptime_s")
        parts = [(CLOCK, (time.strftime("%H:%M %a %d %b", now), up and up // 60),
                  lambda c: self._clock(c, now, up)),
                 (STATUS, (hud.get("battery"), hud.get("charging"), warn.get("battery"), hud.get("temp_c")),
                  lambda c: self._status(c, hud, warn)),
                 (NET_CARD, (tuple(hud.get(k) for k in ("ssid", "signal_dbm", "tailscale", "ts_addr", "hotspot",
                                                       "clients", "eth")), warn.get("net"), self.events.lines(1),
                             pk == "net"), lambda c: self._connections(c, hud, warn, pk == "net")),
                 (TILE_BOX[0], (hud.get("cpu_pct"), self.hist.get("cpu_pct")),
                  lambda c: self._tile(c, TILE_BOX[0], "CPU", cydhome.stat_text("cpu", hud.get("cpu_pct")),
                                       self.hist.get("cpu_pct"), "accent")),
                 (TILE_BOX[1], (hud.get("mem_mb"), warn.get("mem"), self.hist.get("mem_pct")),
                  lambda c: self._tile(c, TILE_BOX[1], "MEMORY FREE", cydhome.stat_text("mem", hud.get("mem_mb")),
                                       [None if v is None else 100 - v for v in self.hist.get("mem_pct")], "green",
                                       warn.get("mem"))),
                 (TILE_BOX[2], tuple(self._net), self._traffic)]
        for box, k, a in self._slots():
            if k == "back":
                parts.append((box, (k, self.back_app, pk == k), lambda c, box=box: self._big_button(
                    c, box, fit(c, "Back to " + self.back_app, 24, box[2] - 48, True), "Running", pk == "back")))
                continue
            app = next((e for e in self.installed if "app:" + e["id"] == a), None)
            parts.append((box, (a, a in self.busy, cydhome.toggle_on(a, hud), hud.get("hotspot") is None,
                                pk == k, app and (app["name"], app.get("icon"))),
                          lambda c, box=box, k=k, a=a: self._action(c, box, a, hud, pk == k)))
        return parts

    @property
    def quick(self):
        """The four Quick actions: the settings', their "none"s filled with pinned apps in pin order (no repeats)."""
        free = iter(i for i in ("app:" + p for p in self.pins) if i not in self.actions)
        return [next(free, "none") if a == "none" else a for a in self.actions]

    def _slots(self):
        """Home's Quick-action boxes: [(box, key, action)], "Back to <app>" first while an app runs."""
        keys = ([("back", None)] if self.back_app else []) + [("act%d" % i, a) for i, a in enumerate(self.quick)]
        return [(ACT_BOX[i], k, a) for i, (k, a) in enumerate(keys[:4])]

    def _grid_parts(self, hud, pk):
        g = grid_layout(len(self.apps), self.page)
        return [(HEAD, (g["page"], g["pages"]), lambda c: self._head(c, "Apps", "%d / %d" % (g["page"] + 1, g["pages"]))),
                ((84, 56, 708, H - 56), (g["page"], [(a.get("name"), a.get("icon"), a.get("pin"), a.get("cyd"))
                                                     for a in self.apps], pk), lambda c: self._grid(c, g, pk))]

    def _net_parts(self, hud, pk):
        return [(HEAD, (), lambda c: self._head(c, "Network")),
                ((84, 56, 352, H - 56), (sorted(hud.items(), key=str), self.events.lines(4)),
                 lambda c: self._net_status(c, hud)),
                ((440, 56, 352, H - 56), (sorted(self.addrs.items()), sorted(self.rates.items())), self._ifaces)]

    def _tools_parts(self, hud, pk):
        return [(HEAD, (self.sd,), lambda c: self._head(c, "Tools", self.sd))] + [
            (TOOL_BOX[i], pk == k, lambda c, i=i, k=k, t=t, s=s: self._big_button(c, TOOL_BOX[i], t, s, pk == k))
            for i, (k, t, s) in enumerate(TOOLS)]

    def _ble_parts(self, hud, pk):
        r = self.ble
        right = "Scanning…" if r is None else "Failed" if isinstance(r, str) else \
            "%d devices" % len(r) if len(r) <= BLE_ROWS else "%d strongest of %d" % (BLE_ROWS, len(r))
        return [(HEAD, (right,), lambda c: self._head(c, "Bluetooth", right)),
                ((84, 56, 708, H - 56), (r if r is None or isinstance(r, str) else tuple(map(str, r)),),
                 lambda c: self._ble_list(c, r))]

    def _cast_parts(self, hud, pk):
        c = self.cast
        rows = None if c["rows"] is None else tuple(c["rows"][:self._cast_nrows()])
        row_pk = pk if (pk or "").startswith("cast_row") else None
        names = {"cast_scan": ("Scan", None), "cast_wifi": ("Turn Wi-Fi on", None), "cast_add": ("Add", None),
                 "cast_resume": ("Resume", "last source")}
        return [(HEAD, (c["network"],), lambda c_: self._head(c_, "Cast", c["network"])),
                ((84, 56, 708, 312), (rows, row_pk), lambda c_: self._cast_rows(c_, rows, row_pk)),
                (CAST_MSG, (c["msg"],), lambda c_: self._cast_msg(c_, c["msg"]))] + [
            (box, (k, pk == k), lambda c_, k=k, box=box: self._big_button(c_, box, names[k][0], None, pk == k,
                                                                          centre=True))
            for k, box in self._cast_buttons().items()] + ([] if c["accept"] is None else [
                (CAST_ACCEPT["cast_accept"], (c["accept"], c.get("listening"), pk == "cast_accept"), lambda c_: self._switch(
                    c_, CAST_ACCEPT["cast_accept"], "Accept casts from PCs and phones" if not c["accept"] or
                    c.get("listening") else "Accept casts: not listening now", c["accept"], pk == "cast_accept")),
                (CAST_ACCEPT["cast_allowed"], (len(c["allowed"]), pk == "cast_allowed"), lambda c_: self._big_button(
                    c_, CAST_ACCEPT["cast_allowed"], "Allowed devices (%d)  ›" % len(c["allowed"]), None,
                    pk == "cast_allowed", centre=True))])

    def _cast_allowed_parts(self, hud, pk):
        al, msg = tuple(self.cast["allowed"][:ALLOWED_MAX]), self.cast["msg"]
        fpk = pk if (pk or "").startswith("cast_forget") else None
        return [(HEAD, (), lambda c: self._head(c, "Allowed devices", "Accept casts · port 5500")),
                ((84, 56, 708, 352), (al, fpk), lambda c: self._allowed(c, al, fpk)),
                (CAST_MSG, (msg,), lambda c: self._cast_msg(c, msg))] + [
            (box, pk == k, lambda c, k=k, box=box: self._big_button(
                c, box, {"cast_forget_all": "Forget all", "cast_back": "Back  (Esc)"}[k], None, pk == k, centre=True))
            for k, box in ALLOWED_BUTTONS.items() if al or k == "cast_back"]

    def _cast_add_parts(self, hud, pk):
        a, msg = self.cast_add, self.cast["msg"]
        host, dots = a["host"], "•" * a["pass_len"]
        return [(HEAD, (), lambda c: self._head(c, "Add a source", "Type on the Cardputer · Tab: next field")),
                (CAST_ADD["cast_host"], (host, a["focus"]), lambda c: self._field(
                    c, CAST_ADD["cast_host"], "HOST OR ADDRESS[:DISPLAY OR PORT]", host, a["focus"] == "host")),
                (CAST_ADD["cast_pass"], (dots, a["focus"]), lambda c: self._field(
                    c, CAST_ADD["cast_pass"], "PASSWORD (UP TO 8, OPTIONAL)", dots, a["focus"] == "pass")),
                (CAST_ADD["cast_save"], (a["save"], pk == "cast_save"), lambda c: self._check(
                    c, CAST_ADD["cast_save"], "Keep the password on the board", a["save"], pk == "cast_save")),
                (CAST_MSG, (msg,), lambda c: self._cast_msg(c, msg)),
                (CAST_ADD["cast_go"], pk == "cast_go", lambda c: self._big_button(
                    c, CAST_ADD["cast_go"], "Connect  (Enter)", None, pk == "cast_go", centre=True)),
                (CAST_ADD["cast_cancel"], pk == "cast_cancel", lambda c: self._big_button(
                    c, CAST_ADD["cast_cancel"], "Cancel  (Esc)", None, pk == "cast_cancel", centre=True))]

    def _settings_layout(self):
        return custom_layout(self.section, self.advanced, bool(self.sd), bool(self.radios), self.has_gpio)

    def _custom_parts(self, hud, pk):
        lay = self._settings_layout()
        link = hud.get("cyd_link") or self.connection
        section = self.section
        if "tab_" + section not in lay:
            section = "Video" if self.advanced else "Quick"
        meta = "P4   /   800 x 480   /   " + (link or "Display")
        parts = [(HEAD, (meta,), lambda c: self._head(c, "CYD Screen", meta))]
        for k, box in lay.items():
            if k.startswith("dec_"):
                continue
            if k.startswith(("tab_", "ui_")):
                title = k[4:] if k.startswith("tab_") else k[3:].title()
                selected = k == "tab_" + section or k == ("ui_advanced" if self.advanced else "ui_easy")
                parts.append((box, (title, selected, pk == k), lambda c, b=box, t=title, s=selected, down=pk == k:
                              self._option(c, b, t, s, down)))
                continue
            if k in DIALS:
                x,y,_,_ = lay["dec_" + k]
                box = (x,y,348,98)
            if k in CONTROLS:
                label, choices, default = CONTROLS[k]
                raw = self.values.get(k, default)
                value = choices.get(raw, raw)
            elif k in RADIOS:
                label, value = RADIOS[k], "On" if self.radios.get(k) == "on" else "Off"
            elif k == "sd_mode":
                label, value = "microSD card", SD_MODES.get(self.sd_mode, "Board")
            elif k == "order":
                label, value = "App order", "Recent first" if self.order == "recent" else "A to Z"
            elif k == "more":
                label, value = "Keyboard app", "All controls"
            else:
                i = int(k[2:])
                label, value = "Quick action %d" % (i+1), cydhome.action_name(self.actions[i], self.installed)
            down = pk in (k, "dec_" + k)
            parts.append((box, (k, label, value, down), lambda c, b=box, k=k, l=label, v=value, d=down:
                          self._control(c, b, k, l, v, d)))
        if section == "GPIO":
            for i, (contact, pin, level) in enumerate(self.jp1):
                box = (84 + (i % 2)*360, 116 + (i // 2)*65, 348, 58)
                parts.append((box, (contact, pin, level),
                              lambda c, b=box, j=contact, p=pin, v=level: self._input(c, b, j, p, v)))
            note = ("JP1   /   Digital inputs with pull-ups   /   GPIO30 and 31 reserved for UART"
                    if len(self.jp1) == 8 else "JP1   /   10 digital inputs with pull-ups" if self.jp1 else "Waiting for JP1 inputs")
            parts.append(((84, 444, 708, 36), (note,), lambda c: text(c, 90, 467, note, 15, "dim")))
            return parts
        notes = {"Power": "Brightness follows the lower limit while the CP0 is on battery.",
                 "Touch": "Key bar and touch routing apply when mirroring the CP0.",
                 "Device": self.sd or "Use All controls for connections, tools and firmware.",
                 "Home": "Tap a slot to cycle through the available shortcuts."}
        hint = notes.get(section, PROFILE_HINT.get(self.p4_stream, "") + "    /    Full video    /    Restart playback to apply")
        if self.values.get("codec") == "zlib" and section in ("Quick", "Video"):
            hint = "Lossless encoding is selected. Video profiles need Auto or JPEG."
        parts.append(((84, 444, 708, 36), (hint,), lambda c: text(c, 90, 467, fit(c, hint, 15, 692), 15, "dim")))
        return parts

    def _input(self, ctx, box, contact, pin, level):
        x, y, w, h = box
        card(ctx, *box, r=10)
        text(ctx, x+16, y+36, "JP1-%02d" % contact, 16, "dim", True)
        text(ctx, x+108, y+37, "GPIO %d" % pin, 20, "fg", True)
        text(ctx, x+288, y+37, "HIGH" if level else "LOW", 19, "green" if level else "accent", True, "centre")

    def _option(self, ctx, box, title, selected, down):
        x,y,w,h = box
        _fill(ctx, (x+1,y+1,w-2,h-2), "fg" if down else "accent" if selected else "panel", 8)
        text(ctx, x+w/2, y+30, title, 16, "bg" if selected or down else "fg", True, "centre")

    def _control(self, ctx, box, k, label, value, down):
        x,y,w,h = box
        if down:
            _fill(ctx, box, "edge")
        else:
            card(ctx, *box, r=12)
        if k in DIALS:
            for xx, sign in ((x+32,"-"),(x+w-32,"+")):
                _fill(ctx, (xx-22,y+21,44,56), "edge" if not down else "panel", 9)
                text(ctx, xx, y+58, sign, 28, "fg", True, "centre")
            text(ctx, x+w/2, y+25, label, 16, "dim", True, "centre")
            text(ctx, x+w/2, y+64, value, 29, "fg", True, "centre")
            choices = tuple(CONTROLS[k][1].values())
            for i, option in enumerate(choices):
                n = 172/len(choices)
                _fill(ctx, (x+88+i*n,y+78,n-4,5), "accent" if option == value else "edge", 2)
            return
        text(ctx, x+20, y+31, label, 17, "dim", True)
        text(ctx, x+20, y+70, fit(ctx, value, 24, 246, True), 24, "fg", True)
        if value in ("On", "Off"):
            on = value == "On"
            _fill(ctx, (x+w-80,y+34,60,32), "green" if on else "edge", 16)
            _rgb(ctx,"fg")
            ctx.arc(x+w-(36 if on else 64), y+50, 12, 0, 2*math.pi)
            ctx.fill()
        else:
            _rgb(ctx, "accent")
            ctx.set_line_width(3)
            ctx.move_to(x+w-36, y+41)
            ctx.rel_line_to(8,8)
            ctx.rel_line_to(-8,8)
            ctx.stroke()

    # ---- drawing ----
    def _rail(self, ctx, pk):
        _rgb(ctx, "edge")
        ctx.rectangle(71, 0, 1, H)
        ctx.fill()
        for key, view, name in RAIL:
            x, y, w, h = RAIL_BOX[key]
            on, pressed = self.view == view or view == "tools" and self.view in ("ble", "cast", "cast_add", "cast_allowed"), \
                pk == key
            if pressed or on:
                _fill(ctx, (x + 6, y + 2, w - 12, h - 4), "fg" if pressed else "panel")
            if on:
                _fill(ctx, (x, y + 14, 4, h - 28), "accent", 2)
            col = "bg" if pressed else "accent" if on else "dim"
            self._glyph(ctx, view, x + w / 2, y + 30, col)
            text(ctx, x + w / 2, y + 62, name, 11, "bg" if pressed else "fg" if on else "dim", anchor="centre")

    def _glyph(self, ctx, view, cx, cy, colour):
        ctx.save()
        _rgb(ctx, colour)
        ctx.set_line_width(2.5)
        ctx.set_line_cap(cairo.LINE_CAP_ROUND)
        ctx.set_line_join(cairo.LINE_JOIN_ROUND)
        if view == "home":
            ctx.move_to(cx - 13, cy + 1)
            ctx.line_to(cx, cy - 12)
            ctx.line_to(cx + 13, cy + 1)
            ctx.rectangle(cx - 9, cy - 2, 18, 14)
            ctx.stroke()
        elif view == "grid":
            for dx in (-11, 2):
                for dy in (-11, 2):
                    _round_rect(ctx, cx + dx, cy + dy, 9, 9, 2)
            ctx.fill()
        elif view == "net":
            for r in (6, 12, 18):
                ctx.new_sub_path()
                ctx.arc(cx, cy + 10, r, -0.75 * math.pi, -0.25 * math.pi)
            ctx.stroke()
            ctx.arc(cx, cy + 10, 2.5, 0, 2 * math.pi)
            ctx.fill()
        elif view == "tools":
            for i, k in enumerate((-4, 5, -1)):
                ctx.move_to(cx - 12, cy - 8 + 8 * i)
                ctx.line_to(cx + 12, cy - 8 + 8 * i)
            ctx.stroke()
            for i, k in enumerate((-4, 5, -1)):
                ctx.arc(cx + k, cy - 8 + 8 * i, 3.5, 0, 2 * math.pi)
                ctx.fill()
        else:   # Settings: a gear
            for i in range(8):
                a = i * math.pi / 4
                ctx.move_to(cx + 8 * math.cos(a), cy + 8 * math.sin(a))
                ctx.line_to(cx + 13 * math.cos(a), cy + 13 * math.sin(a))
            ctx.set_line_width(4)
            ctx.stroke()
            ctx.set_line_width(2.5)
            ctx.arc(cx, cy, 8, 0, 2 * math.pi)
            ctx.stroke()
        ctx.restore()

    def _clock(self, ctx, now, up):
        x, y = CLOCK[0] + 4, CLOCK[1]
        w = text(ctx, x, y + 50, time.strftime("%H:%M", now), 48, bold=True)
        text(ctx, x + w + 18, y + 28, "%s %d %s" % (time.strftime("%a", now), now.tm_mday, time.strftime("%b", now)),
             18)
        text(ctx, x + w + 18, y + 52, fit(ctx, "%s · up %s" % (self.host, cydhome.stat_text("uptime", up)
                                                                   if up is not None else NA), 14, 400 - w - 22), 14,
             "dim")

    def _status(self, ctx, hud, warn):
        cx, cy, r = TEMP_RING
        t = hud.get("temp_c")
        ring(ctx, cx, cy, r, 0 if t is None else t / 100, temp_colour(t))
        text(ctx, cx, cy + 5, NA if t is None else "%d°" % t, 13, temp_colour(t) if t is not None else "dim",
             True, "centre")
        bat = hud.get("battery")
        lvl = warn.get("battery")
        col = lvl if lvl in ("amber", "red") else "green"
        bx, by = 664, 35
        ctx.save()
        _round_rect(ctx, bx + .5, by + .5, 40, 22, 4)
        _rgb(ctx, "dim")
        ctx.set_line_width(2)
        ctx.stroke()
        ctx.rectangle(bx + 41, by + 7, 3, 9)
        ctx.fill()
        if bat is not None:
            _fill(ctx, (bx + 4, by + 4, max(2, 33 * bat / 100), 15), col, 2)
        ctx.restore()
        text(ctx, bx - 10, by + 18, NA if bat is None else "%s%d%%" % ("⚡" if hud.get("charging") else "", bat), 18,
             col if lvl in ("amber", "red") else "fg", True, "right")

    def _connections(self, ctx, hud, warn, pressed):
        x, y, w, h = NET_CARD
        card(ctx, x, y, w, h, 12)
        if pressed:
            _fill(ctx, (x + 1, y + 1, w - 2, h - 2), "edge", 12)
        text(ctx, x + 16, y + 26, "CONNECTIONS", 12, "dim", True)
        text(ctx, x + w - 16, y + 26, "›", 18, "dim", anchor="right")
        off = "red" if warn.get("net") == "red" else "edge"
        ssid, ts, hs, eth = hud.get("ssid"), hud.get("tailscale"), hud.get("hotspot"), hud.get("eth")
        clients = hud.get("clients")
        rows = (("Wi-Fi", ssid or NA, bool(ssid), None if not ssid else "%s dBm" % hud.get("signal_dbm")
                 if hud.get("signal_dbm") is not None else None),
                ("Tailscale", NA if ts is None else "Connected" if ts == "Running" else ts, ts == "Running",
                 hud.get("ts_addr") if ts == "Running" else None),
                ("Hotspot", NA if hs is None else "On" if hs else "Off", hs is True,
                 None if clients is None or not hs else "%d client%s" % (clients, "" if clients == 1 else "s")),
                ("Ethernet", NA if eth is None else eth or "Down", bool(eth), None))
        for i, (label, value, up, right) in enumerate(rows):
            ry = y + 58 + 32 * i
            ctx.arc(x + 22, ry - 5, 5, 0, 2 * math.pi)
            _rgb(ctx, "green" if up else off)
            ctx.fill()
            text(ctx, x + 36, ry, label, 14, "dim")
            rw = 0
            if label == "Wi-Fi":
                _bars(ctx, x + w - 40, ry, hud.get("signal_dbm"), bool(ssid))
                rw = 30
            if right:
                rw += text(ctx, x + w - 16 - rw, ry, right, 13, "dim", anchor="right") + 8
            text(ctx, x + 130, ry, fit(ctx, value, 15, w - 146 - rw, True), 15, "fg" if up else "dim", True)
        _rgb(ctx, "edge")
        ctx.rectangle(x + 16, y + h - 36, w - 32, 1)
        ctx.fill()
        ev = self.events.lines(1)
        text(ctx, x + 16, y + h - 13, fit(ctx, ev[0] if ev else "No network events yet", 13, w - 32), 13,
             "fg" if ev else "dim")

    def _tile(self, ctx, box, label, value, values, colour, lvl=None):
        x, y, w, h = box
        card(ctx, x, y, w, h, 12)
        text(ctx, x + 14, y + 26, label, 12, "dim", True)
        text(ctx, x + 14, y + 58, fit(ctx, value, 24, w - 24, True), 24, lvl if lvl in ("amber", "red") else "fg",
             True)
        spark(ctx, x + 12, y + 80, w - 24, h - 96, list(values), lvl if lvl in ("amber", "red") else colour, 100)

    def _traffic(self, ctx):
        x, y, w, h = TILE_BOX[2]
        card(ctx, x, y, w, h, 12)
        text(ctx, x + 14, y + 26, "NETWORK", 12, "dim", True)
        last = self._net[-1] if self._net else (None, None)
        text(ctx, x + 14, y + 50, fit(ctx, "↓ " + _rate(last[0]), 15, w - 28, True), 15, "accent", True)
        text(ctx, x + 14, y + 72, fit(ctx, "↑ " + _rate(last[1]), 15, w - 28, True), 15, "green", True)
        n = list(self._net)[-12:]
        bars(ctx, x + 10, y + 84, w - 20, h - 96, [([v[0] for v in n], "accent"), ([v[1] for v in n], "green")])

    def _action(self, ctx, box, a, hud, pressed):
        x, y, w, h = box
        if a == "none":
            return
        jb = hud.get("hotspot") is not None
        lit = a in cydhome.TOGGLES and jb and cydhome.toggle_on(a, hud)
        if pressed or lit:
            _fill(ctx, box, "fg" if pressed else "accent", 12)
        else:
            card(ctx, x, y, w, h, 12)
        col = "bg" if pressed or lit else "fg"
        gx, gy = x + 42, y + h / 2
        if a.startswith("app:"):
            app = next((e for e in self.installed if e["id"] == a[4:]), {"id": a[4:], "name": a[4:], "icon": ""})
            self._icon(ctx, app, gx - 24, gy - 24, 48)
            sub = "Open"
        else:
            on = cydhome.toggle_on(a, hud)
            sub = "Working…" if a in self.busy else "JumpBox isn't running" if not jb else "On" if on else "Off"
            ctx.save()
            _rgb(ctx, col if jb else "dim")
            if a == "hotspot":
                ctx.set_line_width(3)
                ctx.set_line_cap(cairo.LINE_CAP_ROUND)
                for r in (9, 17):
                    for a0 in (-0.3, math.pi - 0.3):
                        ctx.new_sub_path()
                        ctx.arc(gx, gy, r, a0 - 0.5 + 0.3, a0 + 0.5 + 0.3)
                ctx.stroke()
                ctx.arc(gx, gy, 4, 0, 2 * math.pi)
                ctx.fill()
            else:   # Tailscale's mark: 3 x 3 dots
                for j in range(9):
                    ctx.arc(gx + 10 * (j % 3 - 1), gy + 10 * (j // 3 - 1), 3.5, 0, 2 * math.pi)
                    ctx.fill()
            ctx.restore()
        name = cydhome.action_name(a, self.installed)
        text(ctx, x + 84, y + 38, fit(ctx, name, 18, w - 100, True), 18, col if a.startswith("app:") or jb else "dim",
             True)
        text(ctx, x + 84, y + 62, fit(ctx, sub, 13, w - 100), 13, "bg" if pressed or lit else "dim")

    def _icon(self, ctx, app, x, y, size):
        key = (app.get("icon"), app.get("name"), size)
        if key not in self._icons:
            self._icons[key] = _icon_surface(app, size)
        s = self._icons[key]
        if s is None:   # no Pillow: a plain tile with the first letter
            _fill(ctx, (x, y, size, size), "edge", size // 5)
            text(ctx, x + size / 2, y + size * 0.68, (app.get("name") or "?")[:1].upper(), size // 2, bold=True,
                 anchor="centre")
            return
        ctx.set_source_surface(s, x, y)
        ctx.paint()

    def _head(self, ctx, title, right=None):
        x, y, w, h = HEAD
        text(ctx, x + 4, y + 38, title, 24, bold=True)
        if right:
            text(ctx, x + w - 4, y + 38, right, 16, "dim", anchor="right")

    def _grid(self, ctx, g, pk):
        for k, v in g.items():
            if not k.startswith("cell"):
                continue
            (x, y, w, h), i = v
            app = self.apps[i]
            if pk == k:
                _fill(ctx, (x + 4, y + 2, w - 8, h - 4), "edge", 12)
            self._icon(ctx, app, x + (w - 64) / 2, y + 8, 64)
            if app.get("pin"):
                _fill(ctx, (x + 28, y + 4, 20, 18), "amber", 5)
                text(ctx, x + 38, y + 18, "★", 12, "bg", True, "centre")
            if app.get("cyd"):
                _fill(ctx, (x + 84, y + 4, 34, 18), "accent", 5)
                text(ctx, x + 101, y + 17, "CYD", 10, "bg", True, "centre")
            text(ctx, x + w / 2, y + 96, fit(ctx, app.get("name", "?"), 14, w - 12), 14, anchor="centre")
        if not self.apps:
            text(ctx, 438, 230, "No apps", 20, "dim", anchor="centre")
        for k, label in (("prev", "◀  Previous"), ("next", "Next  ▶")):
            if k in g:
                self._big_button(ctx, g[k], label, None, pk == k, centre=True)

    def _big_button(self, ctx, box, title, sub, pressed, sub_above=False, centre=False):
        x, y, w, h = box
        if pressed:
            _fill(ctx, box, "fg", 12)
        else:
            card(ctx, x, y, w, h, 12)
            _fill(ctx, (x + 16, y + h - 4, w - 32, 2), "accent", 1)
        col, dim = ("bg", "bg") if pressed else ("fg", "dim")
        if centre:
            text(ctx, x + w / 2, y + h / 2 + 6, title, 16, col, True, "centre")
        elif sub_above:
            text(ctx, x + 18, y + h/2 - 14, sub, 13, dim)
            text(ctx, x + 18, y + h/2 + 18, fit(ctx, title, 20, w - 36, True), 20, col, True)
        else:
            text(ctx, x + 24, y + h / 2 - 4, title, 24, col, True)
            if sub:
                text(ctx, x + 24, y + h / 2 + 24, sub, 15, dim)

    def _ble_list(self, ctx, r):
        if r is None or isinstance(r, str) or not r:
            text(ctx, 438, 240, "Scanning for 10 s…" if r is None else r or "No devices found", 20, "dim",
                 anchor="centre")
            return
        # shortcut: no scrolling, only the BLE_ROWS strongest; a list widget if the rest is wanted here (jbweb has all)
        for i, d in enumerate(r[:BLE_ROWS]):
            y = 64 + BLE_ROW_H * i
            card(ctx, 84, y, 708, BLE_ROW_H - 4, 8)
            _bars(ctx, 98, y + 28, d["rssi"])
            text(ctx, 130, y + 25, fit(ctx, d["name"] or "(no name)", 16, 300, True), 16, "fg" if d["name"] else "dim",
                 bold=True)
            text(ctx, 440, y + 25, d["mac"], 14, "dim")
            text(ctx, 640, y + 25, "%d dBm" % d["rssi"], 14, "dim")
            text(ctx, 782, y + 25, "-" if d["company"] is None else "%04x" % d["company"], 14, "dim", anchor="right")

    def _cast_rows(self, ctx, rows, pk):
        if not rows:   # names are remote text (mDNS): drawn as plain text, as the board cleaned them
            text(ctx, 438, 220, "Scanning…" if rows is None else "No sources found: Add one", 20, "dim",
                 anchor="centre")
            return
        for i, (_, title, sub) in enumerate(rows):
            x, y, w, h = 84, 60 + 52 * i, 708, 46
            if pk == "cast_row%d" % i:
                _fill(ctx, (x, y, w, h), "fg", 8)
            else:
                card(ctx, x, y, w, h, 8)
            text(ctx, x + 18, y + 30, fit(ctx, title, 18, 300, True), 18, "bg" if pk == "cast_row%d" % i else "fg",
                 True)
            text(ctx, x + w - 18, y + 29, fit(ctx, sub, 14, 360), 14, "bg" if pk == "cast_row%d" % i else "dim",
                 anchor="right")

    def _switch(self, ctx, box, label, on, pressed):   # a card with an On/Off pill at its right
        x, y, w, h = box
        if pressed:
            _fill(ctx, box, "fg", 8)
        else:
            card(ctx, x, y, w, h, 8)
        text(ctx, x + 18, y + 29, fit(ctx, label, 17, w - 130, True), 17, "bg" if pressed else "fg", True)
        _fill(ctx, (x + w - 92, y + 9, 76, h - 18), "accent" if on else "edge", (h - 18) // 2)
        text(ctx, x + w - 54, y + 29, "On" if on else "Off", 15, "bg" if on else "dim", True, "centre")

    def _allowed(self, ctx, al, pk):   # names are remote text (desktop names): plain text, as cleaned
        text(ctx, 88, 70, "These start a cast at once, without asking. A device is known by its address and", 14, "dim")
        text(ctx, 88, 88, "desktop name: a convenience, not a check of who it is.", 14, "dim")
        if not al:
            text(ctx, 438, 240, "No devices allowed always", 20, "dim", anchor="centre")
            return
        for i, (addr, name) in enumerate(al):
            y = ALLOWED_Y + ALLOWED_H * i
            card(ctx, 84, y, 600, ALLOWED_H - 4, 8)
            text(ctx, 102, y + 21, fit(ctx, name or "(no desktop name)", 16, 380, True), 16, "fg" if name else "dim", True)
            text(ctx, 670, y + 21, addr, 14, "dim", anchor="right")
            k = "cast_forget%d" % i
            _fill(ctx, (692, y, 100, ALLOWED_H - 4), "fg" if pk == k else "edge", 8)
            text(ctx, 742, y + 21, "Forget", 14, "bg" if pk == k else "amber", True, "centre")

    def _cast_msg(self, ctx, msg):
        if msg:
            text(ctx, CAST_MSG[0] + 4, CAST_MSG[1] + 22, fit(ctx, msg, 16, CAST_MSG[2] - 8), 16, "amber")

    def _field(self, ctx, box, label, value, focus):
        x, y, w, h = box
        card(ctx, x, y, w, h, 10)
        if focus:
            _round_rect(ctx, x + 1, y + 1, w - 2, h - 2, 10)
            _rgb(ctx, "accent")
            ctx.set_line_width(2)
            ctx.stroke()
        text(ctx, x + 16, y + 22, label, 12, "accent" if focus else "dim", True)
        vw = text(ctx, x + 16, y + 50, fit(ctx, value, 20, w - 48, True), 20, bold=True) if value else 0
        if focus:
            _fill(ctx, (x + 18 + vw, y + 32, 2, 22), "accent", 1)   # the caret

    def _check(self, ctx, box, label, on, pressed):
        x, y, w, h = box
        if pressed:
            _fill(ctx, box, "edge", 10)
        _round_rect(ctx, x + 16.5, y + h / 2 - 11.5, 23, 23, 4)
        _rgb(ctx, "accent" if on else "dim")
        ctx.set_line_width(2)
        ctx.stroke()
        if on:
            _fill(ctx, (x + 21, y + h / 2 - 7, 14, 14), "accent", 2)
        text(ctx, x + 54, y + h / 2 + 6, label, 17)

    def _net_status(self, ctx, hud):
        x, y, w, h = 84, 60, 344, 408
        card(ctx, x, y, w, h, 12)
        ts, hs, eth, dbm = hud.get("tailscale"), hud.get("hotspot"), hud.get("eth"), hud.get("signal_dbm")

        def v(k):
            return NA if hud.get(k) is None else str(hud[k])
        rows = (("Wi-Fi", hud.get("ssid") or NA), ("Signal", NA if dbm is None else "%d dBm" % dbm),
                ("Uplink", v("uplink")), ("Tailscale", NA if ts is None else "Connected" if ts == "Running" else ts),
                ("Tailscale IP", v("ts_addr")), ("Hotspot", NA if hs is None else "On" if hs else "Off"),
                ("Clients", v("clients")), ("VLANs", v("profiles")),
                ("Ethernet", NA if eth is None else eth or "Down"))
        for i, (label, value) in enumerate(rows):
            ry = y + 30 + 28 * i
            text(ctx, x + 16, ry, label, 14, "dim")
            text(ctx, x + 130, ry, fit(ctx, value, 15, w - 146, True), 15, "fg" if value != NA else "dim", True)
            if label == "Signal":
                _bars(ctx, x + w - 40, ry, dbm, bool(hud.get("ssid")))
        _rgb(ctx, "edge")
        ctx.rectangle(x + 16, y + 270, w - 32, 1)
        ctx.fill()
        text(ctx, x + 16, y + 294, "EVENTS", 12, "dim", True)
        ev = self.events.lines(4) or ["No network events yet"]
        for i, line in enumerate(ev):
            text(ctx, x + 16, y + 320 + 24 * i, fit(ctx, line, 14, w - 32), 14, "fg" if self.events.events else "dim")

    def _ifaces(self, ctx):
        x, y, w, h = 440, 60, 352, 408
        card(ctx, x, y, w, h, 12)
        text(ctx, x + 16, y + 30, "INTERFACES", 12, "dim", True)
        names = sorted(set(self.addrs) | set(self.rates))
        if not names:
            text(ctx, x + 16, y + 60, NA, 15, "dim")
        ry = y + 60
        for n in names:
            if ry > y + h - 20:
                break
            text(ctx, x + 16, ry, n, 16, bold=True)
            rx, tx = self.rates.get(n, (None, None))
            text(ctx, x + w - 16, ry, "↓ %s  ↑ %s" % (_rate(rx), _rate(tx)), 13, "dim", anchor="right")
            for a in self.addrs.get(n) or [NA]:
                ry += 22
                text(ctx, x + 28, ry, fit(ctx, a, 14, w - 44), 14, "fg" if a != NA else "dim")
            ry += 34

    def _ask(self, ctx, pk):
        """The question before an off, a card over the page: Cancel and Turn off."""
        card(ctx, 180, 130, 440, 220, 14)
        q, _, why = self.confirm.partition("? ")
        text(ctx, W / 2, 182, fit(ctx, q + "?", 20, 400, True), 20, bold=True, anchor="centre")
        text(ctx, W / 2, 216, fit(ctx, why, 15, 400), 15, "dim", anchor="centre")
        for k, label, col in (("no", "Cancel", "fg"), ("yes", "Turn off", "amber")):
            box = {"no": (200, 270, 190, 60), "yes": (410, 270, 190, 60)}[k]
            _fill(ctx, box, "fg" if pk == k else "edge", 10)
            text(ctx, box[0] + box[2] / 2, box[1] + 37, label, 17, "bg" if pk == k else col, True, "centre")
