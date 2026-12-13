"""Set up (the Connect wizard): the one-time QR sign-in, saved progress, finish, the setup actions' ctl lines and the
busy signals sent to jumpboxd."""
import asyncio
import json
import unittest

from jbweb.auth import Auth, hash_pw
from jbweb.config import write_password
from jbweb.modules import KNOWN
from tests.test_modules import Base
from tests.test_server import raw


class Clock:
    t = 1_000_000.0

    def __call__(self):
        return self.t


class FakeWriter:   # an SSE client, as App.sse holds them
    pass


class SetupTest(Base):
    known = {"setup": KNOWN["setup"]}

    def reply(self, line):
        if line == "uplink":
            return b"OK wifi ethernet,wifi,phone-hotspot,phone-bt wifi,phone-hotspot stay on the best in range\n"
        if line.startswith("uplink order"):
            return b"OK phone-hotspot,wifi,ethernet,phone-bt\n"
        if line.startswith("get "):
            return {"get autofind": b"OK 1\n", "get autofind_every": b"OK 60\n", "get autofind_preempt": b"OK 0\n",
                    "get phone_bt": self.phone_bt, "get phone_hotspot": b"OK -\n"}.get(line, b"OK\n")
        if line.startswith("phone hotspot"):
            return self.phone
        return b"OK\n"

    phone = b"OK\n"
    phone_bt = b"OK aa:bb:cc:dd:ee:ff\n"   # jumpboxd answers "OK -" for a phone not set

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.clock = Clock()
        self.auth = Auth(self.app, self.store, self.cfg, self.clock)   # real sessions instead of Base's fake ones
        write_password(self.cfg.password_path, hash_pw("correct horse"))
        self.mods.load()
        self.mod = self.mods.live["setup"][0]
        self.mod.clock = self.clock

    def token(self):
        r = self.auth.handle("setup token")
        self.assertTrue(r.startswith("OK "), r)
        return r[3:]

    async def visit(self, t):
        return await raw(self.port, ("GET /setup?t=%s HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n" % t).encode())

    async def signed_in(self):
        st, h, _ = await self.visit(self.token())
        self.assertEqual(st, 303)
        ck = h["set-cookie"].split(";")[0]
        st, _, b = await raw(self.port, ("GET /api/session HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\nCookie: %s\r\n\r\n"
                                         % ck).encode())
        return ck, json.loads(b)["csrf"]

    async def api(self, method, path, obj=None, who=None):
        ck, csrf = who or self.who
        body = b"" if obj is None else json.dumps(obj).encode()
        st, _, b = await raw(self.port, ("%s %s HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\nCookie: %s\r\n"
                                         "X-JBW-CSRF: %s\r\nContent-Length: %d\r\n\r\n" % (method, path, ck, csrf, len(body))).encode() + body)
        return st, json.loads(b) if b else None

    # ---- the token ----
    async def test_token_signs_in_once(self):
        t = self.token()
        self.assertGreaterEqual(len(t), 32)
        st, h, _ = await self.visit(t)
        self.assertEqual((st, h["location"]), (303, "/#m/setup"))
        for attr in ("jbw_s=", "HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(attr, h["set-cookie"])
        st, h, body = await self.visit(t)   # used
        self.assertEqual(st, 401)
        self.assertNotIn("set-cookie", h)
        self.assertIn(b"login-form", body)   # the plain login page

    async def test_expired_wrong_and_replaced_tokens(self):
        t = self.token()
        self.clock.t += 601
        self.assertEqual((await self.visit(t))[0], 401)
        self.assertEqual((await self.visit(self.token() + "x"))[0], 401)
        self.assertEqual((await self.visit(""))[0], 401)
        old, new = self.token(), self.token()
        self.assertEqual((await self.visit(old))[0], 401)   # a new token replaces the old one
        self.clock.t += 599
        self.assertEqual((await self.visit(new))[0], 303)

    async def test_token_never_logged_or_kept(self):
        t = self.token()
        await self.visit(t)
        await self.visit(t)
        self.assertNotIn(t, repr(vars(self.mod)))   # only its hash is kept
        rows = [r["text"] for r in self.store.log_get()]
        self.assertIn("setup: signed in from 127.0.0.1", rows)
        self.assertIn("setup: bad token from 127.0.0.1", rows)
        self.assertFalse([r for r in rows if t in r])

    # ---- progress ----
    async def test_progress_round_trip(self):
        self.who = await self.signed_in()
        st, p = await self.api("GET", "/api/m/setup/progress")
        self.assertEqual((st, p["step"], p["done"]["link"], p["done"]["password"], p["skipped"]), (200, "password", True, False, []))
        self.assertEqual(sorted(p["done"]), sorted(["link", "password", "bluetooth", "wifi", "tailscale", "order", "autofind"]))
        st, p = await self.api("POST", "/api/m/setup/progress", {"step": "wifi", "done": {"password": True}, "skipped": ["bluetooth"]})
        self.assertEqual(st, 200)
        st, p = await self.api("GET", "/api/m/setup/progress")
        self.assertEqual((p["step"], p["done"]["password"], p["skipped"]), ("wifi", True, ["bluetooth"]))
        self.assertEqual(self.store.get("setup.progress")["step"], "wifi")
        self.assertEqual(self.auth.handle("setup progress"), "OK link,password")
        for bad in ({"step": "nope"}, {"done": {"nope": True}}, {"done": {"wifi": "yes"}}, {"skipped": ["x"]}, {"skipped": "wifi"}):
            self.assertEqual((await self.api("POST", "/api/m/setup/progress", bad))[0], 400, bad)

    async def test_progress_before_any_sign_in(self):
        self.assertEqual(self.auth.handle("setup progress"), "OK -")
        self.assertEqual(self.auth.handle("setup nope"), "ERR expected setup token|progress")

    async def test_finish_sets_setup_done(self):
        self.who = await self.signed_in()
        self.fake.got.clear()
        st, _ = await self.api("POST", "/api/m/setup/finish", {})
        self.assertEqual(st, 200)
        self.assertIn("set setup_done 1", self.lines())

    # ---- the cards' actions ----
    async def test_uplink_state(self):
        self.who = await self.signed_in()
        st, u = await self.api("POST", "/api/m/setup/uplink", {})
        self.assertEqual(st, 200)
        self.assertEqual((u["current"], u["order"], u["in_range"], u["next"], u["reason"]),
                         ("wifi", ["ethernet", "wifi", "phone-hotspot", "phone-bt"], ["wifi", "phone-hotspot"], "stay", "on the best in range"))
        self.assertEqual((u["autofind"], u["autofind_every"], u["autofind_preempt"], u["phone_bt"], u["phone_hotspot"]),
                         (True, 60, False, "aa:bb:cc:dd:ee:ff", None))

    async def test_uplink_phones_not_set_are_none(self):
        # "OK -" is not set: the summary then shows no test row for a phone link nobody set up
        self.who = await self.signed_in()
        self.phone_bt = b"OK -\n"
        st, u = await self.api("POST", "/api/m/setup/uplink", {})
        self.assertEqual((st, u["phone_bt"], u["phone_hotspot"]), (200, None, None))

    async def test_actions_send_their_ctl_lines(self):
        self.who = await self.signed_in()
        cases = [("order", {"order": ["phone-hotspot", "wifi"]}, ["uplink order phone-hotspot,wifi"]),
                 ("try", {"kind": "phone-bt"}, ["uplink try phone-bt"]),
                 ("phone-bt", {"mac": "AA:BB:CC:DD:EE:01"}, ["phone bt aa:bb:cc:dd:ee:01"]),
                 ("phone-hotspot", {"ssid": "My Phone", "psk": "secret12"}, ['phone hotspot "My Phone" "secret12"']),
                 ("autofind", {"on": True, "every": 90, "preempt": False},
                  ["set autofind 1", "set autofind_every 90", "set autofind_preempt 0"])]
        for name, body, want in cases:
            self.fake.got.clear()
            st, r = await self.api("POST", "/api/m/setup/" + name, body)
            self.assertEqual((st, self.lines()), (200, want), name)
        st, r = await self.api("POST", "/api/m/setup/order", {"order": ["phone-hotspot", "wifi"]})
        self.assertEqual(r["order"], ["phone-hotspot", "wifi", "ethernet", "phone-bt"])   # jumpboxd's normalised order
        for name, body in (("order", {"order": ["wifi", "sat"]}), ("order", {"order": "wifi"}), ("try", {"kind": "x y"}),
                           ("phone-bt", {"mac": "aa:bb"}), ("phone-hotspot", {"ssid": "", "psk": "secret12"}),
                           ("phone-hotspot", {"ssid": "a", "psk": "short"}), ("autofind", {"on": True, "every": 5})):
            self.fake.got.clear()
            st, _ = await self.api("POST", "/api/m/setup/" + name, body)
            self.assertEqual((st, self.lines()), (400, []), (name, body))

    async def test_phone_hotspot_password_never_echoed(self):
        self.who = await self.signed_in()
        self.phone = b"ERR busy: wait secret12\n"
        st, r = await self.api("POST", "/api/m/setup/phone-hotspot", {"ssid": "P", "psk": "secret12"})
        self.assertEqual(st, 409)
        self.assertNotIn("secret12", json.dumps(r))
        self.assertFalse([x for x in self.store.log_get() if "secret12" in x["text"]])

    async def test_password_only_from_the_setup_session(self):
        self.who = await self.signed_in()
        body = json.dumps({"password": "correct horse"})
        st, h, b = await raw(self.port, ("POST /api/login HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n"
                                         "Content-Length: %d\r\n\r\n%s" % (len(body), body)).encode())
        self.assertEqual(st, 200)
        # a password session can't skip the current password here: /api/password asks for it
        login = (h["set-cookie"].split(";")[0], json.loads(b)["csrf"])
        self.assertEqual((await self.api("POST", "/api/m/setup/password", {"new": "new password 1"}, who=login))[0], 403)
        self.assertEqual((await self.api("POST", "/api/m/setup/password", {"new": "short"}))[0], 400)
        st, _ = await self.api("POST", "/api/m/setup/password", {"new": "new password 1"})
        self.assertEqual(st, 200)
        self.assertEqual((await self.api("GET", "/api/m/setup/progress"))[0], 200)   # the setup session stays
        self.assertEqual((await self.api("GET", "/api/m/setup/progress", who=login))[0], 401)   # the others are logged out
        # the right is used up: a second change needs the current password (/api/password)
        self.assertEqual((await self.api("POST", "/api/m/setup/password", {"new": "new password 2"}))[0], 403)
        self.assertEqual(self.mod.sessions, {})

    async def test_password_right_expires_after_10_minutes(self):
        self.who = await self.signed_in()
        self.clock.t += 601
        self.assertEqual((await self.api("POST", "/api/m/setup/password", {"new": "new password 1"}))[0], 403)
        await self.signed_in()   # a new sign-in drops the expired right
        self.assertEqual(len(self.mod.sessions), 1)

    async def test_password_tries_rate_limited(self):
        self.who = await self.signed_in()
        for _ in range(5):
            self.assertEqual((await self.api("POST", "/api/m/setup/password", {"new": "short"}))[0], 400)
        self.assertEqual((await self.api("POST", "/api/m/setup/password", {"new": "new password 1"}))[0], 429)

    async def test_bad_tokens_rate_limited_like_login(self):
        for _ in range(5):
            self.assertEqual((await self.visit("x"))[0], 401)
        st, h, _ = await self.visit(self.token())
        self.assertEqual((st, h.get("set-cookie")), (429, None))   # even a good token, until the minute is over
        self.assertEqual([r["text"] for r in self.store.log_get()].count("setup: bad token from 127.0.0.1"), 5)
        self.clock.t += 61
        self.assertEqual((await self.visit(self.token()))[0], 303)

    async def test_cannot_be_turned_off(self):
        self.assertTrue(KNOWN["setup"][2]["always"])
        self.who = await self.signed_in()
        st, b = await self.api("POST", "/api/modules/setup/enabled", {"on": False})
        self.assertEqual((st, b["err"]), (409, "this module can't be turned off"))
        self.assertIn("setup", self.mods.live)
        self.store.set("mod.setup.enabled", False)   # an old stored "off" is ignored
        self.assertTrue(self.mods.enabled("setup"))

    # ---- busy signals ----
    async def test_busy_while_a_page_is_open_and_not_after(self):
        self.fake.got.clear()
        w = FakeWriter()
        self.app.sse.add(w)
        await self.app.loop.run_in_executor(None, self.mod.busy)
        self.assertEqual(self.lines(), ["busy page 60"])
        self.app.sse.discard(w)
        self.fake.got.clear()
        await self.app.loop.run_in_executor(None, self.mod.busy)
        self.assertEqual(self.lines(), [])   # nothing in use: nothing sent
        self.app.transfers = 1
        await self.app.loop.run_in_executor(None, self.mod.busy)
        self.assertEqual(self.lines(), ["busy files 60"])

    async def test_busy_timer_every_30_s_always(self):
        h = self.mods.live["setup"][1].handles
        self.assertEqual(len(h), 1)
        self.assertEqual(self.mod.BUSY_EVERY, 30)

    async def test_busy_timer_ignores_the_battery_saver(self):
        # busy lasts BUSY_FOR (60 s): the saver's x4 would resend every 120 s and leave the link idle half the time
        loop, hub = asyncio.get_running_loop(), self.mods.live["setup"][1]
        await asyncio.sleep(0.05)   # the first (immediate) run ends and the 30 s timer is set
        self.app.interval_mult = 4
        hub.reschedule()
        self.assertAlmostEqual(hub.handles[0].timer.when() - loop.time(), 30, delta=1)

    def test_registered_public(self):
        title, heavy, ui = KNOWN["setup"]
        self.assertEqual((title, heavy), ("Set up", False))
        self.assertFalse(ui.get("private"))


if __name__ == "__main__":
    unittest.main()
