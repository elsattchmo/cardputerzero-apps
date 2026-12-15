"""cydbig: theme and cairo drawing primitives."""
import os
import struct
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "host"))
import cydbig as b  # noqa: E402


def px(surf, x, y):
    surf.flush()
    d, s = surf.get_data(), surf.get_stride()
    v = struct.unpack_from("<H", d, y * s + x * 2)[0]
    return ((v >> 11) << 3, ((v >> 5) & 63) << 2, (v & 31) << 3)


def near(a, b_):
    return all(abs(i - j) <= 8 for i, j in zip(a, b_))


def surface(w, h):
    s = b.cairo.ImageSurface(b.cairo.FORMAT_RGB16_565, w, h)
    c = b.cairo.Context(s)
    c.set_source_rgb(*[v / 255 for v in b.THEME["bg"]])
    c.paint()
    return s, c


@unittest.skipUnless(b.available(), "pycairo missing")
class Big(unittest.TestCase):
    def test_card_and_text_pixels(self):
        s, c = surface(100, 60)
        b.card(c, 10, 10, 80, 40)
        self.assertTrue(near(px(s, 50, 30), b.THEME["panel"]))
        self.assertTrue(near(px(s, 50, 10), b.THEME["edge"]))
        self.assertGreater(b.text(c, 20, 30, "Hi", 12), 0)

    def test_temp_colour_thresholds(self):
        for v, want in ((59, "accent"), (60, "amber"), (74.9, "amber"), (75, "red"), (None, "dim")):
            self.assertEqual(b.temp_colour(v), want)

    def test_ring_draws_track_and_arc(self):
        s, c = surface(100, 100)
        b.ring(c, 50, 50, 30, 0.5, "green")
        self.assertTrue(near(px(s, 80, 50), b.THEME["green"]))
        self.assertTrue(near(px(s, 20, 50), b.THEME["edge"]))

    def test_spark_needs_two_points(self):
        s, c = surface(100, 60)
        before = bytes(s.get_data())
        b.spark(c, 0, 0, 100, 60, [5.0])
        self.assertEqual(bytes(s.get_data()), before)
        b.spark(c, 0, 0, 100, 60, [1.0, 5.0, 2.0])
        self.assertNotEqual(bytes(s.get_data()), before)

    def test_spark_breaks_at_a_gap(self):
        s, c = surface(100, 60)
        b.spark(c, 0, 0, 100, 60, [50, 50, None, None, 50, 50], vmax=100)
        self.assertTrue(near(px(s, 10, 30), b.THEME["accent"]))
        self.assertEqual(px(s, 50, 30), px(s, 50, 5))   # no line across the gap

    def test_bars_draw(self):
        s, c = surface(100, 60)
        before = bytes(s.get_data())
        b.bars(c, 0, 0, 100, 60, [([1, 2, 3], "accent"), ([3, 2, 1], "amber")])
        self.assertNotEqual(bytes(s.get_data()), before)

    def test_surface_to_565_size(self):
        s = b.cairo.ImageSurface(b.cairo.FORMAT_RGB16_565, 800, 480)
        c = b.cairo.Context(s)
        c.set_source_rgb(1, 0, 0)
        c.paint()
        out = b.surface_to_565(s)
        self.assertEqual(len(out), 768000)
        self.assertEqual(out[:4], b"\x00\xf8\x00\xf8")

    def test_surface_to_565_strips_stride_padding(self):
        s = b.cairo.ImageSurface(b.cairo.FORMAT_RGB16_565, 3, 2)
        self.assertGreater(s.get_stride(), 6)
        self.assertEqual(len(b.surface_to_565(s)), 12)


def fake_hud(**kw):
    hud = {"battery": 76, "charging": False, "mem_mb": 512, "mem_pct": 40, "cpu_pct": 23, "temp_c": 48,
           "load": 0.4, "uptime_s": 7200, "ssid": "Field", "signal_dbm": -60, "tailscale": "Running",
           "ts_addr": "100.64.0.1", "hotspot": True, "eth": "", "clients": 2, "profiles": "10,20", "uplink": "wlan0"}
    hud.update(kw)
    return hud


def boxes(lay):
    for k, v in lay.items():
        if isinstance(v, tuple):
            yield k, (v[0] if k.startswith("cell") else v)


@unittest.skipUnless(b.available(), "pycairo missing")
class Screens(unittest.TestCase):
    def setUp(self):
        self.wall = b._clock
        b._clock = lambda: time.localtime(1765540000)

    def tearDown(self):
        b._clock = self.wall

    def test_home_layout_keys_and_boxes(self):
        lay = b.BigSource().layout()
        for k in ("rail_home", "rail_apps", "rail_net", "rail_tools", "rail_settings", "clock", "net", "act0"):
            self.assertIn(k, lay)
        x, y, w, h = lay["act0"]
        self.assertTrue(508 <= x and x + w <= 792)
        for k, (x, y, w, h) in boxes(lay):
            self.assertTrue(x >= 0 and y >= 0 and x + w <= 800 and y + h <= 480, k)

    def test_grid_pages(self):
        s = b.BigSource()
        s.view, s.apps = "grid", [{"id": str(i), "name": "App %d" % i, "icon": ""} for i in range(4)]
        lay = s.layout()
        self.assertEqual(sorted(k for k in lay if k.startswith("cell")), ["cell%d" % i for i in range(4)])
        self.assertNotIn("next", lay)
        self.assertEqual(lay["pages"], 1)
        s.apps = [{"id": str(i), "name": "App %d" % i, "icon": ""} for i in range(16)]
        lay = s.layout()
        self.assertEqual(len([k for k in lay if k.startswith("cell")]), 15)
        self.assertIn("next", lay)
        s.page = 1
        lay = s.layout()
        self.assertEqual([k for k in lay if k.startswith("cell")], ["cell0"])
        self.assertEqual(lay["cell0"][1], 15)
        for k, (x, y, w, h) in boxes(lay):
            if k.startswith("rail"):
                continue
            self.assertTrue(x >= 84 and x + w <= 792 and y + h <= 480, k)

    def test_home_draws_without_jumpbox(self):
        s = b.BigSource()
        s.hud = fake_hud(hotspot=None, clients=None, profiles=None, uplink=None)
        self.assertEqual(len(s.read()), 768000)

    def test_every_view_draws(self):
        s = b.BigSource()
        s.hud, s.addrs, s.rates = fake_hud(), {"wlan0": ["192.0.2.20 255.255.255.0"]}, {"wlan0": (1500.0, 200.0)}
        s.apps = [{"id": "a", "name": "A", "icon": ""}]
        for v in ("home", "grid", "net", "tools", "custom", "detail", "app"):
            s.view = v
            self.assertEqual(len(s.read()), 768000, v)
        s.view, s.confirm = "home", "Turn the hotspot off? Devices on it lose their link."
        self.assertEqual(set(s.layout()), {"yes", "no"})
        self.assertEqual(len(s.read()), 768000)

    def test_tools_and_settings_boxes_fit(self):
        s = b.BigSource()
        for v in ("tools", "custom"):
            s.view = v
            for k, (x, y, w, h) in boxes(s.layout()):
                self.assertTrue(x >= 0 and y >= 56 * (not k.startswith("rail")) and x + w <= 800 and y + h <= 480, k)
        s.view = "tools"
        self.assertIn("tool_ble", s.layout())
        s.view = "custom"
        self.assertNotIn("wifi_radio", s.layout())
        s.advanced, s.section = True, "Device"
        self.assertTrue({"wifi_radio", "bt_radio"} <= set(s.layout()))
        for section in ["Quick", *b.SECTIONS]:
            layout = b.custom_layout(section, section != "Quick", True, True)
            for k, (x, y, w, h) in layout.items():
                self.assertTrue(72 <= x and 56 <= y and x+w <= 800 and y+h <= 480, k)
                for other, (u, v, a, c) in layout.items():
                    if k != other:
                        self.assertTrue(x+w <= u or y+h <= v or u+a <= x or v+c <= y, (k, other))

    def test_bluetooth_page_draws_each_state(self):
        s = b.BigSource()
        s.view = "ble"
        devs = [{"mac": "00:11:22:33:44:%02x" % i, "addr_type": "public", "rssi": -40 - i, "company": i or None,
                 "name": "dev %d" % i if i % 2 else ""} for i in range(14)]
        frames = []
        for r in (None, "Bluetooth is off or a scan is already running", [], devs[:3], devs):
            s.ble = r
            frames.append(s.read())
            self.assertEqual(len(frames[-1]), 768000, r)
        self.assertEqual(len(set(frames)), 5)   # each state looks different
        s.ble = list(devs)   # the same devices again: nothing redrawn
        self.assertIs(s.read(), frames[-1])

    def test_unchanged_app_frame_costs_nothing(self):
        s = b.BigSource()
        s.view = "app"
        one = s.read()
        self.assertTrue(s.read() is one)   # HomeSource gives a new object with the same bytes: not converted again

    def test_back_to_the_app_first_on_home(self):
        s = b.BigSource()
        s.actions = ["hotspot", "tailscale", "none", "none"]
        s.back_app = "Notes"
        lay = s.layout()
        self.assertEqual((lay["back"], lay["act0"]), (b.ACT_BOX[0], b.ACT_BOX[1]))
        self.assertEqual(len(s.read()), 768000)

    def test_pinned_apps_fill_free_quick_slots(self):
        s = b.BigSource()
        s.actions, s.pins = ["hotspot", "none", "app:a", "none"], ["a", "x", "y", "z"]
        self.assertEqual(s.quick, ["hotspot", "app:x", "app:a", "app:y"])
        self.assertEqual(s.layout()["act3"], b.ACT_BOX[3])

    def test_read_redraws_only_the_clock(self):
        s = b.BigSource()
        s.hud = fake_hud()
        one = s.read()
        b._clock = lambda: time.localtime(1765540000 + 60)
        two = s.read()
        x, y, w, h = s.layout()["clock"]
        diff = [i // 2 for i in range(0, len(one), 2) if one[i:i + 2] != two[i:i + 2]]
        self.assertTrue(diff)
        for p in diff:
            self.assertTrue(x <= p % 800 < x + w and y <= p // 800 < y + h, (p % 800, p // 800))

    def test_temperature_uses_threshold_colour(self):
        s = b.BigSource()
        s.hud = fake_hud(temp_c=80)
        out = s.read()
        cx, cy, r = b.TEMP_RING
        v = struct.unpack_from("<H", out, 2 * ((cy - r) * 800 + cx))[0]
        self.assertTrue(near(((v >> 11) << 3, ((v >> 5) & 63) << 2, (v & 31) << 3), b.THEME["red"]))


if __name__ == "__main__":
    unittest.main()
