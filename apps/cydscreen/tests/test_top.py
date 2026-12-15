"""Mode Apps (cydtop): the slot, our launcher's socket, the top picture, touch, gestures and scaling. A fake cpzs-slot
on PATH serves both sockets and logs what it gets; a temp file is the virtual screen.

    python -m unittest discover -s apps/cydscreen/tests -v
"""
import json
import os
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from test_cydscreen import FakeCYD, FakePort, Source, cz, frame, linked_cyd  # noqa: E402
from test_video import FFMPEG, tool, wait_for  # noqa: E402

import cydbar  # noqa: E402
import cydbig  # noqa: E402
import cydhome  # noqa: E402
import cydtop  # noqa: E402
import cydvideo  # noqa: E402

SLOT = """#!/usr/bin/env python3
import json, os, select, signal, socket, sys, time
log = open(os.environ["FAKE_SLOT_LOG"], "a", buffering=1)
log.write("start" + chr(10))
if os.environ.get("FAKE_SLOT_NOISE"):   # our launcher shares cpzs-slot's stderr
    sys.stderr.write("cyd-launcher: started Notes (pid 7)" + chr(10))
if os.environ.get("FAKE_SLOT_FAIL"):
    sys.stderr.write("cpzs-slot: the virtual screen isn't available" + chr(10))
    if os.environ.get("FAKE_SLOT_NOISE"):
        sys.stderr.write("linkprobe: no keyboard found" + chr(10))
    sys.exit(1)
if os.environ.get("FAKE_SLOT_STUBBORN"):   # an app that ignores SIGTERM: only SIGKILL ends it
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if os.environ.get("FAKE_SLOT_HANG"):   # never listens
    time.sleep(600)
time.sleep(float(os.environ.get("FAKE_SLOT_DELAY", "0")))   # a slow start (SIGTERM ends it meanwhile)
def listen(p):
    try:
        os.unlink(p)
    except OSError:
        pass
    s = socket.socket(socket.AF_UNIX)
    s.bind(p)
    s.listen(4)
    return s
slot, launcher = listen(os.environ["FAKE_SLOT_SOCK"]), listen(os.environ["CYD_LAUNCHER_SOCK"])
if not os.environ.get("FAKE_SLOT_STUBBORN"):
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
app_file, clients = os.environ["FAKE_APP"], []
while True:
    for s in select.select([slot, launcher] + clients, [], [])[0]:
        if s is slot:
            c = slot.accept()[0]
            c.sendall(("hello %d %s" % (os.getpid(), os.environ["FAKE_VFB"]) + chr(10)).encode())
            clients.append(c)
        elif s is launcher:
            c = launcher.accept()[0]
            req = c.makefile().readline().strip()
            log.write("launcher " + req + chr(10))
            app = open(app_file).read().strip() if os.path.exists(app_file) else ""
            out = {"app": app or None, "id": app.lower() or None, "pid": 4242 if app else None} if req == "status" else {"ok": True}
            if req == "close" and app:
                os.unlink(app_file)
            c.sendall((json.dumps(out) + chr(10)).encode())
            c.close()
        else:
            d = s.recv(4096)
            if not d:
                clients.remove(s)
                continue
            log.write(d.decode())
"""


class Gestures(unittest.TestCase):
    def run_(self, steps):
        g, out = cydtop.Gestures(), []
        for st in steps:
            out += g.tick(st[1]) if st[0] == "tick" else g.feed(*st)
        return out

    def test_gestures_tap(self):
        ev = self.run_([(10, 10, True, 0.0), (10, 10, False, 0.1), ("tick", 0.2), ("tick", 0.5)])
        self.assertEqual([e for e in ev if e[0] not in ("progress", "cancel")], [("tap", 10, 10)])
        self.assertEqual(ev[-1], ("tap", 10, 10))   # only once the double-tap time is over

    def test_gestures_double(self):
        ev = self.run_([(10, 10, True, 0.0), (10, 10, False, 0.1), (12, 11, True, 0.3), (12, 11, False, 0.38),
                        ("tick", 1.0)])
        self.assertEqual([e for e in ev if e[0] in ("tap", "double")], [("double", 12, 11)])

    def test_gestures_hold_with_rising_progress(self):
        ev = self.run_([(10, 10, True, 0.0), ("tick", 0.3), ("tick", 0.6), (14, 13, True, 0.8), ("tick", 1.01),
                        ("tick", 1.5), (14, 13, False, 1.6), ("tick", 2.5)])
        prog = [e[1] for e in ev if e[0] == "progress"]
        self.assertEqual(prog, sorted(prog))
        self.assertGreater(prog[-1], 0.7)
        self.assertEqual(ev.count(("hold",)), 1)
        self.assertNotIn("tap", [e[0] for e in ev])

    def test_gestures_lift_early_cancels(self):
        ev = self.run_([(10, 10, True, 0.0), ("tick", 0.5), (10, 10, False, 0.6), ("tick", 2.0)])
        self.assertIn(("cancel",), ev)
        self.assertNotIn(("hold",), ev)

    def test_gestures_move_cancels(self):
        ev = self.run_([(10, 10, True, 0.0), ("tick", 0.3), (30, 10, True, 0.4), ("tick", 1.5), (30, 10, False, 1.6),
                        ("tick", 2.5)])
        self.assertIn(("cancel",), ev)
        self.assertEqual([e for e in ev if e[0] in ("hold", "tap", "double")], [])
        self.assertEqual([e for e in ev[ev.index(("cancel",)):] if e[0] == "progress"], [])


CP0_APP = """import os, subprocess, sys, time
flag = os.environ.get("FAKE_STUBBORN", "-")
if flag != "-":   # a child that ignores SIGTERM
    subprocess.Popen([sys.executable, "-c", "import signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                      "open(sys.argv[1], 'w').close(); time.sleep(600)", flag])
time.sleep(600)
"""

EV = struct.Struct("@llHHi")   # struct input_event, native
CTRL, ALT, TAB, UP, BS, KEY_A = 29, 56, 15, 103, 14, 30


def evs(*pairs):   # (code, value) key events, each with its EV_SYN
    return b"".join(EV.pack(0, 0, 1, c, v) + EV.pack(0, 0, 0, 0, 0) for c, v in pairs)


def close_quietly(fd):
    try:
        os.close(fd)
    except OSError:
        pass


def fake_keyboard(case, d):
    """A FIFO standing in for /dev/input/event3 (the test keeps it open for writing) and EVIOCGRAB recorded."""
    path = os.path.join(d, "event3")
    os.mkfifo(path)
    w = os.open(path, os.O_RDWR)
    case.addCleanup(close_quietly, w)   # EOF: the router's reader ends
    grabs = []
    p = mock.patch.object(cydtop, "evdev_grab", lambda fd, on: grabs.append(on))
    p.start()
    case.addCleanup(p.stop)
    return path, w, grabs


@unittest.skipUnless(os.name == "posix", "a FIFO for the keyboard")
class FbMode(unittest.TestCase):
    """fb_mode / fb_size against a fake fb ioctl: struct fb_var_screeninfo, 160 bytes."""

    def setUp(self):
        fd, self.path = tempfile.mkstemp()
        os.close(fd)
        self.addCleanup(os.unlink, self.path)
        self.var = bytearray(160)
        struct.pack_into("4I", self.var, 0, 320, 170, 320, 170)
        struct.pack_into("I", self.var, 24, 16)   # bits_per_pixel: left as it is
        self.calls = []

    def ioctl(self, f, req, arg=0, mutate=True):
        self.calls.append(req)
        if req == cydtop.FBIOGET_VSCREENINFO:
            return bytes(self.var)
        self.assertEqual((req, len(arg)), (cydtop.FBIOPUT_VSCREENINFO, 160))
        if struct.unpack_from("2I", arg) not in ((320, 170), (320, 240), (800, 480)):
            raise OSError(22, "Invalid argument")
        self.var[:] = arg
        return bytes(arg)

    def test_sizes_go_in_and_come_out(self):
        with mock.patch.object(cydtop.fcntl, "ioctl", self.ioctl):
            self.assertEqual(tuple(cydtop.fb_size(self.path)), (320, 170))
            for w, hh in ((320, 240), (800, 480), (320, 170)):
                cydtop.fb_mode(self.path, w, hh)
                self.assertEqual(tuple(cydtop.fb_size(self.path)), (w, hh))
                self.assertEqual(struct.unpack_from("4I", self.var), (w, hh, w, hh))
            self.assertEqual(struct.unpack_from("I", self.var, 24), (16,))
            self.assertIn(cydtop.FBIOPUT_VSCREENINFO, self.calls)
            with self.assertRaises(OSError):
                cydtop.fb_mode(self.path, 100, 100)   # a mode cpzvfb doesn't list
            self.assertEqual(tuple(cydtop.fb_size(self.path)), (320, 170))
        with self.assertRaises(OSError):
            cydtop.fb_size(self.path + ".gone")


class Keyboard(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        self.path, self.w, self.grabs = fake_keyboard(self, d)
        self.keys, self.calls, self.on = [], [], True
        slot = types.SimpleNamespace(key=lambda c, v: self.keys.append((c, v)))
        self.why = None   # what close / move_up answer
        self.top = types.SimpleNamespace(slot=slot, active=lambda: self.on, msg="", route_key=slot.key,
                                         close=lambda which: self.calls.append(("close", which)) or self.why,
                                         move_up=lambda: self.calls.append(("move_up",)) or self.why,
                                         label=lambda text, now: self.calls.append(("label", text)))
        self.r = cydtop.KeyRouter(self.top)
        self.r.watch(self.path)

    def send(self, *pairs):
        n = self.r.n + len(pairs)
        os.write(self.w, evs(*pairs))
        self.assertTrue(wait_for(lambda: self.r.n == n))

    def test_keyboard_default_cp0_no_grab(self):
        self.assertEqual(self.r.holder, "cp0")
        self.send((KEY_A, 1), (KEY_A, 0))
        self.assertEqual((self.keys, self.grabs), ([], []))

    def test_give_cyd_grabs_and_forwards(self):
        self.r.give("cyd")
        self.assertEqual((self.r.holder, self.grabs), ("cyd", [True]))
        self.send((KEY_A, 1), (KEY_A, 2))
        self.assertEqual(self.keys, [(KEY_A, 1), (KEY_A, 2)])
        self.r.give("cp0")   # A still down: the slot gets its release
        self.assertEqual((self.r.holder, self.grabs), ("cp0", [True, False]))
        self.send((KEY_A, 0), (KEY_A, 1))
        self.assertEqual(self.keys, [(KEY_A, 1), (KEY_A, 2), (KEY_A, 0)])

    def test_chord_tab_toggles(self):
        self.send((CTRL, 1), (ALT, 1), (TAB, 1))
        self.assertEqual((self.r.holder, self.grabs), ("cyd", []))   # grabbed once nothing is held (cp0 sees the ups)
        self.send((TAB, 0), (ALT, 0), (CTRL, 0))
        self.assertEqual((self.grabs, self.keys), ([True], []))
        self.send((CTRL, 1), (ALT, 1), (TAB, 1))
        self.assertEqual((self.r.holder, self.grabs), ("cp0", [True, False]))
        self.assertEqual(self.keys, [(CTRL, 1), (ALT, 1), (CTRL, 0), (ALT, 0)])   # nothing stays down in the slot
        self.send((TAB, 0), (ALT, 0), (CTRL, 0))
        self.assertEqual(len(self.keys), 4)
        self.on = False   # not Apps mode: the chord does nothing
        self.send((CTRL, 1), (ALT, 1), (TAB, 1), (TAB, 0), (ALT, 0), (CTRL, 0))
        self.assertEqual(self.r.holder, "cp0")

    def test_chord_release_after_mods_swallowed(self):
        self.r.give("cyd")
        self.send((CTRL, 1), (ALT, 1), (BS, 1))
        self.assertEqual(self.calls, [("close", "cyd")])
        self.send((CTRL, 0), (ALT, 0), (BS, 2), (BS, 0), (KEY_A, 1), (KEY_A, 0))
        self.assertEqual(self.keys, [(CTRL, 1), (ALT, 1), (CTRL, 0), (ALT, 0), (KEY_A, 1), (KEY_A, 0)])

    def test_chord_backspace_closes_focused(self):
        self.send((CTRL, 1), (ALT, 1), (BS, 1), (BS, 0), (ALT, 0), (CTRL, 0))
        self.assertEqual((self.calls, self.grabs), ([("close", "cp0")], []))
        self.send((CTRL, 1), (ALT, 1), (UP, 1), (UP, 0), (ALT, 0), (CTRL, 0))
        self.assertEqual(self.calls[1:], [("move_up",)])

    def test_chord_failure_shown(self):
        self.why = "No app on cp0"
        self.send((CTRL, 1), (ALT, 1), (UP, 1), (UP, 0), (ALT, 0), (CTRL, 0))
        self.assertEqual(self.calls, [("move_up",), ("label", "No app on cp0")])
        self.assertEqual(self.top.msg, "No app on cp0")

    def test_keys_typed_into_the_cyd_are_activity(self):
        self.send((KEY_A, 1), (KEY_A, 0))
        self.assertEqual(self.r.at, 0.0)   # cp0's keys: not the CYD's
        self.r.give("cyd")
        t0 = time.monotonic()
        self.send((KEY_A, 1), (KEY_A, 0))
        self.assertGreaterEqual(self.r.at, t0)

    def test_reader_survives_an_error(self):
        key, boom = self.r._key, [1]

        def flaky(code, value):
            if boom:
                boom.pop()
                raise RuntimeError("boom")
            key(code, value)
        self.r._key = flaky
        with self.assertLogs("cydscreen", "ERROR"):
            os.write(self.w, evs((KEY_A, 1)))
            self.assertTrue(wait_for(lambda: not boom))
        self.send((KEY_A, 0))   # still reading

    def test_reader_end_hands_back_and_reopens(self):
        self.r.give("cyd")
        self.assertEqual(self.grabs, [True])
        os.close(self.w)   # the device is gone: EOF
        self.assertTrue(wait_for(lambda: self.r.fd is None))
        self.assertEqual((self.r.holder, self.r.grabbed), ("cp0", False))
        self.w = os.open(self.path, os.O_RDWR)
        self.addCleanup(close_quietly, self.w)
        self.r.watch(self.path)   # watch() opens it again
        self.assertIsNotNone(self.r.fd)
        self.send((KEY_A, 1), (KEY_A, 0))

    def test_tab_back_works_without_apps(self):
        self.r.give("cyd")
        self.on = False   # the slot ended while the CYD had the keyboard
        self.send((CTRL, 1), (ALT, 1), (TAB, 1))
        self.assertEqual((self.r.holder, self.grabs), ("cp0", [True, False]))


@unittest.skipUnless(os.name == "posix", "fake tools are scripts")
class Apps(unittest.TestCase):
    def setUp(self):
        d = self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        bin_ = os.path.join(d, "bin")
        os.mkdir(bin_)
        tool(bin_, "cpzs-slot", SLOT)
        tool(bin_, "ffmpeg", FFMPEG)
        self.log, self.vfb, self.app = (os.path.join(d, n) for n in ("slot.log", "vfb", "app"))
        with open(self.vfb, "wb") as f:
            f.write(frame(320, 170, 5))
        env = dict(PATH=bin_ + os.pathsep + os.environ["PATH"], FAKE_SLOT_LOG=self.log, FAKE_VFB=self.vfb,
                   FAKE_APP=self.app, FAKE_SLOT_SOCK=os.path.join(d, "slot.sock"),
                   CYD_LAUNCHER_SOCK=os.path.join(d, "launcher.sock"), FAKE_LOG=os.path.join(d, "ff.log"),
                   FAKE_HANG="1", FAKE_PID=os.path.join(d, "pid"))
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        for k in ("FAKE_SLOT_FAIL", "FAKE_SLOT_HANG", "FAKE_SLOT_STUBBORN", "FAKE_SLOT_DELAY", "FAKE_SLOT_NOISE"):
            os.environ.pop(k, None)
        for k, v in (("SLOT_CMD", ("cpzs-slot",)), ("SLOT_SOCK", env["FAKE_SLOT_SOCK"]), ("START_S", 30.0)):
            p = mock.patch.object(cydtop, k, v)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(cz, "battery", lambda: None)
        p.start()
        self.addCleanup(p.stop)
        svc = self.svc = cz.Service.__new__(cz.Service)
        svc.cfg = cz.Settings(os.path.join(d, "settings.conf"))
        svc.key_at = 0.0
        svc.status, svc.mode, self.st = {"state": "linked"}, None, {}
        svc.set_status = lambda **kw: (svc.status.update(kw), self.st.update(kw))
        svc.dash, svc.blank, svc.fb = cz.Dashboard(), cz.Blank(), Source([frame(320, 170)])
        svc.bl_sent, svc.keys = None, None
        svc.ctl = cz.Control(svc)
        self.cyd, link, info = linked_cyd("0.15.10")   # CYD_BAR: Apps mode hides the key bar without a HELLO
        self.m = cz.Mirror(link, svc.fb, info, follow_backlight=False, status=False)
        svc.info, svc.kind, svc.live = info, "usb", self.m
        self.t = 1000.0
        self.kbd, self.kbd_w, self.grabs = fake_keyboard(self, d)
        apps = os.path.join(d, "apps")
        os.mkdir(apps)
        self.launcher = os.path.join(d, "M5CardputerZero-APPLaunch")
        os.symlink(sys.executable, self.launcher)   # the stock launcher: a python by that path
        for n in ("notes", "calc", "M5CardputerZero-Other"):   # #! scripts: argv is [python, script]
            tool(bin_, n, "#!" + sys.executable + "\n" + CP0_APP)
        for n, text in (("notes", "Name=Notes\nExec=%s %%f" % os.path.join(bin_, "notes")),
                        ("calc", "Name=Calc\nExec=%s" % os.path.join(bin_, "calc")),
                        ("htop", "Name=Htop\nExec=htop\nTerminal=true"),
                        ("cydscreen", "Name=CYD Screen\nExec=cydscreen")):
            with open(os.path.join(apps, n + ".desktop"), "w") as f:
                f.write("[Desktop Entry]\nType=Application\n" + text + "\n")
        for k, v in (("KEYBOARD", self.kbd), ("LAUNCHER", self.launcher), ("APPS_DIR", apps),
                     ("EXTRA_APPS_DIR", os.path.join(d, "extra")), ("WATCH_S", 0)):   # extra: none (never the real one)
            p = mock.patch.object(cydtop, k, v)
            p.start()
            self.addCleanup(p.stop)
        self.fbm = [(320, 170)]   # the virtual screen's modes as set (fb_mode); the last one is its size (fb_size)
        for k, v in (("fb_mode", lambda path, w, hh: self.fbm.append((w, hh))), ("fb_size", lambda path: self.fbm[-1])):
            p = mock.patch.object(cydtop, k, v)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.stop_top)   # before the patches are undone: it gives the keyboard back

    def stop_top(self):
        if self.svc.ctl.vsrc is not None:
            self.svc.ctl.video_close()
        if self.svc.top:
            self.svc.top.stop(wait=True)

    def apps(self):
        self.svc.apply_mode(self.m, "apps")
        self.svc.top.ops.join()   # started off the loop
        self.svc.top.seen = self.t   # the picture link on the test clock, not time.monotonic() (low just after a boot)
        self.assertIsNone(self.svc.top.error)
        self.kb = []
        self.svc.top.give_keyboard = self.kb.append

    def lines(self, prefix=""):
        try:
            with open(self.log) as f:
                return [ln for ln in f.read().splitlines() if ln.startswith(prefix)]
        except OSError:
            return []

    def open_app(self, name="Notes"):
        with open(self.app, "w") as f:
            f.write(name)

    def touch(self, x, y, down, dt=0.05):
        self.svc.on_touch(x, y, down)
        self.tick(dt)

    def tick(self, dt=0.05):
        self.t += dt
        self.svc.top_tick(self.m, self.t)

    def tap(self, x, y):
        self.touch(x, y, True)
        self.touch(x, y, False)

    def press(self, name):
        """A tap on a button of the view Home shows (released on it, the next one 0.2 s on: never a bounce)."""
        r = self.svc.top.home.layout()[name]
        r = r[0] if name.startswith("cell") else r
        self.tap(r[0] + r[2] // 2, r[1] + r[3] // 2)
        self.tick(0.2)

    def view(self, v):
        self.svc.top.home.view = v

    def fill_app(self, fill="on"):
        """An app open, shown filled: the virtual screen (TopSource) with today's gestures and top bar."""
        self.open_app()
        self.view("app")
        self.svc.cfg.values["fill"] = fill
        self.tick()
        self.assertIs(self.m.src, self.svc.top.src)

    def test_grid_long_press_pins(self):
        self.apps()
        top = self.svc.top
        self.press("apps")
        self.assertEqual([a["id"] for a in top.home.apps], ["calc", "cydscreen", "notes"])
        x, y, w, hh = top.home.layout()["cell2"][0]
        with mock.patch.object(top, "_open_app") as op:
            self.touch(x + w // 2, y + hh // 2, True)
            self.tick(0.7)   # held 0.6 s: pinned, first in the grid
            self.touch(x + w // 2, y + hh // 2, False)
            self.tick(0.2)
            self.assertFalse(op.called)   # the release doesn't open it
            self.assertEqual((self.svc.cfg.get("app_pins"), top.src.label), ("notes", "Pinned"))
            self.assertEqual([(a["id"], a.get("pin")) for a in top.home.apps],
                             [("notes", True), ("calc", None), ("cydscreen", None)])
            self.press("cell0")   # a short tap still opens
            self.assertTrue(op.called)
        with open(self.svc.cfg.path) as f:
            self.assertIn("app_pins=notes", f.read())   # kept in settings.conf

    def test_app_tap_interrupts_active_wait(self):
        self.apps()
        svc, m = self.svc, self.m
        svc.key_at = 100.
        svc.frame_cap(m, 100.)
        self.assertFalse(m.idle_wake())
        svc.on_touch(15, 30, True)
        svc.on_touch(15, 30, False)
        svc.bar_tick(m, 100.)
        self.assertEqual(len(svc.taps), 2)
        with mock.patch.object(m.link, "pump") as pump:
            m._idle(time.monotonic() + .2)
            pump.assert_not_called()
        with mock.patch.object(svc, "cyd_stats"), mock.patch.object(svc.top, "tick", return_value=None):
            svc.top_tick(m, 101.)
        self.assertTrue(m.redraw_after_input)
        self.assertFalse(svc.taps)

    def test_quiet_apps_and_motion(self):
        self.apps()
        svc, m = self.svc, self.m
        base = (m.period, m.fast_period)
        svc.key_at = svc.top.keys.at = 100.
        m.reset, m.recent = False, [False, True, False]
        svc.frame_cap(m, 100)
        svc.frame_cap(m, 103)
        self.assertEqual(m.fast_period, .2)
        svc.frame_cap(m, 109)
        self.assertEqual(m.fast_period, .5)
        self.assertFalse(m.idle_wake())
        svc.key_at = 109.01
        self.assertTrue(m.idle_wake())
        svc.frame_cap(m, 109.02)
        self.assertEqual((m.period, m.fast_period), base)
        svc.frame_cap(m, 120)
        self.assertEqual(m.fast_period, .5)
        m.recent = [True, True]
        svc.frame_cap(m, 121)
        self.assertEqual((m.period, m.fast_period), base)
        m.recent = []
        svc.cfg.values["app_idle"] = "off"
        svc.frame_cap(m, 135)
        self.assertEqual((m.period, m.fast_period), base)

    def test_battery_caps_home_not_video(self):
        self.apps()
        top, m = self.svc.top, self.m
        base = (m.period, m.fast_period)
        top.home.hud = {"battery": 50, "charging": False, "discharging": True}
        self.svc.frame_cap(m)
        self.assertEqual((m.period, m.fast_period), base)   # a CYD (HomeSource) keeps today's rates
        if not cydbig.available():
            return
        top.set_screen(800, 480, "auto")
        self.assertIsInstance(top.home, cydbig.BigSource)
        top.home.hud = {"battery": 50, "charging": False, "discharging": True}
        self.svc.frame_cap(m)
        self.assertGreaterEqual(min(m.period, m.fast_period), 0.2)   # Home, menus and apps: at most 5 fps
        # Plugged in with a stale HUD and a "Not charging" fuel gauge.
        self.svc.bat = (100, False, 0)
        self.svc.frame_cap(m)
        self.assertEqual((m.period, m.fast_period), base)
        self.svc.bat = (50, True, -400)
        self.svc.frame_cap(m)
        self.assertGreaterEqual(m.fast_period, .2)
        with mock.patch.object(self.svc.ctl, "vsrc", object()):   # a video keeps its own rate
            self.svc.frame_cap(m)
            self.assertEqual((m.period, m.fast_period), base)
        top.home.view = "maze"   # and so does the maze
        self.svc.frame_cap(m)
        self.assertEqual((m.period, m.fast_period), base)

    def test_scan_label_only_on_the_big_screen(self):
        self.apps()
        top = self.svc.top
        self.svc.on_scan(0, None)   # a failed scan (nothing written)
        self.assertIsNone(top.src.label)   # the CYD's screen as today
        if not cydbig.available():
            return
        top.set_screen(800, 480, "auto")
        self.svc.on_scan(0, None)
        self.assertEqual(top.src.label, "Wi-Fi scan failed")

    # ---- the slot ----
    def test_apps_mode_starts_and_stops_slot(self):
        self.apps()
        top = self.svc.top
        self.assertTrue(top.slot.alive())
        self.assertEqual(top.slot.fbdev, self.vfb)
        self.assertIs(self.m.src, top.home)   # Home, drawn by cydscreen
        self.tick()
        self.assertEqual(self.svc.status.get("top_error"), "")
        self.svc.apply_mode(self.m, "apps")   # again (a video ended, a new link): the same slot
        top.ops.join()
        self.assertIs(self.svc.top, top)
        self.assertEqual(self.lines("start"), ["start"])
        self.svc.apply_mode(self.m, "mirror")
        top.ops.join()
        self.assertFalse(top.slot.alive())
        self.assertIs(self.m.src, self.svc.fb)

    def test_slot_start_failure_reported(self):
        os.environ["FAKE_SLOT_FAIL"] = "1"
        with self.assertLogs("cydscreen", "WARNING"):
            self.svc.apply_mode(self.m, "apps")
            self.svc.top.ops.join()
        self.tick()
        err = "cpzs-slot: the virtual screen isn't available"
        self.assertEqual((self.svc.top.error, self.svc.status["top_error"]), (err, err))
        self.assertEqual(self.svc.top.home.label, err)   # the message on the CYD
        self.svc.on_key(1, True)   # cydscreen keeps serving
        self.svc.on_key(1, False)
        self.tap(50, 50)
        self.svc.apply_mode(self.m, "mirror")
        self.assertIs(self.m.src, self.svc.fb)

    def test_slot_error_is_never_a_launcher_line(self):
        os.environ.update(FAKE_SLOT_FAIL="1", FAKE_SLOT_NOISE="1")
        with self.assertLogs("cydscreen", "WARNING"):
            self.svc.apply_mode(self.m, "apps")
            self.svc.top.ops.join()
        self.assertEqual(self.svc.top.error, "cpzs-slot: the virtual screen isn't available")

    def test_slot_ending_with_launcher_lines_only(self):
        os.environ["FAKE_SLOT_NOISE"] = "1"
        self.apps()
        top = self.svc.top
        top.slot.proc.kill()
        self.assertTrue(wait_for(lambda: not top.slot.alive()))
        time.sleep(0.2)   # its stderr read to the end
        self.tick()
        self.assertEqual(top.error, "the top screen stopped")

    def test_top_picture_from_vfb(self):
        self.apps()
        self.view("app")   # at 1:1 the app is drawn at y=20, between the status line and the buttons
        with open(self.vfb, "rb") as f:
            self.assertEqual(self.m.src.read()[2 * 320 * 20:2 * 320 * 190], f.read())
        self.assertEqual((self.m.src.w, self.m.src.h), (320, 240))

    def test_touch_to_slot_scaled(self):
        self.apps()
        self.fill_app()   # Fill screen: a tap on the app in the virtual screen's pixels (240 rows shown as 170)
        self.tap(20, 96)
        self.tick(0.4)
        self.assertTrue(wait_for(lambda: len(self.lines("touch")) == 2))
        self.assertEqual(self.lines("touch"), ["touch 20 68 1", "touch 20 68 0"])
        self.assertEqual(self.kb, ["cyd"])
        self.svc.touch_sent = False
        self.svc.touch_tick(self.m)
        self.assertTrue(self.svc.touch_sent)   # touch mode forced on, whatever the Touch setting

    def test_six_keys_to_slot_in_apps_mode(self):
        self.apps()
        for k in range(1, 7):
            self.svc.on_key(k, True)
            self.svc.on_key(k, False)
        want = [cz.KEYMAP[k][0] for k in range(1, 7)]
        self.assertTrue(wait_for(lambda: len(self.lines("key")) == 12))
        self.assertEqual(self.lines("key"), [ln for c in want for ln in ("key %d 1" % c, "key %d 0" % c)])

    # ---- gestures on an app ----
    def test_tap_on_app_gives_keyboard_and_touches(self):
        self.apps()
        self.open_app()
        self.view("app")
        self.tap(100, 70)
        self.assertEqual(self.lines("touch"), [])   # it might be a double tap
        self.tick(0.4)
        self.assertEqual(self.kb, ["cyd"])
        self.assertTrue(wait_for(lambda: len(self.lines("touch")) == 2))
        self.assertEqual(self.lines("touch"), ["touch 100 50 1", "touch 100 50 0"])   # the app's own pixels

    def hold(self, x=100, y=50):
        self.touch(x, y, True)
        for _ in range(12):
            self.tick(0.1)
        self.touch(x, y, False)

    def test_hold_on_app_shows_top_bar(self):
        self.apps()
        self.fill_app()
        self.touch(100, 50, True)
        self.tick(0.5)
        self.assertGreater(self.svc.top.src.progress, 0.4)
        self.assertNotEqual(self.m.src.read()[-640:], bytes(640))   # the progress line
        for _ in range(6):
            self.tick(0.1)
        self.touch(100, 50, False)
        src = self.svc.top.src
        self.assertIsNone(src.progress)
        lay = src.bar[0]
        self.assertEqual([b[0] for b in lay["buttons"]], list(cydbar.TOP_BUTTONS))
        self.assertEqual(self.m.src.read()[2 * 320 * lay["top"]:], src.bar[1])
        self.assertEqual(self.lines("touch"), [])
        self.tick(cydtop.Top.BAR_HIDE_S + 0.1)
        self.assertIsNone(src.bar)

    def test_no_hold_on_home(self):
        self.apps()
        self.hold()
        self.assertIsNone(self.svc.top.src.bar)
        time.sleep(0.2)
        self.assertEqual(self.lines("touch"), [])   # Home is cydscreen's: nothing to cp0's launcher

    def bar_button(self, name):
        """A point on the CYD's screen over the top bar's button (the picture is filled: screen != source)."""
        lay = self.svc.top.src.bar[0]
        _, x0, x1 = next(b for b in lay["buttons"] if b[0] == name)
        return next((x, y) for y in range(240) for x in range(0, 320, 2)
                    if (lambda s: x0 + 2 <= s[0] <= x1 - 2 and s[1] >= lay["top"] + 2)(self.m.screen_to_source(x, y)))

    def test_top_bar_close_keyboard_scale(self):
        self.apps()
        self.fill_app()
        self.hold()
        self.tap(*self.bar_button("keyboard"))
        self.assertEqual(self.kb, ["cyd"])
        self.tick(0.2)
        self.tap(*self.bar_button("scale"))
        self.assertEqual(self.svc.cfg.get("fill"), "zoom")
        self.tick(0.2)
        self.tap(*self.bar_button("close"))
        self.assertTrue(wait_for(lambda: "launcher close" in self.lines("launcher")))
        self.assertIsNone(self.svc.top.src.bar)
        self.assertEqual(self.lines("touch"), [])   # the bar's taps don't reach the app

    def test_double_tap_cycles_fill_and_label(self):
        self.apps()
        self.open_app()
        self.view("app")   # 1:1 first, then filled
        self.tap(100, 50)
        self.tap(102, 52)
        self.tick()
        self.assertEqual(self.svc.cfg.get("fill"), "on")
        self.assertEqual(self.svc.top.src.label, "Fill screen")
        self.tick(1.1)
        self.assertIsNone(self.svc.top.src.label)
        self.tap(100, 50)
        self.tap(100, 50)
        self.tap(100, 50)   # four quick taps: two doubles
        self.tap(100, 50)
        self.tick(0.5)
        self.assertEqual(self.svc.cfg.get("fill"), "off")   # on -> zoom -> off
        self.assertIs(self.m.src, self.svc.top.home)   # 1:1 again: the app in its frame
        self.assertEqual(self.lines("touch"), [])
        self.assertEqual(self.kb, [])

    # ---- off the loop (fix round 1) ----
    def timed(self, fn):
        t0 = time.monotonic()
        fn()
        return time.monotonic() - t0

    def test_hanging_slot_never_blocks_the_loop(self):
        os.environ["FAKE_SLOT_HANG"] = "1"
        cydtop.START_S = 0.5
        with self.assertLogs("cydscreen", "WARNING"):
            self.assertLess(self.timed(lambda: self.svc.apply_mode(self.m, "apps")), 0.1)
            self.assertLess(self.timed(self.tick), 0.1)
            self.assertLess(self.timed(self.m.src.read), 0.5)   # Home while it starts (the first read loads fonts)
            self.assertTrue(wait_for(lambda: self.svc.top.error == "cpzs-slot didn't answer"))
        self.tick()
        self.assertEqual(self.svc.status["top_error"], "cpzs-slot didn't answer")

    def test_stubborn_slot_stops_off_the_loop(self):
        os.environ["FAKE_SLOT_STUBBORN"] = "1"
        self.apps()
        slot = self.svc.top.slot
        self.assertLess(self.timed(lambda: self.svc.apply_mode(self.m, "mirror")), 0.1)   # SIGKILL after 5 s, there
        self.assertTrue(wait_for(lambda: not slot.alive()))

    def test_stop_while_starting_gives_up_at_once(self):
        os.environ["FAKE_SLOT_HANG"] = "1"
        self.svc.apply_mode(self.m, "apps")
        self.assertTrue(wait_for(lambda: self.lines("start")))
        self.svc.apply_mode(self.m, "mirror")
        self.assertLess(self.timed(self.svc.top.ops.join), 5.0)   # not START_S (30 here)
        self.assertFalse(self.svc.top.slot.alive())
        self.assertIsNone(self.svc.top.error)

    def test_failed_start_not_retried_on_relink(self):
        os.environ["FAKE_SLOT_FAIL"] = "1"
        with self.assertLogs("cydscreen", "WARNING"):
            self.svc.apply_mode(self.m, "apps")
            self.svc.top.ops.join()
            for _ in range(3):   # the link drops and comes back: mode None, then the file's mode again
                self.svc.mode = None
                self.svc.apply_mode(self.m, "apps")
                self.svc.top.ops.join()
            self.assertEqual(self.lines("start"), ["start"])
            self.assertIsNotNone(self.svc.top.error)
            self.svc.apply_mode(self.m, "mirror")   # set to apps again: one more try
            self.svc.apply_mode(self.m, "apps")
            self.svc.top.ops.join()
        self.assertEqual(self.lines("start"), ["start", "start"])

    def test_quick_toggle_during_a_slow_start_leaves_no_error(self):
        os.environ["FAKE_SLOT_DELAY"] = "0.5"
        self.svc.apply_mode(self.m, "apps")
        self.assertTrue(wait_for(lambda: self.lines("start")))   # the first one is starting
        vfb2 = os.path.join(self.d, "vfb2")
        with open(vfb2, "wb") as f:
            f.write(frame(320, 170, 9))
        os.environ["FAKE_VFB"] = vfb2   # the second start's screen
        self.svc.apply_mode(self.m, "mirror")
        self.svc.apply_mode(self.m, "apps")
        top = self.svc.top
        top.ops.join()
        self.assertEqual(self.lines("start"), ["start", "start"])
        self.assertTrue(top.slot.alive())
        self.assertEqual((top.error, top.src.label, top.src.path, top.slot.fbdev), (None, None, vfb2, vfb2))
        self.tick()
        self.assertEqual(self.svc.status["top_error"], "")
        self.view("app")
        with open(vfb2, "rb") as f:
            self.assertEqual(self.m.src.read()[2 * 320 * 20:2 * 320 * 190], f.read())

    def hook_rig(self):
        """svc.hook runnable on a fake clock: the link's work stubbed, cp0's LCD dark."""
        svc = self.svc
        svc.cfg.load = lambda: False
        svc.bat, svc.bat_at = None, 0
        svc.info = dict(svc.info, fw="0.12.0")
        svc.dark_since, svc.key_at, svc.stats = None, 0, (10 ** 9, 0, 0)
        for n in ("wifi_tick", "scan_tick", "monitor_tick"):
            setattr(svc, n, lambda m, now=None: None)
        svc.touch_tick = lambda m: None
        svc.ctl.used_at = -cz.IN_USE_S
        sent = []
        m = types.SimpleNamespace(last_change=1000.0, recent=[], reset=False, link=types.SimpleNamespace(
            request=lambda cmd, data=b"", *a: sent.append((cmd, data))), info=self.m.info, view_h=0, src=None,
            screen_to_source=self.m.screen_to_source, set_source=self.m.set_source, set_fill=self.m.set_fill,
            set_status=self.m.set_status, zoom=False, vh=170, period=0.1, fast_period=0.03)

        def run(t0, t1):
            t = t0
            with mock.patch.object(cz, "time", types.SimpleNamespace(monotonic=lambda: t)), \
                    mock.patch.object(cz, "backlight_level", lambda: 0):
                while t <= t1:
                    try:
                        svc.hook(m)
                    except cz.CydSleep:
                        return t
                    t += 0.5
        return m, sent, run

    def test_leaving_apps_from_the_settings_file_keeps_the_app(self):
        self.apps()
        svc = self.svc
        svc.cfg.save(mode="apps", setup="grove")   # a whole file: no setup migration on load
        m, _, run = self.hook_rig()
        del svc.cfg.load   # the real load: the file is what cp0's app writes
        svc.linked_with = {k: svc.cfg.get(k) for k in cz.RELINK + cz.WIFI_NET}
        m.jpeg = self.m.jpeg
        self.open_app()
        os.utime(svc.cfg.path, ns=(1, 1))   # a different mtime: a write from elsewhere
        other = cz.Settings(svc.cfg.path)
        other.save(mode="mirror")           # cp0's CYD app leaves Apps mode
        run(1000, 1000)
        self.assertEqual(svc.mode, "apps")
        self.assertTrue(svc.top.slot.alive())
        other.mtime = None
        other.load()
        self.assertEqual(other.get("mode"), "apps")   # the file says apps again
        self.assertEqual(svc.status["top_msg"], "Close Notes on the CYD first")
        self.assertEqual(svc.top.src.label, "Close Notes on the CYD first")
        run(1001.5, 1001.5)
        self.assertIsNone(svc.top.src.label)   # shown 1 s
        os.unlink(self.app)   # closed on top: now it may leave
        other.save(mode="mirror")
        run(1002, 1002)
        self.assertEqual(svc.mode, "mirror")
        svc.top.ops.join()
        self.assertFalse(svc.top.slot.alive())

    def test_mode_change_while_unlinked_keeps_the_app(self):
        self.apps()
        svc = self.svc
        svc.cfg.save(mode="apps", setup="grove")
        m, _, run = self.hook_rig()
        del svc.cfg.load
        svc.linked_with = {k: svc.cfg.get(k) for k in cz.RELINK + cz.WIFI_NET}
        m.jpeg = self.m.jpeg
        self.open_app()
        svc.mode = None   # the link lost, or the CYD asleep: the slot runs on
        os.utime(svc.cfg.path, ns=(1, 1))
        other = cz.Settings(svc.cfg.path)
        other.save(mode="mirror")   # cp0's CYD app meanwhile
        run(1000, 1000)             # linked again
        self.assertEqual(svc.mode, "apps")
        self.assertTrue(svc.top.slot.alive())
        self.assertEqual(self.lines("start"), ["start"])   # the same slot, not started again
        other.mtime = None
        other.load()
        self.assertEqual(other.get("mode"), "apps")
        self.assertEqual(svc.status["top_msg"], "Close Notes on the CYD first")

    # ---- video ----
    def loop(self):
        stop = []
        self.addCleanup(stop.append, 1)

        def run():
            while not stop:
                self.svc.ctl.tick(self.m)
                self.m.link.pump(0.02)
        threading.Thread(target=run, daemon=True).start()

    def test_scale_button_in_video_bar(self):
        self.svc.mode = "mirror"
        v = types.SimpleNamespace(w=320, h=192, state="playing", paused=False, muted=False, volume=100, sound=True,
                                  length_s=None, msg="", read=lambda: bytes(2 * 320 * 192), position_s=lambda: 1.0,
                                  stats=dict, close=lambda: None)
        self.svc.ctl.vsrc = v
        self.m.set_source(v, 50, False)
        self.svc.on_touch(10, 10, True)
        self.svc.on_touch(10, 10, False)
        self.svc.bar_tick(self.m, 1000.0)
        _, x0, x1 = next(b for b in self.m.bar["buttons"] if b[0] == "scale")
        self.svc.on_touch((x0 + x1) // 2, self.m.bar["top"] + 2, True)
        self.svc.on_touch((x0 + x1) // 2, self.m.bar["top"] + 2, False)
        self.svc.bar_tick(self.m, 1000.2)
        self.assertEqual(self.svc.cfg.get("fill"), "on")
        self.assertIn("Fill screen", cydbar.status_text(dict(self.m.bar_state)))
        self.svc.bar_tick(self.m, 1001.3)
        self.assertNotIn("Fill screen", cydbar.status_text(dict(self.m.bar_state)))

    def test_video_refused_with_top_app(self):
        self.apps()
        self.open_app()
        self.loop()
        self.assertEqual(self.svc.ctl.cmd_video({"source": "pattern"}), cz._err("The CYD has Notes: close it first"))

    def test_video_over_list_ok(self):
        self.apps()
        self.loop()
        self.assertEqual(self.svc.ctl.cmd_video({"source": "pattern"}), {"ok": True})
        self.assertTrue(wait_for(lambda: isinstance(self.m.src, cydvideo.VideoSource)))
        self.assertTrue(self.svc.top.slot.alive())
        self.svc.ctl.cmd_video_stop({})
        self.assertTrue(wait_for(lambda: self.m.src is self.svc.top.home))   # Home again

    def test_video_floor(self):
        self.apps()
        self.loop()
        with mock.patch.object(cydtop, "mem_available_kb", lambda: 81919):
            self.assertEqual(self.svc.ctl.cmd_video({"source": "pattern"}),
                             cz._err("Not enough memory: close an app first"))
        with mock.patch.object(cydtop, "mem_available_kb", lambda: 81920):
            self.assertEqual(self.svc.ctl.cmd_video({"source": "pattern"}), {"ok": True})

    def test_leave_apps_mode_refused_with_app(self):
        self.apps()
        self.svc.cfg.save(mode="apps")
        self.open_app()
        self.assertEqual(self.svc.ctl.cmd_set({"key": "mode", "value": "mirror"}),
                         cz._err("Close Notes on the CYD first"))
        self.assertEqual(self.svc.cfg.get("mode"), "apps")
        os.unlink(self.app)
        self.assertTrue(self.svc.ctl.cmd_set({"key": "mode", "value": "mirror"})["ok"])

    def test_sleep_rule_apps_mode(self):
        self.apps()
        svc = self.svc
        svc.cfg.values.update(mode="apps", sleep_after="2")
        m, sent, run = self.hook_rig()
        self.assertIsNone(run(1000, 1001.5))   # cp0 dark, but the picture changed at 1000
        self.assertEqual(sent[0], (cz.BACKLIGHT, bytes([255 * svc.cfg.num("brightness", 5, 100) // 100])))
        with mock.patch.object(cz, "time", types.SimpleNamespace(monotonic=lambda: 1001.5)):
            svc.on_touch(5, 5, True)   # a touch on top
        self.assertIsNone(run(1001.5, 1003.0))
        self.assertIsNotNone(run(1003.5, 1010))


    def test_sleep_rule_app_ignores_the_status_line(self):
        """An app shown at 1:1: Home's status line keeps changing the picture; only the app's own bytes count."""
        self.apps()
        svc = self.svc
        svc.cfg.values.update(mode="apps", sleep_after="2")
        svc.top.home.view = "app"
        m, sent, run = self.hook_rig()
        m.last_change = 1010.0   # the status line changed the picture just now
        svc.top.home.app_changed_at = 1000.0   # the app itself, long ago
        self.assertIsNotNone(run(1004, 1010))
        svc.dark_since = None
        svc.top.home.app_changed_at = 1010.0   # the app changing keeps it awake
        self.assertIsNone(run(1004, 1010))

    # ---- keyboard, close, open on the CYD, the CYD lost, Screens commands (Task 5) ----
    def cp0_start(self, app="notes", stubborn=False):
        """The stock launcher running app on cp0 (stubborn: the app has a child that ignores SIGTERM)."""
        flag = os.path.join(self.d, "stubborn") if stubborn else "-"
        code = ("import subprocess, sys, time\n"
                "subprocess.Popen([sys.argv[1]]).wait()\n"   # the app's Exec, nothing added: _cp0 matches it whole
                "time.sleep(600)\n")
        p = subprocess.Popen([self.launcher, "-c", code, os.path.join(self.d, "bin", app)],
                             env=dict(os.environ, FAKE_STUBBORN=flag))
        self.end_tree(p)
        self.assertTrue(wait_for(lambda: len(cydtop._tree(p.pid)) >= (3 if stubborn else 2) and
                                 (not stubborn or os.path.exists(flag))))
        return p

    def end_tree(self, p):

        def end():
            for q in cydtop._tree(p.pid):
                try:
                    os.kill(q, signal.SIGKILL)
                except OSError:
                    pass
            p.wait()
        self.addCleanup(end)

    def gone(self, pid):
        st = cydtop._stat(pid)
        return st is None or st[1] == "Z"

    def test_close_cp0_sigterm_then_kill(self):
        launcher = self.cp0_start(stubborn=True)
        pid, name, id_ = cydtop._cp0()
        self.assertEqual((name, id_), ("Notes", "notes"))
        self.assertEqual(cydtop.cp0_app(), (pid, "Notes"))
        tree = cydtop._tree(pid)
        self.assertEqual(len(tree), 2)
        took = self.timed(lambda: cydtop.close_tree(pid))
        self.assertTrue(2.9 <= took < 5.0, took)   # the stubborn one: SIGKILL after 3 s
        self.assertTrue(wait_for(lambda: all(self.gone(q) for q in tree)))
        self.assertIsNone(launcher.poll())   # never the launcher
        self.assertTrue(wait_for(lambda: cydtop._cp0() is None))

    def test_close_both(self):
        self.apps()
        self.open_app()
        launcher = self.cp0_start()
        pid = cydtop.cp0_app()[0]
        self.assertEqual(self.svc.ctl.cmd_screens_close({"which": "sideways"}), cz._err("which: cp0, cyd or both"))
        self.assertEqual(self.svc.ctl.cmd_screens_close({"which": "both"}), {"ok": True})
        self.assertTrue(wait_for(lambda: "launcher close" in self.lines("launcher")))
        self.assertTrue(wait_for(lambda: self.gone(pid)))
        self.assertIsNone(launcher.poll())
        self.assertTrue(wait_for(lambda: not os.path.exists(self.app)))
        self.assertEqual(self.svc.ctl.cmd_screens_close({"which": "both"}), cz._err("No app open"))

    def test_chord_up_moves_cp0_app(self):
        self.apps()
        self.svc.top.keys.watch(self.kbd)
        self.cp0_start()
        pid = cydtop.cp0_app()[0]
        os.write(self.kbd_w, evs((CTRL, 1), (ALT, 1), (UP, 1), (UP, 0), (ALT, 0), (CTRL, 0)))
        self.assertTrue(wait_for(lambda: "launcher open notes" in self.lines("launcher")))
        self.assertTrue(self.gone(pid))   # closed first
        self.assertEqual(self.grabs, [])   # cp0 had the keyboard: only watched

    def test_move_up_no_desktop_match(self):
        self.apps()
        p = self.cp0_start("M5CardputerZero-Other")
        self.assertIsNone(cydtop.cp0_app())   # unknown: never guessed
        self.assertEqual(self.svc.ctl.cmd_screens_move_up({}), cz._err("No app on cp0"))
        self.assertEqual(self.svc.ctl.cmd_screens_close({"which": "cp0"}), cz._err("No app on cp0"))
        time.sleep(0.2)
        self.assertEqual(len(cydtop._tree(p.pid)), 2)   # left running

    def test_launcher_never_taken_for_the_app(self):
        code = "import subprocess, sys, time; subprocess.Popen([sys.argv[1], '-c', 'import time; time.sleep(600)']); " \
               "time.sleep(600)"
        p = subprocess.Popen([self.launcher, "-c", code, self.launcher])   # a wrapper: a launcher under a launcher
        self.end_tree(p)
        self.assertTrue(wait_for(lambda: len(cydtop._tree(p.pid)) == 2))
        self.assertIsNone(cydtop._cp0())

    def test_slot_ending_returns_keyboard(self):
        self.apps()
        top = self.svc.top
        top.keys.watch(self.kbd)
        top.keys.give("cyd")
        top.slot.proc.kill()
        self.assertTrue(wait_for(lambda: not top.slot.alive()))
        top.watch_tick(self.t)
        self.assertEqual((top.keys.holder, self.grabs), ("cp0", [True, False]))
        top.keys.give("cyd")   # Ctrl+Alt+Tab and screens-keyboard to=cp0 still bring it back
        self.assertEqual(self.svc.ctl.cmd_screens_keyboard({"to": "cp0"}), {"ok": True, "keyboard": "cp0"})
        self.assertEqual(self.svc.ctl.cmd_screens_keyboard({"to": "cyd"}), cz._err("Apps mode isn't on"))

    def test_close_while_lost_freezes_again(self):
        self.apps()
        top = self.svc.top
        self.open_app()
        top.watch_tick(self.t)
        top.linked(1000.0)
        top.lost_tick(1010.0)
        self.assertTrue(top.frozen)
        self.assertEqual(self.svc.ctl.cmd_screens_close({"which": "cyd"}), {"ok": True})
        self.assertTrue(wait_for(lambda: "launcher close" in self.lines("launcher")))
        self.assertTrue(wait_for(lambda: top.frozen and cydtop._stat(top.slot.pid)[1] == "T"))
        self.assertFalse(top.active())
        top.give_keyboard("cyd")
        self.assertEqual(top.keys.holder, "cp0")

    def test_back_during_close_while_lost_stays_thawed(self):
        self.apps()
        top = self.svc.top
        self.open_app()
        top.watch_tick(self.t)
        top.linked(1000.0)
        top.lost_tick(1010.0)
        freeze, back = top.slot.freeze, []

        def freeze_as_cyd_returns():   # the CYD comes back between the close's check and its SIGSTOP
            t = threading.Thread(target=top.linked, args=(1011.0,))
            t.start()
            t.join(0.3)   # blocked on the lock: it runs once the refreeze is done
            freeze()
            back.append(t)
        top.slot.freeze = freeze_as_cyd_returns
        self.assertEqual(self.svc.ctl.cmd_screens_close({"which": "cyd"}), {"ok": True})
        self.assertTrue(wait_for(lambda: back))
        back[0].join()
        top.slot.freeze = freeze
        self.assertEqual((top.lost, top.frozen), (False, False))
        self.assertNotEqual(cydtop._stat(top.slot.pid)[1], "T")
        self.assertTrue(top.active())
        top.frozen = True   # frozen by anything at all: a pass with a link thaws it
        top.slot.freeze()
        top.linked(1012.0)
        self.assertFalse(top.frozen)
        self.assertTrue(wait_for(lambda: cydtop._stat(top.slot.pid)[1] != "T"))

    def test_chord_failure_on_the_cyd(self):
        self.apps()
        top = self.svc.top
        top.keys.watch(self.kbd)
        os.write(self.kbd_w, evs((CTRL, 1), (ALT, 1), (UP, 1), (UP, 0), (ALT, 0), (CTRL, 0)))
        self.assertTrue(wait_for(lambda: top.msg == "No app on cp0"))
        self.assertEqual(top.src.label, "No app on cp0")
        self.assertEqual(self.svc.ctl.cmd_screens({})["error"], "No app on cp0")

    def test_status_line_keyboard_here(self):
        self.apps()
        svc = self.svc
        svc.cfg.values.update(mode="apps")
        m, _, run = self.hook_rig()
        run(1000, 1000)
        self.assertEqual(m.note, "")
        svc.top.keys.give("cyd")
        run(1000.5, 1000.5)
        self.assertEqual(m.note, "Keyboard: here")
        cyd, link, info = linked_cyd("0.11.0")
        mm = cz.Mirror(link, Source([frame(320, 170)]), info, period=0.01, follow_backlight=False, status=True)
        mm.note = "Keyboard: here"
        n = [0]
        mm.run(lambda: n.__setitem__(0, n[0] + 1) or n[0] > 3)
        self.assertTrue(cyd.status.startswith("Keyboard: here   "), cyd.status)

    def test_move_up_refused_with_top_app(self):
        self.apps()
        self.open_app("Calc")
        self.cp0_start()
        self.assertEqual(self.svc.ctl.cmd_screens_move_up({}), cz._err("The CYD has Calc: close it first"))

    def test_top_app_exit_returns_keyboard(self):
        self.apps()
        top = self.svc.top
        top.keys.watch(self.kbd)
        self.open_app()
        top.watch_tick(self.t)
        top.keys.give("cyd")
        self.assertEqual((top.keys.holder, self.grabs), ("cyd", [True]))
        top.watch_tick(self.t + 1)
        self.assertEqual(top.keys.holder, "cyd")
        os.unlink(self.app)   # the app on top quit
        top.watch_tick(self.t + 2)
        self.assertEqual((top.keys.holder, self.grabs), ("cp0", [True, False]))

    def test_restart_does_not_assume_grab(self):
        self.apps()
        self.svc.top.keys.watch(self.kbd)
        self.svc.top.keys.give("cyd")
        self.svc.apply_mode(self.m, "mirror")   # Apps mode ends: the keyboard back
        self.assertEqual((self.svc.top.keys.holder, self.grabs), ("cp0", [True, False]))
        self.svc.apply_mode(self.m, "apps")
        self.svc.top.ops.join()
        self.assertEqual((self.svc.top.keys.holder, self.grabs), ("cp0", [True, False]))
        self.assertEqual((cydtop.KeyRouter(None).holder, cydtop.KeyRouter(None).grabbed), ("cp0", False))

    def test_cyd_lost_freezes_after_10s(self):
        self.apps()
        top = self.svc.top
        top.keys.watch(self.kbd)
        top.keys.give("cyd")
        state = lambda: cydtop._stat(top.slot.pid)[1]   # noqa: E731
        top.linked(1000.0)
        top.lost_tick(1009.9)
        self.assertEqual((top.frozen, top.keys.holder), (False, "cyd"))
        top.lost_tick(1010.0)
        self.assertEqual((top.frozen, top.keys.holder), (True, "cp0"))
        self.assertTrue(wait_for(lambda: state() == "T"))
        self.assertEqual(self.svc.ctl.cmd_screens({})["top"]["frozen"], True)
        self.assertEqual(self.svc.ctl.cmd_screens_keyboard({"to": "cyd"}), cz._err("The CYD isn't connected"))
        self.assertEqual(self.svc.ctl.cmd_screens_open({"id": "calc"}), cz._err("The CYD isn't connected"))
        top.linked(1011.0)   # back
        self.assertFalse(top.frozen)
        self.assertTrue(wait_for(lambda: state() != "T"))
        top.asleep = True   # the CYD sleeping isn't lost
        top.lost_tick(1100.0)
        self.assertFalse(top.frozen)

    def test_screens_status(self):
        self.svc.cfg.values["mode"] = "apps"
        self.apps()
        self.open_app()
        self.cp0_start("calc")
        self.assertEqual(self.svc.ctl.cmd_screens({}), {
            "ok": True, "apps_mode": True, "keyboard": "cp0", "top": {"app": "Notes", "id": "notes", "frozen": False},
            "cp0": {"app": "Calc"}, "apps": [{"id": "calc", "name": "Calc"}, {"id": "cydscreen", "name": "CYD Screen"},
                               {"id": "notes", "name": "Notes"}],
            "error": ""})
        self.assertEqual(self.svc.ctl.cmd_screens_keyboard({"to": "toggle"}), {"ok": True, "keyboard": "cyd"})
        self.assertEqual(self.svc.ctl.cmd_screens_keyboard({"to": "cp0"}), {"ok": True, "keyboard": "cp0"})
        self.assertEqual(self.svc.ctl.cmd_screens_keyboard({"to": "x"}), cz._err("to: cp0, cyd or toggle"))

    def test_screens_open_refused_with_top_app(self):
        self.assertEqual(self.svc.ctl.cmd_screens_open({"id": "calc"}), cz._err("Apps mode isn't on"))
        self.apps()
        self.open_app()
        self.assertEqual(self.svc.ctl.cmd_screens_open({"id": "calc"}), cz._err("The CYD has Notes: close it first"))
        os.unlink(self.app)
        self.assertEqual(self.svc.ctl.cmd_screens_open({"id": "calc"}), {"ok": True})
        self.assertIn("launcher open calc", self.lines("launcher"))
        self.assertEqual(self.svc.ctl.cmd_screens_open({"id": 5}), cz._err("id: an app's id"))

    def test_top_key(self):
        self.apps()
        self.assertEqual(self.svc.ctl.cmd_top_key({"code": KEY_A, "value": 1}), {"ok": True})
        self.assertTrue(wait_for(lambda: "key 30 1" in self.lines("key")))
        self.assertEqual(self.svc.ctl.cmd_top_key({"code": KEY_A, "value": 3})["ok"], False)
        self.assertEqual(self.svc.ctl.cmd_top_key({"code": 9999, "value": 1})["ok"], False)

    # ---- the keyboard's frame on the CYD (item 11) ----
    def px(self, img, x, y):
        return struct.unpack_from("<H", img, 2 * (y * 320 + x))[0]

    def edges(self, x0, x1):   # points on the frame's 3 px, and just inside it
        on = [(x0, 0), (x0 + 2, 80), (x1, 169), (x1 - 2, 80), (160, 2), (160, 167), (x0, 169), (x1, 0)]
        return on, [(x0 + 3, 80), (x1 - 3, 80), (160, 3), (160, 166)]

    def test_keyboard_frame_in_each_fill(self):
        self.apps()
        top = self.svc.top
        self.view("app")
        with open(self.vfb, "rb") as f:
            raw = f.read()
        for fill in ("off", "stretch", "zoom"):
            self.svc.cfg.values["fill"] = {"stretch": "on"}.get(fill, fill)   # Fill and Zoom: the virtual screen shown
            self.svc.picture(self.m)   # as the settings' reload does
            top.keys.give("cyd")
            self.tick()
            x0, x1 = 0, 319
            if fill == "zoom":   # the sides the CYD crops: the frame on the columns it shows
                x0, x1 = self.m.screen_to_source(0, 0)[0], self.m.screen_to_source(319, 0)[0]
                self.assertTrue(0 < x0 < x1 < 319)
            img = top.src.read()
            on, inside = self.edges(x0, x1)
            for x, y in on:
                self.assertEqual(self.px(img, x, y), 0x07E0, (fill, x, y))
            for x, y in inside + ([(x0 - 1, 80), (x1 + 1, 80)] if x0 else []):
                self.assertEqual(self.px(img, x, y), self.px(raw, x, y), (fill, x, y))
        top.keys.give("cp0")   # back: white for 1 s, with the label
        self.tick()
        img = top.src.read()
        self.assertEqual([self.px(img, x, y) for x, y in on], [0xFFFF] * len(on))
        self.assertEqual(top.src.label, "Keyboard: cp0")
        self.tick(1.1)
        img = top.src.read()
        self.assertEqual([self.px(img, x, y) for x, y in on], [self.px(raw, x, y) for x, y in on])
        self.assertIsNone(top.src.label)

    def test_keyboard_label_on_handover(self):   # Fill screen and Zoom have no status line to say it
        self.apps()
        top = self.svc.top
        top.keys.give("cyd")
        self.tick()
        self.assertEqual(top.src.label, "Keyboard: here")
        self.tick(1.1)
        self.assertIsNone(top.src.label)

    def test_keyboard_frame_never_left_behind(self):
        self.apps()
        top = self.svc.top
        top.keys.give("cyd")
        self.tick()
        self.assertIsNotNone(top.src.frame)
        top.linked(self.t)
        top.lost_tick(self.t + cydtop.LOST_S)   # the CYD lost: no frame, no flash
        self.assertTrue(top.lost)
        self.tick()
        self.assertIsNone(top.src.frame)
        top.linked(self.t)
        top.keys.give("cyd")
        self.tick()
        top.slot.proc.kill()   # the slot ends
        self.assertTrue(wait_for(lambda: not top.slot.alive()))
        top.watch_tick(self.t)
        self.tick()
        self.assertIsNone(top.src.frame)

    def test_keyboard_frame_gone_with_apps_mode(self):
        self.apps()
        top = self.svc.top
        top.keys.give("cyd")
        self.tick()
        self.assertIsNotNone(top.src.frame)
        self.svc.apply_mode(self.m, "mirror")
        self.assertEqual((top.src.frame, top.home.frame), (None, None))
        self.assertIsNot(self.m.src, top.home)

    def test_keyboard_frame_not_over_a_video(self):
        self.apps()
        self.loop()
        top = self.svc.top
        top.keys.give("cyd")
        self.tick()
        self.assertEqual(self.svc.ctl.cmd_video({"source": "pattern"}), {"ok": True})
        self.assertTrue(wait_for(lambda: isinstance(self.m.src, cydvideo.VideoSource)))   # the frame isn't sent
        self.svc.ctl.cmd_video_stop({})
        self.assertTrue(wait_for(lambda: self.m.src is top.home))
        self.tick()
        self.assertIsNotNone(top.home.frame)   # still the CYD's keyboard: the frame again

    def test_typing_on_the_cyd_is_activity(self):
        self.apps()
        svc = self.svc
        svc.cfg.values.update(mode="apps", sleep_after="2")
        m, sent, run = self.hook_rig()
        svc.top.keys.at = 1001.5   # a key typed into the CYD's app (cp0's keyboard, handed over)
        self.assertIsNone(run(1001.5, 1003.0))
        self.assertIsNotNone(run(1003.5, 1010))

    def test_relative_exec_resolves_against_the_stock_launchers_dir(self):
        base = cydtop.APPLAUNCH_DIR
        self.assertEqual(cydtop._prog_path("bin/jumpbox"), base + "/bin/jumpbox")
        self.assertEqual(cydtop._prog_path("/usr/bin/vim"), "/usr/bin/vim")
        self.assertEqual(cydtop._prog_path("vim"), "vim")
        self.assertTrue(cydtop._same_prog(base + "/bin/jumpbox", "bin/jumpbox"))   # its /proc/<pid>/exe
        self.assertTrue(cydtop._same_prog("bin/jumpbox", "bin/jumpbox"))   # its cmdline
        self.assertFalse(cydtop._same_prog("/opt/bin/jumpbox", "bin/jumpbox"))

    def test_cp0_app_by_its_whole_exec(self):   # two apps of one interpreter: the one whose script runs
        apps = cydtop.APPS_DIR
        py = sys.executable
        for n in ("a", "b"):
            script = os.path.join(self.d, n + ".py")
            with open(script, "w") as f:
                f.write("import time\ntime.sleep(600)\n")
            with open(os.path.join(apps, "py" + n + ".desktop"), "w") as f:
                f.write("[Desktop Entry]\nType=Application\nName=Py %s\nExec=%s %s %%U\n" % (n.upper(), py, script))
        code = "import subprocess, sys; subprocess.Popen(sys.argv[1:]).wait()"
        p = subprocess.Popen([self.launcher, "-c", code, py, os.path.join(self.d, "b.py")])
        self.end_tree(p)
        self.assertTrue(wait_for(lambda: len(cydtop._tree(p.pid)) == 2))
        self.assertEqual(cydtop._cp0()[1:], ("Py B", "pyb"))
        p2 = subprocess.Popen([self.launcher, "-c", code, py, os.path.join(self.d, "b.py"), "extra"])
        self.end_tree(p2)
        for q in cydtop._tree(p.pid):
            os.kill(q, signal.SIGKILL)
        self.assertTrue(wait_for(lambda: len(cydtop._tree(p2.pid)) == 2))
        self.assertTrue(wait_for(lambda: cydtop._cp0() is None))   # an argv no Exec has: unknown, never guessed

    def extra(self, files):
        """EXTRA_APPS_DIR with these .desktop files ({id: text})."""
        os.makedirs(cydtop.EXTRA_APPS_DIR, exist_ok=True)
        for n, text in files.items():
            with open(os.path.join(cydtop.EXTRA_APPS_DIR, n + ".desktop"), "w") as f:
                f.write("[Desktop Entry]\nType=Application\n" + text + "\n")

    def test_extra_apps_union_precedence_and_missing_binary(self):   # 0.18.4: the stock menu's Store and Calculator
        ok = os.path.join(self.d, "bin", "notes")   # an executable
        self.extra({"store": "Name=Store\nExec=%s\nIcon=share/images/store_100.png" % ok,
                    "calculator": "Name=Calculator\nExec=%s" % os.path.join(self.d, "nope"),   # no such program
                    "calc": "Name=Ours\nExec=%s" % ok})   # APPS_DIR has "calc": its entry wins
        got = {e["id"]: e for e in cydtop.desktop_apps()}
        self.assertEqual(sorted(got), ["calc", "cydscreen", "notes", "store"])   # htop is Terminal; calculator missing
        self.assertEqual(got["calc"]["name"], "Calc")
        self.assertEqual(got["store"]["icon"], cydtop.APPLAUNCH_DIR + "/share/images/store_100.png")
        self.assertEqual((got["store"].get("cyd"), got["calc"].get("cyd")), (True, None))   # the grid's CYD badge
        self.assertEqual(len(cydtop.desktop_apps(cydtop.EXTRA_APPS_DIR)), 3)   # an explicit dir: just that one, unchecked

    def test_terminal_tiles_listed_any_size_never_cp0s(self):   # the terminal package's CLI and Python tiles
        term = os.path.join(self.d, "bin", "notes")   # stands for /usr/share/APPLaunch/bin/cpz-terminal
        self.extra({"cli": "Name=CLI\nExec=%s\nX-CPZ-AnySize=true\nIcon=share/images/cli_100.png" % term,
                    "python": "Name=Python\nExec=%s python3\nX-CPZ-AnySize=true\nIcon=share/images/python_100.png" % term})
        got = {e["id"]: e for e in cydtop.desktop_apps()}
        self.assertEqual((got["cli"]["name"], got["cli"]["any_size"]), ("CLI", True))
        self.assertEqual((got["python"]["name"], got["python"]["any_size"]), ("Python", True))
        self.assertIsNone(cydtop._cp0())   # not children of cp0's launcher: never reported as cp0's

    def test_cp0_recognises_an_extra_app(self):   # "Move up" etc. work for the Store
        tool(os.path.join(self.d, "bin"), "storeapp", "#!" + sys.executable + "\n" + CP0_APP)
        self.extra({"store": "Name=Store\nExec=%s" % os.path.join(self.d, "bin", "storeapp")})
        self.cp0_start("storeapp")
        self.assertEqual(cydtop._cp0()[1:], ("Store", "store"))

    def test_stock_launcher_on_the_cyd_is_not_cp0s(self):   # 0.18.5: cp0's own menu (CLI, Python, Settings) in the slot
        cyd = os.path.join(self.d, "cyd-launcher")
        os.symlink(sys.executable, cyd)
        self.addCleanup(setattr, cydtop, "CYD_LAUNCHER", cydtop.CYD_LAUNCHER)
        cydtop.CYD_LAUNCHER = cyd
        code = ("import subprocess, sys, time\n"
                "subprocess.Popen(sys.argv[1:]).wait()\n")
        inner = ("import subprocess, sys\n"
                 "subprocess.Popen([sys.argv[1]]).wait()\n")
        p = subprocess.Popen([cyd, "-c", code, self.launcher, "-c", inner, os.path.join(self.d, "bin", "notes")])
        self.end_tree(p)
        self.assertTrue(wait_for(lambda: len(cydtop._tree(p.pid)) == 3))   # cyd-launcher > stock launcher > notes
        cydtop._launchers = set()
        self.assertIsNone(cydtop._cp0())   # notes runs on the CYD, not on cp0
        self.assertEqual(cydtop._launchers, set())
        q = self.cp0_start("calc")   # cp0's own launcher still found alongside
        self.assertEqual(cydtop._cp0()[1:], ("Calc", "calc"))
        self.assertEqual(cydtop._launchers, {q.pid})

    def test_cp0_name_sent_to_launcher(self):
        self.apps()
        top = self.svc.top
        top.watch_tick(self.t)
        top.watch_tick(self.t + 1)
        self.assertEqual(self.lines("launcher cp0"), ["launcher cp0"])   # none, once
        self.cp0_start()
        top.watch_tick(self.t + 2)
        self.assertEqual(self.lines("launcher cp0"), ["launcher cp0", "launcher cp0 Notes"])
        with mock.patch.object(cydtop, "mem_available_kb", lambda: 1):
            self.assertEqual(self.svc.video_top_why(), "Not enough memory: close Notes first")


    # ---- Home, the Apps grid, the app frame and the key strip (the CYD Home design) ----
    def test_apps_mode_hides_bar_seamlessly(self):
        self.apps()
        self.assertEqual(self.cyd.bars, [b"\x00"])   # CYD_BAR 0x18: off
        self.assertEqual(self.cyd.log.count(cz.HELLO), 1)   # the link's own; no second one
        self.assertEqual((self.m.info["bar_y"], self.m.vh), (240, 240))   # Home is the whole screen
        self.assertTrue(self.m.reset)   # sent whole: the firmware's old status text goes too
        self.svc.apply_mode(self.m, "mirror")
        self.assertEqual(self.cyd.bars, [b"\x00", b"\x01"])   # key_bar on: shown again
        self.assertEqual((self.cyd.log.count(cz.HELLO), self.m.info["bar_y"], self.m.vh), (1, 192, 170))

    def test_leave_restores_bar_setting(self):
        self.svc.cfg.values["key_bar"] = "off"
        self.apps()
        self.svc.apply_mode(self.m, "mirror")
        self.assertEqual(self.cyd.bars, [b"\x00", b"\x00"])   # it stays hidden
        self.assertEqual(self.m.info["bar_y"], 240)

    def test_apps_mode_old_fw_falls_back(self):
        svc = self.svc
        svc.cfg.values["mode"] = "apps"
        self.assertEqual(svc.hello_flags(), cz.HELLO_NO_BAR)   # what session()'s HELLO asks
        cyd, link, info = linked_cyd("0.15.9")   # linked with the bar (a HELLO without the flag)
        m = cz.Mirror(link, svc.fb, info, follow_backlight=False, status=False)
        with self.assertRaises(cz.Relink):   # a new HELLO: there is no other way to hide the bar
            svc.apply_mode(m, "apps")
        self.assertFalse(getattr(cyd, "bars", []))
        cyd = FakeCYD(fw="0.15.9")   # the next session's HELLO
        link = cz.Link(FakePort(cyd))
        info, _ = cz.handshake(link, first_wait=2.0, flags=svc.hello_flags())
        self.assertEqual(info["bar_y"], 240)
        m = cz.Mirror(link, svc.fb, info, follow_backlight=False, status=False)
        svc.mode = None
        svc.apply_mode(m, "apps")   # no bar: nothing more to do
        svc.top.ops.join()
        self.assertIs(m.src, svc.top.home)
        svc.cfg.values["mode"] = "mirror"
        self.assertEqual(svc.hello_flags(), 0)
        with self.assertRaises(cz.Relink):   # leaving: the bar back the same way
            svc.apply_mode(m, "mirror")
        self.assertFalse(getattr(cyd, "bars", []))

    def test_grid_open_ok(self):
        self.apps()
        top = self.svc.top
        self.press("apps")
        self.assertEqual((top.home.view, top.home.page), ("grid", 0))
        self.assertEqual([a["name"] for a in top.home.apps], ["Calc", "CYD Screen", "Notes"])   # cyd-launcher's list
        self.press("cell0")
        self.assertTrue(wait_for(lambda: top.home.view == "app"))
        self.assertIn("launcher open calc", self.lines("launcher"))

    def test_grid_open_refused(self):
        self.apps()
        top = self.svc.top
        why = "Not enough memory: close GPS first"
        top.launcher.open = lambda id_: {"ok": False, "error": why}
        p = mock.patch.object(cydtop, "_now", lambda: self.t)
        p.start()
        self.addCleanup(p.stop)
        self.press("apps")
        self.press("cell0")
        self.assertTrue(wait_for(lambda: top.src.label == why))
        self.tick()
        self.assertEqual((top.home.view, top.home.label), ("grid", why))
        self.tick(2.5)
        self.assertEqual(top.home.label, why)   # 3 s
        self.tick(0.6)
        self.assertIsNone(top.home.label)

    def test_grid_open_refused_slowly_still_shown(self):
        """The 3 s run from the answer, not the press: Launcher.open can take 5 s."""
        self.apps()
        top = self.svc.top
        why = "Not enough memory: close GPS first"

        def slow(id_):
            self.t += 4   # the answer comes 4 s after the press
            return {"ok": False, "error": why}
        top.launcher.open = slow
        p = mock.patch.object(cydtop, "_now", lambda: self.t)
        p.start()
        self.addCleanup(p.stop)
        self.press("apps")
        self.press("cell0")
        self.assertTrue(wait_for(lambda: top.src.label == why))
        self.tick()
        self.assertEqual(top.home.label, why)
        self.tick(2.5)
        self.assertEqual(top.home.label, why)
        self.tick(0.6)
        self.assertIsNone(top.home.label)

    def test_grid_next_then_enter_opens_first_of_page_two(self):
        self.apps()
        top = self.svc.top
        opened = []
        top.launcher.open = lambda id_: (opened.append(id_), {"ok": True})[1]
        self.press("apps")
        top.home.apps = [{"id": "a%d" % i, "name": "A%d" % i, "icon": ""} for i in range(10)]
        self.press("next")
        self.assertEqual((top.home.page, top.sel), (1, 8))
        self.press("prev")
        self.assertEqual((top.home.page, top.sel), (0, 0))
        self.press("next")
        top.route_key(28, 1)
        self.assertTrue(wait_for(lambda: opened))
        self.assertEqual(opened, ["a8"])

    def test_hud_failure_shows_none_not_stale(self):
        self.apps()
        top = self.svc.top
        top.home.hud, top.home.warn = {"battery": 50, "mem_mb": 300}, {"battery": "ok"}
        with mock.patch.object(cydhome, "hud_read", side_effect=OSError("boom")):
            top.hud_busy = True
            top._hud()
        self.assertEqual((top.home.hud, top.home.warn, top.hud_busy), ({}, {}, False))
        self.assertEqual(top.home.hist.get("cpu_pct")[-1:], [None])   # a gap, not a frozen graph

    def test_hud_reuses_the_watchers_cp0(self):
        self.apps()
        top = self.svc.top
        self.cp0_start()
        with mock.patch.object(cydtop, "cp0_app", side_effect=AssertionError("scanned again")):
            top._hud()
        top.watch_tick(self.t)
        self.assertEqual(top.home.running, "Notes")

    def test_waking_leaves_the_maze(self):
        self.apps()
        top = self.svc.top
        top.show("maze")
        top.woke(self.t)
        self.assertEqual(top.home.view, "home")
        top.show("grid")
        top.woke(self.t)
        self.assertEqual(top.home.view, "grid")

    def test_grid_pages_and_home(self):
        self.apps()
        top = self.svc.top
        self.press("apps")
        self.press("next")   # one page only: clamped
        self.assertEqual(top.home.page, 0)
        self.press("home")
        self.assertEqual(top.home.view, "home")

    def test_home_buttons(self):
        self.apps()
        top = self.svc.top
        self.assertFalse({"battery", "network", "gauges", "keyboard"} & set(top.home.layout()))   # information: flat
        self.press("menu")   # the Picture setting, with its name
        self.press("fit_on")
        self.assertEqual((self.svc.cfg.get("fill"), top.src.label), ("on", "Fill screen"))
        self.assertIs(self.m.src, top.home)   # no app shown: Home stays
        self.assertFalse(top.home.menu)
        self.assertEqual(top.home.pressed[0], "fit_on")   # shown pressed for 150 ms
        self.assertLessEqual(top.home.pressed[1] - time.monotonic(), 0.15)

    def test_menu_picture_home_cyd(self):
        self.apps()
        top = self.svc.top
        self.press("menu")
        self.assertTrue(top.home.menu)
        self.assertNotIn("home", top.home.layout())   # only while an app is open
        self.press("fit_zoom")
        self.assertEqual((self.svc.cfg.get("fill"), top.src.label, top.home.menu), ("zoom", "Zoom", False))
        self.tick()
        self.assertEqual(top.home.fill, "zoom")   # the mark
        self.svc.cfg.values["fill"] = "off"   # the menu is in the 1:1 frame
        self.tick()
        self.open_app()
        top.watch_tick(self.t)
        self.view("app")
        self.press("menu")
        self.assertTrue(top.home.menu)
        self.press("home")
        self.assertEqual((top.home.view, top.home.back_app, top.home.menu), ("home", "Notes", False))
        self.press("menu")
        self.press("close")
        self.assertFalse(top.home.menu)

    def test_menu_has_no_cyd_settings_with_an_app_open(self):
        self.apps()
        top = self.svc.top
        self.open_app()
        top.watch_tick(self.t)
        self.view("app")
        self.press("menu")
        self.assertNotIn("cyd", top.home.layout())
        self.press("home")
        self.press("menu")   # Home with the app behind it
        self.assertEqual(top.home.back_app, "Notes")
        self.assertNotIn("cyd", top.home.layout())

    def test_stop_closes_the_menu(self):
        self.apps()
        top = self.svc.top
        self.press("menu")
        self.assertTrue(top.home.menu)
        top.stop(wait=True)
        self.assertFalse(top.home.menu)

    def test_maze_starts_at_cap_5_each_time(self):
        self.apps()
        svc, top = self.svc, self.svc.top
        top.show("maze")
        for _ in range(2):
            self.tap(280, 20)
            self.tick(0.2)
        self.assertEqual(cydhome.MAZE_CAPS[top.home.maze_cap], 0)   # unlocked
        top.show("home")
        for _ in range(5):
            self.press("clock")
        self.assertEqual((top.home.view, cydhome.MAZE_CAPS[top.home.maze_cap]), ("maze", 5))
        top.home.maze_cap = 2
        top.show("home")
        svc.cfg.values.update(mode="apps", screensaver="maze", sleep_after="60")
        m, _, run = self.hook_rig()
        svc.key_at = 1000.0
        run(1031, 1031)
        self.assertEqual((top.home.view, cydhome.MAZE_CAPS[top.home.maze_cap]), ("maze", 5))

    def test_menu_cyd_opens_through_the_launcher(self):
        self.apps()
        self.press("menu")
        self.press("cyd")
        self.assertTrue(wait_for(lambda: "launcher open cydscreen" in self.lines("launcher")))

    def test_menu_tap_outside_closes_and_doesnt_reach_the_app(self):
        self.apps()
        top = self.svc.top
        self.open_app()
        top.watch_tick(self.t)
        self.view("app")
        self.press("menu")
        self.tap(160, 60)
        self.tick(0.4)
        self.assertFalse(top.home.menu)
        time.sleep(0.1)
        self.assertEqual(self.lines("touch"), [])
        self.press("menu")
        top.route_key(1, 1)   # Esc closes it too
        self.assertFalse(top.home.menu)

    def test_no_keyboard_or_mode_buttons(self):
        self.apps()
        self.assertFalse({"keyboard", "mode"} & set(self.svc.top.home.layout()))

    def test_app_end_returns_home(self):
        self.apps()
        top = self.svc.top
        self.open_app()
        top.watch_tick(self.t)
        self.view("app")
        top.keys.give("cyd")
        os.unlink(self.app)   # the app quit
        top.watch_tick(self.t + 1)
        self.assertEqual((top.home.view, top.home.back_app, top.keys.holder), ("home", None, "cp0"))

    def test_strip_sends_keys(self):
        self.apps()
        top = self.svc.top
        self.open_app()
        self.view("app")
        self.press("keys")
        self.assertTrue(top.home.strip)
        self.press("ok")
        self.assertTrue(wait_for(lambda: len(self.lines("key")) == 2))
        self.assertEqual(self.lines("key"), ["key 28 1", "key 28 0"])
        self.press("back")
        self.assertFalse(top.home.strip)

    def test_app_tap_offset(self):
        self.apps()
        self.open_app()
        self.view("app")
        self.tap(100, 120)
        self.tick(0.4)
        self.assertTrue(wait_for(lambda: len(self.lines("touch")) == 2))
        self.assertEqual(self.lines("touch"), ["touch 100 100 1", "touch 100 100 0"])
        self.assertEqual(self.kb, ["cyd"])

    def test_home_back_keeps_app(self):
        self.apps()
        top = self.svc.top
        self.open_app()
        top.watch_tick(self.t)
        self.view("app")
        self.press("menu")
        self.press("home")
        self.assertEqual((top.home.view, top.home.back_app), ("home", "Notes"))
        self.press("back")
        self.assertEqual(top.home.view, "app")
        time.sleep(0.2)
        self.assertNotIn("launcher close", self.lines("launcher"))

    def test_frame_exit_closes_and_goes_home(self):
        self.apps()
        top = self.svc.top
        self.open_app()
        self.view("app")
        self.press("exit")
        self.assertEqual(top.home.view, "home")
        self.assertTrue(wait_for(lambda: "launcher close" in self.lines("launcher")))

    # ---- Full screen (AnySize apps) ----
    def term(self):
        """An AnySize app in the list (as the Terminal)."""
        with open(os.path.join(cydtop.APPS_DIR, "term.desktop"), "w") as f:
            f.write("[Desktop Entry]\nType=Application\nName=Term\nExec=term\nX-CPZ-AnySize=true\n")

    def open_on_cyd(self, id_, fill):
        """Opens id_ with the Picture setting fill; the mode our launcher had when it was asked."""
        self.svc.cfg.values["fill"] = fill
        self.tick()
        top, seen = self.svc.top, []
        real = top.launcher.open
        top.launcher.open = lambda i: (seen.append(self.fbm[-1]), real(i))[1]
        self.assertIsNone(top.open(id_))
        top.launcher.open = real
        return seen[0]

    def test_full_screen_mode_on_open(self):
        self.apps()
        self.term()
        self.assertEqual(self.open_on_cyd("term", "full"), (320, 240))
        self.assertEqual(self.open_on_cyd("term", "on"), (320, 170))
        self.assertEqual(self.open_on_cyd("term", "full"), (320, 240))
        self.assertEqual(self.open_on_cyd("notes", "full"), (320, 170))   # not AnySize: Full screen is Fill screen
        self.tick()
        self.assertEqual(self.fbm[-1], (320, 170))
        self.assertIs(self.m.src, self.svc.top.src)
        self.assertEqual(self.m.view_h, 170)   # stretched, as "on"

    def test_full_screen_follows_picture_and_app_end(self):
        self.apps()
        self.term()
        top = self.svc.top
        self.open_on_cyd("term", "on")
        self.open_app("Term")
        top.watch_tick(self.t)
        self.assertEqual(self.fbm[-1], (320, 170))
        self.svc.cfg.values["fill"] = "full"
        self.tick()
        self.assertEqual(self.fbm[-1], (320, 240))
        n = len(self.fbm)
        self.tick()
        self.tick()
        self.assertEqual(len(self.fbm), n)   # set on a change only
        self.svc.cfg.values["fill"] = "zoom"
        self.tick()
        self.assertEqual(self.fbm[-1], (320, 170))
        self.svc.cfg.values["fill"] = "full"
        self.tick()
        self.assertEqual(self.fbm[-1], (320, 240))
        os.unlink(self.app)   # the app ends
        top.watch_tick(self.t)
        self.tick()
        self.assertEqual(self.fbm[-1], (320, 170))

    def test_full_screen_mode_back_on_stop_and_start(self):
        self.apps()
        self.term()
        self.open_on_cyd("term", "full")
        self.assertEqual(self.fbm[-1], (320, 240))
        self.svc.top.stop(wait=True)
        self.assertEqual(self.fbm[-1], (320, 170))   # the next slot's apps start at 320x170
        self.fbm.append((320, 240))   # left at 240 (a crash): the next start sets 320x170 before any open
        self.svc.top.start()
        self.svc.top.ops.join()
        self.assertEqual(self.fbm[-1], (320, 170))

    def test_any_size_kept_for_an_app_opened_since_the_end(self):
        self.apps()
        self.term()
        top = self.svc.top
        self.open_on_cyd("notes", "full")
        self.open_app("Notes")
        top.watch_tick(self.t)   # the watcher saw Notes
        os.unlink(self.app)   # Notes ends; Term opens before the watcher's next pass (its status: no app yet)
        self.open_on_cyd("term", "full")
        self.assertEqual(self.fbm[-1], (320, 240))
        top.watch_tick(self.t)
        self.tick()
        self.assertTrue(top.any_size)
        self.assertEqual(self.fbm[-1], (320, 240))
        self.open_app("Term")   # Term itself ending still sets 320x170
        top.watch_tick(self.t)
        os.unlink(self.app)
        top.watch_tick(self.t)
        self.tick()
        self.assertEqual(self.fbm[-1], (320, 170))

    def test_full_screen_not_taken_by_an_old_module(self):
        """An old cpzvfb (still loaded after an upgrade) answers FBIOPUT with success but stays 320x170: the size
        read back counts, logged once, Full screen not shown."""
        self.apps()
        self.term()
        top = self.svc.top
        with mock.patch.object(cydtop, "fb_mode", lambda path, w, hh: None):
            with self.assertLogs("cydscreen", "WARNING") as cm:
                self.open_on_cyd("term", "full")
                self.tick()
                self.tick()
            self.assertEqual(len([r for r in cm.output if "320x240" in r]), 1)
        self.assertEqual(top.fb_wh, (320, 170))
        self.view("app")
        self.tick()
        self.assertFalse(top.home.full)

    def test_any_size_kept_for_the_same_app_reopened_since_the_end(self):
        self.apps()
        self.term()
        top = self.svc.top
        self.open_on_cyd("term", "full")
        self.open_app("Term")
        top.watch_tick(self.t)   # the watcher saw Term
        os.unlink(self.app)   # Term ends and opens again before the watcher's next pass (its status: no app yet)
        self.open_on_cyd("term", "full")
        top.watch_tick(self.t)
        self.tick()
        self.assertTrue(top.any_size)
        self.assertEqual(self.fbm[-1], (320, 240))

    def full_screen(self):
        """Term open at Full screen, the mirror caught up with the virtual screen's new size."""
        self.apps()
        self.term()
        with open(self.vfb, "wb") as f:
            f.write(frame(320, 240, 7))
        top = self.svc.top
        self.open_on_cyd("term", "full")
        self.open_app("Term")
        top.watch_tick(self.t)
        self.view("app")
        self.tick()
        self.assertIs(self.m.src, top.src)
        self.assertIsNone(self.m._crop_source(top.src.read()))   # a new size: sent from scratch
        self.tick()
        return top

    def test_full_screen_in_the_cycle_only_for_any_size(self):
        self.apps()
        for any_size, fill, want in ((False, "zoom", "off"), (True, "zoom", "full"), (True, "full", "off"),
                                     (False, "full", "off")):
            self.svc.top.any_size = any_size
            self.svc.cfg.values["fill"] = fill
            self.svc.scale()
            self.assertEqual(self.svc.cfg.get("fill"), want, (any_size, fill))

    def test_full_screen_mirror(self):
        top = self.full_screen()
        self.assertEqual((top.src.w, top.src.h, self.m.w, self.m.h, self.m.view_h), (320, 240, 320, 240, 0))
        with open(self.vfb, "rb") as f:
            self.assertEqual(self.m._crop_source(top.src.read()), f.read())   # the whole CYD, no strip
        self.svc.cfg.values["fill"] = "on"   # back to 320x170: TopSource reads the size again at once
        self.tick()
        top.src.read()
        self.assertEqual((top.src.w, top.src.h), (320, 170))

    def test_full_screen_size_read_once_a_second(self):
        top = self.full_screen()
        calls, top.src.size_at = [], float("-inf")
        with mock.patch.object(cydtop, "fb_size", lambda path: calls.append(path) or self.fbm[-1]), \
                mock.patch.object(cydtop, "_now", lambda: self.t):
            for _ in range(5):
                top.src.read()
            self.t += 1.0
            top.src.read()
        self.assertEqual(len(calls), 2)   # the first frame, then a second on

    def test_full_screen_corner_menu_and_taps(self):
        top = self.full_screen()
        self.tap(20, 96)   # the app: its touchscreen is 320x170, y scaled
        self.tick(0.4)
        self.assertTrue(wait_for(lambda: len(self.lines("touch")) == 2))
        self.assertEqual(self.lines("touch"), ["touch 20 68 1", "touch 20 68 0"])
        self.assertFalse(top.home.menu)
        self.tap(300, 10)   # the top-right corner: the Menu over the app
        self.tick(0.4)
        self.assertTrue(top.home.menu)
        self.tick()
        self.assertIs(self.m.src, top.home)
        self.assertEqual(len(self.lines("touch")), 2)   # not to the app
        self.assertIn("fit_full", top.home.layout())
        self.press("exit")
        self.assertEqual((top.home.view, top.home.menu, top.home.back_app), ("home", False, None))
        self.assertTrue(wait_for(lambda: "launcher close" in self.lines("launcher")))

    def test_fill_switches_source(self):
        self.apps()
        top = self.svc.top
        self.open_app()
        self.view("app")
        self.assertIs(top.src_for("stretch"), top.src)
        self.assertIs(top.src_for("zoom"), top.src)
        self.assertIs(top.src_for(None), top.home)
        self.press("menu")   # the frame's Menu: Fill screen, the virtual screen itself
        self.press("fit_on")
        self.assertEqual(self.svc.cfg.get("fill"), "on")
        self.assertIs(self.m.src, top.src)
        self.assertEqual(self.m.view_h, 170)
        self.svc.cfg.values["fill"] = "off"   # its top bar's Scale back to 1:1
        self.tick()
        self.assertIs(self.m.src, top.home)
        self.view("home")
        self.assertIs(top.src_for("stretch"), top.home)   # Home is never filled

    def test_route_key_views(self):
        self.apps()
        top = self.svc.top
        self.press("apps")
        top.route_key(106, 1)   # Right: Calc, CYD Screen, Notes
        top.route_key(106, 0)
        top.route_key(106, 1)
        top.route_key(106, 0)
        top.route_key(28, 1)    # Enter
        self.assertTrue(wait_for(lambda: "launcher open notes" in self.lines("launcher")))
        self.assertTrue(wait_for(lambda: top.home.view == "app"))
        top.route_key(30, 1)
        self.assertTrue(wait_for(lambda: "key 30 1" in self.lines("key")))
        self.view("grid")
        top.route_key(1, 1)   # Esc
        self.assertEqual(top.home.view, "home")

    def test_no_drag_to_launcher(self):
        self.apps()
        for v in ("home", "grid"):
            self.view(v)
            self.touch(100, 100, True)
            self.touch(160, 140, True)   # a drag
            self.touch(200, 180, True)
            self.touch(200, 180, False)
            self.tick(0.5)
        time.sleep(0.2)
        self.assertEqual(self.lines("touch"), [])

    def test_five_taps_maze(self):
        self.apps()
        top = self.svc.top
        for _ in range(4):
            self.press("clock")
        self.assertEqual(top.home.view, "home")   # a tap on the clock alone does nothing
        self.press("clock")
        self.assertEqual(top.home.view, "maze")
        self.tap(10, 200)   # any tap stops it
        self.assertEqual(top.home.view, "home")
        top.home.view = "maze"
        top.route_key(30, 1)   # and any key
        self.assertEqual(top.home.view, "home")

    def test_maze_fps_button_cycles(self):
        self.apps()
        top = self.svc.top
        top.show("maze")
        caps = []
        for _ in range(3):
            self.tap(280, 20)
            self.tick(0.2)
            caps.append(cydhome.MAZE_CAPS[top.home.maze_cap])
        self.assertEqual(caps, [10, 0, 5])
        self.assertEqual(top.home.view, "maze")
        self.tap(100, 150)   # elsewhere: Home
        self.assertEqual(top.home.view, "home")

    def test_screensaver_idle(self):
        self.apps()
        svc, top = self.svc, self.svc.top
        svc.cfg.values.update(mode="apps", screensaver="maze", sleep_after="60")
        m, _, run = self.hook_rig()
        svc.key_at = 1000.0
        self.assertIsNone(run(1000, 1029.5))
        self.assertEqual(top.home.view, "home")
        run(1031, 1031)
        self.assertEqual(top.home.view, "maze")   # half of sleep_after
        top.home.view = "home"
        self.open_app()
        self.view("app")
        svc.key_at = 1031.0
        run(1031, 1100)
        self.assertEqual(top.home.view, "app")   # never with an app open
        self.view("home")
        top.home.back_app = "Notes"   # nor on Home with the app behind it
        run(1100, 1100)
        self.assertEqual(top.home.view, "home")
        svc.cfg.values["screensaver"] = "off"
        top.home.back_app = None
        run(1100, 1100)
        self.assertEqual(top.home.view, "home")

    def test_screensaver_not_straight_back_after_waking(self):
        self.apps()
        svc, top = self.svc, self.svc.top
        svc.cfg.values.update(mode="apps", screensaver="maze", sleep_after="60")
        m, _, run = self.hook_rig()
        svc.key_at = 1000.0
        top.home.view = "maze"
        svc.woken(1100.0)   # asleep a while, then touched awake
        self.assertEqual(top.home.view, "home")
        run(1101, 1101)
        self.assertEqual(top.home.view, "home")   # another half of sleep_after first
        run(1131, 1131)
        self.assertEqual(top.home.view, "maze")

    def test_screensaver_setting(self):
        self.assertEqual(cz.DEFAULTS["screensaver"], "off")
        s = cz.SCHEMA["screensaver"]
        self.assertEqual((s["label"], s["choices"], s["names"]), ("Screensaver", ["off", "maze"], ["Off", "Maze"]))

class HomeActions(unittest.TestCase):
    """Rev 3's quick actions, Customise Home and the grid's Recent order, on Top without the service."""

    def setUp(self):
        self.calls, self.reply = [], (True, "")
        apps = [dict(a, any_size=False) for a in __import__("test_home").APPS]
        for target, name, v in ((cydhome, "ctl", lambda line: self.calls.append(line) or self.reply),
                                (cydtop, "desktop_apps", lambda d=None: apps)):
            p = mock.patch.object(target, name, v)
            p.start()
            self.addCleanup(p.stop)
        self.top = cydtop.Top(launcher=types.SimpleNamespace(open=lambda id_: {"ok": True}))
        self.top._bg = lambda fn: fn()
        self.top.show("home")
        self.top.home.hud = {"hotspot": True, "tailscale": "Stopped"}
        self.top._keep(home_actions="hotspot,tailscale,app:gps,none")
        self.top.refresh_home()

    def test_off_asks_first_on_does_not(self):
        t, h = self.top, self.top.home
        t._press("act0", 0.0)   # the hotspot is on: asks
        self.assertEqual((h.confirm, self.calls), (cydhome.ASK["hotspot"], []))
        t._press("no", 0.0)
        self.assertEqual((h.confirm, self.calls), (None, []))
        t._press("act0", 0.0)
        t._press("yes", 0.0)
        self.assertEqual((h.confirm, self.calls), (None, ["ap off"]))
        t._press("act1", 0.0)   # Tailscale is down: up at once
        self.assertEqual((h.confirm, self.calls), (None, ["ap off", "ts up"]))
        h.hud = {"tailscale": "Running", "hotspot": False}
        t._press("act1", 0.0)
        self.assertEqual(h.confirm, cydhome.ASK["tailscale"])
        t._press("outside", 0.0)   # a tap beside the question: Cancel
        t._press("act0", 0.0)
        self.assertEqual((h.confirm, self.calls[-1]), (None, "ap on"))
        self.assertEqual(h.busy, ())

    def test_err_shown_busy_ignored_jumpbox_down(self):
        t, h = self.top, self.top.home
        self.reply = (False, "no hotspot password: set psk first")
        h.hud = {"hotspot": False}
        t._press("act0", 0.0)
        self.assertEqual(t.src.label, "no hotspot password: set psk first")
        h.busy = ("hotspot",)
        t._press("act0", 0.0)
        self.assertEqual(self.calls, ["ap on"])   # not again while it runs
        h.busy, h.hud = (), {}
        t._press("act1", 0.0)
        self.assertEqual((t.src.label, self.calls), ("JumpBox isn't running", ["ap on"]))

    def test_app_action_opens_and_recent(self):
        t = self.top
        opened = []
        t._open_id = opened.append
        t._press("act2", 0.0)
        self.assertEqual(opened, ["gps"])
        t._launch("calc")
        t._launch("notes")
        t._launch("calc")
        self.assertEqual(t.cfg.get("app_recent"), "calc,notes")

    def test_customise_steps_slots(self):
        t, h = self.top, self.top.home
        t._press("menu", 0.0)
        t._press("custom", 0.0)
        self.assertEqual(h.view, "custom")
        t._press("cs0", 0.0)   # cpu -> load: temp and mem are in the other slots
        self.assertEqual((t.cfg.get("home_stats"), h.stats), ("load,temp,mem", ["load", "temp", "mem"]))
        t._press("ca3", 0.0)   # none -> hotspot? taken; tailscale taken: the first app
        self.assertEqual(h.actions[3], "app:calc")
        t._press("ca3", 0.0)
        self.assertEqual(h.actions[3], "app:notes")   # gps is in slot 3
        t._press("order", 0.0)
        self.assertEqual((t.cfg.get("app_order"), h.order), ("recent", "recent"))
        t._press("back", 0.0)
        self.assertEqual(h.view, "home")


@unittest.skipUnless(cydbig.available(), "pycairo and numpy")
class BigScreen(unittest.TestCase):
    """The 800x480 UI (cydbig.BigSource) in Apps mode: Top picks it, its rail, Tools and the grid's hold-to-pin."""

    def setUp(self):
        self.apps = [dict(a, any_size=False) for a in __import__("test_home").APPS]
        for target, name, v in ((cydtop, "desktop_apps", lambda d=None: self.apps), (cydhome, "hud_read", dict),
                                (cydhome, "net_rates", dict), (cydhome, "ip_addrs", dict)):
            p = mock.patch.object(target, name, v)
            p.start()
            self.addCleanup(p.stop)
        self.opened = []
        self.top = cydtop.Top(launcher=types.SimpleNamespace(open=lambda id_: {"ok": True}))
        self.top._bg = lambda fn: fn()
        self.top._open_id = self.opened.append
        self.top.set_screen(800, 480, "auto")
        self.top.show("home")
        self.m = types.SimpleNamespace(src=None, screen_to_source=lambda x, y: (x, y), view_h=0, zoom=False, vh=480,
                                       info={})

    def test_big_source_on_a_big_screen(self):
        t = self.top
        self.assertIsInstance(t.home, cydbig.BigSource)
        t.show("grid")
        t.home.hist.add({"cpu_pct": 42}, 1.0)
        with self.assertLogs("cydscreen", "WARNING") as cm:
            for args, cls in (((320, 240, "auto"), cydhome.HomeSource), ((320, 240, "big"), cydhome.HomeSource),
                              ((320, 240, "big"), cydhome.HomeSource), ((800, 480, "big"), cydbig.BigSource),
                              ((800, 480, "classic"), cydhome.HomeSource), ((800, 480, "auto"), cydbig.BigSource)):
                t.set_screen(*args)
                self.assertIs(type(t.home), cls, args)
                self.assertEqual(t.home.view, "grid")   # the state goes with it
                self.assertIn(42, t.home.hist.get("cpu_pct"))   # and the graphs
        self.assertEqual(len(cm.output), 1)   # "big" on a 320x240 CYD: classic, said once
        self.assertIn("big screen UI off: screen too small", cm.output[0])
        self.assertIn(42, t.home._small.hist.get("cpu_pct"))
        t.show("net")
        t.set_screen(320, 240, "auto")
        self.assertEqual(t.home.view, "home")   # the classic screens have no Net page

    def test_no_cairo_falls_back_to_classic(self):
        t = cydtop.Top()
        with mock.patch.object(cydbig, "available", lambda: False), self.assertLogs("cydscreen", "WARNING") as cm:
            t.set_screen(800, 480, "auto")
            t.set_screen(800, 480, "big")
        self.assertIs(type(t.home), cydhome.HomeSource)
        self.assertEqual([ln for ln in cm.output if "big screen UI off: pycairo missing" in ln], cm.output[:1])
        self.assertEqual(len(cm.output), 1)

    def test_rail_switches_views(self):
        t, h = self.top, self.top.home
        t._press("rail_net", 0.0)
        self.assertEqual(h.view, "net")
        t._press("rail_apps", 0.0)
        self.assertEqual((h.view, [a["id"] for a in h.apps]), ("grid", ["calc", "gps", "notes"]))
        t._press("rail_tools", 0.0)
        t._press("rail_settings", 0.0)
        self.assertEqual(h.view, "custom")
        self.assertNotIn("cs0", h.layout())   # big Home's tiles are fixed: no Stat rows
        t.last_app, h.view = "Notes", "app"
        t._press("rail_home", 0.0)   # the app runs on: Home offers the way back
        self.assertEqual((h.view, h.back_app), ("home", "Notes"))
        self.assertIn("back", h.layout())
        t._press("back", 0.0)
        self.assertEqual(h.view, "app")
        h.view = "home"
        t._press("net", 0.0)   # the Connections card
        self.assertEqual(h.view, "net")

    def test_tools(self):
        t, h = self.top, self.top.home
        t.show("tools")
        t._press("tool_ping", 0.0)
        self.assertEqual((self.opened, t.src.label), ([], "LinkProbe isn't installed"))
        self.apps.append({"id": "linkprobe", "name": "LinkProbe", "icon": "", "any_size": False})
        t.refresh_home()
        t._press("tool_reach", 0.0)
        self.assertEqual(self.opened, ["linkprobe"])
        asked = []
        t.scan = lambda: asked.append(1)
        t._press("tool_scan", 0.0)
        self.assertEqual((asked, t.src.label), ([1], "Wi-Fi scan…"))
        self.assertEqual(h.view, "tools")
        t.ble_scan = lambda: asked.append(2)
        t._press("tool_ble", 0.0)
        self.assertEqual((asked, h.view, h.ble), ([1, 2], "ble", None))   # the Bluetooth page, scanning
        t.ble_done([{"mac": "00:11:22:33:44:55", "addr_type": "public", "rssi": -48, "company": 76, "name": "phone"}])
        self.assertEqual(h.ble[0]["name"], "phone")
        t._press("rail_tools", 0.0)
        self.assertEqual(h.view, "tools")

    def test_bluetooth_page_gives_up(self):
        t, h = self.top, self.top.home
        t.ble_scan = lambda: None
        t.show("tools")
        t._press("tool_ble", 100.0)
        t.tick([], 114.0, self.m)
        self.assertIsNone(h.ble)   # still scanning 14 s on
        t.tick([], 115.0, self.m)   # the scan's 10 s + 5: no answer
        self.assertEqual(h.ble, "scan failed")
        t._press("tool_ble", 200.0)
        t.ble_failed()   # the link went (Service.session)
        self.assertEqual(h.ble, "scan failed")
        t.ble_done([])
        t.ble_failed()   # an answered scan stays answered
        self.assertEqual(h.ble, [])

    def test_prefs_default_on_only_for_the_radios(self):
        p = cydtop._Prefs()
        self.assertEqual((p.get("wifi_radio"), p.get("bt_radio")), ("on", "on"))
        with self.assertRaises(KeyError):
            p.get("no_such_setting")

    def test_native_settings_tile(self):
        t, h = self.top, self.top.home
        cydtop.Top._open_id(t, "cydscreen")
        self.assertEqual(h.view, "custom")
        t._press("ui_advanced", 0.0)
        self.assertEqual(t.cfg.get("screen_ui"), "advanced")
        t._press("tab_Power", 0.0)
        self.assertIn("dec_brightness", h.layout())
        t._press("dec_brightness", 0.0)
        self.assertEqual(t.cfg.get("brightness"), "40")
        t._press("ui_easy", 0.0)
        self.assertIn("p4_stream", h.layout())

    def test_big_settings_stream_row(self):
        t, h = self.top, self.top.home
        t._press("rail_settings", 0.0)
        self.assertIn("p4_stream", h.layout())
        self.assertIn("p4_fps", h.layout())
        for i, fps in enumerate(("45", "60", "60", "45", "30", "20", "20")):
            t._press("p4_fps" if i < 3 else "dec_p4_fps", 0.0)
            self.assertEqual((t.cfg.get("p4_fps"), h.p4_fps), (fps, fps))
        for mode in ("sharp", "balanced", "smooth", "performance", "auto"):
            t._press("p4_stream", 0.0)
            self.assertEqual((t.cfg.get("p4_stream"), h.p4_stream), (mode, mode))

    def test_big_settings_radio_rows(self):
        t, h = self.top, self.top.home
        t._press("rail_settings", 0.0)
        t._press("ui_advanced", 0.0)
        t._press("tab_Device", 0.0)
        self.assertIn("bt_radio", h.layout())
        self.assertEqual(h.radios, {"wifi_radio": "on", "bt_radio": "on"})
        t._press("bt_radio", 0.0)
        self.assertEqual((t.cfg.get("bt_radio"), h.radios["bt_radio"]), ("off", "off"))
        t._press("bt_radio", 0.0)
        self.assertEqual(t.cfg.get("bt_radio"), "on")

    def test_big_settings_sd_row(self):
        """0.26.4: the microSD row only once the board reported a slot; a tap steps board -> cp0 -> off -> board."""
        t, h = self.top, self.top.home
        t._press("rail_settings", 0.0)
        t._press("ui_advanced", 0.0)
        t._press("tab_Device", 0.0)
        self.assertNotIn("sd_mode", h.layout())
        h.sd = "microSD 32.0 GB FAT32, 10.0 GB free"
        self.assertIn("sd_mode", h.layout())
        for want in ("cp0", "off", "board"):
            t._press("sd_mode", 0.0)
            self.assertEqual((t.cfg.get("sd_mode"), h.sd_mode), (want, want))
        h.read()   # drawn with the row

    def test_big_grid_hold_pins(self):
        t = self.top
        t._press("rail_apps", 0.0)
        x, y, w, hh = t.home.layout()["cell2"][0]
        cx, cy = x + w // 2, y + hh // 2
        t.tick([(cx, cy, True)], 1.0, self.m)
        t.tick([], 1.7, self.m)   # held 0.6 s: pinned
        t.tick([(cx, cy, False)], 1.8, self.m)
        self.assertEqual((t.cfg.get("app_pins"), t.src.label, self.opened), ("notes", "Pinned", []))
        self.assertEqual(t.home.apps[0]["id"], "notes")

    def test_hud_refreshes_on_the_grid(self):
        t = self.top
        t._press("rail_apps", 0.0)
        t.tick([], 5.0, self.m)
        self.assertEqual(t.hud_at, 5.0)   # the battery state for the frame cap, as on Home
        t._press("rail_settings", 0.0)
        t.tick([], 6.0, self.m)
        self.assertEqual(t.hud_at, 6.0)

    def test_app_touch_on_the_big_screen(self):
        t, touches = self.top, []
        t.slot = types.SimpleNamespace(proc=None, touch=lambda x, y, down: touches.append((x, y, down)))
        t.home.view = "app"
        x, y = cydbig.SMALL_X + 2 * 100, 2 * (cydhome.APP_Y + 50)   # the app drawn 2x, centred
        t.tick([(x, y, True)], 1.0, self.m)
        t.tick([(x, y, False)], 1.05, self.m)
        t.tick([], 2.0, self.m)
        self.assertEqual(touches, [(100, 50, True), (100, 50, False)])
        t.tick([(30, 40, True)], 3.0, self.m)   # the rail beside it: Home
        t.tick([(30, 40, False)], 3.05, self.m)
        self.assertEqual((t.home.view, touches[2:]), ("home", []))


if __name__ == "__main__":
    unittest.main()
