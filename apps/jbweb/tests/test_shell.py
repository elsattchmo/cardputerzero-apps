"""Web shell: the module and the real jbweb-shell helper, with tests/fake_shell.py in the PTY instead of bash."""
import asyncio
import os
import subprocess
import sys
import tempfile
import shutil
import types
import unittest

from jbweb.auth import Auth
from jbweb.config import Config
from jbweb.ctl import Ctl
from jbweb.modules import Modules
from jbweb.modules.shell import Shell
from jbweb.server import App
from jbweb.store import Store
from tests.test_intercom import Client
from tests.test_modules import STATIC
from tests.test_ws import client_frame
from tests.util import until

HERE = os.path.dirname(os.path.abspath(__file__))
HELPER = os.path.join(os.path.dirname(HERE), "packaging", "jbweb-shell")
FAKE = os.path.join(HERE, "fake_shell.py")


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
        self.mods = Modules(self.app, known={"shell": ("Shell", False)}, loader=lambda mid: Shell(os.getuid(), None))
        self.mods.load()
        self.mod = self.mods.live["shell"][0]
        self.helper = None
        await self.spawn()

    async def spawn(self):
        e = dict(os.environ, JBW_TEST="1", JBW_SHELL_SOCK=os.path.join(self.d, "shell"), JBW_RETRY="0.2",
                 JBW_SHELL_CMD="%s %s" % (sys.executable, FAKE))
        self.helper = subprocess.Popen([sys.executable, HELPER], env=e)
        await until(lambda: self.mod.link.connected, 10)

    async def asyncTearDown(self):
        self.mods.close()
        await self.app.close()
        if self.helper:
            self.helper.terminate()
            self.helper.wait(5)
        shutil.rmtree(self.d, ignore_errors=True)

    async def open(self, size=(80, 24), resume=None):
        c = await Client.open(self.app.port, mod="shell", path="ws" + ("?resume=" + resume if resume else ""))
        if c.status == 101 and size:
            await c.ctrl({"size": list(size)})
        return c

    async def keys(self, c, text):
        c.w.write(client_frame(b"\x01" + text.encode()))
        await c.w.drain()

    async def until_out(self, c, needle, timeout=5):
        """Terminal output (0x01 messages) until it holds needle; control messages go to c.ctrls."""
        c.out = getattr(c, "out", b"")
        c.ctrls = getattr(c, "ctrls", [])
        end = asyncio.get_running_loop().time() + timeout
        while needle.encode() not in c.out:
            m = await c.recv(max(0.01, end - asyncio.get_running_loop().time()))
            if m is None:
                raise AssertionError("closed before %r; got %r" % (needle, c.out[-300:]))
            if m[:1] == b"\x01":
                c.out += m[1:]
            else:
                import json
                c.ctrls.append(json.loads(m[1:]))
        return c.out

    def logs(self):
        return [r["text"] for r in self.store.log_get(kind="shell")]


class ShellTest(Base):
    async def test_open_output_input_and_log(self):
        c = await self.open((100, 30))
        self.assertEqual(c.status, 101)
        out = await self.until_out(c, "ready 100x30")
        self.assertIn(b"term=xterm-256color", out)
        self.assertTrue(c.ctrls[0]["token"])
        await self.keys(c, "hello\r")
        await self.until_out(c, "got: hello")
        self.assertEqual(self.logs(), ["web shell opened from 127.0.0.1"])
        c.close()

    async def test_resize(self):
        c = await self.open((80, 24))
        await self.until_out(c, "ready 80x24")
        await c.ctrl({"size": [132, 43]})
        await self.keys(c, "size\r")
        await self.until_out(c, "size 132x43")
        c.close()

    async def test_two_sessions_then_409(self):
        a, b = await self.open(), await self.open()
        await self.until_out(a, "ready")
        await self.until_out(b, "ready")
        c = await self.open()
        self.assertEqual(c.status, 409)
        self.assertEqual(self.mod.status()["sessions"], 2)
        for x in (a, b, c):
            x.close()

    async def test_resume_gets_output_held_while_away(self):
        c = await self.open()
        await self.until_out(c, "ready")
        token = c.ctrls[0]["token"]
        await self.keys(c, "delay 0.3\r")
        await asyncio.sleep(0.05)
        c.close()                                        # the link drops; the shell goes on
        await until(lambda: self.mod.sessions and all(s.sock is None for s in self.mod.sessions.values()), 5)
        await asyncio.sleep(0.5)                         # "delayed" is printed while nobody is attached
        c2 = await self.open(resume=token)
        self.assertEqual(c2.status, 101)
        await self.until_out(c2, "delayed")
        self.assertEqual(c2.ctrls[0]["token"], token)
        await self.keys(c2, "after\r")
        await self.until_out(c2, "got: after")
        self.assertEqual(len(self.mod.sessions), 1)
        c2.close()

    async def test_held_output_keeps_the_newest_bytes(self):
        self.mod.hold_bytes = 1000
        c = await self.open()
        await self.until_out(c, "ready")
        token = c.ctrls[0]["token"]
        c.close()
        await until(lambda: all(s.sock is None for s in self.mod.sessions.values()), 5)
        s = next(iter(self.mod.sessions.values()))
        self.mod._frame(b"D", s.sid, b"a" * 3000 + b"END")
        self.assertEqual(len(s.buf), 1000)
        c2 = await self.open(resume=token)
        out = await self.until_out(c2, "END")
        self.assertEqual(len(out), 1000)
        c2.close()

    async def test_session_ends_when_not_resumed_in_time(self):
        self.mod.hold = 0.3
        c = await self.open()
        await self.until_out(c, "ready")
        token = c.ctrls[0]["token"]
        c.close()
        await until(lambda: not self.mod.sessions, 5)
        self.assertRegex(self.logs()[0], r"^web shell closed after \d+s: connection lost$")
        c2 = await self.open(resume=token, size=None)    # too late: told so, and the page stops retrying
        self.assertEqual((await c2.recv_ctrl())["ended"], "that session is over")
        c2.close()

    async def test_exit_ends_and_page_is_told(self):
        c = await self.open()
        await self.until_out(c, "ready")
        await self.keys(c, "exit\r")
        self.assertEqual((await c.recv_ctrl())["ended"], "shell exited")
        await until(lambda: not self.mod.sessions, 5)
        self.assertRegex(self.logs()[0], r"^web shell closed after \d+s: shell exited$")

    async def test_end_from_page(self):
        c = await self.open()
        await self.until_out(c, "ready")
        await c.ctrl({"end": True})
        self.assertEqual((await c.recv_ctrl())["ended"], "closed by the user")
        self.assertFalse(self.mod.sessions)

    async def test_idle_limit_ends_it(self):
        self.mod.minute = 0.2                            # idle_min 1 = 0.2 s here
        self.store.set("mod.shell.s.idle_min", 1)
        c = await self.open()
        await self.until_out(c, "ready")
        self.assertEqual((await c.recv_ctrl())["ended"], "idle 1 min")
        self.assertRegex(self.logs()[0], r"closed after \d+s: idle 1 min$")

    async def test_input_resets_idle(self):
        self.mod.minute = 1.0   # idle limit 1 s; typing every 0.25 s for 2.5 s must keep it alive
        self.store.set("mod.shell.s.idle_min", 1)
        c = await self.open()
        await self.until_out(c, "ready")
        for i in range(10):
            await asyncio.sleep(0.25)
            await self.keys(c, "k%d\r" % i)
        await self.until_out(c, "got: k9")
        self.assertEqual(len(self.mod.sessions), 1)
        c.close()

    async def test_csrf_protocol_required(self):
        c = await Client.open(self.app.port, protocol="jbw.wrong", mod="shell")
        self.assertEqual(c.status, 403)
        c.close()
        self.assertFalse(self.mod.sessions)

    async def test_helper_gone_ends_sessions_and_new_ones_get_503(self):
        c = await self.open()
        await self.until_out(c, "ready")
        self.helper.terminate()
        self.helper.wait(5)
        self.helper = None
        self.assertEqual((await c.recv_ctrl())["ended"], "shell helper stopped")
        await until(lambda: not self.mod.link.connected, 5)
        c2 = await self.open()
        self.assertEqual(c2.status, 503)
        self.assertFalse(self.mod.status()["helper"])
        c2.close()

    async def test_remote_status_for_the_screen(self):
        auth = Auth.__new__(Auth)
        auth.call_handler, auth.remote = None, self.app.auth.remote
        self.assertEqual(auth.handle("remote status"), "OK -")
        c = await self.open()
        await self.until_out(c, "ready")
        self.assertEqual(auth.handle("remote status"), "OK shell")
        c.close()
        await until(lambda: all(s.sock is None for s in self.mod.sessions.values()), 5)
        self.assertEqual(auth.handle("remote status"), "OK shell")   # held for a resume: still open
        self.mods.close()
        self.assertEqual(auth.handle("remote status"), "OK -")
