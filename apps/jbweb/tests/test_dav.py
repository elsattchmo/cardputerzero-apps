"""WebDAV at /dav/: Basic auth (https or loopback only, rate limited, cached), the Host check, PROPFIND's XML shape,
GET with Range, PUT (Content-Length and chunked), MKCOL, MOVE, COPY, DELETE, PROPPATCH, the fake LOCK, read-only roots
and the log; against the real jbweb-files helper."""
import base64
import os
import types
import unittest
import xml.etree.ElementTree as ET

from jbweb.auth import Auth, hash_pw
from jbweb.config import write_password
from jbweb.http import Request
from tests.test_files import FilesBase
from tests.test_modules import jcall
from tests.test_server import raw

PW = "correct horse"
D = "{DAV:}"


class DavTest(FilesBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        write_password(self.cfg.password_path, hash_pw(PW))
        self.auth = Auth(self.app, self.store, self.cfg)
        self.app.authenticate = lambda req: {"csrf": "x"}   # the page API stays stubbed; DAV uses auth.basic
        self.app.check_csrf = lambda req: req.headers.get("x-jbw-csrf") == "x"

    async def dav(self, method, path, body=b"", extra="", user="jbweb", pw=PW, host="127.0.0.1", auth=True):
        h = "Host: %s\r\nConnection: close\r\n" % host
        if body is not None:
            h += "Content-Length: %d\r\n" % len(body)
        if auth:
            h += "Authorization: Basic %s\r\n" % base64.b64encode(("%s:%s" % (user, pw)).encode()).decode()
        return await raw(self.port, ("%s %s HTTP/1.1\r\n%s%s\r\n" % (method, path, h, extra)).encode() + (body or b""))

    def responses(self, body):
        doc = ET.fromstring(body)
        self.assertEqual(doc.tag, D + "multistatus")
        out = {}
        for r in doc.findall(D + "response"):
            p = r.find(D + "propstat/" + D + "prop")
            self.assertEqual(r.find(D + "propstat/" + D + "status").text, "HTTP/1.1 200 OK")
            out[r.find(D + "href").text] = p
        return out

    def dlog(self):
        return [t for who, _, t in self.flog() if who == "dav"]

    async def test_options_without_login_and_auth_required(self):
        st, h, _ = await self.dav("OPTIONS", "/dav/home/", auth=False)
        self.assertEqual((st, h["dav"], h["ms-author-via"]), (200, "1, 2", "DAV"))
        self.assertIn("PROPFIND", h["allow"])
        st, h, _ = await self.dav("OPTIONS", "/", auth=False)   # Windows asks the server root first
        self.assertEqual((st, h["dav"]), (200, "1, 2"))
        st, h, _ = await self.dav("PROPFIND", "/dav/home/", auth=False)
        self.assertEqual(st, 401)
        self.assertEqual(h["www-authenticate"], 'Basic realm="jbweb files", charset="UTF-8"')
        st, _, _ = await self.dav("PROPFIND", "/dav/home/", user="pi")
        self.assertEqual(st, 401)
        st, _, _ = await self.dav("GET", "/dav/home/Docs/notes.txt", host="evil.example")
        self.assertEqual(st, 421)

    async def test_failed_logins_rate_limited_good_ones_cached(self):
        for _ in range(5):
            st, _, _ = await self.dav("PROPFIND", "/dav/home/", pw="wrong password")
            self.assertEqual(st, 401)
        st, _, _ = await self.dav("PROPFIND", "/dav/home/")
        self.assertEqual(st, 429)   # even the right password, for a minute: like the login
        self.auth.tries.clear()
        n = []
        real = self.auth._kdf

        async def counting(fn, *a):
            n.append(1)
            return await real(fn, *a)
        self.auth._kdf = counting
        for _ in range(3):
            st, _, _ = await self.dav("PROPFIND", "/dav/home/", extra="Depth: 0\r\n")
            self.assertEqual(st, 207)
        self.assertEqual(len(n), 1)   # one scrypt, then the cache

    async def test_basic_refused_on_plain_http_except_loopback(self):
        hdr = {"authorization": "Basic " + base64.b64encode(("jbweb:" + PW).encode()).decode()}
        lan = Request("PROPFIND", "/dav/home/", "", "HTTP/1.1", dict(hdr), ("10.77.0.5", 50000))
        r = await self.auth.basic(lan)
        self.assertEqual(r.status, 403)
        self.assertNotIn("WWW-Authenticate", dict(r.headers))   # never invites a password in the clear
        lan.writer = types.SimpleNamespace(get_extra_info=lambda k: object() if k == "ssl_object" else None)
        self.assertIsNone(await self.auth.basic(lan))   # the same over jbweb's https
        proxy = Request("PROPFIND", "/dav/home/", "", "HTTP/1.1", dict(hdr, **{"x-forwarded-proto": "https"}), ("127.0.0.1", 1))
        self.assertIsNone(await self.auth.basic(proxy))   # Tailscale serve, from loopback

    async def test_propfind_xml_shape(self):
        st, h, b = await self.dav("PROPFIND", "/dav/home/", extra="Depth: 1\r\n")
        self.assertEqual((st, h["content-type"]), (207, "application/xml; charset=utf-8"))
        rs = self.responses(b)
        self.assertEqual(list(rs), ["/dav/home/", "/dav/home/Docs/"])
        self.assertIsNotNone(rs["/dav/home/Docs/"].find(D + "resourcetype/" + D + "collection"))
        self.assertIsNotNone(rs["/dav/home/"].find(D + "quota-available-bytes"))
        st, _, b = await self.dav("PROPFIND", "/dav/home/Docs/notes.txt", extra="Depth: 0\r\n")
        p = self.responses(b)["/dav/home/Docs/notes.txt"]
        self.assertEqual(p.find(D + "getcontentlength").text, "10")
        self.assertEqual(len(p.find(D + "resourcetype")), 0)
        self.assertTrue(p.find(D + "getlastmodified").text.endswith("GMT"))
        st, _, _ = await self.dav("PROPFIND", "/dav/home/", extra="Depth: infinity\r\n")
        self.assertEqual(st, 403)
        st, _, b = await self.dav("PROPFIND", "/dav/", extra="Depth: 1\r\n")
        self.assertEqual(list(self.responses(b)), ["/dav/", "/dav/home/", "/dav/photos/", "/dav/logs/", "/dav/usb-sda1/"])
        st, _, _ = await self.dav("PROPFIND", "/dav/home/nope", extra="Depth: 0\r\n")
        self.assertEqual(st, 404)

    async def test_get_range_head(self):
        st, h, b = await self.dav("GET", "/dav/home/Docs/notes.txt", body=None, extra="Range: bytes=1-3\r\n")
        self.assertEqual((st, b, h["content-range"], h["accept-ranges"]), (206, b"123", "bytes 1-3/10", "bytes"))
        st, h, b = await self.dav("HEAD", "/dav/home/Docs/notes.txt", body=None)
        self.assertEqual((st, h["content-length"], b), (200, "10", b""))

    async def test_put_mkcol_move_copy_delete(self):
        st, _, _ = await self.dav("PUT", "/dav/home/Docs/new.txt", b"hello")
        self.assertEqual(st, 201)
        st, _, _ = await self.dav("PUT", "/dav/home/Docs/new.txt", b"hello again")
        self.assertEqual(st, 204)
        chunked = b"5\r\nchunk\r\n6\r\ned put\r\n0\r\n\r\n"
        st, _, rest = await raw(self.port, ("PUT /dav/home/Docs/c.txt HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n"
                                         "Transfer-Encoding: chunked\r\nExpect: 100-continue\r\nAuthorization: Basic %s\r\n\r\n"
                                         % base64.b64encode(("jbweb:" + PW).encode()).decode()).encode() + chunked)
        self.assertEqual((st, rest[:16]), (100, b"HTTP/1.1 201 Cre"))   # 100 Continue, then the answer
        with open(os.path.join(self.home, "Docs/c.txt"), "rb") as f:
            self.assertEqual(f.read(), b"chunked put")
        st, _, _ = await self.dav("PUT", "/dav/home/nope/x.txt", b"x")
        self.assertEqual(st, 409)
        self.assertEqual((await self.dav("MKCOL", "/dav/home/Docs/Sub", b""))[0], 201)
        self.assertEqual((await self.dav("MKCOL", "/dav/home/Docs/Sub", b""))[0], 405)
        self.assertEqual((await self.dav("MKCOL", "/dav/home/a/b/c", b""))[0], 409)
        dest = "Destination: https://cp0.example.ts.net/dav/home/Docs/Sub/moved.txt\r\n"
        self.assertEqual((await self.dav("MOVE", "/dav/home/Docs/new.txt", b"", dest))[0], 201)
        self.assertEqual((await self.dav("COPY", "/dav/home/Docs/Sub/moved.txt", b"",
                                         "Destination: /dav/home/Docs/copy.txt\r\n"))[0], 201)
        self.assertEqual((await self.dav("COPY", "/dav/home/Docs/Sub/moved.txt", b"",
                                         "Destination: /dav/home/Docs/copy.txt\r\nOverwrite: F\r\n"))[0], 412)
        self.assertEqual((await self.dav("MOVE", "/dav/home/Docs/copy.txt", b"", "Destination: /dav/photos/x.txt\r\n"))[0], 502)
        self.assertEqual((await self.dav("MOVE", "/dav/home/Docs/copy.txt", b"", "Destination: /dav/home/../etc/x\r\n"))[0], 400)
        with open(os.path.join(self.home, "Docs/Sub/moved.txt"), "rb") as f:
            self.assertEqual(f.read(), b"hello again")
        self.assertEqual((await self.dav("DELETE", "/dav/home/Docs/Sub", b""))[0], 204)
        self.assertEqual((await self.dav("DELETE", "/dav/home/Docs/Sub", b""))[0], 404)
        self.assertEqual((await self.dav("DELETE", "/dav/home/", b""))[0], 403)
        self.assertEqual(sorted(os.listdir(os.path.join(self.home, "Docs"))), ["c.txt", "copy.txt", "notes.txt"])
        self.assertEqual(self.dlog(), ["put home:Docs/new.txt", "put home:Docs/new.txt", "put home:Docs/c.txt",
                                       "new folder home:Docs/Sub", "move home:Docs/new.txt -> Docs/Sub/moved.txt",
                                       "copy home:Docs/Sub/moved.txt -> Docs/copy.txt", "delete home:Docs/Sub"])
        self.assertEqual({src for who, src, _ in self.flog() if who == "dav"}, {"127.0.0.1"})

    async def test_read_only_roots_and_lock(self):
        os.makedirs(os.path.join(self.d.name, "camera/2026-11-27"), exist_ok=True)
        for m, extra in (("PUT", ""), ("DELETE", ""), ("MKCOL", ""), ("LOCK", ""), ("PROPPATCH", ""),
                         ("MOVE", "Destination: /dav/photos/y\r\n")):
            st, _, _ = await self.dav(m, "/dav/photos/2026-11-27/x", b"", extra)
            self.assertEqual(st, 403, m)
        st, h, b = await self.dav("LOCK", "/dav/home/Docs/notes.txt", b"<?xml version='1.0'?><D:lockinfo xmlns:D='DAV:'/>")
        self.assertEqual(st, 200)
        tok = ET.fromstring(b).find(D + "lockdiscovery/" + D + "activelock/" + D + "locktoken/" + D + "href").text
        self.assertEqual(h["lock-token"], "<%s>" % tok)
        st, h, _ = await self.dav("LOCK", "/dav/home/Docs/notes.txt", b"", "If: (<%s>)\r\n" % tok)
        self.assertEqual(h["lock-token"], "<%s>" % tok)   # a refresh keeps its token
        self.assertEqual((await self.dav("UNLOCK", "/dav/home/Docs/notes.txt", b"", "Lock-Token: <%s>\r\n" % tok))[0], 204)

    async def test_proppatch_keeps_only_the_time(self):
        body = (b'<?xml version="1.0"?><D:propertyupdate xmlns:D="DAV:" xmlns:Z="urn:schemas-microsoft-com:"><D:set><D:prop>'
                b'<Z:Win32LastModifiedTime>Wed, 01 Jan 2025 10:00:00 GMT</Z:Win32LastModifiedTime>'
                b'<Z:Win32FileAttributes>00000020</Z:Win32FileAttributes><D:author>x</D:author></D:prop></D:set></D:propertyupdate>')
        st, _, b = await self.dav("PROPPATCH", "/dav/home/Docs/notes.txt", body)
        self.assertEqual(st, 207)
        stats = [ps.find(D + "status").text for ps in ET.fromstring(b).iter(D + "propstat")]
        self.assertEqual(stats, ["HTTP/1.1 200 OK", "HTTP/1.1 200 OK", "HTTP/1.1 403 Forbidden"])
        self.assertEqual(int(os.stat(os.path.join(self.home, "Docs/notes.txt")).st_mtime), 1735725600)

    async def test_dav_off_by_setting(self):
        st, _ = await jcall(self.port, "POST", "/api/m/files/settings", {"dav": False})
        self.assertEqual(st, 200)
        await self.until_dav(False)
        self.assertEqual((await self.dav("PROPFIND", "/dav/home/"))[0], 404)
        self.assertEqual((await self.dav("OPTIONS", "/", auth=False))[0], 405)

    async def until_dav(self, on):
        from tests.util import until
        await until(lambda: (self.app.dav is not None) == on)


if __name__ == "__main__":
    unittest.main()
