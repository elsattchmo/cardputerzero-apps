import asyncio
import json
import os
import threading
from unittest import mock
import re
import stat
import tempfile
import unittest

from jbweb import auth as authmod
from jbweb.auth import Auth, check_pw, gen_pw, hash_pw
from jbweb.config import Config, write_password
from jbweb.ctl import Ctl
from jbweb.http import Request
from jbweb.server import App
from jbweb.store import Store
from tests.test_server import STATIC, raw

PW = "correct horse"


def post(path, body, extra="", host="127.0.0.1", method="POST"):
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    return ("%s %s HTTP/1.1\r\nHost: %s\r\nConnection: close\r\nContent-Length: %d\r\n%s\r\n"
            % (method, path, host, len(data), extra)).encode() + data


def get(path, extra="", host="127.0.0.1"):
    return ("GET %s HTTP/1.1\r\nHost: %s\r\nConnection: close\r\n%s\r\n" % (path, host, extra)).encode()


class Clock:
    t = 1_000_000.0

    def __call__(self):
        return self.t


class AuthBase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.cfg = Config(self.d.name, self.d.name, self.d.name, os.path.join(self.d.name, "jb"), port=0)
        self.store = Store(self.cfg.db_path)
        self.clock = Clock()
        self.app = App(self.store, Ctl(self.cfg.jumpbox_ctl, timeout=0.5), None, STATIC, self.cfg)
        self.auth = Auth(self.app, self.store, self.cfg, self.clock)
        write_password(self.cfg.password_path, hash_pw(PW))
        await self.app.start()
        self.port = self.app.port

    async def asyncTearDown(self):
        await self.app.close()
        self.d.cleanup()

    async def login(self, pw=PW, extra=""):
        st, h, body = await raw(self.port, post("/api/login", {"password": pw}, extra))
        cookie = h.get("set-cookie", "")
        return st, cookie, (json.loads(body) if st == 200 else None)

    async def session(self):
        st, cookie, j = await self.login()
        self.assertEqual(st, 200)
        return cookie.split(";")[0], j["csrf"]


class PasswordTest(unittest.TestCase):
    def test_hash_check_gen(self):
        h = hash_pw("abc12345")
        self.assertTrue(h.startswith("scrypt$"))
        self.assertTrue(check_pw("abc12345", h))
        self.assertFalse(check_pw("abc12346", h))
        self.assertFalse(check_pw("x", "garbage"))
        pw = gen_pw()
        self.assertEqual(len(pw), 12)
        self.assertTrue(set(pw) <= set(authmod.ALPHABET))
        self.assertFalse(set("0O1lI") & set(authmod.ALPHABET))


class LoginTest(AuthBase):
    async def test_login_cookie_and_session(self):
        st, cookie, j = await self.login()
        self.assertEqual(st, 200)
        for attr in ("jbw_s=", "HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(attr, cookie)
        self.assertNotIn("Secure", cookie)
        ck = cookie.split(";")[0]
        st, _, body = await raw(self.port, get("/api/session", "Cookie: %s\r\n" % ck))
        self.assertEqual((st, json.loads(body)), (200, {"csrf": j["csrf"]}))
        self.assertEqual((await raw(self.port, get("/api/session")))[0], 401)

    async def test_secure_only_via_loopback_https(self):
        _, c, _ = await self.login(extra="X-Forwarded-Proto: https\r\n")
        self.assertIn("Secure", c)
        _, c, _ = await self.login(extra="X-Forwarded-Proto: http\r\n")
        self.assertNotIn("Secure", c)

    async def test_wrong_password_and_rate_limit(self):
        for _ in range(5):
            self.assertEqual((await self.login("nope"))[0], 401)
        self.assertEqual((await self.login("nope"))[0], 429)
        self.assertEqual((await self.login())[0], 429)  # even the right one
        self.clock.t += 61
        self.assertEqual((await self.login())[0], 200)

    async def test_rate_limit_xff_only_from_loopback(self):
        a, b = "X-Forwarded-For: 203.0.113.9\r\n", "X-Forwarded-For: 203.0.113.8\r\n"
        for _ in range(5):
            self.assertEqual((await self.login("nope", a))[0], 401)
        self.assertEqual((await self.login("nope", a))[0], 429)
        self.assertEqual((await self.login("nope", b))[0], 401)  # loopback peer: keyed by XFF
        mk = lambda ip, xff: type("R", (), {"peer": (ip, 1), "headers": {"x-forwarded-for": xff}})()
        self.assertEqual(self.auth._ip(mk("10.77.0.5", "203.0.113.9")), "10.77.0.5")  # spoofable peer: ignored
        self.assertEqual(self.auth._ip(mk("127.0.0.1", "203.0.113.1, 203.0.113.9")), "203.0.113.9")
        # IPv6 loopback is the same proxy: client_ip and via_serve agree on it
        from jbweb.auth import client_ip, via_serve
        for ip in ("127.0.0.1", "::1"):
            self.assertEqual((client_ip(mk(ip, "100.64.0.9")), via_serve(mk(ip, "100.64.0.9"))), ("100.64.0.9", True), ip)
        self.assertEqual((client_ip(mk("10.77.0.5", "100.64.0.9")), via_serve(mk("10.77.0.5", "100.64.0.9"))), ("10.77.0.5", False))

    async def test_scrypt_one_at_a_time_and_queue_capped(self):
        # C1: each scrypt holds 16 MB; parallel logins from many addresses must not run them side by side
        gate, running, peak = threading.Event(), [], []

        def slow(pw, stored):
            running.append(1)
            peak.append(len(running))
            gate.wait(10)
            running.pop()
            return False
        with mock.patch.object(authmod, "check_pw", slow):
            # queued requests wait for the gate: a long read timeout so load can't flake this
            tasks = [asyncio.create_task(raw(self.port, post("/api/login", {"password": "nope"}, "X-Forwarded-For: 9.9.9.%d\r\n" % i),
                                             timeout=30)) for i in range(7)]
            from tests.util import until
            await until(lambda: sum(t.done() for t in tasks) == 2)  # 1 running + 4 queued; the other 2 at once
            self.assertEqual(sorted(t.result()[0] for t in tasks if t.done()), [429, 429])
            gate.set()
            sts = [(await t)[0] for t in tasks]
        self.assertEqual(sorted(sts), [401] * 5 + [429] * 2)
        self.assertEqual(max(peak), 1)
        self.assertEqual((await self.login())[0], 200)  # the queue drained

    async def test_no_header_login(self):
        for h in ("Tailscale-User-Login: me@example.com\r\n", "X-Forwarded-User: root\r\n"):
            self.assertEqual((await raw(self.port, get("/api/session", h)))[0], 401)
            self.assertEqual((await raw(self.port, post("/api/logout", {}, h)))[0], 401)

    async def test_bad_password_shapes(self):
        calls = []
        orig = authmod.check_pw
        authmod.check_pw = lambda *a: calls.append(a) or orig(*a)
        try:
            for body in ({"password": "x" * 129}, {"password": "é" * 65}, {"password": 5}, {"password": None},
                         {}, [1], b"not json"):
                st, _, _ = await raw(self.port, post("/api/login", body))
                self.assertEqual(st, 400, body)
                self.clock.t += 61
            self.assertEqual(calls, [])
            self.assertEqual((await self.login("x" * 128))[0], 401)  # at the limit: checked
            self.assertEqual(len(calls), 1)
        finally:
            authmod.check_pw = orig

    async def test_host_check(self):
        for host in ("127.0.0.1:8780", "localhost", "10.77.0.1:8780", "box.tail1234.ts.net", "LOCALHOST:1"):
            self.assertEqual((await raw(self.port, post("/api/login", {"password": PW}, host=host)))[0], 200, host)
        for host in ("evil.example.com", "evil.com:8780", "127.0.0.1.evil.com", "ts.net.evil.com", ""):
            self.assertEqual((await raw(self.port, post("/api/login", {"password": PW}, host=host)))[0], 421, host)
            self.assertEqual((await raw(self.port, get("/api/status", host=host)))[0], 421, host)
        self.assertEqual((await raw(self.port, get("/api/ping", host="evil.com")))[0], 200)  # public route
        self.assertEqual((await raw(self.port, get("/", host="evil.com")))[0], 200)

    async def test_session_expiry_sliding_and_logout(self):
        ck, csrf = await self.session()
        c = "Cookie: %s\r\n" % ck
        self.clock.t += 11 * 3600
        self.assertEqual((await raw(self.port, get("/api/session", c)))[0], 200)  # slides
        self.clock.t += 11 * 3600
        self.assertEqual((await raw(self.port, get("/api/session", c)))[0], 200)
        self.clock.t += 12 * 3600 + 1
        self.assertEqual((await raw(self.port, get("/api/session", c)))[0], 401)
        ck, csrf = await self.session()
        h = "Cookie: %s\r\nX-JBW-CSRF: %s\r\n" % (ck, csrf)
        st, hd, _ = await raw(self.port, post("/api/logout", {}, h))
        self.assertEqual(st, 200)
        self.assertIn("Max-Age=0", hd["set-cookie"])
        self.assertEqual((await raw(self.port, get("/api/session", "Cookie: %s\r\n" % ck)))[0], 401)
        self.assertIsNone(self.store.sessions().get(ck.split("=")[1], self.clock()))

    async def test_csrf(self):
        ck, csrf = await self.session()
        c = "Cookie: %s\r\n" % ck
        self.assertEqual((await raw(self.port, post("/api/logout", {}, c)))[0], 403)
        self.assertEqual((await raw(self.port, post("/api/logout", {}, c + "X-JBW-CSRF: wrong\r\n")))[0], 403)
        self.assertEqual((await raw(self.port, post("/api/logout", {}, c + "X-JBW-CSRF: %s\r\n" % csrf)))[0], 200)

    async def test_reauth(self):
        ck, csrf = await self.session()
        h = "Cookie: %s\r\nX-JBW-CSRF: %s\r\n" % (ck, csrf)
        req = Request("POST", "/", "", "HTTP/1.1", {"cookie": ck}, ("127.0.0.1", 1))
        req.session = self.auth.authenticate(req)
        self.assertFalse(self.auth.is_elevated(req))
        self.assertEqual((await raw(self.port, post("/api/reauth", {"password": "bad"}, h)))[0], 401)
        self.assertEqual((await raw(self.port, post("/api/reauth", {"password": "x" * 200}, h)))[0], 400)
        self.assertEqual((await raw(self.port, post("/api/reauth", {"password": PW}, h)))[0], 200)
        self.assertTrue(self.auth.is_elevated(req))
        self.clock.t += 301
        self.assertFalse(self.auth.is_elevated(req))
        self.assertNotIn(req.session["token"], self.auth.elevated)  # pruned on lookup

    async def test_change_password(self):
        ck, csrf = await self.session()
        other, _ = await self.session()
        h = "Cookie: %s\r\nX-JBW-CSRF: %s\r\n" % (ck, csrf)
        new = "new horse battery"
        st, _, body = await raw(self.port, post("/api/password", {"current": PW, "new": new}, h))
        self.assertEqual((st, json.loads(body)), (200, {"ok": True}))
        self.assertEqual((await raw(self.port, get("/api/session", "Cookie: %s\r\n" % ck)))[0], 200)  # caller stays
        self.assertEqual((await raw(self.port, get("/api/session", "Cookie: %s\r\n" % other)))[0], 401)
        self.assertEqual((await self.login(PW))[0], 401)
        self.assertEqual((await self.login(new))[0], 200)
        self.assertIs(self.store.get("pw_shown"), True)
        self.assertIsNone(self.auth.pending)

    async def test_change_password_refused(self):
        ck, csrf = await self.session()
        h = "Cookie: %s\r\nX-JBW-CSRF: %s\r\n" % (ck, csrf)
        st, _, body = await raw(self.port, post("/api/password", {"current": "wrong one", "new": "whatever123"}, h))
        self.assertEqual((st, json.loads(body)["error"]), (403, "current password is wrong"))
        for new, why in (("short12", "too short"), ("x" * 129, "too long"), ("abc\ndefgh", "no control characters"),
                         (5, "new password must be text")):
            self.auth.tries.clear()  # these test the checks, not the rate limit
            st, _, body = await raw(self.port, post("/api/password", {"current": PW, "new": new}, h))
            self.assertEqual((st, json.loads(body)["error"]), (400, why), new)
        st, _, _ = await raw(self.port, post("/api/password", {"current": "x" * 200, "new": "whatever123"}, h))
        self.assertEqual(st, 400)  # over-long current: before scrypt
        st, _, _ = await raw(self.port, post("/api/password", {"current": PW, "new": "whatever123"},
                                             "Cookie: %s\r\n" % ck))
        self.assertEqual(st, 403)  # no CSRF
        st, _, _ = await raw(self.port, post("/api/password", {"current": PW, "new": "whatever123"}))
        self.assertEqual(st, 401)  # no session
        self.assertEqual((await raw(self.port, get("/api/session", "Cookie: %s\r\n" % ck)))[0], 200)
        self.assertEqual((await self.login(PW))[0], 200)  # unchanged

    async def test_change_password_rate_limited(self):
        ck, csrf = await self.session()
        h = "Cookie: %s\r\nX-JBW-CSRF: %s\r\n" % (ck, csrf)
        for _ in range(5):
            await raw(self.port, post("/api/password", {"current": "wrong one", "new": "whatever123"}, h))
        st, _, _ = await raw(self.port, post("/api/password", {"current": PW, "new": "whatever123"}, h))
        self.assertEqual(st, 429)
        st, _, _ = await raw(self.port, post("/api/reauth", {"password": PW}, h))
        self.assertEqual(st, 429)  # the same bucket as reauth

    async def test_surrogate_password_is_400(self):
        st, _, _ = await raw(self.port, post("/api/login", b'{"password": "\ud800"}'))
        self.assertEqual(st, 400)

    def test_host_follows_gateway(self):
        from jbweb.server import host_ok
        self.assertTrue(host_ok("10.88.0.1:8780", "10.88.0.1"))
        self.assertFalse(host_ok("10.77.0.1", "10.88.0.1"))
        from unittest import mock
        with mock.patch("socket.gethostname", return_value="CP0.lan"):
            for host in ("cp0.local", "CP0.local:8443", "cp0"):
                self.assertTrue(host_ok(host), host)
            self.assertTrue(host_ok("van.local:80", web_name="van"))
            for host in ("van.local", "evil.cp0.local", "cp0.local.evil.com", "cp0.lan", ".local", "local"):
                self.assertFalse(host_ok(host), host)
        self.assertTrue(host_ok("10.77.0.1"))  # fallback when status is unavailable
        self.assertTrue(host_ok("10.78.0.1:8780", "10.88.0.1"))  # the Bluetooth network's gateway (jbweb-btd's pan0)
        self.assertFalse(host_ok("10.78.0.2:8780", "10.88.0.1"))


class PwSockTest(AuthBase):
    async def ask(self, line):
        r, w = await asyncio.open_unix_connection(os.path.join(self.cfg.run, "ctl"))
        w.write(line)
        await w.drain()
        out = await asyncio.wait_for(r.read(), 3)
        w.close()
        return out.decode().strip()

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.srv = await self.auth.start_pwsock()

    async def asyncTearDown(self):
        self.srv.close()
        await super().asyncTearDown()

    async def test_mode_and_strictness(self):
        mode = stat.S_IMODE(os.stat(os.path.join(self.cfg.run, "ctl")).st_mode)
        self.assertEqual(mode, 0o660)
        for bad in (b"pw show\n", b"status\n", b"pw show-once extra\n", b"PW show-once\n", b"x" * 100 + b"\n",
                    b"pw show-once" + b" " * 60 + b"\n"):
            self.assertEqual(await self.ask(bad), "ERR", bad)
        self.assertEqual(await self.ask(b"pw show-once\n"), "OK set")

    async def test_show_once_and_regenerate(self):
        ck, csrf = await self.session()
        pw = (await self.ask(b"pw regenerate\n"))
        self.assertTrue(re.fullmatch(r"OK [%s]{12}" % authmod.ALPHABET, pw))
        pw = pw[3:]
        self.assertEqual((await raw(self.port, get("/api/session", "Cookie: %s\r\n" % ck)))[0], 401)  # sessions gone
        self.assertEqual((await self.login(PW))[0], 401)
        self.assertEqual((await self.login(pw))[0], 200)
        self.assertEqual(await self.ask(b"pw show-once\n"), "OK set")  # the regenerate reply was the showing
        pw = self.auth.generate()  # as at first run: held until shown
        self.assertEqual(await self.ask(b"pw show-once\n"), "OK " + pw)
        self.assertEqual(await self.ask(b"pw show-once\n"), "OK set")

    async def test_set(self):
        self.auth.generate()  # a pending first-run password is dropped by a set
        write_password(self.cfg.password_path, hash_pw(PW))
        ck, _ = await self.session()
        self.assertEqual(await self.ask(b"pw set Kp7m.Xw4/q=Rt9z\n"), "OK set")
        self.assertEqual((await raw(self.port, get("/api/session", "Cookie: %s\r\n" % ck)))[0], 401)  # sessions gone
        self.assertEqual((await self.login(PW))[0], 401)
        self.assertEqual((await self.login("Kp7m.Xw4/q=Rt9z"))[0], 200)
        self.assertIsNone(self.auth.pending)
        self.assertIs(self.store.get("pw_shown"), True)
        self.assertEqual(await self.ask(b"pw show-once\n"), "OK set")

    async def test_set_refused(self):
        ck, _ = await self.session()
        for bad in (b"pw set short12\n", b"pw set " + b"x" * 129 + b"\n", b"pw set abc\tdefgh\n",
                    b"pw set abcd\x7fefgh\n", b"pw set\n", b"pw set \n"):
            self.assertTrue((await self.ask(bad)).startswith("ERR"), bad)
        self.assertEqual(await self.ask(b"pw set short12\n"), "ERR too short")
        self.assertEqual(await self.ask(b"pw set " + b"x" * 129 + b"\n"), "ERR too long")
        self.assertEqual(await self.ask(b"pw set abc\tdefgh\n"), "ERR no control characters")
        self.assertEqual((await self.login(PW))[0], 200)  # unchanged
        self.assertEqual((await raw(self.port, get("/api/session", "Cookie: %s\r\n" % ck)))[0], 200)
        self.assertEqual(await self.ask(b"pw set " + b"y" * 128 + b"\n"), "OK set")  # the longest fits the line
        self.assertEqual((await self.login("y" * 128))[0], 200)

    async def test_regenerate_counts_as_shown(self):
        await self.ask(b"pw regenerate\n")
        self.assertEqual(await self.ask(b"pw show-once\n"), "OK set")

    async def test_show_once_stale_after_external_passwd(self):
        await self.ask(b"pw regenerate\n")
        self.store.set("pw_shown", False)
        self.auth.pending = "Abcd2345wxyz"
        write_password(self.cfg.password_path, hash_pw("changed by passwd"))
        self.assertEqual(await self.ask(b"pw show-once\n"), "OK set")

    async def test_concurrent_regenerate_consistent(self):
        ts = [threading.Thread(target=self.auth.handle, args=("pw regenerate",)) for _ in range(6)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        with open(self.cfg.password_path) as f:
            self.assertTrue(check_pw(self.auth.pending or "", f.read()) or self.auth.pending is None)

    async def test_socket_group_chown_even_when_not_root(self):
        self.srv.close()
        calls = []
        with mock.patch("os.geteuid", return_value=1000),                 mock.patch("grp.getgrnam", return_value=mock.Mock(gr_gid=4242)),                 mock.patch("os.chown", side_effect=lambda *a: calls.append(a)):
            self.srv = await self.auth.start_pwsock()
        self.assertEqual([c[1:] for c in calls], [(-1, 4242)])
        self.srv.close()
        with mock.patch("grp.getgrnam", return_value=mock.Mock(gr_gid=4242)),                 mock.patch("os.chown", side_effect=PermissionError):
            self.srv = await self.auth.start_pwsock()  # logged, not raised

    async def test_restart_before_shown(self):
        pw = (await self.ask(b"pw regenerate\n"))[3:]
        self.auth.pending = pw  # (as a first-run generate would leave it)
        self.store.set("pw_shown", False)
        self.srv.close()
        self.auth.pending = None  # a restart: the plaintext is memory only
        self.srv = await self.auth.start_pwsock()
        self.assertEqual(await self.ask(b"pw show-once\n"), "OK set")
        self.assertEqual((await self.login(pw))[0], 200)  # the password itself still works


class FirstRunTest(unittest.IsolatedAsyncioTestCase):
    async def test_first_run_generates_password(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Config(d, d, d, os.path.join(d, "jb"), port=0)
            store = Store(cfg.db_path)
            app = App(store, Ctl(cfg.jumpbox_ctl, timeout=0.5), None, STATIC, cfg)
            a = Auth(app, store, cfg)
            srv = await a.start_pwsock()
            await app.start()
            r, w = await asyncio.open_unix_connection(os.path.join(d, "ctl"))
            w.write(b"pw show-once\n")
            out = (await r.read()).decode().strip()
            w.close()
            self.assertRegex(out, "^OK [%s]{12}$" % authmod.ALPHABET)
            st, _, _ = await raw(app.port, post("/api/login", {"password": out[3:]}))
            self.assertEqual(st, 200)
            srv.close()
            await app.close()
            store.close() if hasattr(store, "close") else None


class PasswdCliTest(unittest.TestCase):
    def test_passwd_clears_sessions_and_marks_shown(self):
        from jbweb.__main__ import main
        with tempfile.TemporaryDirectory() as d:
            st = Store(os.path.join(d, "jbweb.db"))
            st.sessions().put("tok", "c", 2e9)
            st.set("pw_shown", False)
            with mock.patch("getpass.getpass", return_value="new password 1"):
                main(["--state", d, "--etc", d, "--run", d, "passwd"])
            self.assertIsNone(st.sessions().get("tok", 1))
            self.assertIs(st.get("pw_shown"), True)
            with open(os.path.join(d, "password")) as f:
                self.assertTrue(check_pw("new password 1", f.read()))


    def test_passwd_chowns_db_files_when_root(self):
        from jbweb.__main__ import main
        with tempfile.TemporaryDirectory() as d:
            Store(os.path.join(d, "jbweb.db"))
            with mock.patch("getpass.getpass", return_value="new password 1"),                     mock.patch("os.geteuid", return_value=0),                     mock.patch("os.fchown"),                     mock.patch("pwd.getpwnam", return_value=mock.Mock(pw_uid=77, pw_gid=78)),                     mock.patch("os.chown") as ch:
                main(["--state", d, "--etc", d, "--run", d, "passwd"])
            files = {os.path.basename(c[0][0]) for c in ch.call_args_list}
            self.assertIn("jbweb.db", files)
            self.assertTrue(all(c[0][1:] == (77, 78) for c in ch.call_args_list))


class SetupSignInTest(AuthBase):
    """The Connect wizard's /setup?t= sign-in makes the same session /api/login does."""

    async def test_setup_session_works_like_a_login_session(self):
        from jbweb.modules import KNOWN, Modules
        mods = Modules(self.app, known={"setup": KNOWN["setup"][:2]})
        mods.load()
        try:
            t = self.auth.handle("setup token")[3:]
            st, h, _ = await raw(self.port, get("/setup?t=" + t))
            self.assertEqual(st, 303)
            cookie = h["set-cookie"]
            _, c2, _ = await self.login()
            self.assertEqual([p.strip() for p in cookie.split(";")[1:]], [p.strip() for p in c2.split(";")[1:]])   # same attributes
            ck = cookie.split(";")[0]
            st, _, body = await raw(self.port, get("/api/session", "Cookie: %s\r\n" % ck))
            self.assertEqual(st, 200)
            csrf = json.loads(body)["csrf"]
            st, _, _ = await raw(self.port, post("/api/logout", {}, "Cookie: %s\r\nX-JBW-CSRF: %s\r\n" % (ck, csrf)))
            self.assertEqual(st, 200)
            self.assertEqual((await raw(self.port, get("/api/session", "Cookie: %s\r\n" % ck)))[0], 401)
        finally:
            mods.close()


if __name__ == "__main__":
    unittest.main()
