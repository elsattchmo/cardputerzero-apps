"""Serial console: the module against pty.openpty() pairs standing in for a USB adapter and the Grove UART."""
import asyncio
import json
import os
import pty
import shutil
import tempfile
import termios
import types
import unittest

from jbweb.config import Config
from jbweb.ctl import Ctl
from jbweb.modules import Modules
from jbweb.modules.serial import Serial, read_speed
from jbweb.server import App
from jbweb.store import Store
from tests.test_intercom import Client
from tests.test_modules import STATIC, call
from tests.test_ws import client_frame
from tests.util import until


def fake_tree(d):
    """A /sys and /dev with ttyUSB0 on the USB-A socket and ttyS0 (Grove), each a pty; returns the masters."""
    sysd, dev = os.path.join(d, "sys"), os.path.join(d, "dev")
    usb = os.path.join(sysd, "devices/platform/soc/usb/usb1/1-1/1-1.2/1-1.2:1.0/ttyUSB0/tty/ttyUSB0")
    os.makedirs(usb)
    os.makedirs(os.path.join(sysd, "class/tty"))
    os.symlink(usb, os.path.join(sysd, "class/tty/ttyUSB0"))
    os.makedirs(os.path.join(sysd, "class/leds/grove_fun"))
    with open(os.path.join(sysd, "class/leds/grove_fun/brightness"), "w") as f:
        f.write("0\n")
    os.makedirs(dev)
    masters = {}
    for name in ("ttyUSB0", "ttyS0"):
        m, s = pty.openpty()
        os.symlink(os.ttyname(s), os.path.join(dev, name))
        os.close(s)   # the module opens it by name, as the real device
        masters[name] = m
    return sysd, dev, masters


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.d = tempfile.mkdtemp()
        ctl = os.path.join(self.d, "ctl")
        self.cfg = Config(self.d, self.d, self.d, ctl, port=0)
        self.store = Store(os.path.join(self.d, "db"))
        self.app = App(self.store, Ctl(ctl, timeout=0.5), None, STATIC, self.cfg)
        self.app.authenticate = lambda req: {"csrf": "x"}
        self.app.check_csrf = lambda req: req.headers.get("x-jbw-csrf") == "x"
        self.app.auth = types.SimpleNamespace(remote={})
        await self.app.start()
        self.sys, self.dev, self.masters = fake_tree(self.d)
        self.mods = Modules(self.app, known={"serial": ("Serial", False)}, loader=lambda mid: Serial(self.sys, self.dev))
        self.mods.load()
        self.mod = self.mods.live["serial"][0]

    async def asyncTearDown(self):
        self.mods.close()
        await self.app.close()
        for m in self.masters.values():
            os.close(m)
        shutil.rmtree(self.d, ignore_errors=True)

    async def open(self, port="ttyUSB0", resume=None):
        path = "ws?" + ("resume=" + resume if resume else "port=" + port)
        c = await Client.open(self.app.port, mod="serial", path=path)
        c.out, c.ctrls = b"", []
        return c

    async def send(self, c, data):
        c.w.write(client_frame(b"\x01" + data))
        await c.w.drain()

    async def until_out(self, c, needle, timeout=5):
        end = asyncio.get_running_loop().time() + timeout
        while needle not in c.out:
            m = await c.recv(max(0.01, end - asyncio.get_running_loop().time()))
            if m is None:
                raise AssertionError("closed before %r; got %r" % (needle, c.out[-300:]))
            if m[:1] == b"\x01":
                c.out += m[1:]
            else:
                c.ctrls.append(json.loads(m[1:]))
        return c.out

    async def device_read(self, port, n, timeout=5):
        """Bytes the 'device' (the pty master) received."""
        loop, got = asyncio.get_running_loop(), b""
        end = loop.time() + timeout
        os.set_blocking(self.masters[port], False)
        while len(got) < n:
            try:
                got += os.read(self.masters[port], 4096)
            except BlockingIOError:
                if loop.time() > end:
                    raise AssertionError("device got %r" % got)
                await asyncio.sleep(0.01)
        return got

    def logs(self):
        return [r["text"] for r in self.store.log_get(kind="serial")][::-1]


class SerialTest(Base):
    async def test_bluetooth_ports_bound_under_system_bluetooth(self):
        os.makedirs(os.path.join(self.sys, "devices/virtual/tty/rfcomm0"))
        os.symlink(os.path.join(self.sys, "devices/virtual/tty/rfcomm0"), os.path.join(self.sys, "class/tty/rfcomm0"))
        os.makedirs(os.path.join(self.sys, "class/tty/rfcommX"))   # not a port name: ignored
        self.store.set("bt.rfcomm", {"rfcomm0": {"mac": "AA:BB:CC:DD:EE:04", "name": "HC-05", "channel": 3}})
        ps = {p["id"]: p for p in self.mod.status()["ports"]}
        self.assertEqual((ps["rfcomm0"]["label"], ps["rfcomm0"]["kind"], ps["rfcomm0"]["mac"]), ("Bluetooth: HC-05", "bt", "AA:BB:CC:DD:EE:04"))
        self.assertIn("ignored", ps["rfcomm0"]["note"])
        self.assertNotIn("rfcommX", ps)
        self.store.set("bt.rfcomm", {})   # bound by hand: still listed, by its name
        self.assertEqual(next(p for p in self.mod.status()["ports"] if p["id"] == "rfcomm0")["label"], "Bluetooth: rfcomm0")

    async def test_ports_by_socket_and_grove_mode(self):
        ps = {p["id"]: p for p in self.mod.status()["ports"]}
        self.assertEqual(ps["ttyUSB0"]["label"], "ttyUSB0 on USB-A")
        self.assertEqual((ps["ttyS0"]["label"], ps["ttyS0"]["mode"], ps["ttyS0"]["why"]), ("Grove UART", "uart", None))
        self.assertEqual(ps["ttyUSB0"]["settings"]["baud"], 115200)
        with open(os.path.join(self.sys, "class/leds/grove_fun/brightness"), "w") as f:
            f.write("1\n")
        g = next(p for p in self.mod.status()["ports"] if p["id"] == "ttyS0")
        self.assertEqual(g["why"], "Grove is in I2C mode")
        c = await self.open("ttyS0")
        self.assertEqual(c.status, 409)   # I2C mode: the UART won't open
        c.close()
        c = await self.open("ttyUSB9")
        self.assertEqual(c.status, 404)
        c.close()

    async def test_open_loopback_and_log(self):
        c = await self.open()
        self.assertEqual(c.status, 101)
        self.assertEqual((await c.recv_ctrl())["port"], "ttyUSB0")
        await self.send(c, b"AT\r")                                     # Enter is CR by default
        self.assertEqual(await self.device_read("ttyUSB0", 3), b"AT\r")
        os.write(self.masters["ttyUSB0"], b"OK\r\n")                    # the device answers
        await self.until_out(c, b"OK\r\n")
        self.assertRegex(self.logs()[0], r"^serial ttyUSB0 on USB-A opened from 127\.0\.0\.1 \(115200 baud\)$")
        await c.ctrl({"end": True})
        await until(lambda: not self.mod.sessions)
        self.assertRegex(self.logs()[1], r"^serial ttyUSB0 on USB-A closed after \d+s: closed by the user$")

    async def test_loopback_echo_through_a_wire(self):
        """Yellow shorted to white: what is sent comes back."""
        c = await self.open("ttyS0")
        await c.recv_ctrl()
        m = self.masters["ttyS0"]
        os.set_blocking(m, False)

        async def wire():
            while True:
                try:
                    os.write(m, os.read(m, 4096))
                except BlockingIOError:
                    await asyncio.sleep(0.005)
        t = asyncio.create_task(wire())
        try:
            await self.send(c, b"hello")
            await self.until_out(c, b"hello")
        finally:
            t.cancel()
        c.close()

    async def test_settings_read_back_from_termios(self):
        r = await call(self.app.port, "POST", "/api/m/serial/configure",
                 {"port": "ttyUSB0", "baud": 9600, "data": 7, "parity": "even", "stop": 2, "flow": "rtscts", "ending": "crlf", "echo": True})
        self.assertEqual(r[0], 200)
        sent, real = [], termios.tcsetattr
        termios.tcsetattr = lambda fd, when, a: (sent.append(a), real(fd, when, a))
        try:
            c = await self.open()
            await c.recv_ctrl()
        finally:
            termios.tcsetattr = real
        # a pty keeps CS8 and drops PARENB whatever it is told (drivers/tty/pty.c): those two are checked as set
        self.assertEqual(sent[0][2] & termios.CSIZE, termios.CS7)
        self.assertTrue(sent[0][2] & termios.PARENB and not sent[0][2] & termios.PARODD)
        fd = self.mod.sessions["ttyUSB0"].fd
        a = termios.tcgetattr(fd)
        self.assertTrue(a[2] & termios.CSTOPB and a[2] & termios.CRTSCTS)
        self.assertEqual((a[4], a[5]), (termios.B9600, termios.B9600))
        self.assertEqual(a[3] & termios.ICANON, 0)                      # raw
        await self.send(c, b"x\r")
        self.assertEqual(await self.device_read("ttyUSB0", 3), b"x\r\n")   # CRLF on Enter
        await self.until_out(c, b"x\r\n")                                  # local echo
        # changed while open: applied at once, including a baud with no B constant (termios2)
        r = await call(self.app.port, "POST", "/api/m/serial/configure", {"port": "ttyUSB0", "baud": 250000, "flow": "xonxoff"})
        self.assertEqual(r[0], 200)
        self.assertEqual(read_speed(fd), 250000)
        self.assertTrue(termios.tcgetattr(fd)[0] & termios.IXON)
        self.assertEqual(self.mod.port_settings("ttyUSB0")["ending"], "crlf")   # kept per port
        self.assertEqual(self.mod.port_settings("ttyS0")["ending"], "cr")
        for bad in ({"port": "ttyUSB0", "baud": "fast"}, {"port": "ttyUSB0", "parity": "mark"}, {"port": "../x", "baud": 9600},
                    {"port": "ttyUSB0", "stop": 3}, {"port": "ttyUSB0", "rm": 1}):
            self.assertEqual((await call(self.app.port, "POST", "/api/m/serial/configure", bad))[0], 400, bad)
        c.close()

    async def test_second_session_409(self):
        a = await self.open()
        self.assertEqual(a.status, 101)
        b = await self.open()
        self.assertEqual(b.status, 409)
        self.assertIn(b"Port in use", await b.r.read(200))
        self.assertTrue(self.mod.status()["ports"][1]["busy"] or self.mod.status()["ports"][0]["busy"])
        a.close()
        b.close()

    async def test_resume_gets_held_output(self):
        c = await self.open()
        token = (await c.recv_ctrl())["token"]
        c.close()
        await until(lambda: self.mod.sessions and self.mod.sessions["ttyUSB0"].sock is None)
        os.write(self.masters["ttyUSB0"], b"while away")
        await until(lambda: b"away" in self.mod.sessions["ttyUSB0"].buf)
        c2 = await self.open(resume=token)
        self.assertEqual(c2.status, 101)
        await self.until_out(c2, b"while away")
        self.assertEqual(c2.ctrls[0]["token"], token)
        c2.close()

    async def test_not_resumed_in_time_closes_the_port(self):
        self.mod.hold = 0.2
        c = await self.open()
        token = (await c.recv_ctrl())["token"]
        c.close()
        await until(lambda: not self.mod.sessions)
        self.assertRegex(self.logs()[-1], r"closed after \d+s: connection lost$")
        c2 = await self.open(resume=token)
        self.assertEqual((await c2.recv_ctrl())["ended"], "that session is over")
        c2.close()

    async def test_held_output_capped(self):
        self.mod.hold_bytes = 1000
        c = await self.open()
        await c.recv_ctrl()
        s = self.mod.sessions["ttyUSB0"]
        c.close()
        await until(lambda: s.sock is None)
        self.mod._out(s, b"a" * 3000 + b"END")
        self.assertEqual(len(s.buf), 1000)
        self.assertTrue(s.buf.endswith(b"END"))

    async def test_log_capture_and_download(self):
        c = await self.open()
        await c.recv_ctrl()
        await c.ctrl({"log": True})
        name = (await c.recv_ctrl())["log"]
        self.assertRegex(name, r"^ttyUSB0-\d{8}-\d{6}\.log$")
        os.write(self.masters["ttyUSB0"], b"boot: ok\r\n")
        await self.until_out(c, b"boot: ok")
        await c.ctrl({"log": False})
        self.assertIsNone((await c.recv_ctrl())["log"])
        self.assertEqual([x["name"] for x in self.mod.status()["logs"]], [name])
        r = await call(self.app.port, "GET", "/api/m/serial/log?name=" + name)
        self.assertEqual(r[0], 200)
        self.assertIn(b"boot: ok", r[2])
        self.assertEqual((await call(self.app.port, "GET", "/api/m/serial/log?name=../db"))[0], 404)
        self.assertEqual((await call(self.app.port, "POST", "/api/m/serial/delete_log", {"name": name}))[0], 200)
        self.assertEqual(self.mod.status()["logs"], [])
        c.close()

    async def test_log_capped(self):
        self.mod.log_max = 100
        c = await self.open()
        await c.recv_ctrl()
        await c.ctrl({"log": True})
        name = (await c.recv_ctrl())["log"]
        os.write(self.masters["ttyUSB0"], b"z" * 300)
        await self.until_out(c, b"log full")
        self.assertLess(os.path.getsize(os.path.join(self.d, "serial", name)), 400)
        self.assertIsNone(self.mod.sessions["ttyUSB0"].logf)
        c.close()

    async def test_break(self):
        c = await self.open()
        await c.recv_ctrl()
        await c.ctrl({"break": True})
        await self.send(c, b"after")
        self.assertEqual(await self.device_read("ttyUSB0", 5), b"after")   # the session goes on
        c.close()

    async def test_device_gone_ends_session(self):
        c = await self.open()
        await c.recv_ctrl()
        os.close(self.masters.pop("ttyUSB0"))   # the adapter is pulled: reads give EIO
        self.assertEqual((await c.recv_ctrl())["ended"], "the port went away")
        self.assertFalse(self.mod.sessions)

    async def test_csrf(self):
        c = await Client.open(self.app.port, protocol="jbw.wrong", mod="serial", path="ws?port=ttyUSB0")
        self.assertEqual(c.status, 403)
        c.close()
        self.assertFalse(self.mod.sessions)
        self.assertEqual((await call(self.app.port, "POST", "/api/m/serial/configure", {"port": "ttyUSB0", "baud": 9600}, csrf="no"))[0], 403)
        self.assertEqual(self.mod.port_settings("ttyUSB0")["baud"], 115200)


if __name__ == "__main__":
    unittest.main()
