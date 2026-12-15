"""Apps-mode home screen: layout, hit-testing, HUD data and warnings, and HomeSource, which draws Home, the Apps
grid, the detail pages and an open app's frame (Pillow; without it the pictures are black)."""
import collections
import functools
import glob
import ipaddress
import json
import os
import socket
import subprocess
import time
import zlib

import cydbar

try:
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont, ImageOps
except ImportError:
    Image = None
try:   # on its own: without it only the maze is black
    import cydmaze
except ImportError:
    cydmaze = None

W, H = 320, 240
STATUS_H, APP_Y, APP_H, BAR_Y, BAR_H = 20, 20, 170, 190, 50
CTL_SOCK = "/run/jumpbox/ctl"
STRIP_KEYS = {"left": 105, "up": 103, "down": 108, "right": 106, "ok": 28, "esc": 1}   # Linux key codes


# rev 3: 3 stat slots (flat), one network line (flat), 4 quick-action slots (raised buttons), then Apps / Menu
STAT_Y, STAT_H, NET_Y, NET_H, ACT_Y, ACT_H = 45, 52, 97, 28, 125, 65
STATS = ("cpu", "temp", "mem", "load", "uptime", "cyd_link", "cyd_fps", "cyd_up", "none")
TOGGLES = ("hotspot", "tailscale")   # jumpboxd's: (on, off) commands, the question before off
CMDS = {"hotspot": ("ap on", "ap off"), "tailscale": ("ts up", "ts down")}
ASK = {"hotspot": "Turn the hotspot off? Devices on it lose their link.",
       "tailscale": "Turn Tailscale off? Remote access stops."}
HOME_DEFAULTS = {"home_stats": "cpu,temp,mem", "home_actions": "hotspot,tailscale,app:jumpbox,app:linkprobe",
                 "app_order": "az", "app_pins": "", "app_recent": ""}   # settings.conf's (cydscreen.DEFAULTS)
RECENT_N = 8


def parse_list(text, allowed, n=None):
    """A comma list setting: unknown entries and repeats dropped ("none" may repeat); n: exactly n slots."""
    out = []
    for x in (text or "").split(","):
        x = x.strip()
        if x in allowed and (x == "none" or x not in out):
            out.append(x)
    return out if n is None else (out + ["none"] * n)[:n]


def action_choices(apps):
    """What an action slot can be: the toggles, the installed apps A-Z, none."""
    return list(TOGGLES) + ["app:" + a["id"] for a in sorted(apps, key=lambda a: a["name"].casefold())] + ["none"]


def home_prefs(get, apps):
    """Home's settings (get: Settings.get) read against the installed apps (desktop_apps' dicts)."""
    ids = [a["id"] for a in apps]
    return {"stats": parse_list(get("home_stats"), STATS, 3),
            "actions": parse_list(get("home_actions"), action_choices(apps), 4),
            "order": "recent" if get("app_order") == "recent" else "az",
            "pins": parse_list(get("app_pins"), ids), "recent": parse_list(get("app_recent"), ids)[:RECENT_N]}


def order_apps(apps, prefs):
    """The grid's order: pinned first (as pinned, marked "pin"), then last opened (app_order recent), then A-Z."""
    by_id = {a["id"]: a for a in apps}
    first = [dict(by_id[i], pin=True) for i in prefs["pins"]]
    if prefs["order"] == "recent":
        first += [by_id[i] for i in prefs["recent"] if i not in prefs["pins"]]
    seen = {a["id"] for a in first}
    return first + [a for a in sorted(apps, key=lambda a: a["name"].casefold()) if a["id"] not in seen]


def ctl(line, path=None, timeout=2.0):
    """One jumpboxd ctl request: (True, the rest of "OK ...") or (False, why: its ERR text, or it isn't there)."""
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(timeout)
            s.connect(path or CTL_SOCK)
            s.sendall(line.encode() + b"\n")
            reply = s.makefile(errors="replace").readline().strip()
    except (FileNotFoundError, ConnectionRefusedError):
        return False, "JumpBox isn't running"
    except OSError:   # a timeout too
        return False, "JumpBox didn't answer"
    if reply == "OK" or reply.startswith("OK "):
        return True, reply[3:]
    return False, reply[4:] if reply.startswith("ERR ") else "JumpBox didn't answer"


def home_layout(back_app, actions=()):
    lay = {"clock": (0, 0, 160, 44)}   # the clock: the maze's hidden taps
    lay.update(("act%d" % i, (80 * i, ACT_Y, 80, ACT_H)) for i, a in enumerate(actions[:4]) if a != "none")
    lay.update({("back" if back_app else "apps"): (0, 190, 160, 50), "menu": (160, 190, 160, 50)})
    return lay


def custom_layout():
    """Customise Home: the stats and App order on the left, the actions on the right, Back below."""
    rows = (0, 47, 95, 142, 190)
    lay = {k: (x, rows[i], 160, rows[i + 1] - rows[i]) for x, keys in ((0, ("cs0", "cs1", "cs2", "order")),
                                                                    (160, ("ca0", "ca1", "ca2", "ca3")))
           for i, k in enumerate(keys)}
    lay["back"] = (0, 190, 320, 50)
    return lay


def confirm_layout():
    return {"no": (0, 190, 160, 50), "yes": (160, 190, 160, 50)}


def grid_layout(n_apps, page):
    pages = max(1, -(-n_apps // 8))
    page = max(0, min(page, pages - 1))
    g = {"pages": pages, "page": page}
    for i in range(min(8, n_apps - page * 8)):
        g["cell%d" % i] = ((i % 4 * 80, i // 4 * 95, 80, 95), page * 8 + i)
    g.update(prev=(0, 190, 80, 50), count=(80, 190, 80, 50), home=(160, 190, 80, 50), next=(240, 190, 80, 50))
    return g


def frame_layout():
    return {k: (x, 190, w, 50) for k, x, w in (("exit", 0, 107), ("keys", 107, 106), ("menu", 213, 107))}


MENU_Y = 90   # the menu panel covers y 90-240; a tap above it is outside
FITS = (("fit_off", "off", "1:1"), ("fit_on", "on", "Fill screen"), ("fit_zoom", "zoom", "Zoom"),
        ("fit_full", "full", "Full screen"))   # the Picture setting; Full screen only for an AnySize app


def menu_layout(in_app, app_open=None, any_size=False, full=False):
    """in_app: the app view (Home button); app_open (default in_app): an app is open on the CYD, so no CYD settings;
    any_size: that app fits any screen (Full screen listed); full: it is shown Full screen (Exit beside Home)."""
    xw = [(80 * i, 80) for i in range(4)] if any_size else ((0, 107), (107, 106), (213, 107))
    lay = {k: (x, MENU_Y, w, 50) for (k, _, _), (x, w) in zip(FITS, xw)}
    if app_open is None:
        app_open = in_app
    if full:   # the frame's Exit, hidden in Full screen
        lay["home"], lay["exit"] = (0, 140, 160, 50), (160, 140, 160, 50)
    elif in_app:
        lay["home"] = (0, 140, 320, 50)
    else:   # Home: Customise Home, CYD settings beside it when no app is open on the CYD
        lay["custom"] = (0, 140, 320, 50) if app_open else (160, 140, 160, 50)
        if not app_open:
            lay["cyd"] = (0, 140, 160, 50)
    lay["close"] = (0, 190, 320, 50)
    return lay


def strip_layout():
    names = ("left", "up", "down", "right", "ok", "esc", "back")
    return {k: (i * 320 // 7, 190, (i + 1) * 320 // 7 - i * 320 // 7, 50) for i, k in enumerate(names)}


def maze_layout():
    return {"fps": (250, 0, 70, 44)}   # the counter: a tap cycles the cap


def hit(layout, x, y):
    for k, v in layout.items():
        if not isinstance(v, tuple):
            continue   # pages / page
        r = v[0] if k.startswith("cell") else v
        if r[0] <= x < r[0] + r[2] and r[1] <= y < r[1] + r[3]:
            return k
    return None


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except (OSError, ValueError):   # ValueError: UnicodeDecodeError
        return None


def _int(s):
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


def default_run(what):
    """Output of one outside source ("iwgetid", "tailscale", "jumpbox"), or None when unavailable."""
    try:
        if what == "jumpbox":
            ok, rest = ctl("status")
            return "OK " + rest if ok else None
        argv = {"iwgetid": ["iwgetid", "-r"], "tailscale": ["tailscale", "status", "--json"],
                "ipaddr": ["ip", "-j", "addr"]}[what]
        return subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=2).stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


MAZE_CAPS = (5, 10, 0)   # the maze's frame caps a tap on its counter cycles through; 0 = unlocked
SLOW_TTL = 10   # seconds a slow source's answer (or failure) is reused
_now = time.monotonic   # tests replace it
_slow = {}   # (run, what) -> (time, answer)


def forget_slow():
    """The next HUD read asks the slow sources again (a quick action changed what they say)."""
    _slow.clear()


def _cached(run, what):
    t = _now()
    hit_ = _slow.get((run, what))
    if hit_ and t - hit_[0] < SLOW_TTL:
        return hit_[1]
    try:
        out = run(what)
    except Exception:   # hud_read never raises
        out = None
    _slow[(run, what)] = (t, out)
    return out


_cpu = {}   # root -> (total, idle) of the previous call


def _cpu_pct(root):
    line = (_read(root + "/proc/stat") or "").split("\n")[0].split()
    if len(line) < 5 or line[0] != "cpu":
        return None
    v = [_int(x) or 0 for x in line[1:]]
    total, idle = sum(v[:8]), v[3] + (v[4] if len(v) > 4 else 0)
    prev = _cpu.get(root)
    _cpu[root] = (total, idle)
    if not prev or total <= prev[0]:
        return None
    return max(0, min(100, round(100 * (1 - (idle - prev[1]) / (total - prev[0])))))


def hud_read(root="/", run=default_run):
    """Everything the Home screen shows; a field is None when it can't be read."""
    root = root.rstrip("/")
    d = dict.fromkeys(("battery", "charging", "mem_mb", "mem_pct", "cpu_pct", "temp_c", "load", "uptime_s", "ssid",
                       "signal_dbm", "tailscale", "ts_addr", "hotspot", "eth", "clients", "profiles", "uplink"))
    for p in sorted(glob.glob(root + "/sys/class/power_supply/*/capacity")):
        c = _int(_read(p))
        if c is not None:
            d["battery"] = max(0, min(100, c))
            st = _read(os.path.dirname(p) + "/status")
            d["charging"] = None if st is None else st in ("Charging", "Full")
            d["discharging"] = st == "Discharging"
            break
    mem = {}
    for line in (_read(root + "/proc/meminfo") or "").split("\n"):
        k, _, v = line.partition(":")
        mem[k] = _int(v.split()[0]) if v.split() else None
    if mem.get("MemAvailable") is not None:
        d["mem_mb"] = mem["MemAvailable"] // 1024
        if mem.get("MemTotal"):
            d["mem_pct"] = round(100 * (1 - mem["MemAvailable"] / mem["MemTotal"]))
    d["cpu_pct"] = _cpu_pct(root)
    for k, f, p in (("load", float, "/proc/loadavg"), ("uptime_s", lambda v: int(float(v)), "/proc/uptime")):
        try:
            d[k] = f((_read(root + p) or "").split()[0])
        except (IndexError, ValueError):
            pass
    t = _int(_read(root + "/sys/class/thermal/thermal_zone0/temp"))
    d["temp_c"] = None if t is None else round(t / 1000)
    ssid = _cached(run, "iwgetid")
    d["ssid"] = None if ssid is None else ssid.strip()
    for line in (_read(root + "/proc/net/wireless") or "").split("\n")[2:]:
        f = line.split()
        if len(f) > 3:
            try:
                d["signal_dbm"] = int(float(f[3]))
            except ValueError:
                pass
            break
    try:
        ts = json.loads(_cached(run, "tailscale") or "")
        d["tailscale"] = ts.get("BackendState")
        d["ts_addr"] = (ts.get("Self") or {}).get("TailscaleIPs", [None])[0]
    except (ValueError, AttributeError, IndexError, TypeError):
        pass
    st = (_cached(run, "jumpbox") or "").split()
    if st[:1] == ["OK"] and ("ap=1" in st or "ap=0" in st):
        d["hotspot"] = "ap=1" in st
        kv = dict(x.split("=", 1) for x in st if "=" in x)
        d["clients"] = _int(kv.get("clients"))
        d["profiles"] = None if kv.get("profiles") in (None, "-", "") else kv["profiles"]
        d["uplink"] = kv.get("uplink") or None
    if os.path.isdir(root + "/sys/class/net/eth0"):
        sp, du = (_read(root + "/sys/class/net/eth0/" + n) for n in ("speed", "duplex"))
        d["eth"] = "" if _read(root + "/sys/class/net/eth0/carrier") != "1" else "%s/%s" % (sp, du) if sp and du else "up"
    return d


_net = {}   # root -> (time, {iface: (rx, tx)}) of the previous call


def net_rates(root="/"):
    """{interface: (rx, tx) bytes/s} since the previous call with this root (not lo); {} the first time."""
    root = root.rstrip("/")
    cur = {}
    for line in (_read(root + "/proc/net/dev") or "").split("\n"):
        name, _, v = line.partition(":")
        v = v.split()
        if len(v) > 8 and _int(v[0]) is not None and _int(v[8]) is not None and name.strip() != "lo":
            cur[name.strip()] = (int(v[0]), int(v[8]))
    t = _now()
    prev = _net.get(root)
    _net[root] = (t, cur)
    if not prev or t <= prev[0]:
        return {}
    dt = t - prev[0]
    return {k: (max(0, rx - prev[1][k][0]) / dt, max(0, tx - prev[1][k][1]) / dt) for k, (rx, tx) in cur.items() if k in prev[1]}


def ip_addrs(run=default_run):
    """{interface: ["192.0.2.20 255.255.255.0", ...]} from `ip -j addr`; {} when unavailable."""
    out = {}
    try:
        items = json.loads(_cached(run, "ipaddr") or "")
    except ValueError:
        return {}
    for i in items if isinstance(items, list) else []:
        try:
            for a in i.get("addr_info", []):
                if a.get("family") == "inet":
                    mask = ipaddress.IPv4Network("0.0.0.0/%d" % a["prefixlen"]).netmask
                    out.setdefault(i["ifname"], []).append("%s %s" % (a["local"], mask))
        except (ValueError, TypeError, KeyError, AttributeError):
            continue   # a malformed entry
    return out


class EventLog:
    """The last 20 network events (Wi-Fi, Tailscale, hotspot, Ethernet) found by comparing successive HUD reads."""
    def __init__(self):
        self.events = collections.deque(maxlen=20)
        self.prev = None

    def feed(self, hud, wall):
        """A field that reads None (a failed read) keeps its previous value and logs nothing; ssid "" is a real loss."""
        old = self.prev
        cur = [hud.get("ssid"), None if hud.get("tailscale") is None else hud["tailscale"] == "Running",
               hud.get("hotspot"), None if hud.get("eth") is None else bool(hud["eth"])]
        if old is not None:
            cur = [o if c is None else c for c, o in zip(cur, old)]
            hm = time.strftime("%H:%M", time.localtime(wall))
            if cur[0] != old[0]:
                self.events.append("%s Wi-Fi joined %s" % (hm, cur[0]) if cur[0] else "%s Wi-Fi lost" % hm)
            for i, (on, off) in ((1, ("Tailscale connected", "Tailscale off")), (2, ("Hotspot on", "Hotspot off")),
                                 (3, ("Ethernet up", "Ethernet down"))):
                if cur[i] != old[i] and (old[i] is not None or cur[i]):   # the first real read only logs an "on"
                    self.events.append("%s %s" % (hm, on if cur[i] else off))
        self.prev = cur

    def lines(self, n=2):
        return list(self.events)[::-1][:n]


def warn_level(hud):
    def lvl(v, amber, red, low):
        if v is None:
            return "ok"
        if low:
            return "red" if v < red else "amber" if v < amber else "ok"
        return "red" if v >= red else "amber" if v >= amber else "ok"

    net = "ok"
    if hud.get("hotspot") is not True and (hud.get("ssid"), hud.get("eth"), hud.get("tailscale")) != (None, None, None) and not (
            hud.get("ssid") or hud.get("eth") or hud.get("tailscale") == "Running"):
        net = "red"
    # mem: red at cydtop.MEM_FLOOR_KB (80 MB), the floor the launcher uses
    return {"battery": lvl(hud.get("battery"), 20, 10, True), "mem": lvl(hud.get("mem_mb"), 150, 80, True),
            "temp": lvl(hud.get("temp_c"), 70, 80, False), "net": net}


# ---- drawing ----
FONTS = ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",   # also cydscreen.Dashboard's
         "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
BG, PANEL, EDGE = (10, 12, 16), (22, 26, 34), (48, 54, 66)
FG, DIM, ACCENT = (232, 234, 238), (138, 146, 158), (0, 174, 239)
PIN = (240, 184, 40)   # the grid's pinned-app badge
LEVEL = {"ok": (46, 204, 113), "amber": (243, 166, 40), "red": (231, 76, 60)}
TILES = ((0, 120, 170), (120, 70, 160), (30, 140, 90), (190, 110, 20), (170, 50, 60), (20, 130, 130))
NA = "–"   # missing data
_fonts, _icons = {}, {}


def _font(size, bold=False):
    if (size, bold) not in _fonts:
        _fonts[size, bold] = ImageFont.truetype(FONTS[bold], size)
    return _fonts[size, bold]


_glyphs = {}   # (text, font, anchor) -> (mask, dx, dy): Home redraws each second, and rendering text was most of it


def _text(img, d, xy, text, fill=None, font=None, anchor=None):
    """d.text, each text rendered once and then pasted where Pillow would have drawn it."""
    fx, fy = xy[0] % 1, xy[1] % 1   # Pillow places text to a fraction of a pixel: part of the key
    k = (text, font, anchor, fx, fy)
    g = _glyphs.get(k)
    if g is None:
        if len(_glyphs) > 512:   # values come and go (CPU %, MB): a bound, not an LRU
            _glyphs.clear()
        l, t, r, b = d.textbbox((0, 0), text, font=font, anchor=anchor)
        m = Image.new("L", (r - l + 1, b - t + 1))   # + 1: room for the fraction
        ImageDraw.Draw(m).text((fx - l, fy - t), text, font=font, fill=255, anchor=anchor)
        g = _glyphs[k] = (m, l, t)
    m, l, t = g
    x, y = int(xy[0] - fx) + l, int(xy[1] - fy) + t
    img.paste(fill, (x, y, x + m.width, y + m.height), m)


def _565(img):
    a = np.asarray(img.convert("RGB"), dtype=np.uint16)
    return ((a[..., 0] >> 3) << 11) | ((a[..., 1] >> 2) << 5) | (a[..., 2] >> 3)


def rgb565(img):
    """A Pillow image as RGB565 LE bytes (also Dashboard's)."""
    return _565(img).astype("<u2").tobytes()


def _fit(d, text, font, w):
    if d.textlength(text, font=font) <= w:
        return text
    while text and d.textlength(text + "…", font=font) > w:
        text = text[:-1]
    return text + "…"


def icon_tile(path, name, size=64):
    """An app's icon, size x size RGBA, loaded once; a plain tile with the first letter when the PNG is missing or
    bad."""
    key = (path or "\0" + name, size)
    if key not in _icons:
        try:
            with Image.open(path) as f:
                im = f.convert("RGBA").resize((size, size), Image.LANCZOS)
        except Exception:   # any unreadable file (Pillow raises OSError, SyntaxError, ValueError ...)
            im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            d = ImageDraw.Draw(im)
            tile = TILES[zlib.crc32(name.encode()) % len(TILES)]
            d.rounded_rectangle((0, 0, size - 1, size - 1), size // 5, fill=tile)
            d.text((size / 2, size / 2), (name[:1] or "?").upper(), font=_font(size // 2, True), fill=FG, anchor="mm")
        _icons[key] = im
    return _icons[key]


HIST_N, HIST_S = 24, 5.0   # the stats' graphs: the last 2 minutes, a sample every 5 s
STAT_X = (0, 107, 213, 320)
# a stat: label, HUD key, warn key, history key, graph range, graph upside down (free memory: from mem_pct)
STAT_INFO = {"cpu": ("CPU", "cpu_pct", None, "cpu_pct", 0, 100, False),
             "temp": ("TEMP", "temp_c", "temp", "temp_c", 20, 90, False),
             "mem": ("FREE", "mem_mb", "mem", "mem_pct", 0, 100, True),
             "load": ("LOAD", "load", None, None, 0, 1, False), "uptime": ("UP", "uptime_s", None, None, 0, 1, False),
             # the CYD's own (the service fills them into the HUD): link text, frames/s, uptime from DIAG
             "cyd_link": ("LINK", "cyd_link", None, None, 0, 1, False),
             "cyd_fps": ("FPS", "cyd_fps", None, "cyd_fps", 0, 30, False),
             "cyd_up": ("CYD UP", "cyd_up", None, None, 0, 1, False)}
STAT_NAMES = {"cpu": "CPU", "temp": "Temperature", "mem": "Free memory", "load": "Load", "uptime": "Uptime",
              "cyd_link": "CYD link", "cyd_fps": "CYD frame rate", "cyd_up": "CYD uptime", "none": "None"}


def stat_text(k, v):
    if v is None:
        return NA
    if k == "cyd_link":
        return v
    if k in ("uptime", "cyd_up"):
        m = v // 60
        return "%dd %dh" % (m // 1440, m // 60 % 24) if m >= 1440 else "%dh %dm" % (m // 60, m % 60) if m >= 60 else \
            "%dm" % m
    return {"cpu": "%d%%", "temp": "%d°C", "mem": "%d MB", "load": "%.2f", "cyd_fps": "%.0f"}[k] % v


def toggle_on(a, hud):
    """A quick-action toggle is on (the HUD's view of it)."""
    return a == "hotspot" and hud.get("hotspot") is True or a == "tailscale" and hud.get("tailscale") == "Running"


def action_name(a, apps):
    if a.startswith("app:"):
        return next((e["name"] for e in apps if e["id"] == a[4:]), a[4:])
    return {"hotspot": "Hotspot", "tailscale": "Tailscale"}.get(a, "None")


class History:
    """The stats' samples: mem_pct, cpu_pct, temp_c at most every HIST_S, HIST_N each, None a gap."""
    KEYS = ("mem_pct", "cpu_pct", "temp_c", "cyd_fps")

    def __init__(self):
        self.d, self.last, self.n = {k: [] for k in self.KEYS}, None, 0   # n: counts samples (the redraw key)

    def add(self, hud, now):
        if self.last is not None and now - self.last < HIST_S:
            return
        gaps = 0 if self.last is None else min(HIST_N, int((now - self.last) / HIST_S) - 1)   # the HUD isn't read off Home
        self.last = now
        for k, v in self.d.items():
            v.extend([None] * gaps + [hud.get(k)])
            del v[:-HIST_N]
        self.n += 1   # last: the draw thread keys its cache on n

    def get(self, key):
        return list(self.d[key])


class HomeSource:
    """Mode Apps' own screens as a picture source (Mirror), like cydtop.TopSource: read() gives 320x240 RGB565 LE. Top
    sets the state; dash is cydscreen's Dashboard (w=320, h=190) for the detail pages."""
    w, h = W, H

    def __init__(self, dash=None):
        self.dash = dash
        self.view, self.page, self.apps = "home", 0, []
        self.menu, self.fill = False, None   # the ☰ menu is open; the Picture setting (its mark)
        self.any_size = self.full = False   # the app open fits any screen; it has the whole CYD (Top sets both)
        self.hist = History()
        self.hud, self.warn, self.back_app, self.running = {}, {}, None, None   # running: cp0's app's name
        self.app_fb, self.strip, self.pressed, self.frame, self.label, self.kb = None, False, None, None, None, "cp0"
        self._key = self._chrome = self._pr = None
        self._parts = None   # Home drawn in parts: [image, {box: key}, the menu's key, RGB565 array]
        self._maze = self._maze_t = self._maze_img = self._fps_img = self._out = None
        self.maze_cap, self.maze_fps, self._maze_next, self._maze_times = 0, 0.0, 0.0, []
        self.app_changed_at, self._app_prev = 0.0, None   # when the app's own bytes last changed (the sleep rule)
        # Home's slots (Top sets them from the settings); installed: desktop_apps' list (the app actions' names and
        # icons); busy: actions whose ctl command runs; confirm: the question asked before an off, or None
        self.installed, self.busy, self.confirm, self.order = [], (), None, "az"
        p = home_prefs(HOME_DEFAULTS.get, [])
        self.stats, self.actions = p["stats"], p["actions"]

    @property
    def fast(self):
        """The mirror loop's fast reads after a change: an app, and the maze above cap 5 (10 and unlocked need them;
        5 fits the idle period); Home and the grid change slowly (the idle period)."""
        return self.view == "app" or self.view == "maze" and MAZE_CAPS[self.maze_cap] in (0, 10)

    @property
    def motion(self):
        """Every frame new all over (the maze): Mirror skips its change search and zlib trial and sends JPEG."""
        return self.view == "maze"

    def layout(self):
        """The buttons of the view drawn now (for hit-testing and the pressed one)."""
        if self.menu:
            return menu_layout(self.view == "app", self.view == "app" or bool(self.back_app), self.any_size,
                               self.full and self.view == "app")
        if self.confirm:
            return confirm_layout()
        return {"home": lambda: home_layout(self.back_app, self.actions), "custom": custom_layout,
                "grid": lambda: grid_layout(len(self.apps), self.page),
                "detail": lambda: {"back": (0, BAR_Y, W, BAR_H)},
                "app": lambda: strip_layout() if self.strip else frame_layout(),
                "maze": maze_layout}.get(self.view, dict)()

    def _maze_frame(self):
        now = _now()
        cap = MAZE_CAPS[self.maze_cap]
        if self._maze is None:
            self._maze, self._maze_t, self._maze_next = cydmaze.Maze(), now, now
        elif cap and now < self._maze_next - 1e-6:   # the Mirror reads at ~33 a second
            return self._maze_img
        # a schedule, not "since the last one", so reads every 0.03 s still give 10 at cap 10 (not 0.12 s apart)
        self._maze_next = max(self._maze_next + (1 / cap if cap else 0), now - (1 / cap if cap else 0))
        self._maze.step(min(now - self._maze_t, 0.25))
        self._maze_t = now
        self._maze_img = self._maze.frame()
        self._maze_times = [x for x in self._maze_times if now - x < 1 - 1e-6] + [now]
        return self._maze_img

    def _maze_counter(self):
        """The fps counter's image (for maze_layout's fps), redrawn only when its text changes."""
        cap = MAZE_CAPS[self.maze_cap]
        self.maze_fps = float(len([x for x in self._maze_times if _now() - x < 1 - 1e-6]))
        text = ("%d fps" % self.maze_fps, "max %s" % (cap or "∞"))
        x, y, w, hh = maze_layout()["fps"]
        if Image and not (self._fps_img and self._fps_img[0] == text):
            pic = Image.new("RGB", (w, hh), BG)
            d = ImageDraw.Draw(pic)
            d.rectangle((0, 0, w - 1, hh - 1), outline=EDGE)
            try:
                d.text((w / 2, 14), text[0], font=_font(13, True), fill=FG, anchor="mm")
                d.text((w / 2, 31), text[1], font=_font(12), fill=DIM, anchor="mm")
            except OSError:   # no DejaVu fonts: the empty box
                pass
            self._fps_img = (text, rgb565(pic))

    def read(self):
        maze = self.view == "maze" and cydmaze
        if maze:
            f = self._maze_frame()
            self._maze_counter()
        else:
            f = self._draw()
        # most reads of the maze, Home and the grid: the same picture, counter, label and keyboard frame, so the same
        # bytes (the app and a Dashboard page are read each time)
        key = (self.view, self._fps_img if maze else None, self.label, self.frame)
        if self.view not in ("app", "detail") and self._out and self._out[0] is f and self._out[1] == key:
            return self._out[2]
        img = bytearray(f)
        if maze and self._fps_img:
            x, y, w, hh = maze_layout()["fps"]
            for j in range(hh):
                img[2 * (W * (y + j) + x):2 * (W * (y + j) + x + w)] = self._fps_img[1][2 * w * j:2 * w * (j + 1)]
        elif self.view == "app" and self.app_fb:
            y0, rows = (0, H) if self.full else (APP_Y, APP_H)   # Full screen: the app is the whole picture
            try:
                with open(self.app_fb, "rb") as fb:
                    d = fb.read(2 * W * rows)
            except OSError:
                d = b""
            if d != self._app_prev:
                self._app_prev, self.app_changed_at = d, _now()
            if self.menu:   # the panel keeps what's below MENU_Y
                d = d[:2 * W * (MENU_Y - y0)]
            img[2 * W * y0:2 * W * y0 + len(d)] = d
        elif self.view == "detail" and self.dash:
            if self.dash.page != self.page:
                self.dash.page, self.dash.drawn_at = self.page, 0.0
            d = self.dash.read()[:2 * W * BAR_Y]
            img[:len(d)] = d
        if self.label:
            cydbar.draw_label(img, self.label, W)
        if self.frame is not None:   # last; at 1:1 around the app, its top and bottom edges in the bars
            if self.view == "app" and not self.full:
                band = img[2 * W * (APP_Y - 3):2 * W * (BAR_Y + 3)]
                cydbar.draw_frame(band, self.frame, 0, W - 1, APP_H + 5, W)
                img[2 * W * (APP_Y - 3):2 * W * (BAR_Y + 3)] = band
            else:
                cydbar.draw_frame(img, self.frame, 0, W - 1, H - 1, W)
        out = bytes(img)
        self._out = (f, key, out)
        return out

    def _draw(self):
        """Everything Pillow draws (not the app, the Dashboard page, the label or the frame), redrawn only on a
        change: a new minute, HUD value, view or press; on Home only the parts that changed (_home_parts)."""
        p = self.pressed if self.pressed and time.monotonic() < self.pressed[1] else None
        now = time.localtime()
        key = repr((self.view, self.page, self.apps, sorted((self.hud or {}).items()),
                    sorted((self.warn or {}).items()), self.hist.n, self.back_app, self.running, self.strip, p and p[0], self.kb, self.menu, self.fill,
                    self.any_size, self.full, time.strftime("%H:%M %d", now), self.stats, self.actions, self.busy,
                    self.confirm, self.order, self.installed))
        if key != self._key:
            self._key, self._chrome = key, bytes(2 * W * H)
            if self.view != "home":
                self._parts = None
            if Image and self.view != "maze":   # the maze is cydmaze's
                try:
                    r = p and self.layout().get(p[0])
                    self._pr = r   # a pressed button is drawn filled (_button), a pressed icon inverted
                    if self.view == "home":
                        self._chrome = self._draw_home(p, now)
                        return self._chrome
                    img = Image.new("RGB", (W, H), BG)
                    d = ImageDraw.Draw(img)
                    d.text, d.img = functools.partial(_text, img, d), img   # this one Draw only; img: icons pasted
                    getattr(self, "_" + self.view)(d, img)
                    if self.menu:
                        self._menu(d)
                    if r and p[0].startswith("cell"):
                        r = r[0]
                        box = (r[0], r[1], r[0] + r[2], r[1] + r[3])
                        img.paste(ImageOps.invert(img.crop(box)), box)
                    self._chrome = rgb565(img)
                except OSError:   # no DejaVu fonts: black, as Dashboard
                    self._parts = None
        return self._chrome

    def _draw_home(self, p, now):
        """0.18.3: Home each second for a quarter of the CPU: only the parts whose inputs changed are drawn again (on
        the kept image) and converted (into the kept RGB565); the open menu over them again."""
        menu = self.menu and (self.fill, p and p[0], self.back_app, self.any_size) or \
            self.confirm and ("ask", self.confirm, p and p[0])   # the question: drawn over Home as the menu is
        if self._parts is None or self._parts[2] and not menu:   # the first time, or the menu closed: all of it
            self._parts = [Image.new("RGB", (W, H), BG), {}, None, np.zeros((H, W), "<u2")]
        img, keys, menu0, a = self._parts
        d = ImageDraw.Draw(img)
        d.text, d.img = functools.partial(_text, img, d), img
        boxes = []
        for box, k, draw in self._home_parts(self.hud or {}, self.warn or {}, now, p):
            if keys.get(box) != k:
                keys[box] = k
                img.paste(BG, (box[0], box[1], box[0] + box[2], box[1] + box[3]))
                draw(d)
                boxes.append(box)
        if menu and (boxes or menu != menu0):
            (self._menu if self.menu else self._ask)(d)
            boxes.append((0, MENU_Y, W, H - MENU_Y))
        self._parts[2] = menu
        for x, y, w, hh in boxes:
            a[y:y + hh, x:x + w] = _565(img.crop((x, y, x + w, y + hh)))
        return a.tobytes()

    def _home_parts(self, hud, warn, now, p):
        """Home as [(box, key, draw(d))]: the boxes cover the screen once, each part draws only inside its box and
        only from what is in its key."""
        net = tuple(hud.get(k) for k in ("ssid", "signal_dbm", "eth", "tailscale"))
        parts = [((0, 0, W, 45), (time.strftime("%H:%M %a %d %b", now), hud.get("battery"), hud.get("charging"),
                                  warn.get("battery")), lambda d: self._home_status(d, hud, now))]
        for i, k in enumerate(self.stats):
            label, hk, wk, gk = STAT_INFO.get(k, (None,) * 7)[:4]
            parts.append(((STAT_X[i], STAT_Y, STAT_X[i + 1] - STAT_X[i], STAT_H),
                          (k, hud.get(hk), wk and warn.get(wk), gk and self.hist.get(gk)),
                          functools.partial(self._home_stat, i, hud)))
        parts.append(((0, NET_Y, W, NET_H), (net, warn.get("net")), lambda d: self._home_net(d, hud)))
        for i, a in enumerate(self.actions):
            app = next((e for e in self.installed if "app:" + e["id"] == a), None)
            parts.append(((80 * i, ACT_Y, 80, ACT_H),
                          (a, a in self.busy, toggle_on(a, hud), hud.get("hotspot") is None, p and p[0] == "act%d" % i,
                           app and (app["name"], app["icon"])), functools.partial(self._home_action, i, hud)))
        return parts + [((0, BAR_Y, W, BAR_H), (self.back_app, p and p[0]), self._home_bar)]

    def _lvl(self, k, ok=FG):
        return LEVEL[self.warn[k]] if (self.warn or {}).get(k) in ("amber", "red") else ok

    def _raised(self, d, r, lit=False, off=False, on=None):
        """A button's box: raised (panel, 1 px border, a 2 px accent bar along its bottom), lit (accent: a toggle
        that is on), off (dim, no bar) or pressed (inverted); the text colour it wants (None: the caller's)."""
        x, y, w, h = r
        pressed = r == self._pr
        bg, edge = (FG, FG) if pressed else (ACCENT, ACCENT) if lit else (PANEL, on or EDGE)
        d.rounded_rectangle((x + 3, y + 5, x + w - 4, y + h - 5), 9, fill=bg, outline=edge, width=2 if on else 1)
        if not (pressed or lit or off):
            d.rectangle((x + 12, y + h - 6, x + w - 13, y + h - 5), fill=ACCENT)
        return BG if pressed or lit else DIM if off else None

    def _button(self, d, r, text, fill=FG, on=None, size=14, off=False, sub=None):
        x, y, w, h = r
        col = self._raised(d, r, off=off, on=on) or fill
        if sub:   # a small label above the value (Customise Home)
            d.text((x + w / 2, y + h / 2 - 9), sub, font=_font(10), fill=DIM if col != BG else BG, anchor="mm")
        d.text((x + w / 2, y + h / 2 + (6 if sub else 0)), _fit(d, text, _font(size, True), w - 14),
               font=_font(size, True), fill=col, anchor="mm")

    def _home_status(self, d, hud, now):
        d.text((10, 22), time.strftime("%H:%M", now), font=_font(28, True), fill=FG, anchor="lm")
        d.text((106, 22), "%s %d %s" % (time.strftime("%a", now), now.tm_mday, time.strftime("%b", now)),
               font=_font(13), fill=DIM, anchor="lm")
        bat = hud.get("battery")
        col = self._lvl("battery", LEVEL["ok"])
        d.rounded_rectangle((268, 13, 304, 31), 3, outline=DIM, width=2)
        d.rectangle((305, 18, 307, 26), fill=DIM)
        if bat is not None:
            d.rectangle((271, 16, 271 + round(30 * bat / 100), 28), fill=col)
        d.text((260, 22), NA if bat is None else "%s%d%%" % ("⚡" if hud.get("charging") else "", bat),
               font=_font(17, True), fill=FG if bat is None else self._lvl("battery"), anchor="rm")
        d.line((8, 44, 311, 44), fill=EDGE)

    def _home_stat(self, i, hud, d):
        """A stat slot: flat (information, not a button): a dim label, the value, its last 2 minutes below."""
        k = self.stats[i]
        if k not in STAT_INFO:
            return
        label, hk, wk, gk, lo, hi, inv = STAT_INFO[k]
        x0, w = STAT_X[i] + 10, STAT_X[i + 1] - STAT_X[i] - 20
        col = self._lvl(wk) if wk else FG
        d.text((x0, STAT_Y + 10), label, font=_font(11), fill=DIM if col == FG else col, anchor="lm")
        d.text((x0, STAT_Y + 27), _fit(d, stat_text(k, hud.get(hk)), _font(18, True), w), font=_font(18, True),
               fill=col, anchor="lm")
        seg = []   # along the bottom 10 px; a gap breaks the line
        for j, v in enumerate(self.hist.get(gk) if gk else ()):
            if v is None:
                seg = []
                continue
            f = (min(max(v, lo), hi) - lo) / (hi - lo)
            seg.append((x0 + w * j / (HIST_N - 1), STAT_Y + 49 - 10 * (1 - f if inv else f)))
            if len(seg) > 1:
                d.line(seg[-2:], fill=ACCENT if col == FG else col, width=1)
            else:
                d.point(seg[0], fill=ACCENT if col == FG else col)

    def _home_net(self, d, hud):
        """The network line, flat: Wi-Fi's bars and network, Tailscale's and Ethernet's dots."""
        y = NET_Y + NET_H / 2
        ssid, dbm, eth, ts = hud.get("ssid"), hud.get("signal_dbm"), hud.get("eth"), hud.get("tailscale")
        off = LEVEL["red"] if (self.warn or {}).get("net") == "red" else EDGE   # no network at all: red
        d.text((10, y), "Wi-Fi", font=_font(11), fill=DIM, anchor="lm")
        n = 0 if dbm is None or not ssid else sum(dbm >= t for t in (-85, -75, -65, -55))
        for b in range(4):
            d.rectangle((44 + 5 * b, y + 5 - 3 * (b + 1), 47 + 5 * b, y + 5), fill=ACCENT if b < n else EDGE)
        d.text((70, y), _fit(d, ssid or NA, _font(12), 100), font=_font(12), fill=FG if ssid else off, anchor="lm")
        x = 182
        for label, up in (("Tailscale", ts == "Running"), ("Eth", bool(eth))):
            d.text((x, y), label, font=_font(11), fill=DIM, anchor="lm")
            x += d.textlength(label, font=_font(11)) + 5
            d.ellipse((x, y - 3, x + 6, y + 3), fill=LEVEL["ok"] if up else off)
            x += 20

    def _home_action(self, i, hud, d):
        """A quick action: a raised button; a toggle lit while on, dim while jumpboxd isn't there, "…" while its
        command runs."""
        a = self.actions[i]
        x, y, w, h = r = (80 * i, ACT_Y, 80, ACT_H)
        cx, gy, ly = x + w / 2, y + 22, y + 44   # the glyph's and the name's centres
        if a in TOGGLES:
            up = hud.get("hotspot") is not None   # jumpboxd answered its status
            col = self._raised(d, r, lit=up and toggle_on(a, hud), off=not up) or FG
            if a in self.busy:
                d.text((cx, gy), "…", font=_font(18, True), fill=col, anchor="mm")
            elif a == "hotspot":
                d.text((cx, gy), "((•))", font=_font(14, True), fill=col, anchor="mm")
            else:   # Tailscale's mark: 3 x 3 dots
                for j in range(9):
                    px, py = cx + 7 * (j % 3 - 1), gy + 7 * (j // 3 - 1)
                    d.ellipse((px - 2, py - 2, px + 2, py + 2), fill=col)
            d.text((cx, ly), action_name(a, self.installed), font=_font(11, True), fill=col, anchor="mm")
        elif a.startswith("app:"):
            col = self._raised(d, r) or FG
            app = next((e for e in self.installed if e["id"] == a[4:]), {"name": a[4:], "icon": ""})
            tile = icon_tile(app.get("icon", ""), app["name"], 24)
            d.img.paste(tile, (int(cx) - 12, gy - 12), tile)
            d.text((cx, ly), _fit(d, app["name"], _font(11, True), w - 14), font=_font(11, True), fill=col,
                   anchor="mm")

    def _home_bar(self, d):
        lay = home_layout(self.back_app)
        if self.back_app:
            self._button(d, lay["back"], "◀ " + self.back_app, ACCENT)
        else:
            self._button(d, lay["apps"], "Apps", ACCENT)
        self._button(d, lay["menu"], "☰ Menu")

    def _ask(self, d):
        """The question before an off (ASK's text): over Home as the menu is, Cancel and Turn off."""
        d.rectangle((0, MENU_Y, W - 1, H - 1), fill=PANEL)
        d.line((0, MENU_Y, W - 1, MENU_Y), fill=ACCENT)
        q, _, why = self.confirm.partition("? ")
        d.text((W / 2, 120), _fit(d, q + "?", _font(16, True), 300), font=_font(16, True), fill=FG, anchor="mm")
        d.text((W / 2, 150), _fit(d, why, _font(13), 300), font=_font(13), fill=DIM, anchor="mm")
        lay = confirm_layout()
        self._button(d, lay["no"], "Cancel")
        self._button(d, lay["yes"], "Turn off", LEVEL["amber"])

    def _custom(self, d, img):
        """Customise Home: each slot a button that steps to its next choice."""
        lay = custom_layout()
        for i, k in enumerate(self.stats):
            self._button(d, lay["cs%d" % i], STAT_NAMES[k], sub="Stat %d" % (i + 1), size=13)
        self._button(d, lay["order"], "Recent" if self.order == "recent" else "A–Z", sub="App order", size=13)
        for i, a in enumerate(self.actions):
            self._button(d, lay["ca%d" % i], action_name(a, self.installed), sub="Action %d" % (i + 1), size=13)
        self._button(d, lay["back"], "◀ Back")

    def _menu(self, d):
        d.rectangle((0, MENU_Y, W - 1, H - 1), fill=PANEL)
        d.line((0, MENU_Y, W - 1, MENU_Y), fill=ACCENT)
        lay = self.layout()
        for k, v, name in FITS:
            if k in lay:   # Full screen: only for an AnySize app
                self._button(d, lay[k], name, on=ACCENT if self.fill == v else None, size=13)
        if "exit" in lay:
            self._button(d, lay["exit"], "✕ Exit", size=13)
        if "home" in lay:
            self._button(d, lay["home"], "⌂ Home", size=13)
        if "cyd" in lay:   # not with an app open (0.18.2's layout; drawing it unasked raised KeyError)
            self._button(d, lay["cyd"], "CYD settings", size=13)
        if "custom" in lay:
            self._button(d, lay["custom"], "Customise Home", size=13)
        self._button(d, lay["close"], "✕", size=16)

    def _grid(self, d, img):
        g = grid_layout(len(self.apps), self.page)
        for k, v in g.items():
            if k.startswith("cell"):
                (x, y, w, h), i = v
                app = self.apps[i]
                tile = icon_tile(app.get("icon", ""), app.get("name", "?"))
                img.paste(tile, (x + 8, y + 8), tile)
                if app.get("cyd"):   # on the CYD's grid only (not in cp0's menu): a badge on the icon's corner
                    d.rounded_rectangle((x + 46, y + 3, x + 77, y + 17), 4, fill=ACCENT, outline=BG)
                    d.text((x + 62, y + 10), "CYD", font=_font(10, True), fill=BG, anchor="mm")
                if app.get("pin"):   # pinned: a star badge on the other corner, shaped like the CYD badge
                    d.rounded_rectangle((x + 3, y + 3, x + 21, y + 17), 4, fill=PIN, outline=BG)
                    d.text((x + 12, y + 10), "★", font=_font(11, True), fill=BG, anchor="mm")
                d.text((x + w / 2, y + 84), _fit(d, app.get("name", "?"), _font(11), w - 6), font=_font(11), fill=FG,
                       anchor="mm")
        if not self.apps:
            d.text((W / 2, 95), "No apps", font=_font(16), fill=DIM, anchor="mm")
        self._button(d, g["prev"], "◀", off=g["page"] == 0, size=16)
        d.text((120, 215), "%d/%d" % (g["page"] + 1, g["pages"]), font=_font(14, True), fill=DIM, anchor="mm")
        self._button(d, g["home"], "⌂ Home")
        self._button(d, g["next"], "▶", off=g["page"] >= g["pages"] - 1, size=16)

    def _detail(self, d, img):
        self._button(d, (0, BAR_Y, W, BAR_H), "◀ Back")

    def _app(self, d, img):
        hud = self.hud or {}
        d.rectangle((0, 0, W - 1, STATUS_H - 1), fill=PANEL)
        f = _font(12, True)
        d.text((5, 10), time.strftime("%H:%M"), font=f, fill=FG, anchor="lm")
        bat, mem, temp = hud.get("battery"), hud.get("mem_pct"), hud.get("temp_c")
        d.text((62, 10), "▮ " + (NA if bat is None else "%d%%" % bat), font=f, fill=self._lvl("battery"), anchor="lm")
        d.text((122, 10), "MEM " + (NA if mem is None else "%d%%" % mem), font=f, fill=self._lvl("mem"), anchor="lm")
        d.text((200, 10), NA if temp is None else "%d°C" % temp, font=f, fill=self._lvl("temp"), anchor="lm")
        d.text((W - 6, 10), "⌨ CYD" if self.kb == "cyd" else "⌨ cp0", font=f,
               fill=LEVEL["ok"] if self.kb == "cyd" else DIM, anchor="rm")
        if self.strip:
            names = {"left": "◀", "up": "▲", "down": "▼", "right": "▶", "ok": "OK", "esc": "Esc", "back": "⇄"}
            for k, r in strip_layout().items():
                self._button(d, r, names[k], ACCENT if k == "back" else FG, size=13)
        else:
            names = {"exit": "✕ Exit", "keys": "⌨ Keys", "menu": "☰ Menu"}
            for k, r in frame_layout().items():
                self._button(d, r, names[k], on=LEVEL["ok"] if k == "keys" and self.kb == "cyd" else None, size=13)
