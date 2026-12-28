import asyncio
import json
import os
import socket
import tempfile
import unittest

from jbweb import __version__
from jbweb.config import Config
from jbweb.ctl import Ctl
from jbweb.http import Response
from jbweb.server import App, SSE_MAX
from tests.test_ctl import Fake, STATUS
from tests.util import until

STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")


async def raw(port, data, host="127.0.0.1", timeout=3.0):
    """Send raw bytes, read until EOF; return (status, headers, body)."""
    r, w = await asyncio.open_connection(host, port)
    w.write(data)
    await w.drain()
    buf = await asyncio.wait_for(r.read(), timeout)
    w.close()
    head, _, body = buf.partition(b"\r\n\r\n")
    lines = head.decode().split("\r\n")
    hdrs = {}
    for ln in lines[1:]:
        k, _, v = ln.partition(":")
        hdrs[k.strip().lower()] = v.strip()
    return int(lines[0].split()[1]), hdrs, body


def get(path, method="GET", extra=""):
    return ("%s %s HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n%s\r\n" % (method, path, extra)).encode()


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.cfg = Config(self.d.name, self.d.name, self.d.name, os.path.join(self.d.name, "ctl"), port=0)
        self.app = App(None, Ctl(self.cfg.jumpbox_ctl, timeout=0.5), None, STATIC, self.cfg)
        self.app.battery_path = os.path.join(self.d.name, "bat")  # absent until a test writes it
        await self.app.start()
        self.port = self.app.port

    async def asyncTearDown(self):
        await self.app.close()
        self.d.cleanup()


class ServerTest(Base):
    async def test_static_and_api(self):
        st, h, body = await raw(self.port, get("/"))
        self.assertEqual(st, 200)
        self.assertTrue(h["content-type"].startswith("text/html"))
        self.assertIn(b"<!doctype html>", body.lower())
        self.assertIn("frame-ancestors 'none'", h["content-security-policy"])
        self.assertEqual(h["x-content-type-options"], "nosniff")
        self.assertEqual(h["cache-control"], "no-cache")
        st, h2, body = await raw(self.port, get("/", "HEAD"))
        self.assertEqual((st, body, h2["content-length"]), (200, b"", h["content-length"]))
        st, _, _ = await raw(self.port, get("/", extra="If-None-Match: %s\r\n" % h["etag"]))
        self.assertEqual(st, 304)
        st, h, _ = await raw(self.port, get("/static/app.js"))
        self.assertEqual(st, 200)
        self.assertTrue(h["content-type"].startswith("text/javascript"))
        st, h, body = await raw(self.port, get("/api/ping"))
        self.assertEqual(st, 200)
        self.assertEqual(h["content-type"], "application/json")
        self.assertEqual(json.loads(body), {"ok": True, "version": __version__})
        self.assertEqual(h["x-frame-options"], "DENY")
        # auth=True route without the Task 4 hook
        self.assertEqual((await raw(self.port, get("/api/status")))[0], 401)
        self.assertEqual((await raw(self.port, get("/api/nope")))[0], 404)
        self.assertEqual((await raw(self.port, get("/api/ping", "POST")))[0], 405)
        for bad in ("/static/../jbweb/server.py", "/static/%2e%2e/x", "x", "/a%00b", "/static/.hidden"):
            st = (await raw(self.port, get(bad)))[0]
            self.assertIn(st, (400, 404), bad)
        self.assertEqual((await raw(self.port, b"G@T / HTTP/1.1\r\n\r\n"))[0], 400)
        self.assertEqual((await raw(self.port, b"GET / HTTP/9.9\r\n\r\n"))[0], 400)
        self.assertEqual((await raw(self.port, get("/static/")))[0], 404)  # no listing

    async def test_symlink_escape(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        with open(os.path.join(d.name, "index.html"), "w") as f:
            f.write("<!doctype html>")
        os.symlink(os.path.join(self.d.name), os.path.join(d.name, "out"))
        with open(os.path.join(self.d.name, "secret.txt"), "w") as f:
            f.write("s")
        self.app.static_dir = os.path.realpath(d.name)
        self.assertEqual((await raw(self.port, get("/static/out/secret.txt")))[0], 404)
        self.assertEqual((await raw(self.port, get("/")))[0], 200)

    async def test_keep_alive(self):
        r, w = await asyncio.open_connection("127.0.0.1", self.port)
        for _ in range(2):
            w.write(b"GET /api/ping HTTP/1.1\r\nHost: x\r\n\r\n")
            head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 2)
            self.assertIn(b"200", head.split(b"\r\n")[0])
            n = int([ln for ln in head.split(b"\r\n") if ln.lower().startswith(b"content-length")][0].split(b":")[1])
            await r.readexactly(n)
        w.close()
        # HTTP/1.0 closes after one response
        st, h, _ = await raw(self.port, b"GET /api/ping HTTP/1.0\r\n\r\n")
        self.assertEqual((st, h["connection"]), (200, "close"))

    async def test_limits(self):
        self.app.route("POST", "/api/echo", lambda req: Response.json({"n": len(req.body)}),
                       auth=False, csrf=False)
        ok = b"POST /api/echo HTTP/1.1\r\nConnection: close\r\nContent-Length: 5\r\n\r\nhello"
        st, _, body = await raw(self.port, ok)
        self.assertEqual((st, json.loads(body)), (200, {"n": 5}))
        big = b"POST /api/echo HTTP/1.1\r\nContent-Length: %d\r\n\r\n" % (64 * 1024 + 1)
        self.assertEqual((await raw(self.port, big))[0], 413)
        chunked = b"POST /api/echo HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n"
        self.assertEqual((await raw(self.port, chunked))[0], 411)
        self.assertEqual((await raw(self.port, b"GET / HTTP/1.1\r\nX: " + b"a" * 9000 + b"\r\n\r\n"))[0], 431)
        # csrf route without the Task 4 hook is refused
        self.app.route("POST", "/api/c", lambda req: Response.json({}), auth=False)
        self.assertEqual((await raw(self.port, b"POST /api/c HTTP/1.1\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"))[0], 403)
        # slow headers
        self.app.header_timeout = 0.3
        self.assertEqual((await raw(self.port, b"GET / HTTP/1.1\r\nHost: x\r\n"))[0], 408)

    async def test_odd_input(self):
        self.app.route("POST", "/api/echo", lambda req: Response.json({"v": req.json()}),
                       auth=False, csrf=False)
        bad = [
            b"POST /api/echo HTTP/1.1\r\nContent-Length: 2\r\nContent-Length: 2\r\n\r\n{}",
            b"POST /api/echo HTTP/1.1\r\nContent-Length: 2\r\nTransfer-Encoding: chunked\r\n\r\n{}",
            get("/static/%c0%ae%c0%ae/x"),
            b"GET / HTTP/1.1\r\nX: a\nInjected: 1\r\n\r\n",
            b"GET / HTTP/1.1\r\nX: a\x00b\r\n\r\n",
            b"GET / HTTP/1.1\r\nX: a\rb\r\n\r\n",
        ]
        for b in bad:
            self.assertIn((await raw(self.port, b))[0], (400, 411), b[:60])
        deep = b"[" * 30000 + b"]" * 30000
        req = b"POST /api/echo HTTP/1.1\r\nConnection: close\r\nContent-Length: %d\r\n\r\n" % len(deep)
        self.assertEqual((await raw(self.port, req + deep))[0], 400)
        # a body nobody read must not be parsed as the next pipelined request
        pipe = (b"POST / HTTP/1.1\r\nContent-Length: 40\r\n\r\n"
                b"GET /api/ping HTTP/1.1\r\nHost: x\r\n\r\n\r\n\r\n")
        r, w = await asyncio.open_connection("127.0.0.1", self.port)
        w.write(pipe)
        data = await asyncio.wait_for(r.read(), 2)
        w.close()
        self.assertEqual(data.count(b"HTTP/1.1 "), 1)
        self.assertTrue(data.startswith(b"HTTP/1.1 405"))
        # 304 carries no Content-Length
        etag = (await raw(self.port, get("/")))[1]["etag"]
        st, h, _ = await raw(self.port, get("/", extra="If-None-Match: %s\r\n" % etag))
        self.assertEqual(st, 304)
        self.assertNotIn("content-length", h)

    async def test_conn_caps(self):
        held = []

        async def hold(src):
            r, w = await asyncio.open_connection("127.0.0.1", self.port, local_addr=(src, 0))
            held.append(w)
            return r

        async def refused(src):
            r = await hold(src)
            try:
                self.assertEqual(await asyncio.wait_for(r.read(), 10), b"")
            except ConnectionResetError:
                pass

        async def settle(ip, n):
            await until(lambda: self.app.conns.get(ip) == n)

        try:
            for _ in range(8):
                await hold("127.0.0.2")
            await settle("127.0.0.2", 8)
            await refused("127.0.0.2")  # 9th from one IP
            for ip in ("127.0.0.3", "127.0.0.4", "127.0.0.5"):
                for _ in range(8):
                    await hold(ip)
                await settle(ip, 8)
            self.assertEqual(self.app.other_conns, 32)
            await refused("127.0.0.6")  # total non-loopback budget full
            self.assertEqual((await raw(self.port, get("/api/ping")))[0], 200)  # loopback still served
        finally:
            for w in held:
                w.close()
        for _ in range(100):
            if not self.app.other_conns:
                break
            await asyncio.sleep(0.01)
        self.assertEqual((self.app.other_conns, self.app.conns), (0, {}))

    async def test_keep_alive_timeouts(self):
        self.app.header_timeout, self.app.idle_timeout = 0.5, 2.0
        r, w = await asyncio.open_connection("127.0.0.1", self.port)
        w.write(b"GET /api/ping HTTP/1.1\r\nHost: x\r\n\r\n")
        await asyncio.wait_for(r.readuntil(b"}"), 2)
        await asyncio.sleep(1.0)  # idle longer than the head deadline is fine
        w.write(b"GET /api/pi")   # but a started head must finish within it
        data = await asyncio.wait_for(r.read(), 2)
        self.assertTrue(data.startswith(b"HTTP/1.1 408"), data)
        w.close()
        r, w = await asyncio.open_connection("127.0.0.1", self.port)
        w.write(b"GET /api/ping HTTP/1.1\r\nHost: x\r\n\r\n")
        await asyncio.wait_for(r.readuntil(b"}"), 2)
        self.assertEqual(await asyncio.wait_for(r.read(), 4), b"")  # idle timeout: silent close
        w.close()

    async def test_publish_names(self):
        with self.assertRaises(ValueError):
            self.app.publish("a\nb", {})
        got = []
        self.app.publish = lambda e, d: got.append((e, d))
        import threading
        t = threading.Thread(target=self.app.publish_threadsafe, args=("x", {"a": 1}))
        t.start()
        t.join()
        await asyncio.sleep(0.05)
        self.assertEqual(got, [("x", {"a": 1})])

    async def test_sse(self):
        self.app.publish("x", {"a": 1})  # no clients: no-op
        self.app.authenticate = lambda req: "sess"
        conns = []
        for _ in range(SSE_MAX):
            r, w = await asyncio.open_connection("127.0.0.1", self.port)
            w.write(get("/api/events"))
            head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 2)
            self.assertIn(b"text/event-stream", head)
            conns.append((r, w))
        st, _, _ = await raw(self.port, get("/api/events"))
        self.assertEqual(st, 503)
        self.app.publish("status", {"ap": 1})
        line = await asyncio.wait_for(conns[0][0].readuntil(b"\n\n"), 2)
        self.assertEqual(line, b'event: status\ndata: {"ap": 1}\n\n')
        conns[0][1].close()
        for _ in range(50):
            if len(self.app.sse) < SSE_MAX:
                break
            await asyncio.sleep(0.02)
        self.assertEqual(len(self.app.sse), SSE_MAX - 1)
        # a client that never reads is dropped once its buffer passes 64 KB
        blob = {"x": "y" * 60000}
        for _ in range(2000):
            self.app.publish("big", blob)
            if not self.app.sse:
                break
            await asyncio.sleep(0)
        self.assertEqual(len(self.app.sse), 0)
        for r, w in conns:
            w.close()


class CtlTest(Base):
    async def test_ctl_down(self):
        self.app.authenticate = lambda req: "sess"
        self.app.eth_path = "/nonexistent/eth0"
        st, _, body = await raw(self.port, get("/api/status"))
        self.assertEqual((st, json.loads(body)), (200, {"service": "down", "battery": None, "version": __version__, "edition": "public",
                                                        "host": socket.gethostname(), "eth": None, "fw": None,
                                                        "net": {"wifi": None, "ts": None, "internet": None},
                                                        "power": {"state": "unknown", "pct": None, "sure": False,
                                                                  "text": "Power source unknown"}}))

    async def test_status_up(self):
        Fake(self.cfg.jumpbox_ctl, (STATUS + "\n").encode())
        self.app.authenticate = lambda req: "sess"
        st, _, body = await raw(self.port, get("/api/status"))
        s = json.loads(body)
        self.assertEqual((st, s["service"], s["ap"], s["ssid"]), (200, "up", 1, "JumpBox-AB12"))

    async def test_status_carries_cp0s_own_wifi_and_tailscale(self):   # netstate.py: whatever the JumpBox does
        replies = {b"wifi\n": b'OK up "The Wifi" 77 idle "" "" ""\n', b"ts\n": b'OK Running 100.64.0.2 t.ts.net "" ""\n'}
        Fake(self.cfg.jumpbox_ctl, lambda req: replies.get(req, (STATUS + "\n").encode()))
        self.app.net.wlan_addr, self.app.net.probe = (lambda: "198.51.100.24"), (lambda: True)
        self.app.authenticate = lambda req: "sess"
        s = json.loads((await raw(self.port, get("/api/status")))[2])
        self.assertEqual(s["net"]["wifi"], {"state": "up", "ssid": "The Wifi", "addr": "198.51.100.24"})
        self.assertEqual(s["net"]["ts"], {"state": "connected", "addr": "100.64.0.2", "tailnet": "t.ts.net"})
        self.assertEqual(s["service"], "up")   # jumpboxd's own fields stay as they were (compatibility)

    async def test_status_version_only_after_login(self):
        self.assertEqual((await raw(self.port, get("/api/status")))[0], 401)
        self.app.authenticate = lambda req: "sess"
        self.assertEqual(json.loads((await raw(self.port, get("/api/status")))[2])["version"], __version__)
        Fake(self.cfg.jumpbox_ctl, (STATUS + "\n").encode())
        self.assertEqual(json.loads((await raw(self.port, get("/api/status")))[2])["version"], __version__)
        st, h, _ = await raw(self.port, get("/static/app.js"))
        self.assertEqual(h["cache-control"], "no-cache")  # an update must not be masked by a cached script
        html = (await raw(self.port, get("/")))[2]
        self.assertIn(b'id="ver"', html)
        with open(os.path.join(STATIC, "app.js"), encoding="utf-8") as f:
            self.assertIn('$("ver").textContent = "jbweb " + jbw.version', f.read())   # jbw.version: "<v>" or "<v> private"

    async def test_status_has_battery(self):  # the header pill reads it, with or without jumpboxd
        self.app.authenticate = lambda req: "sess"
        os.makedirs(self.app.battery_path)
        with open(os.path.join(self.app.battery_path, "capacity"), "w") as f:
            f.write("57\n")
        self.assertEqual(json.loads((await raw(self.port, get("/api/status")))[2])["battery"], 57)
        Fake(self.cfg.jumpbox_ctl, (STATUS + "\n").encode())
        self.assertEqual(json.loads((await raw(self.port, get("/api/status")))[2])["battery"], 57)

    def test_ping_via_tailscale(self):
        from types import SimpleNamespace as NS
        ping = lambda ip, **h: json.loads(self.app._ping(NS(peer=(ip, 1), headers=h)).body)
        ts = {"host": "cp0.tail1234.ts.net", "x-forwarded-for": "100.64.0.7"}
        self.assertEqual(ping("127.0.0.1", **ts)["via"], "tailscale")
        self.assertEqual(ping("127.0.0.1", **dict(ts, host="cp0.tail1234.ts.net:443"))["via"], "tailscale")
        for ip, h in (("10.77.0.5", ts),                                       # not the local proxy
                      ("127.0.0.1", {"host": ts["host"]}),                     # no X-Forwarded-For
                      ("127.0.0.1", dict(ts, host="127.0.0.1:8780")),          # not a ts.net name
                      ("127.0.0.1", dict(ts, host="evil.ts.net.example.com"))):
            self.assertNotIn("via", ping(ip, **h), (ip, h))

    async def test_bind_addresses(self):
        state = {"ap": 1}

        def reply(req):
            if req.startswith(b"status"):
                return ("OK ap=%d routing=0 err=-\n" % state["ap"]).encode()
            if req == b"get subnet\n":
                return b"OK 127.0.1.0/24\n"  # gateway 127.0.1.1 is bindable in tests
            return b"ERR ?\n"

        Fake(self.cfg.jumpbox_ctl, reply)
        self.assertEqual(self.app.bound_hosts(), {"127.0.0.1"})
        await self.app.check_binds()
        self.assertEqual(self.app.bound_hosts(), {"127.0.0.1", "127.0.1.1"})
        self.assertEqual((await raw(self.port, get("/api/ping"), host="127.0.1.1"))[0], 200)
        state["ap"] = 0
        await self.app.check_binds()
        self.assertEqual(self.app.bound_hosts(), {"127.0.0.1"})
        with self.assertRaises(OSError):
            await raw(self.port, get("/api/ping"), host="127.0.1.1")
        self.assertEqual((await raw(self.port, get("/api/ping")))[0], 200)

    async def test_bind_on_the_bluetooth_network_while_pan0_has_its_gateway(self):
        from unittest import mock
        from jbweb import server
        Fake(self.cfg.jumpbox_ctl, lambda req: b"OK ap=0 routing=0 err=-\n" if req.startswith(b"status") else b"ERR ?\n")
        pan = {"addr": None}
        self.app.pan_addr = lambda: pan["addr"]
        with mock.patch.object(server, "PAN_GW", "127.0.2.1"):   # 10.78.0.1 can't be bound here
            await self.app.check_binds()
            self.assertEqual(self.app.bound_hosts(), {"127.0.0.1"})
            pan["addr"] = "127.0.2.1"
            await self.app.check_binds()
            self.assertEqual(self.app.bound_hosts(), {"127.0.0.1", "127.0.2.1"})
            self.assertEqual((await raw(self.port, get("/api/ping"), host="127.0.2.1"))[0], 200)
            self.assertNotIn("127.0.2.1", self.app.tls_servers)   # https stays on the hotspot (its certificate)
            pan["addr"] = None   # jbweb-btd took the bridge down
            await self.app.check_binds()
            self.assertEqual(self.app.bound_hosts(), {"127.0.0.1"})

    async def test_bind_on_the_phones_links_while_the_guard_calls_them_phone(self):
        Fake(self.cfg.jumpbox_ctl, lambda req: b"OK ap=0 routing=0 err=-\n" if req.startswith(b"status") else b"ERR ?\n")
        phone = {"addrs": set()}
        self.app.phone_addrs = lambda: phone["addrs"]
        await self.app.check_binds()
        self.assertEqual(self.app.bound_hosts(), {"127.0.0.1"})
        phone["addrs"] = {"127.0.3.1"}   # cp0 joined the phone's Bluetooth tether
        await self.app.check_binds()
        self.assertEqual(self.app.bound_hosts(), {"127.0.0.1", "127.0.3.1"})
        self.assertEqual((await raw(self.port, get("/api/ping"), host="127.0.3.1"))[0], 200)
        self.assertNotIn("127.0.3.1", self.app.tls_servers)
        self.assertEqual(self.app.short_servers, {})   # tests: no short port
        self.app.short_port = 0
        await self.app.check_binds()
        self.assertEqual(set(self.app.short_servers), {"127.0.3.1"})   # never on loopback
        short = self.app.short_servers["127.0.3.1"].sockets[0].getsockname()[1]
        self.assertEqual((await raw(short, get("/api/ping"), host="127.0.3.1"))[0], 200)
        phone["addrs"] = None   # jumpboxd busy: the bind stays
        await self.app.check_binds()
        self.assertEqual(self.app.bound_hosts(), {"127.0.0.1", "127.0.3.1"})
        phone["addrs"] = set()   # the tether ended
        await self.app.check_binds()
        self.assertEqual(self.app.short_servers, {})
        self.assertEqual(self.app.bound_hosts(), {"127.0.0.1"})

    def test_phone_v4_reads_the_guards_phone_zone(self):
        from unittest import mock
        from jbweb import server
        ctl = mock.Mock()
        ctl.cmd.return_value = (True, "zones=wifi/-,phone/bnep*+wlan0,other/*")
        addrs = {"bnep0": "10.112.125.217", "bnep1": "10.78.0.9", "wlan0": "10.20.10.4"}
        with mock.patch.object(server.os, "listdir", return_value=["bnep0", "bnep1", "lo", "wlan0"]), \
             mock.patch.object(server.os.path, "exists", side_effect=lambda p: p.endswith("bnep1/master")), \
             mock.patch.object(server, "iface_v4", side_effect=addrs.get):
            self.assertEqual(server.phone_v4(ctl), {"10.112.125.217", "10.20.10.4"})   # bnep1: a port of pan0
        ctl.cmd.return_value = (False, "busy: wait")
        self.assertIsNone(server.phone_v4(ctl))   # unknown, not "none"
        ctl.cmd.side_effect = server.CtlDown("down")
        self.assertIsNone(server.phone_v4(ctl))
        self.assertTrue(server.host_ok("10.112.125.217:8780", None, {"10.112.125.217"}))
        self.assertFalse(server.host_ok("10.112.125.217:8780", None))


class TabsTest(Base):
    """/api/ui/tabs: the bottom bar's middle tabs, kept server-side as ui.tabs."""
    async def asyncSetUp(self):
        await super().asyncSetUp()
        from jbweb.store import Store
        self.app.store = Store(os.path.join(self.d.name, "db"))
        self.app.authenticate = lambda req: "sess"
        self.app.check_csrf = lambda req: True

    async def put(self, tabs):
        body = json.dumps({"tabs": tabs}).encode()
        st, _, out = await raw(self.port, get("/api/ui/tabs", "POST", "Content-Length: %d\r\n" % len(body)) + body)
        return st

    async def stored(self):
        return json.loads((await raw(self.port, get("/api/ui/tabs")))[2])["tabs"]

    async def test_save_read_and_clear(self):
        self.assertIsNone(await self.stored())
        self.assertEqual(await self.put(["jumpbox", "links"]), 200)
        self.assertEqual(await self.stored(), ["jumpbox", "links"])
        self.assertTrue(any("UI: tabs jumpbox,links" in r["text"] for r in self.app.store.log_get()))
        self.assertEqual(await self.put(None), 200)
        self.assertIsNone(await self.stored())

    async def test_bad_lists_refused_and_nothing_stored(self):
        await self.put(["links"])
        for bad in (["home"], ["more"], ["a", "b", "c", "d"], ["a", "a"], ["Bad Id"], [1], "links", ["x" * 25]):
            self.assertEqual(await self.put(bad), 400, bad)
        self.assertEqual(await self.stored(), ["links"])


if __name__ == "__main__":
    unittest.main()
