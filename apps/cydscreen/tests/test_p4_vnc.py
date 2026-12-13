"""The P4 board's VNC viewer (firmware 1.2.0, CAPS vnc): main/vnc.c in p4sim against a fake RFB server (fakerfb.py).
p4sim's "wifi <n>" sets the board's Wi-Fi as a cast sees it (0 joined)."""
import os
import socket
import struct
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import test_p4_firmware                 # noqa: E402
from test_p4_firmware import cz, rgb   # noqa: E402
from fakerfb import FakeRFB            # noqa: E402

VNC_START, VNC_STOP, VNC_SCAN, VNC_KEY, VNC_GET = 0x1E, 0x1F, 0x20, 0x21, 0x22
VNC_STATE, VNC_RESULT, VNC_DONE = 0x94, 0x95, 0x96
VNC_LISTEN, VNC_ALLOWED, VNC_APPROVE, VNC_ALLOWED_R = 0x26, 0x27, 0x28, 0x99
IDLE, CONNECTING, ON, FAILED, ASKING = 0, 1, 2, 3, 4


FIVE = [0xF800, 0x07E0, 0x001F, 0xFFE0, 0xFFFF]


def solid(w, h, c):
    return [c] * (w * h)


def checker(w, h, a, b):
    return [a if (x + y) % 2 == 0 else b for y in range(h) for x in range(w)]


def stripes(w, h, n):   # n vertical stripes of FIVE's colours
    return [FIVE[x * n // w] for _ in range(h) for x in range(w)]


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def start_payload(host, port, password=b"", flags=0):
    host = host.encode() if isinstance(host, str) else host
    return bytes([len(host)]) + host + struct.pack("<H", port) + bytes([len(password)]) + password + bytes([flags])


def parse_state(p):
    st, why, w, h, port, flags = struct.unpack_from("<BBHHHB", p)
    out, k = [], 9
    for _ in range(3):
        n = p[k]
        out.append(p[k + 1:k + 1 + n].decode("ascii", "replace"))
        k += 1 + n
    return {"state": st, "why": why, "w": w, "h": h, "port": port, "flags": flags,
            "host": out[0], "name": out[1], "reason": out[2]}


class P4Vnc(test_p4_firmware.P4Firmware):
    def setUp(self):
        super().setUp()
        self.servers = []

    def tearDown(self):
        for s in self.servers:
            s.close()
        super().tearDown()

    def server(self, **kw):
        s = FakeRFB(**kw)
        self.servers.append(s)
        return s

    def start(self, host="127.0.0.1", port=5900, password=b"", save=False):
        self.link.request(VNC_START, start_payload(host, port, password, 1 if save else 0))

    def stop(self):
        self.link.request(VNC_STOP, b"")
        return self.wait_state(IDLE)

    def state(self):
        self.link.pump(0.01)
        for s in [s for s, (t, _) in self.link.inbox.items() if t == VNC_STATE]:   # unasked ones: not this reply
            del self.link.inbox[s]
        return parse_state(self.link.request(VNC_GET, b"", VNC_STATE))

    def wait_state(self, state, why=None, secs=5):
        deadline = time.monotonic() + secs
        while True:
            s = self.state()
            if s["state"] == state and (why is None or s["why"] == why):
                return s
            if time.monotonic() > deadline:
                self.fail("no VNC state %s (why %s) in %s s: %s" % (state, why, secs, s))
            time.sleep(0.05)

    def collect_unasked(self, types, secs):
        """Reads the link raw for secs (or until the last of types comes): one list of payloads per type."""
        got = {t: [] for t in types}
        for s, (t, p) in list(self.link.inbox.items()):   # read with the last reply
            if t in got:
                got[t].append(p)
                del self.link.inbox[s]
        deadline = time.monotonic() + secs
        while time.monotonic() < deadline and not got[types[-1]]:
            for t, _, p in self.link.parser.feed(self.link.port.read(0.05)):
                if t in got:
                    got[t].append(p)
        return [got[t] for t in types]

    def screen_px(self, x, y):
        pix = self.screen()
        return tuple(pix[(y * 800 + x) * 3:(y * 800 + x) * 3 + 3])

    def wait_cast_screen(self):   # the cast's message screen: black over the key bar too
        deadline = time.monotonic() + 3
        while self.screen_px(1, 455) != (0, 0, 0):
            self.assertLess(time.monotonic(), deadline, "the cast never drew its screen")
            time.sleep(0.05)

    def wait_flush(self):   # cyd_flush puts the cast's picture too
        self.cmd("dump /dev/null", True)

    def cast(self, **kw):   # a FakeRFB with kw, started, the cast on
        srv = self.server(**kw).start()
        self.start(port=srv.port)
        self.wait_state(ON)
        return srv

    def alive(self):   # p4sim still answers
        self.link.request(cz.PING, b"", cz.PONG)

    def silent_cast(self):
        srv = self.server()
        srv.silent = True
        srv.start()
        self.start(port=srv.port)
        self.wait_state(CONNECTING)
        self.wait_cast_screen()
        return srv

    def test_caps_has_vnc_and_version(self):
        bits = struct.unpack_from("<I", self.link.request(cz.CAPS, b"", cz.CAPS_R), 16)[0]
        self.assertTrue(bits >> 28 & 1)
        self.assertTrue(cz.supports(self.info, "vnc"))
        self.assertEqual(self.info["fw"], "1.2.4")

    def test_start_with_wifi_off_unset_or_unjoined_fails_with_why(self):
        for why, code in (("1", 1), ("2", 2), ("3", 3)):
            self.assertEqual(self.cmd("wifi " + why, True), "wifi " + why)
            self.start(port=5900)   # ACK, never NAK: the reason comes in VNC_STATE
            s = self.wait_state(FAILED, code)
            self.assertEqual((s["why"], s["host"], s["port"]), (code, "127.0.0.1", 5900))
            self.assertTrue(s["reason"])
        self.assertEqual(s["reason"], "The board hasn't joined its Wi-Fi network yet")

    def test_refused_port_fails_connect(self):
        self.start(port=free_port())
        s = self.wait_state(FAILED)
        self.assertEqual(s["why"], 4)
        self.assertIn("127.0.0.1:", s["reason"])
        self.assertIn("refused", s["reason"])

    def test_not_a_vnc_server_fails_protocol(self):
        srv = self.server(version=b"HTTP/1.1 400\n").start()
        self.start(port=srv.port)
        s = self.wait_state(FAILED)
        self.assertEqual((s["why"], s["reason"]), (9, "Not a VNC server"))

    def test_old_vnc_version_fails_protocol(self):
        srv = self.server(version=b"RFB 003.007\n").start()
        self.start(port=srv.port)
        s = self.wait_state(FAILED)
        self.assertEqual((s["why"], s["reason"]), (9, "VNC version 3.7 isn't supported"))

    def test_stop_while_connecting_gives_the_screen_back(self):
        self.link.request(cz.FILL, struct.pack("<5H", 0, 0, 800, 430, 0x07E0))   # green picture
        self.assertEqual(self.screen_px(400, 200), rgb(0x07E0))
        self.silent_cast()
        self.assertNotEqual(self.screen_px(400, 200), rgb(0x07E0))   # the cast's "Connecting" screen owns it
        self.link.request(VNC_STOP, b"")
        s = self.wait_state(IDLE)
        self.assertEqual((s["why"], s["host"]), (11, "127.0.0.1"))
        self.assertEqual(self.screen_px(1, 455), rgb(0x18E3))   # the key bar (C_BAR, left of the first key) is back
        self.assertEqual(self.screen_px(400, 200), (0, 0, 0))   # black until cydscreen redraws
        self.link.request(VNC_STOP, b"")   # also when idle

    def test_hello_during_a_cast_leaves_the_screen(self):   # Review Focus 1; also picture and STATUS packets
        self.silent_cast()
        before = self.screen()
        self.link.request(cz.FILL, struct.pack("<5H", 0, 0, 800, 430, 0xF800))   # ACKed, not drawn
        self.link.request(cz.STATUS, b"hello")
        self.link.request(cz.BAR, b"\x01")
        cz.handshake(self.link, first_wait=2.0)
        self.assertEqual(self.screen(), before)
        self.assertEqual(self.state()["state"], CONNECTING)

    def test_pictures_streaming_when_a_cast_starts_never_cover_it(self):   # review fix 1: the flush is gated too
        srv = self.server()
        srv.silent = True
        srv.start()
        fill = struct.pack("<5H", 0, 0, 800, 430, 0xF800)
        for _ in range(20):   # a stream of frames, not waited for: the canvas is dirty when VNC_START comes
            self.link.send(cz.FILL, fill)
        self.link.send(VNC_START, start_payload("127.0.0.1", srv.port))
        for _ in range(20):   # and more after it (ACKed, dropped)
            self.link.send(cz.FILL, fill)
        self.wait_state(CONNECTING)
        self.wait_cast_screen()
        for _ in range(3):
            self.link.pump(0.2)
            self.assertEqual((self.screen_px(400, 200), self.screen_px(1, 455)), ((0, 0, 0), (0, 0, 0)))
        self.stop()
        self.assertEqual(self.screen_px(400, 200), (0, 0, 0))   # the pending picture was dropped: black until a redraw
        self.link.request(cz.FILL, fill)
        self.assertEqual(self.screen_px(400, 200), rgb(0xF800))   # cydscreen's redraw after the cast lands

    def test_each_cast_has_its_own_task_and_it_goes(self):   # review fix 2: the task (its stack) only while casting
        def threads(n):   # waits (a stopped cast's task exits just after its last state) until p4sim has n threads
            deadline = time.monotonic() + 2
            while len(os.listdir("/proc/%d/task" % self.proc.pid)) != n and time.monotonic() < deadline:
                time.sleep(0.02)
            return len(os.listdir("/proc/%d/task" % self.proc.pid))
        srv = self.server()
        srv.silent = True
        srv.start()
        idle = threads(0)
        for _ in range(8):   # a start right after each stop: never refused, and never a task left behind
            self.start(port=srv.port)
            self.wait_state(CONNECTING)
            self.assertEqual(threads(idle + 1), idle + 1)
            self.stop()
        self.assertEqual(threads(idle), idle)
        self.start(port=free_port())   # a failed cast's task goes too
        self.wait_state(FAILED)
        self.assertEqual(threads(idle), idle)

    def test_touch_during_a_cast_sends_no_keys_or_touches(self):
        self.silent_cast()
        self.link.request(cz.TOUCH_MODE, b"\x01")
        for line in ("touch 0 1 10 460", "touch 0 0 10 460", "touch 0 1 400 200", "touch 0 0 400 200"):
            self.cmd(line)
        self.link.pump(0.3)
        self.assertEqual((self.keys, self.touches), ([], []))

    def test_start_while_busy_naks_range_and_bad_payloads_nak_length(self):
        self.silent_cast()
        with self.assertRaisesRegex(cz.Nak, "out of range"):
            self.link.request(VNC_START, start_payload("127.0.0.1", 5900))
        self.stop()
        for payload, why in ((start_payload("a" * 70, 5900), "bad length"),
                             (start_payload("pc", 5900, b"123456789"), "bad length"),
                             (start_payload("pc", 5900)[:-1], "bad length"),
                             (b"", "bad length"),
                             (start_payload("a b", 5900), "out of range"),
                             (start_payload("pc<1>", 5900), "out of range"),
                             (start_payload("pc", 0), "out of range")):
            with self.assertRaisesRegex(cz.Nak, why):
                self.link.request(VNC_START, payload)
        with self.assertRaisesRegex(cz.Nak, "out of range"):
            self.link.request(VNC_KEY, struct.pack("<IB", 0xFF0D, 1))   # no cast on
        with self.assertRaisesRegex(cz.Nak, "bad length"):
            self.link.request(VNC_KEY, b"\x00")

    def test_resume_without_a_last_source_naks_range(self):
        with self.assertRaisesRegex(cz.Nak, "out of range"):
            self.link.request(VNC_START, b"\x00" + struct.pack("<H", 0) + b"\x00\x00")

    def test_resume_uses_the_last_source(self):
        port = free_port()
        self.start(port=port)
        self.wait_state(FAILED)
        self.link.request(VNC_START, b"\x00" + struct.pack("<H", 0) + b"\x00\x00")
        s = self.wait_state(FAILED)
        self.assertEqual((s["host"], s["port"], s["why"]), ("127.0.0.1", port, 4))

    def test_scan_results_then_done_and_naks_unjoined(self):
        self.link.request(VNC_SCAN, struct.pack("<H", 2000))
        res, done = self.collect_unasked((VNC_RESULT, VNC_DONE), 3)
        self.assertEqual(done, [struct.pack("<H", 2)])
        self.assertEqual(len(res), 2)
        self.assertEqual(res[0], bytes([192, 168, 1, 20]) + struct.pack("<H", 5900) + b"\x09Office PC\x09office-pc")
        self.assertEqual(res[1][:6], bytes([192, 168, 1, 31]) + struct.pack("<H", 5901))
        self.assertEqual((res[1][6], res[1][7:70]), (63, b"A" * 63))   # the 70-byte name cut to 63
        self.assertEqual(res[1][70:], b"\x09android-1")   # no ".local"
        with self.assertRaisesRegex(cz.Nak, "bad length"):
            self.link.request(VNC_SCAN, b"\x00")
        self.cmd("wifi 3", True)
        with self.assertRaisesRegex(cz.Nak, "out of range"):
            self.link.request(VNC_SCAN, struct.pack("<H", 2000))

    def test_vnc_get_reports_the_last_source(self):
        port = free_port()
        self.start(port=port)
        self.wait_state(FAILED)
        s = self.state()
        self.assertEqual((s["state"], s["host"], s["port"], s["flags"], s["w"], s["h"]), (FAILED, "127.0.0.1", port, 0, 0, 0))

    def test_states_come_unasked(self):
        self.start(port=free_port())
        states, deadline = [], time.monotonic() + 3
        while time.monotonic() < deadline and FAILED not in [p[0] for p in states]:
            states += self.collect_unasked((VNC_STATE,), 0.5)[0]
        self.assertEqual([p[0] for p in states], [CONNECTING, FAILED])
        self.assertEqual(parse_state(states[-1])["why"], 4)

    def test_sleep_during_a_cast_stops_it_first(self):
        self.silent_cast()
        self.link.request(cz.SLEEP, bytes([cz.CYD_WAKE_LINK]))
        states = self.collect_unasked((VNC_STATE,), 3)[0]   # read raw: a VNC_GET would wake it
        self.assertEqual([(p[0], p[1]) for p in states], [(IDLE, 11)])
        self.assertEqual((self.cmd("bl", True), self.cmd("c6", True)), ("bl 0", "c6 2 held"))   # asleep
    def test_none_security_handshake_and_client_setup(self):
        srv = self.server().start()
        self.start(port=srv.port)
        s = self.wait_state(ON)
        self.assertEqual((s["w"], s["h"], s["name"], s["reason"]), (800, 480, "Fake PC", ""))
        self.assertTrue(srv.wait_for(lambda: ("update", 0, 0, 0, 800, 480) in srv.msgs))   # the first: whole, not incremental
        self.assertIn(("version", b"RFB 003.008\n"), srv.msgs)
        self.assertIn(("security", 1), srv.msgs)
        self.assertIn(("pixfmt", bytes([16, 16, 0, 1, 0, 31, 0, 63, 0, 31, 11, 5, 0, 0, 0, 0])), srv.msgs)
        self.assertIn(("encodings", [7, 16, 1, 0, -223, -224, -313, -312, -250, -26]), srv.msgs)

    def test_newer_rfb_versions_get_a_3_8_reply(self):   # RealVNC sends 4.1 or 5.0 and speaks 3.8 to a 3.8 client
        for v in (b"RFB 004.001\n", b"RFB 005.000\n"):
            srv = self.cast(version=v)
            self.assertIn(("version", b"RFB 003.008\n"), srv.msgs)
            self.stop()

    def test_vnc_auth_right_wrong_missing(self):
        ok = self.server(security=(2,), password="castpass9").start()   # VNC cuts it at 8 (cydscreen does too)
        self.start(port=ok.port, password=b"castpass")
        self.wait_state(ON)
        self.assertIn(("security", 2), ok.msgs)
        self.stop()
        bad = self.server(security=(2,), password="cast").start()
        self.start(port=bad.port, password=b"nope")
        s = self.wait_state(FAILED)
        self.assertEqual((s["why"], s["reason"]), (5, "Authentication failed"))
        self.start(port=bad.port)   # no password given or saved
        s = self.wait_state(FAILED)
        self.assertEqual((s["why"], s["reason"]), (6, "This source needs its password"))
        t = self.server(security=(16,)).start()
        self.start(port=t.port)
        s = self.wait_state(FAILED)
        self.assertEqual((s["why"], s["reason"]), (7, "This server's login isn't supported (VNC password only)"))

    def test_none_preferred_when_offered_with_vnc_auth(self):
        srv = self.cast(security=(2, 1))
        self.assertIn(("security", 1), srv.msgs)

    def test_saved_password_resumes_and_unsaved_does_not(self):
        resume = b"\x00" + struct.pack("<H", 0) + b"\x00\x00"   # host_len 0: the last source
        srv = self.server(security=(2,), password="cast").start()
        self.start(port=srv.port, password=b"cast", save=True)
        self.wait_state(ON)
        self.assertEqual(self.stop()["flags"] & 1, 1)
        self.link.request(VNC_START, resume)   # the saved password
        self.wait_state(ON)
        self.stop()
        self.start(port=srv.port)   # the same source named again, no password: the saved one
        self.wait_state(ON)
        self.stop()
        self.start(port=srv.port, password=b"cast", save=False)   # a password without SAVE forgets the saved one
        self.wait_state(ON)
        self.assertEqual(self.stop()["flags"] & 1, 0)
        self.link.request(VNC_START, resume)
        self.assertEqual(self.wait_state(FAILED)["why"], 6)

    def test_raw_and_copyrect_land_scaled(self):   # 1600x960: scale 0.5 both ways, no letterbox
        srv = self.cast(w=1600, h=960)
        srv.update(srv.raw(0, 0, 160, 96, 0x001F), srv.copyrect(320, 0, 160, 96, 0, 0))
        self.wait_flush()
        self.assertEqual(self.screen_px(40, 24), rgb(0x001F))
        self.assertEqual(self.screen_px(200, 24), rgb(0x001F))
        self.assertEqual(self.screen_px(120, 24), (0, 0, 0))

    def test_copyrect_overlapping_its_source(self):   # down and right by one: rows bottom-up, pixels memmove'd
        srv = self.cast()
        r, g, b = 0xF800, 0x07E0, 0x001F
        srv.update(srv.raw(0, 0, 4, 1, r), srv.raw(0, 1, 4, 1, g), srv.raw(0, 2, 4, 1, b),
                   srv.raw(10, 10, 1, 1, r), srv.raw(11, 10, 1, 1, g), srv.raw(12, 10, 1, 1, b))
        srv.update(srv.copyrect(0, 1, 4, 3, 0, 0), srv.copyrect(11, 10, 3, 1, 10, 10))
        self.wait_flush()
        self.assertEqual([self.screen_px(1, y) for y in range(4)], [rgb(r), rgb(r), rgb(g), rgb(b)])
        self.assertEqual([self.screen_px(x, 10) for x in range(10, 14)], [rgb(r), rgb(r), rgb(g), rgb(b)])

    def test_last_rect_ends_an_update(self):
        srv = self.cast()
        srv.update(srv.raw(10, 10, 4, 4, 0xF800), srv.last_rect(), n=0xFFFF)
        self.wait_flush()
        self.assertEqual(self.screen_px(11, 11), rgb(0xF800))
        self.assertEqual(self.state()["state"], ON)

    def test_letterbox_1920x1080(self):   # s = min(floor16(800/1920), floor16(480/1080)) = 0.375: 720x405 at 40,37
        srv = self.cast(w=1920, h=1080)
        srv.update(srv.raw(0, 0, 1920, 16, 0xFFFF))
        self.wait_flush()
        self.assertEqual(self.screen_px(100, 40), rgb(0xFFFF))
        self.assertEqual(self.screen_px(100, 30), (0, 0, 0))
        self.assertEqual(self.screen_px(20, 40), (0, 0, 0))
        self.assertEqual((self.screen_px(40, 37), self.screen_px(759, 42), self.screen_px(760, 40)),
                         (rgb(0xFFFF), rgb(0xFFFF), (0, 0, 0)))

    def test_portrait_and_odd_sizes_letterbox(self):   # Review Focus 2
        # 1080x2400: s 0.1875 -> 202x450 at 299,15; the raw column x 1072..1079 lands at screen x 500 (299 + 201)
        srv = self.cast(w=1080, h=2400)
        srv.update(srv.raw(1072, 0, 8, 2400, 0x07E0))
        self.wait_flush()
        g = rgb(0x07E0)
        self.assertEqual([self.screen_px(x, 200) for x in (499, 500, 501)], [(0, 0, 0), g, (0, 0, 0)])
        self.assertEqual([self.screen_px(500, y) for y in (14, 15, 464, 465)], [(0, 0, 0), g, g, (0, 0, 0)])
        self.stop()
        # 1366x768: s 0.5625 -> 768x432 at 16,24; the right edge (1360, 0, 6, 768) lands at x 781..783, nothing at 784
        srv = self.cast(w=1366, h=768)
        srv.update(srv.raw(1360, 0, 6, 768, 0x07E0))
        self.wait_flush()
        self.assertEqual([self.screen_px(x, 300) for x in (780, 781, 783, 784)], [(0, 0, 0), g, g, (0, 0, 0)])
        self.assertEqual([self.screen_px(782, y) for y in (23, 24, 455, 456)], [(0, 0, 0), g, g, (0, 0, 0)])

    def test_desktop_size_and_too_big(self):
        srv = self.cast(w=1600, h=960)
        srv.update(srv.desktop_size(800, 480))
        s = self.wait_state(ON)
        self.assertEqual((s["w"], s["h"]), (800, 480))
        self.assertTrue(srv.wait_for(lambda: ("update", 0, 0, 0, 800, 480) in srv.msgs))
        srv.update(srv.raw(0, 0, 8, 8, 0xFFFF))   # 1:1 now
        self.wait_flush()
        self.assertEqual((self.screen_px(7, 7), self.screen_px(8, 8)), (rgb(0xFFFF), (0, 0, 0)))
        self.stop()
        big = self.server(w=3000, h=2000).start()
        self.start(port=big.port)
        s = self.wait_state(FAILED)
        self.assertEqual((s["why"], s["reason"]), (8, "Desktop 3000x2000 is too big (largest 2560x1600 or the same area)"))

    def test_updates_capped_at_60_per_second(self):   # 1.2.4: 60 (was 30); two in flight keep it at the cap
        srv = self.server()
        srv.auto_update = lambda: srv.raw(0, 0, 1, 1, 0xFFFF)
        srv.start()
        self.start(port=srv.port)
        self.wait_state(ON)
        n0 = srv.count("update")
        time.sleep(1.0)
        self.assertTrue(30 <= srv.count("update") - n0 <= 61, srv.count("update") - n0)

    def test_requests_pipelined_without_continuous_updates(self):   # 1.2.4: 2 in flight, the next at each update's header
        srv = self.cast()
        self.assertTrue(srv.wait_for(lambda: srv.count("update") == 2))
        time.sleep(0.3)
        self.assertEqual([m[1] for m in srv.msgs if m[0] == "update"], [0, 1])   # the whole desktop, then an incremental
        for i in range(3):
            srv.update(srv.raw(4 * i, 0, 4, 4, 0xF800))
        time.sleep(0.3)
        self.assertEqual(srv.count("update"), 5)   # one more per update: never more than 2 ahead
        self.assertFalse([m for m in srv.msgs if m[0] == "cu"])
        srv.update(srv.desktop_size(640, 400), srv.raw(0, 0, 16, 16, 0x07E0))   # mid-stream, with requests in flight
        self.assertTrue(srv.wait_for(lambda: ("update", 0, 0, 0, 640, 400) in srv.msgs))
        self.wait_flush()
        s = self.wait_state(ON)
        self.assertEqual((s["w"], s["h"], self.screen_px(25, 8)), (640, 400, rgb(0x07E0)))   # x19/16: 760x475 at 20,2

    def test_continuous_updates_negotiated_and_used(self):   # 1.2.4
        srv = self.server()
        srv.cu = True
        srv.start()
        self.start(port=srv.port)
        self.wait_state(ON)
        self.assertTrue(srv.wait_for(lambda: ("cu", 1, 0, 0, 800, 480) in srv.msgs))
        time.sleep(0.2)
        n0 = srv.count("update")
        for i in range(5):   # updates nobody asked for land, and no more requests go
            srv.update(srv.raw(10 * i, 0, 4, 4, 0xF800))
        self.wait_flush()
        self.assertEqual(self.screen_px(41, 1), rgb(0xF800))
        self.assertEqual(srv.count("update"), n0)
        srv.update(srv.desktop_size(640, 400), srv.raw(0, 0, 16, 16, 0x07E0))   # off, then on for the new size
        self.assertTrue(srv.wait_for(lambda: ("cu", 1, 0, 0, 640, 400) in srv.msgs))
        self.assertEqual([m for m in srv.msgs if m[0] == "cu"],
                         [("cu", 1, 0, 0, 800, 480), ("cu", 0, 0, 0, 640, 400), ("cu", 1, 0, 0, 640, 400)])
        self.assertEqual((srv.count("update"), srv.msgs.count(("update", 0, 0, 0, 640, 400))), (n0 + 1, 1))
        srv.update(srv.raw(16, 0, 16, 16, 0xF800))
        self.wait_flush()
        s = self.wait_state(ON)
        self.assertEqual((s["w"], s["h"], self.screen_px(25, 8), self.screen_px(45, 8)), (640, 400, rgb(0x07E0), rgb(0xF800)))
        self.assertEqual(srv.count("update"), n0 + 1)

    def test_stats_line_and_power_save(self):   # 1.2.4: p4sim logs the stats every 1 s (the board 10 s)
        srv = self.cast()
        srv.update(srv.raw(0, 0, 4, 4, 0xF800), srv.copyrect(8, 0, 4, 4, 0, 0), srv.tight_fill(16, 0, 4, 4, 0x07E0),
                   srv.tight_jpeg(0, 16, 16, 16), srv.tight_basic(32, 0, 8, 8, solid(8, 8, 0x001F)))
        time.sleep(1.3)
        self.stop()
        self.proc.kill()
        self.proc.wait()
        err = self.proc.stderr.read()
        err = err.decode() if isinstance(err, bytes) else err
        self.assertIn("rects jpeg 1 zlib 1 raw 1 copy 1 fill 1; requests", err)
        self.assertRegex(err, r"cast stats: \d+\.\d updates/s, \d+ rects/s, \d+ KB/s; time in net \d+%, decode \d+%, blit \d+%")
        self.assertEqual((err.count("wifi: power save off"), err.count("wifi: power save back")), (1, 1))

    def test_bad_server_data_fails_cleanly(self):   # Review Focus 3
        def fails(srv, why=9, reason=None):
            s = self.wait_state(FAILED)
            self.assertEqual(s["why"], why)
            if reason:
                self.assertEqual(s["reason"], reason)
            self.alive()
            srv.close()
        srv = self.cast()
        srv.update(srv.raw(790, 470, 20, 20, 0xFFFF), wait=False)
        fails(srv, reason="Bad rectangle from the server")
        srv = self.cast()
        srv.update(srv.copyrect(0, 0, 20, 20, 790, 470), wait=False)   # its source outside
        fails(srv, reason="Bad rectangle from the server")
        srv = self.cast()
        srv.update(srv.rect(0, 0, 16, 16, 5, b"\x00" * 64), wait=False)   # Hextile: not asked for
        fails(srv, reason="Unexpected encoding 5")
        srv = self.cast()
        srv.send(b"\x07")
        fails(srv, reason="Unexpected message 7")
        srv = self.server()
        srv.name_len = 0xFFFFFFFF
        srv.start()
        self.start(port=srv.port)
        fails(srv)
        srv = self.cast()   # a 4 GB cut text: skipped as it comes; the server gives up after 1 MB: lost, not a crash
        srv.send(b"\x03\x00\x00\x00" + struct.pack(">I", 0xFFFFFFFF) + bytes(1 << 20))
        srv.drop()
        self.wait_state(CONNECTING, why=10)   # reconnecting
        self.alive()

    def test_server_bell_cut_text_and_colour_map_are_skipped(self):
        srv = self.cast()
        srv.send(b"\x02" + b"\x03\x00\x00\x00" + struct.pack(">I", 10) + b"0123456789" +
                 b"\x01\x00" + struct.pack(">HH", 0, 2) + bytes(12))
        srv.update(srv.raw(100, 100, 4, 4, 0xF800))
        self.wait_flush()
        self.assertEqual(self.screen_px(101, 101), rgb(0xF800))
        self.assertEqual(self.state()["state"], ON)

    def test_stop_while_on_gives_the_screen_back(self):
        srv = self.cast()
        srv.update(srv.raw(0, 0, 800, 480, 0xF800))
        self.wait_flush()
        self.assertEqual(self.screen_px(1, 470), rgb(0xF800))   # the whole screen: no key bar during a cast
        self.assertEqual(self.stop()["why"], 11)
        self.assertEqual(self.screen_px(1, 455), rgb(0x18E3))   # the key bar is back
        self.assertEqual(self.screen_px(400, 200), (0, 0, 0))

    def test_mid_session_desktop_size_zero_or_too_big_fails_size(self):
        for w, h in ((0, 0), (3000, 2000)):
            srv = self.cast()
            srv.update(srv.desktop_size(w, h), wait=False)
            s = self.wait_state(FAILED)
            self.assertEqual((s["why"], s["reason"]), (8, "Desktop %dx%d is too big (largest 2560x1600 or the same area)" % (w, h)))
            self.alive()
            srv.close()

    def test_desktop_name_of_63_and_64_bytes(self):
        for n in (63, 64):
            srv = self.cast(name=b"N" * n)
            self.assertEqual(self.state()["name"], "N" * 63)
            srv.update(srv.raw(0, 0, 4, 4, 0xF800))   # the rest of a long name was skipped exactly
            self.wait_flush()
            self.assertEqual(self.screen_px(1, 1), rgb(0xF800))
            self.stop()

    def test_huge_security_failure_reason_fails_protocol(self):
        srv = self.server(security=(2,), password="cast")
        srv.reason_len = 0xFFFFFFFF
        srv.start()
        self.start(port=srv.port, password=b"nope")
        s = self.wait_state(FAILED)
        self.assertEqual((s["why"], s["reason"]), (9, "Bad reason from the server"))
        self.alive()


class P4VncInput(P4Vnc):
    """Touch as the mouse, keys, the top-left exit and reconnecting, on a 1600x960 cast: screen (x, y) is remote (2x, 2y)."""
    def setUp(self):
        super().setUp()
        self.srv = self.cast(w=1600, h=960)

    def pointers(self):
        self.link.pump(0.3)
        return [m[1:] for m in list(self.srv.msgs) if m[0] == "pointer"]

    def test_tap_is_a_left_click(self):
        self.cmd("touch 0 1 400 300"); self.cmd("touch 0 0 400 300")
        self.assertEqual(self.pointers(), [(1, 800, 600), (0, 800, 600)])

    def test_hold_is_a_right_click(self):
        self.cmd("touch 0 1 400 300"); time.sleep(0.7); self.cmd("touch 0 0 400 300")
        self.assertEqual(self.pointers(), [(4, 800, 600), (0, 800, 600)])

    def test_drag_holds_the_left_button(self):
        self.cmd("touch 0 1 100 100")
        for x in range(110, 201, 10):
            self.cmd("touch 0 1 %d 100" % x)
            time.sleep(0.04)
        self.cmd("touch 0 0 200 100")
        p = self.pointers()
        self.assertEqual((p[0], p[-1]), ((1, 200, 200), (0, 400, 200)))
        self.assertGreater(len(p), 2)
        self.assertEqual({m[0] for m in p[1:-1]}, {1})

    def test_two_finger_drag_scrolls(self):
        for line in ("touch 0 1 400 300", "touch 1 1 450 300", "touch 0 1 400 255", "touch 1 1 450 255",
                     "touch 1 0 450 255", "touch 0 0 400 255"):
            self.cmd(line)
        self.assertEqual([m[0] for m in self.pointers()], [16, 0, 16, 0])

    def test_two_finger_sideways_scrolls_the_other_way(self):   # fingers left: wheel right (64)
        for line in ("touch 0 1 400 300", "touch 1 1 450 300", "touch 0 1 380 300", "touch 1 1 430 300",
                     "touch 0 0 380 300", "touch 1 0 430 300"):
            self.cmd(line)
        self.assertEqual([m[0] for m in self.pointers()], [64, 0])

    def test_corner_hold_stops_and_sends_nothing(self):
        self.cmd("touch 0 1 10 10"); time.sleep(2.4)
        s = self.wait_state(IDLE); self.assertEqual(s["why"], 12); self.assertEqual(self.pointers(), [])
        self.cmd("touch 0 0 10 10")

    def test_short_corner_press_is_a_click(self):
        self.cmd("touch 0 1 10 10"); time.sleep(0.1); self.cmd("touch 0 0 10 10")
        self.assertEqual(self.pointers(), [(1, 20, 20), (0, 20, 20)])
        self.assertEqual(self.state()["state"], ON)

    def test_vnc_key_sends_key_events_and_naks_when_not_on(self):
        self.link.request(VNC_KEY, struct.pack("<IB", 0xFF0D, 1))
        self.assertTrue(self.srv.wait_for(lambda: ("key", 1, 0xFF0D) in self.srv.msgs))
        self.stop()
        with self.assertRaises(cz.Nak):
            self.link.request(VNC_KEY, struct.pack("<IB", 0xFF0D, 1))

    def test_server_drop_reconnects(self):
        self.srv.drop()
        s = self.wait_state(CONNECTING, secs=2)
        self.assertEqual((s["why"], s["reason"]), (10, "Lost Fake PC: reconnecting"))
        self.wait_state(ON, secs=4)
        self.assertEqual(self.srv.connections, 2)

    def test_server_gone_fails_after_the_retry_window(self):   # VNC_RETRY_S 3 in p4sim
        self.srv.close()
        s = self.wait_state(FAILED, secs=8)
        self.assertEqual((s["why"], s["reason"]), (10, "Lost Fake PC"))

    def test_security_failure_on_a_retry_fails_at_once(self):
        self.srv.security = (16,)   # the next connection offers nothing we speak
        self.srv.drop()
        s = self.wait_state(FAILED, secs=3)
        self.assertEqual(s["why"], 7)

    def test_wifi_off_mid_cast_fails_at_once(self):   # Review Focus 5
        self.cmd("wifi 1", True); self.srv.drop()
        s = self.wait_state(FAILED, secs=2); self.assertEqual(s["why"], 1)

    def test_corner_press_left_by_a_stopped_cast_is_forgotten(self):   # review fix 1
        self.cmd("touch 0 1 10 10")
        self.stop()
        self.start(port=self.srv.port)
        self.wait_state(ON)
        time.sleep(2.3)
        self.assertEqual(self.state()["state"], ON)

    def test_drag_left_by_a_stopped_cast_is_forgotten(self):   # review fix 1
        self.cmd("touch 0 1 100 100"); self.cmd("touch 0 1 200 100")
        self.stop()
        self.start(port=self.srv.port)
        self.wait_state(ON)
        n0 = len(self.pointers())
        self.cmd("touch 0 0 200 100")
        self.assertEqual(self.pointers()[n0:], [])

    def test_stop_mid_drag_releases_the_button_and_keys(self):   # review fix 3
        self.link.request(VNC_KEY, struct.pack("<IB", 0xFFE1, 1))   # shift held
        self.cmd("touch 0 1 100 100"); self.cmd("touch 0 1 200 100")
        self.assertEqual(self.pointers()[0][0], 1)
        self.stop()
        self.assertTrue(self.srv.wait_for(lambda: ("key", 0, 0xFFE1) in self.srv.msgs))
        self.assertEqual(self.pointers()[-1], (0, 200, 200))   # where the button was last reported

    def test_stop_with_the_queue_full_of_keys_completes(self):   # fix round 2: releases win, never a hang
        self.link.request(VNC_KEY, struct.pack("<IB", 0xFFE1, 1))   # shift held
        for i in range(40):   # not waited for: they pile up in the queue
            self.link.send(VNC_KEY, struct.pack("<IB", 0x61 + i % 26, 1))
        self.link.send(VNC_STOP, b"")
        self.assertEqual(self.wait_state(IDLE)["why"], 11)
        self.alive()
        self.assertTrue(self.srv.wait_for(lambda: ("key", 0, 0xFFE1) in self.srv.msgs))

    def test_a_failed_cast_still_releases_the_button(self):   # fix round 2: the task's own end flushes the releases
        self.cmd("touch 0 1 100 100"); self.cmd("touch 0 1 200 100")
        self.assertEqual(self.pointers()[0][0], 1)
        self.srv.send(b"\x07")
        self.assertEqual(self.wait_state(FAILED)["why"], 9)
        self.assertEqual(self.pointers()[-1], (0, 200, 200))

    def test_a_flood_of_wheel_steps_keeps_the_releases(self):   # review fix 2: 210 events at once, 32 slots
        for line in ("touch 0 1 400 300", "touch 1 1 450 300", "touch 0 1 200 4300"):
            self.cmd(line)
        self.link.request(VNC_KEY, struct.pack("<IB", 0x61, 1))
        self.link.request(VNC_KEY, struct.pack("<IB", 0x61, 0))
        self.assertTrue(self.srv.wait_for(lambda: ("key", 0, 0x61) in self.srv.msgs))
        p = self.pointers()
        self.assertEqual(p[-1][0], 0)
        self.assertLessEqual(len(p), 210)
        self.assertIn(("key", 1, 0x61), self.srv.msgs)

    def test_stop_while_reconnecting(self):
        self.srv.close()
        self.wait_state(CONNECTING, secs=2)
        self.assertEqual(self.stop()["why"], 11)


class P4VncDecode(P4Vnc):
    """Tight and ZRLE on an 800x480 cast (1:1)."""
    def setUp(self):
        super().setUp()
        self.srv = self.cast()

    def test_tight_fill_basic_palette_and_jpeg(self):
        s = self.srv
        s.update(s.tight_fill(0, 0, 50, 50, 0x07E0),
                 s.tight_basic(100, 0, 40, 40, solid(40, 40, 0x001F)),                                # copy, zlib, stream 0
                 s.tight_basic(200, 0, 40, 40, checker(40, 40, 0xFFFF, 0), palette=[0xFFFF, 0]),      # 1 bpp
                 s.tight_basic(300, 0, 20, 20, stripes(20, 20, 5), palette=FIVE),                     # 1 byte per pixel
                 s.tight_basic(400, 0, 2, 2, solid(2, 2, 0xF800)),                                    # 8 bytes: no zlib
                 s.tight_jpeg(500, 0, 64, 32))
        self.wait_flush()
        self.assertEqual((self.screen_px(10, 10), self.screen_px(49, 49), self.screen_px(50, 50)), (rgb(0x07E0), rgb(0x07E0), (0, 0, 0)))
        self.assertEqual((self.screen_px(110, 10), self.screen_px(139, 39)), (rgb(0x001F), rgb(0x001F)))
        self.assertEqual((self.screen_px(200, 0), self.screen_px(201, 0), self.screen_px(239, 39), self.screen_px(240, 0)),
                         (rgb(0xFFFF), (0, 0, 0), rgb(0xFFFF), (0, 0, 0)))
        self.assertEqual([self.screen_px(x, 19) for x in (300, 304, 308, 312, 319)], [rgb(c) for c in FIVE])
        self.assertEqual((self.screen_px(400, 0), self.screen_px(401, 1)), (rgb(0xF800), rgb(0xF800)))
        self.assertEqual((self.screen_px(510, 10), self.screen_px(563, 31), self.screen_px(564, 31)), (rgb(0xF81F), rgb(0x07FF), (0, 0, 0)))
        self.assertEqual(self.state()["state"], ON)

    def test_tight_jpeg_mcu_padding(self):   # p4sim's decoder pads like esp_driver_jpeg: 4:4:4 to 8, 4:2:0 to 16
        s = self.srv
        s.update(s.tight_jpeg(0, 0, 36, 20, samp=0x11),     # out 40 x 24
                 s.tight_jpeg(100, 0, 36, 20, samp=0x22),   # out 48 x 32
                 s.tight_jpeg(200, 0, 36, 20, samp=0x21))   # out 48 x 24
        self.wait_flush()
        row = lambda y: rgb(0x07FF if y & 1 else 0xF81F)   # each row its own colour: a wrong stride shows; padding green
        for ox in (0, 100, 200):
            self.assertEqual([self.screen_px(ox + x, y) for y in (0, 1, 18, 19) for x in (0, 35)], [row(y) for y in (0, 1, 18, 19) for _ in (0, 35)])
            self.assertEqual((self.screen_px(ox + 36, 1), self.screen_px(ox, 20)), ((0, 0, 0), (0, 0, 0)))

    def test_tight_jpeg_sizes_esp_driver_jpeg_refused(self):   # live 1.2.1: "Bad JPEG" ~19 s into a droidVNC-NG cast
        """esp_driver_jpeg refuses a SOF whose width x height isn't a multiple of 8 (a 37x5 rect, say); the board
        rewrites such a SOF to the MCU-padded size (the same MCUs), so these decode, every row in its place."""
        s = self.srv
        sizes = [(37, 5, 0x22), (9, 3, 0x11), (13, 7, 0x21), (1, 1, 0x22), (15, 17, 0x22), (33, 9, 0x21), (7, 31, 0x11)]
        s.update(*[s.tight_jpeg(60 * i, 100, w, h, samp=sp) for i, (w, h, sp) in enumerate(sizes)])
        self.wait_flush()
        row = lambda y: rgb(0x07FF if y & 1 else 0xF81F)
        for i, (w, h, sp) in enumerate(sizes):
            ox = 60 * i
            want = [row(y) for y in sorted({0, h - 1}) for _ in sorted({0, w - 1})]
            self.assertEqual([self.screen_px(ox + x, 100 + y) for y in sorted({0, h - 1}) for x in sorted({0, w - 1})], want, (w, h, sp))
            self.assertEqual((self.screen_px(ox + w, 100), self.screen_px(ox, 100 + h)), ((0, 0, 0), (0, 0, 0)), (w, h, sp))
        self.assertEqual(self.state()["state"], ON)
        self.assertEqual(len([m for m in s.msgs if m[0] == "encodings"]), 1)   # JPEG stays on

    def test_a_bad_jpeg_turns_jpeg_off_and_the_cast_stays_on(self):
        s = self.srv
        s.update(s.raw(0, 0, 10, 10, 0x001F))
        n0 = len(s.msgs)
        s.update(s.tight_jpeg(0, 0, 16, 16, s.jpeg(16, 16, nf=1)),   # gray: the decoder refuses it (RGB565 out)
                 s.raw(20, 0, 10, 10, 0xF800))                       # the rest of the update still lands
        self.assertTrue(s.wait_for(lambda: len([m for m in s.msgs if m[0] == "encodings"]) == 2))
        after = s.msgs[n0:]
        enc = [m[1] for m in after if m[0] == "encodings"]
        self.assertEqual(enc, [[7, 16, 1, 0, -223, -224, -313, -312, -250]])   # no JPEG quality: Tight sends zlib
        k = next(i for i, m in enumerate(after) if m[0] == "encodings")
        self.assertEqual(next(m for m in after[k:] if m[0] == "update"), ("update", 0, 0, 0, 800, 480))   # the whole desktop
        s.update(s.tight_jpeg(0, 0, 8, 8, b"\x00\x01" + bytes(20)))   # one still in flight: tolerated, nothing sent again
        self.wait_flush()
        self.assertEqual((self.state()["state"], self.screen_px(25, 5)), (ON, rgb(0xF800)))
        self.assertEqual(len([m for m in s.msgs if m[0] == "encodings"]), 2)
        self.proc.kill()
        self.proc.wait()
        self.assertEqual(self.proc.stderr.read().count("cast JPEG refused"), 1)   # 1.2.3: only the first is logged

    def test_odd_widths_tight_1bpp_and_zrle_packed_palettes(self):   # rows padded to a byte at widths not a multiple of 8
        s = self.srv
        p = lambda *c: b"".join(struct.pack("<H", v) for v in c)

        def packed(idx, w, bits):
            out = b""
            for j in range(len(idx) // w):
                v = 0
                for i, k in enumerate(idx[j * w:(j + 1) * w]):
                    v = v << bits | k
                n = (w * bits + 7) // 8
                out += (v << (n * 8 - w * bits)).to_bytes(n, "big")
            return out
        s.update(s.tight_basic(0, 0, 36, 10, checker(36, 10, 0xFFFF, 0x001F), palette=[0xFFFF, 0x001F]))
        i3 = [(x + y) % 3 for y in range(8) for x in range(36)]
        i5 = [(x + y) % 5 for y in range(8) for x in range(36)]
        s.update(s.zrle(100, 0, 100, 8, [b"\x01" + p(0xF800), b"\x03" + p(*FIVE[:3]) + packed(i3, 36, 2)]),
                 s.zrle(100, 20, 100, 8, [b"\x01" + p(0xF800), b"\x05" + p(*FIVE) + packed(i5, 36, 4)]))
        self.wait_flush()
        cb = lambda x, y: rgb(0xFFFF if (x + y) % 2 == 0 else 0x001F)
        self.assertEqual([self.screen_px(x, y) for x, y in ((0, 0), (35, 0), (34, 9), (35, 9))], [cb(x, y) for x, y in ((0, 0), (35, 0), (34, 9), (35, 9))])
        pts = ((0, 0), (1, 0), (35, 0), (34, 7), (35, 7))
        self.assertEqual([self.screen_px(164 + x, y) for x, y in pts], [rgb(FIVE[(x + y) % 3]) for x, y in pts])
        self.assertEqual([self.screen_px(164 + x, 20 + y) for x, y in pts], [rgb(FIVE[(x + y) % 5]) for x, y in pts])
        self.assertEqual(self.screen_px(163, 0), rgb(0xF800))

    def test_tight_stream_continues_and_resets(self):
        s = self.srv
        noise = [(i * 7919 + (i >> 3) * 104729) & 0xFFFF for i in range(32 * 32)]
        r1 = s.tight_basic(0, 0, 32, 32, noise, stream=1)
        r2 = s.tight_basic(100, 0, 32, 32, noise, stream=1)   # back-references into the first rect's bytes
        self.assertLess(len(r2) * 4, len(r1))
        s.update(r1)
        s.update(r2)
        s.update(s.tight_basic(200, 0, 32, 32, noise, stream=1, reset=0b0010))   # a fresh zlib stream on 1
        self.wait_flush()
        for ox in (0, 100, 200):
            self.assertEqual([self.screen_px(ox + x, y) for x, y in ((0, 0), (31, 0), (5, 17), (31, 31))],
                             [rgb(noise[y * 32 + x]) for x, y in ((0, 0), (31, 0), (5, 17), (31, 31))])
        self.assertEqual(self.state()["state"], ON)

    def test_zrle_tiles(self):
        s = self.srv
        p = lambda *c: b"".join(struct.pack("<H", v) for v in c)
        raw = b"\x00" + b"".join(p(0x07E0 if x < 32 else 0x001F) for y in range(64) for x in range(64))   # 64x64
        sol = b"\x01" + p(0xF800)                                                                       # 36x64
        pal = b"\x02" + p(0xFFFF, 0x001F) + bytes([0x00, 0x00, 0x00, 0x00, 0xFF, 0xFF, 0xFF, 0xFF]) * 6  # 64x6, 1 bit
        rle = b"\x80" + p(0xFFE0) + bytes([99]) + p(0x07FF) + bytes([115])                              # 36x6: 100 + 116
        s.update(s.zrle(0, 0, 100, 70, [raw, sol, pal, rle]))
        # a second rect on the same stream: palette RLE, 40x40 = 300 red, 1 green, 1299 blue
        prle = bytes([128 + 3]) + p(0xF800, 0x07E0, 0x001F) + bytes([0x80, 255, 44, 0x01, 0x82, 255, 255, 255, 255, 255, 23])
        s.update(s.zrle(200, 0, 40, 40, [prle]))
        self.wait_flush()
        self.assertEqual([self.screen_px(x, y) for x, y in ((10, 10), (50, 10), (80, 10), (99, 63), (10, 66), (40, 66), (74, 64), (70, 68))],
                         [rgb(c) for c in (0x07E0, 0x001F, 0xF800, 0xF800, 0xFFFF, 0x001F, 0xFFE0, 0x07FF)])
        self.assertEqual((self.screen_px(100, 10), self.screen_px(10, 70)), ((0, 0, 0), (0, 0, 0)))
        self.assertEqual([self.screen_px(x, y) for x, y in ((200, 0), (219, 7), (220, 7), (221, 7), (239, 39))],
                         [rgb(c) for c in (0xF800, 0xF800, 0x07E0, 0x001F, 0x001F)])
        self.assertEqual(self.state()["state"], ON)

    def test_bad_tight_and_zrle_data_fail_cleanly(self):   # Review Focus 3
        p = lambda *c: b"".join(struct.pack("<H", v) for v in c)
        cases = [
            (lambda s: s.rect(0, 0, 8, 8, 7, b"\xA0"), "Bad Tight data"),
            (lambda s: s.rect(0, 0, 40, 40, 7, b"\x00\xFF\xFF\xFF"), "Compressed data too big"),   # 0x3FFFFF
            (lambda s: s.rect(0, 0, 40, 40, 7, b"\x90\xFF\xFF\xFF"), "Compressed data too big"),   # a JPEG that long
            (lambda s: s.rect(0, 0, 3, 3, 7, b"\x40\x01\x04" + p(*FIVE) + bytes([0, 1, 2, 3, 4, 7, 0, 1, 2])),
             "Bad Tight data"),                                                                     # index 7 of 5
            (lambda s: s.rect(0, 0, 8, 8, 7, b"\x40\x02"), "Tight gradient filter isn't supported"),
            (lambda s: s.zrle(0, 0, 8, 8, [b"\x11"]), "Bad ZRLE data"),                                # subencoding 17
            (lambda s: s.zrle(0, 0, 8, 8, [b"\x82" + p(0, 0xFFFF) + b"\x80\x40"]), "Bad ZRLE data"),   # a run of 65 in 64
            (lambda s: s.zrle(0, 0, 8, 8, [b"\x82" + p(0, 0xFFFF) + b"\x02"]), "Bad ZRLE data"),       # index 2 of 2
            (lambda s: s.rect(0, 0, 8, 8, 16, struct.pack(">I", (8 << 20) + 1)), "Compressed data too big"),
            (lambda s: s.rect(0, 0, 8, 8, 16, struct.pack(">I", 4) + b"\x78\x9c\x00\x00"), "Bad compressed data from the server"),
        ]
        srv = self.srv
        for build, reason in cases:
            srv.update(build(srv), wait=False)
            st = self.wait_state(FAILED)
            self.assertEqual((st["why"], st["reason"]), (9, reason))
            self.alive()
            srv.close()
            srv = self.cast()


class P4VncListen(P4Vnc):
    """Accept casts (CAPS vnc_listen, bit 31): the board listens (p4sim: any free port, "lport"; first byte 2 s, the
    prompt 3 s) and a FakeRFB dials it (VNC's reverse connection)."""
    def listen(self, on=True):
        self.link.request(VNC_LISTEN, bytes([on]))
        return self.wait_lport(on)

    def lport(self):
        return int(self.cmd("lport", True).split()[1])

    def wait_lport(self, up, secs=2.0):
        deadline = time.monotonic() + secs
        while bool(self.lport()) != up:
            self.assertLess(time.monotonic(), deadline, "the listener never went %s" % ("up" if up else "down"))
            time.sleep(0.05)
        return self.lport()

    def dial(self, **kw):   # a FakeRFB connected to the board
        return self.server(**kw).dial(self.lp)

    def allowed(self, payload=b"\x00"):
        p = self.link.request(VNC_ALLOWED, payload, VNC_ALLOWED_R)
        out, k = [], 1
        for _ in range(p[0]):
            out.append(p[k + 1:k + 1 + p[k]].decode())
            k += 1 + p[k]
        return out

    def refused_at_once(self):   # a raw connection the board closes at once (or never accepts)
        try:
            c = socket.create_connection(("127.0.0.1", self.lp), timeout=2)
        except ConnectionRefusedError:
            return True
        with c:
            c.settimeout(1.5)
            try:
                return c.recv(1) == b""
            except ConnectionResetError:
                return True

    def setUp(self):
        super().setUp()
        self.lp = self.listen()
        self.collect_unasked((VNC_STATE,), 0.5)   # the listening bit's VNC_STATE

    def test_caps_bit_31_and_the_switch(self):
        bits = struct.unpack_from("<I", self.link.request(cz.CAPS, b"", cz.CAPS_R), 16)[0]
        self.assertTrue(bits >> 31 & 1)
        self.listen(False)
        with self.assertRaises(ConnectionRefusedError):   # off: nothing listens
            socket.create_connection(("127.0.0.1", self.lp), timeout=2)
        self.lp = self.listen()
        with self.assertRaisesRegex(cz.Nak, "bad length"):
            self.link.request(VNC_LISTEN, b"")

    def test_unknown_peer_asks_and_deny_closes(self):
        srv = self.dial()
        s = self.wait_state(ASKING)
        self.assertEqual((s["host"], s["name"], s["port"], s["flags"]), ("127.0.0.1", "Fake PC", 0, 2 | 4))   # in, listening
        self.assertEqual(self.screen_px(800 * 2 // 3 + 30, 400), rgb(0x055D))   # the prompt's Always allow button
        self.link.request(VNC_APPROVE, b"\x00")
        s = self.wait_state(IDLE, 13)
        self.assertEqual((s["host"], s["flags"]), ("127.0.0.1", 6))
        self.assertTrue(srv.wait_for(lambda: srv.client is None))   # closed
        self.assertEqual([m[0] for m in srv.msgs], ["version", "security"])   # nothing asked of it: no pixfmt, no update
        self.assertEqual(self.screen_px(1, 455), rgb(0x18E3))   # the screen is cydscreen's again
        with self.assertRaisesRegex(cz.Nak, "out of range"):
            self.link.request(VNC_APPROVE, b"\x01")   # nothing to answer

    def test_no_answer_denies(self):
        srv = self.dial()
        self.wait_state(ASKING)
        self.assertEqual(self.wait_state(IDLE, 13, secs=6)["reason"], "")
        self.assertTrue(srv.wait_for(lambda: srv.client is None))

    def test_allow_once_casts_and_asks_again(self):
        srv = self.dial()
        self.wait_state(ASKING)
        with self.assertRaisesRegex(cz.Nak, "out of range"):
            self.link.request(VNC_APPROVE, b"\x03")
        with self.assertRaisesRegex(cz.Nak, "bad length"):
            self.link.request(VNC_APPROVE, b"")
        self.link.request(VNC_APPROVE, b"\x01")
        s = self.wait_state(ON)
        self.assertEqual((s["w"], s["h"], s["name"], s["host"], s["flags"]), (800, 480, "Fake PC", "127.0.0.1", 6))
        self.assertTrue(srv.wait_for(lambda: ("update", 0, 0, 0, 800, 480) in srv.msgs))
        srv.update(srv.raw(0, 0, 20, 20, 0xF800))
        self.wait_flush()
        self.assertEqual(self.screen_px(5, 5), rgb(0xF800))
        self.assertEqual(self.stop()["why"], 11)
        self.assertEqual(self.allowed(), [])
        self.dial()
        self.wait_state(ASKING)   # asked again

    def test_allow_always_starts_at_once_next_time_and_forget(self):
        self.dial()
        self.wait_state(ASKING)
        self.link.request(VNC_APPROVE, b"\x02")
        self.wait_state(ON)
        self.assertEqual(self.allowed(), ["127.0.0.1|Fake PC"])
        self.stop()
        self.dial()
        states, deadline = [], time.monotonic() + 3
        while time.monotonic() < deadline and ON not in [p[0] for p in states]:
            states += self.collect_unasked((VNC_STATE,), 0.5)[0]
        self.assertEqual([p[0] for p in states], [CONNECTING, ON])   # never asked
        self.stop()
        self.dial(name=b"Other PC")   # the same address, another desktop name: asked
        self.wait_state(ASKING)
        self.link.request(VNC_APPROVE, b"\x02")
        self.wait_state(ON)
        self.stop()
        self.assertEqual(self.allowed(), ["127.0.0.1|Fake PC", "127.0.0.1|Other PC"])
        self.assertEqual(self.allowed(b"\x01\x00"), ["127.0.0.1|Other PC"])
        for payload, why in ((b"\x01\x05", "out of range"), (b"\x03", "out of range"), (b"", "bad length"),
                             (b"\x01", "bad length"), (b"\x00\x00", "bad length")):
            with self.assertRaisesRegex(cz.Nak, why):
                self.link.request(VNC_ALLOWED, payload)
        self.assertEqual(self.allowed(b"\x02"), [])
        self.dial()
        self.wait_state(ASKING)   # forgotten: asked again

    def test_eight_allowed_at_most_oldest_dropped(self):
        for i in range(9):
            self.dial(name=b"PC %d" % i)
            self.wait_state(ASKING)
            self.link.request(VNC_APPROVE, b"\x02")
            self.wait_state(ON)
            self.stop()
        self.assertEqual(self.allowed(), ["127.0.0.1|PC %d" % i for i in range(1, 9)])

    def test_touch_answers_the_prompt_and_nothing_reaches_the_server(self):
        srv = self.dial()
        self.wait_state(ASKING)
        self.cmd("touch 0 1 100 400"); self.cmd("touch 0 0 400 400")   # started on Deny, lifted on Allow: no answer
        self.cmd("touch 0 1 400 200"); self.cmd("touch 0 0 400 200")   # not on a button
        self.link.pump(0.3)
        self.assertEqual(self.state()["state"], ASKING)
        self.cmd("touch 0 1 400 400"); self.cmd("touch 0 0 405 400")   # Allow this time
        self.wait_state(ON)
        self.link.pump(0.3)
        self.assertEqual([m for m in srv.msgs if m[0] == "pointer"], [])
        self.assertEqual(self.allowed(), [])

    def test_a_second_connection_is_refused_while_asking_or_casting(self):
        self.dial()
        self.wait_state(ASKING)
        self.assertTrue(self.refused_at_once())
        self.link.request(VNC_APPROVE, b"\x01")
        self.wait_state(ON)
        self.assertTrue(self.refused_at_once())
        self.assertEqual(self.state()["state"], ON)

    def untouched(self, secs):   # no VNC_STATE comes for secs, and the screen and state are as before
        before = self.screen()
        self.assertEqual(self.collect_unasked((VNC_STATE,), secs)[0], [])
        self.assertEqual((self.screen(), self.state()["state"]), (before, IDLE))

    def test_a_silent_or_non_vnc_connection_never_takes_the_screen(self):   # fix round 1: the version peeked first
        for first in (b"", b"GET / HTTP/1.0\r\n\r\n", b"RFB"):
            before = self.screen()
            c = socket.create_connection(("127.0.0.1", self.lp), timeout=5)
            with c:
                t0 = time.monotonic()
                c.sendall(first)
                try:   # closed: at once for junk (reset: its bytes unread), at the deadline (p4sim 2 s) otherwise
                    self.assertEqual(c.recv(1), b"")
                except ConnectionResetError:
                    pass
                self.assertLess(time.monotonic() - t0, 3)
            self.assertEqual((self.screen(), self.state()["state"]), (before, IDLE), first)
            time.sleep(2.1)   # its address cools down

    def test_a_trickling_peer_is_cut_at_the_total_deadline(self):   # fix round 1: one deadline, not one per read
        c = socket.create_connection(("127.0.0.1", self.lp), timeout=5)
        t0 = time.monotonic()
        c.sendall(b"RFB 003.008\n")
        c.settimeout(0.05)
        trickle, eof = [b"\x01", b"\x01", b"\x00", b"\x00", b"\x00", b"\x00"], None
        with c:
            while time.monotonic() - t0 < 8 and eof is None:
                if trickle and time.monotonic() - t0 > 0.8 * (7 - len(trickle)):
                    try:
                        c.sendall(trickle.pop(0))   # a byte every 0.8 s: each under the per-read 2 s
                    except OSError:
                        eof = time.monotonic() - t0
                try:
                    if c.recv(64) == b"":
                        eof = time.monotonic() - t0
                except socket.timeout:
                    pass
                except OSError:
                    eof = time.monotonic() - t0
        self.assertIsNotNone(eof)
        self.assertLess(eof, 3.0)   # p4sim's 2 s from the accept, the board's 10 s
        s = self.wait_state(FAILED)
        self.assertEqual((s["why"], s["reason"]), (9, "The cast from 127.0.0.1 didn't start in time"))

    def test_a_connect_loop_doesnt_hold_the_screen(self):   # fix round 1: peek, 2 s between accepts, a cooldown
        for _ in range(8):
            try:
                with socket.create_connection(("127.0.0.1", self.lp), timeout=1) as c:
                    c.sendall(b"\x16\x03\x01junk")
            except OSError:
                pass
        self.untouched(0.5)
        srv = self.dial()   # its address failed just now (and keeps trying): closed at once, nothing shown
        self.assertTrue(srv.wait_for(lambda: srv.client is None))
        self.untouched(0.5)
        time.sleep(2.0)
        self.dial()   # cooled down
        self.wait_state(ASKING)

    def test_a_denied_address_cools_down(self):
        self.dial()
        self.wait_state(ASKING)
        self.link.request(VNC_APPROVE, b"\x00")
        self.wait_state(IDLE, 13)
        srv = self.dial()
        self.assertTrue(srv.wait_for(lambda: srv.client is None))
        self.assertEqual(self.state()["state"], IDLE)

    def test_switching_off_denies_a_cast_asking_and_the_listening_bit(self):
        self.assertTrue(self.state()["flags"] & 4)
        self.dial()
        self.wait_state(ASKING)
        self.link.request(VNC_LISTEN, b"\x00")
        self.wait_state(IDLE, 13)
        self.wait_lport(False)
        states = self.collect_unasked((VNC_STATE,), 0.5)[0]   # the listening bit's change comes unasked
        self.assertEqual((states[-1][7] & 4 if states else None, self.state()["flags"] & 4), (0, 0))

    def type_keys(self, text):   # typed on cp0's keyboard: VNC_KEY presses (and releases, which the prompt ignores)
        for k in text if isinstance(text, list) else [ord(c) for c in text]:
            self.link.request(VNC_KEY, struct.pack("<IB", k, 1))
            try:
                self.link.request(VNC_KEY, struct.pack("<IB", k, 0))
            except cz.Nak:   # Enter or Esc answered: the prompt is gone (cydscreen drops refused keys)
                pass

    def asks_password(self, srv):   # 1.2.2: ASKING with NEEDPASS, before the desktop name; nothing sent to the server yet
        s = self.wait_state(ASKING)
        self.assertEqual((s["flags"] & 8, s["name"], s["host"]), (8, "", "127.0.0.1"))
        self.assertEqual([m[0] for m in srv.msgs], ["version"])
        return s

    def test_a_password_typed_on_the_keyboard_and_saved_with_always(self):
        srv = self.dial(security=(2,), password="cast")
        self.asks_password(srv)
        self.type_keys("cax")
        self.type_keys([0xFF08])   # BackSpace
        self.type_keys("st")
        self.link.request(VNC_APPROVE, b"\x02\x01\x00")   # always, save, the typed password
        s = self.wait_state(ON)
        self.assertEqual((s["name"], s["flags"] & 8), ("Fake PC", 0))
        self.assertEqual(srv.msgs[1], ("security", 2))
        self.assertEqual(self.allowed(), ["127.0.0.1|Fake PC"])   # no second prompt
        self.stop()
        srv = self.dial(security=(2,), password="cast")   # saved: straight on
        states, deadline = [], time.monotonic() + 3
        while time.monotonic() < deadline and ON not in [p[0] for p in states]:
            states += self.collect_unasked((VNC_STATE,), 0.5)[0]
        self.assertEqual([p[0] for p in states], [CONNECTING, ON])
        self.stop()
        self.allowed(b"\x01\x00")   # forgetting the device forgets its password
        srv = self.dial(security=(2,), password="cast")
        self.asks_password(srv)

    def test_a_password_sent_with_approve_once_is_not_kept(self):
        srv = self.dial(security=(2,), password="cast")
        self.asks_password(srv)
        self.type_keys("wrong")
        self.link.request(VNC_APPROVE, b"\x01\x01\x04cast")   # once: Save means nothing without always
        self.wait_state(ON)
        self.stop()
        self.assertEqual(self.allowed(), [])
        self.asks_password(self.dial(security=(2,), password="cast"))

    def test_the_password_prompt_enter_esc_bad_answers_and_no_answer(self):
        srv = self.dial(security=(2,), password="cast")
        self.asks_password(srv)
        for payload, why in ((b"\x01\x00", "bad length"), (b"\x01\x00\x09" + b"123456789", "bad length"),
                             (b"\x01\x00\x02a\x01", "out of range")):
            with self.assertRaisesRegex(cz.Nak, why):
                self.link.request(VNC_APPROVE, payload)
        self.type_keys("cast")
        self.type_keys([0xFF0D])   # Enter: allowed this time
        self.wait_state(ON)
        self.stop()
        self.asks_password(self.dial(security=(2,), password="cast"))
        self.type_keys([0xFF1B])   # Esc: denied
        self.wait_state(IDLE, 13)
        time.sleep(2.1)   # its address cools down
        t0 = time.monotonic()
        self.asks_password(self.dial(security=(2,), password="cast"))
        self.wait_state(IDLE, 13, secs=6)   # p4sim's 3 s for a typed password (the board's 60 s), then denied
        self.assertGreater(time.monotonic() - t0, 2.5)

    def test_a_wrong_password_fails_and_a_saved_one_that_fails_is_forgotten(self):
        srv = self.dial(security=(2,), password="cast")
        self.asks_password(srv)
        self.link.request(VNC_APPROVE, b"\x02\x01\x04cast")
        self.wait_state(ON)
        self.stop()
        self.dial(security=(2,), password="castpass")   # the server's password changed: the saved one fails
        s = self.wait_state(FAILED, secs=4)
        self.assertEqual((s["why"], s["reason"]), (5, "Authentication failed"))
        time.sleep(2.1)
        self.asks_password(self.dial(security=(2,), password="castpass"))   # forgotten: asked again
        self.link.request(VNC_APPROVE, b"\x01\x00\x04nope")
        self.assertEqual(self.wait_state(FAILED, secs=4)["why"], 5)

    def test_allow_with_no_password_does_nothing(self):   # 1.2.3: Enter, Allow and VNC_APPROVE need a password
        srv = self.dial(security=(2,), password="cast")
        self.asks_password(srv)
        self.type_keys([0xFF0D])   # Enter, nothing typed
        for payload in (b"\x01", b"\x02", b"\x01\x00\x00", b"\x02\x01\x00"):
            with self.assertRaisesRegex(cz.Nak, "out of range"):
                self.link.request(VNC_APPROVE, payload)
        self.cmd("touch 0 1 400 400"); self.cmd("touch 0 0 405 400")   # Allow this time on the board
        self.link.pump(0.3)
        self.assertEqual(self.state()["state"], ASKING)
        self.assertEqual([m[0] for m in srv.msgs], ["version"])
        self.link.request(VNC_APPROVE, b"\x00")   # Deny needs none
        self.wait_state(IDLE, 13)

    def test_a_saved_password_only_for_the_mac_it_was_saved_from(self):   # 1.2.3 ruling
        self.asks_password(self.dial(security=(2,), password="cast"))
        self.link.request(VNC_APPROVE, b"\x02\x01\x04cast")
        self.wait_state(ON)
        self.stop()
        self.cmd("peer 0 2", True)   # another device took that address: asked, its server gets nothing
        self.asks_password(self.dial(security=(2,), password="cast"))
        self.link.request(VNC_APPROVE, b"\x00")
        self.wait_state(IDLE, 13)
        time.sleep(2.1)   # its address cools down
        self.cmd("peer 0 1", True)   # the device it was saved from: straight on
        self.dial(security=(2,), password="cast")
        states, deadline = [], time.monotonic() + 3
        while time.monotonic() < deadline and ON not in [p[0] for p in states]:
            states += self.collect_unasked((VNC_STATE,), 0.5)[0]
        self.assertEqual([p[0] for p in states], [CONNECTING, ON])

    def test_a_relayed_cast_never_saves_its_password(self):   # 1.2.3 ruling: the peer is the board's gateway (cp0)
        self.cmd("peer 1 1", True)
        self.asks_password(self.dial(security=(2,), password="cast"))
        self.assertEqual(self.screen_px(290, 298), (0, 0, 0))   # no Save toggle ("Relayed connection: not saved")
        self.cmd("touch 0 1 300 320"); self.cmd("touch 0 0 300 320")   # where it would be: nothing
        self.link.request(VNC_APPROVE, b"\x02\x01\x04cast")   # always, save
        self.wait_state(ON)
        self.assertEqual(self.allowed(), ["127.0.0.1|Fake PC"])   # allowed, the password not kept
        self.stop()
        self.asks_password(self.dial(security=(2,), password="cast"))
        self.cmd("peer 0 1", True)
        self.link.request(VNC_APPROVE, b"\x00")
        self.wait_state(IDLE, 13)
        time.sleep(2.1)
        srv = self.dial(security=(2,), password="cast")   # on the network now: still nothing saved, asked
        s = self.asks_password(srv)
        self.assertEqual(s["flags"] & 8, 8)
        self.assertEqual(self.screen_px(290, 298), rgb(0x31A6))   # the Save toggle, off

    def test_a_bare_connection_doesnt_wake_it(self):   # 1.2.3: only ASKING or ON wakes the board, not a TCP connect
        self.link.request(cz.SLEEP, bytes([cz.CYD_WAKE_LINK | 4]))
        time.sleep(0.4)
        with socket.create_connection(("127.0.0.1", self.lp), timeout=2) as c:
            c.sendall(b"RFB 003.008\n")   # its version, then silence: CONNECTING until its deadline (2 s here)
            states, deadline = [], time.monotonic() + 1.2
            while time.monotonic() < deadline:
                self.link.pump(0.05)
            states = [p[0] for _, (t, p) in list(self.link.inbox.items()) if t == VNC_STATE]
            self.assertIn(CONNECTING, states)
            self.assertEqual((self.keys, self.cmd("bl", True)), ([], "bl 0"))

    def test_stop_while_asking(self):
        self.dial()
        self.wait_state(ASKING)
        self.assertEqual(self.stop()["why"], 11)

    def test_sleep_keeping_wifi_keeps_listening_and_a_cast_wakes_it(self):   # 1.2.2: SLEEP's CYD_WAKE_KEEP_WIFI
        self.link.request(cz.SLEEP, bytes([cz.CYD_WAKE_LINK | 4]))
        time.sleep(0.4)
        self.assertEqual((self.cmd("bl", True), self.cmd("c6", True), self.lport()), ("bl 0", "c6 2", self.lp))
        self.dial()   # nothing sent by the host: the cast itself wakes the board, and it tells the host (KEY WAKE)
        self.wait(lambda: len(self.keys) >= 2)
        self.assertEqual(self.keys, [(7, True), (7, False)])
        self.assertEqual(self.wait_state(ASKING)["host"], "127.0.0.1")
        self.assertEqual(self.until("bl", "bl 96"), "bl 96")

    def test_sleep_tears_the_listener_down_and_wake_brings_it_back(self):
        self.link.request(cz.SLEEP, bytes([cz.CYD_WAKE_LINK]))
        self.wait_lport(False)
        self.link.request(cz.PING, b"", cz.PONG)   # wakes it
        self.lp = self.wait_lport(True)
        self.dial()
        self.wait_state(ASKING)

    def test_wifi_down_tears_the_listener_down(self):
        self.cmd("wifi 3", True)
        self.wait_lport(False)
        self.cmd("wifi 0", True)
        self.wait_lport(True)

    def test_an_incoming_cast_leaves_the_last_source(self):
        port = free_port()
        self.start(port=port)
        self.wait_state(FAILED)
        self.dial()
        self.wait_state(ASKING)
        self.link.request(VNC_APPROVE, b"\x00")
        self.wait_state(IDLE, 13)
        self.link.request(VNC_START, b"\x00" + struct.pack("<H", 0) + b"\x00\x00")   # resume: the last source dialled
        s = self.wait_state(FAILED)
        self.assertEqual((s["host"], s["port"], s["flags"], s["why"]), ("127.0.0.1", port, 4, 4))   # listening only


# the firmware tests run once, in test_p4_firmware; P4Vnc's once, in P4Vnc
for _n in dir(test_p4_firmware.P4Firmware):
    if _n.startswith("test_") and _n not in P4Vnc.__dict__:
        setattr(P4Vnc, _n, None)
for _n in P4Vnc.__dict__:
    if _n.startswith("test_"):
        for _c in (P4VncInput, P4VncDecode, P4VncListen):
            if _n not in _c.__dict__:
                setattr(_c, _n, None)

if __name__ == "__main__":
    unittest.main()
