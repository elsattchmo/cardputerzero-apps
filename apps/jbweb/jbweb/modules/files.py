"""Files: browse, download and upload on the Cardputer from a phone, on the Files page and over WebDAV (jbweb/dav.py).

Roots, and nothing outside them (every path goes through jbweb.fileops: no absolute paths, no "..", no symlink out):
  home        /home/pi, read-write, every operation AS PI through the jbweb-files helper (packaging/jbweb-files,
              a pi user service on /run/jbweb/files, SO_PEERCRED uid pi). jbweb itself never gets pi's rights.
  photos      the camera's photos (jbweb's own /var/lib/jbweb/camera), read-only, read by jbweb
  logs        jbweb's serial session logs (/var/lib/jbweb/serial), read-only, read by jbweb
  backups     the backup server's folder (/srv/backups/files, what radios upload over SFTP/FTP), read-write, by jbweb
              itself through group jbbackup (the folder is setgid 2770); listed only when the folder exists
  FILE_ROOTS  an add-on's folders under /var/lib/jbweb (jbweb.modules.FILE_ROOTS), read-write by jbweb; each listed
              once its folder exists
  usb-<dev>   each partition of each USB drive (dev ^sd[a-z][0-9]*$, never mmcblk), named by socket. Mounted on first
              use by the root helper (usb-mount-<dev>: read-only, nosuid/nodev/noexec, owned by pi so the helper can
              read it) at /media/jbweb/<label or dev>; "Make writable" remounts it rw (usb-mountrw-<dev>); unmounted
              after idle_min with no use (usb-umount-<dev>); Eject syncs, unmounts and removes the drive
              (usb-eject-<disk>). A drive shared over USB/IP is never mounted, and usbip refuses a mounted drive.
Uploads stream to the helper's open file, 64 KB at a time, never whole in memory. Every write, mount, unmount,
make-writable and eject is logged (kind "files") with who: web or dav, and the client address.
"""
import asyncio
import email.utils
import logging
import mimetypes
import os
import pwd
import re
import threading
import time
from urllib.parse import parse_qsl, quote

from . import FILE_ROOTS, Module, Setting
from .. import fileops
from ..auth import client_ip
from ..fileops import OpError
from ..filelink import FilesLink, HelperGone
from ..http import Response, iter_body
from ..usbmap import size_text, usb_disks

log = logging.getLogger("jbweb.files")
MEDIA = "/media/jbweb"
BACKUPS = "/srv/backups/files"
FS_OK = ("vfat", "exfat", "ext4", "ntfs")
FS_RW = ("vfat", "exfat", "ext4")
USB_ID = re.compile(r"usb-(sd[a-z][0-9]*)")
THUMB_MAX = 256 * 1024
IMAGE = (".jpg", ".jpeg", ".png", ".gif", ".webp")
# never run as a page in jbweb's origin: a USB stick's .html or .svg is shown as text
ACTIVE = (".html", ".htm", ".xhtml", ".svg", ".xml", ".js", ".mjs", ".css")
FILE_CSP = ("Content-Security-Policy", "sandbox; default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'")
GONE = "the files helper (jbweb-files, user pi) is not running"


def parse_range(h, size):
    """(first, last) for one "bytes=" range, None for no/ignored Range, "bad" when not satisfiable."""
    m = re.fullmatch(r"bytes=([0-9]*)-([0-9]*)", (h or "").strip())
    if not m or not (m.group(1) or m.group(2)):
        return None   # absent, several ranges, or junk: the whole file (RFC 9110 allows ignoring Range)
    a, b = m.groups()
    if not a:
        n = int(b)
        if not n or not size:
            return "bad"
        return max(0, size - n), size - 1
    first, last = int(a), int(b) if b else size - 1
    if first >= size or last < first:
        return "bad"
    return first, min(last, size - 1)


def disposition(name, attach):
    ascii_name = re.sub(r'[^A-Za-z0-9._ -]', "_", name) or "file"
    return '%s; filename="%s"; filename*=UTF-8\'\'%s' % ("attachment" if attach else "inline", ascii_name, quote(name))


def _write_all(fd, data):
    view = memoryview(data)
    while view:
        try:
            n = os.write(fd, view)
        except OSError as e:
            raise fileops._oserr(e)
        view = view[n:]


class Files(Module):
    id, title, heavy = "files", "Files", False
    settings = {"upload_max_mb": Setting("int", 2048, 1, 16384, label="Largest upload (MB)"),
                "idle_min": Setting("int", 15, 1, 1440, label="Unmount a USB drive after no use for (min)"),
                "dav": Setting("bool", True, label="WebDAV file server at /dav/")}
    quiet = ()
    tick_s, minute = 60.0, 60.0   # tests shorten them

    def __init__(self, sys_root="/sys", udev="/run/udev/data", mountinfo="/proc/self/mountinfo", media=MEDIA,
                 root_verb=None, link=None, clock=time.monotonic, backups=BACKUPS):
        super().__init__()
        self.sys, self.udev, self.mountinfo, self.media, self.backups = sys_root, udev, mountinfo, media, backups
        self.root_verb, self.link, self.clock = root_verb, link, clock
        self.own_link = link is None
        self.local = {}
        self.extra = {}                 # FILE_ROOTS id -> (name, folder)
        self.last = {}                  # dev -> last use (clock), for the idle unmount
        self.mlock = threading.Lock()   # one mount verb at a time
        self.paths = []

    # ---- life ----
    def start(self, hub):
        super().start(hub)
        state = hub.app.cfg.state
        self.local = {"photos": os.path.join(state, "camera"), "logs": os.path.join(state, "serial")}
        for p in self.local.values():
            os.makedirs(p, 0o700, exist_ok=True)
        if os.path.isdir(self.backups):
            self.local["backups"] = self.backups
        self.extra = {r["id"]: (r["name"], os.path.join(state, r["dir"])) for r in FILE_ROOTS}
        if self.root_verb is None:
            self.root_verb = lambda verb: hub.app.system._root_verb(verb)
        if self.own_link:
            try:
                uid = pwd.getpwnam("pi").pw_uid
            except KeyError:
                uid = None
            self.link = FilesLink(os.path.join(hub.app.cfg.run, "files"), uid)
            self.link.start()
        hub.every(lambda: self.tick_s, self.tick, always=True)
        # the upload route reads the body itself (stream=True): Modules.routes() can't say that, so it is added here
        self.paths = ["/api/m/files/upload"]
        hub.app.route("POST", self.paths[0], self.upload_route, stream=True)
        self._dav()

    def stop(self):
        app = self.hub.app if self.hub else None
        if app:
            app.dav = None
            for p in self.paths:
                app.routes.pop(p, None)
        if self.own_link and self.link:
            self.link.close()

    def settings_saved(self, keys):
        if "dav" in keys:
            self.hub.app.loop.call_soon_threadsafe(self._dav)

    def _dav(self):
        from ..dav import Dav
        self.hub.app.dav = Dav(self).handle if self.get_settings()["dav"] else None

    def routes(self):
        return [("GET", "list", self.list_route), ("GET", "get", self.get_route), ("GET", "thumb", self.thumb_route),
                ("POST", "mkdir", self.mkdir_route), ("POST", "rename", self.rename_route),
                ("POST", "delete", self.delete_route), ("POST", "mount", self.mount_route),
                ("POST", "writable", self.writable_route), ("POST", "unmount", self.unmount_route),
                ("POST", "eject", self.eject_route)]

    def status(self):
        s = self.get_settings()
        return {"roots": self.roots(), "helper": bool(self.link and self.link.connected),
                "upload_max_mb": s["upload_max_mb"], "dav": s["dav"]}

    # ---- roots ----
    def roots(self):
        out = [{"id": "home", "name": "Home (pi)", "kind": "home", "writable": True},
               {"id": "photos", "name": "Camera photos", "kind": "photos", "writable": False},
               {"id": "logs", "name": "jbweb logs", "kind": "logs", "writable": False}]
        if "backups" in self.local:
            out.append({"id": "backups", "name": "Backups (radios)", "kind": "backups", "writable": True})
        for rid, (name, path) in self.extra.items():   # once the add-on has made its folder
            if os.path.isdir(path):
                out.append({"id": rid, "name": name, "kind": rid, "writable": True})
        mounts = fileops.mounts(self.mountinfo)
        for d in usb_disks(self.sys, self.udev):
            for p in d["parts"]:
                m = mounts.get("/dev/" + p["dev"])
                m = m if m and os.path.dirname(m[0]) == self.media else None
                name = "%s: %s %s" % (d["socket"], d["model"], size_text(d["size"]))
                if len(d["parts"]) > 1:
                    name += " · " + (p["label"] or p["dev"])
                out.append({"id": "usb-" + p["dev"], "name": name, "kind": "usb", "dev": p["dev"], "disk": d["disk"],
                            "busid": d["busid"], "socket": d["socket"], "label": p["label"], "fstype": p["fstype"],
                            "size": p["size"], "mounted": bool(m), "writable": bool(m) and not m[1],
                            "can_write": p["fstype"] in FS_RW})
        return out

    def _usb(self, dev):
        r = next((x for x in self.roots() if x.get("dev") == dev), None)
        if not r:
            raise OpError(404, "that drive is not plugged in")
        return r

    def backend(self, rid, who=None):
        """(call(op, timeout=30, **args) -> (reply, fd or None), writable) for a root id. A USB drive is mounted
        (read-only) on first use. Blocking: executor threads."""
        if rid in self.extra and os.path.isdir(self.extra[rid][1]):
            path = self.extra[rid][1]
            return (lambda op, timeout=30, **a: fileops.do(path, True, op, a)), True
        if rid in self.local:
            path = self.local[rid]
            rw = rid == "backups"
            return (lambda op, timeout=30, **a: fileops.do(path, rw, op, a)), rw
        if rid == "home":
            return (lambda op, timeout=30, **a: self._helper("home", op, timeout, a)), True
        m = USB_ID.fullmatch(rid or "")
        if not m:
            raise OpError(404, "no such place")
        dev = m.group(1)
        r = self._usb(dev)
        if not r["mounted"]:
            self.mount(dev, who or ("jbweb", "-"))
            r = self._usb(dev)
        self.last[dev] = self.clock()

        def call(op, timeout=30, **a):
            self.last[dev] = self.clock()
            return self._helper(rid, op, timeout, a)
        return call, r["writable"]

    def _helper(self, rid, op, timeout, a):
        if self.link is None:
            raise HelperGone()
        return self.link.call(rid, op, timeout, **a)

    def note(self, who, text):
        """Log one change: who = (web|dav|jbweb, client address)."""
        self.hub.store.log("files", who[0], who[1], text)

    # ---- USB drives (executor) ----
    def _shared(self, busid):
        try:
            return os.path.basename(os.readlink(os.path.join(self.sys, "bus/usb/devices", busid, "driver"))) == "usbip-host"
        except OSError:
            return False

    def _verb(self, verb, who, what):
        code, out = self.root_verb(verb)
        self.note(who, "%s: %s" % (what, "ok" if code == 0 else "failed (exit %d) %s" % (code, out.strip()[:200])))
        if code != 0:
            raise OpError(409 if code == 3 else 502, out.strip() or "the root helper failed")
        return out

    def mount(self, dev, who, rw=False):
        with self.mlock:
            r = self._usb(dev)
            if self._shared(r["busid"]):
                raise OpError(409, "this drive is shared over USB/IP: stop sharing it first")
            if r["fstype"] not in FS_OK:
                raise OpError(415, "can't read this drive's format (%s)" % (r["fstype"] or "unknown"))
            if rw and not r["can_write"]:
                raise OpError(403, "%s drives are read-only here" % r["fstype"].upper())
            if r["mounted"] and (r["writable"] or not rw):
                return
            what = "%s %s %s" % ("make writable" if rw else "mount read-only", r["name"], dev)
            self._verb(("usb-mountrw-" if rw else "usb-mount-") + dev, who, what)
            self.last[dev] = self.clock()

    def unmount(self, dev, who, why=""):
        with self.mlock:
            r = self._usb(dev)
            if not r["mounted"]:
                return
            self._verb("usb-umount-" + dev, who, "unmount %s %s%s" % (r["name"], dev, why))
            self.last.pop(dev, None)

    def eject(self, dev, who):
        with self.mlock:
            r = self._usb(dev)
            self._verb("usb-eject-" + r["disk"], who, "eject %s %s" % (r["name"], r["disk"]))
            for k in [k for k in self.last if k.startswith(r["disk"])]:
                del self.last[k]

    def tick(self):
        """Unmount drives jbweb mounted that nobody used for idle_min."""
        now, limit = self.clock(), self.get_settings()["idle_min"] * self.minute
        for r in self.roots():
            if r["kind"] != "usb" or not r["mounted"]:
                continue
            seen = self.last.setdefault(r["dev"], now)   # mounted before this jbweb started: its clock starts now
            if now - seen >= limit:
                try:
                    self.unmount(r["dev"], ("jbweb", "idle"), ": no use for %d min" % self.get_settings()["idle_min"])
                except OpError as e:   # busy (a file still open): try again next tick
                    log.info("idle unmount of %s failed: %s", r["dev"], e.text)

    # ---- shared by the page and WebDAV ----
    async def run(self, fn, *args):
        return await asyncio.get_running_loop().run_in_executor(None, fn, *args)

    async def send_file(self, req, call, rel, attach=False):
        reply, fd = await self.run(lambda: call("read", path=rel))
        name = os.path.basename(rel.rstrip("/")) or "file"
        size = reply["size"]
        ext = os.path.splitext(name)[1].lower()
        ctype = "text/plain; charset=utf-8" if ext in ACTIVE else mimetypes.guess_type(name)[0] or "application/octet-stream"
        hdrs = [("Accept-Ranges", "bytes"), ("ETag", '"%s"' % reply["etag"]), ("Cache-Control", "no-store"),
                ("Last-Modified", email.utils.formatdate(reply["mtime"], usegmt=True)), FILE_CSP,
                ("Content-Disposition", disposition(name, attach))]
        rng = parse_range(req.headers.get("range"), size)
        if rng == "bad":
            os.close(fd)
            return Response(416, b"", None, [("Content-Range", "bytes */%d" % size)])
        if rng:
            a, b = rng
            return Response(206, b"", ctype, hdrs + [("Content-Range", "bytes %d-%d/%d" % (a, b, size))],
                            file=(fd, a, b - a + 1))
        return Response(200, b"", ctype, hdrs, file=(fd, 0, size))

    async def receive(self, req, call, rel, overwrite):
        """Stream the request body into rel (a temp file renamed into place at the end). True if rel is new."""
        cap = self.get_settings()["upload_max_mb"] * 1024 * 1024
        cl = req.headers.get("content-length", "")
        if cl.isdigit() and cl.isascii():
            if int(cl) > cap:
                raise OpError(413, "too big: the largest upload is %d MB (a setting)" % (cap >> 20))
            free = (await self.run(lambda: call("free")))[0].get("free")
            if free is not None and int(cl) > free:
                raise OpError(507, "not enough space: %s free" % size_text(free))
        reply, fd = await self.run(lambda: call("write", path=rel, overwrite=overwrite))
        tmp, done = reply["tmp"], False
        self.hub.app.transfers += 1   # the setup module's busy signal
        try:
            async for piece in iter_body(req.reader, req, cap, self.hub.app.body_timeout, req.writer):
                await self.run(_write_all, fd, piece)
            os.close(fd)
            fd = None
            res, _ = await self.run(lambda: call("commit", tmp=tmp, path=rel, overwrite=overwrite))
            done = True
            return res["created"]
        finally:
            self.hub.app.transfers -= 1
            if fd is not None:
                os.close(fd)
            if not done:
                try:
                    await self.run(lambda: call("abort", tmp=tmp))
                except (OpError, HelperGone):
                    pass

    # ---- the page's routes ----
    @staticmethod
    def _q(req):
        return dict(parse_qsl(req.query))

    @staticmethod
    def _body(req):
        b = req.json() if req.body else {}
        return b if isinstance(b, dict) else {}

    @staticmethod
    def _err(e):
        if isinstance(e, HelperGone):
            return Response.json({"err": GONE}, 503)
        return Response.json({"err": e.text}, e.status)

    async def _call(self, rid, who, op, **a):
        """One operation on a root -> reply; OpError/HelperGone for _err."""
        call, writable = await self.run(self.backend, rid, who)
        if op in fileops.WRITES and not writable:
            raise OpError(403, "read-only here")
        return (await self.run(lambda: call(op, timeout=600 if op in ("delete", "copy") else 30, **a)))[0]

    async def list_route(self, req):
        q, who = self._q(req), ("web", client_ip(req))
        try:
            call, writable = await self.run(self.backend, q.get("root"), who)
            reply = (await self.run(lambda: call("list", path=q.get("path", ""))))[0]
        except (OpError, HelperGone) as e:
            return self._err(e)
        return Response.json(dict(reply, writable=writable))

    async def get_route(self, req):
        q = self._q(req)
        try:
            call, _ = await self.run(self.backend, q.get("root"), ("web", client_ip(req)))
            return await self.send_file(req, call, q.get("path", ""), attach=q.get("dl") == "1")
        except (OpError, HelperGone) as e:
            return self._err(e)

    async def thumb_route(self, req):
        """A small image for the list: the EXIF thumbnail of a JPEG, or a small image itself; 404 otherwise."""
        q = self._q(req)
        rel = q.get("path", "")
        if os.path.splitext(rel)[1].lower() not in IMAGE:
            return Response.error(404)
        try:
            call, _ = await self.run(self.backend, q.get("root"), ("web", client_ip(req)))
            reply, fd = await self.run(lambda: call("read", path=rel))
        except (OpError, HelperGone) as e:
            return self._err(e)
        try:
            head = await self.run(os.pread, fd, 128 * 1024, 0)
            thumb = fileops.exif_thumb(head)
            if thumb is None and reply["size"] <= THUMB_MAX:
                thumb = head if reply["size"] <= len(head) else await self.run(os.pread, fd, THUMB_MAX, 0)
                ctype = mimetypes.guess_type(rel)[0] or "application/octet-stream"
            else:
                ctype = "image/jpeg"
        finally:
            os.close(fd)
        if thumb is None:
            return Response.error(404)
        return Response(200, thumb, ctype, [("Cache-Control", "private, max-age=300"), FILE_CSP])

    async def _write_op(self, req, op, text):
        b, who = self._body(req), ("web", client_ip(req))
        rid = b.get("root")
        try:
            for k in ("path", "to"):
                if k in b and not isinstance(b[k], str):
                    raise OpError(400, "bad path")
            if op == "move":
                name = b.get("name")
                if not fileops.name_ok(name):
                    raise OpError(400, "bad name")
                parent = "/".join(fileops.parts(b.get("path", ""))[:-1])
                args = {"path": b.get("path", ""), "to": (parent + "/" if parent else "") + name}
            elif op == "mkdir":
                if not fileops.name_ok(b.get("name")):
                    raise OpError(400, "bad name")
                base = "/".join(fileops.parts(b.get("path", "")))
                args = {"path": (base + "/" if base else "") + b["name"]}
            else:
                args = {"path": b.get("path", "")}
            await self._call(rid, who, op, **args)
        except (OpError, HelperGone) as e:
            self.note(who, "%s %s:%s failed: %s" % (text, rid, b.get("path", ""), getattr(e, "text", GONE)))
            return self._err(e)
        self.note(who, "%s %s:%s" % (text, rid, args["path"]) + (" -> " + args["to"] if "to" in args else ""))
        return Response.json({"ok": True})

    def mkdir_route(self, req):
        return self._write_op(req, "mkdir", "new folder")

    def rename_route(self, req):
        return self._write_op(req, "move", "rename")

    def delete_route(self, req):
        return self._write_op(req, "delete", "delete")

    async def upload_route(self, req):
        """POST /api/m/files/upload?root=&path=<folder>&name=<file>, the raw file as the body (streamed)."""
        q, who = self._q(req), ("web", client_ip(req))
        rid, name = q.get("root"), q.get("name")
        try:
            if not fileops.name_ok(name):
                raise OpError(400, "bad file name")
            base = "/".join(fileops.parts(q.get("path", "")))
            rel = (base + "/" if base else "") + name
            call, writable = await self.run(self.backend, rid, who)
            if not writable:
                raise OpError(403, "read-only here")
            if "transfer-encoding" not in req.headers and not req.headers.get("content-length", "").isdigit():
                raise OpError(411, "Content-Length required")
            await self.receive(req, call, rel, overwrite=False)
        except (OpError, HelperGone) as e:
            self.note(who, "upload %s:%s failed: %s" % (rid, q.get("path", ""), getattr(e, "text", GONE)))
            return self._err(e)
        self.note(who, "upload %s:%s (%s)" % (rid, rel, size_text(int(req.headers.get("content-length", "0") or 0))))
        return Response.json({"ok": True})

    async def _drive(self, req, fn, *extra):
        b, who = self._body(req), ("web", client_ip(req))
        m = USB_ID.fullmatch(str(b.get("root", "")))
        if not m:
            return Response.json({"err": "not a USB drive"}, 400)
        try:
            await self.run(fn, m.group(1), who, *extra)
        except OpError as e:
            return self._err(e)
        return Response.json({"ok": True})

    def mount_route(self, req):
        return self._drive(req, self.mount)

    def writable_route(self, req):
        return self._drive(req, self.mount, True)

    def unmount_route(self, req):
        return self._drive(req, self.unmount)

    def eject_route(self, req):
        return self._drive(req, self.eject)


MODULE = Files
