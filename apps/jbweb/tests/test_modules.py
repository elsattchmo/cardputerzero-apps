import asyncio
import base64
import json
import os
import sys
import tempfile
import unittest

from jbweb.config import Config
from jbweb.ctl import Ctl
from jbweb.http import Response
from jbweb.modules import KNOWN, Module, Modules, Setting
from jbweb.server import App
from jbweb.store import Store
from tests.test_ctl import Fake, STATUS
from tests.test_server import STATIC, raw

PROFILES = "OK mgmt:20:10.20.0.250/24:on,office:native:dhcp:off"


def call(port, method, path, obj=None, csrf="x"):
    body = b"" if obj is None else json.dumps(obj).encode()
    hdr = "Host: 127.0.0.1\r\nConnection: close\r\nContent-Length: %d\r\n" % len(body)
    if csrf:
        hdr += "X-JBW-CSRF: %s\r\n" % csrf
    return raw(port, ("%s %s HTTP/1.1\r\n%s\r\n" % (method, path, hdr)).encode() + body)


async def jcall(port, method, path, obj=None, csrf="x"):
    st, _, b = await call(port, method, path, obj, csrf)
    return st, json.loads(b)


class Ticker(Module):
    id, title = "tick", "Tick"

    def __init__(self):
        super().__init__()
        self.n = 0
        self.stopped = False

    def start(self, hub):
        super().start(hub)
        self.handle = hub.every(lambda: 0.01, self.tick, always=True)

    def tick(self):
        self.n += 1

    def stop(self):
        self.stopped = True

    def actions(self):
        return {"ping": lambda body: {"pong": True}}


class Raw(Module):
    id, title = "raw", "Raw"

    def routes(self):
        async def h(req):
            return Response.json({"raw": True})
        return [("GET", "x", h), ("POST", "y", h)]


class Base(unittest.IsolatedAsyncioTestCase):
    loader = None
    reply = None

    async def asyncSetUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.d.name, "ctl")
        self.fake = Fake(self.path, lambda d: self.reply(d.decode().strip()))
        self.cfg = Config(self.d.name, self.d.name, self.d.name, self.path, port=0)
        self.store = Store(os.path.join(self.d.name, "db"))
        self.app = App(self.store, Ctl(self.path, timeout=0.5), None, STATIC, self.cfg)
        self.app.authenticate = lambda req: {"csrf": "x"}
        self.app.check_csrf = lambda req: req.headers.get("x-jbw-csrf") == "x"
        await self.app.start()
        self.port = self.app.port
        self.mods = Modules(self.app, loader=self.loader, **({"known": self.known} if hasattr(self, "known") else {}))

    async def asyncTearDown(self):
        self.mods.close()
        await self.app.close()
        self.d.cleanup()

    def lines(self):
        return [g.decode().strip() for g in self.fake.got]


class FrameworkTest(Base):
    known = {"tick": ("Tick", False), "jumpbox": ("JumpBox", False), "reach": ("Reach", False)}

    def loader(self, mid):
        if mid == "tick":
            return Ticker()
        import importlib
        return importlib.import_module("jbweb.modules." + mid).MODULE()

    def reply(self, line):
        return b"OK\n"

    async def test_disabled_not_imported_and_404(self):
        for m in ("jbweb.modules.reach", "jbweb.modules.jumpbox"):
            sys.modules.pop(m, None)
        self.store.set("mod.reach.enabled", False)
        self.mods.load()
        self.assertNotIn("jbweb.modules.reach", sys.modules)
        self.assertIn("jbweb.modules.jumpbox", sys.modules)
        st, _ = await jcall(self.port, "POST", "/api/m/reach/run", {"addr": "203.0.113.1"})
        self.assertEqual(st, 404)
        st, _ = await jcall(self.port, "GET", "/api/m/reach/status")
        self.assertEqual(st, 404)
        st, lst = await jcall(self.port, "GET", "/api/modules")
        by = {m["id"]: m for m in lst}
        self.assertEqual((by["reach"]["enabled"], by["jumpbox"]["enabled"]), (False, True))
        self.assertEqual(set(by["jumpbox"]), {"id", "title", "enabled", "heavy", "status", "ui", "private"})
        self.assertEqual((by["reach"]["title"], by["reach"]["ui"], by["reach"]["private"]), ("Reach", None, False))

    async def test_unknown_stored_module_is_ignored(self):
        """A module id the registry does not know (an add-on since removed) is not listed, loaded or an error."""
        self.store.set("mod.gone.enabled", True)
        self.mods.load()
        st, lst = await jcall(self.port, "GET", "/api/modules")
        self.assertNotIn("gone", [m["id"] for m in lst])
        self.assertNotIn("gone", self.mods.errors)
        self.assertEqual((await jcall(self.port, "POST", "/api/modules/gone/enabled", {"on": True}))[0], 404)

    async def test_runtime_off_cancels_handles(self):
        self.mods.load()
        async def until(cond):
            for _ in range(200):
                if cond():
                    return
                await asyncio.sleep(0.01)
            self.fail("timed out")
        mod = self.mods.live["tick"][0]
        await until(lambda: mod.n > 2)
        st, b = await jcall(self.port, "POST", "/api/m/tick/ping", {})
        self.assertEqual((st, b), (200, {"pong": True}))
        hs = list(self.mods.live["tick"][1].handles)
        st, b = await jcall(self.port, "POST", "/api/modules/tick/enabled", {"on": False})
        self.assertEqual(st, 200)
        await asyncio.gather(*(h.task for h in hs if h.task), return_exceptions=True)  # a tick already running may finish
        n = mod.n
        self.assertTrue(mod.stopped)
        await asyncio.sleep(0.1)
        self.assertEqual(mod.n, n)
        self.assertFalse(self.store.get("mod.tick.enabled"))
        st, _ = await jcall(self.port, "POST", "/api/m/tick/ping", {})
        self.assertEqual(st, 404)
        st, _ = await jcall(self.port, "POST", "/api/modules/tick/enabled", {"on": True})
        self.assertEqual(st, 200)
        await until(lambda: self.mods.live["tick"][0].n > 0)
        st, _ = await jcall(self.port, "POST", "/api/modules/nope/enabled", {"on": True})
        self.assertEqual(st, 404)
        st, _ = await jcall(self.port, "POST", "/api/modules/tick/enabled", {"on": "yes"})
        self.assertEqual(st, 400)

    async def test_raw_route_registered_and_removed(self):
        self.mods.known["raw"] = ("Raw", False)
        self.mods.loader = lambda mid: Raw()
        self.mods.enable("raw")
        self.assertIn("/api/m/raw/x", self.app.routes)
        st, b = await jcall(self.port, "GET", "/api/m/raw/x")
        self.assertEqual((st, b), (200, {"raw": True}))
        self.app.authenticate = lambda req: None
        st, _ = await jcall(self.port, "GET", "/api/m/raw/x")
        self.assertEqual(st, 401)
        self.mods.disable("raw")
        self.assertNotIn("/api/m/raw/x", self.app.routes)

    async def test_raw_route_post_needs_csrf(self):
        self.mods.known["raw"] = ("Raw", False)
        self.mods.loader = lambda mid: Raw()
        self.mods.enable("raw")
        st, _ = await jcall(self.port, "POST", "/api/m/raw/y", {}, csrf=None)
        self.assertEqual(st, 403)
        st, _ = await jcall(self.port, "POST", "/api/m/raw/y", {})
        self.assertEqual(st, 200)

    async def test_csrf_and_auth_kept(self):
        self.mods.load()
        st, _ = await jcall(self.port, "POST", "/api/m/tick/ping", {}, csrf=None)
        self.assertEqual(st, 403)
        st, _ = await jcall(self.port, "POST", "/api/modules/tick/enabled", {"on": False}, csrf=None)
        self.assertEqual(st, 403)
        self.app.authenticate = lambda req: None
        st, _ = await jcall(self.port, "GET", "/api/modules")
        self.assertEqual(st, 401)

    async def test_every_skips_without_sse_clients(self):
        self.mods.load()
        hub = self.mods.live["tick"][1]
        n = []
        hub.every(lambda: 0.01, lambda: n.append(1))
        await asyncio.sleep(0.1)
        self.assertEqual(n, [])

    def test_setting_validation(self):
        self.assertEqual(Setting("int", 0, min=5, max=240).check(10), 10)
        idle = Setting("int", 0, min=5, max=240, zero_ok=True)
        self.assertEqual((idle.check(0), idle.check(5)), (0, 5))
        for bad in (1, 4, 241):
            with self.assertRaises(ValueError):
                idle.check(bad)
        for bad in (4, 241, "x", True):
            with self.assertRaises(ValueError):
                Setting("int", 0, min=5, max=240).check(bad)
        self.assertIs(Setting("bool", False).check(False), False)
        self.assertEqual((Setting("bool", False).wire(True), Setting("bool", False).wire(False), idle.wire(30)), ("1", "0", "30"))
        for raw, want in (("0", False), ("1", True), (False, False), (True, True), ("junk", False)):
            self.assertIs(Setting("bool", True).coerce(raw), want)
        for raw, want in (("60", 60), (7, 7), ("x", 5)):
            self.assertEqual(Setting("int", 5, min=1, max=99).coerce(raw), want)
        self.assertEqual(Setting("choice", "a", choices=["a", "b"]).check("b"), "b")
        with self.assertRaises(ValueError):
            Setting("choice", "a", choices=["a", "b"]).check("c")
        for bad in ("a b", "a\nb", "", "x" * 65, 5):
            with self.assertRaises(ValueError):
                Setting("str", "").check(bad)


class Broken(Module):
    id, title = "broken", "Broken"

    def start(self, hub):
        raise RuntimeError("boom")


class IsolationTest(Base):
    known = {"broken": ("Broken", False), "tick": ("Tick", False)}

    def loader(self, mid):
        return Broken() if mid == "broken" else Ticker()

    def reply(self, line):
        return b"OK\n"

    async def test_broken_module_does_not_stop_load(self):
        self.mods.load()
        self.assertEqual(list(self.mods.live), ["tick"])
        st, lst = await jcall(self.port, "GET", "/api/modules")
        by = {m["id"]: m for m in lst}
        self.assertIn("boom", by["broken"]["status"]["error"])
        self.assertEqual(by["tick"]["status"], {})
        st, _ = await jcall(self.port, "POST", "/api/m/tick/ping", {})
        self.assertEqual(st, 200)
        st, _ = await jcall(self.port, "POST", "/api/m/broken/ping", {})
        self.assertEqual(st, 404)

    async def test_enable_failure_leaves_flag(self):
        self.store.set("mod.broken.enabled", False)
        st, b = await jcall(self.port, "POST", "/api/modules/broken/enabled", {"on": True})
        self.assertEqual(st, 500)
        self.assertIn("boom", b["err"])
        self.assertIs(self.store.get("mod.broken.enabled"), False)
        self.assertNotIn("broken", self.mods.live)

    def test_failed_start_calls_stop(self):
        class Half(Ticker):  # started its own work, then failed
            def actions(self):
                raise RuntimeError("late boom")

        class BadStop(Half):
            def stop(self):
                raise OSError("stop failed too")
        for cls in (Half, BadStop):
            mod = cls()
            self.mods.loader = lambda mid: mod
            with self.assertRaises(RuntimeError):
                self.mods.enable("tick")  # stop()'s own error must not hide the start error
            self.assertTrue(mod.stopped if cls is Half else True)
            self.assertNotIn("tick", self.mods.live)
            self.assertFalse([p for p in self.app.routes if p.startswith("/api/m/tick/")])


class JumpBoxTest(Base):
    def reply(self, line):
        if line == "status":
            return (STATUS + "\n").encode()
        if line == "profiles":
            return (PROFILES + "\n").encode()
        if line.startswith("get "):
            return ("OK val-" + line[4:] + "\n").encode()
        if line == "profile add dup 20 dhcp":
            return b"ERR profile exists\n"
        return b"OK\n"

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.mods.load()

    async def act(self, name, obj=None):
        self.fake.got.clear()
        st, b = await jcall(self.port, "POST", "/api/m/jumpbox/" + name, obj or {})
        return st, b, [l for l in self.lines() if l not in ("status", "profiles", "wifi", "ts")]  # refresh after the action

    async def test_status(self):
        st, s = await jcall(self.port, "GET", "/api/m/jumpbox/status")
        self.assertEqual(st, 200)
        self.assertEqual((s["service"], s["ap"], s["ssid"]), ("up", 1, "JumpBox-AB12"))
        self.assertEqual(s["profiles"][0], {"name": "mgmt", "vlan": 20, "addr": "10.20.0.250/24", "on": True, "up": True})
        self.assertEqual(s["profiles"][1]["on"], False)
        self.assertEqual(s["clients_list"][0]["mac"], "aa:bb:cc:dd:ee:01")
        self.assertEqual(set(s["net"]), {"wifi", "ts", "internet"})   # the header and Home read cp0's own links from it too

    async def test_on_off_hotspot(self):
        self.assertEqual((await self.act("on"))[2], ["on"])
        self.assertEqual((await self.act("off"))[2], ["off"])
        self.assertEqual((await self.act("hotspot-only"))[2], ["ap on", "routing off"])

    async def test_profiles(self):
        st, b, l = await self.act("profile-add", {"name": "epmp-ap", "vlan": 30, "addr": "192.0.2.250/24",
                                                  "gateway": "192.0.2.1", "dns": "203.0.113.1"})
        self.assertEqual((st, l), (200, ["profile add epmp-ap 30 192.0.2.250/24 192.0.2.1 dns=203.0.113.1"]))
        st, b, l = await self.act("profile-add", {"name": "office", "vlan": "native", "addr": "dhcp"})
        self.assertEqual(l, ["profile add office native dhcp"])
        self.assertEqual((await self.act("profile-del", {"name": "office"}))[2], ["profile del office"])
        self.assertEqual((await self.act("profile-toggle", {"name": "mgmt", "on": True}))[2], ["profile on mgmt"])
        self.assertEqual((await self.act("profile-toggle", {"name": "mgmt", "on": False}))[2], ["profile off mgmt"])

    async def test_profile_error_passthrough(self):
        st, b, l = await self.act("profile-add", {"name": "dup", "vlan": 20, "addr": "dhcp"})
        self.assertEqual((st, b["err"]), (409, "profile exists"))

    async def test_profile_validation_never_reaches_ctl(self):
        bad = [{"name": "a b", "vlan": 1, "addr": "dhcp"}, {"name": "a\nb", "vlan": 1, "addr": "dhcp"},
               {"name": "", "vlan": 1, "addr": "dhcp"}, {"name": "x" * 24, "vlan": 1, "addr": "dhcp"},
               {"name": "a", "vlan": 0, "addr": "dhcp"}, {"name": "a", "vlan": 4095, "addr": "dhcp"},
               {"name": "a", "vlan": "1 2", "addr": "dhcp"}, {"name": "a", "vlan": 1, "addr": "dhcp extra"},
               {"name": "a", "vlan": 1, "addr": "10.0.0.1/24"},  # static needs a gateway
               {"name": "a", "vlan": 1, "addr": "10.0.0.1/24", "gateway": "10.0.0.2 x"},
               {"name": "a", "vlan": 1, "addr": "10.0.0.1/24", "gateway": "10.0.0.2", "dns": "203.0.113.1\n"},
               {"name": "a", "vlan": 1, "addr": "10.0.0.1", "gateway": "10.0.0.2"}]
        for b in bad:
            st, _, l = await self.act("profile-add", b)
            self.assertEqual((st, l), (400, []), b)
        for b in ({"name": "a b"}, {"name": 5}, {}):
            st, _, l = await self.act("profile-del", b)
            self.assertEqual((st, l), (400, []), b)

    async def test_settings(self):
        st, s = await jcall(self.port, "GET", "/api/m/jumpbox/settings")
        self.assertEqual(st, 200)
        self.assertEqual(s["values"]["ssid"], "val-ssid")
        # the legacy "Hotspot clients' internet from" is gone: it would overwrite the Connect wizard's uplink order
        self.assertNotIn("uplink", s["defs"])
        self.fake.got.clear()
        st, b = await jcall(self.port, "POST", "/api/m/jumpbox/settings", {"ssid": "Van-1", "tailscale": True, "idle_off_min": 30})
        self.assertEqual(st, 200)
        self.assertEqual(sorted(l for l in self.lines() if l.startswith("set")), sorted(["set ssid Van-1", "set tailscale 1", "set idle_off_min 30"]))
        self.fake.got.clear()
        for bad in ({"ssid": "a b"}, {"uplink": "sat"}, {"idle_off_min": "x"}, {"nope": 1}, {"ssid": "a\nset psk x"}):
            st, _ = await jcall(self.port, "POST", "/api/m/jumpbox/settings", bad)
            self.assertEqual(st, 400, bad)
        self.assertEqual(self.lines(), [])

    async def test_web_name_setting(self):
        self.fake.got.clear()
        for v, line in (("Van", "set web_name Van"), ("", "set web_name -")):   # empty: the device's own name
            self.assertEqual((await jcall(self.port, "POST", "/api/m/jumpbox/settings", {"web_name": v}))[0], 200)
            self.assertIn(line, self.lines())
        self.assertEqual((await jcall(self.port, "POST", "/api/m/jumpbox/settings", {"ssid": ""}))[0], 400)

    async def test_via_wait_setting(self):
        st, s = await jcall(self.port, "GET", "/api/m/jumpbox/settings")
        d = s["defs"]["via_wait"]
        self.assertEqual((d["type"], d["min"], d["max"], d["label"]), ("int", 5, 300, "Via wait (s)"))
        self.fake.got.clear()
        self.assertEqual((await jcall(self.port, "POST", "/api/m/jumpbox/settings", {"via_wait": 90}))[0], 200)
        self.assertIn("set via_wait 90", self.lines())
        for bad in (4, 301):
            self.assertEqual((await jcall(self.port, "POST", "/api/m/jumpbox/settings", {"via_wait": bad}))[0], 400, bad)

    async def test_tabs(self):
        saved = ["-"]   # jumpboxd's unset: every available tab

        def reply(line):
            if line.startswith("set tabs "):
                if "status" not in line:
                    return b"ERR tabs: bad list\n"
                saved[0] = line[9:]
                return b"OK\n"
            return ("OK %s\n" % saved[0]).encode() if line == "get tabs" else JumpBoxTest.reply(self, line)
        self.reply = reply
        st, b, l = await self.act("tabs")
        self.assertEqual((st, b, l), (200, {"tabs": []}, ["get tabs"]))   # unset: an empty list
        self.assertEqual([r for r in self.store.log_get() if "tabs" in r["text"]], [])   # a read is not logged
        st, b, l = await self.act("tabs", {"tabs": ["conn", "status", "ports", "wifi", "ts", "join", "vlans", "settings"]})
        self.assertEqual((st, b["tabs"], l), (200, ["conn", "status", "ports", "wifi", "ts", "join", "vlans", "settings"],
                                              ["set tabs conn,status,ports,wifi,ts,join,vlans,settings", "get tabs"]))   # exact
        self.assertEqual(len([r for r in self.store.log_get() if "tabs" in r["text"]]), 1)   # a save is
        st, b, l = await self.act("tabs", {"tabs": ["conn", "wifi", "status", "cyd", "settings"]})
        self.assertEqual((st, b["tabs"], l), (200, ["conn", "wifi", "status", "cyd", "settings"],
                                              ["set tabs conn,wifi,status,cyd,settings", "get tabs"]))
        st, b, l = await self.act("tabs", {"tabs": ["conn", "ports", "settings"]})
        self.assertEqual((st, b["err"]), (409, "tabs: bad list"))   # jumpboxd's refusal, inline
        for bad in ("conn,status", ["conn", "nope"], ["conn", "conn"], ["conn", 5], ["conn,status"]):
            st, _, l = await self.act("tabs", {"tabs": bad})
            self.assertEqual((st, l), (400, []), bad)

    async def test_jumpboxd_error_on_set_is_inline(self):
        self.reply = lambda line: b"ERR ssid must be 1-32 characters\n"
        st, b = await jcall(self.port, "POST", "/api/m/jumpbox/settings", {"ssid": "x"})
        self.assertEqual((st, b["err"]), (409, "ssid must be 1-32 characters"))

    async def test_wifi_join(self):
        self.reply = lambda line: {"get ssid": b'OK a;b:c\\d"e,f\n', "get psk": b"OK p\\;w\n"}[line]
        st, b = await jcall(self.port, "POST", "/api/m/jumpbox/wifi", {})
        self.assertEqual(st, 200)
        self.assertEqual(b["join"], 'WIFI:T:WPA;S:a\\;b\\:c\\\\d\\"e\\,f;P:p\\\\\\;w;;')
        self.assertEqual((b["ssid"], b["psk"]), ('a;b:c\\d"e,f', "p\\;w"))

    async def test_down(self):
        self.fake.srv.close()
        os.unlink(self.path)
        st, s = await jcall(self.port, "GET", "/api/m/jumpbox/status")
        self.assertEqual((st, s["service"], s["text"]), (200, "down", "jumpboxd not running"))
        st, b = await jcall(self.port, "POST", "/api/m/jumpbox/on", {})
        self.assertEqual((st, b["err"]), (503, "jumpboxd not running"))
        st, b = await jcall(self.port, "POST", "/api/m/jumpbox/settings", {"ssid": "x"})
        self.assertEqual((st, b["err"]), (503, "jumpboxd not running"))
        st, lst = await jcall(self.port, "GET", "/api/modules")
        self.assertEqual(st, 200)


class ReachTest(Base):
    def setUp(self):
        self.running = False
        self.polls = 0

    def reply(self, line):
        if line.startswith("reach ping") or line.startswith("reach trace"):
            if self.running:
                return b"ERR busy\n"
            if "10.9.9.9" in line:
                return b"ERR no uplink\n"
            self.running = True
            return b"OK id=7\n"
        if line == "reach get 7":
            self.polls += 1
            if self.polls < 3:
                return b"OK state=running out=\n"
            self.running = False
            return ("OK state=done out=%s\n" % base64.b64encode(b"4 packets, 0% loss\n").decode()).encode()
        return b"OK\n"

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.mods.load()

    async def test_run_poll_busy(self):
        self.fake.got.clear()
        st, b = await jcall(self.port, "POST", "/api/m/reach/run", {"kind": "ping", "addr": "10.20.0.1", "via": "mgmt"})
        self.assertEqual((st, b), (200, {"id": 7}))
        self.assertEqual(self.lines(), ["reach ping 10.20.0.1 via mgmt"])
        st, b = await jcall(self.port, "POST", "/api/m/reach/run", {"kind": "trace", "addr": "10.20.0.1"})
        self.assertEqual((st, b["err"]), (409, "busy"))
        states = []
        for _ in range(3):
            st, b = await jcall(self.port, "POST", "/api/m/reach/get", {"id": 7})
            states.append(b["state"])
        self.assertEqual(states, ["running", "running", "done"])
        self.assertEqual(b["out"], "4 packets, 0% loss\n")
        st, s = await jcall(self.port, "GET", "/api/m/reach/status")
        self.assertEqual((s["id"], s["state"]), (7, "done"))
        self.fake.got.clear()
        st, b = await jcall(self.port, "POST", "/api/m/reach/run", {"kind": "trace", "addr": "203.0.113.8", "via": "uplink"})
        self.assertEqual((st, self.lines()), (200, ["reach trace 203.0.113.8"]))

    async def test_no_uplink_hint(self):
        st, b = await jcall(self.port, "POST", "/api/m/reach/run", {"kind": "ping", "addr": "10.9.9.9"})
        self.assertEqual(st, 409)
        self.assertEqual(b["err"], "no uplink")
        self.assertEqual(b["hint"], "Turn JumpBox on first")

    async def test_validation(self):
        self.fake.got.clear()
        for b in ({"kind": "ping", "addr": "203.0.113.1 x"}, {"kind": "ping", "addr": "203.0.113.1\n"},
                  {"kind": "ping", "addr": "01.1.1.1"}, {"kind": "ping", "addr": "example.com"},
                  {"kind": "ping", "addr": "::1"}, {"kind": "rm", "addr": "203.0.113.1"},
                  {"kind": "ping", "addr": "203.0.113.1", "via": "a b"}, {"kind": "ping", "addr": "203.0.113.1", "via": "a\nb"},
                  {"kind": "ping", "addr": "203.0.113.1", "via": "via x"}, {"kind": "ping", "addr": 5}, {"kind": "ping"}):
            st, _ = await jcall(self.port, "POST", "/api/m/reach/run", b)
            self.assertEqual(st, 400, b)
        st, _ = await jcall(self.port, "POST", "/api/m/reach/get", {"id": "7 x"})
        self.assertEqual(st, 400)
        self.assertEqual(self.lines(), [])

    async def test_bad_reply_is_502_and_polls_not_logged(self):
        self.reply = lambda line: b"OK weird\n" if "ping" in line else b"OK state=done out=!!\n"
        st, b = await jcall(self.port, "POST", "/api/m/reach/run", {"kind": "ping", "addr": "203.0.113.1"})
        self.assertEqual((st, b["err"]), (502, "bad reply from jumpboxd"))
        st, b = await jcall(self.port, "POST", "/api/m/reach/get", {"id": 1})
        self.assertEqual((st, b["err"]), (502, "bad reply from jumpboxd"))
        self.assertEqual([r for r in self.store.log_get() if "reach/get" in r["text"]], [])
        self.assertEqual(len([r for r in self.store.log_get() if "reach/run" in r["text"]]), 1)

    async def test_down(self):
        self.fake.srv.close()
        os.unlink(self.path)
        st, s = await jcall(self.port, "GET", "/api/m/reach/status")
        self.assertEqual(st, 200)
        st, b = await jcall(self.port, "POST", "/api/m/reach/run", {"kind": "ping", "addr": "203.0.113.1"})
        self.assertEqual((st, b["err"]), (503, "jumpboxd not running"))


if __name__ == "__main__":
    unittest.main()


class UiTest(Base):
    """Module-declared UI: /api/modules carries each module's ui dict and its private flag."""
    known = {"tick": ("Tick", False), "addon": ("Add-on", True, {"nav": {"label": "Add-on", "icon": "link", "order": 10},
                                                               "blurb": "From an add-on", "private": True})}

    def loader(self, mid):
        return Ticker()

    def reply(self, line):
        return b"OK\n"

    async def test_api_lists_ui_and_private(self):
        self.mods.load()
        st, lst = await jcall(self.port, "GET", "/api/modules")
        by = {m["id"]: m for m in lst}
        self.assertEqual((by["tick"]["ui"], by["tick"]["private"]), (None, False))
        self.assertEqual((by["addon"]["ui"]["nav"]["label"], by["addon"]["ui"]["blurb"], by["addon"]["private"], by["addon"]["heavy"]),
                         ("Add-on", "From an add-on", True, True))


class PrivateHookTest(unittest.TestCase):
    def test_no_private_without_the_add_on(self):
        """JBWEB_NO_PRIVATE=1 (or no jbweb/private): add_private() is False and the tables stay public."""
        import subprocess
        code = ("import json, jbweb.modules as m, jbweb.fwstatus as f, jbweb.system as s; ok = m.add_private(); "
                "print(json.dumps([ok, sorted(m.KNOWN), sorted(f.SWITCH_LABELS), [a[1] for a in s.APPS], m.FILE_ROOTS, m.edition()]))")
        env = dict(os.environ, JBWEB_NO_PRIVATE="1")
        out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True,
                             cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        ok, mods, sw, apps, roots, edition = json.loads(out.stdout)
        self.assertEqual((ok, edition), (False, "public"))
        self.assertEqual(sw, ["cambium"])
        self.assertEqual(roots, [])
        self.assertEqual(sorted(mods), sorted(KNOWN))
        self.assertEqual(apps, ["jbweb", "jumpbox", "meshprobe", "lanprobe", "linkprobe", "tailscale"])

    def test_add_on_of_another_version_is_skipped(self):
        """A fake add-on package ahead of the real one: its deb's stamp (_for.FOR) must be this jbweb's version, else
        it is skipped with a warning and jbweb runs public; no stamp (a source tree) loads it."""
        import subprocess
        import tempfile
        from jbweb import __version__
        code = ("import json, logging, jbweb, sys; logging.basicConfig(stream=sys.stderr); jbweb.__path__.insert(0, sys.argv[1]); "
                "import jbweb.modules as m, jbweb.modules.links as l; ok = m.add_private(); "
                "print(json.dumps([ok, m.edition(), 'fake' in m.KNOWN, l.Addon.__name__]))")
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for stamp, want in ((None, [True, "private", True, "Half"]), (__version__, [True, "private", True, "Half"]),
                            ("0.0.1", [False, "public", False, "Addon"])):
            with tempfile.TemporaryDirectory() as d:
                os.mkdir(os.path.join(d, "private"))
                with open(os.path.join(d, "private", "__init__.py"), "w") as f:
                    f.write("def extend(t):\n    t['modules']['fake'] = ('Fake', False)\n\n\n"
                            "def links_half():\n    class Half:\n        settings, quiet, kinds = {}, (), ()\n    return Half\n")
                if stamp:
                    with open(os.path.join(d, "private", "_for.py"), "w") as f:
                        f.write('FOR = "%s"\n' % stamp)
                env = {k: v for k, v in os.environ.items() if k != "JBWEB_NO_PRIVATE"}
                out = subprocess.run([sys.executable, "-c", code, d], env=env, capture_output=True, text=True, cwd=here)
                self.assertEqual(json.loads(out.stdout), want, (stamp, out.stderr))
                if stamp == "0.0.1":
                    self.assertIn("built for jbweb 0.0.1, this is jbweb " + __version__, out.stderr)

    def test_loader_falls_back_to_the_add_on_package_only_for_a_missing_module(self):
        from jbweb.modules import _load
        with self.assertRaises(ImportError):   # not in jbweb.modules, nor in the add-on (absent, hidden or without it)
            _load("nosuchmodule")
