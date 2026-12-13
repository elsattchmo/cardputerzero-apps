"""Cast (cydscreen 0.27.0, P4 firmware 1.2.0, CAPS "vnc"): the packets, names, targets and keysyms (cydcast), the held
mirror, the keys forwarded, the control socket's cast-* commands. A plain CYD gets none of it."""
import collections
import json
import os
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "host"))
sys.path.insert(0, os.path.dirname(__file__))
import cydbig                                                  # noqa: E402
import cydcast                                                 # noqa: E402
import cydhome                                                 # noqa: E402
import cydtop                                                  # noqa: E402
from test_cydscreen import FakeCYD, FakePort, Source, cz, frame  # noqa: E402
from test_p4 import FakeP4, P4_FEATURES, vnc_result, vnc_state  # noqa: E402

DRAWN = {cz.RECT, cz.FILL, cz.ZRECT, cz.RAWRECT, cz.JPEG, cz.STATUS, cz.VIEW, cz.BAR}


class Packets(unittest.TestCase):
    def test_start_payload_and_resume(self):
        self.assertEqual(cydcast.start_payload("pc.local", 5901, "cast", True),
                         b"\x08pc.local" + struct.pack("<H", 5901) + b"\x04cast\x01")
        self.assertEqual(cydcast.start_payload("", 0, "", False), b"\x00\x00\x00\x00\x00")

    def test_parse_state_and_result(self):
        st = cydcast.parse_state(vnc_state(3, 6, 1366, 768, 5901, 1, b"pc", b"Desk\x07", b"needs a password"))
        self.assertEqual(st, {"state": "failed", "why": "password", "w": 1366, "h": 768, "port": 5901, "saved_pw": True,
                              "incoming": False, "listening": False, "needs_password": False, "host": "pc", "name": "Desk",
                              "reason": "needs a password", "busy": False})
        self.assertTrue(cydcast.parse_state(vnc_state(1))["busy"])
        st = cydcast.parse_state(vnc_state(4, flags=2, host=b"10.0.0.5", name=b"Desk"))   # Accept casts: asking
        self.assertEqual((st["state"], st["busy"], st["incoming"], st["saved_pw"]), ("asking", True, True, False))
        self.assertTrue(cydcast.parse_state(vnc_state(0, flags=4))["listening"])
        self.assertTrue(cydcast.parse_state(vnc_state(4, flags=2 | 8, host=b"10.0.0.5"))["needs_password"])   # 1.2.2
        self.assertFalse(cydcast.parse_state(vnc_state(1, flags=2 | 8))["needs_password"])   # only while asking
        self.assertEqual(cydcast.approve_payload("always"), b"\x02")
        self.assertEqual(cydcast.approve_payload("once", "cast", True), b"\x01\x01\x04cast")
        self.assertEqual(cydcast.approve_payload("always", "", True), b"\x02\x01\x00")   # save what was typed on the board
        self.assertEqual(cydcast.parse_state(vnc_state(0, 13, flags=2))["why"], "denied")
        self.assertEqual(cydcast.parse_allowed(b"\x02\x0e10.0.0.9|Lap|x\x0b10.0.0.7|\x07P"),
                         [{"addr": "10.0.0.9", "name": "Lap|x"}, {"addr": "10.0.0.7", "name": "P"}])
        self.assertEqual(cydcast.parse_allowed(b"\x00"), [])
        self.assertRaises(ValueError, cydcast.parse_allowed, b"\x01\x05ab")
        self.assertRaises(ValueError, cydcast.parse_state, vnc_state(2, host=b"pc")[:-3])   # cut short
        self.assertEqual(cydcast.parse_result(vnc_result((10, 0, 0, 5), 5900, b"Office", b"office-pc")),
                         {"ip": "10.0.0.5", "port": 5900, "name": "Office", "host": "office-pc"})
        self.assertRaises(ValueError, cydcast.parse_result, vnc_result((10, 0, 0, 5), 5900, b"Office", b"pc")[:-1])

    def test_parse_target(self):
        self.assertEqual(cydcast.parse_target("office-pc"), ("office-pc", 5900))
        self.assertEqual(cydcast.parse_target("10.0.0.5:1"), ("10.0.0.5", 5901))
        self.assertEqual(cydcast.parse_target("10.0.0.5:5999"), ("10.0.0.5", 5999))
        for bad in ("", "a b", "pc:0x", "pc:70000", "-pc", "<b>x", "pc:"):
            self.assertRaises(ValueError, cydcast.parse_target, bad)

    def test_check_password(self):
        cydcast.check_password("")
        cydcast.check_password("s3cret!~")
        for bad in ("123456789", "café", "tab\t"):
            self.assertRaises(ValueError, cydcast.check_password, bad)

    def test_names_are_cleaned(self):   # Review Focus 4
        self.assertEqual(cydcast.clean(b"<img src=x>\x1b[2J\x07PC \xe2\x80"), "<img src=x>[2JPC �")
        self.assertEqual(cydcast.clean("a\u0085b\x7fc".encode()), "abc")   # C1 and DEL too

    def test_keysyms(self):
        self.assertEqual(cydcast.key_events(30, 1, False), [(0x61, True)])          # a
        self.assertEqual(cydcast.key_events(30, 1, True), [(0x41, True)])           # A
        self.assertEqual(cydcast.key_events(2, 1, True), [(0x21, True)])            # !
        self.assertEqual(cydcast.key_events(42, 1, False), [(0xFFE1, True)])        # Shift_L itself
        self.assertEqual(cydcast.key_events(111, 1, False), [(0xFFE3, True), (0xFFE9, True), (0xFFFF, True),
                                                             (0xFFFF, False), (0xFFE9, False), (0xFFE3, False)])
        self.assertEqual(cydcast.key_events(111, 0, False), [])
        self.assertEqual(cydcast.key_events(111, 2, False), [])
        self.assertEqual(cydcast.key_events(28, 0, False), [(0xFF0D, False)])       # Return up
        self.assertEqual(cydcast.key_events(30, 2, False), [(0x61, True)])          # a repeat: down again
        self.assertEqual(cydcast.key_events(59, 1, False), [(0xFFBE, True)])        # F1
        self.assertEqual(cydcast.key_events(88, 1, False), [(0xFFC9, True)])        # F12
        self.assertEqual(cydcast.key_events(240, 1, False), [])                     # unknown: nothing
        self.assertEqual((cydcast.char_for(53, True), cydcast.char_for(57, True), cydcast.char_for(43, False)),
                         ("?", " ", "\\"))

    def test_saved_list_never_holds_a_password_and_keeps_eight(self):
        path = os.path.join(tempfile.mkdtemp(), "sub", "cast.json")
        self.assertEqual(cydcast.load_saved(path), [])
        for i in range(10):
            cydcast.remember(path, "pc%d" % i, 5900, "PC %d" % i)
        cydcast.remember(path, "pc5", 5900, "PC 5 again")   # one per host:port: to the front
        saved = cydcast.load_saved(path)
        self.assertEqual([s["host"] for s in saved], ["pc5", "pc9", "pc8", "pc7", "pc6", "pc4", "pc3", "pc2"])
        self.assertEqual(saved[0], {"host": "pc5", "port": 5900, "name": "PC 5 again"})
        with open(path) as f:
            text = f.read()
        self.assertNotIn("pass", text)
        self.assertTrue(all(set(s) == {"host", "port", "name"} for s in json.loads(text)))
        with open(path, "w") as f:
            f.write("not json")
        self.assertEqual(cydcast.load_saved(path), [])


class CastService(unittest.TestCase):
    """The service's side against FakeP4 (or a FakeCYD): Service built bare, as the other service tests do."""

    def setUp(self):
        d = self.d = tempfile.mkdtemp()
        saved = (cydcast.CAST_PATH, cz.battery, cz.FIRMWARE_DIR)
        self.addCleanup(lambda: (setattr(cydcast, "CAST_PATH", saved[0]), setattr(cz, "battery", saved[1]),
                                 setattr(cz, "FIRMWARE_DIR", saved[2])))
        cydcast.CAST_PATH = os.path.join(d, "cast.json")
        cz.battery, cz.FIRMWARE_DIR = (lambda: None), os.path.join(d, "fw")
        svc = self.svc = cz.Service.__new__(cz.Service)
        svc.cfg = cz.Settings(os.path.join(d, "settings.conf"))
        svc.status, svc.top, svc.live, svc.mode = {"state": "linked"}, None, None, None
        svc.cast_keys, svc.cast_syms = collections.deque(), {}
        svc.set_status = lambda **kw: None
        svc.ctl = cz.Control(svc)
        self.loop_stop, self.threads = False, []
        self.addCleanup(self.stop_loop)

    def stop_loop(self):
        self.loop_stop = True
        for t in self.threads:
            t.join(5)

    def link(self, dev):
        """dev linked as Service.session does it; the mirror is svc.live."""
        svc = self.svc
        link = cz.Link(FakePort(dev), on_vnc=svc.on_vnc, on_vnc_scan=svc.on_vnc_scan)
        info, _ = cz.handshake(link, first_wait=1.0)
        svc.info, svc.kind, svc.cast_asked = info, "usb", False
        m = cz.Mirror(link, Source([frame(800, 430)], 800, 430), info, follow_backlight=False, status=False)
        svc.live = m
        return m

    def p4(self, state=None):
        dev = FakeP4()
        dev.features = P4_FEATURES + ("wifi_link", "vnc")
        if state is not None:
            dev.vnc_state = state
        dev.packets = []   # (type, payload) of everything it got
        handle = dev.handle

        def logged(t, s, p):
            dev.packets.append((t, bytes(p)))
            handle(t, s, p)
        dev.handle = logged
        return dev

    def loop(self, m):
        """The screen loop's part for the control socket (the jobs, the cast), in a thread."""
        svc = self.svc

        def run():
            while not self.loop_stop:
                svc.ctl.tick(m)
                svc.cast_tick(m)
                m.link.pump(0.02)
        self.threads.append(threading.Thread(target=run, daemon=True))
        self.threads[-1].start()

    def ask(self, **req):
        return self.svc.ctl.handle_line(json.dumps(req).encode())

    def run_mirror(self, m, steps):
        """m.run with the service's cast hook; steps: callables, one a pass (a step returning False repeats)."""
        steps = list(steps)

        def stop():
            while steps:
                if steps[0]() is False:
                    return False
                steps.pop(0)
                return False
            return True
        m.run(stop=stop, hook=self.svc.cast_tick)

    # ---- a plain CYD ----
    def test_plain_cyd_gets_no_cast(self):   # Global Constraints: a CYD behaves as before
        cyd = FakeCYD(fw="0.15.10")
        m = self.link(cyd)
        self.svc.cast_tick(m)
        self.svc.cast_keys.append((0x61, True))
        self.svc.cast_tick(m)
        self.loop(m)
        r = self.ask(cmd="status")
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["vnc"], r["cast"]), (False, None))
        for req in ({"cmd": "cast-start", "host": "pc"}, {"cmd": "cast-stop"}, {"cmd": "cast-resume"},
                    {"cmd": "cast-scan", "seconds": 1}):
            self.assertEqual(self.ask(**req), {"ok": False, "err": "this board has no Cast"}, req)
        self.assertEqual(self.svc.cast_request("scan"), "this board has no Cast")
        self.assertEqual(self.ask(cmd="cast-accept", on=True), {"ok": False, "err": "this board has no Cast"})
        self.assertFalse(set(range(0x1E, 0x23)) & set(cyd.log))
        self.assertFalse(set(range(0x26, 0x29)) & set(cyd.log))   # Accept casts' packets: none either
        self.assertFalse(m.held)

    def test_no_board_linked_cast_ops_say_so(self):   # cast-accept read svc.info (None) and crashed before
        self.svc.info = None
        self.assertEqual(self.ask(cmd="cast-accept", on=True), {"ok": False, "err": "no board linked"})
        for req in ({"cmd": "cast-start", "host": "pc"}, {"cmd": "cast-stop"}, {"cmd": "cast-resume"},
                    {"cmd": "cast-scan", "seconds": 1}, {"cmd": "cast-approve", "answer": "deny"},
                    {"cmd": "cast-forget", "all": True}):
            r = self.ask(**req)
            self.assertFalse(r["ok"], req)
            self.assertNotIn("internal error", r["err"], req)
        self.assertEqual(self.svc.cast_op(None, "stop"), "no board linked")

    # ---- the password ----
    def test_cast_start_sends_and_never_logs_or_saves_the_password(self):
        dev = self.p4()
        m = self.link(dev)
        self.loop(m)
        with self.assertLogs(cz.log, "DEBUG") as logs:
            r = self.ask(cmd="cast-start", host="pc", password="s3cret!", save=True)
            self.assertEqual(r, {"ok": True})
            deadline = time.monotonic() + 2
            while not (self.svc.cast and self.svc.cast["state"] == "on") and time.monotonic() < deadline:
                time.sleep(0.02)
        self.assertEqual(dev.vnc_starts, [cydcast.start_payload("pc", 5900, "s3cret!", True)])
        self.assertEqual(self.svc.cast["state"], "on")
        self.assertFalse([rec for rec in logs.output if "s3cret!" in rec])
        self.svc.cfg.save(mode="mirror")   # settings.conf written as the service does it
        for path in (self.svc.cfg.path, cydcast.CAST_PATH):
            with open(path) as f:
                self.assertNotIn("s3cret!", f.read(), path)
        status = self.ask(cmd="status")
        self.assertNotIn("s3cret!", json.dumps(status))
        self.assertEqual(status["cast"]["state"], "on")
        self.assertEqual(status["cast"]["saved"], [{"host": "pc", "port": 5900, "name": "Fake PC"}])
        self.assertTrue(status["vnc"])
        self.assertEqual(self.ask(cmd="cast-start", host="pc"), {"ok": False, "err": "a cast is on: stop it first"})
        self.assertEqual(self.ask(cmd="cast-stop"), {"ok": True})
        deadline = time.monotonic() + 2
        while self.svc.cast_busy() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual((self.svc.cast["state"], self.svc.cast["why"]), ("idle", "stopped"))
        self.assertEqual(self.ask(cmd="cast-resume"), {"ok": True})
        self.assertEqual(dev.vnc_starts[-1], cydcast.start_payload("", 0, "", False))

    def test_cast_start_arguments_are_checked(self):
        m = self.link(self.p4())
        self.loop(m)
        for req, err in (({"host": "a b"}, "host:"), ({}, "host:"), ({"host": "pc", "password": "123456789"}, "A VNC"),
                         ({"host": "pc", "port": 0}, "port:"), ({"host": "pc", "save": 1}, "save:")):
            r = self.ask(cmd="cast-start", **req)
            self.assertFalse(r["ok"], req)
            self.assertTrue(r["err"].startswith(err), r)
        self.assertEqual(self.ask(cmd="cast-resume"), {"ok": False, "err": "no last source to resume"})

    # ---- the held mirror ----
    def test_cast_on_holds_the_mirror_and_ending_redraws(self):
        dev = self.p4()
        m = self.link(dev)
        m.src = Source([frame(800, 430, 1), frame(800, 430, 2)], 800, 430)
        mark, until = {}, {}

        def cast_on():
            mark["on"] = len(dev.packets)
            dev.vnc_push(vnc_state(2, w=800, h=480, port=5900, host=b"pc", name=b"PC"))

        def held_a_second():
            if "t" not in until:
                until["t"] = time.monotonic() + 1.0
            if time.monotonic() < until["t"]:
                return False
            mark["held"] = (m.held, len(dev.packets))

        def cast_ends():
            dev.vnc_push(vnc_state(0, 11, port=5900, host=b"pc", name=b"PC"))

        def end():
            mark["end"] = len(dev.packets)

        steps = [lambda: None, lambda: None, cast_on, held_a_second, cast_ends] + [lambda: None] * 3 + [end]
        self.run_mirror(m, steps)
        self.assertTrue(mark["held"][0])
        during = [t for t, _ in dev.packets[mark["on"] + 1:mark["held"][1]]]
        self.assertFalse(DRAWN & set(during), during)
        self.assertIn(cz.PING, during)   # the link kept alive meanwhile
        self.assertFalse(m.held)
        after = dev.packets[mark["held"][1]:mark["end"]]
        types_ = [t for t, _ in after]
        self.assertIn(cz.VIEW, types_)
        self.assertIn((cz.FILL, struct.pack("<5H", 0, 0, 800, m.info["bar_y"], 0)), after)
        self.assertLess(types_.index(cz.VIEW), types_.index(cz.FILL))
        self.assertEqual(dev.shown(800, 430), frame(800, 430, 2))   # the whole picture again

    def test_relink_mid_cast_holds_the_mirror(self):   # Review Focus 1
        dev = self.p4(vnc_state(2, w=1920, h=1080, port=5900, host=b"pc", name=b"PC"))
        m = self.link(dev)
        self.svc.cast = {"state": "on", "busy": True, "why": ""}   # the last link's: on as well
        linked = len(dev.packets)
        self.run_mirror(m, [lambda: None] * 5)
        got = [t for t, _ in dev.packets[linked:]]
        self.assertTrue(m.held)
        self.assertEqual(got[0], cz.VNC_GET)
        self.assertFalse((DRAWN | {cz.VNC_STOP, cz.VNC_START, cz.WIFI_SET, cz.RADIO}) & set(got), got)
        self.assertEqual(got.count(cz.VNC_GET), 1)   # once a link

    # ---- keys ----
    def test_keys_forwarded_only_while_on(self):
        dev = self.p4(vnc_state(2, w=800, h=480, port=5900, host=b"pc"))
        m = self.link(dev)
        svc = self.svc
        svc.cast_keys.extend(cydcast.key_events(30, 1, False) + cydcast.key_events(30, 0, False) +
                             cydcast.key_events(111, 1, False))
        svc.cast_tick(m)
        self.assertEqual(dev.vnc_keys, [(0x61, 1), (0x61, 0), (0xFFE3, 1), (0xFFE9, 1), (0xFFFF, 1), (0xFFFF, 0),
                                        (0xFFE9, 0), (0xFFE3, 0)])
        dev.vnc_state = vnc_state(1, port=5900, host=b"pc")   # connecting: the board refuses keys
        sent = dev.log.count(cz.VNC_KEY)
        svc.cast_keys.append((0x62, True))
        svc.cast_tick(m)
        svc.cast_tick(m)
        self.assertEqual((len(svc.cast_keys), dev.log.count(cz.VNC_KEY), len(dev.vnc_keys)), (0, sent + 1, 8))

    def test_keyboard_goes_to_the_cast_in_mode_apps_and_back(self):
        """The real KeyRouter (grabbed: its fd is a test's none) and Top.route_key."""
        svc, slot, states = self.svc, [], []
        top = types.SimpleNamespace(cast_key=None, home=types.SimpleNamespace(menu=False, view="app"),
                                    slot=types.SimpleNamespace(key=lambda c, v: slot.append((c, v))),
                                    active=lambda: True, cast_state=lambda st: states.append(st["state"]))
        top.route_key = lambda c, v: cz.cydtop.Top.route_key(top, c, v)
        kr = top.keys = cz.cydtop.KeyRouter(top)
        kr.give("cyd")
        kr.grabbed = True   # as evdev_grab would have it
        svc.top, svc.mode = top, "apps"
        m = svc.live = types.SimpleNamespace(held=False, reset=False)
        kr._key(29, 1)   # the slot has the keyboard; Ctrl held there when the cast starts
        svc.on_vnc(cydcast.parse_state(vnc_state(1, host=b"pc", port=5900)))
        self.assertEqual((slot, kr.holder, m.held, top.cast_key), ([(29, 1), (29, 0)], "cyd", True, svc.cast_key))
        kr._key(29, 0)   # its release: the server never saw the press
        kr._key(42, 1)
        kr._key(30, 1)
        kr._key(42, 0)
        kr._key(30, 0)   # up as it went down: A, though Shift is already up
        self.assertEqual(list(svc.cast_keys), [(0xFFE1, True), (0x41, True), (0xFFE1, False), (0x41, False)])
        self.assertEqual(slot, [(29, 1), (29, 0)])   # nothing of the cast's in the slot
        svc.on_vnc(cydcast.parse_state(vnc_state(2, host=b"pc", port=5900, name=b"PC")))
        svc.on_vnc(cydcast.parse_state(vnc_state(3, 10, host=b"pc", port=5900)))
        self.assertEqual((states, kr.holder, m.held, m.reset, top.cast_key),
                         (["connecting", "on", "failed"], "cyd", False, True, None))   # back to the slot
        kr._key(16, 1)
        self.assertEqual(slot[-1], (16, 1))
        kr._key(16, 0)
        # cp0 had it: the cast takes it (grabbed), and gives it back with a key still held
        kr.give("cp0")
        svc.cast_keys.clear()
        svc.on_vnc(cydcast.parse_state(vnc_state(1, host=b"pc", port=5900)))
        kr.grabbed = True
        self.assertEqual(kr.holder, "cyd")
        kr._key(30, 1)
        n, before = len(svc.cast_keys), len(slot)
        svc.on_vnc(cydcast.parse_state(vnc_state(0, 11, host=b"pc", port=5900)))
        self.assertEqual((kr.holder, top.cast_key, len(svc.cast_keys)), ("cp0", None, n))
        self.assertEqual(slot[before:], [(30, 0)])   # give()'s release: to the slot, not the cast
        svc.mode = "mirror"   # another mode: touch only, the keyboard stays where it is
        svc.on_vnc(cydcast.parse_state(vnc_state(1, host=b"pc", port=5900)))
        self.assertEqual((states[-1], kr.holder, svc.cast_holder), ("connecting", "cp0", None))

    # ---- scan ----
    def test_cast_scan_returns_sources_saved_and_network(self):
        dev = self.p4()
        dev.wifi = ("home", "pw", b"t" * 16)   # joined: WIFI_GET says connected at 192.0.2.7
        dev.vnc_results = [vnc_result((192, 0, 2, 20), 5900, b"Office \x1b[1m", b"office-pc"),
                           vnc_result((192, 0, 2, 21), 5901, b"Phone", b"android")]
        cydcast.remember(cydcast.CAST_PATH, "laptop", 5900, "Laptop")
        m = self.link(dev)
        self.loop(m)
        r = self.ask(cmd="cast-scan", seconds=1)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["sources"], [{"ip": "192.0.2.20", "port": 5900, "name": "Office [1m", "host": "office-pc"},
                                        {"ip": "192.0.2.21", "port": 5901, "name": "Phone", "host": "android"}])
        self.assertEqual(r["saved"], [{"host": "laptop", "port": 5900, "name": "Laptop"}])
        self.assertEqual(r["network"], {"state": "connected", "ssid": "home", "ip": "192.0.2.7", "radio": True})
        self.assertEqual(dev.vnc_scans, [1000])
        self.assertFalse(self.ask(cmd="cast-scan", seconds=11)["ok"])
        dev.wifi = None   # not joined: no scan, the network says so
        r = self.ask(cmd="cast-scan")
        self.assertEqual((r["ok"], r["sources"], r["network"]["state"]), (True, [], "off"))
        self.assertEqual(dev.vnc_scans, [1000])

    def test_cast_request_runs_on_the_loop(self):
        dev = self.p4()
        m = self.link(dev)
        self.assertIsNone(self.svc.cast_request("start", host="pc", port=5901, password="", save=False))
        self.svc.ctl.tick(m)
        self.assertEqual(dev.vnc_starts, [cydcast.start_payload("pc", 5901, "", False)])
        self.assertTrue(m.held)
        self.svc.live = None
        self.assertEqual(self.svc.cast_request("stop"), "no CYD link")

    def test_big_screen_hears_the_network_sources_and_refusals(self):   # Task 5's carry: a refused op is shown
        dev = self.p4(vnc_state(2, w=800, h=480, port=5900, host=b"pc", name=b"PC"))   # a cast is on
        heard = []
        self.svc.top = types.SimpleNamespace(cast_network=lambda n: heard.append(("net", n["state"])),
                                             cast_scanned=lambda s: heard.append(("found", len(s))),
                                             cast_refused=lambda why: heard.append(("refused", why)),
                                             cast_state=lambda st: None)
        m = self.link(dev)
        self.svc.cast_tick(m)   # VNC_GET: the cast is on
        self.assertIsNone(self.svc.cast_request("start", host="pc", port=5901, password="", save=False))
        self.svc.ctl.tick(m)
        self.assertEqual(heard, [("refused", "a cast is on: stop it first")])
        heard.clear()
        self.svc.cast_request("scan")   # not joined: the network says so, no scan
        self.svc.ctl.tick(m)
        self.assertEqual((heard, dev.vnc_scans), ([("net", "off"), ("found", 0)], []))
        heard.clear()
        dev.wifi = ("home", "pw", b"t" * 16)
        dev.vnc_results = [vnc_result((192, 0, 2, 20), 5900, b"Office", b"office-pc")]
        self.svc.cast_request("scan")
        self.svc.ctl.tick(m)
        m.link.pump(0.2)
        self.assertEqual((heard, dev.vnc_scans), ([("net", "connected"), ("found", 1)], [3000]))

    # ---- Accept casts (CAPS vnc_listen) ----
    def listen_p4(self, state=None):
        dev = self.p4(state)
        dev.features += ("vnc_listen",)
        return dev

    def wait(self, pred, secs=2.0):
        deadline = time.monotonic() + secs
        while not pred() and time.monotonic() < deadline:
            time.sleep(0.02)
        return pred()

    def test_p4_without_accept_casts_gets_nothing_new(self):   # firmware 1.2.0 before Task 7b: no bit 31
        dev = self.p4()
        m = self.link(dev)
        self.loop(m)
        self.svc.cfg.save(cast_accept="on")
        r = self.ask(cmd="status")
        self.assertEqual((r["cast"]["accept"], r["cast"]["allowed"]), (None, []))
        self.assertEqual(self.ask(cmd="cast-accept", on=True), {"ok": False, "err": "this board can't accept casts"})
        self.assertEqual(self.ask(cmd="cast-approve", answer="once")["ok"], False)
        self.assertFalse({0x26, 0x27, 0x28} & {t for t, _ in dev.packets})

    def test_accept_setting_sent_at_link_and_on_change_and_the_status(self):
        dev = self.listen_p4()
        m = self.link(dev)
        self.loop(m)
        self.assertTrue(self.wait(lambda: dev.vnc_listens == [0]))   # off by default, sent at link
        r = self.ask(cmd="status")["cast"]
        self.assertFalse(r["listening"])   # FakeP4's states carry no listening bit
        dev.vnc_push(vnc_state(0, flags=4))
        self.assertTrue(self.wait(lambda: self.ask(cmd="status")["cast"]["listening"]))
        self.assertEqual((r["accept"], r["allowed"], r["incoming"]),
                         (False, [{"addr": "10.0.0.9", "name": "Laptop"}, {"addr": "10.0.0.7", "name": "<b>Phone"}],
                          False))
        self.assertEqual(self.ask(cmd="cast-accept", on=True), {"ok": True, "accept": True})
        self.svc.cfg.load()   # the screen loop's reread
        self.assertTrue(self.wait(lambda: dev.vnc_listens == [0, 1]))
        self.assertTrue(self.ask(cmd="status")["cast"]["accept"])
        self.assertFalse(self.ask(cmd="cast-accept")["ok"])   # "on" is required
        self.svc.listen_sent = None   # a relink: sent again
        self.assertTrue(self.wait(lambda: dev.vnc_listens == [0, 1, 1]))

    def test_an_incoming_cast_asks_approve_and_forget(self):
        dev = self.listen_p4()
        m = self.link(dev)
        self.loop(m)
        self.assertEqual(self.ask(cmd="cast-approve", answer="once"), {"ok": False, "err": "no cast is asking"})
        dev.vnc_push(vnc_state(4, flags=2, host=b"10.0.0.5", name=b"Desk"))
        self.assertTrue(self.wait(lambda: self.svc.cast and self.svc.cast["state"] == "asking"))
        self.assertTrue(self.svc.cast_busy() and m.held)
        c = self.ask(cmd="status")["cast"]
        self.assertEqual((c["state"], c["host"], c["name"], c["incoming"]), ("asking", "10.0.0.5", "Desk", True))
        self.assertEqual(self.ask(cmd="cast-approve", answer="maybe"), {"ok": False, "err": "answer: deny, once or always"})
        self.assertEqual(self.ask(cmd="cast-approve", answer="always"), {"ok": True})
        self.assertEqual(dev.vnc_answers, [2])
        self.assertTrue(self.wait(lambda: len(self.svc.allowed or []) == 3))   # read again after "always"
        self.assertEqual(self.svc.cast["state"], "on")
        self.assertEqual(cydcast.load_saved(cydcast.CAST_PATH), [])   # an incoming cast is no source to dial
        dev.vnc_allowed.insert(0, b"10.0.0.3|New")   # the board's list moved since it was shown: forget by who, not where
        r = self.ask(cmd="cast-forget", addr="10.0.0.9", name="Laptop")
        self.assertEqual((r["ok"], [d["addr"] for d in r["allowed"]]), (True, ["10.0.0.3", "10.0.0.7", "10.0.0.5"]))
        r = self.ask(cmd="cast-forget", addr="10.0.0.7", name="<b>Phone")   # the name as listed (cleaned)
        self.assertEqual([d["addr"] for d in r["allowed"]], ["10.0.0.3", "10.0.0.5"])
        self.assertEqual(self.ask(cmd="cast-forget", addr="10.0.0.9", name="Laptop"), {"ok": False, "err": "no such device"})
        self.assertFalse(self.ask(cmd="cast-forget", addr=5, name="x")["ok"])
        self.assertFalse(self.ask(cmd="cast-forget")["ok"])
        self.assertEqual(self.ask(cmd="cast-forget", all=True), {"ok": True, "allowed": []})
        self.assertEqual(self.ask(cmd="status")["cast"]["allowed"], [])

    def test_an_incoming_cast_asking_for_its_password(self):   # firmware 1.2.2: NEEDPASS, approve with password + save
        dev = self.listen_p4()
        m = self.link(dev)
        self.loop(m)
        dev.vnc_push(vnc_state(4, flags=2 | 8, host=b"10.0.0.5"))
        self.assertTrue(self.wait(lambda: self.svc.cast and self.svc.cast["needs_password"]))
        self.assertTrue(self.ask(cmd="status")["cast"]["needs_password"])
        for bad, err in (({"password": "123456789"}, "at most 8"), ({"password": "caf\u00e9"}, "at most 8"),
                         ({"password": 5}, "password: text"), ({"save": "yes"}, "save")):
            r = self.ask(cmd="cast-approve", answer="once", **bad)
            self.assertFalse(r["ok"])
            self.assertIn(err, r["err"])
        with self.assertLogs(cz.log, "INFO") as logs:
            self.assertEqual(self.ask(cmd="cast-approve", answer="always", password="s3cret", save=True), {"ok": True})
            cz.log.info("end")
        self.assertEqual(dev.vnc_approves, [b"\x02\x01\x06s3cret"])
        self.assertFalse(any("s3cret" in line for line in logs.output))   # passed on, never logged
        r = self.ask(cmd="status")
        self.assertNotIn("s3cret", json.dumps(r))
        self.assertNotIn("s3cret", json.dumps(self.svc.cfg.values))

    def test_screens_close_during_a_cast_is_success(self):   # Task 6's minor: jbweb showed "Cast stopped" as an error
        self.svc.top = types.SimpleNamespace(wanted=True, slot=types.SimpleNamespace(alive=lambda: True),
                                             close=lambda which: cydtop.CAST_STOPPED)
        self.svc.cfg.values["mode"] = "apps"
        self.assertEqual(self.ask(cmd="screens-close", which="cyd"), {"ok": True})
        self.svc.top.close = lambda which: "No app on the CYD"
        self.assertEqual(self.ask(cmd="screens-close", which="cyd"), {"ok": False, "err": "No app on the CYD"})

    # ---- sleep and the backlight ----
    def hook_service(self, mode="mirror", after=1):
        svc = self.svc
        svc.cfg.values.update(mode=mode, sleep_after=str(after))
        svc.cfg.load = lambda: False
        svc.mode, svc.bat, svc.bat_at, svc.kind = mode, None, 0, "usb"
        svc.info = {"fw": "0.12.0"}
        svc.dark_since, svc.key_at, svc.stats, svc.bl_sent = None, 0, (10 ** 9, 0, 0), None
        for n in ("wifi_tick", "scan_tick", "monitor_tick"):
            setattr(svc, n, lambda m, now=None: None)
        svc.touch_tick = lambda m: None
        svc.ctl.used_at = -cz.IN_USE_S
        return types.SimpleNamespace(last_change=0, period=0.1, fast_period=0.03,
                                     link=types.SimpleNamespace(request=lambda *a: None))

    def run_hook(self, m, t0, t1):
        t = t0
        with mock.patch.object(cz, "time", types.SimpleNamespace(monotonic=lambda: t)), \
                mock.patch.object(cz, "backlight_level", lambda: 0):
            while t <= t1:
                try:
                    self.svc.hook(m)
                except cz.CydSleep:
                    return True
                t += 0.5
        return False

    def test_a_cast_keeps_the_board_lit_whatever_cp0s_lcd_or_the_mode(self):   # fix round 1
        sent = []
        on = cydcast.parse_state(vnc_state(2, host=b"pc", port=5900))
        full = 255 * self.svc.cfg.num("brightness", 5, 100) // 100
        for mode in ("mirror", "off"):   # mirror follows cp0's dark LCD; off is black
            m = self.hook_service(mode, after=0)
            m.link.request = lambda cmd, data=b"": sent.append((cmd, data))
            self.svc.cast = on
            self.run_hook(m, 1000, 1000)
            self.assertEqual([d for c, d in sent if c == cz.BACKLIGHT][-1], bytes([full]), mode)
            self.svc.cast = cydcast.parse_state(vnc_state(0, 11, host=b"pc", port=5900))   # it ended: as before
            self.run_hook(m, 1001, 1001)
            self.assertEqual([d for c, d in sent if c == cz.BACKLIGHT][-1], bytes([0]), mode)

    def test_idle_sleep_keeps_wifi_with_accept_casts_a_low_battery_doesnt(self):   # 1.2.2: CYD_WAKE_KEEP_WIFI
        m = self.hook_service()
        raised = []

        def hook(t):
            with mock.patch.object(cz, "time", types.SimpleNamespace(monotonic=lambda: t)), \
                    mock.patch.object(cz, "backlight_level", lambda: 0):
                try:
                    self.svc.hook(m)
                except cz.CydSleep as e:
                    raised.append(e.keep_wifi)
        for t in (1000, 1001, 1002):
            hook(t)
        self.assertEqual(raised[:1], [True])   # an idle sleep
        del raised[:]
        self.svc.cfg.values["battery_low"] = "20"
        cz.battery = lambda: (10, True, 0)
        self.svc.bat_at = -100
        hook(2000)
        self.assertEqual(raised, [False])   # a low battery: everything paused

        class Port:
            def set_baud(self, b):
                pass

            def read(self, secs):
                raise cz.LinkGone("unplugged")
        self.svc.status = types.SimpleNamespace(update=lambda **kw: None)
        self.svc.set_status = lambda **kw: None
        for features, accept, keep, want in (((), "on", True, cz.CYD_WAKE_LINK),
                                             (("vnc", "vnc_listen"), "off", True, cz.CYD_WAKE_LINK),
                                             (("vnc", "vnc_listen"), "on", False, cz.CYD_WAKE_LINK),
                                             (("vnc", "vnc_listen"), "on", True, cz.CYD_WAKE_LINK | cz.CYD_WAKE_KEEP_WIFI)):
            self.svc.info = {"fw": "1.2.2", "caps": {"features": features}}
            self.svc.cfg.values.update(cast_accept=accept, wake_touch="off")
            sent = []
            link = types.SimpleNamespace(parser=types.SimpleNamespace(crc=True),
                                         request=lambda t, p=b"", timeout=None, **kw: sent.append((t, p)))
            self.svc.sleep(Port(), link, "usb", keep)
            self.assertEqual(sent, [(cz.SLEEP, bytes([want]))], (features, accept, keep))

    def test_a_cast_keeps_the_board_awake_but_a_low_battery_still_sleeps(self):   # the sleep ruling
        m = self.hook_service()
        self.svc.cast = cydcast.parse_state(vnc_state(2, host=b"pc", port=5900))
        self.assertFalse(self.run_hook(m, 1000, 1004))
        self.svc.cast = cydcast.parse_state(vnc_state(0, 11, host=b"pc", port=5900))   # it ended
        self.assertTrue(self.run_hook(m, 1004.5, 1007))
        self.svc.cast = cydcast.parse_state(vnc_state(2, host=b"pc", port=5900))
        self.svc.cfg.values["battery_low"] = "20"
        cz.battery = lambda: (10, True, 0)
        self.svc.bat_at = -100
        self.assertTrue(self.run_hook(m, 2000, 2000))


class CastPage(unittest.TestCase):
    """Tools > Cast on the big screen (Top + cydbig.BigSource) with a fake service: cast_request's calls are logged."""

    def setUp(self):
        apps = [dict(a, any_size=False) for a in __import__("test_home").APPS]
        d = tempfile.mkdtemp()
        saved = cydcast.CAST_PATH
        self.addCleanup(lambda: setattr(cydcast, "CAST_PATH", saved))
        cydcast.CAST_PATH = os.path.join(d, "cast.json")
        for target, name, v in ((cydtop, "desktop_apps", lambda d=None: apps), (cydhome, "hud_read", dict),
                                (cydhome, "net_rates", dict), (cydhome, "ip_addrs", dict)):
            p = mock.patch.object(target, name, v)
            p.start()
            self.addCleanup(p.stop)
        self.calls, self.why = [], None
        t = self.top = cydtop.Top(launcher=types.SimpleNamespace(open=lambda id_: {"ok": True}))
        t._bg = lambda fn: fn()
        t.cast = lambda op, **kw: self.calls.append((op, kw)) or self.why
        t.set_screen(800, 480, "auto")
        t.show("tools")

    def keys(self, text):
        """text typed on the Cardputer: route_key presses (Shift held for the shifted characters)."""
        for c in text:
            code = next(k for k in range(1, 60) for sh in (0, 1) if cydcast.char_for(k, sh) == c)
            shift = cydcast.char_for(code, False) != c
            self.top.keys.down = {42} if shift else set()
            self.top.route_key(code, 1)
            self.top.route_key(code, 0)
        self.top.keys.down = set()

    def test_tools_lists_cast_first_and_fits(self):
        self.assertEqual(cydbig.TOOLS[0], ("tool_cast", "Cast", "Show a PC or phone here (VNC)"))
        self.assertEqual(len(cydbig.TOOL_BOX), len(cydbig.TOOLS))
        self.assertTrue(all(y >= 56 and y + h <= 480 for _, y, _, h in cydbig.TOOL_BOX))

    def test_cast_page_rows_buttons_and_wifi_off(self):
        t, h = self.top, self.top.home
        cydcast.remember(cydcast.CAST_PATH, "laptop", 5900, "Laptop")
        cydcast.remember(cydcast.CAST_PATH, "192.0.2.21", 5901, "Phone")   # found again: not a second row
        t._press("tool_cast", 0.0)
        self.assertEqual((h.view, self.calls), ("cast", [("scan", {})]))
        self.assertIsNone(h.cast["rows"])   # scanning
        self.assertFalse([k for k in h.layout() if k.startswith("cast_row")])
        t.cast_network({"state": "connected", "ssid": "home", "ip": "192.0.2.7"})
        t.cast_scanned([{"ip": "192.0.2.20", "port": 5900, "name": "Office", "host": "office-pc"},
                        {"ip": "192.0.2.21", "port": 5901, "name": "", "host": "android"}])
        self.assertEqual(h.cast["network"], "Board on home · 192.0.2.7")
        self.assertEqual([r[1:] for r in h.cast["rows"]], [("Office", "office-pc · 192.0.2.20:5900"),
                                                            ("android", "android · 192.0.2.21:5901"),
                                                            ("Laptop", "saved · laptop:5900")])
        lay = h.layout()
        self.assertEqual(sorted(k for k in lay if k.startswith("cast_row")), ["cast_row0", "cast_row1", "cast_row2"])
        self.assertEqual(lay["cast_row1"], (84, 112, 708, 46))
        self.assertTrue({"cast_scan", "cast_add"} <= set(lay))
        self.assertFalse({"cast_resume", "cast_wifi"} & set(lay))
        t._press("cast_row2", 0.0)   # a row starts it: no password typed (the board's saved one, if any)
        self.assertEqual(self.calls[-1], ("start", {"host": "laptop", "port": 5900, "password": "", "save": False}))
        t.cast_state(cydcast.parse_state(vnc_state(0, 11, host=b"192.0.2.21", port=5901)))   # idle, a last source
        self.assertIn("cast_resume", h.layout())
        self.assertEqual(h.cast["rows"][1][2], "last · android · 192.0.2.21:5901")
        t._press("cast_resume", 0.0)
        self.assertEqual(self.calls[-1], ("resume", {}))
        t.cast_refused("a cast is on: stop it first")   # the service's refusal: the message line
        self.assertEqual(h.cast["msg"], "a cast is on: stop it first")
        t.cast_state(cydcast.parse_state(vnc_state(3, 1, host=b"pc", port=5900, reason=b"The board's Wi-Fi is off")))
        self.assertEqual((h.cast["msg"], h.cast["wifi_off"]), ("The board's Wi-Fi is off", True))
        lay = h.layout()
        self.assertIn("cast_wifi", lay)
        self.assertNotIn("cast_scan", lay)
        self.assertEqual(lay["cast_wifi"], (84, 410, 220, 60))
        t.cfg.save(wifi_radio="off")
        t._press("cast_wifi", 0.0)   # the user's choice: never automatic
        self.assertEqual(t.cfg.get("wifi_radio"), "on")
        self.assertFalse(h.cast["wifi_off"])
        self.assertIn("cast_scan", h.layout())
        t.cast_network({"state": "off", "ssid": "", "ip": "0.0.0.0", "radio": False})
        self.assertEqual(h.cast["network"], "Board Wi-Fi off")
        n = len(self.calls)
        t._press("cast_scan", 0.0)
        self.assertEqual((self.calls[n:], h.cast["rows"]), ([("scan", {})], None))

    def test_scan_gives_up_and_no_cast_firmware(self):
        t, h = self.top, self.top.home
        t._press("tool_cast", 100.0)
        m = types.SimpleNamespace(src=None, screen_to_source=lambda x, y: (x, y), view_h=0, zoom=False, vh=480, info={})
        t.tick([], 107.0, m)
        self.assertIsNone(h.cast["rows"])
        t.tick([], 109.0, m)   # 3 s + 5: no answer
        self.assertEqual((h.cast["rows"], h.cast["msg"]), ([], "The board didn't answer the scan"))
        t.show("tools")
        self.why = "this board has no Cast"
        t._press("tool_cast", 200.0)
        self.assertEqual((h.view, t.src.label), ("tools", "This board's firmware has no Cast: update it"))

    def test_add_typing_tab_enter_and_password_handling(self):
        t, h = self.top, self.top.home
        t._press("tool_cast", 0.0)
        t.keys.holder = "cp0"
        t._press("cast_add", 0.0)
        self.assertEqual((h.view, t.keys.holder), ("cast_add", "cyd"))   # Add takes the keyboard
        self.assertEqual(set(h.layout()) - set(cydbig.RAIL_BOX),
                         {"cast_host", "cast_pass", "cast_save", "cast_go", "cast_cancel"})
        self.keys("10.0.0.5:1")
        self.assertEqual((h.cast_add["host"], h.cast_add["focus"]), ("10.0.0.5:1", "host"))
        t.route_key(15, 1)   # Tab
        self.keys("cast")
        self.assertEqual((h.cast_add["pass_len"], h.cast_add["focus"], t.cast_pw), (4, "pass", "cast"))
        self.assertNotIn("cast", repr(h.cast_add))   # the page has its length only
        frame = h.read()
        self.keys("tsecret")   # 8 at most: the 9th is refused
        self.assertEqual((t.cast_pw, h.cast_add["pass_len"]), ("casttsec", 8))
        for _ in range(4):
            t.route_key(14, 1)   # BackSpace
        self.assertEqual(t.cast_pw, "cast")
        self.assertEqual(len(h.read()), len(frame))
        t._press("cast_save", 0.0)
        t._press("cast_save", 0.0)   # on, off again
        t.route_key(28, 1)   # Enter: Connect
        self.assertEqual(self.calls[-1], ("start", {"host": "10.0.0.5", "port": 5901, "password": "cast",
                                                    "save": False}))
        self.assertEqual((t.cast_pw, h.view, t.keys.holder, h.cast_add["pass_len"]), ("", "cast", "cp0", 0))
        t._press("cast_add", 0.0)   # Cancel (Esc) forgets what was typed
        self.keys("pc")
        t.route_key(15, 1)
        self.keys("pw")
        t._press("cast_save", 0.0)
        self.assertTrue(h.cast_add["save"])
        t.route_key(1, 1)   # Esc
        self.assertEqual((t.cast_pw, h.view, t.keys.holder), ("", "cast", "cp0"))
        self.assertEqual(self.calls[-1][0], "start")
        self.assertEqual(len(self.calls), 2)   # the scan, the start: Cancel sent nothing
        t._press("cast_add", 0.0)
        self.assertEqual((h.cast_add["host"], h.cast_add["save"]), ("", False))
        t._press("cast_cancel", 0.0)
        self.assertEqual((h.view, t.keys.holder), ("cast", "cp0"))

    def test_add_errors_show_in_the_message_line(self):
        t, h = self.top, self.top.home
        t._press("tool_cast", 0.0)
        t._press("cast_add", 0.0)
        self.keys("a b")
        t._press("cast_go", 0.0)
        self.assertEqual(h.cast["msg"], "Type a host name or address: letters, digits, dots and dashes.")
        self.assertEqual((h.view, self.calls), ("cast_add", [("scan", {})]))   # nothing sent, still adding
        h.read()   # the message drawn on the Add page

    def test_close_chord_stops_a_cast(self):
        t = self.top
        closed = []
        t.launcher.close = lambda: closed.append(1)
        t.slot = types.SimpleNamespace(alive=lambda: True, proc=None)
        t.cast_state(cydcast.parse_state(vnc_state(2, w=800, h=480, host=b"pc", port=5900)))
        self.assertEqual(t.close("cyd"), "Cast stopped")
        self.assertEqual((self.calls[-1], closed), (("stop", {}), []))   # the app slot untouched
        t.cast_state(cydcast.parse_state(vnc_state(0, 11, host=b"pc", port=5900)))
        n = len(self.calls)
        t.app = lambda: None
        self.assertEqual(t.close("cyd"), "No app on the CYD")   # no cast: as before
        self.assertEqual(len(self.calls), n)

    def test_network_words(self):   # "Board Wi-Fi off" only when it is
        w = cydtop.cast_network_words
        self.assertEqual(w({"state": "off", "ssid": "home", "ip": "", "radio": False}), "Board Wi-Fi off")
        self.assertEqual(w({"state": "off", "ssid": "home", "ip": "", "radio": True}), "Board not on home")
        self.assertEqual(w({"state": "off", "ssid": "", "ip": "", "radio": True}), "Board has no Wi-Fi network set")
        self.assertEqual(w({"state": "connecting", "ssid": "home", "ip": ""}), "Board joining home…")

    def test_accept_switch_and_the_allowed_devices(self):
        t, h = self.top, self.top.home
        t._press("tool_cast", 0.0)
        t.cast_scanned([{"ip": "10.0.0.%d" % i, "port": 5900, "name": "PC %d" % i, "host": ""} for i in range(7)])
        self.assertEqual(h.cast["accept"], None)   # no CAPS vnc_listen yet: no switch, six rows
        self.assertNotIn("cast_accept", h.layout())
        self.assertIn("cast_row5", h.layout())
        t.cast_allowed([{"addr": "10.0.0.9", "name": "Laptop"}, {"addr": "10.0.0.7", "name": "<b>Phone"}])
        lay = h.layout()
        self.assertEqual((h.cast["accept"], lay["cast_accept"], lay["cast_allowed"]),
                         (False, (84, 320, 460, 46), (556, 320, 236, 46)))
        self.assertNotIn("cast_row5", lay)   # the switch has the last row's place
        self.assertIn("cast_row4", lay)
        t._press("cast_accept", 0.0)
        self.assertEqual((t.cfg.get("cast_accept"), h.cast["accept"]), ("on", True))
        self.assertIn("port 5500", h.cast["msg"])
        t._press("cast_accept", 0.0)
        self.assertEqual((t.cfg.get("cast_accept"), h.cast["msg"]), ("off", "Not accepting casts"))
        t._press("cast_allowed", 0.0)
        lay = h.layout()
        self.assertEqual(h.view, "cast_allowed")
        self.assertEqual(set(lay) - set(cydbig.RAIL_BOX), {"cast_forget0", "cast_forget1", "cast_forget_all", "cast_back"})
        self.assertTrue(all(y + hh <= cydbig.CAST_MSG[1] for k, (_, y, _, hh) in lay.items() if k.startswith("cast_forget")
                            and k != "cast_forget_all"))
        t._press("cast_forget1", 0.0)
        self.assertEqual((self.calls[-1], h.cast["msg"]),
                         (("forget", {"device": {"addr": "10.0.0.7", "name": "<b>Phone"}}), "Forgotten"))
        t._press("cast_forget_all", 0.0)
        self.assertEqual(self.calls[-1], ("forget", {"device": None}))
        t.cast_allowed([])
        self.assertEqual(set(h.layout()) - set(cydbig.RAIL_BOX), {"cast_back"})
        t.route_key(1, 1)   # Esc: back to the page
        self.assertEqual(h.view, "cast")
        t.cast_allowed(None)   # a board that can't: the switch goes
        self.assertNotIn("cast_accept", h.layout())

    def test_asking_state_on_the_message_line(self):
        t, h = self.top, self.top.home
        t._press("tool_cast", 0.0)
        t.cast_state(cydcast.parse_state(vnc_state(4, flags=2, host=b"10.0.0.5", name=b"Desk")))
        self.assertEqual(h.cast["msg"], "Desk (10.0.0.5) asks to cast: answer on the board")
        t.cast_state(cydcast.parse_state(vnc_state(4, flags=2 | 8, host=b"10.0.0.5")))
        self.assertEqual(h.cast["msg"], "10.0.0.5 asks to cast with its VNC password: type it now (Enter allows, Esc denies)")

    def test_a_rows_password_failure_prefills_add(self):   # saved passwords sit under a host name; rows go by address
        t, h = self.top, self.top.home
        t._press("tool_cast", 0.0)
        t.cast_scanned([{"ip": "192.0.2.20", "port": 5901, "name": "Office", "host": "office-pc"}])
        t._press("cast_row0", 0.0)
        t.cast_state(cydcast.parse_state(vnc_state(1, host=b"192.0.2.20", port=5901)))
        t.cast_state(cydcast.parse_state(vnc_state(3, 6, host=b"192.0.2.20", port=5901, reason=b"needs its password")))
        self.assertEqual(h.cast["msg"], "192.0.2.20 needs its password: Add has its address")
        t._press("cast_add", 0.0)
        self.assertEqual((h.cast_add["host"], h.cast_add["focus"]), ("192.0.2.20:5901", "pass"))
        t._press("cast_cancel", 0.0)
        t._press("cast_add", 0.0)   # once only
        self.assertEqual(h.cast_add["host"], "")
        t._press("cast_cancel", 0.0)
        t.cast_state(cydcast.parse_state(vnc_state(3, 6, host=b"pc", port=5900, reason=b"needs its password")))
        self.assertEqual(h.cast["msg"], "needs its password")   # not a row's cast: nothing prefilled

    def test_a_fast_add_reopen_keeps_the_keyboard(self):   # Task 6's minor: the hand-back ran after the reopen
        t, h = self.top, self.top.home
        pending = []
        t._bg = pending.append   # the hand-back thread, held back
        t._press("tool_cast", 0.0)
        t.keys.holder = "cp0"
        t._press("cast_add", 0.0)
        t.route_key(1, 1)   # Esc: Add left, its hand-back pending
        t._press("cast_add", 0.0)   # opened again at once
        self.assertEqual(t.cast_back, "cp0")   # who gets it back: not "cyd", which still holds it
        pending.pop(0)()   # the old hand-back runs late: Add is open, the keyboard stays here
        self.assertEqual(t.keys.holder, "cyd")
        t.route_key(1, 1)
        pending.pop(0)()
        self.assertEqual((h.view, t.keys.holder), ("cast", "cp0"))

    def test_adds_esc_through_the_real_keyrouter_lock(self):   # route_key runs under the KeyRouter's lock
        t, h = self.top, self.top.home
        del t._bg   # the real thread
        t.active = lambda: True
        t._press("tool_cast", 0.0)
        kr = t.keys
        kr.holder = "cp0"
        t._press("cast_add", 0.0)
        kr.grabbed = True   # no evdev fd here: as if grabbed
        kr._grab = lambda on: setattr(kr, "grabbed", on)
        kr._key(1, 1)   # Esc, as the reader delivers it: under kr.lock
        kr._key(1, 0)
        deadline = time.monotonic() + 2
        while kr.holder != "cp0" and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual((h.view, kr.holder, kr.grabbed), ("cast", "cp0", False))
        self.assertTrue(kr.lock.acquire(timeout=1))   # never left held
        kr.lock.release()

    @unittest.skipUnless(cydbig.available(), "pycairo missing")
    def test_read_draws_cast_views(self):
        s = cydbig.BigSource()
        frames = set()
        for view in ("cast", "cast_add"):
            s.view = view
            frames.add(s.read())
        s.view = "cast"
        s.cast = dict(s.cast, network="Board on home · 192.0.2.7", msg="<b>x\x07 refused",
                      rows=[(("pc", 5900), "<b>x\x07", "saved · pc:5900")], last=("pc", 5900))
        frames.add(s.read())
        s.view, s.cast_add = "cast_add", dict(s.cast_add, host="10.0.0.5:1", pass_len=4, focus="pass", save=True)
        frames.add(s.read())
        s.view = "cast"
        s.cast = dict(s.cast, accept=True, allowed=[("10.0.0.9", "<b>Laptop\x07")])
        frames.add(s.read())
        s.view = "cast_allowed"
        frames.add(s.read())
        self.assertEqual({len(f) for f in frames}, {800 * 480 * 2})
        self.assertEqual(len(frames), 6)


if __name__ == "__main__":
    unittest.main()
