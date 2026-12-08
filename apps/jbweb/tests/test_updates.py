"""updates: the GitHub release client (versions, SHA256SUMS, releases, downloads, errors, offers)."""
import email.message
import http.server
import io
import json
import shutil
import subprocess
import threading
import time
import unittest
import urllib.error

from jbweb import updates
from jbweb.updates import GitHub, UpdateError, debver_cmp, installed, parse_sums, plan

TOK = "test-tok-1"         # an obvious fake, short: never shaped like a real token
API = "https://api.github.com"
H64 = "ab" * 32
H64B = "cd" * 32


# ---------------------------------------------------------------------------------------------------- versions

VERSIONS = [  # (a, b, expected sign)
    ("1.0", "1.0", 0), ("1.0", "1.1", -1), ("1.10", "1.9", 1), ("1.0~rc1", "1.0", -1), ("1.0~~", "1.0~", -1),
    ("1.0", "1.0+b1", -1), ("1.0-1", "1.0-2", -1), ("1:0.1", "2.0", 1), ("0:1.0", "1.0", 0), ("1.0-1", "1.0", 1),
    ("1.0a", "1.0", 1), ("1.0a", "1.0+", -1), ("2.0", "10.0", -1), ("0.20.1", "0.20.0", 1), ("0.9.0", "0.10.0", -1),
    ("1.0.0", "1.0", 1), ("1.0-1~bpo1", "1.0-1", -1), ("1.001", "1.1", 0), ("1.0-0", "1.0", 0), ("1.0+a", "1.0+b", -1),
    ("1.2.3-4.5", "1.2.3-4.10", -1), ("2:1.0", "1:9.9", 1), ("1.0~", "1.0", -1), ("1.0.", "1.0", 1),
]


class DebverTest(unittest.TestCase):
    def test_order(self):
        for a, b, want in VERSIONS:
            self.assertEqual(debver_cmp(a, b), want, (a, b))
            self.assertEqual(debver_cmp(b, a), -want, (b, a))

    @unittest.skipUnless(shutil.which("dpkg"), "no dpkg")
    def test_matches_dpkg(self):
        for a, b, _ in VERSIONS:
            for op, sign in (("lt", -1), ("eq", 0), ("gt", 1)):
                r = subprocess.run(["dpkg", "--compare-versions", a, op, b]).returncode
                self.assertEqual(r == 0, debver_cmp(a, b) == sign, (a, op, b))


class SumsTest(unittest.TestCase):
    def test_parse(self):
        text = ("%s  jbweb_0.10.0_all.deb\n%s *jumpbox_0.4.0_arm64.deb\r\n"
                "garbage line\n%s  short\n\n# comment\n%s  ../x.deb\n%s  sub/dir.deb\n" % (H64, H64B.upper(), "ab" * 10, H64, H64))
        self.assertEqual(parse_sums(text), {"jbweb_0.10.0_all.deb": H64, "jumpbox_0.4.0_arm64.deb": H64B})
        self.assertEqual(parse_sums(""), {})


# ---------------------------------------------------------------------------------------------------- fake opener

class Resp(io.BytesIO):
    def __init__(self, body=b"", status=200, headers=None, url=""):
        super().__init__(body)
        self.status, self.url = status, url
        self.headers = email.message.Message()
        for k, v in (headers or {}).items():
            self.headers[k] = v

    def getcode(self):
        return self.status


def http_error(url, code, headers=None):
    h = email.message.Message()
    for k, v in (headers or {}).items():
        h[k] = v
    return urllib.error.HTTPError(url, code, "nope", h, io.BytesIO(b'{"message":"x"}'))


class FakeOpener:
    """routes: {url: Resp | Exception | callable(req) -> either}; remembers each request."""
    def __init__(self, routes):
        self.routes, self.reqs = routes, []

    def open(self, req, timeout=None):
        self.reqs.append((req, timeout))
        r = self.routes.get(req.full_url)
        if callable(r) and not isinstance(r, (Resp, Exception)):
            r = r(req)
        if r is None:
            raise http_error(req.full_url, 404)
        if isinstance(r, Exception):
            raise r
        return r


def rel(tag, assets=(), draft=False, pre=False, body="", repo="o/r"):
    return {"tag_name": tag, "name": tag, "body": body, "draft": draft, "prerelease": pre,
            "assets": [{"name": n, "id": i, "url": "%s/repos/%s/releases/assets/%d" % (API, repo, i),
                        "browser_download_url": "https://github.com/%s/releases/download/%s/%s" % (repo, tag, n)}
                       for i, n in enumerate(assets, 1)]}


def rurl(repo):
    return "%s/repos/%s/releases?per_page=50" % (API, repo)


def hdr(req, name):
    """A request header, wherever urllib keeps it."""
    for k, v in list(req.header_items()):
        if k.lower() == name.lower():
            return v
    return None


class ReleasesTest(unittest.TestCase):
    def test_releases_json(self):
        data = [rel("jbweb-v0.10.0", ["jbweb_0.10.0_all.deb", "SHA256SUMS"], body="Updates.\nmore"),
                rel("jbweb-v0.11.0", ["x"], draft=True), rel("jbweb-v0.12.0~rc1", ["x"], pre=True)]
        op = FakeOpener({rurl("o/r"): Resp(json.dumps(data).encode())})
        out = GitHub(opener=op).releases("o/r")
        self.assertEqual(len(out), 1)
        r = out[0]
        self.assertEqual((r["tag"], r["name"], r["body"]), ("jbweb-v0.10.0", "jbweb-v0.10.0", "Updates.\nmore"))
        self.assertEqual(r["assets"]["jbweb_0.10.0_all.deb"],
                         {"download": "https://github.com/o/r/releases/download/jbweb-v0.10.0/jbweb_0.10.0_all.deb",
                          "api": API + "/repos/o/r/releases/assets/1"})
        req, timeout = op.reqs[0]
        self.assertEqual(req.full_url, rurl("o/r"))     # one page of 50
        self.assertEqual(timeout, updates.TIMEOUT)
        self.assertIsNone(hdr(req, "Authorization"))  # anonymous without a token

    def test_bad_repo_name(self):
        for repo in ("o", "o/r/x", "../r", "o/r?x=1", "", "o/ r"):
            with self.assertRaises(ValueError):
                GitHub(opener=FakeOpener({})).releases(repo)

    def test_bad_reply(self):
        for body in (b"not json", b'{"a": 1}', b'[1, 2]'):
            op = FakeOpener({rurl("o/r"): Resp(body)})
            with self.assertRaises(UpdateError) as c:
                GitHub(opener=op).releases("o/r")
            self.assertEqual(c.exception.kind, "bad_reply", body)

    def test_odd_assets_dropped(self):
        data = [{"tag_name": "a-v1", "assets": [{"name": "../x"}, {"name": "ok.deb", "url": "http://evil.example/x",
                                                                  "browser_download_url": "ftp://x"}, "junk"]}]
        op = FakeOpener({rurl("o/r"): Resp(json.dumps(data).encode())})
        r = GitHub(opener=op).releases("o/r")[0]
        self.assertEqual(r["assets"], {"ok.deb": {"download": None, "api": None}})
        self.assertEqual((r["name"], r["body"]), ("", ""))


class TokenTest(unittest.TestCase):
    def test_token_to_api_only(self):
        op = FakeOpener({rurl("o/r"): Resp(b"[]"), "https://github.com/o/r/x": Resp(b"hi"),
                         "https://api.github.com.evil.example/x": Resp(b"hi"),
                         "http://api.github.com/x": Resp(b"hi")})
        gh = GitHub(token=TOK, opener=op)
        gh.releases("o/r")
        self.assertEqual(hdr(op.reqs[0][0], "Authorization"), "Bearer " + TOK)
        for u in ("https://github.com/o/r/x", "https://api.github.com.evil.example/x", "http://api.github.com/x"):
            gh.fetch(u, 100)
            self.assertIsNone(hdr(op.reqs[-1][0], "Authorization"), u)

    def test_token_not_redirected(self):
        """Set as an unredirected header: urllib's own redirect never copies it."""
        op = FakeOpener({rurl("o/r"): Resp(b"[]")})
        GitHub(token=TOK, opener=op).releases("o/r")
        req = op.reqs[0][0]
        self.assertNotIn("Authorization", req.headers)
        self.assertEqual(req.unredirected_hdrs.get("Authorization"), "Bearer " + TOK)

    def test_asset_accept(self):
        u = API + "/repos/o/r/releases/assets/7"
        op = FakeOpener({u: Resp(b"deb")})
        self.assertEqual(GitHub(token=TOK, opener=op).fetch(u, 100), b"deb")
        self.assertEqual(hdr(op.reqs[0][0], "Accept"), "application/octet-stream")

    def test_repr_str(self):
        gh = GitHub(token=TOK, opener=FakeOpener({}))
        for s in (repr(gh), str(gh)):
            self.assertNotIn(TOK, s)
            self.assertIn("token", s)
        self.assertNotIn("token", repr(GitHub(opener=FakeOpener({}))))


class ErrorTest(unittest.TestCase):
    def check(self, exc, kind, token=TOK):
        op = FakeOpener({rurl("o/r"): exc})
        with self.assertRaises(UpdateError) as c:
            GitHub(token=token, opener=op).releases("o/r")
        e = c.exception
        self.assertEqual(e.kind, kind)
        for s in (str(e), repr(e), repr(e.args)):
            self.assertNotIn(TOK, s)
            self.assertNotIn("per_page", s)
            self.assertNotIn("http", s)
        self.assertTrue(e.__suppress_context__ or e.__context__ is None)
        self.assertIsNone(e.__cause__)
        return e

    def test_401(self):
        self.check(http_error(rurl("o/r"), 401), "token_rejected")

    def test_rate_limited(self):
        reset = int(time.time()) + 600
        e = self.check(http_error(rurl("o/r"), 403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset)}),
                       "rate_limited")
        self.assertEqual(e.reset, reset)
        e = self.check(http_error(rurl("o/r"), 429, {"retry-after": "60"}), "rate_limited")
        self.assertAlmostEqual(e.reset, time.time() + 60, delta=5)

    def test_403_other(self):
        self.check(http_error(rurl("o/r"), 403, {"x-ratelimit-remaining": "40"}), "token_rejected")
        self.check(http_error(rurl("o/r"), 403, {"x-ratelimit-remaining": "40"}), "bad_reply", token=None)

    def test_404(self):
        self.check(http_error(rurl("o/r"), 404), "not_found")

    def test_5xx(self):
        e = self.check(http_error(rurl("o/r"), 503), "bad_reply")
        self.assertIn("503", str(e))

    def test_offline(self):
        self.check(urllib.error.URLError(OSError("Name or service not known " + rurl("o/r"))), "offline")
        self.check(TimeoutError("timed out"), "offline")
        self.check(ConnectionResetError("reset"), "offline")

    def test_cap(self):
        u = "https://github.com/o/r/releases/download/t/x.deb"
        gh = GitHub(opener=FakeOpener({u: Resp(b"x" * 101)}))
        with self.assertRaises(UpdateError) as c:
            gh.fetch(u, 100)
        self.assertEqual(c.exception.kind, "bad_reply")
        self.assertIn("100", str(c.exception))
        self.assertEqual(GitHub(opener=FakeOpener({u: Resp(b"x" * 100)})).fetch(u, 100), b"x" * 100)
        # a too-big Content-Length is refused before reading
        gh = GitHub(opener=FakeOpener({u: Resp(b"x", headers={"Content-Length": "5000"})}))
        with self.assertRaises(UpdateError):
            gh.fetch(u, 100)

    def test_truncated(self):
        u = "https://github.com/o/r/releases/download/t/x.deb"
        gh = GitHub(opener=FakeOpener({u: Resp(b"x" * 10, headers={"Content-Length": "50"})}))
        with self.assertRaises(UpdateError) as c:
            gh.fetch(u, 100)
        self.assertEqual(c.exception.kind, "offline")


class UpdateErrorTest(unittest.TestCase):
    def test_kinds(self):
        for k in ("offline", "rate_limited", "token_rejected", "not_found", "bad_reply"):
            e = UpdateError(k)
            self.assertEqual(e.kind, k)
            self.assertTrue(str(e))
        with self.assertRaises(ValueError):
            UpdateError("other")

    def test_reset_in_text(self):
        e = UpdateError("rate_limited", reset=1800000000)
        self.assertIn("2027-01-15", str(e))


# ---------------------------------------------------------------------------------------------------- local servers

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        srv = self.server
        srv.seen.append((self.headers.get("Host"), self.path, self.headers.get("Authorization"), self.headers.get("Accept")))
        if self.path.startswith("/redir"):
            self.send_response(302)
            self.send_header("Location", srv.target)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.startswith("/slow"):     # 10 bytes, one every 0.1 s: each read is quick, the whole is not
            self.send_response(200)
            self.send_header("Content-Length", "10")
            self.end_headers()
            try:
                for _ in range(10):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:          # the client gave up: expected
                pass
            return
        if self.path.startswith("/dribble-status") or self.path.startswith("/dribble-headers"):
            # a byte every 0.1 s for 4 s, in the status line or in the header lines: each read is quick, the whole is not
            slow = (b"HTTP/1.1 200 OK\r\n" if self.path.startswith("/dribble-status") else b"") + b"X-Pad: " + b"a" * 40
            fast = b"HTTP/1.1 200 OK\r\n" if self.path.startswith("/dribble-headers") else b""
            try:
                self.wfile.write(fast)
                self.wfile.flush()
                for i in range(len(slow)):
                    self.wfile.write(slow[i:i + 1])
                    self.wfile.flush()
                    time.sleep(0.1)
                self.wfile.write(b"\r\nContent-Length: 2\r\n\r\nok")
            except OSError:
                pass
            self.close_connection = True
            return
        if self.path.startswith("/hop/"):      # 0.3 s per hop, 9 hops: each quick, the chain not
            n = int(self.path[5:])
            time.sleep(0.3)
            try:
                if n < 9:
                    self.send_response(302)
                    self.send_header("Location", "/hop/%d" % (n + 1))
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"ok")
            except OSError:
                pass
            return
        if self.path.startswith("/trickle-stall"):   # a byte every 0.1 s for 1 s, then nothing for 3 s
            self.send_response(200)
            self.send_header("Content-Length", "20")
            self.end_headers()
            try:
                for _ in range(10):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                pass
            time.sleep(3)
            return
        if self.path.startswith("/stall"):    # headers, then nothing for 2 s
            self.send_response(200)
            self.send_header("Content-Length", "10")
            self.end_headers()
            self.wfile.flush()
            time.sleep(2)
            return
        body = b"payload"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def serve():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.seen, srv.target = [], None
    threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
    return srv


class RedirectTest(unittest.TestCase):
    def setUp(self):
        self.a, self.b = serve(), serve()
        self.api = "http://127.0.0.1:%d" % self.a.server_port
        self.gh = GitHub(token=TOK, api=self.api, proxies={})

    def tearDown(self):
        for s in (self.a, self.b):
            s.shutdown()
            s.server_close()

    def test_dropped_on_redirect_to_another_server(self):
        self.a.target = "http://localhost:%d/obj" % self.b.server_port
        self.assertEqual(self.gh.fetch(self.api + "/redir/repos/o/r/releases/assets/1", 100), b"payload")
        self.assertEqual(self.a.seen[0][2], "Bearer " + TOK)
        self.assertEqual(self.a.seen[0][3], "application/octet-stream")
        self.assertEqual(len(self.b.seen), 1)
        self.assertIsNone(self.b.seen[0][2])

    def test_dropped_on_redirect_to_another_hostname_same_port(self):
        self.a.target = "http://localhost:%d/obj" % self.a.server_port
        self.gh.fetch(self.api + "/redir/x", 100)
        self.assertEqual([s[2] for s in self.a.seen], ["Bearer " + TOK, None])

    def test_kept_on_redirect_within_api(self):
        self.a.target = self.api + "/moved"
        self.gh.fetch(self.api + "/redir/x", 100)
        self.assertEqual([s[2] for s in self.a.seen], ["Bearer " + TOK, "Bearer " + TOK])

    def test_https_downgrade_refused(self):
        gh = GitHub(token=TOK, api="https://127.0.0.1:1", proxies={})
        r = updates._Redirect(gh)
        import urllib.request
        req = urllib.request.Request("https://127.0.0.1:1/x")
        with self.assertRaises(urllib.error.HTTPError):
            r.redirect_request(req, io.BytesIO(), 302, "Found", {}, "http://127.0.0.1:1/y")

    def test_handler_strips_even_a_copied_header(self):
        """Belt and braces: even an Authorization urllib would copy (a plain header) is stripped off-host."""
        import urllib.request
        r = updates._Redirect(self.gh)
        req = urllib.request.Request(self.api + "/x", headers={"Authorization": "Bearer " + TOK, "Accept": "a/b"})
        new = r.redirect_request(req, io.BytesIO(), 302, "Found", {}, "http://localhost:1/obj")
        self.assertEqual([k for k, _ in new.header_items() if k.lower() == "authorization"], [])
        self.assertEqual(new.get_header("Accept"), "a/b")
        new = r.redirect_request(req, io.BytesIO(), 302, "Found", {}, self.api + "/y")
        self.assertEqual(new.unredirected_hdrs.get("Authorization"), "Bearer " + TOK)
        self.assertNotIn("Authorization", new.headers)

    def test_offline_for_real(self):
        self.a.shutdown()
        self.a.server_close()
        gh = GitHub(api=self.api, proxies={})
        with self.assertRaises(UpdateError) as c:
            gh.releases("o/r")
        self.assertEqual(c.exception.kind, "offline")
        self.a = serve()   # for tearDown


# ---------------------------------------------------------------------------------------------------- plan

def R(tag, files, sums=True, body="first line\nsecond", private=False):
    """A release as releases() gives it, with its sums loaded."""
    repo = "o/addons" if private else "o/pub"
    assets = {n: {"download": "https://github.com/%s/releases/download/%s/%s" % (repo, tag, n),
                  "api": "%s/repos/%s/releases/assets/%d" % (API, repo, i)} for i, n in enumerate(files, 1)}
    if sums is not False:
        assets["SHA256SUMS"] = {"download": "https://github.com/x/SHA256SUMS", "api": API + "/repos/x/releases/assets/99"}
    r = {"tag": tag, "name": tag, "body": body, "assets": assets}
    if sums is not None:
        r["sums"] = {n: H64 for n in files} if sums else None
    return r


class PlanTest(unittest.TestCase):
    INST = {"jbweb": ("0.9.0", "all"), "jumpbox": ("0.3.11", "arm64"), "lanprobe": ("0.2.0", "arm64")}

    def test_newest_newer_only(self):
        pub = [R("jbweb-v0.10.0", ["jbweb_0.10.0_all.deb"]), R("jbweb-v0.9.5", ["jbweb_0.9.5_all.deb"]),
               R("jbweb-v0.11.0", ["jbweb_0.11.0_all.deb"]), R("jumpbox-v0.3.11", ["jumpbox_0.3.11_arm64.deb"]),
               R("cydscreen-v0.20.1", ["cydscreen_0.20.1_arm64.deb"]), R("jbweb-private-v0.12.0", ["x"])]
        offers = plan(self.INST, pub, None, "arm64")
        self.assertEqual(len(offers), 1)    # jumpbox same version, cydscreen not installed
        o = offers[0]
        self.assertEqual({k: o[k] for k in ("pkg", "current", "new", "note", "changes")},
                         {"pkg": "jbweb", "current": "0.9.0", "new": "0.11.0", "note": None, "changes": "first line"})
        self.assertEqual(o["items"], [("jbweb", "0.11.0", "jbweb_0.11.0_all.deb",
                                       "https://github.com/o/pub/releases/download/jbweb-v0.11.0/jbweb_0.11.0_all.deb", H64)])

    def test_arch(self):
        pub = [R("jumpbox-v0.5.0", ["jumpbox_0.5.0_amd64.deb"]), R("jumpbox-v0.4.0", ["jumpbox_0.4.0_arm64.deb"]),
               R("lanprobe-v0.3.0", ["lanprobe_0.3.0_armhf.deb"])]
        offers = plan(self.INST, pub, None, "arm64")
        self.assertEqual([(o["pkg"], o["new"], o["items"][0][2]) for o in offers], [("jumpbox", "0.4.0", "jumpbox_0.4.0_arm64.deb")])

    def test_no_sums(self):
        pub = [R("jbweb-v0.10.0", ["jbweb_0.10.0_all.deb"], sums=False)]
        o = plan(self.INST, pub, None, "arm64")[0]
        self.assertEqual((o["new"], o["note"], o["items"]), ("0.10.0", "no checksums: not offered", []))
        # sums present but no line for this deb
        pub = [R("jbweb-v0.10.0", ["jbweb_0.10.0_all.deb"])]
        pub[0]["sums"] = {"other.deb": H64}
        self.assertEqual(plan(self.INST, pub, None, "arm64")[0]["note"], "no checksums: not offered")

    def test_pairing(self):
        inst = dict(self.INST, **{"jbweb-private": ("0.9.0", "all")})
        pub = [R("jbweb-v0.10.0", ["jbweb_0.10.0_all.deb"])]
        add = [R("jbweb-private-v0.10.0", ["jbweb-private_0.10.0_all.deb"], private=True),
               R("jbweb-private-v0.9.0", ["jbweb-private_0.9.0_all.deb"], private=True)]
        o = plan(inst, pub, add, "arm64")
        self.assertEqual(len(o), 1)
        self.assertIsNone(o[0]["note"])
        self.assertEqual(o[0]["items"][1], ("jbweb-private", "0.10.0", "jbweb-private_0.10.0_all.deb",
                                            API + "/repos/o/addons/releases/assets/1", H64))  # private: the API asset URL
        self.assertEqual(o[0]["items"][0][0], "jbweb")

    def test_waiting_for_addon(self):
        inst = dict(self.INST, **{"jbweb-private": ("0.9.0", "all")})
        pub = [R("jbweb-v0.10.0", ["jbweb_0.10.0_all.deb"])]
        for add in ([], [R("jbweb-private-v0.9.0", ["jbweb-private_0.9.0_all.deb"], private=True)],
                    [R("jbweb-private-v0.10.0", ["jbweb-private_0.10.0_amd64.deb"], private=True)]):
            o = plan(inst, pub, add, "arm64")[0]
            self.assertEqual((o["note"], o["items"]), ("waiting for the add-on build", []))
        add = [R("jbweb-private-v0.10.0", ["jbweb-private_0.10.0_all.deb"], sums=False, private=True)]
        self.assertEqual(plan(inst, pub, add, "arm64")[0]["note"], "no checksums: not offered")

    def test_needs_token(self):
        inst = dict(self.INST, **{"jbweb-private": ("0.9.0", "all")})
        pub = [R("jbweb-v0.10.0", ["jbweb_0.10.0_all.deb"])]
        o = plan(inst, pub, None, "arm64")[0]
        self.assertEqual((o["new"], o["note"], o["items"]), ("0.10.0", "needs the add-on token", []))

    def test_addon_alone_not_offered(self):
        inst = {"jbweb-private": ("0.9.0", "all")}
        add = [R("jbweb-private-v0.10.0", ["jbweb-private_0.10.0_all.deb"], private=True)]
        self.assertEqual(plan(inst, [], add, "arm64"), [])

    def test_sums_loaded_lazily(self):
        pub = [R("jbweb-v0.10.0", ["jbweb_0.10.0_all.deb"], sums=None), R("jbweb-v0.9.5", ["jbweb_0.9.5_all.deb"], sums=None)]
        asked = []

        def load(release, private):
            asked.append((release["tag"], private))
            return {"jbweb_0.10.0_all.deb": H64B}
        o = plan(self.INST, pub, None, "arm64", load=load)[0]
        self.assertEqual(asked, [("jbweb-v0.10.0", False)])     # only the release offered
        self.assertEqual(o["items"][0][4], H64B)
        self.assertEqual(pub[0]["sums"], {"jbweb_0.10.0_all.deb": H64B})   # cached for the install's re-plan
        plan(self.INST, pub, None, "arm64", load=load)
        self.assertEqual(len(asked), 1)

    def test_bad_version_in_tag_ignored(self):
        pub = [R("jbweb-v../x", ["jbweb_../x_all.deb"]), R("jbweb-vabc", ["jbweb_abc_all.deb"])]
        self.assertEqual(plan(self.INST, pub, None, "arm64"), [])


class SumsFetchTest(unittest.TestCase):
    def test_sums_public_and_private(self):
        text = ("%s  a.deb\n" % H64).encode()
        op = FakeOpener({"https://github.com/x/SHA256SUMS": Resp(text), API + "/repos/x/releases/assets/99": Resp(text)})
        gh = GitHub(token=TOK, opener=op)
        r = R("a-v1", ["a.deb"], sums=None)
        self.assertEqual(gh.sums(r, private=False), {"a.deb": H64})
        self.assertIsNone(hdr(op.reqs[-1][0], "Authorization"))
        self.assertEqual(gh.sums(r, private=True), {"a.deb": H64})
        self.assertEqual(op.reqs[-1][0].full_url, API + "/repos/x/releases/assets/99")
        self.assertEqual(hdr(op.reqs[-1][0], "Authorization"), "Bearer " + TOK)
        self.assertIsNone(gh.sums(R("a-v1", ["a.deb"], sums=False), private=False))

    def test_check(self):
        sums = ("%s  jbweb_0.10.0_all.deb\n" % H64).encode()
        pub = [rel("jbweb-v0.10.0", ["jbweb_0.10.0_all.deb", "SHA256SUMS"], repo="elsattchmo/cardputerzero-apps")]
        op = FakeOpener({rurl(updates.PUBLIC_REPO): Resp(json.dumps(pub).encode()),
                         "https://github.com/elsattchmo/cardputerzero-apps/releases/download/jbweb-v0.10.0/SHA256SUMS": Resp(sums)})
        offers, p, a = updates.check(GitHub(opener=op), {"jbweb": ("0.9.0", "all")}, "arm64", addons_repo="o/addons")
        self.assertIsNone(a)            # no token: the add-ons repo is not asked
        self.assertEqual(offers[0]["items"][0][4], H64)
        self.assertEqual(p[0]["sums"], {"jbweb_0.10.0_all.deb": H64})
        self.assertEqual(len(op.reqs), 2)


class ReviewFixTest(unittest.TestCase):
    """Review round 1: a total deadline, odd replies, apps only, and the minors."""

    def releases_of(self, data, raw=None):
        op = FakeOpener({rurl("o/r"): Resp(raw if raw is not None else json.dumps(data).encode())})
        return GitHub(opener=op).releases("o/r")

    def bad(self, fn):
        with self.assertRaises(UpdateError) as c:
            fn()
        e = c.exception
        self.assertEqual(e.kind, "bad_reply")
        self.assertIsNone(e.__context__)
        self.assertIsNone(e.__cause__)
        return e

    # I2: odd replies
    def test_deeply_nested_json(self):
        self.bad(lambda: self.releases_of(None, raw=b"[" * 200000 + b"]" * 200000))

    def test_odd_shapes_skipped(self):
        good = rel("jbweb-v1.0", ["jbweb_1.0_all.deb"])
        data = [dict(good, assets=5), dict(good, tag_name=7), dict(good, assets=[{"name": 5}, {"name": "a.deb", "url": 3,
                "browser_download_url": ["x"]}]), dict(good, name={"x": 1}, body=[1]), good]
        out = self.releases_of(data)
        self.assertEqual([r["tag"] for r in out], ["jbweb-v1.0", "jbweb-v1.0", "jbweb-v1.0"])
        self.assertEqual(out[0]["assets"], {"a.deb": {"download": None, "api": None}})
        self.assertEqual((out[1]["name"], out[1]["body"]), ("", ""))
        self.assertIn("jbweb_1.0_all.deb", out[2]["assets"])

    def huge(self, headers, code=403):
        op = FakeOpener({rurl("o/r"): http_error(rurl("o/r"), code, headers)})
        with self.assertRaises(UpdateError) as c:
            GitHub(opener=op).releases("o/r")
        e = c.exception
        self.assertEqual(e.kind, "rate_limited")
        self.assertIsNone(e.__context__)
        str(e), repr(e)
        return e

    def test_huge_reset_ignored(self):
        for v in ("9" * 30, "9" * 5000, str(int(time.time()) + 3 * 86400)):
            self.assertIsNone(self.huge({"x-ratelimit-remaining": "0", "x-ratelimit-reset": v}).reset, v[:20])
            self.assertIsNone(self.huge({"retry-after": v}, 429).reset)
        self.assertIsNotNone(self.huge({"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(time.time()) + 600)}).reset)

    def test_error_text_survives_any_reset(self):
        for r in (10 ** 30, -10 ** 30, float("nan")):
            self.assertTrue(str(UpdateError("rate_limited", reset=r)))

    def test_huge_content_length(self):
        u = "https://github.com/o/r/releases/download/t/x.deb"
        gh = GitHub(opener=FakeOpener({u: Resp(b"x", headers={"Content-Length": "9" * 5000})}))
        self.bad(lambda: gh.fetch(u, 100))

    # I1: a deadline for the whole download
    def test_deadline_slow_trickle(self):
        a = serve()
        self.addCleanup(lambda: (a.shutdown(), a.server_close()))
        gh = GitHub(api="http://127.0.0.1:%d" % a.server_port, proxies={})
        t = time.monotonic()
        with self.assertRaises(UpdateError) as c:
            gh.fetch("http://127.0.0.1:%d/slow" % a.server_port, 100, deadline=0.3)
        self.assertEqual((c.exception.kind, str(c.exception)), ("offline", "download too slow"))
        self.assertLess(time.monotonic() - t, 0.8)
        self.assertIsNone(c.exception.__context__)
        self.assertEqual(gh.fetch("http://127.0.0.1:%d/slow" % a.server_port, 100, deadline=5), b"x" * 10)

    def test_deadline_bounds_a_stalled_read(self):
        a = serve()
        self.addCleanup(lambda: (a.shutdown(), a.server_close()))
        gh = GitHub(api="http://127.0.0.1:%d" % a.server_port, proxies={})
        t = time.monotonic()
        with self.assertRaises(UpdateError) as c:
            gh.fetch("http://127.0.0.1:%d/stall" % a.server_port, 100, deadline=0.3)
        self.assertEqual((c.exception.kind, str(c.exception)), ("offline", "download too slow"))
        self.assertLess(time.monotonic() - t, 1.0)

    def test_deadline_shortens_the_last_read(self):
        """Each read waits at most the time left, not a full TIMEOUT."""
        a = serve()
        self.addCleanup(lambda: (a.shutdown(), a.server_close()))
        old = updates.TIMEOUT
        updates.TIMEOUT = 1.0
        self.addCleanup(setattr, updates, "TIMEOUT", old)
        gh = GitHub(api="http://127.0.0.1:%d" % a.server_port, proxies={})
        t = time.monotonic()
        with self.assertRaises(UpdateError) as c:
            gh.fetch("http://127.0.0.1:%d/trickle-stall" % a.server_port, 100, deadline=1.2)
        self.assertEqual(str(c.exception), "download too slow")
        self.assertLess(time.monotonic() - t, 1.7)       # without: about 2 s (1 s of trickle + a full 1 s read)

    def test_default_deadline(self):
        self.assertGreaterEqual(updates.DEADLINE, updates.TIMEOUT)

    # I3: the apps only
    def test_apps_only(self):
        self.assertEqual(updates.APPS, ("jumpbox", "lanprobe", "jbweb", "cydscreen", "terminal"))
        inst = {"openssh-server": ("1:9.2p1-2", "arm64"), "terminal": ("0.1.0", "arm64")}
        pub = [R("openssh-server-v1:9.9p1-1", ["openssh-server_9.9p1-1_arm64.deb"]),
               R("terminal-v0.1.1", ["terminal_0.1.1_arm64.deb"])]
        self.assertEqual([o["pkg"] for o in plan(inst, pub, None, "arm64")], ["terminal"])

    # minors
    def test_403_from_another_host_is_not_the_token(self):
        u = API + "/repos/o/r/releases/assets/3"
        op = FakeOpener({u: http_error("https://objects.example/x?sig=1", 403)})
        with self.assertRaises(UpdateError) as c:
            GitHub(token=TOK, opener=op).fetch(u, 100)
        self.assertEqual(c.exception.kind, "bad_reply")
        op = FakeOpener({u: http_error(u, 403)})
        with self.assertRaises(UpdateError) as c:
            GitHub(token=TOK, opener=op).fetch(u, 100)
        self.assertEqual(c.exception.kind, "token_rejected")

    def test_sums_conflict_dropped(self):
        text = "%s  a.deb\n%s  b.deb\n%s  a.deb\n%s  b.deb\n%s  a.deb\n" % (H64, H64, H64B, H64, H64)
        self.assertEqual(parse_sums(text), {"b.deb": H64})

    def test_ascii_versions(self):
        self.assertEqual(debver_cmp("1.\u0661", "1.1"), debver_cmp("1.a", "1.1"))   # an Arabic-Indic one is not a digit
        self.assertIsNone(updates._VER.match("\u0661.0"))
        pub = [R("jbweb-v\u0661.0", ["jbweb_\u0661.0_all.deb"])]
        self.assertEqual(plan({"jbweb": ("0.9.0", "all")}, pub, None, "arm64"), [])

    def test_check_sums_failure_marks_the_offer(self):
        pub = [rel("jbweb-v0.10.0", ["jbweb_0.10.0_all.deb", "SHA256SUMS"], repo="elsattchmo/cardputerzero-apps"),
               rel("terminal-v0.2.0", ["terminal_0.2.0_all.deb", "SHA256SUMS"], repo="elsattchmo/cardputerzero-apps")]
        sums = ("%s  terminal_0.2.0_all.deb\n" % H64).encode()
        op = FakeOpener({rurl(updates.PUBLIC_REPO): Resp(json.dumps(pub).encode()),
                         "https://github.com/elsattchmo/cardputerzero-apps/releases/download/terminal-v0.2.0/SHA256SUMS": Resp(sums)})
        offers, _, _ = updates.check(GitHub(opener=op), {"jbweb": ("0.9.0", "all"), "terminal": ("0.1.0", "all")}, "arm64")
        self.assertEqual([(o["pkg"], o["note"]) for o in offers], [("jbweb", "no checksums: not offered"), ("terminal", None)])

    def test_check_needs_the_addons_repo_with_a_token(self):
        with self.assertRaises(ValueError):
            updates.check(GitHub(token=TOK, opener=FakeOpener({})), {}, "arm64", addons_repo=None)


class WholeDeadlineTest(unittest.TestCase):
    """Review round 2: one deadline for the whole request, headers and redirects included."""

    def setUp(self):
        self.a = serve()
        self.addCleanup(lambda: (self.a.shutdown(), self.a.server_close()))
        self.base = "http://127.0.0.1:%d" % self.a.server_port
        self.gh = GitHub(token=TOK, api=self.base, proxies={})

    def too_slow(self, path, deadline=0.8, slack=0.7):
        t = time.monotonic()
        with self.assertRaises(UpdateError) as c:
            self.gh.fetch(self.base + path, 100, deadline=deadline)
        took = time.monotonic() - t
        e = c.exception
        self.assertEqual((e.kind, str(e)), ("offline", "download too slow"))
        self.assertIsNone(e.__context__)
        self.assertIsNone(e.__cause__)
        self.assertLess(took, deadline + slack, path)
        for _ in range(50):   # the watchdog is gone right after the call: no thread kept per request
            if not [t for t in threading.enumerate() if isinstance(t, threading.Timer)]:
                break
            time.sleep(0.01)
        self.assertEqual([t for t in threading.enumerate() if isinstance(t, threading.Timer)], [])

    def test_slow_status_line(self):
        self.too_slow("/dribble-status")

    def test_slow_headers(self):
        self.too_slow("/dribble-headers")

    def test_slow_redirect_chain(self):
        self.too_slow("/hop/1", deadline=1.0)
        self.assertLess(len(self.a.seen), 6)

    def test_a_quick_chain_still_works(self):
        self.assertEqual(self.gh.fetch(self.base + "/hop/7", 100, deadline=5), b"ok")
        self.assertEqual(self.gh.fetch(self.base + "/x", 100, deadline=5), b"payload")
        self.assertEqual([t for t in threading.enumerate() if isinstance(t, threading.Timer)], [])

    def test_releases_and_check_repo_bounded_too(self):
        t = time.monotonic()
        with self.assertRaises(UpdateError):
            GitHub(api=self.base + "/dribble-status", proxies={}).releases("o/r", deadline=0.6)
        self.assertLess(time.monotonic() - t, 1.3)


class InstallableNameTest(unittest.TestCase):
    """jbweb's valid_name and the helper's debname take [a-z0-9._-] only: anything else can't be staged."""
    INST = {"jbweb": ("0.9.0", "all")}

    def test_base_name_not_installable(self):
        for ver in ("0.10.0+b1", "0.10.0~rc1", "0.10.0A", "1:0.10.0+x"):
            up = ver.split(":", 1)[-1]
            asked = []
            pub = [R("jbweb-v" + ver, ["jbweb_%s_all.deb" % up], sums=None)]
            o = plan(self.INST, pub, None, "arm64", load=lambda r, p: asked.append(r) or {})
            self.assertEqual(len(o), 1, ver)
            self.assertEqual((o[0]["new"], o[0]["note"], o[0]["items"]), (ver, "release name not installable", []), ver)
            self.assertEqual(asked, [])      # no sums fetched for it

    def test_addon_name_not_installable(self):
        inst = dict(self.INST, **{"jbweb-private": ("0.9.0", "all")})
        pub = [R("jbweb-v0.10.0", ["jbweb_0.10.0_all.deb"])]
        add = [R("jbweb-private-v0.10.0", ["jbweb-private_0.10.0_ALL.deb", "jbweb-private_0.10.0_all.deb"], private=True)]
        self.assertIsNone(plan(inst, pub, add, "arm64")[0]["note"])      # the lowercase one
        o = plan(inst, pub, add, "ARM64")[0]                                # an arch with uppercase picks a bad name first
        self.assertIsNone(o["note"])                                        # ... but "all" is fine
        add = [R("jbweb-private-v0.10.0", ["jbweb-private_0.10.0_Arm64.deb"], private=True)]
        o = plan(inst, [R("jbweb-v0.10.0", ["jbweb_0.10.0_Arm64.deb"])], add, "Arm64")[0]
        self.assertEqual((o["note"], o["items"]), ("release name not installable", []))

    def test_plain_names_offered(self):
        o = plan(self.INST, [R("jbweb-v0.10.0-1", ["jbweb_0.10.0-1_all.deb"])], None, "arm64")[0]
        self.assertIsNone(o["note"])
        self.assertEqual(o["items"][0][2], "jbweb_0.10.0-1_all.deb")


class CheckSumsErrorsTest(unittest.TestCase):
    PUB = [rel("jbweb-v0.10.0", ["jbweb_0.10.0_all.deb", "SHA256SUMS"], repo="elsattchmo/cardputerzero-apps")]
    SUMS_URL = "https://github.com/elsattchmo/cardputerzero-apps/releases/download/jbweb-v0.10.0/SHA256SUMS"

    def run_check(self, exc):
        op = FakeOpener({rurl(updates.PUBLIC_REPO): Resp(json.dumps(self.PUB).encode()), self.SUMS_URL: exc})
        return updates.check(GitHub(opener=op), {"jbweb": ("0.9.0", "all")}, "arm64")

    def test_offline_and_rate_limit_fail_the_check(self):
        for exc, kind in ((urllib.error.URLError("down"), "offline"),
                          (http_error(self.SUMS_URL, 429, {"retry-after": "60"}), "rate_limited")):
            with self.assertRaises(UpdateError) as c:
                self.run_check(exc)
            self.assertEqual(c.exception.kind, kind)

    def test_missing_or_odd_sums_mark_the_offer(self):
        for exc in (http_error(self.SUMS_URL, 404), http_error(self.SUMS_URL, 500),
                    Resp(b"x" * 10, headers={"Content-Length": str(updates.SUMS_MAX + 1)})):
            offers, _, _ = self.run_check(exc)
            self.assertEqual(offers[0]["note"], "no checksums: not offered")


class InstalledTest(unittest.TestCase):
    def test_parse(self):
        out = ("jbweb 0.9.0 all installed\njumpbox 0.3.11 arm64 installed\nold 1.0 arm64 config-files\n"
               "gone 1.0 arm64 not-installed\njbweb-private 0.9.0 all half-configured\nbad\n")
        seen = []
        got = installed(run=lambda argv: (seen.append(argv), out)[1])
        self.assertEqual(got, {"jbweb": ("0.9.0", "all"), "jumpbox": ("0.3.11", "arm64"), "jbweb-private": ("0.9.0", "all")})
        self.assertEqual(seen[0][:2], ["dpkg-query", "-W"])
        self.assertIn("${db:Status-Status}", seen[0][-1])

    def test_no_dpkg(self):
        def run(argv):
            raise FileNotFoundError(argv[0])
        self.assertEqual(installed(run=run), {})


class CheckRepoTest(unittest.TestCase):
    URL = API + "/repos/o/addons"

    def test_expiry_and_token(self):
        op = FakeOpener({self.URL: Resp(b'{"full_name": "o/addons"}',
                                        headers={"github-authentication-token-expiration": "2027-03-01 00:00:00 UTC"})})
        self.assertEqual(GitHub(token=TOK, opener=op).check_repo("o/addons"), "2027-03-01 00:00:00 UTC")
        self.assertEqual(op.reqs[0][0].full_url, self.URL)
        self.assertEqual(len(op.reqs), 1)
        self.assertEqual(hdr(op.reqs[0][0], "Authorization"), "Bearer " + TOK)

    def test_no_or_odd_expiry(self):
        for h in ({}, {"github-authentication-token-expiration": "soon"},
                  {"github-authentication-token-expiration": "2027-03-01 00:00:00 UTC\x00x"}):
            op = FakeOpener({self.URL: Resp(b"{}", headers=h)})
            self.assertIsNone(GitHub(token=TOK, opener=op).check_repo("o/addons"), h)
        op = FakeOpener({self.URL: Resp(b"{}", headers={"github-authentication-token-expiration": "2027-03-01 10:00:00 -0700"})})
        self.assertEqual(GitHub(token=TOK, opener=op).check_repo("o/addons"), "2027-03-01 10:00:00 -0700")

    def test_errors(self):
        for exc, kind in ((http_error(self.URL, 401), "token_rejected"), (http_error(self.URL, 404), "not_found"),
                          (urllib.error.URLError("down"), "offline")):
            with self.assertRaises(UpdateError) as c:
                GitHub(token=TOK, opener=FakeOpener({self.URL: exc})).check_repo("o/addons")
            self.assertEqual(c.exception.kind, kind)
            self.assertNotIn(TOK, str(c.exception) + repr(c.exception))
        with self.assertRaises(UpdateError) as c:
            GitHub(token=TOK, opener=FakeOpener({self.URL: Resp(b"[1]")})).check_repo("o/addons")
        self.assertEqual(c.exception.kind, "bad_reply")

    def test_bad_repo(self):
        for repo in ("o", "../x", "o/..", None, "o/r/x"):
            with self.assertRaises(ValueError):
                GitHub(opener=FakeOpener({})).check_repo(repo)
            self.assertFalse(updates.valid_repo(repo))
        self.assertTrue(updates.valid_repo("elsattchmo/cardputerzero-addons"))


class NamesTest(unittest.TestCase):
    def test_public_repo_constant(self):
        self.assertEqual(updates.PUBLIC_REPO, "elsattchmo/cardputerzero-apps")


if __name__ == "__main__":
    unittest.main()
