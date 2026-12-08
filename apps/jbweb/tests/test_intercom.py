import array
import asyncio
import base64
import json
import os
import struct
import tempfile
import unittest

from jbweb import ulaw
from jbweb.config import Config
from jbweb.ctl import Ctl
from jbweb.intercom.link import HelperGone
from jbweb.modules import Modules
from jbweb.modules.intercom import Intercom
from jbweb.server import App
from jbweb.store import Store
from tests.test_ctl import Fake
from tests.test_modules import STATIC
from tests.test_ws import client_frame
from tests.util import until


class FakeLink:
    """HelperLink stand-in: replies from self.replies (default "ok"), records commands and audio."""
    def __init__(self, path, uid):
        self.connected = True
        self.cmds, self.sent = [], []
        self.replies = {}
        self.gates = {}            # first word -> asyncio.Event the command waits on (a slow helper)
        self.mic = asyncio.Queue()

    async def start(self):
        pass

    async def cmd(self, line):
        if not self.connected:
            raise HelperGone()
        self.cmds.append(line)
        if line.split()[0] in self.gates:
            await self.gates[line.split()[0]].wait()
        return self.replies.get(line.split()[0] + (" " + line.split()[1] if line.startswith("chime") else ""), "ok")

    async def send_audio(self, pcm):
        if not self.connected:
            raise HelperGone()
        self.sent.append(pcm)

    async def recv_audio(self):
        pcm = await self.mic.get()
        if pcm is None:
            raise HelperGone()
        return pcm

    def discard_audio(self):
        while not self.mic.empty():
            self.mic.get_nowait()

    def close(self):
        pass


class FakeAlerts:
    def __init__(self):
        self.fired = []

    def fire(self, rule, text, **kw):
        self.fired.append((rule, text, kw))
        return True


class Client:
    """A browser-side WebSocket over a real TCP connection to the app."""
    def __init__(self, reader, writer):
        self.r, self.w = reader, writer

    @classmethod
    async def open(cls, port, protocol="jbw.x", path="ws", mod="intercom"):
        r, w = await asyncio.open_connection("127.0.0.1", port)
        key = base64.b64encode(os.urandom(16)).decode()
        w.write(("GET /api/m/%s/%s HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\n"
                 "Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: %s\r\n"
                 "Sec-WebSocket-Protocol: %s\r\n\r\n" % (mod, path, key, protocol)).encode())
        await w.drain()
        head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
        c = cls(r, w)
        c.status = int(head.split()[1])
        return c

    async def ctrl(self, obj):
        self.w.write(client_frame(b"\x00" + json.dumps(obj).encode()))
        await self.w.drain()

    async def audio(self, payload):
        self.w.write(client_frame(b"\x01" + payload))
        await self.w.drain()

    async def recv(self, timeout=5):
        b0, b1 = await asyncio.wait_for(self.r.readexactly(2), timeout)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack(">H", await self.r.readexactly(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", await self.r.readexactly(8))[0]
        data = await asyncio.wait_for(self.r.readexactly(n), timeout)
        if b0 & 0x0F == 0x8:
            return None
        return data

    async def recv_ctrl(self, timeout=5):
        while True:
            m = await self.recv(timeout)
            if m is None or m[:1] == b"\x00":
                return None if m is None else json.loads(m[1:])

    def close(self):
        self.w.close()


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.d = tempfile.TemporaryDirectory()
        path = os.path.join(self.d.name, "ctl")
        self.fake_ctl = Fake(path, lambda d: b"OK JumpBox-B1B8\n" if d.strip() == b"get ssid" else b"ERR\n")
        self.cfg = Config(self.d.name, self.d.name, self.d.name, path, port=0)
        self.store = Store(os.path.join(self.d.name, "db"))
        self.store.set("mod.intercom.s.quality", "8000")   # most tests check the mu-law path; the default is 16000
        self.app = App(self.store, Ctl(path, timeout=0.5), None, STATIC, self.cfg)
        self.app.authenticate = lambda req: {"csrf": "x"}
        self.app.check_csrf = lambda req: req.headers.get("x-jbw-csrf") == "x"
        self.app.alerts = FakeAlerts()
        await self.app.start()
        self.links = []

        def loader(mid):
            m = Intercom(link_factory=lambda p, u: self.links.append(FakeLink(p, u)) or self.links[-1], pi_uid=0)
            m.helper_wait, m.grace, m.beep_every = 0.3, 0.3, 3600
            return m
        self.mods = Modules(self.app, known={"intercom": ("Intercom", False)}, loader=loader)
        self.mods.load()
        self.mod = self.mods.live["intercom"][0]
        self.link = self.links[0]

    async def asyncTearDown(self):
        self.mods.close()
        await self.app.close()
        self.d.cleanup()

    async def call_site(self, talk=True):
        c = await Client.open(self.app.port)
        await c.ctrl({"call": "start", "talk": talk})
        return c, await c.recv_ctrl()

    async def sock_cmd(self, line):
        return await asyncio.get_running_loop().run_in_executor(None, self.mod.handle_call, line)


class RaceTest(Base):
    """Review fixes I1-I4, M1-M8: call state stays right while the helper or the page is slow."""
    async def test_site_hangup_during_connect_stays_idle(self):      # I1 scenario A
        self.link.gates["open"] = asyncio.Event()
        c = await Client.open(self.app.port)
        await c.ctrl({"call": "start"})
        await until(lambda: any(x.startswith("open") for x in self.link.cmds), 5)
        self.assertEqual(await self.sock_cmd("hangup"), "OK")
        self.link.gates["open"].set()
        await asyncio.sleep(0.3)
        self.assertEqual(self.mod.state, "idle")
        self.assertIsNone(self.mod.token)
        self.assertNotIn("chime open", self.link.cmds)
        c.close()

    async def test_two_pages_answer_once(self):                      # I1 scenario B
        await self.sock_cmd("ring")
        self.link.gates["open"] = asyncio.Event()
        c1 = await Client.open(self.app.port)
        await c1.ctrl({"answer": True})
        await until(lambda: any(x.startswith("open") for x in self.link.cmds), 5)
        c2 = await Client.open(self.app.port)
        await c2.ctrl({"answer": True})
        self.assertEqual((await c2.recv_ctrl())["err"], "Line busy")
        self.link.gates["open"].set()
        self.assertEqual((await c1.recv_ctrl())["state"], "connected")
        self.assertEqual(sum(x.startswith("open") for x in self.link.cmds), 1)
        self.assertEqual(self.link.cmds.count("chime open"), 1)
        c1.close()
        c2.close()

    async def test_slow_end_does_not_take_the_next_calls_socket(self):   # I1 scenario C
        c1, hello = await self.call_site()
        self.link.gates["close"] = asyncio.Event()
        ending = asyncio.ensure_future(self.mod.end("hung up at the site"))
        await until(lambda: self.mod.state == "idle", 5)
        c2, hello2 = await self.call_site()
        self.assertEqual(hello2["state"], "connected")
        self.link.gates["close"].set()
        await ending
        self.assertEqual(self.mod.state, "connected")
        self.assertIsNotNone(self.mod.sock)
        with self.assertRaises(asyncio.TimeoutError):
            await c2.recv_ctrl(timeout=0.3)
        c1.close()
        c2.close()

    async def test_site_hangup_replies_at_once(self):                 # M2
        c, hello = await self.call_site()
        self.link.gates["close"] = asyncio.Event()
        self.assertEqual(await self.sock_cmd("hangup"), "OK")         # the helper's close is still running
        self.assertEqual(self.mod.state, "idle")
        self.link.gates["close"].set()
        c.close()

    async def test_hangup_while_connecting(self):                     # M8
        self.link.connected = False
        self.mod.helper_wait = 5
        c = await Client.open(self.app.port)
        await c.ctrl({"call": "start"})
        await until(lambda: self.mod.state == "ringing_site", 5)
        await c.ctrl({"hangup": True})
        self.assertEqual((await c.recv_ctrl(timeout=2))["reason"], "hung up")
        self.assertEqual(self.mod.state, "idle")

    async def test_dead_page_detected_by_ping_timeout(self):          # I3: the test client never answers pings
        self.mod.ping_every, self.mod.dead_after = 0.1, 0.4
        c, hello = await self.call_site()
        await until(lambda: self.mod.state == "idle", 5)
        self.assertEqual(self.mod.result, "connection lost")
        c.close()

    async def test_resume_replaces_attached_socket(self):             # I3
        c, hello = await self.call_site()
        c2 = await Client.open(self.app.port)
        await c2.ctrl({"resume": hello["token"]})
        self.assertEqual((await c2.recv_ctrl())["state"], "connected")
        with self.assertRaises(asyncio.IncompleteReadError):          # the old socket is dropped, quietly
            await c.recv_ctrl()
        await asyncio.sleep(0.5)                                      # longer than the grace
        self.assertEqual(self.mod.state, "connected")
        c2.close()

    async def test_stale_resume_is_ended(self):                       # I4
        c = await Client.open(self.app.port)
        await c.ctrl({"resume": "stale"})
        self.assertEqual((await c.recv_ctrl())["state"], "ended")
        c.close()

    async def test_deeply_nested_json_is_bad_request(self):           # M7
        c = await Client.open(self.app.port)
        c.w.write(client_frame(b"\x00" + b"[" * 3000))
        self.assertEqual((await c.recv_ctrl())["err"], "Bad request")
        c.close()
        c, hello = await self.call_site()
        c.w.write(client_frame(b"\x00" + b"[" * 3000))
        await asyncio.sleep(0.2)
        self.assertEqual(self.mod.state, "connected")
        c.close()

    async def test_status_route_learns_auto_link(self):               # M6
        r, w = await asyncio.open_connection("127.0.0.1", self.app.port)
        w.write(b"GET /api/m/intercom/status HTTP/1.1\r\nHost: cp0.tail1.ts.net\r\n"
                b"X-Forwarded-Proto: https\r\nX-Forwarded-For: 100.64.0.7\r\nConnection: close\r\n\r\n")
        await w.drain()
        self.assertIn(b" 200 ", await asyncio.wait_for(r.readline(), 5))
        w.close()
        self.assertEqual(self.store.get("intercom.auto_link"), "https://cp0.tail1.ts.net/#m/intercom")


class CallTest(Base):
    async def test_user_calls_site_chime_then_connected(self):
        c, hello = await self.call_site()
        self.assertEqual(hello["state"], "connected")
        self.assertTrue(hello["token"])
        self.assertEqual(self.link.cmds[:2], ["open 8000 1 70 70", "chime open"])
        self.assertEqual(self.mod.state, "connected")
        c.close()

    async def test_listen_only_never_loads_echo_cancel(self):
        c, hello = await self.call_site(talk=False)
        self.assertEqual(self.link.cmds[0], "open 8000 0 70 70")
        self.assertFalse(hello["aec"])
        c.close()

    async def test_open_line_off_never_loads_echo_cancel(self):
        self.store.set("mod.intercom.s.open_line", False)
        c, hello = await self.call_site()
        self.assertEqual(self.link.cmds[0], "open 8000 0 70 70")
        c.close()

    async def test_default_quality_16k_and_status_reports_it(self):
        self.assertEqual(Intercom.settings["quality"].default, "16000")
        self.store.set("mod.intercom.s.quality", "16000")
        self.assertEqual(self.mod.status()["rate"], 16000)   # idle: the page sizes its audio before calling

    async def test_no_echo_cancel_falls_back_to_ptt(self):
        self.link.replies["open"] = "err echo cancel unavailable"
        orig = self.link.cmd

        async def cmd(line):   # aec open fails, plain open works
            if line.startswith("open") and line.split()[2] == "0":
                self.link.cmds.append(line)
                return "ok"
            return await orig(line)
        self.link.cmd = cmd
        c, hello = await self.call_site()
        self.assertEqual(hello["state"], "connected")
        self.assertFalse(hello["aec"])
        c.close()

    async def test_chime_failure_refuses_call(self):
        self.link.replies["chime open"] = "err tone failed (1)"
        c, msg = await self.call_site()
        self.assertEqual(msg, {"state": "ended", "reason": "indicator failed: call refused"})
        self.assertEqual(self.mod.state, "idle")
        self.assertIn("close", self.link.cmds)

    async def test_call_without_helper_times_out(self):
        self.link.connected = False
        c, msg = await self.call_site()
        self.assertEqual(msg["reason"], "Site audio helper not running")
        self.assertEqual(self.mod.state, "idle")

    async def test_ws_requires_csrf_protocol(self):
        c = await Client.open(self.app.port, protocol="jbw.wrong")
        self.assertEqual(c.status, 403)
        c.close()

    async def test_stale_mic_audio_never_reaches_next_call(self):
        """Audio the device recorded after a previous call ended (no indicator by then) is thrown away."""
        stale = array.array("h", [1111] * 160).tobytes()
        self.link.mic.put_nowait(stale)
        c, hello = await self.call_site()
        self.assertEqual(hello["state"], "connected")
        fresh = array.array("h", [22] * 160).tobytes()
        self.link.mic.put_nowait(fresh)
        m = await c.recv()
        self.assertEqual(m[1:], ulaw.encode(fresh))
        c.close()

    async def test_ulaw_and_pcm_paths(self):
        c, hello = await self.call_site()
        pcm = array.array("h", [1000] * 160).tobytes()
        await c.audio(ulaw.encode(pcm))                       # page -> device: mu-law decoded to s16le
        await until(lambda: self.link.sent, 5)
        self.assertEqual(len(self.link.sent[0]), 320)
        self.link.mic.put_nowait(pcm)                         # device -> page: s16le encoded to mu-law
        m = await c.recv()
        self.assertEqual(m[:1], b"\x01")
        self.assertEqual(m[1:], ulaw.encode(pcm))
        c.close()

    async def test_16k_sends_pcm(self):
        self.store.set("mod.intercom.s.quality", "16000")
        c, hello = await self.call_site()
        self.assertEqual(hello["rate"], 16000)
        pcm = array.array("h", [5] * 320).tobytes()
        self.link.mic.put_nowait(pcm)
        self.assertEqual((await c.recv())[1:], pcm)
        c.close()

    async def test_hangup_from_page(self):
        c, hello = await self.call_site()
        await c.ctrl({"hangup": True})
        self.assertEqual((await c.recv_ctrl())["state"], "ended")
        await until(lambda: self.mod.state == "idle", 5)

    async def test_second_client_busy_and_token_resume(self):
        c, hello = await self.call_site()
        c2 = await Client.open(self.app.port)
        await c2.ctrl({"call": "start"})
        self.assertEqual((await c2.recv_ctrl())["err"], "Line busy")
        c2.close()
        c.close()                                            # page drops...
        await until(lambda: self.mod.sock is None, 5)
        c3 = await Client.open(self.app.port)
        await c3.ctrl({"resume": hello["token"]})            # ...and comes back within the grace
        self.assertEqual((await c3.recv_ctrl())["state"], "connected")
        self.assertEqual(self.link.cmds.count("chime open"), 1)   # no second chime on resume
        c3.close()
        await until(lambda: self.mod.state == "idle", 5)     # gone longer than the grace: call ends
        self.assertEqual(self.mod.result, "connection lost")

    async def test_max_call_length_ends(self):
        self.store.set("mod.intercom.s.max_call_min", 0)
        c, hello = await self.call_site()
        self.assertEqual((await c.recv_ctrl())["reason"], "max call length reached")

    async def test_beep_every_and_failure_ends_call(self):
        self.mod.beep_every = 0.1
        c, hello = await self.call_site()
        await until(lambda: self.link.cmds.count("beep") >= 2, 5)
        self.link.replies["beep"] = "err tone failed (1)"
        self.assertEqual((await c.recv_ctrl())["reason"], "indicator failed: call ended")

    async def test_helper_lost_mid_call(self):
        c, hello = await self.call_site()
        self.link.connected = False
        self.link.mic.put_nowait(None)
        self.assertEqual((await c.recv_ctrl())["reason"], "Call ended (site audio stopped)")


class SiteCallTest(Base):
    async def test_site_rings_alert_and_answer(self):
        self.store.set("intercom.link", "https://cp0.tail1.ts.net/#m/intercom")
        self.assertEqual(await self.sock_cmd("ring"), "OK ringing")
        rule, text, kw = self.app.alerts.fired[0]
        self.assertEqual(rule, "intercom.call")
        self.assertIn("JumpBox-B1B8 is calling", text)
        self.assertEqual(kw["every"], 30)
        self.assertEqual(kw["click"], "https://cp0.tail1.ts.net/#m/intercom")
        self.assertEqual(await self.sock_cmd("ring"), "ERR busy")
        c = await Client.open(self.app.port)
        await c.ctrl({"answer": True, "talk": True})
        self.assertEqual((await c.recv_ctrl())["state"], "connected")
        self.assertEqual(self.link.cmds[0], "open 8000 1 70 70")   # a page that can talk gets echo cancel
        self.assertTrue((await self.sock_cmd("status")).startswith("OK connected "))
        self.assertEqual(await self.sock_cmd("hangup"), "OK")
        self.assertEqual((await c.recv_ctrl())["reason"], "hung up at the site")
        self.assertTrue((await self.sock_cmd("status")).startswith("OK idle 0 70 0 - hung_up_at_the_site"))

    async def test_call_site_during_ringing_user_answers(self):
        await self.sock_cmd("ring")
        c, hello = await self.call_site()
        self.assertEqual(hello["state"], "connected")
        self.assertEqual(self.mod.direction, "in")
        c.close()

    async def test_ring_timeout_no_answer(self):
        self.store.set("mod.intercom.s.ring_timeout_s", 0)
        await self.sock_cmd("ring")
        await until(lambda: self.mod.state == "idle", 5)
        self.assertTrue((await self.sock_cmd("status")).endswith("no_answer"))

    async def test_socket_call_commands(self):
        self.assertEqual(await self.sock_cmd("volume 40"), "OK")
        self.assertEqual(self.mod.vol, 40)
        self.assertEqual(await self.sock_cmd("volume 400"), "ERR")
        self.assertEqual(await self.sock_cmd("dance"), "ERR")
        self.assertEqual(await self.sock_cmd("status"), "OK idle 0 40 0 -")   # M5: the call volume to start from

    async def test_mute_toggle(self):
        self.assertEqual(await self.sock_cmd("mute 1"), "ERR")          # no call connected
        c, hello = await self.call_site()
        self.assertFalse(hello["site_muted"])
        self.assertNotIn("mute 1", self.link.cmds)                       # default: the mic starts open
        events = []
        self.app.publish = lambda ev, data: events.append((ev, data))
        self.assertEqual(await self.sock_cmd("mute 1"), "OK")
        self.assertEqual(self.link.cmds[-1], "mute 1")
        self.assertTrue(self.mod.status()["site_muted"])
        await until(lambda: ("intercom", {"state": "connected", "site_muted": True}) in events, 5)
        self.assertTrue((await self.sock_cmd("status")).startswith("OK connected "))
        self.assertRegex(await self.sock_cmd("status"), r" 70 1 \d+,-?\d+,\d+$")
        self.assertEqual(await self.sock_cmd("mute 2"), "ERR")
        self.assertEqual(await self.sock_cmd("mute 0"), "OK")
        self.assertEqual(self.link.cmds[-1], "mute 0")
        self.assertFalse(self.mod.status()["site_muted"])
        self.link.replies["mute"] = "err nope"
        self.assertEqual(await self.sock_cmd("mute 1"), "ERR")
        self.assertFalse(self.mod.status()["site_muted"])
        self.link.replies.pop("mute")
        await self.sock_cmd("mute 1")
        await self.sock_cmd("hangup")
        await until(lambda: self.mod.state == "idle", 5)
        self.assertTrue((await self.sock_cmd("status")).startswith("OK idle 0 70 0 - "))   # each call starts afresh
        c.close()

    async def test_mic_start_muted_setting(self):
        self.assertEqual(Intercom.settings["site_mic_start"].default, "open")
        self.assertEqual(Intercom.settings["site_mic_start"].label, "Cardputer mic at call start")
        self.store.set("mod.intercom.s.site_mic_start", "muted")
        c, hello = await self.call_site()
        self.assertEqual(hello["state"], "connected")
        self.assertTrue(hello["site_muted"])
        self.assertIn("mute 1", self.link.cmds)
        self.assertRegex(await self.sock_cmd("status"), r" 1 \d+,-?\d+,\d+$")
        c.close()

    async def test_click_url_https_only(self):
        with self.assertRaises(ValueError):
            self.mod.set_link({"url": "http://cp0.tail1.ts.net/"})
        with self.assertRaises(ValueError):
            self.mod.set_link({"url": "https://x\r\nInjected: 1"})
        self.mod.set_link({"url": ""})
        await self.sock_cmd("ring")
        self.assertIsNone(self.app.alerts.fired[0][2]["click"])

    async def test_auth_socket_routes_call_commands(self):
        from jbweb.auth import Auth
        auth = Auth.__new__(Auth)   # just the routing: handle() hands "call ..." to the installed handler
        import threading
        auth.lock, auth.call_handler = threading.Lock(), self.mod.handle_call
        auth.lock.acquire()          # M3: a password regenerate holding the lock must not delay call commands
        try:
            self.assertEqual(await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(
                None, auth.handle, "call status"), 2), "OK idle 0 70 0 -")
        finally:
            auth.lock.release()
        auth.call_handler = None
        self.assertEqual(auth.handle("call ring"), "ERR intercom off")


class ListenTest(Base):
    """The Camera page's Listen: a call with the site's mic only, same chime, beep, red bar and log."""
    async def listen(self):
        c = await Client.open(self.app.port)
        await c.ctrl({"listen": True})
        return c, await c.recv_ctrl()

    def logs(self):
        return [r["text"] for r in self.store.log_get(kind="call")]

    async def test_opens_mic_only_after_chime_and_frames_flow_one_way(self):
        c, hello = await self.listen()
        self.assertEqual(hello["state"], "connected")
        self.assertFalse(hello["aec"])
        self.assertEqual(self.link.cmds[:2], ["open 8000 0 70 70 mic", "chime open"])
        pcm = array.array("h", [300] * 160).tobytes()
        self.link.mic.put_nowait(pcm)
        self.assertEqual(await c.recv(), b"\x01" + ulaw.encode(pcm))
        await c.audio(ulaw.encode(pcm))                      # the page can't talk on a listen
        await asyncio.sleep(0.1)
        self.assertEqual(self.link.sent, [])
        c.close()

    async def test_16k_listen(self):
        self.store.set("mod.intercom.s.quality", "16000")
        c, hello = await self.listen()
        self.assertEqual(self.link.cmds[0], "open 16000 0 70 70 mic")
        pcm = array.array("h", [5] * 320).tobytes()
        self.link.mic.put_nowait(pcm)
        self.assertEqual((await c.recv())[1:], pcm)
        c.close()

    async def test_beeps_while_listening(self):
        self.mod.beep_every = 0.1
        c, hello = await self.listen()
        await until(lambda: self.link.cmds.count("beep") >= 2, 5)
        c.close()

    async def test_red_bar_state_while_listening(self):
        c, hello = await self.listen()
        self.assertTrue((await self.sock_cmd("status")).startswith("OK connected "))   # the screen's AUDIO LINE OPEN
        self.assertTrue(self.mod.status()["listen"])
        await c.ctrl({"hangup": True})
        await until(lambda: self.mod.state == "idle", 5)
        self.assertTrue((await self.sock_cmd("status")).startswith("OK idle "))
        self.assertFalse(self.mod.status()["listen"])

    async def test_refused_during_a_call(self):
        c, hello = await self.call_site()
        c2, msg = await self.listen()
        self.assertEqual(msg, {"err": "Line busy"})
        self.assertEqual(self.mod.direction, "out")
        c2.close()
        c.close()

    async def test_call_and_ring_refused_during_a_listen(self):
        c, hello = await self.listen()
        c2, msg = await self.call_site()
        self.assertEqual(msg, {"err": "Line busy"})
        self.assertEqual(await self.sock_cmd("ring"), "ERR busy")
        c3, msg = await self.listen()
        self.assertEqual(msg, {"err": "Line busy"})
        self.assertEqual(self.mod.direction, "listen")
        for x in (c, c2, c3):
            x.close()

    async def test_log_says_who_when_and_how_long(self):
        c, hello = await self.listen()
        await c.ctrl({"hangup": True})
        self.assertEqual((await c.recv_ctrl())["state"], "ended")
        await until(lambda: len(self.logs()) >= 2, 5)
        logs = self.logs()
        self.assertIn("listen started by 127.0.0.1", logs)
        self.assertTrue(any(t.startswith("listen by 127.0.0.1 ended after 0s: hung up (") for t in logs), logs)
        self.assertTrue(all(r["ts"] for r in self.store.log_get(kind="call")))

    async def test_site_hangs_up_a_listen(self):
        c, hello = await self.listen()
        self.assertEqual(await self.sock_cmd("hangup"), "OK")
        self.assertEqual((await c.recv_ctrl())["reason"], "hung up at the site")

    async def test_requires_csrf_protocol(self):
        c = await Client.open(self.app.port, protocol="jbw.wrong")
        self.assertEqual(c.status, 403)
        c.close()
        self.assertEqual(self.mod.state, "idle")


class LinkHealthTest(Base):
    """The page's heartbeat (0x04 + its audio frame count, every 100 ms) and the per-second link figures."""
    async def heartbeat(self, c, rx):
        c.w.write(client_frame(b"\x04" + struct.pack(">I", rx)))
        await c.w.drain()

    async def test_heartbeat_updates_got_heard_age_and_status(self):
        self.mod.link_every = 3600                       # ticked by hand below
        c, hello = await self.call_site()
        self.assertRegex(await self.sock_cmd("status"), r"^OK connected \d+ 70 0 0,-1,0$")
        pcm = array.array("h", [7] * 160).tobytes()
        for _ in range(10):
            self.link.mic.put_nowait(pcm)
        for _ in range(10):
            self.assertEqual((await c.recv())[:1], b"\x01")
        await self.heartbeat(c, 5)                       # the page got 5 of the 10
        for _ in range(3):
            await c.audio(ulaw.encode(pcm))
        await until(lambda: self.mod.n["from_page"] == 3 and self.mod.hb[0] == 5, 5)
        self.assertEqual(self.mod._link_tick(), {"got": 50, "heard": 3, "age": 0})
        self.assertTrue((await self.sock_cmd("status")).endswith(" 70 0 0,50,3"))
        # got is over the last 5 s, so a quiet second still reads the window and heard resets
        self.assertEqual(self.mod._link_tick(), {"got": 50, "heard": 0, "age": 0})
        self.link.mic.put_nowait(pcm)
        await c.recv()
        await self.heartbeat(c, 11)                      # the page now has all 11
        await until(lambda: self.mod.hb[0] == 11, 5)
        self.assertEqual(self.mod._link_tick()["got"], 100)
        for _ in range(5):                               # the window slides: 11 of 11 confirmed long ago, none sent since
            self.mod._link_tick()
        self.assertEqual(self.mod._link_tick()["got"], -1)
        self.mod.seen -= 3.5                             # the page has been quiet for 3.5 s
        self.assertEqual(self.mod._link_tick()["age"], 3)
        with self.assertLogs("jbweb.intercom", "INFO") as logs:
            await self.mod.end("hung up at the site")
        self.assertIn("link worst: got 50%, age 3 s", "\n".join(logs.output))
        self.assertEqual(await self.sock_cmd("status"), "OK idle 0 70 0 - hung_up_at_the_site")
        c.close()

    async def test_heartbeat_must_be_5_bytes(self):
        self.mod.link_every = 3600
        c, hello = await self.call_site()
        c.w.write(client_frame(b"\x04\x00\x00\x00\x09\x00"))
        await c.w.drain()
        await asyncio.sleep(0.2)
        self.assertEqual(self.mod.hb[0], 0)
        c.close()

    async def test_link_frame_sent_each_tick(self):
        self.mod.link_every = 0.1
        c, hello = await self.call_site()
        await self.heartbeat(c, 0)
        m = await c.recv_ctrl()
        self.assertEqual(set(m["link"]), {"got", "heard", "age"})
        c.close()


class LinkTest(Base):
    """The Wi-Fi path alone: 20 ms frames the page echoes, timed at the server."""
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.mod.linktest_seconds, self.mod.linktest_period = 0.3, 0.02   # 15 frames

    async def echo_until_summary(self, c, skip=()):
        """Echo every 0x02 frame (except seqs in skip) as 0x03 + seq; return (frames seen, summary)."""
        seen = 0
        while True:
            m = await c.recv()
            if m is None:
                return seen, None
            if m[:1] == b"\x02":
                self.assertEqual(len(m), 409)
                seen += 1
                if struct.unpack(">I", m[1:5])[0] not in skip:
                    c.w.write(client_frame(b"\x03" + m[1:5]))
                    await c.w.drain()
            elif m[:1] == b"\x00":
                return seen, json.loads(m[1:])["summary"]

    async def test_stream_echoes_and_summary_with_page_report_logged(self):
        c = await Client.open(self.app.port, path="linktest")
        self.assertEqual(c.status, 101)
        with self.assertLogs("jbweb.intercom", "INFO") as logs:
            seen, s = await self.echo_until_summary(c)
            self.assertEqual((seen, s["sent"], s["echoed"]), (15, 15, 15))
            self.assertEqual(s["gaps_1000"], 0)
            self.assertLessEqual(s["rtt_avg"], s["rtt_p95"])
            self.assertLessEqual(s["rtt_p95"], s["rtt_max"])
            await c.ctrl({"report": {"received": 15, "expected": 15, "gaps_1s_at": [], "junk": "x"}})
            c.close()
            await until(lambda: self.mod.lt is None, 5)
        line = [x for x in logs.output if "link test:" in x][0]
        self.assertIn("link test: sent 15 echoed 15 rtt avg/p95/max ", line)
        self.assertIn('"received": 15', line)
        self.assertNotIn("junk", line)

    async def test_missing_echoes_counted_as_silence(self):
        self.mod.linktest_seconds = 0.6                                # 30 frames, 3..19 never echoed: ~340 ms
        c = await Client.open(self.app.port, path="linktest")
        seen, s = await self.echo_until_summary(c, skip=range(3, 20))
        self.assertEqual((s["sent"], s["echoed"]), (30, 13))
        self.assertGreaterEqual(s["longest_silence_ms"], 250)
        self.assertGreaterEqual(s["gaps_200"], 1)
        self.assertEqual(s["gaps_1000"], 0)
        c.close()

    async def test_page_closing_ends_it_early(self):
        self.mod.linktest_seconds = 30
        c = await Client.open(self.app.port, path="linktest")
        await c.recv()
        c.close()
        await until(lambda: self.mod.lt is None, 5)

    async def test_one_at_a_time_and_never_with_a_call(self):
        self.mod.linktest_seconds = 30
        c = await Client.open(self.app.port, path="linktest")
        await c.recv()
        c2 = await Client.open(self.app.port, path="linktest")
        self.assertEqual(c2.status, 409)
        c2.close()
        c3 = await Client.open(self.app.port)
        await c3.ctrl({"call": "start"})
        self.assertEqual((await c3.recv_ctrl())["err"], "Line busy")
        c3.close()
        self.assertEqual(await self.sock_cmd("ring"), "ERR busy")
        self.assertEqual(self.mod.state, "idle")
        c.close()
        await until(lambda: self.mod.lt is None, 5)

    async def test_refused_during_a_call(self):
        c, hello = await self.call_site()
        lt = await Client.open(self.app.port, path="linktest")
        self.assertEqual(lt.status, 409)
        lt.close()
        c.close()

    async def test_requires_csrf_protocol(self):
        c = await Client.open(self.app.port, protocol="jbw.wrong", path="linktest")
        self.assertEqual(c.status, 403)
        c.close()
        self.assertIsNone(self.mod.lt)

    def test_link_stats(self):
        from jbweb.modules.intercom import link_stats
        s = link_stats(5, {0: 10, 1: 20, 2: 30, 3: 40}, [10, 40, 1300, 1310], 1400)
        self.assertEqual(s, {"sent": 5, "echoed": 4, "rtt_avg": 25, "rtt_p95": 30, "rtt_max": 40,
                             "longest_silence_ms": 1260, "gaps_200": 1, "gaps_1000": 1})
        self.assertEqual(link_stats(3, {}, [], 40)["longest_silence_ms"], 40)


if __name__ == "__main__":
    unittest.main()


class OutputAndSoundboardTest(Base):
    """Audio output (PipeWire's default sink) and the soundboard: helper commands outside a call."""
    async def post(self, name, body):
        from tests.test_modules import jcall
        return await jcall(self.app.port, "POST", "/api/m/intercom/" + name, body)

    async def test_sinks_and_set_sink_checked_and_logged(self):
        self.link.replies["sinks"] = 'ok {"default": "a", "sinks": ["a", "bluez_output.AA_BB.1"]}'
        st, j = await self.post("sinks", {})
        self.assertEqual((st, j["sinks"]), (200, ["a", "bluez_output.AA_BB.1"]))
        st, j = await self.post("sink", {"name": "bluez_output.AA_BB.1"})
        self.assertEqual((st, j["default"]), (200, "bluez_output.AA_BB.1"))
        for bad in ("a b", "x;reboot", "", 5):
            st, _ = await self.post("sink", {"name": bad})
            self.assertEqual(st, 400, bad)
        self.link.replies["sink"] = "err no such output"
        st, j = await self.post("sink", {"name": "gone"})
        self.assertEqual((st, j["err"]), (409, "no such output"))
        self.assertEqual([c for c in self.link.cmds if c.startswith("sink")], ["sinks", "sink bluez_output.AA_BB.1", "sink gone"])
        self.assertIn("audio output set to bluez_output.AA_BB.1", repr(self.store.log_get()))

    async def test_play_logs_the_clip_and_respects_the_line(self):
        self.link.replies["clips"] = 'ok [{"name": "horn.wav", "size": 1000}]'
        st, j = await self.post("clips", {})
        self.assertEqual(j["clips"][0]["name"], "horn.wav")
        st, j = await self.post("play", {"name": "horn.wav"})
        self.assertEqual((st, j["played"]), (200, "horn.wav"))
        self.assertIn("play horn.wav 70", self.link.cmds)
        self.assertIn("soundboard: played horn.wav", repr(self.store.log_get()))
        for bad in ("../x.wav", "x.exe", "a b.wav", ".hidden.wav"):
            st, _ = await self.post("play", {"name": bad})
            self.assertEqual(st, 400, bad)
        c, _ = await self.call_site()   # the line is open: no clip
        await until(lambda: self.mod.state == "connected", 5)
        st, j = await self.post("play", {"name": "horn.wav"})
        self.assertEqual(st, 409)
        self.assertIn("Line busy", j["err"])
        self.assertEqual(self.link.cmds.count("play horn.wav 70"), 1)
        c.close()

    async def test_helper_gone_is_503(self):
        self.link.connected = False
        st, j = await self.post("sinks", {})
        self.assertEqual((st, j["err"]), (503, "Site audio helper not running"))
