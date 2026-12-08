"""The backup server: the FTP server's protocol (packaging/jbweb-ftp, in a thread on a free port), the root helper's
backup-passwd / ftp-start / ftp-stop verbs against fake chpasswd, ip and systemctl, the Backups module's API (status,
FTP start/stop and auto-off, the password request file, CSRF) and the Files page's Backups place."""
import ftplib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

from jbweb.modules.backups import Backups, candidates
from jbweb.modules.files import Files
from tests.test_files import FilesBase
from tests.test_modules import Base, call, jcall

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FTP = os.path.join(APP, "packaging", "jbweb-ftp")
SCRIPT = os.path.join(APP, "packaging", "jbweb-script")
spec = spec_from_loader("jbweb_ftp", SourceFileLoader("jbweb_ftp", FTP))
ftpd = module_from_spec(spec)
spec.loader.exec_module(ftpd)

IP_JSON = json.dumps([
    {"ifname": "lo", "addr_info": [{"family": "inet", "local": "127.0.0.1", "prefixlen": 8}]},
    {"ifname": "wlan0", "addr_info": [{"family": "inet", "local": "198.51.100.24", "prefixlen": 24}]},
    {"ifname": "eth0", "addr_info": [{"family": "inet", "local": "192.0.2.250", "prefixlen": 24}]},
    {"ifname": "eth0.20", "addr_info": [{"family": "inet", "local": "10.20.0.250", "prefixlen": 24}]},
    {"ifname": "eth0.30", "addr_info": [{"family": "inet", "local": "198.51.100.99", "prefixlen": 24}]},   # = the Wi-Fi LAN
    {"ifname": "ap0", "addr_info": [{"family": "inet", "local": "10.77.0.1", "prefixlen": 24}]},
    {"ifname": "tailscale0", "addr_info": [{"family": "inet", "local": "100.64.0.2", "prefixlen": 32}]}])


def make_hash(pw, path):
    import hashlib
    salt = os.urandom(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=1024, r=8, p=1, dklen=32)
    with open(path, "w") as f:
        f.write("scrypt$1024$8$1$%s$%s\n" % (salt.hex(), h.hex()))


class FtpTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        T = self.t.name
        self.root = os.path.join(T, "files")
        os.makedirs(os.path.join(self.root, "sub"))
        with open(os.path.join(T, "secret"), "w") as f:
            f.write("outside")
        os.symlink(os.path.join(T, "secret"), os.path.join(self.root, "out"))
        make_hash("radio-pass-1", os.path.join(T, "hash"))
        self.saved = {k: getattr(ftpd, k) for k in ("ROOT", "LOG", "HASH", "PASV", "FAIL_DELAY", "ECHO")}
        ftpd.ROOT, ftpd.LOG, ftpd.HASH, ftpd.FAIL_DELAY, ftpd.ECHO = self.root, os.path.join(T, "ftp.log"), os.path.join(T, "hash"), 0, False
        ftpd.PASV = range(52100, 52110)
        self.srv = ftpd.Server(("127.0.0.1", 0), ftpd.Session)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        for k, v in self.saved.items():
            setattr(ftpd, k, v)
        self.t.cleanup()

    def ftp(self, user="jbbackup", pw="radio-pass-1"):
        c = ftplib.FTP()
        c.connect("127.0.0.1", self.port, timeout=10)
        if user:
            try:
                c.login(user, pw)
            except ftplib.error_perm:
                c.close()
                raise
        return c

    def log(self):
        with open(ftpd.LOG) as f:
            return f.read()

    def test_login_ok_wrong_password_other_user_anonymous(self):
        c = self.ftp()
        self.assertEqual(c.pwd(), "/")
        c.quit()
        for user, pw in (("jbbackup", "wrong-pass"), ("pi", "radio-pass-1"), ("anonymous", "a@b"), ("ftp", "")):
            with self.assertRaises(ftplib.error_perm, msg=user):
                self.ftp(user, pw)
        log = self.log()
        self.assertIn("login jbbackup from 127.0.0.1", log)
        self.assertIn("login refused: anonymous from 127.0.0.1", log)
        self.assertIn("login refused: 'pi' from 127.0.0.1", log)
        c = self.ftp(user=None)
        self.assertTrue(c.sendcmd("SYST").startswith("215"))
        with self.assertRaises(ftplib.error_perm) as e:   # nothing before a login
            c.sendcmd("PWD")
        self.assertTrue(str(e.exception).startswith("530"))
        c.close()

    def test_three_failures_disconnect(self):
        c = self.ftp(user=None)
        for _ in range(3):
            c.sendcmd("USER jbbackup")
            with self.assertRaises(ftplib.error_perm):
                c.sendcmd("PASS nope")
        with self.assertRaises((EOFError, OSError)):
            c.sendcmd("NOOP")
        c.close()

    def test_pasv_at_the_local_address_and_epsv(self):
        c = self.ftp()
        r = c.sendcmd("PASV")
        h = re.search(r"\((\d+),(\d+),(\d+),(\d+),(\d+),(\d+)\)", r).groups()
        self.assertEqual(".".join(h[:4]), "127.0.0.1")
        self.assertIn(int(h[4]) * 256 + int(h[5]), ftpd.PASV)
        r = c.sendcmd("EPSV")
        self.assertRegex(r, r"^229 .*\(\|\|\|5210\d\|\)$")
        self.assertTrue(c.sendcmd("TYPE I").startswith("200"))
        c.quit()

    def test_stor_retr_round_trip_list_size_dele(self):
        c = self.ftp()
        data = os.urandom(200_000)
        c.storbinary("STOR site-20261128.cfg", io.BytesIO(data))
        got = io.BytesIO()
        c.retrbinary("RETR site-20261128.cfg", got.write)
        self.assertEqual(got.getvalue(), data)
        self.assertEqual(c.size("site-20261128.cfg"), 200_000)
        with open(os.path.join(self.root, "site-20261128.cfg"), "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertFalse([n for n in os.listdir(self.root) if n.startswith(".jbw-up-")], "no temp file left")
        lines = []
        c.retrlines("LIST", lines.append)
        self.assertEqual(len(lines), 2)   # sub, the backup; never the link that leads out
        self.assertRegex(lines[0], r"^-rw-[rw-]{2}-r-- 1 ftp ftp +200000 [A-Z][a-z]{2} [ \d]\d \d\d:\d\d site-20261128\.cfg$")
        self.assertRegex(lines[1], r"^d[rwx-]{9} 1 ftp ftp +\d+ [A-Z][a-z]{2} [ \d]\d \d\d:\d\d sub$")
        self.assertEqual(sorted(c.nlst()), ["site-20261128.cfg", "sub"])
        c.mkd("sub/deeper")
        c.cwd("sub")
        self.assertEqual(c.pwd(), "/sub")
        c.storbinary("STOR deeper/x.cfg", io.BytesIO(b"abc"))
        c.cwd("..")
        c.delete("site-20261128.cfg")
        self.assertFalse(os.path.exists(os.path.join(self.root, "site-20261128.cfg")))
        c.quit()
        log = self.log()
        self.assertRegex(log, r"upload /site-20261128\.cfg \(200000 bytes\) by 127\.0\.0\.1")
        self.assertRegex(log, r"download /site-20261128\.cfg \(200000 bytes\) by 127\.0\.0\.1")
        self.assertRegex(log, r"delete /site-20261128\.cfg by 127\.0\.0\.1")
        self.assertIn("upload /sub/deeper/x.cfg (3 bytes)", log)

    def test_path_escape_refused(self):
        c = self.ftp()
        c.cwd("../../..")   # ".." stops at the top
        self.assertEqual(c.pwd(), "/")
        for cmd in ("RETR out", "RETR ../secret", "RETR /../secret", "SIZE out", "CWD out", "RETR //etc/passwd", "DELE out"):
            with self.assertRaises(ftplib.error_perm, msg=cmd):
                if cmd.startswith("RETR"):
                    c.retrbinary(cmd, lambda b: None)
                else:
                    c.sendcmd(cmd)
        c.storbinary("STOR ../escape.cfg", io.BytesIO(b"x"))   # "/escape.cfg": inside the root
        c.quit()
        self.assertTrue(os.path.exists(os.path.join(self.root, "escape.cfg")))
        self.assertFalse(os.path.exists(os.path.join(self.t.name, "escape.cfg")))
        self.assertTrue(os.path.exists(os.path.join(self.t.name, "secret")))

    def test_active_mode_only_to_the_client(self):
        c = self.ftp()
        with self.assertRaises(ftplib.error_perm):
            c.sendcmd("PORT 10,0,0,9,200,1")
        c.set_pasv(False)
        c.storbinary("STOR active.cfg", io.BytesIO(b"over PORT"))
        with open(os.path.join(self.root, "active.cfg"), "rb") as f:
            self.assertEqual(f.read(), b"over PORT")
        c.quit()

    def test_feat_and_ls_line(self):
        c = self.ftp()
        c.putcmd("FEAT")
        self.assertIn("EPSV", c.getmultiline())
        c.quit()
        st = os.stat(self.root)
        self.assertRegex(ftpd.ls_line(st, "x", st.st_mtime + 365 * 86400).strip(), r"^d[rwx-]{9} 1 ftp ftp +\d+ [A-Z][a-z]{2} [ \d]\d  \d{4} x$")


@unittest.skipUnless(shutil.which("sh"), "needs a POSIX shell")
class HelperTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        T = self.T = self.t.name
        self.out, self.log, self.bin = (os.path.join(T, x) for x in ("out", "log", "bin"))
        os.makedirs(self.bin)
        self.req, self.hash, self.dropin = os.path.join(T, "backup-pass"), os.path.join(T, "ftp.hash"), os.path.join(T, "dropin")
        self.ipjson = os.path.join(T, "ip.json")
        with open(self.ipjson, "w") as f:
            f.write(IP_JSON)
        logw = 'echo "$(basename "$0") $*" >>"%s"\n' % self.log
        self.mk("chpasswd", logw + 'cat >>"%s/stdin"\n' % T)
        self.mk("ip", logw + 'cat "%s"\n' % self.ipjson)
        self.mk("systemctl", logw + 'case "$1" in show) echo "0.0.0.0/0 ::/0";; esac\n')
        with open(os.path.join(T, "kconfig"), "w") as f:
            f.write("CONFIG_CGROUP_BPF=y\n")
        os.makedirs(os.path.join(T, "cgroup"))
        open(os.path.join(T, "cgroup/cgroup.controllers"), "w").close()

    def tearDown(self):
        self.t.cleanup()

    def mk(self, name, body):
        p = os.path.join(self.bin, name)
        with open(p, "w") as f:
            f.write("#!/bin/sh\n" + body)
        os.chmod(p, 0o755)

    def run_verb(self, verb):
        T = self.T
        e = dict(os.environ, JBW_TEST="1", JBW_OUT=self.out, JBW_BK_REQ=self.req, JBW_FTP_HASH=self.hash,
                 JBW_CHPASSWD=os.path.join(self.bin, "chpasswd"), JBW_IP=os.path.join(self.bin, "ip"),
                 JBW_SYSTEMCTL=os.path.join(self.bin, "systemctl"), JBW_JBWEB_UID=str(os.getuid()),
                 JBW_FTP_DROPIN=self.dropin, JBW_CGROUP=os.path.join(T, "cgroup"), JBW_KCONFIG=os.path.join(T, "kconfig"))
        r = subprocess.run(["sh", SCRIPT, verb], env=e, capture_output=True, text=True)
        try:
            with open(os.path.join(self.out, verb + ".out")) as f:
                out = f.read()
        except OSError:
            out = ""
        return r.returncode, out

    def request(self, pw, mode=0o600):
        fd = os.open(self.req, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        os.write(fd, pw.encode())
        os.close(fd)
        os.chmod(self.req, mode)

    def calls(self):
        try:
            with open(self.log) as f:
                return f.read().splitlines()
        except OSError:
            return []

    def test_password_from_the_request_file_for_jbbackup_only(self):
        self.request("radio-pass-1")
        code, out = self.run_verb("backup-passwd")
        self.assertEqual(code, 0, out)
        self.assertFalse(os.path.exists(self.req), "request file removed")
        self.assertEqual(self.calls(), ["chpasswd "], "chpasswd gets no arguments: the password goes on stdin")
        with open(os.path.join(self.T, "stdin")) as f:
            self.assertEqual(f.read(), "jbbackup:radio-pass-1\n")
        self.assertEqual(os.stat(self.hash).st_mode & 0o777, 0o600)
        saved = ftpd.HASH
        try:
            ftpd.HASH = self.hash
            self.assertTrue(ftpd.password_ok("radio-pass-1"))   # the FTP server reads the helper's hash
            self.assertFalse(ftpd.password_ok("radio-pass-2"))
        finally:
            ftpd.HASH = saved

    def test_password_refusals(self):
        for pw, mode in (("radio-pass-1", 0o644), ("short", 0o600), ("radio-pass\nroot:x", 0o600), ("x" * 65, 0o600),
                         ("pässwörter", 0o600)):
            self.request(pw, mode)
            code, out = self.run_verb("backup-passwd")
            self.assertEqual(code, 3, (pw, out))
            self.assertIn("refused", out)
            self.assertFalse(os.path.exists(self.req), "removed even when refused")
        code, out = self.run_verb("backup-passwd")   # no request at all
        self.assertEqual(code, 3)
        os.symlink("/etc/hostname", self.req)
        code, out = self.run_verb("backup-passwd")
        self.assertEqual(code, 3)
        self.assertEqual(self.calls(), [], "chpasswd never ran")
        self.assertFalse(os.path.exists(self.hash))

    def test_ftp_start_needs_a_password_then_writes_the_address_filter(self):
        code, out = self.run_verb("ftp-start")
        self.assertEqual((code, out.strip()), (3, "refused: Set a backup password first"))
        self.assertFalse(any("restart" in c for c in self.calls()))
        make_hash("radio-pass-1", self.hash)
        code, out = self.run_verb("ftp-start")
        self.assertEqual(code, 0, out)
        with open(os.path.join(self.dropin, "50-allow.conf")) as f:   # eth0, VLAN 20, hotspot; never the Wi-Fi LAN or Tailscale
            self.assertEqual(f.read(), "[Service]\nIPAddressAllow=192.0.2.0/24 10.20.0.0/24 10.77.0.0/24\n")
        self.assertIn("systemctl daemon-reload", self.calls())
        self.assertIn("systemctl restart jbweb-ftp.service", self.calls())
        self.assertIn("reachable from 192.0.2.0/24 10.20.0.0/24 10.77.0.0/24", out)
        code, out = self.run_verb("ftp-start-ts")
        with open(os.path.join(self.dropin, "50-allow.conf")) as f:
            self.assertEqual(f.read(), "[Service]\nIPAddressAllow=192.0.2.0/24 10.20.0.0/24 10.77.0.0/24 100.64.0.0/10\n")
        code, out = self.run_verb("ftp-stop")
        self.assertEqual((code, out.strip()), (0, "FTP off"))
        self.assertEqual(self.calls()[-1], "systemctl stop jbweb-ftp.service")

    def test_ftp_start_refused_without_gear_address_or_cgroup_bpf(self):
        make_hash("radio-pass-1", self.hash)
        with open(self.ipjson, "w") as f:
            f.write(json.dumps([{"ifname": "wlan0", "addr_info": [{"family": "inet", "local": "198.51.100.24", "prefixlen": 24}]}]))
        code, out = self.run_verb("ftp-start")
        self.assertEqual(code, 3)
        self.assertIn("no gear-side address", out)
        with open(self.ipjson, "w") as f:
            f.write(IP_JSON)
        with open(os.path.join(self.T, "kconfig"), "w") as f:
            f.write("# CONFIG_CGROUP_BPF is not set\n")
        code, out = self.run_verb("ftp-start")
        self.assertEqual(code, 3)
        self.assertIn("can't restrict FTP", out)
        self.assertFalse(any("restart" in c for c in self.calls()))

    def test_other_verbs_refused(self):
        for v in ("ftp-start-x", "backup-passwd;reboot", "ftp-restart", "backup-passwd-root", "ftp-stop "):
            code, _ = self.run_verb(v)
            self.assertEqual(code, 2, v)
        self.assertEqual(self.calls(), [])


class ModuleBase(Base):
    known = {"backups": ("Backup server", False)}
    fw_answer = b"OK\n"

    def reply(self, line):
        """jumpboxd: the fw verbs the module sends."""
        return self.fw_answer

    def fw_lines(self):
        return [l for l in self.lines() if l.startswith("fw ") and l != "fw status"]

    def loader(self, mid):
        self.mod = Backups(self.root, self.hash, self.flog, root_verb=self.verb, addrs=lambda: IP_JSON,
                           active=lambda: self.running, clock=lambda: self.now, req=self.req)
        return self.mod

    async def asyncSetUp(self):
        await super().asyncSetUp()
        d = self.d.name
        self.root, self.hash, self.flog, self.req = (os.path.join(d, x) for x in ("files", "ftp.hash", "ftp.log", "backup-pass"))
        os.makedirs(self.root)
        with open(os.path.join(self.root, "a-20261127.cfg"), "w") as f:
            f.write("old")
        os.utime(os.path.join(self.root, "a-20261127.cfg"), (1764200000, 1764200000))
        with open(os.path.join(self.root, "b-20261128.cfg"), "w") as f:
            f.write("newer")
        os.makedirs(os.path.join(self.root, "folder"))
        with open(self.flog, "w") as f:
            f.write("".join("2026-11-28 10:%02d:00 line %d\n" % (i, i) for i in range(30)))
        self.now, self.running, self.verbs, self.fail, self.seen = 1000.0, False, [], None, []
        self.app.is_elevated = lambda req: True
        self.mods.load()

    def verb(self, v):
        self.verbs.append(v)
        if v == "backup-passwd":
            st = os.lstat(self.req)
            with open(self.req) as f:
                self.seen.append((f.read(), st.st_mode & 0o777))
            os.unlink(self.req)
        if self.fail:
            return self.fail
        if v.startswith("ftp-start"):
            self.running = True
        elif v == "ftp-stop":
            self.running = False
        return 0, "ok"


class ModuleTest(ModuleBase):
    async def test_status_values_to_type_and_files(self):
        st, j = await jcall(self.port, "GET", "/api/m/backups/status")
        self.assertEqual(st, 200)
        self.assertEqual((j["password_set"], j["user"], j["path"], j["sftp_port"], j["sftp_alt_port"], j["ftp"]["on"], j["ftp"]["port"]),
                         (False, "jbbackup", "/", 2222, 22, False, 21))
        self.assertEqual([(a["ifname"], a["addr"], a["kind"]) for a in j["addresses"]],
                         [("eth0", "192.0.2.250", "eth"), ("eth0.20", "10.20.0.250", "vlan"),
                          ("eth0.30", "198.51.100.99", "vlan"), ("ap0", "10.77.0.1", "hotspot")])
        self.assertRegex(j["suggest"], r"^site-\d{8}\.cfg$")
        self.assertEqual([f["name"] for f in j["files"]], ["b-20261128.cfg", "a-20261127.cfg"])   # newest first, no folders
        self.assertEqual(len(j["activity"]), 20)
        self.assertEqual(j["activity"][-1], "2026-11-28 10:29:00 line 29")

    async def test_ftp_start_needs_a_password_then_auto_off(self):
        st, j = await jcall(self.port, "POST", "/api/m/backups/ftp_start", {})
        self.assertEqual((st, j["err"]), (409, "Set a backup password first"))
        self.assertEqual(self.verbs, [])
        make_hash("radio-pass-1", self.hash)
        st, j = await jcall(self.port, "POST", "/api/m/backups/ftp_start", {})
        self.assertEqual(st, 200)
        self.assertEqual(self.verbs, ["ftp-start"])
        st, j = await jcall(self.port, "GET", "/api/m/backups/status")
        self.assertEqual((j["password_set"], j["ftp"]["on"], j["ftp"]["left_s"]), (True, True, 1800))
        self.now += 29 * 60
        self.mod.tick()
        self.assertTrue(self.running)
        self.now += 61
        self.mod.tick()
        self.assertEqual((self.verbs[-1], self.running, self.mod.until), ("ftp-stop", False, None))
        texts = [r["text"] for r in self.store.log_get(kind="backups")]
        self.assertTrue(any(t.startswith("FTP off: off after 30 min") for t in texts), texts)

    async def test_tailscale_setting_stop_and_adopt(self):
        make_hash("radio-pass-1", self.hash)
        st, _ = await jcall(self.port, "POST", "/api/m/backups/settings", {"ftp_tailscale": True, "ftp_minutes": 5})
        self.assertEqual(st, 200)
        await jcall(self.port, "POST", "/api/m/backups/ftp_start", {})
        self.assertEqual(self.verbs, ["ftp-start-ts"])
        st, _ = await jcall(self.port, "POST", "/api/m/backups/ftp_stop", {})
        self.assertEqual((st, self.verbs[-1], self.running), (200, "ftp-stop", False))
        self.running = True   # running with no record (jbweb restarted): its clock starts now
        self.mod.tick()
        self.assertEqual(self.mod.until, self.now + 5 * 60)
        self.running = False   # stopped elsewhere (RuntimeMaxSec)
        self.mod.tick()
        self.assertIsNone(self.mod.until)

    async def test_firewall_follows_ftp(self):
        make_hash("radio-pass-1", self.hash)
        st, j = await jcall(self.port, "POST", "/api/m/backups/ftp_start", {})
        self.assertEqual((st, j), (200, {"ok": True, "out": "ok"}))
        st, j = await jcall(self.port, "POST", "/api/m/backups/ftp_stop", {})
        self.assertEqual((st, j), (200, {"ok": True}))
        self.assertEqual(self.fw_lines(), ["fw open ftp 30", "fw close ftp"])
        await jcall(self.port, "POST", "/api/m/backups/ftp_start", {})   # auto-off closes it too
        self.now += 31 * 60
        self.mod.tick()
        await jcall(self.port, "POST", "/api/m/backups/settings", {"ftp_tailscale": True})
        self.assertEqual(self.fw_lines()[2:], ["fw open ftp 30", "fw close ftp", "fw allow-ftp-tailscale 1"])
        # jumpboxd refuses: FTP still runs (its own address filter holds), the page and the log say so
        self.fw_answer = b"ERR firewall guard not loaded\n"
        st, j = await jcall(self.port, "POST", "/api/m/backups/ftp_start", {})
        self.assertEqual((st, j["fw_err"]), (200, "FTP is on, but the firewall didn't open FTP: firewall guard not loaded"))
        self.assertTrue(self.running)
        self.assertIn("The firewall didn't open FTP: firewall guard not loaded", [r["text"] for r in self.store.log_get(kind="backups")])
        st, j = await jcall(self.port, "POST", "/api/m/backups/ftp_stop", {})
        self.assertEqual((st, j["fw_err"]), (200, "FTP is off, but the firewall didn't close FTP: firewall guard not loaded"))

    async def test_helper_refusal_shown(self):
        make_hash("radio-pass-1", self.hash)
        self.fail = (3, "refused: no gear-side address (eth0, a VLAN or the hotspot) to serve FTP on\n")
        st, j = await jcall(self.port, "POST", "/api/m/backups/ftp_start", {})
        self.assertEqual(st, 409)
        self.assertIn("no gear-side address", j["err"])
        self.assertIsNone(self.mod.until)

    async def test_password_request_file_never_logged(self):
        self.app.is_elevated = lambda req: False
        st, j = await jcall(self.port, "POST", "/api/m/backups/password", {"pw": "radio-pass-1"})
        self.assertEqual(st, 403)
        self.app.is_elevated = lambda req: True
        for bad in ("short", "x" * 65, "tab\there1", "line\nbreak1", 12345678):
            st, _ = await jcall(self.port, "POST", "/api/m/backups/password", {"pw": bad})
            self.assertEqual(st, 400, bad)
        self.assertEqual(self.verbs, [])
        st, j = await jcall(self.port, "POST", "/api/m/backups/password", {"pw": "radio-pass-1"})
        self.assertEqual((st, j), (200, {"ok": True}))
        self.assertEqual(self.verbs, ["backup-passwd"])
        self.assertEqual(self.seen, [("radio-pass-1", 0o600)])
        self.assertFalse(os.path.exists(self.req))
        self.fail = (1, "chpasswd failed: x")   # the helper failed: the file still never stays
        st, j = await jcall(self.port, "POST", "/api/m/backups/password", {"pw": "radio-pass-2"})
        self.assertEqual((st, j["err"]), (502, "chpasswd failed: x"))
        self.assertFalse(os.path.exists(self.req))
        everything = json.dumps([dict(r) for r in self.store.log_get()])
        self.assertNotIn("radio-pass", everything)
        self.assertIn("backups/password: ok", everything)

    async def test_csrf(self):
        make_hash("radio-pass-1", self.hash)
        for path in ("/api/m/backups/ftp_start", "/api/m/backups/password", "/api/m/backups/ftp_stop"):
            st, _, _ = await call(self.port, "POST", path, {"pw": "radio-pass-1"}, csrf=None)
            self.assertEqual(st, 403, path)
        self.assertEqual(self.verbs, [])

    def test_candidates_parse(self):
        self.assertEqual(candidates("not json"), [])
        self.assertEqual(candidates(json.dumps([{"ifname": "eth0.20", "addr_info": [
            {"family": "inet6", "local": "fe80::1", "prefixlen": 64}, {"family": "inet", "local": "10.20.0.250", "prefixlen": 24}]},
            {"ifname": "eth00", "addr_info": [{"family": "inet", "local": "203.0.113.4", "prefixlen": 24}]},
            {"ifname": "eth0.20x", "addr_info": [{"family": "inet", "local": "203.0.113.5", "prefixlen": 24}]}])),
            [{"ifname": "eth0.20", "addr": "10.20.0.250", "prefix": 24, "kind": "vlan", "vlan": 20}])


class BackupsPlaceTest(FilesBase):
    def loader(self, mid):
        self.mod = Files(self.sysroot, self.udev, self.mi, self.media, root_verb=self.verb, link=self.link,
                         clock=lambda: self.now, backups=self.backups)
        return self.mod

    async def asyncSetUp(self):
        self.backups = tempfile.mkdtemp()
        with open(os.path.join(self.backups, "r1.cfg"), "w") as f:
            f.write("cfg")
        await super().asyncSetUp()

    async def asyncTearDown(self):
        await super().asyncTearDown()
        shutil.rmtree(self.backups)

    async def test_backups_place_read_write(self):
        st, j = await jcall(self.port, "GET", "/api/m/files/status")
        self.assertIn(("backups", "Backups (radios)", True), [(r["id"], r["name"], r["writable"]) for r in j["roots"]])
        st, j = await jcall(self.port, "GET", "/api/m/files/list?root=backups&path=")
        self.assertEqual((st, j["writable"], [e["name"] for e in j["entries"]]), (200, True, ["r1.cfg"]))
        st, _ = await jcall(self.port, "POST", "/api/m/files/rename", {"root": "backups", "path": "r1.cfg", "name": "r2.cfg"})
        self.assertEqual(st, 200)
        st, _ = await jcall(self.port, "POST", "/api/m/files/delete", {"root": "backups", "path": "r2.cfg"})
        self.assertEqual(st, 200)
        self.assertEqual(os.listdir(self.backups), [])


if __name__ == "__main__":
    unittest.main()
