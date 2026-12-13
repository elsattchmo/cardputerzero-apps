"""Apps-mode home screen: layout, hit-testing, HUD data, warnings and drawing."""
import functools
import os
import shutil
import struct
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "host"))
import cydhome as h  # noqa: E402
import cydtop  # noqa: E402

BUTTONS = {"apps", "back", "menu", "prev", "next", "home", "exit", "keys", "left", "up", "down", "right", "ok", "esc",
           "fit_off", "fit_on", "fit_zoom", "fit_full", "cyd", "custom", "close", "act0", "act1", "act2", "act3", "cs0",
           "cs1", "cs2", "order", "ca0", "ca1", "ca2", "ca3", "no", "yes"}
ACTS = ("hotspot", "tailscale", "app:gps", "none")


def put(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(text)


class Layout(unittest.TestCase):
    def test_home_buttons_tall_enough(self):
        for lay in (h.home_layout(None, ACTS), h.home_layout("GPS"), h.grid_layout(9, 0), h.frame_layout(),
                    h.strip_layout(), h.menu_layout(True), h.menu_layout(False), h.custom_layout(), h.confirm_layout()):
            for k, v in lay.items():
                r = v[0] if k.startswith("cell") else v
                if k in BUTTONS or k.startswith("cell"):
                    self.assertGreaterEqual(r[3], 44, k)

    def test_layouts_menu(self):
        self.assertEqual(h.home_layout(None)["apps"], (0, 190, 160, 50))
        self.assertEqual(h.home_layout("GPS")["back"], (0, 190, 160, 50))
        self.assertEqual(h.home_layout(None)["menu"], (160, 190, 160, 50))
        self.assertFalse({"keyboard", "mode"} & set(h.home_layout(None)))
        self.assertEqual(h.frame_layout(), {"exit": (0, 190, 107, 50), "keys": (107, 190, 106, 50),
                                            "menu": (213, 190, 107, 50)})
        m = h.menu_layout(True)
        self.assertEqual([m[k][:2] for k in ("fit_off", "fit_on", "fit_zoom")], [(0, 90), (107, 90), (213, 90)])
        self.assertEqual((m["home"], m["close"][1]), ((0, 140, 320, 50), 190))
        self.assertNotIn("cyd", m)   # an app is open on the CYD
        self.assertNotIn("home", h.menu_layout(False))
        self.assertEqual((h.menu_layout(False)["cyd"], h.menu_layout(False)["custom"]),
                         ((0, 140, 160, 50), (160, 140, 160, 50)))
        self.assertNotIn("cyd", h.menu_layout(False, True))   # Home with an app behind it
        self.assertEqual(h.menu_layout(False, True)["custom"], (0, 140, 320, 50))
        self.assertNotIn("custom", m)
        for lay in (m, h.menu_layout(False), h.menu_layout(False, True)):
            self.assertTrue(all(r[3] >= 44 for r in lay.values()))
            self.assertIsNone(h.hit(lay, 10, 50))

    def test_menu_full_screen(self):
        self.assertEqual(h.FITS[-1], ("fit_full", "full", "Full screen"))
        m = h.menu_layout(True, any_size=True)   # an AnySize app open: four Picture buttons, 80 px each
        self.assertEqual([m[k] for k in ("fit_off", "fit_on", "fit_zoom", "fit_full")],
                         [(0, 90, 80, 50), (80, 90, 80, 50), (160, 90, 80, 50), (240, 90, 80, 50)])
        self.assertEqual(m["home"], (0, 140, 320, 50))
        self.assertIn("fit_full", h.menu_layout(False, True, any_size=True))   # Home with it behind
        for lay in (h.menu_layout(True), h.menu_layout(False), h.menu_layout(False, True)):
            self.assertNotIn("fit_full", lay)
            self.assertNotIn("exit", lay)
        self.assertNotIn("exit", m)
        f = h.menu_layout(True, any_size=True, full=True)   # Full screen: Exit beside Home
        self.assertEqual((f["home"], f["exit"]), ((0, 140, 160, 50), (160, 140, 160, 50)))
        self.assertEqual(f["close"], (0, 190, 320, 50))

    def test_home_back_replaces_apps(self):
        lay = h.home_layout("GPS")
        self.assertIn("back", lay)
        self.assertNotIn("apps", lay)

    def test_hit(self):
        for lay in (h.home_layout(None, ACTS), h.frame_layout(), h.strip_layout(), h.custom_layout()):
            for k, (x, y, w, hh) in lay.items():
                self.assertEqual(h.hit(lay, x + w // 2, y + hh // 2), k)
        self.assertEqual(h.hit(h.home_layout(None, ACTS), 0, 189), "act0")
        self.assertIsNone(h.hit(h.home_layout(None, ACTS), 250, 150))   # slot 4 is none: not a button
        self.assertIsNone(h.hit(h.home_layout(None, ACTS), 100, 60))    # the stats are flat: not buttons
        self.assertIsNone(h.hit(h.home_layout(None), 400, 10))

    def test_grid_paging(self):
        g = h.grid_layout(9, 0)
        self.assertEqual(g["pages"], 2)
        self.assertEqual(len([k for k in g if k.startswith("cell")]), 8)
        g1 = h.grid_layout(9, 1)
        self.assertEqual([k for k in g1 if k.startswith("cell")], ["cell0"])
        self.assertEqual(g1["cell0"][1], 8)
        self.assertEqual(h.grid_layout(9, 5)["page"], 1)
        e = h.grid_layout(0, 0)
        self.assertEqual(e["pages"], 1)
        self.assertFalse([k for k in e if k.startswith("cell")])
        self.assertEqual(h.hit(g, 5, 5), "cell0")

    def test_strip_codes(self):
        self.assertEqual(h.STRIP_KEYS["ok"], 28)
        self.assertEqual(h.STRIP_KEYS["esc"], 1)
        s = h.strip_layout()
        self.assertEqual(sum(v[2] for v in s.values()), 320)


class Hud(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_hud_fake_tree(self):
        r = self.root
        put(r, "sys/class/power_supply/BAT0/capacity", "15\n")
        put(r, "sys/class/power_supply/BAT0/status", "Discharging\n")
        put(r, "proc/meminfo", "MemTotal: 400000 kB\nMemAvailable: 100000 kB\n")
        put(r, "sys/class/thermal/thermal_zone0/temp", "81000\n")
        put(r, "sys/class/net/eth0/carrier", "1\n")
        put(r, "sys/class/net/eth0/speed", "1000\n")
        put(r, "sys/class/net/eth0/duplex", "full\n")
        put(r, "proc/net/wireless", "hdr\nhdr\n wlan0: 0000   60.  -52.  -256 0 0 0 0 0 0\n")
        run = lambda k: {"iwgetid": "Home\n", "tailscale": '{"BackendState":"Running","Self":{"TailscaleIPs":["100.64.1.2"]}}',
                         "jumpbox": "OK ap=1 routing=0 tailscale=on\n"}.get(k)
        d = h.hud_read(r, run)
        self.assertEqual((d["battery"], d["charging"], d["mem_mb"], d["mem_pct"]), (15, False, 97, 75))
        self.assertEqual((d["temp_c"], d["ssid"], d["signal_dbm"]), (81, "Home", -52))
        self.assertEqual((d["tailscale"], d["ts_addr"], d["hotspot"], d["eth"]), ("Running", "100.64.1.2", True, "1000/full"))
        self.assertEqual(h.warn_level(d), {"battery": "amber", "mem": "amber", "temp": "red", "net": "ok"})

    def test_hud_missing(self):
        d = h.hud_read(self.root, lambda k: None)
        self.assertTrue(all(v is None for v in d.values()), d)
        self.assertEqual(set(h.warn_level(d).values()), {"ok"})

    def test_net_red(self):
        d = h.hud_read(self.root, lambda k: "" if k == "iwgetid" else None)
        d["eth"] = ""
        self.assertEqual(h.warn_level(d)["net"], "red")

    def test_eth_states(self):
        e = self.root + "/sys/class/net/eth0"
        self.assertIsNone(h.hud_read(self.root, lambda k: None)["eth"])
        os.makedirs(e)
        self.assertEqual(h.hud_read(self.root, lambda k: None)["eth"], "")   # carrier unreadable (admin-down)
        put(self.root, "sys/class/net/eth0/carrier", "1\n")
        self.assertEqual(h.hud_read(self.root, lambda k: None)["eth"], "up")   # no speed/duplex
        put(self.root, "sys/class/net/eth0/speed", "100\n")
        self.assertEqual(h.hud_read(self.root, lambda k: None)["eth"], "up")
        put(self.root, "sys/class/net/eth0/duplex", "half\n")
        self.assertEqual(h.hud_read(self.root, lambda k: None)["eth"], "100/half")

    def test_slow_sources_cached(self):
        calls = []
        run = lambda k: calls.append(k)
        t = [100.0]
        with mock.patch.object(h, "_now", lambda: t[0]):
            h.hud_read(self.root, run)
            t[0] += 5
            h.hud_read(self.root, run)
            self.assertEqual(sorted(calls), ["iwgetid", "jumpbox", "tailscale"])
            t[0] += 6
            h.hud_read(self.root, run)
        self.assertEqual(len(calls), 6)

    def test_run_raises(self):
        def run(k):
            raise UnicodeDecodeError("utf-8", b"", 0, 1, "x")
        d = h.hud_read(self.root, run)
        self.assertIsNone(d["ssid"])

    def test_default_run_without_jumpbox_or_tailscale(self):   # a public install: no jumpboxd, no tailscale, no iwgetid
        empty = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, empty, True)
        h._slow.clear()
        with mock.patch.object(h, "CTL_SOCK", os.path.join(empty, "ctl")), mock.patch.dict(os.environ, {"PATH": empty}):
            self.assertEqual([h.default_run(k) for k in ("jumpbox", "tailscale", "iwgetid")], [None, None, None])
            d = h.hud_read(self.root, h.default_run)
        self.assertEqual((d["hotspot"], d["tailscale"], d["ssid"]), (None, None, None))

    def test_hotspot_not_red(self):
        d = h.hud_read(self.root, lambda k: "" if k == "iwgetid" else None)
        d["eth"], d["hotspot"] = "", True
        self.assertEqual(h.warn_level(d)["net"], "ok")

    def test_cpu_second_call(self):
        put(self.root, "proc/stat", "cpu  100 0 100 800 0 0 0 0\n")
        self.assertIsNone(h.hud_read(self.root, lambda k: None)["cpu_pct"])
        put(self.root, "proc/stat", "cpu  200 0 200 900 0 0 0 0\n")
        c = h.hud_read(self.root, lambda k: None)["cpu_pct"]
        self.assertTrue(0 <= c <= 100)
        self.assertEqual(c, 67)

    def test_net_rates_from_two_reads(self):
        hdr = "Inter-|a\n face |b\n"
        row = lambda n, rx, tx: "  %s: %d 1 0 0 0 0 0 0 %d 1 0 0 0 0 0 0\n" % (n, rx, tx)
        put(self.root, "proc/net/dev", hdr + row("lo", 5, 5) + row("wlan0", 1000, 400))
        t = [50.0]
        with mock.patch.object(h, "_now", lambda: t[0]):
            self.assertEqual(h.net_rates(self.root), {})
            put(self.root, "proc/net/dev", hdr + row("lo", 9, 9) + row("wlan0", 5000, 1400))
            t[0] += 2
            self.assertEqual(h.net_rates(self.root), {"wlan0": (2000.0, 500.0)})

    def test_ip_addrs_full_masks(self):
        js = ('[{"ifname":"lo","addr_info":[{"family":"inet","local":"127.0.0.1","prefixlen":8}]},'
              '{"ifname":"wlan0","addr_info":[{"family":"inet6","local":"fe80::1","prefixlen":64},'
              '{"family":"inet","local":"192.0.2.20","prefixlen":24}]}]')
        h._slow.clear()
        self.assertEqual(h.ip_addrs(lambda k: js)["wlan0"], ["192.0.2.20 255.255.255.0"])
        h._slow.clear()
        self.assertEqual(h.ip_addrs(lambda k: None), {})

    def test_hud_reads_clients_and_profiles(self):
        st = "OK ap=1 routing=0 busy=0 ssid=JB channel=6 clients=3 uplink=wifi internet=1 profiles=lab,cam err=-"
        d = h.hud_read(self.root, lambda k: st if k == "jumpbox" else None)
        self.assertEqual((d["clients"], d["profiles"], d["uplink"]), (3, "lab,cam", "wifi"))
        h._slow.clear()
        d = h.hud_read(self.root, lambda k: None)
        self.assertEqual((d["clients"], d["profiles"], d["uplink"]), (None, None, None))
        h._slow.clear()
        d = h.hud_read(self.root, lambda k: st.replace("lab,cam", "-") if k == "jumpbox" else None)
        self.assertIsNone(d["profiles"])

    def test_event_log_texts(self):
        log = h.EventLog()
        w = time.mktime((2026, 12, 12, 14, 12, 0, 0, 0, -1))
        base = {"ssid": None, "tailscale": "Stopped", "hotspot": False, "eth": ""}
        log.feed(base, w)
        self.assertEqual(log.lines(), [])
        log.feed(dict(base, ssid="Site"), w)
        log.feed(dict(base, ssid="Site", tailscale="Running"), w)
        self.assertEqual(log.lines(), ["14:12 Tailscale connected", "14:12 Wi-Fi joined Site"])
        log.feed(dict(base, ssid="Site", hotspot=True, eth="up"), w)
        self.assertEqual(log.lines(4), ["14:12 Ethernet up", "14:12 Hotspot on", "14:12 Tailscale off", "14:12 Tailscale connected"])
        for i in range(25):
            log.feed(dict(base, ssid="A" if i % 2 else ""), w)
        self.assertEqual(len(log.lines(99)), 20)

    def test_event_log_losses_and_failed_reads(self):
        log = h.EventLog()
        w = time.mktime((2026, 12, 12, 14, 12, 0, 0, 0, -1))
        up = {"ssid": "Site", "tailscale": "Running", "hotspot": True, "eth": "up"}
        log.feed(up, w)
        log.feed({"ssid": None, "tailscale": None, "hotspot": None, "eth": None}, w)   # failed reads: nothing
        self.assertEqual(log.lines(), [])
        log.feed(up, w)
        self.assertEqual(log.lines(), [])
        log.feed({"ssid": "", "tailscale": "Stopped", "hotspot": False, "eth": ""}, w)
        self.assertEqual(sorted(log.lines(9)), sorted(["14:12 Wi-Fi lost", "14:12 Tailscale off", "14:12 Hotspot off",
                                                       "14:12 Ethernet down"]))

    def test_ip_addrs_skips_malformed(self):
        js = '[{"ifname":"x","addr_info":[{"family":"inet","local":"203.0.113.4"}]},' \
             '{"ifname":"eth0","addr_info":[{"family":"inet","local":"10.0.0.2","prefixlen":16}]}]'
        h._slow.clear()
        self.assertEqual(h.ip_addrs(lambda k: js), {"eth0": ["10.0.0.2 255.255.0.0"]})


def px(buf, x, y):
    return struct.unpack_from("<H", buf, 2 * (y * 320 + x))[0]


def region(buf, x, y, w, hh):
    return [px(buf, i, j) for j in range(y, y + hh) for i in range(x, x + w)]


PANEL565 = h.PANEL[0] >> 3 << 11 | h.PANEL[1] >> 2 << 5 | h.PANEL[2] >> 3
BG565 = (10 >> 3) << 11 | (12 >> 2) << 5 | 16 >> 3
CAN_DRAW = h.Image is not None and all(os.path.exists(f) for f in h.FONTS)


@unittest.skipUnless(CAN_DRAW, "needs Pillow and the DejaVu fonts")
class PartialRedraw(unittest.TestCase):
    """0.18.3: Home draws again only the parts whose inputs changed; the picture is the same as drawing all of it."""
    HUD = {"battery": 80, "charging": False, "mem_mb": 300, "mem_pct": 40, "cpu_pct": 10, "temp_c": 50, "ssid": "net",
           "signal_dbm": -60, "tailscale": "Running", "ts_addr": "100.64.1.2", "hotspot": False, "eth": "up"}

    def setUp(self):
        self.t = [time.struct_time((2026, 12, 6, 10, 41, 0, 6, 340, 0))]
        p = mock.patch.object(h.time, "localtime", lambda *a: self.t[0])
        p.start()
        self.addCleanup(p.stop)

    def full(self, s):
        f = h.HomeSource()
        for k in ("view", "page", "apps", "hud", "warn", "hist", "back_app", "running", "pressed", "menu", "fill", "kb"):
            setattr(f, k, getattr(s, k))
        return f.read()

    def test_partial_redraw_matches_a_full_one(self):
        s, inf = h.HomeSource(), float("inf")
        s.hud = dict(self.HUD)
        s.warn = h.warn_level(s.hud)
        for i in range(10):
            s.hist.add(dict(self.HUD, cpu_pct=9 * i), 5.0 * i)

        def hud(**kw):
            s.hud.update(kw)
            s.warn = h.warn_level(s.hud)

        def put(**kw):
            for k, v in kw.items():
                setattr(s, k, v)
        steps = [("start", lambda: None), ("cpu", lambda: hud(cpu_pct=55)), ("mem", lambda: hud(mem_mb=1900, mem_pct=70)),
                 ("battery low", lambda: hud(battery=8, charging=True)), ("sample", lambda: s.hist.add(s.hud, 60.0)),
                 ("minute", lambda: self.t.__setitem__(0, time.struct_time((2026, 12, 7, 10, 42, 0, 0, 341, 0)))),
                 ("no network", lambda: hud(ssid=None, eth="", tailscale="Stopped", hotspot=None)),
                 ("press apps", lambda: put(pressed=("apps", inf))), ("release", lambda: put(pressed=None)),
                 ("menu", lambda: put(menu=True)), ("cpu under the menu", lambda: hud(cpu_pct=99)),
                 ("press fill", lambda: put(pressed=("fit_on", inf))), ("fill", lambda: put(pressed=None, fill="on")),
                 ("menu closed", lambda: put(menu=False)), ("back app", lambda: put(back_app="GPS", running="GPS")),
                 ("press back", lambda: put(pressed=("back", inf))), ("menu, an app open", lambda: put(menu=True)),
                 ("menu closed again", lambda: put(menu=False)), ("grid", lambda: put(view="grid", pressed=None)),
                 ("home again", lambda: put(view="home")), ("temp hot", lambda: hud(temp_c=85, cpu_pct=3)),
                 ("all missing", lambda: hud(**dict.fromkeys(self.HUD)))]
        for name, step in steps:
            step()
            self.assertEqual(s.read(), self.full(s), name)

    def test_parts_cover_the_screen_and_draw_inside_themselves(self):
        s = h.HomeSource()
        s.hud, s.back_app, s.running = dict(self.HUD, mem_mb=99999, ssid="a-very-long-network-name" * 3), "GPS", "x" * 80
        s.warn = h.warn_level(s.hud)
        for i in range(24):
            s.hist.add(dict(s.hud, battery=100 * (i % 2), cpu_pct=0, mem_pct=100, temp_c=20 + 70 * (i % 2)), 5.0 * i)
        seen = [[0] * 320 for _ in range(240)]
        for (x, y, w, hh), _, draw in s._home_parts(s.hud, s.warn, time.localtime(), ("back", 0)):
            for j in range(y, y + hh):
                for i in range(x, x + w):
                    seen[j][i] += 1
            img = h.Image.new("RGB", (320, 240), (255, 0, 255))
            d = h.ImageDraw.Draw(img)
            d.text, d.img = functools.partial(h._text, img, d), img
            draw(d)
            img.paste((255, 0, 255), (x, y, x + w, y + hh))
            self.assertEqual(img.getcolors(), [(320 * 240, (255, 0, 255))], (x, y, w, hh))
        self.assertEqual({v for r in seen for v in r}, {1})


class Desktop(unittest.TestCase):
    def test_parse_desktop_icon(self):
        e = "[Desktop Entry]\nType=Application\nName=X\nExec=x\n"
        self.assertEqual(cydtop.parse_desktop(e + "Icon=share/images/x.png\n", "x")["icon"],
                         "/usr/share/APPLaunch/share/images/x.png")
        self.assertEqual(cydtop.parse_desktop(e + "Icon=/opt/x.png\n", "x")["icon"], "/opt/x.png")
        self.assertEqual(cydtop.parse_desktop(e, "x")["icon"], "")

    def test_parse_desktop_any_size(self):
        e = "[Desktop Entry]\nType=Application\nName=X\nExec=x\n"
        for extra, want in (("X-CPZ-AnySize=true\n", True), ("X-CPZ-AnySize=TRUE\n", True),
                            ("X-CPZ-AnySize=false\n", False), ("", False)):
            self.assertIs(cydtop.parse_desktop(e + extra, "x")["any_size"], want, extra)


class HistoryTest(unittest.TestCase):
    def test_history_every_5s_last_24(self):
        hi = h.History()
        for t in (0, 1, 2, 5, 10):
            hi.add({"cpu_pct": t}, t)
        self.assertEqual(hi.get("cpu_pct"), [0, 5, 10])
        for i in range(30):
            hi.add({"cpu_pct": 100 + i}, 100 + 5 * i)
        got = hi.get("cpu_pct")
        self.assertEqual((len(got), got[0], got[-1]), (24, 106, 129))

    def test_history_n_bumps_after_the_lists(self):
        hi = h.History()
        seen = []

        class Spy(list):
            def extend(self, x):
                seen.append(hi.n)   # a reader now still sees the old n
                super().extend(x)
        hi.d = {k: Spy() for k in hi.KEYS}
        hi.add({}, 0)
        self.assertEqual((seen, hi.n), ([0] * len(hi.KEYS), 1))

    def test_history_old_samples_become_gaps(self):
        hi = h.History()
        for t in range(0, 21, 5):
            hi.add({"cpu_pct": 7}, t)
        hi.add({"cpu_pct": 9}, 300)
        got = hi.get("cpu_pct")
        self.assertEqual((len(got), got[-1], set(got[:-1])), (24, 9, {None}))
        hi.add({"cpu_pct": 8}, 305)   # the next interval: no gap
        self.assertEqual(hi.get("cpu_pct")[-2:], [9, 8])

    def test_history_keeps_gaps(self):
        hi = h.History()
        for i, v in enumerate((1, None, 3)):
            hi.add({"cpu_pct": v, "battery": 5}, 5.0 * i)
        self.assertEqual(hi.get("cpu_pct"), [1, None, 3])
        self.assertEqual(hi.get("temp_c"), [None, None, None])   # key absent: a gap


@unittest.skipUnless(CAN_DRAW, "Pillow, numpy or the DejaVu fonts are missing: nothing is drawn")
class Drawing(unittest.TestCase):
    def test_cached_text_matches_pillow(self):
        f = h._font(13, True)
        for xy, anchor in (((10, 22), "lm"), ((40.5, 72.25), "mm"), ((268, 129.6), "rm")):
            a, b = (h.Image.new("RGB", (80, 40), h.BG) for _ in range(2))
            xy = (xy[0] % 60 + 5, xy[1] % 20 + 10)
            h.ImageDraw.Draw(a).text(xy, "82% ⚡", font=f, fill=h.FG, anchor=anchor)
            for _ in range(2):   # rendered, then from the cache
                b.paste(h.BG, (0, 0, 80, 40))
                h._text(b, h.ImageDraw.Draw(b), xy, "82% ⚡", font=f, fill=h.FG, anchor=anchor)
                self.assertEqual(a.tobytes(), b.tobytes(), (xy, anchor))

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.fb = os.path.join(self.tmp, "fb")
        self.pat = bytes((i * 7 + i // 640) & 0xFF for i in range(110592))
        with open(self.fb, "wb") as f:
            f.write(self.pat)
        self.s = h.HomeSource()
        self.s.view, self.s.app_fb, self.s.frame = "app", self.fb, None

    def rows(self, buf, y0, y1):
        return buf[2 * 320 * y0:2 * 320 * y1]

    def test_app_pixels_exact(self):
        out = self.s.read()
        self.assertEqual(len(out), 2 * 320 * 240)
        self.assertEqual(self.rows(out, 20, 190), self.pat[:2 * 320 * 170])   # fb0's smem_len is past the 170 rows

    def test_frame_at_1to1(self):
        self.s.frame = 0x07E0
        out = self.s.read()
        for y in list(range(17, 20)) + list(range(190, 193)):
            for x in range(320):
                self.assertEqual(px(out, x, y), 0x07E0, (x, y))
        for y in range(17, 193):
            for x in (0, 1, 2, 317, 318, 319):
                self.assertEqual(px(out, x, y), 0x07E0, (x, y))
        for x, y in ((3, 100), (160, 20), (160, 100)):   # the app's own pixels
            self.assertEqual(px(out, x, y), px(self.pat, x, y - 20), (x, y))
            self.assertNotEqual(px(out, x, y), 0x07E0, (x, y))

    def test_frame_whole_screen(self):
        self.s.view, self.s.frame = "home", 0x07E0
        out = self.s.read()
        self.assertEqual(px(out, 1, 1), 0x07E0)
        self.assertEqual(px(out, 318, 238), 0x07E0)

    def test_strip_drawn(self):
        a = self.s.read()
        self.s.strip = True
        b = self.s.read()
        self.assertNotEqual(self.rows(a, 190, 240), self.rows(b, 190, 240))
        self.assertEqual(self.rows(a, 20, 190), self.rows(b, 20, 190))

    def test_full_screen_app_under_the_menu(self):
        pat = bytes((i * 5 + i // 640) & 0xFF for i in range(2 * 320 * 240))
        with open(self.fb, "wb") as f:
            f.write(pat)
        self.s.full = self.s.any_size = self.s.menu = True   # the whole CYD is the app's: the menu over it
        out = self.s.read()
        self.assertEqual(self.rows(out, 0, 90), pat[:2 * 320 * 90])
        self.assertNotEqual(self.rows(out, 140, 190), pat[2 * 320 * 140:2 * 320 * 190])   # the panel, Exit on it
        self.assertEqual({"home", "exit"} & set(self.s.layout()), {"home", "exit"})

    def test_short_or_missing_app_fb(self):
        with open(self.fb, "wb") as f:
            f.write(self.pat[:1000])
        out = self.s.read()
        self.assertEqual(self.rows(out, 20, 190)[:1000], self.pat[:1000])
        self.assertEqual(set(region(out, 0, 30, 320, 160)), {BG565})   # past the data: background
        self.s.app_fb = os.path.join(self.tmp, "gone")
        self.assertEqual(set(region(self.s.read(), 0, 20, 320, 170)), {BG565})

    def test_icon_missing(self):
        self.assertEqual(h.icon_tile("/nonexistent.png", "GPS").size, (64, 64))
        bad = os.path.join(self.tmp, "bad.png")
        with open(bad, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\nnot really")
        self.assertEqual(h.icon_tile(bad, "GPS").size, (64, 64))

    def test_home_none_hud(self):
        s = h.HomeSource()
        s.hud = dict.fromkeys(h.hud_read(self.tmp, lambda k: None))
        s.warn = h.warn_level(s.hud)
        for view in ("home", "grid", "detail", "app", "maze"):
            s.view = view
            self.assertEqual(len(s.read()), 2 * 320 * 240, view)
        s.view = "home"
        out = s.read()
        self.assertGreater(len(set(region(out, 0, 0, 320, 240))), 4)   # really drawn, not black
        self.assertTrue(set(region(out, 8, 62, 20, 16)) - {BG565})   # the CPU stat's "–"
        s.back_app, s.pressed = "GPS", ("back", float("inf"))
        s.read()

    def test_tiles_draw_with_gaps(self):
        s = h.HomeSource()
        for i in range(10):
            s.hist.add({"battery": 50 + i, "mem_pct": None if i % 3 == 0 else 40, "cpu_pct": i * 9,
                        "temp_c": 40 + i}, 5.0 * i)
        s.hud = {}
        empty = s.read()   # no data now: "–" in every tile, graphs from the history
        s.hud = {"battery": 59, "mem_pct": 40, "cpu_pct": 81, "temp_c": 49}
        self.assertNotEqual(s.read(), empty)
        s.hist.add({"battery": 1, "cpu_pct": 1}, 500.0)
        self.assertNotEqual(s.read(), empty)   # the history is in the cache key
        b = s.read()
        s.hist.add({"battery": 90, "cpu_pct": 1}, 600.0)
        self.assertNotEqual(s.read(), b)

    def test_maze_frame_rate_capped(self):
        self.s.view = "maze"
        t = [100.0]
        with mock.patch.object(h, "_now", lambda: t[0]):
            a = self.s.read()
            t[0] += 0.05
            self.assertEqual(self.s.read(), a)   # inside 0.2 s at the default cap 5: the cached frame
            t[0] += 0.2
            self.assertNotEqual(self.s.read(), a)

    def test_maze_fps_caps(self):
        self.s.view = "maze"
        self.assertEqual((h.MAZE_CAPS, self.s.maze_cap), ((5, 10, 0), 0))
        t = [100.0]
        with mock.patch.object(h, "_now", lambda: t[0]),                 mock.patch.object(h.cydmaze.Maze, "frame", side_effect=lambda: bytes(2 * 320 * 240)) as fr:
            for cap, lo, hi in ((0, 9, 11), (1, 18, 21), (2, 66, 67)):   # 2 s of reads every 0.03 s
                self.s.maze_cap, n0 = cap, fr.call_count
                for _ in range(67):
                    t[0] += 0.03
                    self.s.read()
                self.assertTrue(lo <= fr.call_count - n0 <= hi, (cap, fr.call_count - n0))
                self.assertAlmostEqual(self.s.maze_fps, (lo + hi) / 4, delta=1.1)

    def test_maze_counter_drawn(self):
        self.s.view = "maze"
        self.assertEqual(h.maze_layout(), {"fps": (250, 0, 70, 44)})
        self.assertEqual(self.s.layout(), h.maze_layout())
        t = [100.0]
        with mock.patch.object(h, "_now", lambda: t[0]):
            a = self.s.read()
            self.s.maze_cap = 1   # the counter changes at once, before the next frame
            b = self.s.read()
        if CAN_DRAW:
            self.assertNotEqual(region(a, 250, 0, 70, 44), region(b, 250, 0, 70, 44))
        self.assertEqual(region(a, 0, 100, 200, 40), region(b, 0, 100, 200, 40))   # the picture itself untouched

    def test_fast_views(self):
        for v, fast in (("app", True), ("maze", False), ("home", False), ("grid", False), ("detail", False)):
            self.s.view = v
            self.assertEqual(self.s.fast, fast, v)
        self.s.view = "maze"
        for cap, fast in ((1, True), (2, True), (0, False)):   # the maze: fast only above cap 5
            self.s.maze_cap = cap
            self.assertEqual(self.s.fast, fast, cap)

    def test_motion_only_the_maze(self):
        """0.18.3: the maze changes whole each frame: Mirror sends it as JPEG straight away (no change search)."""
        for v in ("app", "maze", "home", "grid", "detail"):
            self.s.view = v
            self.assertEqual(self.s.motion, v == "maze", v)

    def test_maze_read_reuses_unchanged_output(self):
        self.s.view = "maze"
        t = [100.0]
        with mock.patch.object(h, "_now", lambda: t[0]):
            a = self.s.read()
            t[0] += 0.03
            self.assertIs(self.s.read(), a)   # same frame and counter: no rebuild
            self.s.label = "hello"
            b = self.s.read()
            self.assertIsNot(b, a)
            t[0] += 0.3
            self.assertNotEqual(self.s.read(), b)   # a new frame

    def test_home_read_reuses_unchanged_output(self):
        """0.18.3: Home and the grid read 10 times a second and change about once: the same bytes, not a copy."""
        for view in ("home", "grid"):
            self.s.view = view
            a = self.s.read()
            self.assertIs(self.s.read(), a, view)
            self.s.frame = 0x07E0
            b = self.s.read()
            self.assertIsNot(b, a)
            self.s.frame = None
            self.assertEqual(self.s.read(), a)
        self.s.view = "app"
        self.assertIsNot(self.s.read(), self.s.read())   # the app's own bytes: read each time

    def test_app_changed_at_follows_the_apps_own_bytes(self):
        self.s.view = "app"
        t = [100.0]
        with mock.patch.object(h, "_now", lambda: t[0]):
            self.s.read()
            self.assertEqual(self.s.app_changed_at, 100.0)
            t[0] += 5
            self.s.hud = {"battery": 1}   # the status line changes, the app doesn't
            self.s.read()
            self.assertEqual(self.s.app_changed_at, 100.0)
            with open(self.fb, "wb") as f:
                f.write(self.pat[::-1])
            self.s.read()
            self.assertEqual(self.s.app_changed_at, 105.0)

    def test_read_survives_undecodable_file(self):
        p = os.path.join(self.tmp, "bad")
        with open(p, "wb") as f:
            f.write(bytes([0xFF, 0xFE, 0x80]))
        self.assertIsNone(h._read(p))

    def test_maze_view_draws(self):
        self.s.view = "maze"
        out = self.s.read()
        self.assertGreater(len(set(region(out, 0, 0, 320, 240))), 4)
        self.assertIsNotNone(self.s._maze)

    def test_pressed(self):
        self.s.view = "home"
        r = (0, 190, 107, 50)   # apps
        a = region(self.s.read(), *r)
        self.s.pressed = ("apps", time.monotonic() + 0.05)
        self.assertNotEqual(region(self.s.read(), *r), a)
        time.sleep(0.06)
        self.assertEqual(region(self.s.read(), *r), a)

    def test_grid_draws(self):
        self.s.view = "grid"
        empty = region(self.s.read(), 0, 0, 80, 95)
        self.s.apps = [{"name": "GPS", "icon": ""}]
        cell = region(self.s.read(), 0, 0, 80, 95)
        self.assertNotEqual(cell, empty)
        self.assertGreater(len(set(cell)), 2)

    def test_grid_badges_cyd_only_apps(self):   # a CYD-only app (cydscreen's own .desktop) has a CYD badge
        self.s.view = "grid"
        self.s.apps = [{"name": "GPS", "icon": ""}]
        plain = region(self.s.read(), 46, 3, 32, 15)
        self.s.apps = [{"name": "GPS", "icon": "", "cyd": True}]
        self.assertNotEqual(region(self.s.read(), 46, 3, 32, 15), plain)

    def test_detail_draws(self):
        import cydscreen
        s = h.HomeSource(cydscreen.Dashboard(w=320, h=190))
        s.view = "detail"
        out = s.read()
        self.assertGreater(len(set(region(out, 0, 0, 320, 190))), 2)   # the Dashboard page
        self.assertGreater(len(set(region(out, 0, 190, 320, 50))), 2)   # the Back bar
        self.assertGreater(len(set(region(out, 0, 164, 200, 20))), 1)   # "cydscreen <version>", page 0


APPS = [{"id": i, "name": n, "icon": ""} for i, n in (("notes", "Notes"), ("calc", "Calc"), ("gps", "GPS"))]


class HomePrefs(unittest.TestCase):
    """Rev 3's settings lists: unknown, repeated, empty and uninstalled entries dropped when read."""

    def test_parse_list(self):
        self.assertEqual(h.parse_list(" cpu, bogus,cpu,,temp ", h.STATS), ["cpu", "temp"])
        self.assertEqual(h.parse_list("", h.STATS), [])
        self.assertEqual(h.parse_list(None, h.STATS, 3), ["none"] * 3)
        self.assertEqual(h.parse_list("none,mem,none,load,cpu", h.STATS, 3), ["none", "mem", "none"])   # none repeats

    def test_home_prefs(self):
        get = dict(h.HOME_DEFAULTS, home_actions="app:gps,app:gone,hotspot,app:gps,wat", app_pins="calc,gone,calc",
                   app_recent=",".join("x%d" % i for i in range(9)) + ",notes", app_order="weird").get
        p = h.home_prefs(get, APPS)
        self.assertEqual(p["stats"], ["cpu", "temp", "mem"])   # the defaults
        self.assertEqual(p["actions"], ["app:gps", "hotspot", "none", "none"])
        self.assertEqual((p["pins"], p["recent"], p["order"]), (["calc"], ["notes"], "az"))
        d = h.home_prefs(h.HOME_DEFAULTS.get, [])   # nothing installed: the app actions go
        self.assertEqual(d["actions"], ["hotspot", "tailscale", "none", "none"])

    def test_grid_order(self):
        p = h.home_prefs(dict(h.HOME_DEFAULTS, app_pins="notes", app_recent="gps,notes,calc").get, APPS)
        self.assertEqual([a["id"] for a in h.order_apps(APPS, p)], ["notes", "calc", "gps"])   # pinned, then A-Z
        self.assertEqual([a.get("pin") for a in h.order_apps(APPS, p)], [True, None, None])
        p["order"] = "recent"
        self.assertEqual([a["id"] for a in h.order_apps(APPS, p)], ["notes", "gps", "calc"])   # pinned, then recent
        p["pins"] = []
        self.assertEqual([a["id"] for a in h.order_apps(APPS, p)], ["gps", "notes", "calc"])

    def test_action_choices(self):
        self.assertEqual(h.action_choices(APPS), ["hotspot", "tailscale", "app:calc", "app:gps", "app:notes", "none"])
        self.assertEqual(h.stat_text("uptime", 3 * 3600 + 12 * 60 + 5), "3h 12m")
        self.assertEqual((h.stat_text("uptime", 59 * 60), h.stat_text("uptime", 2 * 86400 + 3600)), ("59m", "2d 1h"))
        self.assertEqual((h.stat_text("mem", 412), h.stat_text("load", 0.4), h.stat_text("cpu", None)),
                         ("412 MB", "0.40", h.NA))

    def test_cyd_stats(self):
        """Task 10: the CYD's own stats are choices, parse, and render from the HUD; "no value" is NA."""
        for k in ("cyd_link", "cyd_fps", "cyd_up"):
            self.assertIn(k, h.STATS)
            self.assertIn(k, h.STAT_NAMES)
            self.assertEqual(h.stat_text(k, None), h.NA)
        self.assertEqual(h.parse_list("cyd_link,cyd_fps,cyd_up,cpu", h.STATS, 3), ["cyd_link", "cyd_fps", "cyd_up"])
        self.assertEqual((h.stat_text("cyd_link", "Grove 2.5M"), h.stat_text("cyd_fps", 24.4), h.stat_text("cyd_up", 3 * 3600 + 720)),
                         ("Grove 2.5M", "24", "3h 12m"))
        self.assertEqual(h.STAT_INFO["cyd_fps"][3:6], ("cyd_fps", 0, 30))

    @unittest.skipUnless(CAN_DRAW, "needs Pillow and the DejaVu fonts")
    def test_cyd_stats_draw(self):
        s = h.HomeSource()
        s.stats = ["cyd_link", "cyd_fps", "cyd_up"]
        for hud in ({"cyd_link": "USB", "cyd_fps": 20.0, "cyd_up": 600}, {}):
            s.hud = hud
            self.assertTrue(s.read())

    def test_mem_levels(self):
        self.assertEqual([h.warn_level({"mem_mb": v})["mem"] for v in (151, 149, 80, 79)], ["ok", "amber", "amber", "red"])


@unittest.skipUnless(hasattr(__import__("socket"), "AF_UNIX") and os.name == "posix", "a Unix socket")
class Ctl(unittest.TestCase):
    """The jumpboxd ctl client: one line in, OK / ERR out; a missing socket says JumpBox isn't running."""

    def serve(self, reply):
        import socket
        import threading
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path, got = os.path.join(d, "ctl"), []
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(path)
        srv.listen(1)
        self.addCleanup(srv.close)

        def run():
            c, _ = srv.accept()
            with c:
                got.append(c.makefile().readline())
                if reply is not None:
                    c.sendall(reply)
        t = threading.Thread(target=run, daemon=True)
        t.start()
        return path, got, t

    def test_ok_and_err(self):
        for reply, want in ((b"OK ap=1 routing=0\n", (True, "ap=1 routing=0")), (b"OK\n", (True, "")),
                            (b"ERR no hotspot password: set psk first\n", (False, "no hotspot password: set psk first")),
                            (b"", (False, "JumpBox didn't answer"))):
            path, got, t = self.serve(reply)
            self.assertEqual(h.ctl("ap on", path), want, reply)
            t.join(2)
            self.assertEqual(got, ["ap on\n"])

    def test_missing_and_silent(self):
        self.assertEqual(h.ctl("ts up", os.path.join(tempfile.gettempdir(), "no-such-ctl-sock")),
                         (False, "JumpBox isn't running"))
        path, got, t = self.serve(None)   # takes the line, never answers
        t0 = time.monotonic()
        self.assertEqual(h.ctl("ts down", path, timeout=0.3), (False, "JumpBox didn't answer"))
        self.assertLess(time.monotonic() - t0, 2)


@unittest.skipUnless(CAN_DRAW, "needs Pillow and the DejaVu fonts")
class HomeRev3(unittest.TestCase):
    HUD = dict(PartialRedraw.HUD, hotspot=False, tailscale="Stopped")

    def home(self, **hud):
        s = h.HomeSource()
        s.installed = APPS
        s.actions = ["hotspot", "tailscale", "app:gps", "none"]
        s.hud = dict(self.HUD, **hud)
        s.warn = h.warn_level(s.hud)
        return s

    def test_buttons_raised_information_flat(self):
        out = self.home().read()
        stat, button = region(out, 0, h.STAT_Y, 320, h.STAT_H + h.NET_H), region(out, 0, h.ACT_Y, 240, h.ACT_H)
        self.assertNotIn(PANEL565, stat)   # no panel behind the stats or the network line
        self.assertIn(PANEL565, button)
        acc = h.ACCENT[0] >> 3 << 11 | h.ACCENT[1] >> 2 << 5 | h.ACCENT[2] >> 3
        for i in range(3):   # each action's accent bar along its bottom; the empty 4th slot: nothing
            self.assertEqual(set(region(out, 80 * i + 20, h.ACT_Y + h.ACT_H - 6, 40, 2)), {acc}, i)
        self.assertEqual(set(region(out, 240, h.ACT_Y, 80, h.ACT_H)), {BG565})

    def test_toggle_on_off_and_down_differ(self):
        box = (0, h.ACT_Y, 80, h.ACT_H)
        off, on, down = (region(self.home(hotspot=v).read(), *box) for v in (False, True, None))
        self.assertNotEqual(off, on)
        self.assertNotEqual(off, down)
        acc = h.ACCENT[0] >> 3 << 11 | h.ACCENT[1] >> 2 << 5 | h.ACCENT[2] >> 3
        self.assertGreater(on.count(acc), len(on) // 2)   # lit: an accent fill
        self.assertNotIn(acc, down)   # jumpboxd not there: dim, no accent bar
        s = self.home()
        s.busy = ("hotspot",)
        self.assertNotEqual(region(s.read(), *box), off)   # "…" while its command runs

    def test_confirm_drawn_over_home(self):
        s = self.home()
        a = s.read()
        s.confirm = h.ASK["tailscale"]
        self.assertEqual(set(s.layout()), {"no", "yes"})
        b = s.read()
        self.assertNotEqual(region(a, 0, 100, 320, 140), region(b, 0, 100, 320, 140))
        self.assertEqual(region(a, 0, 0, 320, 45), region(b, 0, 0, 320, 45))

    def test_customise_home_draws(self):
        s = self.home()
        s.view = "custom"
        out = s.read()
        for k, r in h.custom_layout().items():
            self.assertGreater(len(set(region(out, *r))), 2, k)
        s.stats = ["load", "uptime", "none"]
        self.assertNotEqual(region(s.read(), 0, 0, 160, 47), region(out, 0, 0, 160, 47))

    def test_grid_pin_mark(self):
        s = h.HomeSource()
        s.view, s.apps = "grid", [dict(APPS[0])]
        plain = region(s.read(), 0, 0, 16, 24)
        s.apps = [dict(APPS[0], pin=True)]
        self.assertNotEqual(region(s.read(), 0, 0, 16, 24), plain)


if __name__ == "__main__":
    unittest.main()
