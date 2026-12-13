"""Tailscale module: state from jumpboxd's `ts` + `ts info` + status, each action's exact ctl line, ask-first rules, timeouts."""
import json
import time
import unittest

from jbweb.ctl import Ctl
from jbweb.modules import KNOWN
from tests.test_ctl import STATUS, Fake
from tests.test_modules import Base, jcall
from tests.test_server import raw

TS_RUN = "OK Running 100.64.0.2 tail.ts.net - - tower-of-the-north 1 100.64.0.5 phone 0 100.64.0.9"
INFO_RUN = ("OK cp0 tower-of-the-north-with-a-name-longer-than-23 0 1 - 1 - cp0-2.tail.ts.net "
            "tower-of-the-north-with-a-name-longer-than-23 100.64.0.5 1 1 phone 100.64.0.9 0 1 laptop 100.64.0.7 1 0")
TS_LOGIN = 'OK NeedsLogin "" "" https://login.tailscale.com/a/abc123 -'
INFO_LOGIN = "OK cp0 - - - - 0 - -"
TS_MISSING = 'OK missing "" "" - "tailscale not installed"'
STATUS_TS = STATUS.replace("tailscale=off", "tailscale=on").replace(
    "profiles=mgmt:20:10.20.0.250/24:up,office:native:dhcp:down",
    "profiles=mgmt:20:10.20.0.250/24:up,office:native:dhcp:down,lab:30:10.30.4.9/22:down")


class TailscaleTest(Base):
    known = {"tailscale": ("Tailscale", False)}

    def reply(self, line):
        if line == "ts":
            return (self.ts + "\n").encode()
        if line == "ts info":
            return (self.info + "\n").encode()
        if line == "status":
            return (self.status + "\n").encode()
        if line.startswith("ts ping"):
            time.sleep(0.8)   # longer than the app's 0.5 s ctl timeout: only a per-call timeout gets the reply
            return (self.ping + "\n").encode()
        return (self.verb + "\n").encode()

    ts, info, status, verb, ping = TS_RUN, INFO_RUN, STATUS_TS, "OK", "OK 12 direct 192.0.2.7:41641"

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.mods.load()
        self.timeouts = []
        orig = self.app.ctl.cmd

        def spy(line, timeout=None):
            self.timeouts.append((line, timeout))
            return orig(line, timeout=timeout)
        self.app.ctl.cmd = spy

    async def act(self, name, obj=None):
        self.fake.got.clear()
        st, b = await jcall(self.port, "POST", "/api/m/tailscale/" + name, obj or {})
        return st, b, [l for l in self.lines() if l not in ("ts", "ts info", "status")]

    async def state(self):
        return await jcall(self.port, "GET", "/api/m/tailscale/state")

    def test_registered_public_with_quick_tile(self):
        title, heavy, ui = KNOWN["tailscale"]
        self.assertEqual((title, heavy), ("Tailscale", False))
        self.assertTrue(ui["quick"])
        self.assertTrue(ui["blurb"])
        self.assertNotIn("nav", ui)
        self.assertNotIn("private", ui)

    async def test_state_running(self):
        st, b = await self.state()
        self.assertEqual(st, 200)
        self.assertEqual(set(b), {"installed", "state", "addr", "tailnet", "login_url", "err", "hostname", "exit_node",
                                  "offer_exit", "accept_routes", "accept_dns", "serve", "dns_name", "peers", "routes",
                                  "vlans_over_ts"})
        self.assertEqual((b["installed"], b["state"], b["addr"], b["tailnet"], b["login_url"], b["err"]),
                         (True, "Running", "100.64.0.2", "tail.ts.net", None, None))
        self.assertEqual((b["hostname"], b["exit_node"], b["offer_exit"], b["accept_routes"], b["accept_dns"], b["serve"]),
                         ("cp0", "tower-of-the-north-with-a-name-longer-than-23", False, True, None, True))
        self.assertEqual(b["dns_name"], "cp0-2.tail.ts.net")   # the MagicDNS name, for the Serve link
        self.assertEqual(b["peers"], [
            {"name": "tower-of-the-north-with-a-name-longer-than-23", "addr": "100.64.0.5", "online": True, "exit_capable": True},
            {"name": "phone", "addr": "100.64.0.9", "online": False, "exit_capable": True},
            {"name": "laptop", "addr": "100.64.0.7", "online": True, "exit_capable": False}])
        self.assertTrue(b["vlans_over_ts"])
        # static profiles only, as jumpboxd advertises them; masks in full
        self.assertEqual(b["routes"], [{"profile": "mgmt", "net": "10.20.0.0", "mask": "255.255.255.0"},
                                       {"profile": "lab", "net": "10.30.4.0", "mask": "255.255.252.0"}])

    async def test_state_needs_login(self):
        self.ts, self.info, self.status = TS_LOGIN, INFO_LOGIN, STATUS
        st, b = await self.state()
        self.assertEqual((st, b["installed"], b["state"], b["login_url"], b["addr"], b["tailnet"]),
                         (200, True, "NeedsLogin", "https://login.tailscale.com/a/abc123", None, None))
        self.assertEqual((b["exit_node"], b["offer_exit"], b["serve"], b["peers"], b["dns_name"]), (None, None, False, [], None))
        self.assertEqual((b["vlans_over_ts"], b["routes"]), (False, []))

    async def test_login_url_must_be_https(self):
        self.ts, self.info, self.status = TS_LOGIN.replace("https://login.tailscale.com/a/abc123", "javascript:alert(1)"), INFO_LOGIN, STATUS
        st, b = await self.state()
        self.assertEqual((st, b["login_url"]), (200, None))
        self.assertIn("isn't https", b["err"])

    async def test_state_missing(self):
        self.ts, self.info = TS_MISSING, INFO_LOGIN
        st, b = await self.state()
        self.assertEqual((st, b["installed"], b["state"], b["err"]), (200, False, "missing", "tailscale not installed"))

    async def test_state_jumpboxd_down(self):
        self.fake.srv.close()
        st, b = await self.state()
        self.assertEqual((st, b["err"]), (503, "jumpboxd not running"))

    async def test_each_action_sends_its_verb(self):
        cases = [("login", {}, "ts login"), ("up", {}, "ts up"),
                 ("logout", {"confirm": True}, "ts logout"), ("down", {"confirm": True}, "ts down"),
                 ("exit", {"peer": "tower-of-the-north-with-a-name-longer-than-23", "confirm": True},
                  "ts exit tower-of-the-north-with-a-name-longer-than-23"),
                 ("exit", {"peer": "100.64.0.5", "confirm": True}, "ts exit 100.64.0.5"), ("exit", {"peer": "off"}, "ts exit off"),
                 ("offer_exit", {"on": True}, "ts offer-exit 1"), ("offer_exit", {"on": False}, "ts offer-exit 0"),
                 ("accept_routes", {"on": True}, "ts accept-routes 1"), ("accept_dns", {"on": False}, "ts accept-dns 0"),
                 ("serve", {"on": True}, "ts serve 1"), ("serve", {"on": False}, "ts serve 0"),
                 ("vlans", {"on": True}, "set tailscale 1"), ("vlans", {"on": False}, "set tailscale 0")]
        for name, body, line in cases:
            st, b, lines = await self.act(name, body)
            self.assertEqual((st, lines), (200, [line]), name)
            self.assertEqual(b["ok"], True)
        log = json.dumps(self.store.log_get(limit=100), default=str)
        for name in ("login", "logout", "exit", "serve", "vlans"):
            self.assertIn("tailscale/%s: ok" % name, log)

    async def test_set_verbs_wait_up_to_11s_and_ping_6s(self):
        await self.act("up")
        await self.act("offer_exit", {"on": True})
        await self.act("exit", {"peer": "off"})
        await self.act("down", {"confirm": True})
        got = dict(self.timeouts)
        for line in ("ts up", "ts offer-exit 1", "ts exit off", "ts down"):
            self.assertGreaterEqual(got[line], 11, line)
        st, b, lines = await self.act("ping", {"peer": "laptop"})
        self.assertEqual((st, lines, b), (200, ["ts ping laptop"], {"ms": 12, "path": "direct", "via": "192.0.2.7:41641"}))
        self.assertEqual(dict(self.timeouts)["ts ping laptop"], 6)

    async def test_logout_and_down_ask_first(self):
        for name in ("logout", "down"):
            for body in ({}, {"confirm": False}, {"confirm": "yes"}):
                st, b, lines = await self.act(name, body)
                self.assertEqual((st, lines), (409, []), (name, body))
                self.assertIn("?", b["confirm"])
                self.assertEqual(b["err"], b["confirm"])
        self.assertIn("Log out", (await self.act("logout"))[1]["confirm"])
        self.assertIn("Turn Tailscale off", (await self.act("down"))[1]["confirm"])
        self.assertIn("This JumpBox leaves", (await self.act("logout"))[1]["confirm"])

    async def test_exit_node_asks_first_by_name(self):
        for body in ({"peer": "100.64.0.5"}, {"peer": "100.64.0.5", "confirm": False}):
            st, b, lines = await self.act("exit", body)
            self.assertEqual((st, lines), (409, []), body)
            self.assertEqual(b["confirm"], "Send this JumpBox's internet traffic through "
                             "tower-of-the-north-with-a-name-longer-than-23? The LAN and hotspot stay reachable.")
        st, b, _ = await self.act("exit", {"peer": "100.64.0.77"})   # not in ts info: asked by the address
        self.assertIn("through 100.64.0.77?", b["confirm"])
        self.assertEqual((await self.act("exit", {"peer": "100.64.0.5", "confirm": True}))[::2], (200, ["ts exit 100.64.0.5"]))
        self.assertEqual((await self.act("exit", {"peer": "off"}))[::2], (200, ["ts exit off"]))   # off never asks
        self.verb = "ERR phone is offline"   # jumpboxd refuses an offline one, whichever client asked
        st, b, _ = await self.act("exit", {"peer": "100.64.0.9", "confirm": True})
        self.assertEqual((st, b["err"]), (400, "phone is offline"))

    async def serve_via(self, body, xff=True):
        data = json.dumps(body).encode()
        hdr = "Host: cp0.tail.ts.net\r\nConnection: close\r\nContent-Length: %d\r\nX-JBW-CSRF: x\r\n" % len(data)
        if xff:
            hdr += "X-Forwarded-For: 100.64.0.9\r\n"
        self.fake.got.clear()
        st, _, b = await raw(self.port, ("POST /api/m/tailscale/serve HTTP/1.1\r\n%s\r\n" % hdr).encode() + data)
        return st, json.loads(b), [l for l in self.lines() if l not in ("ts", "ts info", "status")]

    async def test_serve_off_through_serve_asks_first(self):
        st, b, lines = await self.serve_via({"on": False})
        self.assertEqual((st, lines), (409, []))
        self.assertIn("through", b["confirm"])
        self.assertEqual((await self.serve_via({"on": False, "confirm": True}))[::2], (200, ["ts serve 0"]))
        self.assertEqual((await self.serve_via({"on": True}))[::2], (200, ["ts serve 1"]))   # on never asks
        self.assertEqual((await self.serve_via({"on": False}, xff=False))[::2], (200, ["ts serve 0"]))   # over the hotspot

    async def test_bad_input_sends_nothing(self):
        for name, body in [("exit", {}), ("exit", {"peer": "a b"}), ("exit", {"peer": "-x"}), ("exit", {"peer": "x" * 64}),
                           ("ping", {"peer": "--help"}), ("ping", {"peer": 5}), ("ping", {"peer": "off"}),
                           ("offer_exit", {}), ("serve", {"on": "1"}), ("accept_dns", {"on": 1}), ("vlans", {})]:
            st, _, lines = await self.act(name, body)
            self.assertEqual((st, lines), (400, []), (name, body))

    async def test_bad_peer_is_400_from_jumpboxd(self):
        self.verb = self.ping = "ERR no such peer"
        for name in ("exit", "ping"):
            st, b, lines = await self.act(name, {"peer": "ghost", "confirm": True})
            self.assertEqual((st, b["err"]), (400, "no such peer"), name)
        self.verb = "ERR busy: wait"
        st, b, _ = await self.act("exit", {"peer": "ghost", "confirm": True})
        self.assertEqual((st, b["err"]), (409, "busy: wait"))
        st, b, _ = await self.act("up")
        self.assertEqual((st, b["err"]), (409, "busy: wait"))


class VlansRefreshTest(Base):
    """vlans goes through the JumpBox module's setter when it is on, so its cached status follows at once."""
    known = {"jumpbox": ("JumpBox", False), "tailscale": ("Tailscale", False)}
    ts, info, status, verb, ping = TS_RUN, INFO_RUN, STATUS, "OK", "OK 1 direct x"

    def reply(self, line):
        return b"OK mgmt:20:10.20.0.250/24:on\n" if line == "profiles" else TailscaleTest.reply(self, line)

    async def test_vlans_refreshes_the_jumpbox_cache(self):
        self.app.mods = self.mods
        self.mods.load()
        jb = self.mods.live["jumpbox"][0]
        await jcall(self.port, "GET", "/api/m/jumpbox/status")
        self.assertEqual(jb.cache["tailscale"], "off")
        self.status = STATUS_TS
        st, _ = await jcall(self.port, "POST", "/api/m/tailscale/vlans", {"on": True})
        self.assertEqual(st, 200)
        self.assertIn("set tailscale 1", self.lines())
        self.assertEqual(jb.cache["tailscale"], "on")


class CtlTimeoutTest(unittest.TestCase):
    def test_per_call_timeout(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "ctl")
            Fake(path, lambda r: (time.sleep(0.6), b"OK late\n")[1])
            self.assertEqual(Ctl(path, timeout=0.3).cmd("ts ping x", timeout=2), (True, "late"))


if __name__ == "__main__":
    unittest.main()
