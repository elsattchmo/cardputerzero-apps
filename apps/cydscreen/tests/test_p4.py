"""The ESP32-P4 board (GUITION JC4880P443, "CYD XL") as a cydscreen device: CAPS, an 800x480 screen, big packets,
its USB identity. The board's firmware is modelled by FakeP4, a FakeCYD that answers CAPS."""
import os
import random
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
import zlib
import ctypes
import socket

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "host"))
sys.path.insert(0, os.path.dirname(__file__))
import cydscreen as cz                                       # noqa: E402
from test_cydscreen import FakeCYD, FakePort, Source, frame  # noqa: E402

P4_FEATURES = ("zlib", "sleep", "ota", "no_bar", "stretch", "zoom", "wifi_link", "scan", "touch_mode", "keep_off",
               "diag", "bar", "jpeg_hw", "multitouch", "audio_out", "audio_in", "camera")   # no monitor yet (C6 work)


def caps_payload(features=P4_FEATURES, max_payload=0xFFFF, max_rect=800 * 480, queue=4 << 20, bar_h=50, name=b"JC4880P443"):
    bits = sum(1 << cz.CAPS_FEATURES.index(f) for f in features)
    return struct.pack("<BBIIIBBI", 1, 16, max_payload, max_rect, queue, 5, bar_h, bits) + name.ljust(16, b"\0")


def vnc_state(state=0, why=0, w=0, h=0, port=0, flags=0, host=b"", name=b"", reason=b""):
    """A VNC_STATE payload (firmware 1.2.0, CAPS "vnc")."""
    return (struct.pack("<BBHHHB", state, why, w, h, port, flags) + bytes([len(host)]) + host + bytes([len(name)]) +
            name + bytes([len(reason)]) + reason)


def vnc_result(ip, port, name, host):
    return bytes(ip) + struct.pack("<H", port) + bytes([len(name)]) + name + bytes([len(host)]) + host


class FakeP4(FakeCYD):
    W, H, BAR_Y, BAR_ON_Y = 800, 480, 430, 430
    MAX_RECT = 800 * 480

    def __init__(self, **kw):
        kw.setdefault("fw", "1.0.0")
        super().__init__(**kw)
        self.parser = cz.Parser(0xFFFF)   # its receive limit (CAPS max_payload), not the CYD's 26000
        self.big = 0   # packets over the CYD's 26000-byte payload limit
        self.features = P4_FEATURES   # its CAPS feature bits
        self.raws = []   # (y, h, payload bytes) of each RAWRECT
        self.bulk = self.nocrc = False   # bytes came over the bulk interface; its session is without CRC (1.0.9)
        self.hellos = []   # (over bulk, HELLO payload)
        self.radios = []   # RADIO payloads (firmware 1.1.0, CAPS "radio")
        self.ble = []      # BLE_RESULT payloads a BLE_SCAN sends (1.1.2, CAPS "ble_scan")
        self.c6 = 2        # RADIO_INFO's c6_state while a radio is on: 2 ready, 3 failed
        self.modes = []    # SD_MODE payloads (firmware 1.1.11, CAPS "sd"); its card: 32 GB FAT32, 10 GB free
        self.vnc_state = vnc_state()   # firmware 1.2.0, CAPS "vnc": VNC_GET's reply (idle, no last source)
        self.vnc_results = []          # VNC_RESULT payloads a VNC_SCAN sends
        self.vnc_starts, self.vnc_keys, self.vnc_scans = [], [], []   # VNC_START payloads; (keysym, down); scan ms
        self.vnc_last = (b"", 0)       # the last source (host, port): what an empty VNC_START resumes
        self.vnc_listens = []          # VNC_LISTEN values (CAPS "vnc_listen"); its devices allowed always; answers
        self.vnc_allowed, self.vnc_answers, self.vnc_approves = [b"10.0.0.9|Laptop", b"10.0.0.7|<b>Phone\x07"], [], []

    def receive(self, data, bulk=False):
        self.bulk = bulk
        super().receive(data)

    def reply(self, t, s, p=b""):
        self.out.append((self.baud, cz.pack(t, s, p, not (self.bulk and self.nocrc))))

    def handle(self, t, s, p):
        if len(p) > cz.MAX_PAYLOAD:
            self.big += 1
        if t == cz.HELLO:
            self.hellos.append((self.bulk, p))
            self.nocrc = False
            super().handle(t, s, p)   # HELLO_ACK, then flag the CAPS bit in its panel byte
            b, frame_ = self.out[-1]
            body = bytearray(cz.Parser().feed(frame_)[0][2])
            body[7] |= cz.PANEL_HAS_CAPS
            # firmware 1.0.9: a bulk HELLO with HELLO_NO_CRC to a board with the bit: no CRC from here, its reply too
            self.nocrc = self.bulk and "no_crc" in self.features and len(p) > 4 and bool(p[4] & cz.HELLO_NO_CRC)
            self.parser.crc = not self.nocrc
            self.out[-1] = (b, cz.pack(cz.HELLO_ACK, s, bytes(body), not self.nocrc))
        elif t == cz.CAPS:
            self.reply(cz.CAPS_R, s, caps_payload(self.features))
        elif t == cz.RAWRECT:   # firmware 1.0.4: the pixels as they are
            x, y, w, h = struct.unpack_from("<4H", p)
            assert len(p) == 8 + 2 * w * h and x + w <= self.W and y + h <= self.H
            self.raws.append((y, h, len(p)))
            for r in range(h):
                o = 2 * ((y + r) * self.W + x)
                self.canvas[o:o + 2 * w] = p[8 + 2 * w * r:8 + 2 * w * (r + 1)]
            self.reply(cz.ACK, s)
        elif t == cz.RADIO and "radio" in self.features:
            self.radios.append(tuple(p))
            self.reply(cz.ACK, s)
        elif t == cz.RADIO_GET and "radio" in self.features:   # its saved switches (both on at first), the C6's state
            on = self.radios[-1] if self.radios else (1, 1)
            self.reply(cz.RADIO_INFO, s, bytes([on[0], on[1], self.c6 if any(on) else 0]) + b"2.13.1")
        elif t == cz.SD_GET and "sd" in self.features:
            self.reply(cz.SD_INFO, s, self.sd_info())
        elif t == cz.SD_MODE and "sd" in self.features:   # ACK, then SD_INFO unasked when it changes
            was = self.sd_info()
            self.modes.append(p[0])
            self.reply(cz.ACK, s)
            if self.sd_info() != was:
                self.reply(cz.SD_INFO, 0x7E, self.sd_info())   # unasked: the board's own seq
        elif cz.VNC_START <= t <= cz.VNC_GET and "vnc" in self.features:
            self.vnc(t, s, p)
        elif cz.VNC_LISTEN <= t <= cz.VNC_APPROVE and "vnc_listen" in self.features:
            self.listen(t, s, p)
        elif t == cz.BLE_SCAN and "ble_scan" in self.features:   # NAK RANGE with Bluetooth off; ACK, devices, DONE
            if self.radios and not self.radios[-1][1]:
                return self.reply(cz.NAK, s, b"\x02")
            self.reply(cz.ACK, s)
            for d in self.ble:
                self.reply(cz.BLE_RESULT, 0, d)
            self.reply(cz.BLE_DONE, 0, struct.pack("<H", len(self.ble)))
        else:
            super().handle(t, s, p)


    def vnc(self, t, s, p):
        """As the firmware: START -> ACK, connecting, on (800x480, "Fake PC"), NAK RANGE while busy or with nothing to
        resume; STOP -> ACK, idle (why stopped); SCAN -> ACK, results, DONE; KEY ACKed while on, else NAK RANGE."""
        busy = self.vnc_state[0] in (1, 2, 4)
        if t == cz.VNC_START:
            host = p[1:1 + p[0]] or self.vnc_last[0]
            port = struct.unpack_from("<H", p, 1 + p[0])[0] or self.vnc_last[1]
            if busy or not host:
                return self.reply(cz.NAK, s, b"\x02")
            self.vnc_starts.append(p)
            self.vnc_last = (host, port)
            self.reply(cz.ACK, s)
            self.vnc_push(vnc_state(1, host=host, port=port))
            self.vnc_push(vnc_state(2, w=800, h=480, port=port, host=host, name=b"Fake PC"))
        elif t == cz.VNC_STOP:
            self.reply(cz.ACK, s)
            if busy:
                self.vnc_push(vnc_state(0, 11, port=self.vnc_last[1], host=self.vnc_last[0], name=b"Fake PC"))
        elif t == cz.VNC_SCAN:
            self.vnc_scans.append(struct.unpack("<H", p)[0])
            self.reply(cz.ACK, s)
            for r in self.vnc_results:
                self.reply(cz.VNC_RESULT, 0, r)
            self.reply(cz.VNC_DONE, 0, struct.pack("<H", len(self.vnc_results)))
        elif t == cz.VNC_KEY:
            if self.vnc_state[0] != 2:
                return self.reply(cz.NAK, s, b"\x02")
            sym, down = struct.unpack("<IB", p)
            self.vnc_keys.append((sym, down))
            self.reply(cz.ACK, s)
        else:   # VNC_GET
            self.reply(cz.VNC_STATE, s, self.vnc_state)

    def listen(self, t, s, p):
        """Accept casts as the firmware: LISTEN ACKed; ALLOWED lists (forget one, all: NAK RANGE for a bad index);
        APPROVE NAK RANGE unless asking, else the cast goes on (2 always: the device remembered)."""
        if t == cz.VNC_LISTEN:
            self.vnc_listens.append(p[0])
            return self.reply(cz.ACK, s)
        if t == cz.VNC_ALLOWED:
            if p[0] == 1 and p[1] >= len(self.vnc_allowed):
                return self.reply(cz.NAK, s, b"\x02")
            if p[0] == 1:
                del self.vnc_allowed[p[1]]
            elif p[0] == 2:
                self.vnc_allowed = []
            return self.reply(cz.VNC_ALLOWED_R, s, bytes([len(self.vnc_allowed)]) +
                              b"".join(bytes([len(e)]) + e for e in self.vnc_allowed))
        if self.vnc_state[0] != 4:
            return self.reply(cz.NAK, s, b"\x02")
        self.vnc_answers.append(p[0])
        self.vnc_approves.append(bytes(p))
        self.reply(cz.ACK, s)
        st = self.vnc_state
        host, name = st[10:10 + st[9]], st[11 + st[9]:11 + st[9] + st[10 + st[9]]]
        if p[0] == 2:
            self.vnc_allowed.append(host + b"|" + name)
        self.vnc_push(vnc_state(2, w=800, h=480, flags=2, host=host, name=name) if p[0] else
                      vnc_state(0, 13, flags=2, host=host, name=name))

    def vnc_push(self, state):   # unasked, as on every change: the board's own seq
        self.vnc_state = state
        self.seq = (self.seq + 1) & 0xFF
        self.reply(cz.VNC_STATE, self.seq, state)

    def sd_info(self):
        m = self.modes[-1] if self.modes else 0
        if m == 2:
            return struct.pack("<BBQQ", 4, 0, 0, 0)
        return struct.pack("<BBQQ", 2 if m else 1, 3, 32 * 10 ** 9, 0 if m else 10 * 10 ** 9)


RADIO_FEATURES = P4_FEATURES + ("radio", "ble_scan")   # firmware 1.1.2
BLE = [bytes.fromhex("a1b2c3d4e5f6") + struct.pack("<BbHB", 1, -70, 0xFFFF, 0),
       bytes.fromhex("001122334455") + struct.pack("<BbHB", 0, -48, 0x004C, 5) + b"phone"]


def link_to(dev):
    link = cz.Link(FakePort(dev))
    info, _ = cz.handshake(link, first_wait=1.0)
    return link, info


class Caps(unittest.TestCase):
    def test_p4_reports_its_screen_limits_and_features(self):
        dev = FakeP4()
        _, info = link_to(dev)
        self.assertEqual((info["w"], info["h"]), (800, 480))
        caps = info["caps"]
        self.assertEqual((caps["board"], caps["name"], caps["max_payload"], caps["bar_h"]), ("p4", "JC4880P443", 0xFFFF, 50))
        self.assertEqual(info["panel"], "JC4880P443")
        self.assertIn(cz.CAPS, dev.log)

    def test_features_come_from_caps_not_the_version(self):
        _, info = link_to(FakeP4())
        for f in ("zlib", "bar", "diag", "scan", "camera"):
            self.assertTrue(cz.supports(info, f), f)
        self.assertFalse(cz.supports(info, "monitor"))   # its version "1.0.0" is past 0.10, but CAPS says no

    def test_a_cyd_is_never_asked_for_caps(self):
        dev = FakeCYD(fw="0.15.10")
        _, info = link_to(dev)
        self.assertNotIn("caps", info)
        self.assertNotIn(cz.CAPS, dev.log)
        self.assertTrue(cz.supports(info, "monitor"))    # by version, as before
        self.assertFalse(cz.supports(FakeCYD and {"fw": "0.9.0"}, "monitor"))

    def test_a_claimed_payload_over_the_u16_length_is_clamped(self):
        self.assertEqual(cz.parse_caps(caps_payload(max_payload=1 << 20))["max_payload"], 0xFFFF)

    def test_bad_caps_reply_is_a_link_error(self):
        with self.assertRaises(cz.LinkError):
            cz.parse_caps(b"\x01\x10")

    def test_key_bar_height_comes_from_caps(self):
        dev = FakeP4()
        link, info = link_to(dev)
        cz.set_bar(link, info, True)
        self.assertEqual(info["bar_y"], 430)
        cz.set_bar(link, info, False)
        self.assertEqual(info["bar_y"], 480)


class Picture800(unittest.TestCase):
    def mirror(self, dev, src, **kw):
        link, info = link_to(dev)
        info["bar_y"] = info["h"]   # the whole screen is picture
        return cz.Mirror(link, src, info, status=False, follow_backlight=False, codec="zlib", **kw)

    def test_whole_800x480_picture_arrives_exactly(self):
        dev = FakeP4()
        pic = frame(800, 480, seed=3)
        m = self.mirror(dev, Source([pic], 800, 480))
        m.send_frame(None, pic); m.flush()
        self.assertEqual(bytes(dev.canvas), pic)

    def test_rectangles_use_the_boards_size_not_320x40(self):
        dev = FakeP4()
        black, pic = bytes(2 * 800 * 480), frame(800, 480, seed=5)
        m = self.mirror(dev, Source([black], 800, 480))
        self.assertGreater(m.rect_rows, 40)
        m.send_frame(None, black); m.flush()
        m.send_frame(black, pic); m.flush()
        self.assertEqual(bytes(dev.canvas), frame(800, 480, seed=5))

    def test_packets_over_26000_bytes_go_to_the_board(self):
        dev = FakeP4()
        rnd = random.Random(1)
        noisy = bytes(rnd.randrange(256) for _ in range(2 * 800 * 480))   # zlib can't shrink it
        m = self.mirror(dev, Source([noisy], 800, 480))
        m.send_frame(None, noisy); m.flush()
        self.assertEqual(bytes(dev.canvas), noisy)
        self.assertGreater(dev.big, 0)

    def test_a_cyd_still_gets_small_packets(self):
        dev = FakeCYD(fw="0.15.10")
        rnd = random.Random(2)
        noisy = bytes(rnd.randrange(256) for _ in range(2 * 320 * 192))
        link, info = link_to(dev)
        info["bar_y"] = 192
        m = cz.Mirror(link, Source([noisy], 320, 192), info, status=False, follow_backlight=False, codec="zlib")
        self.assertEqual(m.rect_rows, 40)
        m.send_frame(None, noisy); m.flush()
        self.assertEqual(bytes(dev.canvas[:2 * 320 * 192]), noisy)


class UsbIdentity(unittest.TestCase):
    def test_finds_the_cyd_and_the_p4_board_but_not_other_esp32s(self):
        with tempfile.TemporaryDirectory() as root:
            def dev(tty, vid, pid, n):
                d = os.path.join(root, "devices", "usb%d" % n)
                os.makedirs(os.path.join(d, "tty"))
                for k, v in (("idVendor", vid), ("idProduct", pid), ("busnum", "1"), ("devnum", str(n))):
                    with open(os.path.join(d, k), "w") as f:
                        f.write(v + "\n")
                os.makedirs(os.path.join(root, "class", "tty", tty))
                os.symlink(os.path.join(d, "tty"), os.path.join(root, "class", "tty", tty, "device"))
            dev("ttyUSB0", "1a86", "7523", 2)     # a CYD's CH340
            dev("ttyACM0", "303a", "82aa", 3)     # the P4 board
            dev("ttyACM1", "303a", "1001", 4)     # some other ESP32's USB-Serial/JTAG
            found = [p for p, _ in cz.usb_ports(sys_root=root)]
            self.assertEqual(found, ["/dev/ttyACM0", "/dev/ttyUSB0"])

    def test_usb_present_is_false_with_no_port(self):
        # usb_ports is a generator: the Wi-Fi fallback once took bool(<generator>) as "USB is back" every 2 s
        saved = cz.usb_ports
        try:
            cz.usb_ports = lambda *a, **k: (p for p in ())
            self.assertFalse(cz.usb_present())
            cz.usb_ports = lambda *a, **k: (p for p in [("/dev/ttyACM0", "p4")])
            self.assertTrue(cz.usb_present())
        finally:
            cz.usb_ports = saved


if __name__ == "__main__":
    unittest.main()


class Extend800(unittest.TestCase):
    def test_dashboard_fills_the_p4_screen_at_its_size(self):
        d = cz.Dashboard(800, 430)
        if d.Image is None:
            self.skipTest("needs Pillow")
        self.assertAlmostEqual(d.k, 430 / 192)   # height-bound above the key bar; 2.5 without it
        self.assertEqual(cz.Dashboard(800, 480).k, 2.5)
        pix = d.read()
        self.assertEqual(len(pix), 2 * 800 * 430)
        # drawn across the screen, not in its top-left 320x192 corner
        right = [pix[2 * (y * 800 + x):2 * (y * 800 + x) + 2] for y in range(0, 430, 5) for x in range(400, 800, 5)]
        bottom = [pix[2 * (y * 800 + x):2 * (y * 800 + x) + 2] for y in range(200, 430, 5) for x in range(0, 800, 5)]
        bg = struct.pack("<H", (10 >> 3) << 11 | (12 >> 2) << 5 | 16 >> 3)
        self.assertTrue(any(p != bg for p in right))
        self.assertTrue(any(p != bg for p in bottom))

    def test_dashboard_on_a_cyd_is_unchanged(self):
        d = cz.Dashboard()
        if d.Image is None:
            self.skipTest("needs Pillow")
        self.assertEqual((d.w, d.h, d.k), (320, 192, 1.0))


class P4Firmware(unittest.TestCase):
    """Flashing and updating the P4 board: its own chip, offsets, VERSION, and its blank-board USB-Serial/JTAG."""

    def setUp(self):
        import types
        self.types = types
        self.d = tempfile.mkdtemp()
        with open(os.path.join(self.d, "VERSION"), "w") as f:
            f.write("0.15.10\n")   # the CYDs' firmware line
        os.makedirs(os.path.join(self.d, "p4"))
        with open(os.path.join(self.d, "p4", "VERSION"), "w") as f:
            f.write("1.0.0\n")
        for _, n in cz.P4_FLASH_PARTS:
            with open(os.path.join(self.d, "p4", n), "wb") as f:
                f.write(b"\x02" * 64)
        self.cfg = cz.Settings(os.path.join(self.d, "settings.conf"))
        self.lines = []
        self.saved = (cz.battery, cz.usb_ports, cz.Serial, cz.shutil.which)
        cz.battery = lambda: (80, False, 300)
        cz.shutil.which = lambda t: "/usr/bin/" + t

    def tearDown(self):
        cz.battery, cz.usb_ports, cz.Serial, cz.shutil.which = self.saved

    def test_board_and_version_come_from_caps(self):
        _, info = link_to(FakeP4())
        self.assertEqual(cz.board_for("auto", info["panel"], info), "p4")
        self.assertEqual(cz.bundled_version(self.d, "p4"), "1.0.0")
        self.assertEqual(cz.bundled_version(self.d, "cyd2usb"), "0.15.10")

    def test_a_blank_board_is_flashed_on_its_usb_jtag_as_an_esp32p4(self):
        self.cfg.values["board"] = "p4"
        cz.usb_ports = lambda vids=cz.CYD_VIDS: [("/dev/ttyACM1", "jtag")] if vids == cz.P4_JTAG_IDS else []

        def no_port(p):
            raise OSError("nothing")
        cz.Serial = no_port
        ran = []
        rc = cz.update_firmware(self.cfg, fw_dir=self.d, out=self.lines.append,
                                run=lambda a, **k: ran.append(a) or self.types.SimpleNamespace(returncode=0, stdout="", stderr=""))
        self.assertEqual(rc, 0, self.lines)
        args = ran[0]
        self.assertEqual(args[args.index("--chip") + 1], "esp32p4")
        self.assertEqual(args[args.index("--port") + 1], "/dev/ttyACM1")
        self.assertIn("0x2000", args)
        self.assertEqual(args[-1], os.path.join(self.d, "p4", "firmware.bin"))
        self.assertIn("1.0.0", self.lines[-1])

    def test_a_linked_board_updates_over_its_link_with_its_own_image(self):
        dev = FakeP4(fw="0.9.0")
        cz.usb_ports = lambda vids=cz.CYD_VIDS: [("/dev/ttyACM0", "p4")]
        cz.Serial = lambda p: FakePort(dev)
        sent = []
        old, cz.ota = cz.ota, lambda link, image: sent.append(image)
        try:
            self.assertEqual(cz.update_firmware(self.cfg, fw_dir=self.d, out=self.lines.append), 0, self.lines)
        finally:
            cz.ota = old
        self.assertEqual(sent, [b"\x02" * 64])   # p4/firmware.bin, not a CYD image
        self.assertIn("bundled 1.0.0 for p4", " ".join(self.lines))


class FitView(unittest.TestCase):
    """VIEW_FIT: the P4 scales our picture both ways; 1:1 on its big screen becomes a fitted zoom."""

    def mirror(self, features, w=320, h=240):
        class P4Fit(FakeP4):
            def handle(self, t, s, p):
                if t == cz.CAPS:
                    return self.reply(cz.CAPS_R, s, caps_payload(features))
                super().handle(t, s, p)
        link, info = link_to(P4Fit())
        return cz.Mirror(link, Source([frame(w, h)], w, h), info, follow_backlight=False, status=False)

    def test_a_small_picture_is_fitted_and_taps_map_back(self):
        m = self.mirror(P4_FEATURES + ("view_fit",))
        m.set_fill(None)   # the Picture setting at 1:1
        self.assertEqual((m.view_h, m.zoom), (240, True))
        # 800 x 430 (key bar on): x2.5 and x1.75 in 1/16 steps, zoom the smaller: 560 x 420, centred
        self.assertEqual(m.fitted(), (1.75, 1.75, 120, 5))
        self.assertEqual(m.screen_to_source(400, 215), (160, 120))
        self.assertEqual(m.source_to_screen(160, 120), (400, 215))
        for x, y in ((0, 0), (319, 239), (17, 200)):
            sx, sy = m.source_to_screen(x, y)
            self.assertEqual(m.screen_to_source(sx, sy), (x, y))

    def test_stretch_fills_both_ways(self):
        m = self.mirror(P4_FEATURES + ("view_fit",))
        m.set_fill("stretch")
        self.assertEqual((m.view_h, m.zoom), (240, False))
        self.assertEqual(m.fitted(), (2.5, 1.75, 0, 5))

    def test_without_view_fit_it_stays_1_to_1(self):
        m = self.mirror(P4_FEATURES)
        m.set_fill(None)
        self.assertEqual(m.view_h, 0)


class RawPixels(unittest.TestCase):
    """RAWRECT (firmware 1.0.4): over the high-speed USB the pixels go as they are, no zlib on cp0's CPU."""

    def mirror(self, features, w=800, h=430, bar=True):
        dev = FakeP4()
        dev.features = features
        link, info = link_to(dev)
        if not bar:
            cz.set_bar(link, info, False)
        pic = frame(w, h, seed=9)
        return dev, cz.Mirror(link, Source([pic], w, h), info, status=False, follow_backlight=False, codec="zlib")

    def test_raw_rect_used_over_usb(self):
        dev, m = self.mirror(P4_FEATURES + ("raw",))
        m.raw = True
        black, pic = bytes(2 * 800 * 430), frame(800, 430, seed=9)
        m.send_frame(None, black); m.flush()
        m.send_frame(black, pic); m.flush()
        self.assertIn(cz.RAWRECT, dev.log)
        self.assertNotIn(cz.ZRECT, dev.log)
        self.assertEqual(cz.crop(bytes(dev.canvas), 800, 0, 0, 800, 430), pic)

    def test_raw_full_frame_is_split_into_bands(self):
        dev, m = self.mirror(P4_FEATURES + ("raw",))
        m.raw = True
        rnd = random.Random(4)
        noisy = bytes(rnd.randrange(256) for _ in range(2 * 800 * 430))   # no FILL anywhere
        m.send_frame(None, noisy); m.flush()
        self.assertTrue(dev.raws)
        self.assertTrue(all(n <= 0xFFFF for _, _, n in dev.raws))
        rows = sorted(r for y, h, _ in dev.raws for r in range(y, y + h))
        self.assertEqual(rows, list(range(430)))
        self.assertEqual(cz.crop(bytes(dev.canvas), 800, 0, 0, 800, 430), noisy)

    def test_raw_bands_are_as_tall_as_the_limit_allows(self):
        """0.25.1: one split into bands of (limit - 8) // (2 * w) rows, no halving; same pixels, each within limit."""
        rnd = random.Random(6)
        noisy = bytes(rnd.randrange(256) for _ in range(2 * 800 * 430))
        for limit, rows in ((8 + 2 * 800 * 7 + 5, 7), (100, 1)):   # 1: a row longer than the limit still goes, alone
            dev, m = self.mirror(P4_FEATURES + ("raw",))
            m.raw, m.limit = True, limit
            m.send_frame(None, noisy); m.flush()
            self.assertEqual([h for _, h, _ in dev.raws], [rows] * (430 // rows) + ([430 % rows] if 430 % rows else []))
            self.assertTrue(all(n <= max(limit, 8 + 2 * 800) for _, _, n in dev.raws))
            self.assertEqual(cz.crop(bytes(dev.canvas), 800, 0, 0, 800, 430), noisy)

    def test_use_raw_rule(self):
        raw = {"caps": {"features": ("raw",)}}
        self.assertTrue(cz.use_raw(raw, "usb"))
        self.assertFalse(cz.use_raw(raw, "wifi"))
        self.assertFalse(cz.use_raw(raw, "grove"))

    def test_no_raw_bit_keeps_zlib(self):
        dev, m = self.mirror(P4_FEATURES + ("view_fit",))   # firmware 1.0.2: no raw bit
        self.assertFalse(m.raw)
        self.assertFalse(cz.use_raw(m.info, "usb"))
        black, pic = bytes(2 * 800 * 430), frame(800, 430, seed=9)
        m.send_frame(None, black); m.flush()
        m.send_frame(black, pic); m.flush()
        self.assertIn(cz.ZRECT, dev.log)
        self.assertNotIn(cz.RAWRECT, dev.log)

    def test_window_is_4_over_usb_to_a_view_fit_board(self):
        p4 = {"caps": {"features": P4_FEATURES + ("view_fit", "raw")}}
        self.assertEqual([cz.picture_window(p4, k) for k in ("grove", "usb", "wifi")], [2, 4, 4])
        cyd = {"fw": "0.15.0", "wifi_profile": False}   # a CYD: as before
        self.assertEqual([cz.picture_window(cyd, k) for k in ("grove", "usb", "wifi")], [2, 2, 4])
        self.assertEqual(cz.picture_window(dict(cyd, wifi_profile=True), "usb"), 1)

    def test_half_video_zooms_2x(self):
        dev, m = self.mirror(P4_FEATURES + ("view_fit", "raw"), bar=False)
        self.assertEqual(m.info["bar_y"], 480)
        m.set_source(Source([frame(400, 240)], 400, 240), half=True)
        self.assertEqual(m.fitted(), (2.0, 2.0, 0, 0))   # the spec's 60 fps path for video and games


class FakeLibusb:
    """libusb-1.0 as UsbBulk calls it through ctypes, with dev (a FakeP4) behind the vendor interface: OUT bytes go to
    dev, its replies come back on IN cut into pieces of piece() bytes (0: a ZLP). fail_out/fail_in: an error code
    for every later transfer that way (the board unplugged)."""

    def __init__(self, dev, piece=None):
        self.dev, self.piece, self.lock, self.pending = dev, piece or (lambda n: n), threading.Lock(), b""
        self.writes, self.fail_out, self.fail_in, self.claimed, self.closed = [], 0, 0, None, False

    def libusb_init(self, ctx):
        return 0

    def libusb_exit(self, ctx):
        pass

    def libusb_open_device_with_vid_pid(self, ctx, vid, pid):
        return 7 if (vid, pid) == (0x303A, 0x82AA) else None

    def libusb_claim_interface(self, h, itf):
        self.claimed = itf
        return 0

    def libusb_release_interface(self, h, itf):
        return 0

    def libusb_close(self, h):
        self.closed = True

    def libusb_error_name(self, r):
        return {-4: b"LIBUSB_ERROR_NO_DEVICE", -7: b"LIBUSB_ERROR_TIMEOUT"}.get(r, b"LIBUSB_ERROR_OTHER")

    def libusb_bulk_transfer(self, h, ep, buf, n, xf, timeout):
        xf.contents.value = 0
        if ep == 0x03:
            if self.fail_out:
                return self.fail_out
            self.writes.append(n)
            with self.lock:
                self.dev.receive(bytes(buf)[:n], bulk=True)
            xf.contents.value = n
            return 0
        if self.fail_in:
            return self.fail_in
        with self.lock:
            self.pending += b"".join(d for _, d in self.dev.out)
            self.dev.out = []
            k = min(n, len(self.pending), self.piece(n))
            data, self.pending = self.pending[:k], self.pending[k:]
        if not data and not self.pending:
            time.sleep(0.005)
            return -7   # LIBUSB_ERROR_TIMEOUT, nothing came
        ctypes.memmove(buf, data, len(data))
        xf.contents.value = len(data)
        return 0


def bulk_p4(features=P4_FEATURES + ("raw", "bulk"), piece=None):
    dev = FakeP4(fw="1.0.5")
    dev.features = features
    return dev, FakeLibusb(dev, piece)


class UsbBulk(unittest.TestCase):
    """Firmware 1.0.5: cydproto over the board's USB vendor bulk interface (CAPS "bulk") instead of its CDC tty."""

    def setUp(self):
        self.saved = cz.load_libusb

    def tearDown(self):
        cz.load_libusb = self.saved

    def service(self):
        svc = cz.Service.__new__(cz.Service)
        svc.cfg = cz.Settings(os.path.join(tempfile.mkdtemp(), "settings.conf"))
        svc.cfg.values["baud"] = ""
        svc.status, svc.keys, svc.top_keys, svc.top, svc.mode, svc.relink_to = {}, None, None, None, None, None
        svc.fb, svc.blank, svc.bulk_why, svc.wifi_ready = None, cz.Blank(), None, False
        svc.ctl = types.SimpleNamespace(drain=lambda why: None)
        svc.set_status = lambda **kw: None
        svc.wifi_unreachable_now = lambda kind, port: None
        svc.on_key = svc.on_touch = svc.on_scan = None
        svc.hello_flags, svc.fit_bar, svc.hook = (lambda: 0), (lambda info: None), None
        return svc

    def run_session(self, svc, dev, times=1):
        """svc.session on a P4 at /dev/ttyACM0 (CDC: a FakePort to dev); the picture's link ends at once. The ports
        the picture went to."""
        ports = []

        class OneShot:
            def configure_stream(self, kind, mode):
                self.transport, self.profile = kind, mode

            def __init__(self, link, src, info, **kw):
                self.link, self.info, self.limit = link, info, 1 << 30
                ports.append(link.port)

            def run(self, hook=None):
                self.link.request(cz.PING, b"", cz.PONG)   # the picture's link works
                raise cz.LinkError("unplugged")
        saved = (cz.Serial, cz.Mirror)
        cz.Serial, cz.Mirror = (lambda p: FakePort(dev)), OneShot
        try:
            for _ in range(times):
                svc.session("/dev/ttyACM0", "usb")
        finally:
            cz.Serial, cz.Mirror = saved
        return ports

    def test_bulk_used_when_caps_say_so(self):
        dev, lib = bulk_p4()
        cz.load_libusb = lambda: lib
        svc, status = self.service(), {}
        svc.set_status = lambda **kw: status.update(kw)
        with self.assertLogs("cydscreen", "INFO") as logs:
            ports = self.run_session(svc, dev)
        self.assertIsInstance(ports[0], cz.UsbBulk)
        self.assertEqual(status["baud"], "bulk")   # 0.25.3: not the CDC's baud
        self.assertEqual(lib.claimed, 2)
        self.assertTrue(lib.closed)   # closed when the session ended
        self.assertIn(cz.PING, dev.log)
        self.assertTrue(any("picture over USB bulk" in l for l in logs.output))

    def test_no_bulk_bit_keeps_cdc(self):
        dev, lib = bulk_p4(P4_FEATURES + ("raw",))   # firmware 1.0.4
        cz.load_libusb = lambda: lib
        ports = self.run_session(self.service(), dev)
        self.assertIsInstance(ports[0], FakePort)
        self.assertIsNone(lib.claimed)

    def test_no_libusb_keeps_cdc(self):
        dev, _ = bulk_p4()

        def missing():
            raise OSError("libusb-1.0 is not installed")
        cz.load_libusb = missing
        with self.assertLogs("cydscreen", "INFO") as logs:
            ports = self.run_session(self.service(), dev, times=2)
        self.assertTrue(all(isinstance(p, FakePort) for p in ports))
        why = [l for l in logs.output if "libusb" in l]
        self.assertEqual(len(why), 1, logs.output)   # once, not at every relink
        self.assertIn("picture over CDC", why[0])

    def test_no_bulk_handshake_keeps_cdc(self):
        dev, lib = bulk_p4()
        lib.fail_out = -4
        cz.load_libusb = lambda: lib
        ports = self.run_session(self.service(), dev)
        self.assertIsInstance(ports[0], FakePort)
        self.assertTrue(lib.closed)

    def test_a_gone_device_fails_the_bulk_handshake_at_once(self):   # 0.25.3: not after 2 s of HELLOs
        dev, lib = bulk_p4()
        lib.fail_out = -4
        t = time.monotonic()
        with self.assertRaisesRegex(cz.LinkGone, "NO_DEVICE"):
            cz.bulk_link(cz.Link(FakePort(dev)), lib=lib)
        self.assertLess(time.monotonic() - t, 0.5)
        self.assertTrue(lib.closed)

    def test_bulk_unplug_raises_linkerror(self):
        dev, lib = bulk_p4()
        link, _ = cz.bulk_link(cz.Link(FakePort(dev)), lib=lib)
        try:
            lib.fail_in = -4   # its replies stop: the reader sees the board go
            with self.assertRaisesRegex(cz.LinkError, "NO_DEVICE"):
                link.request(cz.PING, b"", cz.PONG, timeout=2.0)
            lib.fail_out = -4
            with self.assertRaisesRegex(cz.LinkError, "NO_DEVICE"):
                link.send(cz.PING)
        finally:
            link.port.close()

    def test_bulk_reads_reassemble_packets(self):
        rnd = random.Random(5)
        dev, lib = bulk_p4(piece=lambda n: rnd.choice((0, 1, 3, 17, 511, 512, n)))
        link, info = cz.bulk_link(cz.Link(FakePort(dev)), lib=lib)
        try:
            self.assertEqual(info["caps"]["name"], "JC4880P443")   # CAPS_R came in pieces
            for _ in range(20):
                link.request(cz.PING, b"", cz.PONG)
        finally:
            link.port.close()

    def bulk_hello(self, features, cdc_info=True):
        dev, lib = bulk_p4(features)
        link, info = link_to(dev)
        bl, info = cz.bulk_link(link, lib=lib, info=info if cdc_info else None)
        try:
            for _ in range(3):
                bl.request(cz.PING, b"", cz.PONG)
            bl.request(cz.FILL, struct.pack("<5H", 0, 0, 2, 2, 0xF800))
        finally:
            bl.port.close()
        return dev, bl

    def test_no_crc_bulk_session_when_caps_say_so(self):
        """Firmware 1.0.9 (CAPS "no_crc"): the bulk HELLO asks for no CRC; both ways then carry crc 0."""
        dev, bl = self.bulk_hello(P4_FEATURES + ("raw", "bulk", "no_crc"))
        self.assertEqual([(b, p[4] & cz.HELLO_NO_CRC) for b, p in dev.hellos], [(False, 0), (True, cz.HELLO_NO_CRC)])
        self.assertTrue(dev.nocrc)
        self.assertFalse(bl.crc or bl.parser.crc)
        self.assertEqual(dev.canvas[:2], b"\x00\xf8")

    def test_crc_kept_without_the_caps_bit(self):
        for features, cdc_info in ((P4_FEATURES + ("raw", "bulk"), True), (P4_FEATURES + ("raw", "bulk", "no_crc"), False)):
            dev, bl = self.bulk_hello(features, cdc_info)
            self.assertFalse(any(p[4] & cz.HELLO_NO_CRC for _, p in dev.hellos))
            self.assertTrue(bl.crc and bl.parser.crc and not dev.nocrc)

    def test_writes_of_whole_packets_end_with_a_zlp(self):
        dev, lib = bulk_p4()
        port = cz.UsbBulk.open(lib=lib)
        try:
            port.write(bytes(1024))
            port.write(bytes(1000))
            port.write(bytes(576))   # 9 full-speed packets: a ZLP too (high speed's 512 + 64 ends short anyway)
        finally:
            port.close()
        port.close()   # a second close does nothing
        self.assertEqual(lib.writes, [1024, 0, 1000, 576, 0])

    def test_bench_all_says_which_transport(self):
        dev, lib = bulk_p4()
        cz.load_libusb = lambda: lib
        saved = (cz.usb_ports, cz.Serial)
        cz.usb_ports = lambda vids=None: [("/dev/ttyACM0", "x")]
        cz.Serial = lambda p: FakePort(dev)
        cfg = cz.Settings(os.path.join(tempfile.mkdtemp(), "s.conf"))
        cfg.values["link"] = "usb"
        out = []
        try:
            rc = cz.bench_all(cfg, secs=0.1, source=Source([frame(800, 480, 1)], 800, 480), out=out.append,
                              save=os.path.join(tempfile.mkdtemp(), "bench.txt"))
        finally:
            cz.usb_ports, cz.Serial = saved
        self.assertEqual(rc, 0, out)
        self.assertTrue(out[0].startswith("USB bulk"), out)
        self.assertTrue(lib.closed)


class Radios(unittest.TestCase):
    """P4 firmware 1.1.x (CAPS radio, ble_scan): radio switches, the Wi-Fi fallback in the USB setup, a BLE scan. A CYD
    gets none of it."""

    def setUp(self):
        self.svc = svc = cz.Service.__new__(cz.Service)
        svc.cfg = cz.Settings(os.path.join(tempfile.mkdtemp(), "settings.conf"))
        svc.status, svc.top = {}, None
        svc.cfg.values.update(setup="usb", wifi_ssid="jumpbox", wifi_pass="pw")
        self.saved = cz.usb_ports
        self.addCleanup(setattr, cz, "usb_ports", self.saved)
        cz.usb_ports = lambda vids=None: [("/dev/ttyACM0", "x")]
        self.saved_mounted = cz.sd_drive_mounted

    def linked(self, dev, kind="usb", extra=()):
        """dev linked as Service.session does it (check_radio_board's LinkError included); extra: more CAPS features."""
        if isinstance(dev, FakeP4):
            dev.features, dev.new_fw = RADIO_FEATURES + extra, lambda: False   # no memory profiles: no restart on WIFI_SET
        dev.baud = 115200   # a new link starts at the base rate (as after the board's idle fallback)
        link = cz.Link(FakePort(dev), on_ble=self.svc.on_ble)
        info, _ = cz.handshake(link, first_wait=1.0)
        svc = self.svc
        svc.info, svc.kind, svc.wifi_at, svc.wifi_net = info, kind, 0.0, None
        svc.radio_sent, svc.c6_state, svc.fallback_sent = None, None, False
        svc.check_radio_board(info, kind)
        return types.SimpleNamespace(link=link)

    def joined(self, dev):
        """dev linked over USB, its radio set, joined: the fallback address learned."""
        m = self.linked(dev)
        self.svc.radio_tick(m)
        self.svc.wifi_tick(m, 100.0)
        self.svc.wifi_tick(m, 111.0)   # polled every 10 s: joined
        return m

    def test_ble_result_parsed(self):
        d = cz.parse_ble_result(BLE[1])
        self.assertEqual(d, {"mac": "00:11:22:33:44:55", "addr_type": "public", "rssi": -48, "company": 0x4C,
                             "name": "phone"})
        self.assertEqual(cz.ble_line(cz.parse_ble_result(BLE[0])), "BLE a1:b2:c3:d4:e5:f6 -70 - ")
        self.assertEqual(cz.ble_line(d), "BLE 00:11:22:33:44:55 -48 004c phone")

    def test_malformed_ble_results(self):
        dev = FakeP4()
        dev.ble = [BLE[1][:10],                                       # shorter than its 11 fixed bytes: dropped
                   BLE[1][:6] + struct.pack("<BbHB", 0, -60, 1, 40) + b"short",   # name_len past the end: cut
                   BLE[0] + b"\xff\xfe"]                              # bytes after the name: ignored
        m = self.linked(dev)
        got = []
        self.svc.ctl = types.SimpleNamespace(ble_scanned=got.append)
        self.assertIsNone(self.svc.ble_start(m, 5))
        deadline = time.monotonic() + 2
        while not got and time.monotonic() < deadline:
            m.link.pump(0.02)
        self.assertEqual([(d["rssi"], d["name"]) for d in got[0]], [(-60, "short"), (-70, "")])
        self.assertEqual(m.link.ble_parts, [])   # the next scan starts empty

    def test_radio_sent_only_when_the_board_differs(self):
        dev = FakeP4()
        m = self.linked(dev)
        self.svc.radio_tick(m)
        self.svc.radio_tick(m)
        self.assertEqual((dev.radios, dev.log.count(cz.RADIO_GET)), ([], 1))   # both on already: read once, not sent
        self.svc.cfg.values["bt_radio"] = "off"
        self.svc.radio_tick(m)
        self.svc.radio_tick(m)
        self.assertEqual(dev.radios, [(1, 0)])
        m = self.linked(dev)   # linked again: the board kept them
        self.svc.radio_tick(m)
        self.assertEqual(dev.radios, [(1, 0)])

    def sd_linked(self):
        dev = FakeP4()
        m = self.linked(dev, extra=("sd",))
        svc = self.svc
        svc.top = types.SimpleNamespace(home=cz.cydbig.BigSource.__new__(cz.cydbig.BigSource))
        svc.notes = []
        svc.set_status = lambda **kw: svc.notes.append(kw.get("sd_note"))
        m.link.on_sd = svc.on_sd
        svc.sd = svc.sd_mode_sent = svc.sd_blocked = None
        svc.sd_check_at = 0.0
        return dev, m

    def test_sd_mode_sent_on_link_and_on_change(self):
        """0.26.4 (P4 firmware 1.1.11, CAPS sd): SD_GET once a link, SD_MODE as the setting says on link and when it
        changes; every SD_INFO (the reply and the unasked one) updates the card and the big screen's Tools title."""
        dev, m = self.sd_linked()
        cz.sd_drive_mounted = lambda: None
        self.addCleanup(setattr, cz, "sd_drive_mounted", self.saved_mounted)
        self.svc.sd_tick(m)
        self.svc.sd_tick(m)
        m.link.pump(0.1)
        self.assertEqual((dev.log.count(cz.SD_GET), dev.modes), (1, [0]))
        self.assertEqual(self.svc.sd, {"state": "mounted", "fs": "FAT32", "size": 32 * 10 ** 9, "free": 10 ** 10,
                                       "error": ""})
        self.assertEqual(self.svc.top.home.sd, "microSD 32.0 GB FAT32, 10.0 GB free")
        for v, state, text in (("cp0", "shared", "microSD 32.0 GB FAT32, shared with cp0"),
                               ("off", "off", "microSD slot off"), ("bogus", "mounted", None)):
            self.svc.cfg.values["sd_mode"] = v
            self.svc.sd_tick(m)
            self.svc.sd_tick(m)
            m.link.pump(0.1)
            self.assertEqual(self.svc.sd["state"], state, v)
            if text:
                self.assertEqual(self.svc.top.home.sd, text)
        self.assertEqual(dev.modes, [0, 1, 2, 0])   # an unknown value is the default, board
        self.assertEqual(cz.sd_text(dict(self.svc.sd, state="error", error="no FAT filesystem", fs="")),
                         "microSD 32.0 GB: no FAT filesystem")
        self.svc.kind = "wifi"   # the drive is on USB: cp0 is never sent over Wi-Fi
        self.svc.cfg.values["sd_mode"] = "cp0"
        self.svc.sd_tick(m)
        self.assertEqual(dev.modes, [0, 1, 2, 0])

    def test_leaving_cp0_refused_while_cp0_has_the_drive_mounted(self):
        """Review: board or off while cp0 still has the drive mounted would pull it from under its filesystem: refused
        with a reason (log, status, big screen) and applied once it is unmounted; never unmounted for the user."""
        dev, m = self.sd_linked()
        self.svc.cfg.values["sd_mode"] = "cp0"
        cz.sd_drive_mounted = lambda: None
        self.addCleanup(setattr, cz, "sd_drive_mounted", self.saved_mounted)
        self.svc.sd_tick(m, 0.0)
        self.assertEqual(dev.modes, [1])
        cz.sd_drive_mounted = lambda: "/media/card"
        self.svc.cfg.values["sd_mode"] = "off"
        with self.assertLogs("cydscreen", "WARNING") as lg:
            self.svc.sd_tick(m, 1.0)
            self.svc.sd_tick(m, 1.5)   # checked at most once a second, said once
        self.assertEqual(len(lg.output), 1)
        self.assertIn("still mounted on cp0 (/media/card)", lg.output[0])
        self.assertEqual(dev.modes, [1])
        self.assertIn("unmount it first", self.svc.sd_blocked)
        self.assertEqual(self.svc.top.home.sd, "microSD: unmount it on cp0 first")
        cz.sd_drive_mounted = lambda: None   # the user unmounted it
        self.svc.sd_tick(m, 3.0)
        self.assertEqual((dev.modes, self.svc.sd_blocked, self.svc.notes[-1]), ([1, 2], None, ""))

    def test_sd_drive_mounted_finds_the_drive_and_its_partitions(self):
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "dev"))
        for n in ("sdb", "sdb1", "sdc1"):
            open(os.path.join(d, "dev", n), "w").close()
        os.symlink(os.path.join(d, "dev", "sdb"), os.path.join(d, "usb-cydscrn_P4_microSD_000001-0:0"))
        os.symlink(os.path.join(d, "dev", "sdb1"), os.path.join(d, "usb-cydscrn_P4_microSD_000001-0:0-part1"))
        mounts = os.path.join(d, "mounts")
        by_id = os.path.join(d, "usb-cydscrn_P4_microSD*")
        dev = lambda n: os.path.join(d, "dev", n)
        for text, want in (("/dev/root / ext4 rw 0 0\n", None),
                           ("%s /mnt/other vfat rw 0 0\n" % dev("sdc1"), None),
                           ("%s /media/my\\040card vfat rw 0 0\n" % dev("sdb1"), "/media/my card"),
                           ("%s /mnt/raw vfat rw 0 0\n" % dev("sdb"), "/mnt/raw")):
            with open(mounts, "w") as f:
                f.write(text)
            self.assertEqual(cz.sd_drive_mounted(by_id, mounts), want, text)
        self.assertIsNone(cz.sd_drive_mounted(os.path.join(d, "none*"), mounts))   # no drive: nothing to check

    def test_firmware_update_refused_while_the_drive_is_mounted(self):
        dev, m = self.sd_linked()
        self.svc.live = m
        ctl = cz.Control.__new__(cz.Control)
        ctl.svc, ctl.busy = self.svc, lambda: "none"
        saved = (cz.bundled_version, cz.battery)
        self.addCleanup(lambda: (setattr(cz, "bundled_version", saved[0]), setattr(cz, "battery", saved[1])))
        cz.bundled_version, cz.battery = (lambda d, b=None: "9.9.9"), (lambda: None)
        cz.sd_drive_mounted = lambda: "/media/card"
        self.addCleanup(setattr, cz, "sd_drive_mounted", self.saved_mounted)
        self.assertIn("mounted on cp0 (/media/card)", ctl.fw_why(True)[0])
        cz.sd_drive_mounted = lambda: None
        self.assertIsNone(ctl.fw_why(True)[0])

    def test_sd_ota_why_for_the_cli_and_the_service(self):
        """0.26.5: `cydscreen --ota` (service stopped) and fw_why share it: no update while cp0 has the drive mounted."""
        cz.sd_drive_mounted = lambda: "/media/card"
        self.addCleanup(setattr, cz, "sd_drive_mounted", self.saved_mounted)
        sd = {"caps": {"features": {"sd"}}}
        self.assertEqual(cz.sd_ota_why(sd), "the board's microSD card is mounted on cp0 (/media/card): unmount it first")
        self.assertIsNone(cz.sd_ota_why({"caps": {"features": set()}}))   # no slot: a CYD, an older P4
        cz.sd_drive_mounted = lambda: None
        self.assertIsNone(cz.sd_ota_why(sd))

    def test_a_cyd_gets_no_sd_packets(self):
        cyd = FakeCYD(fw="0.15.10")
        m = self.linked(cyd)
        self.svc.sd_mode_sent = None
        self.svc.cfg.values["sd_mode"] = "off"
        self.svc.sd_tick(m)
        self.assertFalse({cz.SD_GET, cz.SD_MODE} & set(cyd.log))
        p4 = FakeP4()
        m = self.linked(p4)   # radio features, no "sd" (firmware before 1.1.11)
        self.svc.sd_tick(m)
        self.assertFalse({cz.SD_GET, cz.SD_MODE} & set(p4.log))

    def test_a_cyd_gets_no_radio_packets(self):
        cyd = FakeCYD(fw="0.15.10")
        m = self.linked(cyd)
        self.svc.radio_tick(m)
        self.svc.wifi_tick(m, 100.0)
        self.assertFalse({cz.RADIO, cz.RADIO_GET} & set(cyd.log))
        self.assertEqual([off for _, off in cyd.wifi_sets], [True])   # the USB setup keeps a CYD's radio off
        self.assertEqual(self.svc.cfg.get("radio_board"), "")
        cz.usb_ports = lambda vids=None: []
        self.assertEqual(self.svc.candidates(), [])   # no Wi-Fi fallback for a CYD

    def test_usb_setup_hands_the_p4_the_network_with_its_radio_on(self):
        dev = FakeP4()
        self.joined(dev)
        self.assertEqual([(w[0], off) for w, off in dev.wifi_sets], [("jumpbox", False)])
        self.assertEqual(self.svc.cfg.get("cyd_ip"), "192.0.2.7")   # learned from WIFI_GET for the fallback
        self.assertEqual(self.svc.cfg.get("radio_board"), "p4:JC4880P443")   # kept across restarts

    def test_fallback_wifi_set_once_a_link_while_the_board_stays_off(self):
        dev = FakeP4()
        dev.join_state = 0   # it reports "off" whatever it is given
        m = self.linked(dev)
        self.svc.radio_tick(m)
        for t in (100.0, 111.0, 122.0, 133.0):
            self.svc.wifi_tick(m, t)
        self.assertEqual(len(dev.wifi_sets), 1)
        self.svc.cfg.values["wifi_pass"] = "new"   # a settings change: handed over again
        self.svc.wifi_tick(m, 134.0)
        self.assertEqual([w[1] for w, _ in dev.wifi_sets], ["pw", "new"])
        self.svc.wifi_tick(m, 145.0)
        self.assertEqual(len(dev.wifi_sets), 2)
        m = self.linked(dev)   # a new link: once again
        self.svc.radio_tick(m)
        self.svc.wifi_tick(m, 200.0)
        self.assertEqual(len(dev.wifi_sets), 3)

    def test_no_fallback_join_when_the_radio_failed(self):
        dev = FakeP4()
        dev.c6 = 3
        m = self.linked(dev)
        with self.assertLogs("cydscreen", "WARNING"):
            self.svc.radio_tick(m)
        self.assertEqual(self.svc.c6_state, 3)
        self.svc.wifi_tick(m, 100.0)
        self.assertEqual(getattr(dev, "wifi_sets", []), [])

    def test_wifi_radio_off_keeps_the_network_off(self):
        dev = FakeP4()
        m = self.linked(dev)
        self.svc.cfg.values["wifi_radio"] = "off"
        self.svc.radio_tick(m)
        self.svc.wifi_tick(m, 100.0)
        self.assertEqual(dev.radios, [(0, 1)])
        self.assertEqual([off for _, off in dev.wifi_sets], [True])
        cz.usb_ports = lambda vids=None: []
        self.assertEqual(self.svc.candidates(), [])   # its Wi-Fi is off: nothing to fall back to

    def test_usb_lost_falls_back_to_wifi_and_usb_back_returns(self):
        dev = FakeP4()
        self.joined(dev)
        self.assertEqual(self.svc.candidates(), [("/dev/ttyACM0", "usb")])   # USB first
        cz.usb_ports = lambda vids=None: []
        self.assertEqual(self.svc.candidates(), [("wifi:192.0.2.7", "wifi")])
        m = self.linked(FakeP4(), kind="wifi")   # the same board, now over Wi-Fi
        self.svc.usb_at = 0.0
        self.svc.wifi_tick(m, 100.0)   # still no USB: stays
        cz.usb_ports = lambda vids=None: [("/dev/ttyACM0", "x")]
        self.svc.wifi_tick(m, 101.0)   # within 2 s of the last look: not yet
        with self.assertRaises(cz.Relink):
            self.svc.wifi_tick(m, 102.5)
        self.assertEqual(self.svc.candidates(), [("/dev/ttyACM0", "usb")])

    def test_a_different_board_on_the_fallback_address_is_refused_and_forgotten(self):
        self.joined(FakeP4())
        with self.assertRaises(cz.LinkError):
            self.linked(FakeCYD(fw="0.15.10"), kind="wifi")   # a CYD took that address
        self.assertEqual(self.svc.cfg.get("radio_board"), "")
        cz.usb_ports = lambda vids=None: []
        self.assertEqual(self.svc.candidates(), [])

    def test_a_cyd_on_usb_forgets_the_p4(self):
        self.joined(FakeP4())
        self.linked(FakeCYD(fw="0.15.10"))   # the P4 swapped for a CYD
        cz.usb_ports = lambda vids=None: []
        self.assertEqual(self.svc.candidates(), [])

    def test_ble_scan_results_go_to_the_service(self):
        dev = FakeP4()
        dev.ble = BLE
        m = self.linked(dev)
        got = []
        self.svc.ctl = types.SimpleNamespace(ble_scanned=got.append)
        self.assertIsNone(self.svc.ble_start(m, 5))
        deadline = time.monotonic() + 2
        while not got and time.monotonic() < deadline:
            m.link.pump(0.02)
        self.assertEqual([d["mac"] for d in got[0]], ["00:11:22:33:44:55", "a1:b2:c3:d4:e5:f6"])   # strongest first
        self.svc.cfg.values["bt_radio"] = "off"
        self.svc.radio_tick(m)
        self.assertEqual(self.svc.ble_start(m, 5), "Bluetooth is off or a scan is already running")

    def test_ble_scan_refused_on_a_cyd(self):
        m = self.linked(FakeCYD(fw="0.15.10"))
        self.assertEqual(self.svc.ble_start(m, 5), "this board has no Bluetooth scan")

    def scan_cli(self, dev, **kw):
        saved = cz.Serial
        cz.Serial = lambda p: FakePort(dev)
        out = []
        try:
            rc = cz.scan_ble(self.svc.cfg, out=out.append, **kw)
        finally:
            cz.Serial = saved
        return rc, out

    def test_scan_ble_prints_devices(self):
        dev = FakeP4()
        dev.features, dev.ble = RADIO_FEATURES, BLE
        rc, out = self.scan_cli(dev, seconds=60)
        self.assertEqual(rc, 0, out)
        self.assertEqual(out, ["BLE 00:11:22:33:44:55 -48 004c phone", "BLE a1:b2:c3:d4:e5:f6 -70 - ", "OK 2 devices"])
        self.assertEqual(dev.log.count(cz.BLE_SCAN), 1)

    def test_scan_ble_on_a_cyd_fails_without_asking(self):
        cyd = FakeCYD(fw="0.15.10")
        rc, out = self.scan_cli(cyd)
        self.assertEqual(rc, 1)
        self.assertTrue(out[-1].startswith("FAIL"), out)
        self.assertNotIn(cz.BLE_SCAN, cyd.log)


class Mdns(unittest.TestCase):
    """cp0 without avahi-utils: our own mDNS A query for the board's name."""
    QUERY = (b"\x00\x00\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00"
             b"\x0acyd-d8f9fc\x05local\x00\x00\x01\x00\x01")
    # a responder's answer: no question, one A record (cache-flush class), then an NSEC with a pointer to the name
    ANSWER = (b"\x00\x00\x84\x00\x00\x00\x00\x01\x00\x00\x00\x01"
              b"\x0aCYD-d8f9fc\x05local\x00\x00\x01\x80\x01\x00\x00\x00\x78\x00\x04\x0a\x4d\x00\x9f"
              b"\xc0\x0c\x00\x2f\x80\x01\x00\x00\x00\x78\x00\x05\xc0\x0c\x00\x01\x40")

    def test_query_bytes(self):
        self.assertEqual(cz.mdns_query("cyd-d8f9fc.local"), self.QUERY)

    def test_answer_parsed(self):
        self.assertEqual(cz.mdns_answer(self.ANSWER, "cyd-d8f9fc.local"), "10.77.0.159")   # case-insensitive
        self.assertIsNone(cz.mdns_answer(self.ANSWER, "cyd-000000.local"))   # another name
        self.assertIsNone(cz.mdns_answer(self.QUERY, "cyd-d8f9fc.local"))    # a query, not an answer
        for cut in (5, 20, 40, len(self.ANSWER) - 1):
            cz.mdns_answer(self.ANSWER[:cut], "cyd-d8f9fc.local")   # cut short: None or the address, never a crash
        loop = self.ANSWER[:12] + b"\xc0\x0c"   # a pointer to itself
        self.assertIsNone(cz.mdns_answer(loop, "cyd-d8f9fc.local"))
        # with the question echoed (a legacy unicast answer) and the name a pointer to it
        echoed = (b"\x00\x00\x84\x00\x00\x01\x00\x01\x00\x00\x00\x00" + self.QUERY[12:] +
                  b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x0a\x00\x04\xc0\x00\x02\x07")
        self.assertEqual(cz.mdns_answer(echoed, "cyd-d8f9fc.local"), "192.0.2.7")

    def test_resolve_asks_on_each_interface_and_takes_the_answer(self):
        test = self

        class Sock:
            sent, opts, closed = [], [], False

            def setsockopt(self, *a):
                self.opts.append(a)

            def sendto(self, data, to):
                self.sent.append((data, to))

            def settimeout(self, t):
                pass

            def recvfrom(self, n):
                if not hasattr(self, "noise"):
                    self.noise = True
                    return test.QUERY, ("10.77.0.1", 5353)   # someone's query first
                return test.ANSWER, ("10.77.0.159", 5353)

            def close(self):
                Sock.closed = True
        s = Sock()
        self.assertEqual(cz.mdns_resolve("cyd-d8f9fc", sock=s, addrs=["10.77.0.1", "192.0.2.20"]), "10.77.0.159")
        self.assertEqual(s.sent, [(self.QUERY, cz.MDNS)] * 2)
        self.assertTrue(Sock.closed)

    def test_resolve_times_out(self):
        class Sock:
            def setsockopt(self, *a):
                pass

            def sendto(self, data, to):
                pass

            def settimeout(self, t):
                pass

            def recvfrom(self, n):
                raise socket.timeout()

            def close(self):
                pass
        self.assertIsNone(cz.mdns_resolve("cyd-d8f9fc", sock=Sock(), addrs=[]))

    def test_without_avahi_tools_our_query_is_used(self):
        saved = (cz.shutil.which, cz.mdns_resolve)
        cz.shutil.which = lambda name: None
        cz.mdns_resolve = lambda name: "10.77.0.159" if name == "cyd-d8f9fc" else None
        try:
            self.assertEqual(cz.avahi_resolve("cyd-d8f9fc"), "10.77.0.159")
            self.assertIsNone(cz.avahi_resolve(""))
        finally:
            cz.shutil.which, cz.mdns_resolve = saved


class FallbackAfterRestart(unittest.TestCase):
    """A service started with the USB cable out: the radio board saved in the settings is reached over Wi-Fi at its
    saved address (or its mDNS name), and USB bulk again once the cable is back."""
    setUp, tearDown, service, run_session = UsbBulk.setUp, UsbBulk.tearDown, UsbBulk.service, UsbBulk.run_session

    def test_starts_on_wifi_then_back_to_usb_bulk(self):
        svc = self.service()
        svc.cfg.values.update(setup="usb", wifi_ssid="JumpBox-B1B8", wifi_pass="pw", wifi_token="ab" * 16,
                              cyd_ip="10.77.0.159", cyd_name="cyd-d8f9fc", radio_board="p4:JC4880P443")
        saved = (cz.usb_ports, cz.TcpPort, cz.avahi_resolve)
        self.addCleanup(lambda: setattr(cz, "usb_ports", saved[0]) or setattr(cz, "TcpPort", saved[1]) or
                        setattr(cz, "avahi_resolve", saved[2]))
        cz.usb_ports = lambda vids=None: []
        self.assertEqual(svc.candidates(), [("wifi:10.77.0.159", "wifi")])
        wifi = FakeP4(fw="1.1.3")
        wifi.features = RADIO_FEATURES
        opened = []

        def tcp(host, token, port=cz.TCP_PORT, timeout=3.0):
            opened.append(host)
            if host == "10.77.0.159":   # the address moved: its mDNS name finds it
                raise OSError("no route to host")
            self.assertEqual(token, bytes.fromhex("ab" * 16))
            return FakePort(wifi)
        cz.TcpPort, cz.avahi_resolve = tcp, lambda name: "10.77.0.42" if name == "cyd-d8f9fc" else None
        ports = []

        class OneShot:
            def configure_stream(self, kind, mode):
                self.transport, self.profile = kind, mode

            def __init__(self, link, src, info, **kw):
                self.link, self.info, self.limit = link, info, 1 << 30
                ports.append(link.port)

            def run(self, hook=None):
                raise cz.LinkError("the end of the test")
        saved_mirror = cz.Mirror
        cz.Mirror = OneShot
        try:
            svc.session(*svc.candidates()[0])
        finally:
            cz.Mirror = saved_mirror
        self.assertEqual(opened, ["10.77.0.159", "10.77.0.42"])
        self.assertEqual(len(ports), 1)   # linked over Wi-Fi
        self.assertEqual((svc.cfg.get("cyd_ip"), svc.cfg.get("radio_board")), ("10.77.0.42", "p4:JC4880P443"))
        # the cable back: USB, then its bulk interface
        cz.usb_ports = lambda vids=None: [("/dev/ttyACM0", "x")]
        self.assertEqual(svc.candidates(), [("/dev/ttyACM0", "usb")])
        dev, lib = bulk_p4(RADIO_FEATURES + ("raw", "bulk"))
        cz.load_libusb = lambda: lib
        self.assertIsInstance(self.run_session(svc, dev)[0], cz.UsbBulk)

    def test_a_cyd_at_the_saved_address_is_refused(self):
        svc = self.service()
        svc.cfg.values.update(setup="usb", wifi_ssid="JumpBox-B1B8", wifi_token="ab" * 16, cyd_ip="10.77.0.159",
                              radio_board="p4:JC4880P443")
        saved = (cz.usb_ports, cz.TcpPort, cz.Mirror)
        self.addCleanup(lambda: setattr(cz, "usb_ports", saved[0]) or setattr(cz, "TcpPort", saved[1]) or
                        setattr(cz, "Mirror", saved[2]))
        cz.usb_ports = lambda vids=None: []
        cz.TcpPort = lambda host, token, **kw: FakePort(FakeCYD(fw="0.15.10"))
        cz.Mirror = lambda *a, **kw: self.fail("a CYD got the picture")
        svc.session(*svc.candidates()[0])
        self.assertEqual(svc.cfg.get("radio_board"), "")
        self.assertEqual(svc.candidates(), [])


class SleepOverBulk(unittest.TestCase):
    """0.26.1: a P4 board (firmware 1.1.8, CAPS "sleep") sleeps at low battery as a CYD does, also when its picture
    goes over USB bulk: SLEEP goes there, the wake KEY is read there, the screen coming on wakes it with a packet there
    (a bulk link has no modem lines), and the next session re-HELLOs on the CDC and goes back to bulk."""
    setUp, tearDown, service = UsbBulk.setUp, UsbBulk.tearDown, UsbBulk.service

    def setup_board(self, touch_wake=False):
        class Board(FakeP4):
            def handle(self, t, s, p):
                self.seen.append((t, self.bulk))
                super().handle(t, s, p)
                if t == cz.SLEEP and touch_wake:   # a finger on the sleeping board, later: KEY WAKE on the bulk link
                    threading.Timer(0.3, self.touched).start()

            def touched(self):
                with lib.lock:
                    self.reply(cz.KEY, 0, b"\x07\x01")
                    self.reply(cz.KEY, 0, b"\x07\x00")
        saved = (cz.Serial, cz.Mirror, cz.battery, cz.backlight_level)
        self.addCleanup(lambda: setattr(cz, "Serial", saved[0]) or setattr(cz, "Mirror", saved[1]) or
                        setattr(cz, "battery", saved[2]) or setattr(cz, "backlight_level", saved[3]))
        dev = Board(fw="1.1.8")
        dev.seen, dev.features = [], RADIO_FEATURES + ("raw", "bulk", "no_crc")
        lib = FakeLibusb(dev)
        cz.load_libusb, cz.Serial = (lambda: lib), (lambda p: FakePort(dev))
        svc, self.keys, ports = self.service(), [], []
        svc.ctl = types.SimpleNamespace(drain=lambda why: None, in_use=lambda now=None: False)
        svc.keys = types.SimpleNamespace(key=lambda k, d: self.keys.append((k, d)), release_all=lambda: None)

        class Picture:
            def configure_stream(self, kind, mode):
                self.transport, self.profile = kind, mode

            raise_ = cz.CydSleep   # the hook's low-battery guard, then (second session) the end of the test

            def __init__(self, link, src, info, **kw):
                self.link, self.info, self.limit = link, info, 1 << 30
                ports.append(link.port)

            def run(self, hook=None):
                self.link.request(cz.PING, b"", cz.PONG)
                e, Picture.raise_ = Picture.raise_, cz.LinkError
                raise e("the end of the test") if e is cz.LinkError else e()
        cz.Mirror = Picture
        return svc, dev, ports

    def test_low_battery_sleeps_it_and_the_screen_coming_on_wakes_it(self):
        svc, dev, ports = self.setup_board()
        bats = iter([(9, True, -400)] * 2)   # two passes asleep on a low battery, then charging
        cz.battery = lambda: next(bats, (9, False, 300))
        cz.backlight_level = lambda: 128
        svc.session("/dev/ttyACM0", "usb")
        self.assertIsInstance(ports[0], cz.UsbBulk)
        self.assertEqual(dev.slept & cz.CYD_WAKE_LINK, cz.CYD_WAKE_LINK)
        after = dev.seen[dev.seen.index((cz.SLEEP, True)):]
        self.assertEqual(after, [(cz.SLEEP, True), (cz.PING, True)])   # both on bulk: the PING woke it
        dev.seen = []
        svc.session("/dev/ttyACM0", "usb")   # the relink
        self.assertEqual(dev.seen[:1], [(cz.HELLO, False)])   # HELLO on the CDC first...
        self.assertIn((cz.HELLO, True), dev.seen)            # ...then bulk again
        self.assertIsInstance(ports[1], cz.UsbBulk)

    def test_a_touch_on_the_sleeping_board_wakes_the_cardputerzero(self):
        svc, dev, ports = self.setup_board(touch_wake=True)
        cz.battery = lambda: (9, True, -400)   # still low: only the touch wakes it
        cz.backlight_level = lambda: 0
        svc.session("/dev/ttyACM0", "usb")
        self.assertEqual(self.keys, [(7, True), (7, False)])
        self.assertEqual(dev.seen[-1], (cz.SLEEP, True))   # nothing sent after: the board woke itself

    def test_unplugged_while_asleep_ends_the_sleep(self):
        svc, dev, ports = self.setup_board()
        lib = cz.load_libusb()
        cz.battery = lambda: (9, True, -400)   # low: it would stay asleep
        cz.backlight_level = lambda: 0
        threading.Timer(0.3, lambda: setattr(lib, "fail_in", -4)).start()   # LIBUSB_ERROR_NO_DEVICE
        t0 = time.monotonic()
        svc.session("/dev/ttyACM0", "usb")
        self.assertLess(time.monotonic() - t0, 3)
