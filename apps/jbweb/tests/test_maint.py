import asyncio
import base64
import hashlib
import json
import logging
import os
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from jbweb import updates
from jbweb.modules import maint as maint_mod
from jbweb.modules.maint import Maint
from tests.test_modules import Base, jcall
from tests.test_server import raw
from tests.test_updates import TOK, FakeOpener, Resp, hdr, http_error, rel

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(os.path.dirname(HERE), "packaging")
HELPER = os.path.join(PKG, "jbweb-update")
AR = b"!<arch>\n" + b"x" * 100


def req(method, path, body=b"", extra="", length=None):
    h = "Host: 127.0.0.1\r\nConnection: close\r\nX-JBW-CSRF: x\r\nContent-Length: %d\r\n%s\r\n" % (
        len(body) if length is None else length, extra)
    return ("%s %s HTTP/1.1\r\n%s" % (method, path, h)).encode() + body


class MaintBase(Base):
    known = {"maint": ("Maintenance", False)}
    elevated = True

    deadline = 600
    internet = True

    def loader(self, mid):
        self.runs = []
        self.units = getattr(self, "units_at_load", "")
        self.inst = {}
        self.op = FakeOpener({})
        self.m = Maint(probe=lambda: self.units, deadline=self.deadline, upload_dir=os.path.join(self.d.name, "upload"), log_path=os.path.join(self.d.name, "update.log"),
                       run=lambda argv, **kw: (self.runs.append(argv), subprocess.CompletedProcess(argv, 0))[1],
                       opener=self.op, arch=lambda: "arm64", installed=lambda: dict(self.inst),
                       deb_fields=fake_fields, net=lambda: self.internet)
        return self.m

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.app.is_elevated = lambda r: self.elevated
        self.mods.load()

    def up(self):
        return self.m.upload_dir


class BackupRestoreTest(MaintBase):
    blob = b"[settings]\nssid=x\n" + b"p" * 1300 + b"\n"
    chunk_err = commit_err = False

    def reply(self, line):
        if line.startswith("export "):
            off = int(line.split()[1])
            return b"OK total=%d data=%s\n" % (len(self.blob), base64.b64encode(self.blob[off:off + 600]))
        if line.startswith("import chunk") and self.chunk_err:
            return b"ERR bad base64\n"
        if line == "import commit" and self.commit_err:
            return b"ERR turn JumpBox off first\n"
        return b"OK\n"

    async def test_backup_loops_chunks_and_names_file(self):
        st, h, b = await raw(self.port, req("GET", "/api/m/maint/backup"))
        self.assertEqual((st, b), (200, self.blob))
        self.assertRegex(h["content-disposition"], r'^attachment; filename="jumpbox-config-\d{4}-\d\d-\d\d\.txt"$')
        self.assertEqual(self.lines(), ["export 0", "export 600", "export 1200"])

    async def test_backup_over_64k_is_bad_reply(self):
        self.blob = b"a" * 70000
        st, _, b = await raw(self.port, req("GET", "/api/m/maint/backup"))
        self.assertEqual(st, 502)

    async def test_backup_stuck_reply_does_not_loop(self):
        self.reply = lambda line: b"OK total=10 data=\n"
        st, _, _ = await raw(self.port, req("GET", "/api/m/maint/backup"))
        self.assertEqual(st, 502)

    async def test_restore_chunks_300_bytes(self):
        data = b"k" * 700
        st, _, b = await raw(self.port, req("POST", "/api/m/maint/restore", data))
        self.assertEqual(st, 200)
        L = self.lines()
        self.assertEqual(L[0], "import begin")
        self.assertEqual(L[-1], "import commit")
        parts = [base64.b64decode(x.split()[2]) for x in L[1:-1]]
        self.assertEqual([len(p) for p in parts], [300, 300, 100])
        self.assertEqual(b"".join(parts), data)

    async def test_restore_chunk_error_stops_without_commit(self):
        self.chunk_err = True
        st, _, b = await raw(self.port, req("POST", "/api/m/maint/restore", b"k" * 700))
        self.assertEqual(st, 409)
        self.assertEqual(json.loads(b)["err"], "bad base64")
        self.assertEqual(len(self.lines()), 2)  # begin, the failed chunk
        self.assertNotIn("import commit", self.lines())

    async def test_restore_while_on_shows_hint_and_err(self):
        self.commit_err = True
        st, _, b = await raw(self.port, req("POST", "/api/m/maint/restore", b"k" * 10))
        j = json.loads(b)
        self.assertEqual(st, 409)
        self.assertEqual(j["err"], "turn JumpBox off first")
        self.assertEqual(j["hint"], "Turn JumpBox off first, then restore")

    async def test_restore_too_big_or_empty(self):
        st, _, _ = await raw(self.port, req("POST", "/api/m/maint/restore", b"k" * (64 * 1024 + 1)))
        self.assertEqual(st, 413)
        st, _, _ = await raw(self.port, req("POST", "/api/m/maint/restore", b""))
        self.assertEqual(st, 400)
        self.assertEqual(self.lines(), [])


class UpdateTest(MaintBase):
    def reply(self, line):
        return b"OK\n"

    def up_req(self, body=AR, name="jumpbox_0.2.0_arm64.deb", length=None):
        return req("POST", "/api/m/maint/update", body, "X-JBW-Filename: %s\r\n" % name if name is not None else "", length)

    def enable(self):
        self.store.set("mod.maint.s.update_enabled", True)

    def listing(self):
        return os.listdir(self.up()) if os.path.isdir(self.up()) else []

    async def rejected(self, status, **kw):
        st, _, b = await raw(self.port, self.up_req(**kw))
        self.assertEqual(st, status, b)
        self.assertEqual(self.listing(), [])
        self.assertEqual(self.runs, [])
        return json.loads(b)

    async def test_ok_stores_and_starts_unit(self):
        self.enable()
        st, _, b = await raw(self.port, self.up_req())
        self.assertEqual(st, 200, b)
        p = os.path.join(self.up(), "jumpbox_0.2.0_arm64.deb")
        self.assertEqual(open(p, "rb").read(), AR)
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        self.assertEqual(self.runs, [["/usr/bin/systemctl", "start", "--no-block", "jbweb-update@jumpbox_0.2.0_arm64.deb.service"]])

    async def test_disabled_by_default(self):
        j = await self.rejected(403)
        self.assertIn("off", j["err"].lower())

    async def test_needs_reauth(self):
        self.enable()
        self.elevated = False
        j = await self.rejected(403)
        self.assertIn("password", j["err"].lower())

    async def test_bad_names(self):
        self.enable()
        for n in ["x.tar", "../x.deb", "a/b.deb", ".x.deb", "X.deb", "a b.deb", "a" * 97 + ".deb", "", None, "a.deb\n"]:
            await self.rejected(400, name=n)

    async def test_not_ar(self):
        self.enable()
        await self.rejected(400, body=b"PK\x03\x04" + b"x" * 100)
        await self.rejected(400, body=b"!<arch>")  # short

    async def test_oversize_refused_before_reading(self):
        self.enable()
        st, _, _ = await raw(self.port, self.up_req(body=b"", name="a.deb", length=8 * 1024 * 1024 + 1))
        self.assertEqual(st, 413)
        self.assertEqual(self.listing(), [])

    async def test_streams_large_body_and_leaves_no_temp(self):
        self.enable()
        body = b"!<arch>\n" + b"z" * (3 * 65536 + 17)
        st, _, _ = await raw(self.port, self.up_req(body=body, name="big.deb"))
        self.assertEqual(st, 200)
        self.assertEqual(os.listdir(self.up()), ["big.deb"])
        self.assertEqual(os.path.getsize(os.path.join(self.up(), "big.deb")), len(body))

    async def test_truncated_body_deletes_temp(self):
        self.enable()
        r, w = await asyncio.open_connection("127.0.0.1", self.port)
        w.write(self.up_req(body=AR + b"y" * 1000, length=5000))
        w.write_eof()  # client gives up mid-body
        buf = await asyncio.wait_for(r.read(), 3)
        w.close()
        self.assertTrue(buf.startswith(b"HTTP/1.1 400 "), buf[:40])
        self.assertEqual(self.listing(), [])

    async def test_one_at_a_time(self):
        self.enable()
        os.makedirs(self.up(), exist_ok=True)
        open(os.path.join(self.up(), "old.deb"), "wb").close()
        st, _, b = await raw(self.port, self.up_req())
        self.assertEqual(st, 409)
        self.assertEqual(self.runs, [])

    async def test_systemctl_failure_cleans_up(self):
        self.enable()
        self.m.run = lambda argv, **kw: subprocess.CompletedProcess(argv, 1)
        st, _, _ = await raw(self.port, self.up_req())
        self.assertEqual(st, 502)
        self.assertEqual(self.listing(), [])

    async def test_running_unit_blocks_even_without_a_file(self):
        self.enable()
        self.units = "jbweb-update@x.deb.service loaded active running\n"
        st, _, _ = await raw(self.port, self.up_req())
        self.assertEqual(st, 409)
        self.assertEqual(self.runs, [])

    def test_probe_argv_and_errors(self):
        calls = []

        def run(argv, **kw):
            calls.append((argv, kw))
            raise subprocess.TimeoutExpired(argv, 3)
        m = Maint(run=run)
        self.assertEqual(m.running_units(), False)  # systemctl errors mean not running
        self.assertEqual(calls[0][0], ["/usr/bin/systemctl", "list-units", "--no-legend",
                                       "--state=activating,active", "jbweb-update@*"])
        self.assertEqual(calls[0][1]["timeout"], 3)

    async def test_stale_window_is_35_minutes(self):
        self.enable()
        os.makedirs(self.up(), exist_ok=True)
        f = os.path.join(self.up(), "old.deb")
        open(f, "wb").close()
        t = time.time() - 30 * 60  # unit may still be running (TimeoutStartSec is 30 min)
        os.utime(f, (t, t))
        st, _, _ = await raw(self.port, self.up_req())
        self.assertEqual(st, 409)

    async def test_concurrent_uploads_one_wins(self):
        self.enable()

        gate = threading.Barrier(2)

        def slow():  # two racing requests meet here; a lone one times out and goes on
            try:
                gate.wait(0.5)
            except threading.BrokenBarrierError:
                pass
            return ""
        self.m.probe = slow
        a, b = await asyncio.gather(raw(self.port, self.up_req(name="a.deb")), raw(self.port, self.up_req(name="b.deb")))
        self.assertEqual(sorted([a[0], b[0]]), [200, 409])
        self.assertEqual(len(self.runs), 1)

    async def test_leftover_debs_removed_at_start(self):
        self.mods.disable("maint")
        os.makedirs(self.up(), exist_ok=True)
        for f in ("old.deb", ".up-1", "keep.txt"):
            open(os.path.join(self.up(), f), "wb").close()
        self.mods.enable("maint")
        self.assertEqual(self.listing(), ["keep.txt"])

    async def test_stale_deb_does_not_block(self):
        self.enable()
        os.makedirs(self.up(), exist_ok=True)
        old = os.path.join(self.up(), "old.deb")
        open(old, "wb").close()
        t = time.time() - 36 * 60
        os.utime(old, (t, t))
        st, _, b = await raw(self.port, self.up_req())
        self.assertEqual(st, 200, b)

    async def test_enabling_needs_elevation_disabling_does_not(self):
        self.elevated = False
        st, j = await jcall(self.port, "POST", "/api/m/maint/update_enabled", {"on": True})
        self.assertEqual(st, 403)
        self.assertFalse(self.m.update_enabled())
        self.enable()
        st, j = await jcall(self.port, "POST", "/api/m/maint/update_enabled", {"on": False})
        self.assertEqual(st, 200)
        self.assertFalse(self.m.update_enabled())
        self.elevated = True
        st, j = await jcall(self.port, "POST", "/api/m/maint/update_enabled", {"on": True})
        self.assertEqual(st, 200)
        self.assertTrue(self.m.update_enabled())
        st, j = await jcall(self.port, "POST", "/api/m/maint/update_enabled", {"on": 1})
        self.assertEqual(st, 400)

    async def test_status_shows_log_tail(self):
        with open(self.m.log_path, "w") as f:
            f.write("".join("line %d\n" % i for i in range(250)))
        st, j = await jcall(self.port, "GET", "/api/m/maint/status")
        self.assertEqual(j["log"].splitlines()[0], "line 150")
        self.assertEqual(len(j["log"].splitlines()), 100)
        self.assertFalse(j["update_enabled"])


class SlowUploadTest(UpdateTest):
    deadline = 0.4

    async def test_slow_upload_aborted_and_slot_freed(self):
        self.enable()
        r, w = await asyncio.open_connection("127.0.0.1", self.port)
        w.write(self.up_req(body=AR + b"y" * 100, length=5000))  # then stalls
        buf = await asyncio.wait_for(r.read(), 3)
        w.close()
        self.assertTrue(buf.startswith(b"HTTP/1.1 408 "), buf[:40])
        self.assertEqual(self.listing(), [])
        self.assertFalse(self.m.uploading)


class LockTest(MaintBase):
    def reply(self, line):
        return b"OK\n"

    async def test_busy_backup_or_restore_gets_409(self):
        await self.m.lock.acquire()
        st, _, _ = await raw(self.port, req("GET", "/api/m/maint/backup"))
        self.assertEqual(st, 409)
        st, _, _ = await raw(self.port, req("POST", "/api/m/maint/restore", b"k" * 10))
        self.assertEqual(st, 409)
        self.m.lock.release()
        self.assertEqual(self.lines(), [])


PUB = updates.PUBLIC_REPO
GH = "https://api.github.com"


def fake_deb(pkg, ver):
    return b"!<arch>\nPKG %s %s\n" % (pkg.encode(), ver.encode()) + b"z" * 64


def fake_fields(path):
    """dpkg-deb -f <path> Package Version, from fake_deb's second line."""
    with open(path, "rb") as f:
        lines = f.read().split(b"\n")
    if len(lines) < 2 or not lines[1].startswith(b"PKG "):
        return None
    _, p, v = lines[1].decode().split()
    return p, v


class AppUpdatesTest(MaintBase):
    def reply(self, line):
        return b"OK\n"

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.rels = {}
        self.addons = maint_mod.ADDONS_REPO
        self.records = []
        h = logging.Handler(logging.DEBUG)
        h.emit = lambda r: self.records.append(r.getMessage() + repr(r.args) + str(r.exc_info))
        for name in ("", "jbweb", "jbweb.updates", "jbweb.maint"):    # also where propagation is off
            logging.getLogger(name).addHandler(h)
            self.addCleanup(logging.getLogger(name).removeHandler, h)
        old = logging.getLogger().level
        logging.getLogger().setLevel(logging.DEBUG)
        self.addCleanup(logging.getLogger().setLevel, old)

    # ---- a fake GitHub ----
    def serve(self, repo, tag, files, sums=None, body="", bad=()):
        """A release of repo: files {asset name: bytes}, plus SHA256SUMS over them (sums=False: none; bad: names
        given a wrong hash). Routes both the browser and the API URL of every asset."""
        files = dict(files)
        if sums is not False:
            files["SHA256SUMS"] = "".join("%s  %s\n" % ("0" * 64 if n in bad else hashlib.sha256(b).hexdigest(), n)
                                          for n, b in files.items()).encode()
        r = rel(tag, list(files), body=body, repo=repo)
        for a in r["assets"]:
            data = files[a["name"]]
            for u in (a["url"], a["browser_download_url"]):
                self.op.routes[u] = lambda req, d=data: Resp(d, headers={"Content-Length": str(len(d))})
        self.rels.setdefault(repo, []).append(r)
        self.op.routes["%s/repos/%s/releases?per_page=50" % (GH, repo)] = \
            lambda req, rp=repo: Resp(json.dumps(self.rels[rp]).encode())
        return r

    def world(self, addon=False, bad=(), lie=None):
        """jbweb 0.9.0 and jumpbox 0.3.0 installed (and jbweb-private 0.9.0 with addon); 0.10.0 / 0.4.0 published.
        lie: (asset, pkg, ver) to put in that deb's control fields instead of its own."""
        self.inst = {"jbweb": ("0.9.0", "all"), "jumpbox": ("0.3.0", "arm64"), "openssh-server": ("1:9.2", "arm64")}
        deb = lambda name, p, v: fake_deb(*(lie[1:] if lie and lie[0] == name else (p, v)))
        self.serve(PUB, "jbweb-v0.10.0", {"jbweb_0.10.0_all.deb": deb("jbweb_0.10.0_all.deb", "jbweb", "0.10.0")},
                   body="Updates on the Maintenance page.\nmore", bad=bad)
        self.serve(PUB, "jumpbox-v0.4.0", {"jumpbox_0.4.0_arm64.deb": deb("jumpbox_0.4.0_arm64.deb", "jumpbox", "0.4.0"),
                                           "jumpbox_0.4.0_amd64.deb": b"x"}, bad=bad)
        if addon:
            self.inst["jbweb-private"] = ("0.9.0", "all")
            self.serve(self.addons, "jbweb-private-v0.10.0",
                       {"jbweb-private_0.10.0_all.deb": deb("jbweb-private_0.10.0_all.deb", "jbweb-private", "0.10.0")},
                       bad=bad)

    def token_file(self):
        return os.path.join(self.d.name, "github-token")

    def set_token(self, tok=TOK):
        with open(self.token_file(), "w") as f:
            f.write(tok + "\n")
        os.chmod(self.token_file(), 0o600)

    def enable(self):
        self.store.set("mod.maint.s.update_enabled", True)

    async def status(self):
        st, j = await jcall(self.port, "GET", "/api/m/maint/status")
        self.assertEqual(st, 200)
        return j["updates"]

    async def check(self, status=200):
        st, j = await jcall(self.port, "POST", "/api/m/maint/update_check", {})
        self.assertEqual(st, status, j)
        return j

    async def install(self, pkg="jbweb", status=200):
        st, j = await jcall(self.port, "POST", "/api/m/maint/update_install", {"pkg": pkg})
        self.assertEqual(st, status, j)
        return j

    def listing(self):
        return sorted(os.listdir(self.up())) if os.path.isdir(self.up()) else []

    # ---- check ----
    async def test_offers_end_up_in_status(self):
        self.world()
        u = await self.status()
        self.assertEqual((u["state"], u["checked_at"], u["offers"]), (None, None, []))
        j = await self.check()
        self.assertEqual(j["updates"]["state"], "ok")
        u = await self.status()
        self.assertEqual(u["state"], "ok")
        self.assertAlmostEqual(u["checked_at"], time.time(), delta=10)
        self.assertEqual(u["offers"], [
            {"pkg": "jbweb", "current": "0.9.0", "new": "0.10.0", "changes": "Updates on the Maintenance page.",
             "note": None, "pkgs": ["jbweb"]},
            {"pkg": "jumpbox", "current": "0.3.0", "new": "0.4.0", "changes": "", "note": None, "pkgs": ["jumpbox"]}])
        self.assertEqual(u["token"], {"set": False, "expires": None})
        self.assertFalse(u["checking"])
        self.assertNotIn("http", json.dumps(u))     # no asset URLs reach the browser
        self.assertEqual(self.listing(), [])        # nothing downloads during a check
        self.assertFalse(any("releases/download" in r.full_url and r.full_url.endswith(".deb") for r, _ in self.op.reqs))

    async def test_check_at_most_once_a_minute(self):
        self.world()
        await self.check()
        j = await self.check(429)
        self.assertIn("minute", j["err"])

    async def test_addon_needs_the_token_then_pairs(self):
        self.world(addon=True)
        await self.check()
        jb = (await self.status())["offers"][0]
        self.assertEqual((jb["pkg"], jb["note"], jb["pkgs"]), ("jbweb", "needs the add-on token", []))
        self.set_token()
        self.m.last_check = None
        await self.check()
        jb = (await self.status())["offers"][0]
        self.assertEqual((jb["note"], jb["pkgs"]), (None, ["jbweb", "jbweb-private"]))
        add = [r for r, _ in self.op.reqs if "/repos/%s/" % self.addons in r.full_url]
        self.assertTrue(add)
        self.assertTrue(all(hdr(r, "Authorization") == "Bearer " + TOK for r in add))
        pub = [r for r, _ in self.op.reqs if "/repos/%s/" % PUB in r.full_url or "github.com/%s/" % PUB in r.full_url]
        self.assertTrue(all(hdr(r, "Authorization") is None or "api.github.com" in r.full_url for r in pub))

    async def test_rate_limited_with_reset(self):
        reset = int(time.time()) + 600
        self.op.routes["%s/repos/%s/releases?per_page=50" % (GH, PUB)] = http_error(
            "x", 403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset)})
        await self.check()
        u = await self.status()
        self.assertEqual((u["state"], u["reset"]), ("rate_limited", reset))
        self.assertIn("rate limit", u["error"])

    async def test_offline_and_token_rejected_states(self):
        import urllib.error
        url = "%s/repos/%s/releases?per_page=50" % (GH, PUB)
        self.op.routes[url] = urllib.error.URLError("down")
        await self.check()
        u = await self.status()
        self.assertEqual((u["state"], u["error"]), ("offline", "no connection to GitHub"))
        self.set_token()
        self.op.routes[url] = http_error(url, 401)
        self.m.last_check = None
        await self.check()
        self.assertEqual((await self.status())["state"], "token_rejected")

    async def test_failed_check_keeps_the_last_offers(self):
        import urllib.error
        self.world()
        await self.check()
        self.op.routes["%s/repos/%s/releases?per_page=50" % (GH, PUB)] = urllib.error.URLError("down")
        self.m.last_check = None
        await self.check()
        u = await self.status()
        self.assertEqual((u["state"], len(u["offers"])), ("offline", 2))

    async def test_daily_check_registered_first_in_5_to_60_minutes(self):
        self.assertIn(self.m.daily, self.m.hub.handles)
        lead = self.m.next_at - time.monotonic()
        self.assertTrue(4 * 60 < lead <= 3600, lead)
        self.assertTrue(4 * 60 < self.m.daily_wait() <= 3600)
        await asyncio.sleep(0.05)       # the framework's first (immediate) run does not check yet
        self.assertEqual(self.op.reqs, [])
        self.world()
        self.m.next_at = 0
        await self.m.daily_check()
        self.assertEqual((await self.status())["state"], "ok")
        self.assertAlmostEqual(self.m.daily_wait(), 24 * 3600, delta=5)
        await self.m.daily_check()          # an early run (a reschedule) does nothing
        self.assertEqual(len([r for r, _ in self.op.reqs if "per_page" in r.full_url]), 1)

    async def test_daily_check_keeps_its_time_across_reschedules_and_the_saver(self):
        loop = asyncio.get_running_loop()
        self.app.interval_mult = 6          # the battery saver stretches module intervals; not this one
        for lead in (3000, 0.4):
            self.m.next_at = time.monotonic() + lead
            for _ in range(5):
                self.m.hub.reschedule()
                await asyncio.sleep(0.01)
                self.assertAlmostEqual(self.m.daily.timer.when() - loop.time(), lead, delta=0.3)
        self.world()
        for _ in range(100):
            await asyncio.sleep(0.02)
            if (await self.status())["state"]:
                break
        self.assertEqual((await self.status())["state"], "ok")
        self.assertAlmostEqual(self.m.next_at - time.monotonic(), 24 * 3600, delta=5)
        await asyncio.sleep(0.05)
        self.assertAlmostEqual(self.m.daily.timer.when() - loop.time(), 24 * 3600, delta=5)

    async def test_manual_check_moves_the_daily_one(self):
        self.world()
        await self.check()
        self.assertAlmostEqual(self.m.next_at - time.monotonic(), 24 * 3600, delta=5)

    async def test_daily_check_skipped_offline(self):
        self.world()
        self.internet = False
        self.m.next_at = 0
        await self.m.daily_check()
        self.assertEqual(self.op.reqs, [])
        u = await self.status()
        self.assertEqual((u["state"], u["error"], u["checked_at"]), ("offline", "no internet", None))
        self.assertAlmostEqual(self.m.next_at - time.monotonic(), 24 * 3600, delta=5)   # tries again tomorrow
        self.internet = None        # not known yet: tries
        self.m.next_at = 0
        await self.m.daily_check()
        self.assertEqual((await self.status())["state"], "ok")

    async def test_addons_repo_needs_the_password(self):
        st, j = await jcall(self.port, "POST", "/api/m/maint/settings", {"addons_repo": "someone/other-addons"})
        self.assertIn(st, (400, 404))       # not a generic setting any more: a session alone cannot change it
        self.assertEqual((await self.status())["addons_repo"], maint_mod.ADDONS_REPO)
        self.elevated = False
        st, j = await jcall(self.port, "POST", "/api/m/maint/update_source", {"repo": "someone/other-addons"})
        self.assertEqual(st, 403)
        st2, j2 = await jcall(self.port, "POST", "/api/m/maint/update_token", {"token": None})
        self.assertEqual((st2, j["err"]), (403, j2["err"]))     # the page asks for the password on this text
        self.assertIn("password again", j["err"])
        self.assertEqual((await self.status())["addons_repo"], maint_mod.ADDONS_REPO)
        self.elevated = True
        for bad in ("x", "a/b/c", "../x", "a/..", "a b/c", 5, None, "a/b\n"):
            st, j = await jcall(self.port, "POST", "/api/m/maint/update_source", {"repo": bad})
            self.assertEqual(st, 400, bad)
        self.assertEqual((await self.status())["addons_repo"], maint_mod.ADDONS_REPO)
        self.addons = "someone/other-addons"
        self.world(addon=True)
        self.set_token()
        st, j = await jcall(self.port, "POST", "/api/m/maint/update_source", {"repo": self.addons})
        self.assertEqual((st, j), (200, {"ok": True, "addons_repo": self.addons}))
        await self.m.recheck            # a fresh check against the new source
        u = await self.status()
        self.assertEqual((u["addons_repo"], u["offers"][0]["pkgs"]), (self.addons, ["jbweb", "jbweb-private"]))
        self.assertEqual(self.store.get("mod.maint.s.addons_repo"), self.addons)   # the old key: a stored value survives
        logs = [r["text"] for r in self.store.log_get(limit=20)]
        self.assertTrue(any("update source changed: " + self.addons in t for t in logs), logs)
        await self.check()              # the user's once-a-minute limit untouched

    async def test_install_only_from_the_add_on_source_shown(self):
        self.enable()
        self.world(addon=True)
        self.set_token()
        await self.check()
        old, new = self.addons, "someone/new-addons"
        st, j = await jcall(self.port, "POST", "/api/m/maint/update_source", {"repo": new})
        self.assertEqual(st, 200)
        await self.m.recheck            # fails: nothing at the new repo (404)
        u = await self.status()
        self.assertEqual(u["state"], "error")
        jb = [o for o in u["offers"] if o["pkg"] == "jbweb"][0]
        self.assertEqual((jb["note"], jb["pkgs"]), (maint_mod.SOURCE_CHANGED, []))
        self.assertEqual([o["pkgs"] for o in u["offers"] if o["pkg"] == "jumpbox"], [["jumpbox"]])   # no add-on: unchanged
        self.op.reqs.clear()
        j = await self.install(status=409)
        self.assertEqual(j["err"], "Check for updates first.")
        self.assertFalse([r for r, _ in self.op.reqs if old in r.full_url])     # the old repo never contacted
        self.assertEqual((self.listing(), self.runs), ([], []))
        self.serve(new, "jbweb-private-v0.10.0", {"jbweb-private_0.10.0_all.deb": fake_deb("jbweb-private", "0.10.0")})
        self.m.last_check = None
        await self.check()
        jb = [o for o in (await self.status())["offers"] if o["pkg"] == "jbweb"][0]
        self.assertEqual((jb["note"], jb["pkgs"]), (None, ["jbweb", "jbweb-private"]))
        self.op.reqs.clear()
        await self.install()
        debs = [r.full_url for r, _ in self.op.reqs if "jbweb-private" in r.full_url or "/releases/assets/" in r.full_url]
        self.assertTrue(debs)
        self.assertFalse([u for u in self.op.reqs if old in u[0].full_url])
        self.assertTrue(all(new in u for u in debs if "/repos/" in u), debs)

    async def test_a_check_from_the_old_source_is_not_installable(self):
        self.enable()
        self.world(addon=True)
        self.set_token()
        await self.check()
        self.store.set("mod.maint.s.addons_repo", "someone/new-addons")   # changed while that check ran
        self.m.cache["addons_repo"] = maint_mod.ADDONS_REPO
        self.m.upd["offers"] = []
        j = await self.install(status=409)
        self.assertEqual(j["err"], "Check for updates first.")
        self.assertEqual((self.listing(), self.runs), ([], []))
        await self.install("jumpbox")   # no add-on in that set: fine

    async def test_stored_addons_repo_survives(self):
        self.store.set("mod.maint.s.addons_repo", "someone/kept")
        self.assertEqual((await self.status())["addons_repo"], "someone/kept")
        self.store.set("mod.maint.s.addons_repo", "bad value")
        self.assertEqual((await self.status())["addons_repo"], maint_mod.ADDONS_REPO)

    async def test_no_private_env_changes_nothing(self):
        self.world(addon=True)
        self.set_token()
        await self.check()
        a = await self.status()
        routes = sorted(p for p in self.app.routes if "/maint/" in p)
        with mock.patch.dict(os.environ, {"JBWEB_NO_PRIVATE": "1"}):
            op, inst = self.op, self.inst
            self.mods.disable("maint")
            self.mods.enable("maint")
            self.op, self.inst, self.m.opener = op, inst, op
            await self.check()
            b = await self.status()
            self.assertEqual(sorted(p for p in self.app.routes if "/maint/" in p), routes)
        a.pop("checked_at"), b.pop("checked_at")
        self.assertEqual(a, b)
        with open(maint_mod.__file__) as f:
            self.assertNotIn("private import", f.read())

    # ---- token ----
    async def test_token_route(self):
        url = "%s/repos/%s" % (GH, self.addons)
        self.elevated = False
        st, j = await jcall(self.port, "POST", "/api/m/maint/update_token", {"token": TOK})
        self.assertEqual(st, 403)
        self.assertFalse(os.path.exists(self.token_file()))
        self.elevated = True
        for bad in ("a b", "", "x\n", 5, "x" * 300):
            st, j = await jcall(self.port, "POST", "/api/m/maint/update_token", {"token": bad})
            self.assertEqual(st, 400, bad)
        self.op.routes[url] = http_error(url, 401)
        st, j = await jcall(self.port, "POST", "/api/m/maint/update_token", {"token": TOK})
        self.assertEqual((st, j["err"]), (400, "token rejected or expired"))
        self.assertFalse(os.path.exists(self.token_file()))
        self.op.routes[url] = http_error(url, 404)
        st, j = await jcall(self.port, "POST", "/api/m/maint/update_token", {"token": TOK})
        self.assertEqual(st, 400)
        self.assertIn(self.addons, j["err"])
        self.op.routes[url] = lambda req: Resp(b'{"private": true}', headers={
            "github-authentication-token-expiration": "2027-03-01 00:00:00 UTC"})
        st, j = await jcall(self.port, "POST", "/api/m/maint/update_token", {"token": TOK})
        self.assertEqual(st, 200, j)
        self.assertEqual(j["token"], {"set": True, "expires": "2027-03-01 00:00:00 UTC"})
        self.assertEqual(hdr(self.op.reqs[-1][0], "Authorization"), "Bearer " + TOK)
        self.assertEqual(stat.S_IMODE(os.stat(self.token_file()).st_mode), 0o600)
        with open(self.token_file()) as f:
            self.assertEqual(f.read().strip(), TOK)
        self.assertEqual([f for f in os.listdir(self.d.name) if "token" in f], ["github-token"])   # no temp left
        self.assertEqual((await self.status())["token"], {"set": True, "expires": "2027-03-01 00:00:00 UTC"})
        self.elevated = False
        st, j = await jcall(self.port, "POST", "/api/m/maint/update_token", {"token": None})
        self.assertEqual(st, 403)
        self.elevated = True
        st, j = await jcall(self.port, "POST", "/api/m/maint/update_token", {"token": None})
        self.assertEqual((st, j["token"]), (200, {"set": False, "expires": None}))
        self.assertFalse(os.path.exists(self.token_file()))

    async def test_unusable_token_file_is_not_set(self):
        self.set_token("bad token with spaces")
        with self.assertLogs("jbweb.maint", "WARNING") as cm:
            self.assertEqual((await self.status())["token"], {"set": False, "expires": None})
            await self.status()
        self.assertEqual(len(cm.records), 1)            # once, not on every poll
        self.assertNotIn("spaces", " ".join(cm.output))
        self.world(addon=True)
        await self.check()
        self.assertEqual((await self.status())["offers"][0]["note"], "needs the add-on token")
        self.assertFalse([r for r, _ in self.op.reqs if hdr(r, "Authorization")])

    async def test_token_change_checks_again(self):
        self.world(addon=True)
        await self.check()
        self.assertEqual((await self.status())["offers"][0]["note"], "needs the add-on token")
        self.m.last_check = None
        self.op.routes["%s/repos/%s" % (GH, self.addons)] = lambda req: Resp(b"{}")
        st, j = await jcall(self.port, "POST", "/api/m/maint/update_token", {"token": TOK})
        self.assertEqual(st, 200, j)
        await self.m.recheck
        self.assertEqual((await self.status())["offers"][0]["pkgs"], ["jbweb", "jbweb-private"])
        st, j = await jcall(self.port, "POST", "/api/m/maint/update_token", {"token": None})
        await self.m.recheck
        self.assertEqual((await self.status())["offers"][0]["note"], "needs the add-on token")
        await self.check()          # the user's once-a-minute limit is not used up by these

    async def test_token_never_in_status_log_or_store(self):
        url = "%s/repos/%s" % (GH, self.addons)
        self.op.routes[url] = lambda req: Resp(b"{}")
        st, j = await jcall(self.port, "POST", "/api/m/maint/update_token", {"token": TOK})
        self.assertEqual(st, 200, j)
        seen = [json.dumps(j)]
        self.world(addon=True)
        seen.append(json.dumps(await self.check()))
        self.enable()
        seen.append(json.dumps(await self.install()))
        self.op.routes[url] = http_error(url, 401)
        st, j = await jcall(self.port, "POST", "/api/m/maint/update_token", {"token": TOK + "x"})
        seen.append(json.dumps(j))
        import urllib.error
        for bad in (urllib.error.URLError("down " + TOK), lambda req: Resp(b"[1]"), http_error(url, 500)):
            self.op.routes[url] = bad
            st, j = await jcall(self.port, "POST", "/api/m/maint/update_token", {"token": TOK})
            self.assertEqual(st, 502, j)
            seen.append(json.dumps(j))
        self.op.routes["%s/repos/%s/releases?per_page=50" % (GH, self.addons)] = http_error(url, 401)
        self.m.last_check = None
        seen.append(json.dumps(await self.check()))
        st, j = await jcall(self.port, "GET", "/api/modules")
        seen.append(json.dumps(j))
        seen.append(json.dumps(await self.status()))
        seen += [repr(tuple(r)) for t in ("settings", "log", "jobs") for r in self.store._q("SELECT * FROM " + t)]
        seen += self.records
        for f in os.listdir(self.d.name):
            p = os.path.join(self.d.name, f)
            if os.path.isfile(p) and f != "github-token":
                with open(p, "rb") as fh:
                    self.assertNotIn(TOK.encode(), fh.read(), f)
        for f in self.listing():
            with open(os.path.join(self.up(), f), "rb") as fh:
                self.assertNotIn(TOK.encode(), fh.read(), f)
        for s in seen:
            self.assertNotIn(TOK, s)
        self.assertTrue(any("update started" in s for s in seen))

    # ---- install ----
    async def test_install_refused_without_elevation_update_off_or_busy(self):
        self.world()
        await self.check()
        j = await self.install(status=403)
        self.assertIn("off", j["err"])
        self.enable()
        self.elevated = False
        j = await self.install(status=403)
        self.assertIn("password", j["err"])
        self.elevated = True
        self.units = "jbweb-update@x.deb.service loaded active running\n"
        j = await self.install(status=409)
        self.assertIn("already running", j["err"])
        self.units = ""
        self.m.uploading = True
        await self.install(status=409)
        self.m.uploading = False
        self.assertEqual((self.runs, self.listing()), ([], []))
        self.assertFalse([r for r, _ in self.op.reqs if r.full_url.endswith(".deb")])

    async def test_install_needs_a_check_and_a_known_offer(self):
        self.enable()
        self.world()
        j = await self.install(status=409)
        self.assertIn("Check", j["err"])
        await self.check()
        await self.install("lanprobe", status=404)
        await self.install("openssh-server", status=400)
        for bad in (5, None, "../x"):
            await self.install(bad, status=400)
        self.assertEqual((self.runs, self.listing()), ([], []))

    async def test_install_writes_the_list_and_starts_the_unit(self):
        self.enable()
        self.world(addon=True)
        self.set_token()
        await self.check()
        j = await self.install()
        self.assertEqual(j["ok"], True)
        files = self.listing()
        lists = [f for f in files if f.endswith(".list")]
        self.assertEqual(len(lists), 1)
        self.assertRegex(lists[0], r"^set-[0-9a-f]{16}\.list$")
        name = lists[0][:-5]
        self.assertEqual(j["unit"], "jbweb-update@%s.service" % name)
        self.assertEqual(self.runs, [["/usr/bin/systemctl", "start", "--no-block", "jbweb-update@%s.service" % name]])
        with open(os.path.join(self.up(), lists[0])) as f:
            self.assertEqual(f.read(), "jbweb_0.10.0_all.deb\njbweb-private_0.10.0_all.deb\n")
        self.assertEqual(files, sorted([lists[0], "jbweb_0.10.0_all.deb", "jbweb-private_0.10.0_all.deb"]))
        for f in files:
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.up(), f)).st_mode), 0o600, f)
        with open(os.path.join(self.up(), "jbweb_0.10.0_all.deb"), "rb") as f:
            self.assertEqual(f.read(), fake_deb("jbweb", "0.10.0"))
        st, j = await jcall(self.port, "POST", "/api/m/maint/update_install", {"pkg": "jumpbox"})
        self.assertEqual(st, 409)        # the staged set counts as a running update
        logs = [r["text"] for r in self.store.log_get(limit=20)]
        self.assertTrue(any("update started: %s (jbweb 0.10.0, jbweb-private 0.10.0)" % name in t for t in logs), logs)

    async def test_checksum_mismatch_deletes_everything(self):
        self.enable()
        self.world(addon=True, bad=("jbweb-private_0.10.0_all.deb",))
        self.set_token()
        await self.check()
        j = await self.install(status=502)
        self.assertEqual(j["err"], "checksum mismatch")
        self.assertEqual((self.listing(), self.runs), ([], []))
        self.assertTrue([r for r, _ in self.op.reqs if r.full_url.endswith("jbweb_0.10.0_all.deb")])   # was staged first

    async def test_control_fields_mismatch_deletes_everything(self):
        for lie in (("jbweb-private_0.10.0_all.deb", "jbweb-private", "0.9.0"),
                    ("jbweb-private_0.10.0_all.deb", "jumpbox", "0.10.0"),
                    ("jbweb_0.10.0_all.deb", "jbweb", "0.1.0")):
            self.rels, self.op.routes, self.m.last_check = {}, {}, None
            self.enable()
            self.world(addon=True, lie=lie)
            self.set_token()
            await self.check()
            j = await self.install(status=502)
            self.assertIn("is not", j["err"])
            self.assertEqual((self.listing(), self.runs), ([], []), lie)

    async def test_unreadable_deb_and_download_failure_delete_everything(self):
        import urllib.error
        self.enable()
        self.world(addon=True)
        self.set_token()
        await self.check()
        self.m.deb_fields = lambda p: None
        j = await self.install(status=502)
        self.assertEqual(j["err"], "not a readable .deb")
        self.assertEqual(self.listing(), [])
        self.m.deb_fields = fake_fields
        for r in self.rels[self.addons][0]["assets"]:
            if r["name"].endswith(".deb"):
                self.op.routes[r["url"]] = urllib.error.URLError("down")
        j = await self.install(status=502)
        self.assertEqual(j["err"], "no connection to GitHub")
        self.assertEqual((self.listing(), self.runs), ([], []))

    async def test_sums_unreadable_at_install(self):
        import urllib.error
        self.enable()
        self.world(addon=True)
        self.set_token()
        await self.check()
        for rels in self.m.cache["public"], self.m.cache["addons"]:
            for r in rels:
                r.pop("sums", None)     # e.g. a release the check had no need to read
        sums = [a["url"] for a in self.rels[self.addons][0]["assets"] if a["name"] == "SHA256SUMS"][0]
        self.op.routes[sums] = urllib.error.URLError("down")
        j = await self.install(status=502)
        self.assertEqual(j["err"], "no connection to GitHub")
        self.op.routes[sums] = http_error(sums, 403, {"x-ratelimit-remaining": "0"})
        j = await self.install(status=502)
        self.assertIn("rate limit", j["err"])
        self.op.routes[sums] = http_error(sums, 404)
        j = await self.install(status=409)
        self.assertEqual(j["err"], "no checksums: not offered")
        self.assertEqual((self.listing(), self.runs), ([], []))

    async def test_systemctl_failure_deletes_the_set(self):
        self.enable()
        self.world(addon=True)
        self.set_token()
        await self.check()
        self.m.run = lambda argv, **kw: subprocess.CompletedProcess(argv, 1)
        j = await self.install(status=502)
        self.assertEqual(j["err"], "could not start the update service")
        self.assertEqual(self.listing(), [])

    async def test_install_replans_without_the_token(self):
        self.enable()
        self.world(addon=True)
        self.set_token()
        await self.check()
        os.unlink(self.token_file())
        j = await self.install(status=409)
        self.assertEqual(j["err"], "needs the add-on token")
        self.assertEqual((self.listing(), self.runs), ([], []))

    async def wait_empty(self):
        for _ in range(100):
            await asyncio.sleep(0.02)
            if not self.listing():
                break
        return self.listing()

    async def test_leftovers_deleted_once_the_helper_finished(self):
        self.m.reap_every = 0.02
        self.enable()
        self.world()
        await self.check()
        await self.install()
        await asyncio.sleep(0.2)
        self.assertEqual(len(self.listing()), 2)    # no unit yet, list still there: not started yet, nothing goes
        self.units = "jbweb-update@set-x.service loaded activating start\n"
        lst = [f for f in self.listing() if f.endswith(".list")][0]
        os.unlink(os.path.join(self.up(), lst))     # the helper's EXIT trap took the list (a refused list)
        await asyncio.sleep(0.2)
        self.assertEqual(self.listing(), ["jbweb_0.10.0_all.deb"])    # still running: its files stay
        self.units = ""                             # finished
        self.assertEqual(await self.wait_empty(), [])

    async def test_finished_install_checks_again(self):
        self.m.reap_every = 0.02
        self.enable()
        self.world()
        await self.check()
        await self.install()
        self.assertIsNone(self.m.recheck)
        self.units = "jbweb-update@set-x.service loaded activating start\n"
        self.inst["jbweb"] = ("0.10.0", "all")      # the helper installed it and deleted its files
        for f in self.listing():
            os.unlink(os.path.join(self.up(), f))
        await asyncio.sleep(0.2)
        self.assertIsNone(self.m.recheck)           # still running: no check yet
        self.units = ""
        for _ in range(100):
            await asyncio.sleep(0.02)
            if self.m.recheck:
                break
        await self.m.recheck
        self.assertEqual([o["pkg"] for o in (await self.status())["offers"]], ["jumpbox"])
        await self.check(429)                       # the recheck left the user's limit as it was

    async def test_leftovers_deleted_at_the_end_of_the_window(self):
        self.m.reap_every, self.m.reap_window = 0.02, 0.3
        self.enable()
        self.world()
        await self.check()
        await self.install()
        self.units = "jbweb-update@set-x.service loaded activating start\n"
        await asyncio.sleep(0.5)
        self.assertEqual(len(self.listing()), 2)    # a unit runs at the end of the window: left for startup
        self.units = ""
        await self.install("jumpbox", status=409)   # still fresh: counts as running
        self.mods.disable("maint")
        self.mods.enable("maint")
        self.assertEqual(self.listing(), [])

    async def test_window_end_without_a_unit_deletes_everything(self):
        self.m.reap_every, self.m.reap_window = 0.02, 0.2
        self.enable()
        self.world()
        await self.check()
        await self.install()
        self.assertEqual(await self.wait_empty(), [])   # never started (list still there), window over

    async def test_leftover_list_removed_at_start(self):
        self.mods.disable("maint")
        os.makedirs(self.up(), exist_ok=True)
        for f in ("set-0123456789abcdef.list", "keep.txt"):
            open(os.path.join(self.up(), f), "wb").close()
        self.mods.enable("maint")
        self.assertEqual(self.listing(), ["keep.txt"])

    async def test_start_keeps_fresh_files_while_a_unit_runs(self):
        self.mods.disable("maint")
        os.makedirs(self.up(), exist_ok=True)
        for f in ("set-0123456789abcdef.list", "a.deb", "old.deb", ".up-x", "keep.txt"):
            open(os.path.join(self.up(), f), "wb").close()
        t = time.time() - 36 * 60
        os.utime(os.path.join(self.up(), "old.deb"), (t, t))
        self.units_at_load = "jbweb-update@set-0123456789abcdef.service loaded active running\n"
        self.mods.enable("maint")       # re-enabled mid-install
        self.assertEqual(self.listing(), ["a.deb", "keep.txt", "set-0123456789abcdef.list"])

    async def test_staged_set_passes_the_real_helper(self):
        self.enable()
        self.world(addon=True)
        self.set_token()
        await self.check()
        await self.install()
        name = [f for f in self.listing() if f.endswith(".list")][0][:-5]
        h = HelperTest("test_valid_installs_and_deletes")
        h.setUp()
        self.addCleanup(h.tearDown)
        r = subprocess.run(["sh", HELPER, name], env=dict(h.env(), JBW_UPLOAD_DIR=os.path.realpath(self.up()),
                                                          JBW_ADDON="install ok installed 0.9.0", JBW_ADDON_FOR="jbweb-private"),
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, open(h.log).read())
        apt = h.apt_calls()
        self.assertEqual(len(apt), 1)
        self.assertRegex(apt[0], r" \S+/1\.deb \S+/2\.deb$")
        self.assertEqual(self.listing(), [])


class HelperTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        r = self.d.name
        self.up = os.path.join(r, "upload")
        os.mkdir(self.up)
        self.log = os.path.join(r, "update.log")
        self.stublog = os.path.join(r, "stub.log")
        # package and version from $JBW_PKG/$JBW_VER, or from a "PKG <name> <version>" second line (set_deb)
        self.write("dpkg-deb", '#!/bin/sh\necho "dpkg-deb $*" >> "$JBW_STUBLOG"\n'
                   'l=$(sed -n 2p "$2"); case $l in "PKG "*) set -- $l "$3"; JBW_PKG=$2 JBW_VER=$3; shift 3;; esac\n'
                   'case "$1" in -f) shift 2;; esac\n'
                   'case "$1" in Version) echo "${JBW_VER:-0.9.0}";; *) echo "$JBW_PKG";; esac\n')
        # <pkg>-private's "${Status} ${Version}" from $JBW_ADDON (only for $JBW_ADDON_FOR when set); not installed at
        # all when empty
        self.write("dpkg-query", '#!/bin/sh\necho "dpkg-query $*" >> "$JBW_STUBLOG"\n[ -n "$JBW_ADDON" ] || exit 1\n'
                   'for a; do :; done\n[ -z "${JBW_ADDON_FOR:-}" ] || [ "$a" = "$JBW_ADDON_FOR" ] || exit 1\n'
                   'echo "$JBW_ADDON"\n')
        self.write("apt-get", '#!/bin/sh\necho "apt-get $*" >> "$JBW_STUBLOG"\n')
        self.write("dpkg", '#!/bin/sh\necho "dpkg $*" >> "$JBW_STUBLOG"\nexit 1\n')  # its failure must not matter

    def tearDown(self):
        self.d.cleanup()

    def write(self, name, text):
        p = os.path.join(self.d.name, name)
        with open(p, "w", newline="\n") as f:
            f.write(text)
        os.chmod(p, 0o755)

    def deb(self, name="a.deb"):
        p = os.path.join(self.up, name)
        with open(p, "wb") as f:
            f.write(AR)
        return p

    def env(self, pkg="jumpbox", owner=None):
        return {"PATH": os.environ["PATH"], "JBW_TEST": "1", "JBW_UPLOAD_DIR": self.up, "JBW_LOG": self.log,
               "JBW_DPKG_DEB": os.path.join(self.d.name, "dpkg-deb"), "JBW_APT_GET": os.path.join(self.d.name, "apt-get"),
               "JBW_DPKG": os.path.join(self.d.name, "dpkg"), "JBW_DPKG_QUERY": os.path.join(self.d.name, "dpkg-query"),
               "JBW_OWNER": owner or subprocess.check_output(["id", "-un"], text=True).strip(),
               "JBW_STUBLOG": self.stublog, "JBW_PKG": pkg, "JBW_ADDON": ""}

    def run_(self, name, pkg="jumpbox", owner=None, **more):
        return subprocess.run(["sh", HELPER, name], env=dict(self.env(pkg, owner), **more), capture_output=True, text=True)

    def apt_calls(self):
        try:
            return [x for x in open(self.stublog).read().splitlines() if x.startswith("apt-get")]
        except OSError:
            return []

    def test_valid_installs_and_deletes(self):
        p = self.deb()
        r = self.run_("a.deb")
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.apt_calls()
        self.assertEqual(len(calls), 1)
        self.assertRegex(calls[0], r"^apt-get install -y --no-remove --allow-downgrades -o Dpkg::Options::=--force-confdef "
                         r"-o Dpkg::Options::=--force-confold /\S+$")
        order = [x.split()[0] for x in open(self.stublog).read().splitlines()]
        self.assertEqual(order, ["dpkg-deb", "dpkg-deb", "dpkg-query", "dpkg", "apt-get"])  # configure -a runs before the install
        self.assertIn("dpkg-query -W -f=${Status} ${Version} jumpbox-private", open(self.stublog).read())
        self.assertIn("dpkg --configure -a", open(self.stublog).read())
        self.assertFalse(os.path.exists(p))
        self.assertRegex(open(self.log).read(), r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ")

    def test_log_is_world_readable_and_dir_untouched(self):
        self.deb()
        self.run_("a.deb")
        self.assertEqual(stat.S_IMODE(os.stat(self.log).st_mode) & 0o644, 0o644)
        self.assertEqual(os.listdir(self.up), [])

    def test_default_log_is_root_owned_path(self):
        src = open(HELPER).read()
        self.assertIn("LOG=/var/log/jbweb-update.log", src)
        self.assertNotIn("/var/lib/jbweb/update.log", src)

    def test_term_signal_still_deletes_upload(self):
        self.write("apt-get", "#!/bin/sh\nsleep 30\n")
        p = self.deb()
        pr = subprocess.Popen(["sh", HELPER, "a.deb"], env=self.env(), start_new_session=True)
        time.sleep(1)
        os.killpg(pr.pid, 15)  # systemd signals the whole cgroup
        pr.wait(5)
        self.assertFalse(os.path.exists(p))

    def test_owner_checked_on_the_open_descriptor(self):
        # stat on the path says jbweb; stat on /proc/<pid>/fd/3 says someone else (a swap after the open)
        real = subprocess.check_output(["sh", "-c", "command -v stat"], text=True).strip()
        self.write("stat", "#!/bin/sh\ncase \"$*\" in *\"/proc/\"*\"/fd/3\"*) echo mallory;; *) exec " + real + " \"$@\";; esac\n")
        p = self.deb()
        env = dict(self.env(), JBW_STAT=os.path.join(self.d.name, "stat"))
        r = subprocess.run(["sh", HELPER, "a.deb"], env=env, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.apt_calls(), [])
        self.assertFalse(os.path.exists(p))

    def test_oversize_upload_refused(self):
        p = os.path.join(self.up, "a.deb")
        with open(p, "wb") as f:
            f.truncate(8 * 1024 * 1024 + 1)
        self.assertNotEqual(self.run_("a.deb").returncode, 0)
        self.assertEqual(self.apt_calls(), [])
        self.assertFalse(os.path.exists(p))

    def test_an_add_on_of_another_version_refuses_the_update(self):
        """<pkg>-private pins its package's version: apt would remove it, so the helper refuses and says what to do."""
        for pkg in ("jumpbox", "jbweb"):
            p = self.deb()
            r = self.run_("a.deb", pkg=pkg, JBW_VER="0.9.0", JBW_ADDON="install ok installed 0.8.0")
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual(self.apt_calls(), [])
            self.assertFalse(os.path.exists(p))
            self.assertIn("refused: %s-private 0.8.0 is installed and needs %s 0.8.0, not 0.9.0: install %s and %s-private "
                          "together from SSH" % (pkg, pkg, pkg, pkg), open(self.log).read())

    def test_an_add_on_of_the_same_version_or_gone_lets_it_install(self):
        for addon in ("install ok installed 0.9.0", "deinstall ok config-files 0.8.0", "unknown ok not-installed ", ""):
            self.deb()
            open(self.stublog, "w").close()
            r = self.run_("a.deb", JBW_VER="0.9.0", JBW_ADDON=addon)
            self.assertEqual(r.returncode, 0, (addon, r.stderr))
            self.assertEqual(len(self.apt_calls()), 1, addon)

    def test_a_broken_add_on_of_another_version_still_refuses(self):
        self.deb()
        r = self.run_("a.deb", JBW_VER="0.9.0", JBW_ADDON="install reinstreq half-installed 0.8.0")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.apt_calls(), [])

    def test_bad_version_refused(self):
        self.deb()
        r = self.run_("a.deb", JBW_VER="1.0;reboot")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.apt_calls(), [])

    def test_other_package_refused_and_file_deleted(self):
        p = self.deb()
        r = self.run_("a.deb", pkg="openssh-server")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.apt_calls(), [])
        self.assertFalse(os.path.exists(p))

    def test_all_three_names_ok(self):
        for pkg in ("jumpbox", "lanprobe", "jbweb"):
            self.deb()
            self.assertEqual(self.run_("a.deb", pkg=pkg).returncode, 0)

    def test_symlink_refused(self):
        target = os.path.join(self.d.name, "outside.deb")
        open(target, "wb").write(AR)
        os.symlink(target, os.path.join(self.up, "a.deb"))
        self.assertNotEqual(self.run_("a.deb").returncode, 0)
        self.assertEqual(self.apt_calls(), [])
        self.assertTrue(os.path.exists(target))

    def test_bad_names_refused(self):
        outside = os.path.join(self.d.name, "o.deb")
        open(outside, "wb").write(AR)
        for n in ["../o.deb", "/etc/passwd", outside, ".a.deb", "a.txt", "A.deb", "", "a b.deb",
                  "a.deb\nb.deb", "x" * 100 + ".deb"]:
            self.assertNotEqual(self.run_(n).returncode, 0, n)
        self.assertEqual(self.apt_calls(), [])
        self.assertTrue(os.path.exists(outside))

    def test_missing_file_and_wrong_owner_refused(self):
        self.assertNotEqual(self.run_("nope.deb").returncode, 0)
        self.deb()
        self.assertNotEqual(self.run_("a.deb", owner="nobody-such").returncode, 0)
        self.assertEqual(self.apt_calls(), [])

    def test_overrides_ignored_without_test_flag(self):
        self.deb()
        env = {"PATH": os.environ["PATH"], "JBW_UPLOAD_DIR": self.up, "JBW_APT_GET": os.path.join(self.d.name, "apt-get"),
               "JBW_STUBLOG": self.stublog}
        r = subprocess.run(["sh", HELPER, "a.deb"], env=env, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)  # the real /var/lib/jbweb paths do not exist here
        self.assertEqual(self.apt_calls(), [])

    def test_apt_failure_exits_nonzero_and_deletes(self):
        self.write("apt-get", "#!/bin/sh\nexit 3\n")
        p = self.deb()
        self.assertNotEqual(self.run_("a.deb").returncode, 0)
        self.assertFalse(os.path.exists(p))

    # jbweb-update@set-<id>: a list of debs (base + add-on) installed in one apt run
    SET = "set-abcd1234"

    def set_deb(self, name, pkg, ver="0.4.0"):
        p = os.path.join(self.up, name)
        with open(p, "wb") as f:
            f.write(b"!<arch>\nPKG %s %s\n" % (pkg.encode(), ver.encode()) + b"x" * 100)
        return p

    def set_list(self, lines, sid=None):
        p = os.path.join(self.up, (sid or self.SET) + ".list")
        with open(p, "w", newline="\n") as f:
            f.write("".join(x + "\n" for x in lines))
        return p

    def pair(self, base="jumpbox", ver="0.4.0", addon_ver=None):
        a = "%s_%s_arm64.deb" % (base, ver)
        b = "%s-private_%s_arm64.deb" % (base, addon_ver or ver)
        self.set_deb(a, base, ver)
        self.set_deb(b, base + "-private", addon_ver or ver)
        return [a, b]

    def refused(self, r, why=None):
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.apt_calls(), [])
        self.assertEqual(os.listdir(self.up), [])  # every listed upload and the list are gone
        if why:
            self.assertIn("refused: " + why, open(self.log).read())

    def test_base_and_add_on_install_in_one_apt_call_in_order(self):
        names = self.pair("jbweb", "0.10.0") + self.pair("jumpbox", "0.4.0")  # jumpbox goes first anyway
        self.set_list(names)
        r = self.run_(self.SET, JBW_ADDON="install ok installed 0.3.0")  # both add-ons ride along in the set
        self.assertEqual(r.returncode, 0, (r.stderr, open(self.log).read()))
        calls = self.apt_calls()
        self.assertEqual(len(calls), 1)
        self.assertRegex(calls[0], r"^apt-get install -y --no-remove --allow-downgrades -o Dpkg::Options::=--force-confdef "
                         r"-o Dpkg::Options::=--force-confold( /\S+\.deb){4}$")
        for c in calls[0].split()[-4:]:
            self.assertFalse(os.path.exists(c))  # the root-owned copies are gone too
        log = open(self.log).read()
        self.assertIn("installing jumpbox 0.4.0 jbweb 0.10.0 jbweb-private 0.10.0 jumpbox-private 0.4.0", log)
        self.assertEqual(os.listdir(self.up), [])
        self.assertNotIn("dpkg-query", open(self.stublog).read())  # each base's add-on is in the set

    def test_install_order_jumpbox_first(self):
        # the apt stub records each copy's package so the order is visible
        self.write("apt-get", '#!/bin/sh\necho "apt-get $*" >> "$JBW_STUBLOG"\n'
                   'for a; do case $a in *.deb) sed -n 2p "$a" | cut -d" " -f2 >> "$JBW_STUBLOG.order";; esac; done\n')
        names = ["lanprobe_1.0_all.deb"] + self.pair("jbweb", "0.10.0") + self.pair("jumpbox")
        self.set_deb(names[0], "lanprobe", "1.0")
        self.set_list(names)
        r = self.run_(self.SET)
        self.assertEqual(r.returncode, 0, open(self.log).read())
        self.assertEqual(open(self.stublog + ".order").read().split(),
                         ["jumpbox", "lanprobe", "jbweb", "jbweb-private", "jumpbox-private"])

    def test_one_deb_set_without_add_on_installs(self):
        self.set_deb("cydscreen_0.20.1_arm64.deb", "cydscreen", "0.20.1")
        self.set_list(["cydscreen_0.20.1_arm64.deb"])
        r = self.run_(self.SET)
        self.assertEqual(r.returncode, 0, open(self.log).read())
        self.assertEqual(len(self.apt_calls()), 1)
        self.assertIn("dpkg-query -W -f=${Status} ${Version} cydscreen-private", open(self.stublog).read())
        self.assertEqual(os.listdir(self.up), [])

    def test_add_on_alone_refused(self):
        self.set_deb("jumpbox-private_0.4.0_arm64.deb", "jumpbox-private")
        self.set_list(["jumpbox-private_0.4.0_arm64.deb"])
        self.refused(self.run_(self.SET), "jumpbox-private 0.4.0 needs jumpbox 0.4.0 in the same set")

    def test_add_on_of_another_version_than_its_base_refused(self):
        self.set_list(self.pair("jumpbox", "0.4.0", addon_ver="0.3.0"))
        self.refused(self.run_(self.SET), "jumpbox-private 0.3.0 needs jumpbox 0.3.0 in the same set")

    def test_set_missing_an_installed_add_on_of_another_version_refused(self):
        self.set_deb("jumpbox_0.4.0_arm64.deb", "jumpbox")
        self.set_deb("jbweb_0.10.0_all.deb", "jbweb", "0.10.0")
        self.set_list(["jbweb_0.10.0_all.deb", "jumpbox_0.4.0_arm64.deb"])
        r = self.run_(self.SET, JBW_ADDON="install ok installed 0.3.0", JBW_ADDON_FOR="jumpbox-private")
        self.refused(r, "jumpbox-private 0.3.0 is installed and needs jumpbox 0.3.0, not 0.4.0: install jumpbox and "
                        "jumpbox-private together from SSH")

    def test_set_missing_an_installed_add_on_of_the_same_version_installs(self):
        self.set_deb("jumpbox_0.4.0_arm64.deb", "jumpbox")
        self.set_list(["jumpbox_0.4.0_arm64.deb"])
        r = self.run_(self.SET, JBW_ADDON="install ok installed 0.4.0")
        self.assertEqual(r.returncode, 0, open(self.log).read())
        self.assertEqual(len(self.apt_calls()), 1)

    def test_seven_entries_refused(self):
        names = []
        for i in range(7):
            n = "lanprobe_1.%d_all.deb" % i
            self.set_deb(n, "lanprobe" if i == 0 else "jbweb" if i == 1 else "terminal", "1.%d" % i)
            names.append(n)
        self.set_list(names)
        r = self.run_(self.SET)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.apt_calls(), [])
        self.assertIn("refused: the list holds 1 to 6 debs", open(self.log).read())
        # only the list goes: a list over 6 names never makes root delete more than 6 files
        self.assertEqual(sorted(os.listdir(self.up)), sorted(names))

    def test_cleanup_stays_in_the_upload_dir_when_it_is_swapped(self):
        """jbweb owns the upload dir's parent: swapping the dir for a symlink during apt must not move the cleanup."""
        victim = os.path.join(self.d.name, "victim")
        os.mkdir(victim)
        names = self.pair("jumpbox")
        self.set_list(names)
        for n in names + [self.SET + ".list"]:
            open(os.path.join(victim, n), "w").write("keep")
        self.write("apt-get", '#!/bin/sh\necho "apt-get $*" >> "$JBW_STUBLOG"\n'
                   'mv "$JBW_UPLOAD_DIR" "$JBW_UPLOAD_DIR.old" && ln -s "%s" "$JBW_UPLOAD_DIR"\n' % victim)
        r = self.run_(self.SET)
        self.assertEqual(r.returncode, 0, open(self.log).read())
        self.assertEqual(sorted(os.listdir(victim)), sorted(names + [self.SET + ".list"]))
        self.assertEqual(os.listdir(self.up + ".old"), [])  # the real uploads are the ones deleted
        os.unlink(self.up)
        os.rename(self.up + ".old", self.up)

    def test_cleanup_of_a_single_deb_stays_in_the_upload_dir(self):
        victim = os.path.join(self.d.name, "victim")
        os.mkdir(victim)
        open(os.path.join(victim, "a.deb"), "w").write("keep")
        self.deb()
        self.write("apt-get", '#!/bin/sh\nmv "$JBW_UPLOAD_DIR" "$JBW_UPLOAD_DIR.old" && ln -s "%s" "$JBW_UPLOAD_DIR"\n' % victim)
        self.assertEqual(self.run_("a.deb").returncode, 0, open(self.log).read())
        self.assertTrue(os.path.exists(os.path.join(victim, "a.deb")))
        self.assertEqual(os.listdir(self.up + ".old"), [])
        os.unlink(self.up)
        os.rename(self.up + ".old", self.up)

    def test_upload_dir_a_symlink_refused(self):
        victim = os.path.join(self.d.name, "victim")
        os.rename(self.up, victim)
        os.symlink(victim, self.up)
        self.set_list(self.pair("jumpbox"))
        self.deb()
        for name in (self.SET, "a.deb"):
            r = self.run_(name)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("refused: upload dir moved", open(self.log).read())
        self.assertEqual(self.apt_calls(), [])
        self.assertEqual(len(os.listdir(victim)), 4)

    def test_package_names_match_exactly(self):
        for pkg in ("jumpbox lanprobe", "jumpbox\nlanprobe", "jbweb cydscreen-private", "box", "lanprobe jumpbox-private", ""):
            p = self.deb()
            r = self.run_("a.deb", pkg=pkg)
            self.assertNotEqual(r.returncode, 0, pkg)
            self.assertEqual(self.apt_calls(), [], pkg)
            self.assertFalse(os.path.exists(p))
        self.assertIn("refused: package 'jumpbox lanprobe' is not allowed", open(self.log).read())
        names = self.pair("jumpbox")
        self.deb("x_1_all.deb")  # no PKG line: the stub answers $JBW_PKG
        self.set_list(names + ["x_1_all.deb"])
        self.refused(self.run_(self.SET, pkg="terminal jumpbox-private"),
                     "x_1_all.deb: package 'terminal jumpbox-private' is not allowed")

    def test_six_entries_allowed(self):
        names = self.pair("jumpbox") + self.pair("jbweb", "0.10.0")
        for p in ("lanprobe", "terminal"):
            names.append(p + "_1.0_all.deb")
            self.set_deb(names[-1], p, "1.0")
        self.set_list(names)
        r = self.run_(self.SET)
        self.assertEqual(r.returncode, 0, open(self.log).read())
        self.assertEqual(len(self.apt_calls()), 1)

    def test_empty_list_refused(self):
        self.set_list([])
        self.refused(self.run_(self.SET), "the list holds 1 to 6 debs")

    def test_duplicate_package_refused(self):
        self.set_deb("jbweb_0.10.0_all.deb", "jbweb", "0.10.0")
        self.set_deb("jbweb_0.9.0_all.deb", "jbweb", "0.9.0")
        self.set_list(["jbweb_0.10.0_all.deb", "jbweb_0.9.0_all.deb"])
        self.refused(self.run_(self.SET), "jbweb_0.9.0_all.deb: duplicate package jbweb")

    def test_same_file_twice_refused(self):
        self.set_deb("jbweb_0.10.0_all.deb", "jbweb", "0.10.0")
        self.set_list(["jbweb_0.10.0_all.deb", "jbweb_0.10.0_all.deb"])
        self.refused(self.run_(self.SET))

    def test_unknown_package_refused(self):
        for pkg in ("openssh-server", "openssh-server-private", "jumpbox-private-private"):
            names = self.pair("jumpbox")
            self.set_deb("x_1_all.deb", pkg, "0.4.0")
            self.set_list(names + ["x_1_all.deb"])
            self.refused(self.run_(self.SET), "x_1_all.deb: package '%s' is not allowed" % pkg)

    def test_bad_lines_refused_and_outside_untouched(self):
        outside = os.path.join(self.d.name, "o.deb")
        open(outside, "wb").write(AR)
        for bad in ["../o.deb", outside, "Jbweb_1_all.deb", ".a.deb", "a.txt", "a b.deb", "", "x" * 100 + ".deb",
                    "sub/a.deb", "a.deb\r"]:
            names = self.pair("jumpbox")
            self.set_list([names[0], bad, names[1]])
            self.refused(self.run_(self.SET), "bad name in the list")
            self.assertTrue(os.path.exists(outside), bad)

    def test_list_not_owned_by_jbweb_refused(self):
        self.set_list(self.pair("jumpbox"))
        r = self.run_(self.SET, owner="nobody-such")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.apt_calls(), [])
        self.assertFalse(os.path.exists(os.path.join(self.up, self.SET + ".list")))
        self.assertIn("refused: not owned by nobody-such", open(self.log).read())

    def test_list_owner_checked_on_the_open_descriptor(self):
        real = subprocess.check_output(["sh", "-c", "command -v stat"], text=True).strip()
        self.write("stat", "#!/bin/sh\ncase \"$*\" in *\"/proc/\"*\"/fd/3\"*) echo mallory;; *) exec " + real + " \"$@\";; esac\n")
        self.set_list(self.pair("jumpbox"))
        r = self.run_(self.SET, JBW_STAT=os.path.join(self.d.name, "stat"))
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.apt_calls(), [])
        self.assertFalse(os.path.exists(os.path.join(self.up, self.SET + ".list")))

    def test_listed_deb_owner_checked_on_the_open_descriptor(self):
        # the list passes; the second deb's descriptor is someone else's
        real = subprocess.check_output(["sh", "-c", "command -v stat"], text=True).strip()
        self.write("stat", "#!/bin/sh\ncase \"$*\" in *\"/proc/\"*\"/fd/3\"*) case $(readlink \"$4\") in *private*) echo mallory; exit;; esac;; esac\n"
                   "exec " + real + " \"$@\"\n")
        self.set_list(self.pair("jumpbox"))
        self.refused(self.run_(self.SET, JBW_STAT=os.path.join(self.d.name, "stat")),
                     "jumpbox-private_0.4.0_arm64.deb: not owned by")

    def test_list_symlink_and_oversize_refused(self):
        names = self.pair("jumpbox")
        target = os.path.join(self.d.name, "outside.list")
        open(target, "w").write("\n".join(names) + "\n")
        os.symlink(target, os.path.join(self.up, self.SET + ".list"))
        r = self.run_(self.SET)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.apt_calls(), [])
        self.assertTrue(os.path.exists(target))
        self.assertFalse(os.path.lexists(os.path.join(self.up, self.SET + ".list")))
        p = self.set_list(names)
        with open(p, "a") as f:
            f.write("#" * 4096)
        r = self.run_(self.SET)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("refused: list over 4 KB", open(self.log).read())
        self.assertEqual(self.apt_calls(), [])
        self.assertFalse(os.path.exists(p))

    def test_missing_listed_file_refused(self):
        names = self.pair("jumpbox")
        os.unlink(os.path.join(self.up, names[1]))
        self.set_list(names)
        self.refused(self.run_(self.SET), names[1] + ": not a regular file")

    def test_missing_list_refused(self):
        r = self.run_(self.SET)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("refused: not a regular file", open(self.log).read())

    def test_listed_symlink_refused_target_untouched(self):
        names = self.pair("jumpbox")
        target = os.path.join(self.d.name, "outside.deb")
        os.rename(os.path.join(self.up, names[1]), target)
        os.symlink(target, os.path.join(self.up, names[1]))
        self.set_list(names)
        self.refused(self.run_(self.SET))
        self.assertTrue(os.path.exists(target))

    def test_listed_oversize_and_bad_version_refused(self):
        names = self.pair("jumpbox")
        with open(os.path.join(self.up, names[1]), "ab") as f:
            f.truncate(8 * 1024 * 1024 + 1)
        self.set_list(names)
        self.refused(self.run_(self.SET), names[1] + ": file over 8 MB")
        self.set_deb("jumpbox_1_arm64.deb", "jumpbox", "0.4.0;reboot")
        self.set_list(["jumpbox_1_arm64.deb"])
        self.refused(self.run_(self.SET), "jumpbox_1_arm64.deb: bad version")

    def test_bad_set_ids_refused(self):
        for sid in ("set-abc", "set-" + "a" * 33, "set-ABCD1234", "set-abcd_1234", "set-abcd.1234", "set-", "set-../abcd1234",
                    "set-abcd1234.list"):
            p = self.set_list(self.pair("jumpbox"))
            self.assertNotEqual(self.run_(sid).returncode, 0, sid)
            self.assertEqual(self.apt_calls(), [])
            self.assertTrue(os.path.exists(p), sid)  # nothing touched for a name it refuses outright
            for n in os.listdir(self.up):
                os.unlink(os.path.join(self.up, n))
        for sid in ("set-" + "a" * 8, "set-" + "0" * 32):
            self.set_list(self.pair("jumpbox"), sid=sid)
            self.assertEqual(self.run_(sid).returncode, 0, sid)

    def test_apt_failure_exits_nonzero_and_deletes_all(self):
        self.write("apt-get", "#!/bin/sh\nexit 3\n")
        self.set_list(self.pair("jumpbox"))
        r = self.run_(self.SET)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(os.listdir(self.up), [])

    def test_term_signal_deletes_every_listed_file(self):
        self.write("apt-get", "#!/bin/sh\nsleep 30\n")
        self.set_list(self.pair("jumpbox"))
        pr = subprocess.Popen(["sh", HELPER, self.SET], env=self.env(), start_new_session=True)
        time.sleep(1)
        os.killpg(pr.pid, 15)
        pr.wait(5)
        self.assertEqual(os.listdir(self.up), [])

    def test_cydscreen_and_terminal_allowed_as_single_debs(self):
        for pkg in ("cydscreen", "terminal"):
            p = self.deb()
            open(self.stublog, "w").close()
            r = self.run_("a.deb", pkg=pkg)
            self.assertEqual(r.returncode, 0, (pkg, open(self.log).read()))
            self.assertEqual(len(self.apt_calls()), 1)
            self.assertFalse(os.path.exists(p))

    def test_add_on_alone_refused_as_single_deb(self):
        p = self.deb()
        r = self.run_("a.deb", pkg="jumpbox-private")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.apt_calls(), [])
        self.assertFalse(os.path.exists(p))

    def test_single_deb_named_like_a_set_still_a_deb(self):
        p = self.deb("set-abcd1234.deb")
        r = self.run_("set-abcd1234.deb")
        self.assertEqual(r.returncode, 0, open(self.log).read())
        self.assertFalse(os.path.exists(p))


class PackagingTest(unittest.TestCase):
    def read(self, n):
        with open(os.path.join(PKG, n), "rb") as f:
            return f.read().decode()

    def test_lf_only(self):
        for f in ("jbweb-update", "jbweb-update@.service", "50-jbweb.rules"):
            self.assertNotIn("\r", self.read(f))

    def test_unit(self):
        u = self.read("jbweb-update@.service")
        for s in ("Type=oneshot", "User=root", "ExecStart=/usr/lib/jbweb/jbweb-update %i", "TimeoutStartSec=1800",
                  "PrivateTmp=yes", "NoNewPrivileges=yes"):
            self.assertIn(s, u)
        self.assertNotIn("ProtectSystem=strict", u)
        self.assertNotIn("JBW_", u)

    def test_polkit_notes_it_is_always_on(self):
        self.assertIn("update_enabled", self.read("50-jbweb.rules"))

    def test_polkit(self):
        r = self.read("50-jbweb.rules")
        for s in ('subject.user == "jbweb"', "org.freedesktop.systemd1.manage-units", '"start"', "jbweb-update@"):
            self.assertIn(s, r)


if __name__ == "__main__":
    unittest.main()
