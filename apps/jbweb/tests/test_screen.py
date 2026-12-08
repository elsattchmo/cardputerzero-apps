"""Screen mirror: a temp file as the framebuffer, a fake uinput device recording the key events written."""
import asyncio
import json
import os
import shutil
import struct
import tempfile
import types
import unittest
import zlib

from jbweb import cydsock
from jbweb.auth import Auth
from jbweb.config import Config
from jbweb.ctl import Ctl
from jbweb.modules import Modules
from jbweb.modules.screen import Screen
from jbweb.server import App
from jbweb.store import Store
from tests.test_intercom import Client
from tests.test_modules import STATIC
from tests.util import until

W, H, STRIDE = 8, 4, 20   # stride past the visible row: the padding must not be mirrored
SHIFT, A, F, ENTER, ESC = 42, 30, 33, 28, 1


class FakeKeys:
    def __init__(self):
        self.ev, self.closed = [], False

    def emit(self, code, value):
        self.ev.append((code, value))

    def close(self):
        self.closed = True


def screen(fill):
    """A framebuffer image: rows of W RGB565 pixels (LE) of `fill`, each padded to STRIDE with 0xEE."""
    row = struct.pack("<%dH" % W, *[fill] * W) + b"\xee" * (STRIDE - 2 * W)
    return row * H


W2, H2, STRIDE2 = 6, 3, 14   # the CYD's virtual screen in these tests (a different size, so a switch shows)


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.d = tempfile.mkdtemp()
        self.gfx, self.dev, self.asked, self.apps_mode = os.path.join(self.d, "gfx"), os.path.join(self.d, "dev"), [], False
        self.top_refused = None   # top-key's answer: cydscreen's err
        os.mkdir(self.gfx)
        os.mkdir(self.dev)
        ctl = os.path.join(self.d, "ctl")
        self.fb, sysfs = os.path.join(self.d, "fb0"), os.path.join(self.d, "sys")
        os.mkdir(sysfs)
        for name, v in (("virtual_size", "%d,%d" % (W, H)), ("stride", str(STRIDE)), ("bits_per_pixel", "16")):
            with open(os.path.join(sysfs, name), "w") as f:
                f.write(v + "\n")
        self.paint(0x1234)
        self.cfg = Config(self.d, self.d, self.d, ctl, port=0)
        self.store = Store(os.path.join(self.d, "db"))
        self.app = App(self.store, Ctl(ctl, timeout=0.5), None, STATIC, self.cfg)
        self.app.authenticate = lambda req: {"csrf": "x"}
        self.app.check_csrf = lambda req: req.headers.get("x-jbw-csrf") == "x"
        self.app.auth = types.SimpleNamespace(remote={})
        await self.app.start()
        self.keys = FakeKeys()

        def make(mid):
            s = Screen(fb=self.fb, sysfs=sysfs, uinput=lambda: self.keys, ask=self.ask, gfx=self.gfx, dev=self.dev)
            s.period, s.apps_every = 0.05, 0.2
            return s
        self.mods = Modules(self.app, known={"screen": ("Screen", False)}, loader=make)
        self.mods.load()
        self.mod = self.mods.live["screen"][0]

    async def asyncTearDown(self):
        self.mods.close()
        await self.app.close()
        shutil.rmtree(self.d, ignore_errors=True)

    def ask(self, obj):   # cydscreen's app socket
        self.asked.append(obj)
        if obj["cmd"] == "screens":
            return {"ok": True, "apps_mode": self.apps_mode}
        if obj["cmd"] == "top-key" and self.top_refused:
            raise cydsock.CydError(self.top_refused)
        return {"ok": True}

    def make_vfb(self, fill):
        """The CYD's virtual screen: /sys/class/graphics/fb1/device -> .../cpzvfb.0, and /dev/fb1."""
        g = os.path.join(self.gfx, "fb1")
        os.makedirs(g)
        os.makedirs(os.path.join(self.d, "platform", "cpzvfb.0"))
        os.symlink(os.path.join(self.d, "platform", "cpzvfb.0"), os.path.join(g, "device"))
        for name, v in (("virtual_size", "%d,%d" % (W2, H2)), ("stride", str(STRIDE2)), ("bits_per_pixel", "16")):
            with open(os.path.join(g, name), "w") as f:
                f.write(v + "\n")
        self.paint_vfb(fill)

    def paint_vfb(self, fill):
        row = struct.pack("<%dH" % W2, *[fill] * W2) + b"\xee" * (STRIDE2 - 2 * W2)
        with open(os.path.join(self.dev, "fb1"), "wb") as f:
            f.write(row * H2)

    def paint(self, fill):
        with open(self.fb, "wb") as f:
            f.write(screen(fill))

    async def open(self):
        c = await Client.open(self.app.port, mod="screen")
        if c.status == 101:
            c.hello = await c.recv_ctrl()
        return c

    async def frame(self, c, timeout=5):
        while True:
            m = await c.recv(timeout)
            if m is None or m[:1] == b"\x01":
                return m and zlib.decompress(m[1:])

    async def ctrl_until(self, c, key, want):
        while True:
            m = await c.recv_ctrl()
            if m is None or m.get(key, "?") == want:
                return m

    def logs(self):
        return [r["text"] for r in self.store.log_get(kind="screen")][::-1]   # oldest first


class ScreenTest(Base):
    async def test_hello_then_frame_decodes_to_the_framebuffer(self):
        c = await self.open()
        self.assertEqual(c.status, 101)
        self.assertEqual(c.hello["size"], [W, H])
        self.assertEqual(await self.frame(c), struct.pack("<%dH" % (W * H), *[0x1234] * (W * H)))
        self.assertEqual(self.logs(), ["screen viewer from 127.0.0.1"])
        c.close()

    async def test_frame_sent_only_when_the_screen_changed(self):
        c = await self.open()
        await self.frame(c)
        with self.assertRaises(asyncio.TimeoutError):   # 6 reads of an unchanged screen: nothing sent
            await self.frame(c, timeout=0.3)
        self.paint(0xF800)
        self.assertEqual(await self.frame(c), struct.pack("<H", 0xF800) * (W * H))
        c.close()

    async def test_two_viewers_then_409(self):
        a, b = await self.open(), await self.open()
        await self.frame(a)
        await self.frame(b)
        c = await self.open()
        self.assertEqual(c.status, 409)
        self.assertEqual(self.mod.status()["viewers"], 2)
        for x in (a, b, c):
            x.close()

    async def test_one_controller_at_a_time(self):
        a, b = await self.open(), await self.open()
        await a.ctrl({"control": True})
        self.assertEqual((await self.ctrl_until(a, "control", "you"))["control"], "you")
        await self.ctrl_until(b, "control", "other")
        await b.ctrl({"control": True})           # refused: a has it
        await b.ctrl({"key": "a", "down": True})  # not the controller: ignored
        await asyncio.sleep(0.1)
        self.assertEqual(self.keys.ev, [])
        await a.ctrl({"control": False})
        await self.ctrl_until(b, "control", None)
        await b.ctrl({"control": True})
        await self.ctrl_until(b, "control", "you")
        await self.ctrl_until(a, "control", "other")
        a.close()
        b.close()

    async def test_keys_map_to_the_built_in_keyboard_codes(self):
        c = await self.open()
        await c.ctrl({"control": True})
        await self.ctrl_until(c, "control", "you")
        for name in ("a", "A", "ArrowUp", "Enter", "bogus"):
            await c.ctrl({"key": name, "down": True})
            await c.ctrl({"key": name, "down": False})
        await until(lambda: len(self.keys.ev) >= 10, 5)
        self.assertEqual(self.keys.ev, [(A, 1), (A, 0), (SHIFT, 1), (A, 1), (A, 0), (SHIFT, 0),
                                        (F, 1), (F, 0), (ENTER, 1), (ENTER, 0)])
        c.close()

    async def test_drop_releases_held_keys_and_control_with_log(self):
        c = await self.open()
        await c.ctrl({"control": True})
        await self.ctrl_until(c, "control", "you")
        await c.ctrl({"key": "Escape", "down": True})   # held: a long Esc would quit the app
        await until(lambda: self.keys.ev == [(ESC, 1)], 5)
        c.close()
        await until(lambda: self.keys.ev == [(ESC, 1), (ESC, 0)], 5)
        await until(lambda: self.mod.controller is None and self.mod.status()["viewers"] == 0, 5)
        logs = self.logs()
        self.assertEqual(logs[:2], ["screen viewer from 127.0.0.1", "remote control taken by 127.0.0.1"])
        self.assertRegex(logs[2], r"^remote control released by 127\.0\.0\.1 after \d+s$")

    async def test_rate_limit_50_events_a_second(self):
        c = await self.open()
        await c.ctrl({"control": True})
        await self.ctrl_until(c, "control", "you")
        for i in range(40):
            await c.ctrl({"key": "Enter", "down": True})
            await c.ctrl({"key": "Enter", "down": False})
        await asyncio.sleep(0.3)
        self.assertEqual(len(self.keys.ev), 50)
        c.close()

    async def test_csrf_protocol_required(self):
        c = await Client.open(self.app.port, protocol="jbw.wrong", mod="screen")
        self.assertEqual(c.status, 403)
        c.close()

    async def test_remote_status_says_control_while_someone_has_it(self):
        auth = Auth.__new__(Auth)
        auth.call_handler, auth.remote = None, self.app.auth.remote
        c = await self.open()
        self.assertEqual(auth.handle("remote status"), "OK -")   # watching only is not control
        await c.ctrl({"control": True})
        await self.ctrl_until(c, "control", "you")
        self.assertEqual(auth.handle("remote status"), "OK control")
        await c.ctrl({"control": False})
        await self.ctrl_until(c, "control", None)
        self.assertEqual(auth.handle("remote status"), "OK -")
        c.close()
        self.mods.close()
        self.assertNotIn("control", auth.remote)
        self.assertTrue(self.keys.closed)

    async def test_no_uinput_watching_still_works(self):
        self.mod.keys = None
        c = await self.open()
        self.assertFalse(c.hello["keys"])
        await self.frame(c)
        await c.ctrl({"control": True})
        m = await c.recv_ctrl()
        self.assertIsNone(m["control"])
        self.assertIn("err", m)
        c.close()


class AppsScreenTest(Base):
    """Apps mode: a cp0 / CYD selector; the CYD's picture is the virtual fb, its keys go through cydscreen's top-key."""

    def tops(self):
        return [(a["code"], a["value"]) for a in self.asked if a["cmd"] == "top-key"]

    async def pick(self, c, which):
        await c.ctrl({"screen": which})
        return await self.ctrl_until(c, "screen", which)

    async def test_no_selector_outside_apps_mode(self):
        self.make_vfb(0x07E0)   # a stale virtual screen without Apps mode: still not offered
        c = await self.open()
        self.assertFalse(c.hello["apps"])
        self.assertEqual(c.hello["screen"], "cp0")
        await c.ctrl({"screen": "cyd"})
        m = await self.ctrl_until(c, "err", "Apps mode isn't on")
        self.assertEqual(m["screen"], "cp0")
        c.close()

    async def test_apps_mode_offers_the_selector_and_shows_the_virtual_fb(self):
        self.apps_mode = True
        self.make_vfb(0x07E0)
        c = await self.open()
        self.assertTrue(c.hello["apps"])
        self.assertEqual(await self.frame(c), struct.pack("<%dH" % (W * H), *[0x1234] * (W * H)))
        m = await self.pick(c, "cyd")
        self.assertEqual(m["size"], [W2, H2])
        self.assertEqual(await self.frame(c), struct.pack("<%dH" % (W2 * H2), *[0x07E0] * (W2 * H2)))   # no stride padding
        self.paint_vfb(0xF800)
        self.assertEqual(await self.frame(c), struct.pack("<H", 0xF800) * (W2 * H2))
        m = await self.pick(c, "cp0")
        self.assertEqual(m["size"], [W, H])
        self.assertEqual(await self.frame(c), struct.pack("<%dH" % (W * H), *[0x1234] * (W * H)))
        c.close()

    async def test_apps_mode_without_the_virtual_fb_refuses(self):
        self.apps_mode = True   # the screen isn't there (yet)
        c = await self.open()
        self.assertFalse(c.hello["apps"])
        await c.ctrl({"screen": "cyd"})
        self.assertEqual((await self.ctrl_until(c, "err", "the CYD's screen isn't there"))["screen"], "cp0")
        c.close()

    async def test_only_the_controller_sends_cyd_keys(self):
        self.apps_mode = True
        self.make_vfb(0x07E0)
        a, b = await self.open(), await self.open()
        await self.pick(a, "cyd")
        await b.ctrl({"key": "a", "down": True})   # watching only: ignored
        await a.ctrl({"key": "a", "down": True})   # not in control yet: ignored
        await asyncio.sleep(0.2)
        self.assertEqual(self.tops(), [])
        await a.ctrl({"control": True})
        await self.ctrl_until(a, "control", "you")
        await b.ctrl({"key": "a", "down": True})
        await a.ctrl({"key": "a", "down": True})
        await until(lambda: self.tops() == [(A, 1)], 5)
        a.close()
        b.close()

    async def test_cyd_keys_go_through_top_key_not_the_keyboard(self):
        self.apps_mode = True
        self.make_vfb(0x07E0)
        c = await self.open()
        await self.pick(c, "cyd")
        await c.ctrl({"control": True})
        await self.ctrl_until(c, "control", "you")
        for name in ("a", "A", "Enter"):
            await c.ctrl({"key": name, "down": True})
            await c.ctrl({"key": name, "down": False})
        await until(lambda: len(self.tops()) >= 8, 5)
        self.assertEqual(self.tops(), [(A, 1), (A, 0), (SHIFT, 1), (A, 1), (A, 0), (SHIFT, 0), (ENTER, 1), (ENTER, 0)])
        self.assertEqual(self.keys.ev, [])   # cp0's keyboard untouched
        c.close()

    async def test_back_to_cp0_releases_the_cyds_held_key_and_keys_return_to_cp0(self):
        self.apps_mode = True
        self.make_vfb(0x07E0)
        c = await self.open()
        await self.pick(c, "cyd")
        await c.ctrl({"control": True})
        await self.ctrl_until(c, "control", "you")
        await c.ctrl({"key": "Escape", "down": True})
        await until(lambda: self.tops() == [(ESC, 1)], 5)
        await self.pick(c, "cp0")
        self.assertEqual(self.tops(), [(ESC, 1), (ESC, 0)])   # nothing stays pressed on the CYD
        await c.ctrl({"key": "Enter", "down": True})
        await until(lambda: self.keys.ev == [(ENTER, 1)], 5)
        self.assertEqual(len(self.tops()), 2)
        c.close()

    async def test_only_the_controller_or_nobody_switches(self):
        self.apps_mode = True
        self.make_vfb(0x07E0)
        a, b = await self.open(), await self.open()
        await a.ctrl({"control": True})
        await self.ctrl_until(a, "control", "you")
        await b.ctrl({"screen": "cyd"})
        m = await self.ctrl_until(b, "err", "another viewer has control")
        self.assertEqual(m["screen"], "cp0")
        await self.pick(a, "cyd")   # the controller may; every viewer sees it
        await self.ctrl_until(b, "screen", "cyd")
        a.close()
        b.close()

    async def test_apps_mode_ending_returns_everyone_to_cp0(self):
        self.apps_mode = True
        self.make_vfb(0x07E0)
        c = await self.open()
        await self.pick(c, "cyd")
        await self.frame(c)
        self.apps_mode = False   # the virtual screen stays (cpzvfb is never unloaded): Apps mode is checked again
        m = await self.ctrl_until(c, "screen", "cp0")
        self.assertEqual(m["size"], [W, H])
        self.assertIn("Apps mode", m["err"])
        self.assertEqual(await self.frame(c), struct.pack("<%dH" % (W * H), *[0x1234] * (W * H)))
        c.close()

    async def test_a_refused_cyd_key_returns_everyone_to_cp0(self):
        self.apps_mode = True
        self.make_vfb(0x07E0)
        self.mod.apps_every = 60   # only the refusal tells
        c = await self.open()
        await self.pick(c, "cyd")
        await c.ctrl({"control": True})
        await self.ctrl_until(c, "control", "you")
        self.top_refused = "Apps mode isn't on"
        await c.ctrl({"key": "a", "down": True})
        m = await self.ctrl_until(c, "screen", "cp0")
        self.assertIn("Apps mode isn't on", m["err"])
        await c.ctrl({"key": "a", "down": False})
        await until(lambda: self.keys.ev == [(A, 0)], 5)   # cp0's keyboard from now on
        c.close()

    async def test_an_unreadable_cyd_screen_never_spins(self):
        self.apps_mode = True
        self.make_vfb(0x07E0)
        c = await self.open()
        await self.pick(c, "cyd")
        await self.frame(c)
        reads, read = [], self.mod._read
        self.mod._read = lambda fb, geo: reads.append(fb) or read(fb, geo)
        os.unlink(os.path.join(self.dev, "fb1"))   # gone, and cp0's screen can't be shown either
        os.unlink(os.path.join(self.mod.sysfs, "virtual_size"))
        await asyncio.sleep(0.5)
        self.assertLess(len(reads), 30)   # period 0.05: about 10, never a hot loop
        self.assertEqual(self.mod.which, "cyd")
        c.close()

    async def test_a_new_session_starts_on_cp0(self):
        self.apps_mode = True
        self.make_vfb(0x07E0)
        c = await self.open()
        await self.pick(c, "cyd")
        c.close()
        await until(lambda: self.mod.status()["viewers"] == 0 and self.mod.grab is None, 5)
        c = await self.open()
        self.assertEqual(c.hello["screen"], "cp0")
        self.assertEqual(c.hello["size"], [W, H])
        c.close()


@unittest.skipUnless(os.access("/dev/uinput", os.W_OK), "needs a writable /dev/uinput (root, uinput loaded)")
class RealUInputTest(unittest.TestCase):
    def test_creates_the_named_device_and_its_events_read_back(self):
        import array
        import fcntl
        import glob
        import time
        from jbweb.modules.screen import UInput
        u = UInput()
        try:
            time.sleep(0.3)   # udev makes the event node
            for p in glob.glob("/dev/input/event*"):
                fd = os.open(p, os.O_RDONLY | os.O_NONBLOCK)
                try:
                    name = array.array("B", bytes(64))
                    fcntl.ioctl(fd, 0x80404506, name)   # EVIOCGNAME(64)
                    if bytes(name).split(b"\0")[0] != b"jbweb-remote-keys":
                        continue
                    u.emit(A, 1)
                    time.sleep(0.1)
                    got = os.read(fd, 4096)
                    n = UInput.EVENT.size
                    self.assertEqual([UInput.EVENT.unpack(got[i:i + n])[2:] for i in range(0, len(got), n)],
                                     [(1, A, 1), (0, 0, 0)])
                    return
                finally:
                    os.close(fd)
            self.fail("no jbweb-remote-keys event device")
        finally:
            u.emit(A, 0)
            u.close()


if __name__ == "__main__":
    unittest.main()


class BuiltinKeysTest(unittest.TestCase):
    """Remote keys go into the built-in keyboard's device (the launcher reads only that one), else uinput."""

    def test_writes_events_into_the_built_in_device(self):
        import tempfile
        from jbweb.modules import screen
        d = tempfile.mkdtemp()
        dev = os.path.join(d, "kbd")
        open(dev, "wb").close()   # a plain file: the key-bit check can't run on it, so nothing is refused
        k = screen.BuiltinKeys(paths=(os.path.join(d, "missing"), dev))
        k.emit(30, 1)
        k.close()
        with open(dev, "rb") as f:
            data = f.read()
        ev = screen.UInput.EVENT
        self.assertEqual(len(data), 2 * ev.size)
        self.assertEqual(ev.unpack(data[:ev.size])[2:], (1, 30, 1))   # EV_KEY a down, then EV_SYN
        self.assertEqual(ev.unpack(data[ev.size:])[2:], (0, 0, 0))

    def test_falls_back_to_uinput_without_the_device(self):
        from jbweb.modules import screen
        made = []
        old_b, old_u = screen.BuiltinKeys.__init__, screen.UInput

        def no_dev(self, paths=None):
            raise OSError("no built-in keyboard device")
        screen.BuiltinKeys.__init__ = no_dev
        screen.UInput = lambda: made.append("uinput") or "u"
        try:
            self.assertEqual(screen.remote_keys(), "u")
        finally:
            screen.BuiltinKeys.__init__, screen.UInput = old_b, old_u
        self.assertEqual(made, ["uinput"])
