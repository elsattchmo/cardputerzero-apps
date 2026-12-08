"""WebDAV at /dav/<root>/ on jbweb's own address and port: the Files module's roots with the same read-only rules.

Methods: OPTIONS, PROPFIND (Depth 0 or 1), GET/HEAD with one Range, PUT (streamed, never whole in memory), DELETE,
MKCOL, MOVE and COPY within one root, PROPPATCH (only the modified time is kept; Windows' other Win32 properties are
answered OK and dropped), and LOCK/UNLOCK as a fake lock: Windows' WebDAV redirector won't write to a server without
class 2, so LOCK hands out a token and nothing is ever locked. Two clients writing one file at once are not stopped.
Auth: HTTP Basic, user "jbweb" with the web password, over https only (Auth.basic); the Host check applies (server.py).
"""
import email.utils
import os
import re
import secrets
import time
import xml.etree.ElementTree as ET
from urllib.parse import quote, unquote, urlsplit

from . import fileops
from .auth import client_ip
from .fileops import OpError
from .filelink import HelperGone
from .http import Response, iter_body

D = "{DAV:}"
MS = "{urn:schemas-microsoft-com:}"
ET.register_namespace("D", "DAV:")
XML = "application/xml; charset=utf-8"
ALLOW = "OPTIONS, GET, HEAD, PUT, DELETE, PROPFIND, PROPPATCH, MKCOL, MOVE, COPY, LOCK, UNLOCK"
MAX_XML = 64 * 1024
WRITE_METHODS = ("PUT", "DELETE", "MKCOL", "MOVE", "COPY", "PROPPATCH", "LOCK", "UNLOCK")


def split(path):
    """"/dav/home/a/b" -> ("home", "a/b"); ("", "") for /dav itself."""
    rest = path[len("/dav"):].strip("/")
    rid, _, rel = rest.partition("/")
    return rid, rel.strip("/")


def href(rid, rel, is_dir):
    p = "/dav/" + rid + ("/" + rel if rel else "")
    return quote(p + ("/" if is_dir and not p.endswith("/") else ""), safe="/")


def _prop_xml(r, h, e):
    """One <response> for entry e at href h (props for an allprop PROPFIND, whatever was asked)."""
    resp = ET.SubElement(r, D + "response")
    ET.SubElement(resp, D + "href").text = h
    ps = ET.SubElement(resp, D + "propstat")
    p = ET.SubElement(ps, D + "prop")
    ET.SubElement(p, D + "displayname").text = e["name"]
    rt = ET.SubElement(p, D + "resourcetype")
    if e["dir"]:
        ET.SubElement(rt, D + "collection")
    else:
        ET.SubElement(p, D + "getcontentlength").text = str(e["size"])
        ET.SubElement(p, D + "getcontenttype").text = "application/octet-stream"
        ET.SubElement(p, D + "getetag").text = '"%s"' % e.get("etag", "")
    ET.SubElement(p, D + "getlastmodified").text = email.utils.formatdate(e["mtime"], usegmt=True)
    ET.SubElement(p, D + "creationdate").text = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(e["mtime"]))
    if "free" in e and e["free"] is not None:
        ET.SubElement(p, D + "quota-available-bytes").text = str(e["free"])
    ET.SubElement(ps, D + "status").text = "HTTP/1.1 200 OK"


def multistatus(items):
    """207 body for [(href, entry)]."""
    ms = ET.Element(D + "multistatus")
    for h, e in items:
        _prop_xml(ms, h, e)
    return b'<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(ms)


def _xml(body):
    try:
        return ET.fromstring(body) if body.strip() else None
    except ET.ParseError:
        return None


class Dav:
    def __init__(self, files):
        self.files = files
        self.app = files.hub.app

    async def _body(self, req):
        """A small XML request body (PROPFIND, PROPPATCH, LOCK), at most MAX_XML."""
        buf = b""
        async for piece in iter_body(req.reader, req, MAX_XML, self.app.body_timeout, req.writer):
            buf += piece
        return buf

    async def handle(self, req):
        if req.method == "OPTIONS":   # no login needed to learn the server speaks WebDAV
            return Response(200, b"", None, [("DAV", "1, 2"), ("MS-Author-Via", "DAV"), ("Allow", ALLOW)])
        auth = getattr(self.app, "auth", None)
        bad = await auth.basic(req) if auth else Response.error(401)
        if bad:
            return bad
        who = ("dav", client_ip(req))
        rid, rel = split(req.path)
        try:
            if not rid:
                return await self._top(req)
            call, writable = await self.files.run(self.files.backend, rid, who)
            if req.method in WRITE_METHODS and req.method != "UNLOCK" and not writable:
                return Response.error(403, "read-only")
            fn = getattr(self, "m_" + req.method.lower(), None)
            if fn is None:
                return Response.error(405)
            return await fn(req, call, rid, rel, who)
        except HelperGone:
            return Response.error(503, "the files helper is not running")
        except OpError as e:
            return Response.error(e.status, e.text)

    async def _top(self, req):
        """/dav/ itself: the roots, as folders."""
        if req.method == "PROPFIND":
            await self._body(req)
            now = int(time.time())
            items = [("/dav/", {"name": "dav", "dir": True, "mtime": now})]
            if req.headers.get("depth", "1") != "0":
                items += [(href(r["id"], "", True), {"name": r["id"], "dir": True, "mtime": now})
                          for r in self.files.roots()]
            return Response(207, multistatus(items), XML)
        if req.method in ("GET", "HEAD"):
            names = "\n".join(r["id"] + "/  " + r["name"] for r in self.files.roots())
            return Response(200, ("WebDAV folders:\n" + names + "\n").encode(), "text/plain; charset=utf-8")
        return Response.error(403)

    async def _stat(self, call, rel):
        try:
            return (await self.files.run(lambda: call("stat", path=rel)))[0]
        except OpError as e:
            if e.status == 404:
                return None
            raise

    async def m_propfind(self, req, call, rid, rel, who):
        await self._body(req)   # which properties were asked for doesn't matter: every one we have is sent
        depth = req.headers.get("depth", "infinity")
        if depth not in ("0", "1"):
            return Response.error(403, "Depth 0 or 1 only")
        e = await self._stat(call, rel)
        if e is None:
            return Response.error(404)
        if not rel:
            e["name"] = rid
        items = [(href(rid, rel, e["dir"]), e)]
        if e["dir"] and depth == "1":
            listing = (await self.files.run(lambda: call("list", path=rel)))[0]
            e["free"] = listing.get("free")
            for c in listing["entries"]:
                items.append((href(rid, (rel + "/" if rel else "") + c["name"], c["dir"]), c))
        return Response(207, multistatus(items), XML)

    async def m_get(self, req, call, rid, rel, who):
        e = await self._stat(call, rel)
        if e is None:
            return Response.error(404)
        if e["dir"]:
            return Response(200, b"This is a WebDAV folder: open it with a WebDAV client.\n", "text/plain; charset=utf-8")
        return await self.files.send_file(req, call, rel)

    m_head = m_get

    async def m_put(self, req, call, rid, rel, who):
        if not rel:
            return Response.error(405)
        created = await self.files.receive(req, call, rel, overwrite=True)
        self.files.note(who, "put %s:%s" % (rid, rel))
        return Response(201 if created else 204)

    async def m_delete(self, req, call, rid, rel, who):
        await self.files.run(lambda: call("delete", path=rel, timeout=600))
        self.files.note(who, "delete %s:%s" % (rid, rel))
        return Response(204)

    async def m_mkcol(self, req, call, rid, rel, who):
        if await self._body(req):
            return Response.error(415)
        if await self._stat(call, rel) is not None:
            return Response.error(405)
        try:
            await self.files.run(lambda: call("mkdir", path=rel))
        except OpError as e:
            return Response.error(409 if e.status in (404, 409) else e.status, e.text)
        self.files.note(who, "new folder %s:%s" % (rid, rel))
        return Response(201)

    def _dest(self, req, rid):
        d = req.headers.get("destination", "")
        path = unquote(urlsplit(d).path) if d else ""
        if not (path == "/dav" or path.startswith("/dav/")) or ".." in path.split("/") or "\x00" in path:
            raise OpError(400, "bad Destination")
        drid, drel = split(path)
        if drid != rid:
            raise OpError(502, "copy or move between places: download and upload instead")
        fileops.parts(drel)
        return drel

    async def _move(self, req, call, rid, rel, who, op):
        dst = self._dest(req, rid)
        overwrite = req.headers.get("overwrite", "T").upper() != "F"
        r = (await self.files.run(lambda: call(op, path=rel, to=dst, overwrite=overwrite, timeout=600)))[0]
        self.files.note(who, "%s %s:%s -> %s" % (op, rid, rel, dst))
        return Response(201 if r["created"] else 204)

    def m_move(self, req, call, rid, rel, who):
        return self._move(req, call, rid, rel, who, "move")

    def m_copy(self, req, call, rid, rel, who):
        return self._move(req, call, rid, rel, who, "copy")

    async def m_proppatch(self, req, call, rid, rel, who):
        doc = _xml(await self._body(req))
        if doc is None or await self._stat(call, rel) is None:
            return Response.error(400 if doc is None else 404)
        ms = ET.Element(D + "multistatus")
        resp = ET.SubElement(ms, D + "response")
        ET.SubElement(resp, D + "href").text = href(rid, rel, False)
        for action in doc:
            for prop in action.iter(D + "prop"):
                for p in prop:
                    ok = p.tag.startswith(MS + "Win32")   # Windows sets these after every copy: accepted, not kept
                    if p.tag in (MS + "Win32LastModifiedTime", D + "getlastmodified") and action.tag == D + "set":
                        try:
                            t = email.utils.parsedate_to_datetime(p.text or "").timestamp()
                            await self.files.run(lambda: call("utime", path=rel, mtime=t))
                            ok = True
                        except (TypeError, ValueError, OpError):
                            ok = False
                    ps = ET.SubElement(resp, D + "propstat")
                    ET.SubElement(ET.SubElement(ps, D + "prop"), p.tag)
                    ET.SubElement(ps, D + "status").text = "HTTP/1.1 200 OK" if ok else "HTTP/1.1 403 Forbidden"
        return Response(207, b'<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(ms), XML)

    async def m_lock(self, req, call, rid, rel, who):
        await self._body(req)
        m = re.search(r"<(opaquelocktoken:[^>]+)>", req.headers.get("if", ""))   # a refresh keeps its token
        tok = m.group(1) if m else "opaquelocktoken:" + secrets.token_hex(16)
        prop = ET.Element(D + "prop")
        al = ET.SubElement(ET.SubElement(prop, D + "lockdiscovery"), D + "activelock")
        ET.SubElement(ET.SubElement(al, D + "locktype"), D + "write")
        ET.SubElement(ET.SubElement(al, D + "lockscope"), D + "exclusive")
        ET.SubElement(al, D + "depth").text = "0"
        ET.SubElement(al, D + "timeout").text = "Second-3600"
        ET.SubElement(ET.SubElement(al, D + "locktoken"), D + "href").text = tok
        ET.SubElement(ET.SubElement(al, D + "lockroot"), D + "href").text = href(rid, rel, False)
        return Response(200, b'<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(prop), XML,
                        [("Lock-Token", "<%s>" % tok)])

    async def m_unlock(self, req, call, rid, rel, who):
        return Response(204)
