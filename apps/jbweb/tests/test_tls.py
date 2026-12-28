import asyncio
import json
import os
import ssl
import stat
import subprocess
import sys
import tempfile
import unittest
import warnings

from jbweb import tls
from jbweb.auth import Auth, hash_pw
from jbweb.config import Config, write_password
from jbweb.ctl import Ctl
from jbweb.server import App
from jbweb.store import Store
from tests.test_ctl import Fake
from tests.test_server import STATIC, raw

REAL = os.access(tls.OPENSSL, os.X_OK)
DAY = 86400

# argv logged as JSON lines; writes PEM-looking files; exits 1 when a "fail" file sits next to it
FAKE = r"""#!%s
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
a = sys.argv[1:]
with open(os.path.join(here, "log"), "a") as f:
    f.write(json.dumps(a) + "\n")
if os.path.exists(os.path.join(here, "fail")):
    sys.exit(1)
with open(a[a.index("-keyout") + 1], "w") as f:
    f.write("-----BEGIN PRIVATE KEY-----\nx\n-----END PRIVATE KEY-----\n")
with open(a[a.index("-out") + 1], "w") as f:
    f.write("-----BEGIN CERTIFICATE-----\nx\n-----END CERTIFICATE-----\n")
"""


class EnsureTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.etc = os.path.join(self.d.name, "etc")
        os.mkdir(self.etc)
        bin_ = os.path.join(self.d.name, "bin")
        os.mkdir(bin_)
        self.openssl = os.path.join(bin_, "openssl")
        with open(self.openssl, "w") as f:
            f.write(FAKE % sys.executable)
        os.chmod(self.openssl, 0o755)
        self.log = os.path.join(bin_, "log")
        self.t = 1_000_000_000.0

    def ensure(self, gw="10.77.0.1"):
        return tls.ensure(self.etc, gw, "cp0", self.openssl, lambda: self.t)

    def calls(self):
        try:
            with open(self.log) as f:
                return [json.loads(ln) for ln in f]
        except FileNotFoundError:
            return []

    def test_first_run_makes_key_and_cert(self):
        crt, key = self.ensure()
        self.assertEqual((crt, key), (os.path.join(self.etc, "tls.crt"), os.path.join(self.etc, "tls.key")))
        (a,) = self.calls()
        for want in (["-days", "825"], ["-subj", "/CN=JumpBox cp0"], ["-newkey", "ec"],
                     ["-pkeyopt", "ec_paramgen_curve:P-256"],
                     ["-addext", "basicConstraints=critical,CA:TRUE"],
                     ["-addext", "keyUsage=critical,digitalSignature,keyCertSign"],
                     ["-addext", "extendedKeyUsage=serverAuth"],
                     ["-addext", "subjectAltName=IP:10.77.0.1,IP:127.0.0.1,DNS:cp0,DNS:cp0.local"],
                     ["-addext", "nameConstraints=critical,permitted;IP:10.77.0.1/255.255.255.255,"
                                 "permitted;IP:127.0.0.1/255.255.255.255,permitted;DNS:cp0,permitted;DNS:cp0.local"]):
            self.assertTrue(any(a[i:i + 2] == want for i in range(len(a))), want)
        self.assertEqual(stat.S_IMODE(os.stat(key).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(crt).st_mode), 0o644)
        self.assertEqual(sorted(os.listdir(self.etc)), ["tls.crt", "tls.json", "tls.key"])  # no temp files left

    def test_kept_while_good(self):
        self.ensure()
        self.t += 700 * DAY
        self.ensure()
        self.ensure(None)  # hotspot down: the current gateway stays
        self.assertEqual(len(self.calls()), 1)

    def test_renewed_under_30_days(self):
        self.ensure()
        self.t += 796 * DAY
        self.ensure()
        self.assertEqual(len(self.calls()), 2)

    def test_renewed_when_gateway_moves(self):
        self.ensure()
        self.ensure("10.88.0.1")
        self.assertIn("subjectAltName=IP:10.88.0.1,IP:127.0.0.1,DNS:cp0,DNS:cp0.local", self.calls()[1])
        self.ensure(None)
        self.assertEqual(len(self.calls()), 2)

    def test_default_gateway_without_a_cert(self):
        self.ensure(None)
        self.assertIn("subjectAltName=IP:10.77.0.1,IP:127.0.0.1,DNS:cp0,DNS:cp0.local", self.calls()[0])

    def test_renewed_when_missing_or_broken(self):
        crt, key = self.ensure()
        os.unlink(crt)
        self.ensure()
        with open(key, "w") as f:
            f.write("junk")
        self.ensure()
        os.unlink(os.path.join(self.etc, "tls.json"))
        self.ensure()
        self.assertEqual(len(self.calls()), 4)

    def test_renewed_when_made_by_an_older_jbweb(self):  # e.g. before name constraints
        self.ensure()
        meta = os.path.join(self.etc, "tls.json")
        with open(meta) as f:
            m = json.load(f)
        del m["v"]
        with open(meta, "w") as f:
            json.dump(m, f)
        self.ensure()
        self.assertEqual(len(self.calls()), 2)

    def test_openssl_failure_keeps_old_files(self):
        crt, key = self.ensure()
        with open(crt) as f:
            old = f.read()
        open(os.path.join(os.path.dirname(self.openssl), "fail"), "w").close()
        with self.assertRaises(subprocess.CalledProcessError):
            self.ensure("10.88.0.1")
        with open(crt) as f:
            self.assertEqual(f.read(), old)
        self.assertEqual(sorted(os.listdir(self.etc)), ["tls.crt", "tls.json", "tls.key"])

    @unittest.skipUnless(REAL, "needs /usr/bin/openssl")
    def test_real_openssl(self):
        crt, key = tls.ensure(self.etc, "10.77.0.1", "cp0")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(crt, key)
        txt = subprocess.run([tls.OPENSSL, "x509", "-in", crt, "-noout", "-text"],
                             capture_output=True, text=True, check=True).stdout
        for want in ("CA:TRUE", "Digital Signature, Certificate Sign", "TLS Web Server Authentication",
                     "IP Address:10.77.0.1, IP Address:127.0.0.1, DNS:cp0, DNS:cp0.local", "CN = JumpBox cp0",
                     "prime256v1", "Name Constraints: critical"):
            self.assertIn(want, txt)

        def verify(*args):
            return subprocess.run([tls.OPENSSL, "verify", "-x509_strict", "-purpose", "sslserver", "-CAfile", crt]
                                  + list(args), capture_output=True, text=True).returncode

        self.assertEqual(verify("-verify_ip", "10.77.0.1", crt), 0)  # the cert is its own leaf
        # a cert for another name signed with the same key: refused under the constraints
        other = os.path.join(self.d.name, "other")
        subprocess.run([tls.OPENSSL, "req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-noenc",
                        "-keyout", other + ".key", "-out", other + ".csr", "-subj", "/CN=evil.example.com"],
                       capture_output=True, check=True)
        with open(other + ".ext", "w") as f:
            f.write("subjectAltName=DNS:evil.example.com\nextendedKeyUsage=serverAuth\n")
        subprocess.run([tls.OPENSSL, "x509", "-req", "-in", other + ".csr", "-CA", crt, "-CAkey", key,
                        "-CAcreateserial", "-days", "30", "-out", other + ".pem", "-extfile", other + ".ext"],
                       capture_output=True, check=True)
        self.assertNotEqual(verify("-verify_hostname", "evil.example.com", other + ".pem"), 0)


def https_ctx(crt):
    c = ssl.create_default_context(cafile=crt)  # verifies the chain and the IP:127.0.0.1 SAN
    return c


async def raw_tls(port, data, crt, timeout=3.0):
    r, w = await asyncio.open_connection("127.0.0.1", port, ssl=https_ctx(crt), server_hostname="127.0.0.1")
    w.write(data)
    await w.drain()
    buf = await asyncio.wait_for(r.read(), timeout)
    w.close()
    head, _, body = buf.partition(b"\r\n\r\n")
    lines = head.decode().split("\r\n")
    hdrs = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
    return int(lines[0].split()[1]), hdrs, body


@unittest.skipUnless(REAL, "needs /usr/bin/openssl")
class ServerTLSTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.cfg = Config(self.d.name, self.d.name, self.d.name, os.path.join(self.d.name, "jb"), port=0, tls_port=0)
        self.store = Store(self.cfg.db_path)
        self.app = App(self.store, Ctl(self.cfg.jumpbox_ctl, timeout=0.5), None, STATIC, self.cfg)
        Auth(self.app, self.store, self.cfg)
        write_password(self.cfg.password_path, hash_pw("correct horse"))
        await self.app.start()
        self.crt = os.path.join(self.d.name, "tls.crt")

    async def asyncTearDown(self):
        await self.app.close()
        self.d.cleanup()

    async def test_get_and_secure_cookie_over_tls(self):
        self.assertNotEqual(self.app.tls_port, 0)
        get = b"GET /api/ping HTTP/1.1\r\nHost: 127.0.0.1:8443\r\nConnection: close\r\n\r\n"
        st, _, body = await raw_tls(self.app.tls_port, get, self.crt)
        self.assertEqual((st, json.loads(body)["ok"]), (200, True))
        body = b'{"password":"correct horse"}'
        login = (b"POST /api/login HTTP/1.1\r\nHost: 10.77.0.1:8443\r\nConnection: close\r\n"
                 b"Content-Length: %d\r\n\r\n" % len(body)) + body
        st, h, _ = await raw_tls(self.app.tls_port, login, self.crt)
        self.assertEqual(st, 200)
        self.assertIn("; Secure", h["set-cookie"])
        st, h, _ = await raw(self.app.port, login)  # plain http: no Secure
        self.assertEqual(st, 200)
        self.assertNotIn("Secure", h["set-cookie"])
        # the Host check still applies over TLS
        evil = login.replace(b"10.77.0.1:8443", b"evil.example.com:8443")
        self.assertEqual((await raw_tls(self.app.tls_port, evil, self.crt))[0], 421)

    async def test_https_and_http_sessions_side_by_side(self):
        """Cookies ignore the port: the https login must not shadow the http one (a Secure jbw_s would)."""
        body = b'{"password":"correct horse"}'
        login = (b"POST /api/login HTTP/1.1\r\nHost: 10.77.0.1\r\nConnection: close\r\n"
                 b"Content-Length: %d\r\n\r\n" % len(body)) + body
        _, h, b = await raw_tls(self.app.tls_port, login, self.crt)
        st_ck, st_csrf = h["set-cookie"].split(";")[0], json.loads(b)["csrf"]
        self.assertTrue(st_ck.startswith("jbw_st="))
        self.assertIn("; Secure", h["set-cookie"])
        _, h, b = await raw(self.app.port, login)
        s_ck, s_csrf = h["set-cookie"].split(";")[0], json.loads(b)["csrf"]
        self.assertTrue(s_ck.startswith("jbw_s="))
        self.assertNotIn("Secure", h["set-cookie"])

        def req(method, path, cookies, csrf=""):
            return ("%s %s HTTP/1.1\r\nHost: 10.77.0.1\r\nConnection: close\r\nCookie: %s\r\n"
                    "X-JBW-CSRF: %s\r\nContent-Length: 0\r\n\r\n" % (method, path, cookies, csrf)).encode()

        both = "%s; %s" % (s_ck, st_ck)  # an https request carries both, http only the plain one
        st, _, b = await raw_tls(self.app.tls_port, req("GET", "/api/session", both), self.crt)
        self.assertEqual((st, json.loads(b)["csrf"]), (200, st_csrf))
        st, _, b = await raw(self.app.port, req("GET", "/api/session", s_ck))
        self.assertEqual((st, json.loads(b)["csrf"]), (200, s_csrf))
        # the plain cookie alone does not log in over https
        self.assertEqual((await raw_tls(self.app.tls_port, req("GET", "/api/session", s_ck), self.crt))[0], 401)
        # logout over https clears jbw_st only; the http session lives on
        st, h, _ = await raw_tls(self.app.tls_port, req("POST", "/api/logout", both, st_csrf), self.crt)
        self.assertEqual(st, 200)
        self.assertTrue(h["set-cookie"].startswith("jbw_st=; Max-Age=0;"))
        self.assertIn("; Secure", h["set-cookie"])
        self.assertEqual((await raw_tls(self.app.tls_port, req("GET", "/api/session", both), self.crt))[0], 401)
        self.assertEqual((await raw(self.app.port, req("GET", "/api/session", s_ck)))[0], 200)

    async def test_tls_1_1_refused(self):
        c = https_ctx(self.crt)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            c.minimum_version = c.maximum_version = ssl.TLSVersion.TLSv1_1
        with self.assertRaises((ssl.SSLError, ConnectionError)):
            await asyncio.open_connection("127.0.0.1", self.app.tls_port, ssl=c, server_hostname="127.0.0.1")

    async def test_cert_download_without_login(self):
        get = b"GET /api/tls/cert HTTP/1.1\r\nHost: 10.77.0.1:8780\r\nConnection: close\r\n\r\n"
        st, h, body = await raw(self.app.port, get)
        self.assertEqual(st, 200)
        self.assertEqual(h["content-type"], "application/x-x509-ca-cert")
        self.assertRegex(h["content-disposition"], r'^attachment; filename="jumpbox-[A-Za-z0-9-]+\.crt"$')
        with open(self.crt, "rb") as f:
            self.assertEqual(body, f.read())

    async def test_binds_follow_the_hotspot(self):
        state = {"ap": 1, "sub": "127.0.1.0/24", "name": "-"}

        def reply(req):
            if req.startswith(b"status"):
                return ("OK ap=%d routing=0 err=-\n" % state["ap"]).encode()
            if req == b"get subnet\n":
                return ("OK %s\n" % state["sub"]).encode()
            if req == b"get web_name\n":
                return ("OK %s\n" % state["name"]).encode()
            return b"ERR ?\n"

        Fake(self.cfg.jumpbox_ctl, reply)
        await self.app.check_binds()
        self.assertEqual(set(self.app.tls_servers), {"127.0.0.1", "127.0.1.1"})
        with open(os.path.join(self.d.name, "tls.json")) as f:
            self.assertIn("IP:127.0.1.1,", json.load(f)["san"])  # the cert names the new gateway
        r, w = await asyncio.open_connection("127.0.1.1", self.app.tls_port, ssl=https_ctx(self.crt),
                                             server_hostname="127.0.1.1")
        w.close()
        state["name"] = "van"
        await self.app.check_binds()
        with open(os.path.join(self.d.name, "tls.json")) as f:
            self.assertIn("IP:127.0.1.1,IP:127.0.0.1,DNS:van,DNS:van.local", json.load(f)["san"])   # and the new name
        state["ap"] = 0
        await self.app.check_binds()
        self.assertEqual(set(self.app.tls_servers), {"127.0.0.1"})


class NoCertTest(unittest.IsolatedAsyncioTestCase):
    async def test_http_only_when_the_cert_fails(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Config(d, os.path.join(d, "missing"), d, os.path.join(d, "jb"), port=0, tls_port=0)
            app = App(None, Ctl(cfg.jumpbox_ctl, timeout=0.5), None, STATIC, cfg)
            with self.assertLogs("jbweb", "WARNING"):
                await app.start()
            try:
                self.assertEqual((app.tls, app.tls_servers), (None, {}))
                st, _, _ = await raw(app.port, b"GET /api/ping HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
                self.assertEqual(st, 200)
                st, _, _ = await raw(app.port, b"GET /api/tls/cert HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
                self.assertEqual(st, 404)
            finally:
                await app.close()


if __name__ == "__main__":
    unittest.main()
