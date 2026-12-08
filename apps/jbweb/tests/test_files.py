"""Files: path-escape refusals, the pi helper's file operations against a temp dir (the real jbweb-files process
over the real socket), the page API (list, download with Range, streamed upload, new folder, rename, delete, CSRF,
read-only roots), USB drives from a fake /sys/block (mount verbs and their checks, idle unmount, eject), the
USB/IP <-> mount exclusion, thumbnails and the log."""
import asyncio
import json
import os
import struct
import socket
import subprocess
import sys
import tracemalloc
import types
import unittest
from unittest import mock

from jbweb import fileops
from jbweb.fileops import OpError
from jbweb.filelink import FilesLink
from jbweb.modules.files import Files, parse_range
from jbweb.modules.usbip import Usbip
from jbweb.usbmap import usb_disks
from tests.test_modules import Base, call, jcall
from tests.test_server import raw
from tests.util import until

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HELPER = os.path.join(APP, "packaging", "jbweb-files")
USBPATH = "devices/platform/soc/3f980000.usb/usb1/1-1/1-1.2/1-1.2:1.0/host0/target0:0:0/0:0:0:0/block/sda"


def wr(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def make_drive(sysroot, udev, parts=(("sda1", "8:1", "vfat", "ESD-USB"),)):
    """A SanDisk on USB-A (bus 1-1.2) as sda with partitions, plus the SD card (mmcblk0, not USB)."""
    d = os.path.join(sysroot, USBPATH)
    wr(os.path.join(d, "dev"), "8:0\n")
    wr(os.path.join(d, "size"), "60063744\n")
    wr(os.path.join(d, "device/vendor"), " USB    \n")
    wr(os.path.join(d, "device/model"), "SanDisk 3.2Gen1\n")
    wr(os.path.join(d, "device/delete"), "")
    for dev, devno, fs, label in parts:
        wr(os.path.join(d, dev, "dev"), devno + "\n")
        wr(os.path.join(d, dev, "size"), "60061696\n")
        wr(os.path.join(d, dev, "partition"), "1\n")
        wr(os.path.join(udev, "b" + devno), "E:ID_FS_TYPE=%s\nE:ID_FS_LABEL=%s\n" % (fs, label))
    os.makedirs(os.path.join(sysroot, "block"), exist_ok=True)
    os.symlink(os.path.join("..", USBPATH), os.path.join(sysroot, "block", "sda"))
    mmc = os.path.join(sysroot, "devices/platform/soc/3f202000.mmc/mmc_host/mmc0/mmc0:aaaa/block/mmcblk0")
    wr(os.path.join(mmc, "dev"), "179:0\n")
    os.symlink(os.path.relpath(mmc, os.path.join(sysroot, "block")), os.path.join(sysroot, "block", "mmcblk0"))
    usbdev = os.path.join(sysroot, "bus/usb/devices/1-1.2")
    os.makedirs(os.path.join(sysroot, "bus/usb/drivers/usb-storage"), exist_ok=True)
    os.makedirs(os.path.join(sysroot, "bus/usb/drivers/usbip-host"), exist_ok=True)
    os.makedirs(usbdev, exist_ok=True)
    os.symlink(os.path.join(sysroot, "bus/usb/drivers/usb-storage"), os.path.join(usbdev, "driver"))


def exif_jpeg(thumb):
    """A JPEG head with an EXIF APP1 whose IFD1 points at thumb (little-endian TIFF)."""
    ifd0 = struct.pack("<H", 0) + struct.pack("<I", 8 + 2 + 4)          # no tags, next IFD right after
    ifd1_at = 8 + len(ifd0)
    data_at = ifd1_at + 2 + 2 * 12 + 4
    ifd1 = struct.pack("<H", 2) + struct.pack("<HHII", 0x201, 4, 1, data_at) + struct.pack("<HHII", 0x202, 4, 1, len(thumb)) \
        + struct.pack("<I", 0)
    tiff = b"II*\x00" + struct.pack("<I", 8) + ifd0 + ifd1 + thumb
    app1 = b"Exif\x00\x00" + tiff
    return b"\xff\xd8" + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xda\x00\x02" + b"\x00" * 100


class FileopsTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.t = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.t.name, "root")
        os.makedirs(os.path.join(self.root, "docs"))
        wr(os.path.join(self.root, "docs/a.txt"), "hello")
        wr(os.path.join(self.t.name, "secret"), "outside")
        os.symlink(os.path.join(self.t.name, "secret"), os.path.join(self.root, "out"))
        os.symlink("/", os.path.join(self.root, "slash"))
        os.symlink("docs/a.txt", os.path.join(self.root, "inside"))

    def tearDown(self):
        self.t.cleanup()

    def refused(self, op, **a):
        with self.assertRaises(OpError) as c:
            fileops.do(self.root, True, op, a)
        return c.exception.status

    def test_dotdot_absolute_and_nul_refused(self):
        for p in ("..", "../secret", "docs/../../secret", "/etc/passwd", "docs/./a.txt", "a\x00b"):
            self.assertEqual(self.refused("read", path=p), 400, p)
            self.assertEqual(self.refused("list", path=p), 400, p)
        self.assertEqual(self.refused("move", path="docs/a.txt", to="../x"), 400)
        self.assertEqual(self.refused("write", path="/tmp/x"), 400)

    def test_symlink_escape_refused_inside_link_followed(self):
        for p in ("out", "slash", "slash/etc/passwd"):
            self.assertEqual(self.refused("read", path=p), 403, p)
        self.assertEqual(self.refused("write", path="slash/x", overwrite=True), 403)
        self.assertEqual(self.refused("delete", path="out"), 403)
        names = [e["name"] for e in fileops.do(self.root, False, "list", {"path": ""})[0]["entries"]]
        self.assertEqual(names, ["docs", "inside"])   # links that lead out are not listed
        reply, fd = fileops.do(self.root, False, "read", {"path": "inside"})
        try:
            self.assertEqual(os.read(fd, 10), b"hello")
        finally:
            os.close(fd)

    def test_never_the_filesystem_root_and_read_only(self):
        with self.assertRaises(OpError):
            fileops.do("/", False, "list", {"path": ""})
        for op in ("mkdir", "delete", "move", "write"):
            with self.assertRaises(OpError) as c:
                fileops.do(self.root, False, op, {"path": "docs/x", "to": "y"})
            self.assertEqual(c.exception.status, 403)
        self.assertEqual(self.refused("delete", path=""), 403)   # never the root itself

    def test_range_and_exif(self):
        self.assertEqual(parse_range("bytes=0-9", 100), (0, 9))
        self.assertEqual(parse_range("bytes=90-", 100), (90, 99))
        self.assertEqual(parse_range("bytes=-10", 100), (90, 99))
        self.assertEqual(parse_range("bytes=95-200", 100), (95, 99))
        self.assertEqual(parse_range("bytes=100-", 100), "bad")
        self.assertIsNone(parse_range("bytes=0-1,5-6", 100))
        self.assertIsNone(parse_range(None, 100))
        th = b"\xff\xd8tiny-thumb\xff\xd9"
        self.assertEqual(fileops.exif_thumb(exif_jpeg(th)), th)
        self.assertIsNone(fileops.exif_thumb(b"\xff\xd8\xff\xda\x00\x02"))
        self.assertIsNone(fileops.exif_thumb(b"not a jpeg"))


class FilesBase(Base):
    known = {"files": ("Files", False)}

    def loader(self, mid):
        self.mod = Files(self.sysroot, self.udev, self.mi, self.media, root_verb=self.verb, link=self.link,
                         clock=lambda: self.now)
        return self.mod

    async def asyncSetUp(self):
        await super().asyncSetUp()
        d = self.d.name
        self.sysroot, self.udev, self.mi, self.media = (os.path.join(d, x) for x in ("sys", "udev", "mountinfo", "media"))
        self.home = os.path.join(d, "home")
        os.makedirs(os.path.join(self.home, "Docs"))
        os.makedirs(self.media)
        wr(os.path.join(self.home, "Docs/notes.txt"), "0123456789")
        wr(self.mi, "")
        make_drive(self.sysroot, self.udev)
        self.now, self.verbs, self.verb_fail = 1000.0, [], None
        self.link = FilesLink(os.path.join(d, "files.sock"), os.getuid(), group=None)
        self.link.start()
        env = dict(os.environ, JBW_TEST="1", JBW_FILES_SOCK=self.link.path, JBW_LIB=APP, JBW_HOME=self.home,
                   JBW_MEDIA=self.media, JBW_MOUNTINFO=self.mi, JBW_RETRY="0.05")
        self.proc = subprocess.Popen([sys.executable, HELPER], env=env)
        await until(lambda: self.link.connected)
        self.mods.load()

    async def asyncTearDown(self):
        self.proc.kill()
        self.proc.wait()
        self.link.close()
        await super().asyncTearDown()

    def verb(self, v):
        """The root helper against the fake mount table."""
        self.verbs.append(v)
        if self.verb_fail:
            return self.verb_fail
        dev = v.rsplit("-", 1)[1]
        with open(self.mi) as f:
            lines = [ln for ln in f if " /dev/%s " % dev not in ln]
        mp = os.path.join(self.media, "ESD-USB")
        if v.startswith("usb-mount"):
            os.makedirs(mp, exist_ok=True)
            lines.append("36 25 8:1 / %s %s,nosuid,nodev,noexec shared:1 - vfat /dev/%s rw\n"
                         % (mp, "rw" if v.startswith("usb-mountrw-") else "ro", dev))
        elif v.startswith("usb-eject-"):
            lines = []
            os.unlink(os.path.join(self.sysroot, "block", dev))
        with open(self.mi, "w") as f:
            f.writelines(lines)
        return 0, "ok"

    def flog(self):
        return [(r["who"], r["src"], r["text"]) for r in self.store.log_get(kind="files")][::-1]


class HelperTest(FilesBase):
    def op(self, rid, op, **a):
        return self.link.call(rid, op, **a)

    async def test_helper_ops_against_a_temp_dir(self):
        run = lambda *a, **k: asyncio.get_running_loop().run_in_executor(None, lambda: self.op(*a, **k))
        names = [e["name"] for e in (await run("home", "list", path=""))[0]["entries"]]
        self.assertEqual(names, ["Docs"])
        await run("home", "mkdir", path="Docs/new")
        reply, fd = await run("home", "write", path="Docs/up.bin")   # the helper hands jbweb an open file
        os.write(fd, b"abc")
        os.close(fd)
        self.assertTrue(reply["tmp"].startswith("Docs/.jbw-up-"))
        self.assertEqual([e["name"] for e in (await run("home", "list", path="Docs"))[0]["entries"]], ["new", "notes.txt"])
        self.assertTrue((await run("home", "commit", tmp=reply["tmp"], path="Docs/up.bin"))[0]["created"])
        await run("home", "copy", path="Docs/up.bin", to="Docs/new/copy.bin")
        await run("home", "move", path="Docs/new", to="Moved")
        with open(os.path.join(self.home, "Moved/copy.bin"), "rb") as f:
            self.assertEqual(f.read(), b"abc")
        reply, fd = await run("home", "read", path="Moved/copy.bin")
        self.assertEqual((reply["size"], os.read(fd, 9)), (3, b"abc"))
        os.close(fd)
        await run("home", "delete", path="Moved")
        self.assertFalse(os.path.exists(os.path.join(self.home, "Moved")))
        os.symlink("/etc", os.path.join(self.home, "etc"))
        for a in ({"path": "../x"}, {"path": "/etc/passwd"}, {"path": "etc/passwd"}):
            with self.assertRaises(OpError):
                await run("home", "read", **a)
        with self.assertRaises(OpError) as c:   # the helper knows its own roots: no paths, no jbweb's photos
            await run("photos", "list", path="")
        self.assertEqual(c.exception.status, 403)
        with self.assertRaises(OpError) as c:
            await run("usb-sda1", "list", path="")   # not mounted
        self.assertEqual(c.exception.status, 409)
        with self.assertRaises(OpError) as c:
            await run("usb-mmcblk0p2", "list", path="")
        self.assertEqual(c.exception.status, 403)

    async def test_helper_gone_is_503(self):
        self.proc.kill()
        self.proc.wait()
        st, j = await jcall(self.port, "GET", "/api/m/files/list?root=home&path=")
        self.assertEqual(st, 503)
        self.assertIn("jbweb-files", j["err"])


class PageTest(FilesBase):
    async def test_roots_named_by_socket_sd_card_never(self):
        st, j = await jcall(self.port, "GET", "/api/m/files/status")
        self.assertEqual(st, 200)
        ids = [(r["id"], r["name"], r["writable"]) for r in j["roots"]]
        self.assertEqual(ids, [("home", "Home (pi)", True), ("photos", "Camera photos", False), ("logs", "jbweb logs", False),
                               ("usb-sda1", "USB-A: SanDisk 3.2Gen1 31 GB", False)])
        self.assertTrue(j["helper"])
        self.assertEqual(j["upload_max_mb"], 2048)
        self.assertEqual(usb_disks(self.sysroot, self.udev)[0]["busid"], "1-1.2")

    async def test_extra_root_once_its_folder_exists(self):
        """An add-on's FILE_ROOTS entry: no root until its folder exists, then read-write by jbweb."""
        from jbweb.modules import FILE_ROOTS
        FILE_ROOTS.append({"id": "addon", "name": "Add-on backups", "dir": "addon-backups"})
        self.addCleanup(FILE_ROOTS.pop)
        self.mods.disable("files")
        self.mods.enable("files")
        st, j = await jcall(self.port, "GET", "/api/m/files/status")
        self.assertNotIn("addon", [r["id"] for r in j["roots"]])
        self.assertEqual((await jcall(self.port, "GET", "/api/m/files/list?root=addon&path="))[0], 404)
        rb = os.path.join(self.cfg.state, "addon-backups")
        os.makedirs(rb, 0o700)
        with open(os.path.join(rb, "N1_20261128-010203_full.pb"), "wb") as f:
            f.write(b"cfg")
        st, j = await jcall(self.port, "GET", "/api/m/files/status")
        self.assertIn(("addon", "Add-on backups", True), [(r["id"], r["name"], r["writable"]) for r in j["roots"]])
        st, j = await jcall(self.port, "GET", "/api/m/files/list?root=addon&path=")
        self.assertEqual((st, [e["name"] for e in j["entries"]]), (200, ["N1_20261128-010203_full.pb"]))

    async def test_list_download_range(self):
        st, j = await jcall(self.port, "GET", "/api/m/files/list?root=home&path=Docs")
        self.assertEqual((st, j["writable"], [e["name"] for e in j["entries"]]), (200, True, ["notes.txt"]))
        st, h, b = await call(self.port, "GET", "/api/m/files/get?root=home&path=Docs/notes.txt&dl=1")
        self.assertEqual((st, b), (200, b"0123456789"))
        self.assertIn("attachment", h["content-disposition"])
        self.assertIn("sandbox", h["content-security-policy"])   # never runs as a page in jbweb's origin
        r = b"GET /api/m/files/get?root=home&path=Docs/notes.txt HTTP/1.1\r\nHost: 127.0.0.1\r\nRange: bytes=2-4\r\nConnection: close\r\n\r\n"
        st, h, b = await raw(self.port, r)
        self.assertEqual((st, b, h["content-range"]), (206, b"234", "bytes 2-4/10"))
        st, _, _ = await raw(self.port, r.replace(b"2-4", b"50-"))
        self.assertEqual(st, 416)
        st, j = await jcall(self.port, "GET", "/api/m/files/list?root=home&path=../..")
        self.assertEqual(st, 400)

    def head(self, path, name, n, csrf="x", root="home"):
        hdr = "Host: 127.0.0.1\r\nConnection: close\r\nContent-Length: %d\r\n" % n
        if csrf:
            hdr += "X-JBW-CSRF: %s\r\n" % csrf
        return ("POST /api/m/files/upload?root=%s&path=%s&name=%s HTTP/1.1\r\n%s\r\n" % (root, path, name, hdr)).encode()

    async def upload(self, path, name, body, csrf="x", root="home", length=None):
        """length: announce that Content-Length but send no body (refusals answer before reading it)."""
        st, _, b = await raw(self.port, self.head(path, name, len(body) if length is None else length, csrf, root)
                             + (body if length is None else b""), timeout=30)
        return st, json.loads(b or b"{}")

    def send_file(self, head, path):
        """A client in a thread that sends the body with sendfile: no Python copy of it to trace."""
        with socket.create_connection(("127.0.0.1", self.port)) as s, open(path, "rb") as f:
            s.sendall(head)
            s.sendfile(f)
            buf = b""
            while True:
                got = s.recv(65536)
                if not got:
                    break
                buf += got
        return int(buf.split(b" ")[1]), json.loads(buf.partition(b"\r\n\r\n")[2] or b"{}")

    async def test_upload_streams_in_pieces_never_whole(self):
        big = os.urandom(64 * 1024) * 64   # 4 MB
        src = os.path.join(self.d.name, "src.bin")
        with open(src, "wb") as f:
            f.write(big)
        writes = []
        real = os.write
        tracemalloc.start()
        try:
            with mock.patch("jbweb.modules.files.os.write", lambda fd, b: writes.append(len(b)) or real(fd, b)):
                st, j = await asyncio.get_running_loop().run_in_executor(
                    None, self.send_file, self.head("Docs", "big.bin", len(big)), src)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual((st, j), (200, {"ok": True}))
        with open(os.path.join(self.home, "Docs/big.bin"), "rb") as f:
            self.assertEqual(f.read(), big)
        self.assertGreaterEqual(len(writes), 64)
        self.assertLessEqual(max(writes), 64 * 1024)
        self.assertLess(peak, 2 * 1024 * 1024, "the body was buffered")   # the test's own 4 MB is not traced
        self.assertIn(("web", "127.0.0.1", "upload home:Docs/big.bin (4 MB)"), self.flog())
        st, j = await self.upload("Docs", "big.bin", b"again")
        self.assertEqual(st, 412)   # never overwrites from the page
        st, j = await self.upload("Docs", "../x", b"x")
        self.assertEqual(st, 400)
        self.assertEqual(sorted(os.listdir(os.path.join(self.home, "Docs"))), ["big.bin", "notes.txt"])   # no temp left

    async def test_upload_cap_and_csrf(self):
        st, _ = await self.upload("Docs", "a.txt", b"x", csrf=None)
        self.assertEqual(st, 403)
        st, _ = await jcall(self.port, "POST", "/api/m/files/settings", {"upload_max_mb": 1})
        self.assertEqual(st, 200)
        st, j = await self.upload("Docs", "two.bin", b"", length=1024 * 1024 + 1)
        self.assertEqual(st, 413)
        self.assertIn("largest upload is 1 MB", j["err"])
        for path, body in (("mkdir", {"root": "home", "path": "", "name": "x"}), ("delete", {"root": "home", "path": "Docs"}),
                           ("rename", {"root": "home", "path": "Docs", "name": "y"}), ("eject", {"root": "usb-sda1"})):
            st, _ = await jcall(self.port, "POST", "/api/m/files/" + path, body, csrf=None)
            self.assertEqual(st, 403, path)
        self.assertTrue(os.path.isdir(os.path.join(self.home, "Docs")))

    async def test_mkdir_rename_delete_logged(self):
        self.assertEqual(await jcall(self.port, "POST", "/api/m/files/mkdir", {"root": "home", "path": "Docs", "name": "Sub"}),
                         (200, {"ok": True}))
        self.assertEqual((await jcall(self.port, "POST", "/api/m/files/rename",
                                      {"root": "home", "path": "Docs/notes.txt", "name": "n2.txt"}))[0], 200)
        self.assertEqual((await jcall(self.port, "POST", "/api/m/files/rename",
                                      {"root": "home", "path": "Docs/n2.txt", "name": "../../x"}))[0], 400)
        self.assertEqual((await jcall(self.port, "POST", "/api/m/files/delete", {"root": "home", "path": "Docs/Sub"}))[0], 200)
        self.assertEqual(sorted(os.listdir(os.path.join(self.home, "Docs"))), ["n2.txt"])
        texts = [t for _, _, t in self.flog()]
        self.assertEqual(texts[:2], ["new folder home:Docs/Sub", "rename home:Docs/notes.txt -> Docs/n2.txt"])
        self.assertIn("failed: '.' and '..' are not allowed", texts[2])
        self.assertEqual(texts[3], "delete home:Docs/Sub")

    async def test_read_only_roots_refuse_writes(self):
        wr(os.path.join(self.d.name, "camera/2026-11-27/101500.jpg"), "jpeg")
        st, j = await jcall(self.port, "GET", "/api/m/files/list?root=photos&path=2026-11-27")
        self.assertEqual((st, j["writable"], [e["name"] for e in j["entries"]]), (200, False, ["101500.jpg"]))
        for path, body in (("mkdir", {"root": "photos", "path": "", "name": "x"}),
                           ("delete", {"root": "photos", "path": "2026-11-27/101500.jpg"}),
                           ("rename", {"root": "logs", "path": "a", "name": "b"})):
            st, j = await jcall(self.port, "POST", "/api/m/files/" + path, body)
            self.assertEqual(st, 403, path)
        st, _ = await self.upload("", "x.txt", b"x", root="photos")
        self.assertEqual(st, 403)
        self.assertTrue(os.path.exists(os.path.join(self.d.name, "camera/2026-11-27/101500.jpg")))

    async def test_thumbnail_from_exif(self):
        th = b"\xff\xd8tiny\xff\xd9"
        with open(os.path.join(self.home, "p.jpg"), "wb") as f:
            f.write(exif_jpeg(th) + os.urandom(300 * 1024))
        st, h, b = await call(self.port, "GET", "/api/m/files/thumb?root=home&path=p.jpg")
        self.assertEqual((st, b, h["content-type"]), (200, th, "image/jpeg"))
        st, _, _ = await call(self.port, "GET", "/api/m/files/thumb?root=home&path=Docs/notes.txt")
        self.assertEqual(st, 404)


class DriveTest(FilesBase):
    async def test_usb_mounts_read_only_on_first_use_then_writable_and_idle(self):
        st, j = await jcall(self.port, "GET", "/api/m/files/list?root=usb-sda1&path=")
        self.assertEqual((st, j["writable"], j["entries"]), (200, False, []))
        self.assertEqual(self.verbs, ["usb-mount-sda1"])
        st, j = await jcall(self.port, "POST", "/api/m/files/mkdir", {"root": "usb-sda1", "path": "", "name": "x"})
        self.assertEqual(st, 403)   # read-only mount: jbweb refuses before the kernel would
        st, _ = await jcall(self.port, "POST", "/api/m/files/writable", {"root": "usb-sda1"})
        self.assertEqual(st, 200)
        self.assertEqual(self.verbs[-1], "usb-mountrw-sda1")
        st, _ = await jcall(self.port, "POST", "/api/m/files/mkdir", {"root": "usb-sda1", "path": "", "name": "x"})
        self.assertEqual(st, 200)
        self.assertTrue(os.path.isdir(os.path.join(self.media, "ESD-USB/x")))
        self.now += 14 * 60
        await asyncio.get_running_loop().run_in_executor(None, self.mod.tick)
        self.assertEqual(self.verbs[-1], "usb-mountrw-sda1")
        self.now += 61
        await asyncio.get_running_loop().run_in_executor(None, self.mod.tick)
        self.assertEqual(self.verbs[-1], "usb-umount-sda1")
        log = self.flog()
        self.assertEqual(log[0][:2], ("web", "127.0.0.1"))
        self.assertIn("mount read-only USB-A: SanDisk 3.2Gen1 31 GB sda1: ok", log[0][2])
        self.assertIn("failed: read-only here", log[1][2])
        self.assertIn("make writable", log[2][2])
        self.assertEqual(log[-1][:2], ("jbweb", "idle"))
        self.assertIn("unmount", log[-1][2])

    async def test_mount_verbs_checked_in_jbweb(self):
        for body in ({"root": "usb-mmcblk0p1"}, {"root": "usb-sda1;reboot"}, {"root": "home"}, {"root": "usb-../sda"}):
            st, _ = await jcall(self.port, "POST", "/api/m/files/mount", body)
            self.assertEqual(st, 400, body)
        st, _ = await jcall(self.port, "POST", "/api/m/files/mount", {"root": "usb-sdb1"})
        self.assertEqual(st, 404)   # not plugged in
        st, _ = await jcall(self.port, "GET", "/api/m/files/list?root=usb-mmcblk0&path=")
        self.assertEqual(st, 404)
        self.assertEqual(self.verbs, [])

    async def test_ntfs_read_only_and_unknown_formats(self):
        wr(os.path.join(self.udev, "b8:1"), "E:ID_FS_TYPE=ntfs\n")
        st, j = await jcall(self.port, "POST", "/api/m/files/writable", {"root": "usb-sda1"})
        self.assertEqual(st, 403)
        wr(os.path.join(self.udev, "b8:1"), "E:ID_FS_TYPE=btrfs\n")
        st, j = await jcall(self.port, "POST", "/api/m/files/mount", {"root": "usb-sda1"})
        self.assertEqual(st, 415)
        self.assertEqual(self.verbs, [])

    async def test_eject(self):
        await jcall(self.port, "GET", "/api/m/files/list?root=usb-sda1&path=")
        st, _ = await jcall(self.port, "POST", "/api/m/files/eject", {"root": "usb-sda1"})
        self.assertEqual(st, 200)
        self.assertEqual(self.verbs[-1], "usb-eject-sda")
        st, j = await jcall(self.port, "GET", "/api/m/files/status")
        self.assertEqual([r["id"] for r in j["roots"]], ["home", "photos", "logs"])
        self.assertIn("eject USB-A: SanDisk 3.2Gen1 31 GB sda: ok", self.flog()[-1][2])

    async def test_helper_failure_reported_and_logged(self):
        self.verb_fail = (3, "refused: unsupported filesystem 'none'")
        st, j = await jcall(self.port, "POST", "/api/m/files/mount", {"root": "usb-sda1"})
        self.assertEqual((st, j["err"]), (409, "refused: unsupported filesystem 'none'"))
        self.assertIn("failed (exit 3)", self.flog()[-1][2])

    async def test_shared_over_usbip_never_mounted(self):
        drv = os.path.join(self.sysroot, "bus/usb/devices/1-1.2/driver")
        os.unlink(drv)
        os.symlink(os.path.join(self.sysroot, "bus/usb/drivers/usbip-host"), drv)
        st, j = await jcall(self.port, "POST", "/api/m/files/mount", {"root": "usb-sda1"})
        self.assertEqual(st, 409)
        self.assertIn("USB/IP", j["err"])
        self.assertEqual(self.verbs, [])

    async def test_usbip_refuses_a_mounted_drive(self):
        u = Usbip(self.sysroot, root_verb=lambda v: (0, "ok"), mountinfo=self.mi)
        u.hub = types.SimpleNamespace(store=self.store, log=lambda *a: None, ctl=types.SimpleNamespace(cmd=lambda line: (True, "")))
        wr(os.path.join(self.sysroot, "bus/usb/devices/1-1.2/idVendor"), "0781\n")
        wr(os.path.join(self.sysroot, "bus/usb/devices/1-1.2/idProduct"), "5581\n")
        await jcall(self.port, "GET", "/api/m/files/list?root=usb-sda1&path=")   # mounts it
        res, st = u._share("1-1.2", "10.77.0.5")
        self.assertEqual(st, 409)
        self.assertIn("mounted", res["err"])
        await asyncio.get_running_loop().run_in_executor(None, self.mod.unmount, "sda1", ("web", "x"))
        res, st = u._share("1-1.2", "10.77.0.5")
        self.assertEqual(st, 200)


if __name__ == "__main__":
    unittest.main()
